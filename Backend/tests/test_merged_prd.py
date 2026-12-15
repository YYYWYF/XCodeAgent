"""合并需求主路径，模拟传输层，生产解析、存储和节点全部真实执行。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk

from app.graph.application_planning_workflow import _requirements, _product_planning
from app.services.stage_artifacts import load_stage_artifacts
from app.services.requirement_spec import SaveRequirementSpecDraftRequest, save_requirement_spec_draft
from app.workspace.prd_documents import (
    PRD, PRODUCT, compile_prd, persist_prd, prepare_prd, read_prd,
)

MARKDOWN = """# 产品概述
家庭成员记账并查看账单。
# 业务参与者
- `member` 成员：管理账单
# 功能需求
## 模块 `bills` 账单管理
### 功能 `add_bill` 新增账单
填写金额，成功后返回。
验收项
- `positive` 金额必须大于 0，失败保留输入。
### 功能 `view_bills` 查看账单
按月查看。
验收项
- `show` 仅显示当月账单。
# 页面规划
## 页面 `list_page` 账单列表
页面目标：查看当月账单。
### 功能 `view_bills` 查看账单
- 信息 `records` 账单明细
### 功能 `add_bill` 新增账单
- 页面跳转 `open_form` 进入表单 → `form_page`
## 页面 `form_page` 账单表单
填写金额。
### 功能 `add_bill` 新增账单
- 信息 `amount` 金额
- 组合操作 `save`
  1. 业务操作 `submit` 保存，失败保留输入
  2. 页面跳转 `back` 仅成功后返回 → `list_page`
# 权限要求
无
# 业务流程
1. 进入表单保存。
2. 返回查看。
# 跨页验收
- `find_bill` 成功后列表能看到新增账单。"""
TABLE = """| 受控类型 | 功能或页面 ID | 默认授权角色 ID |
| --- | --- | --- |
| 功能操作 | `add_bill` → `save` | `member` |"""


def revision_message(*edits: tuple[str, str]) -> AIMessage:
    """模拟模型一次提交完整修改批次，执行、校验和保存服务真实运行。"""
    args = {"edits": [{"old_string": old, "new_string": new} for old, new in edits]}
    return AIMessage(content="", tool_calls=[{"name": "MarkdownEditBatch", "id": "batch", "args": args}])


def setup_workspace(workspace, *, authorized=False, app_name="账单"):
    """生成当前应用配置，设置菜单前缀以覆盖正式路由投影。"""
    root = Path(workspace).resolve() / ".devagentstudio"
    root.mkdir(parents=True, exist_ok=True)
    config = {"appName": app_name, "schemaVersion": 6, "configRevision": 1, "menus": {"rootPath": "/page", "enable": True},
              "auth": {"enable": authorized},
              "authorization": {"enabled": authorized, "initialAdministratorSubjects": ["admin"] if authorized else []}}
    if authorized:
        config["authorization"]["api"] = {"baseUrl": "", "viewId": ""}
        config["auth"]["yht"] = {k: "test-only" for k in ("clientId", "privateKey", "publicKey", "centerPublicKey")}
    (root / "application.json").write_text(json.dumps(config), encoding="utf-8")
    return root


class MergedPrdTest(unittest.TestCase):
    """用隔离工作区验证一份原稿、一个索引和联合确认。"""

    def setUp(self):
        """仅替换 ChatModel，禁止发送真实请求。"""
        folder = tempfile.TemporaryDirectory(prefix="合并 PRD ")
        self.addCleanup(folder.cleanup)
        self.root = setup_workspace(folder.name)
        self.draft = self.root / "drafts"
        self.state = {"workspace": str(self.root.parent), "workflow_scope": "application_planning", "request": "家庭记账"}
        factory = patch("app.agents.main.merged_prd.create_chat_model")
        self.model = factory.start().return_value
        self.addCleanup(factory.stop)
        self.stream = self.model.bind_tools.return_value.stream
        self.stream.return_value = [AIMessageChunk(content=MARKDOWN[:15]), AIMessageChunk(content=MARKDOWN[15:])]

    def run_node(self, name, interaction=None):
        """模拟正式阶段从磁盘获取依赖并消费入口动作。"""
        self.state["application_planning_interaction"] = interaction or {}
        self.state.update(load_stage_artifacts(self.state, name))
        self.state.update((_requirements if name == "requirements" else _product_planning)(self.state))

    def edit(self, text, digest):
        """通过同一保存服务重抽两份草稿。"""
        return save_requirement_spec_draft(SaveRequirementSpecDraftRequest(
            action="save", workspaceRoot=self.state["workspace"], spec={"markdown": text, "sourceSha256": digest}))

    def test_runiu_link_is_preserved_through_joint_confirmation(self):
        """孺牛意图由当前配置和原文共同决定，联合确认后可从正式稿恢复。"""
        config_path = self.root / "application.json"
        config = json.loads(config_path.read_bytes())
        config["auth"] = {"enable": True, "yht": {
            key: "test-only" for key in ("clientId", "privateKey", "publicKey", "centerPublicKey")
        }}
        config["runiu"] = {"enabled": True}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        text = MARKDOWN.replace('组合操作 `save`', '组合操作 `save` 提交工单【孺牛联动】')
        self.assertEqual(compile_prd(text).plan["external_integrations"], [])
        self.stream.return_value = [AIMessageChunk(content=text)]
        self.run_node("requirements")
        self.assertIn("【孺牛联动】", self.stream.call_args.args[0])
        self.run_node("product_planning")
        self.assertFalse((self.root / PRODUCT).exists())
        self.run_node("product_planning", {"action": "confirm"})
        self.assertEqual(read_prd(self.root).plan["external_integrations"], [{
            "integrationId": "form_page_save_runiu", "system": "runiu",
            "pageId": "form_page", "actionId": "save", "purpose": "提交工单", "required": True,
        }])

    def test_one_call_confirmation_and_reload(self):
        """未经确认不写正式文件。正式索引精简且下游能完整恢复。"""
        self.run_node("requirements")
        self.run_node("product_planning")
        self.assertEqual(self.state["clarification"]["mode"], "requirement_document_confirmation")
        self.assertFalse(self.state["requirements_confirmed"])
        self.assertFalse((self.root / PRD).exists())
        self.assertEqual(self.state["requirement_spec_path"], self.state["product_plan_path"])
        self.assertEqual((self.draft / PRD).read_bytes(), MARKDOWN.encode())
        self.assertEqual(list(self.draft.rglob("*.json")), [self.draft / "specs/product.json"])
        self.assertNotIn("schema_version", json.loads((self.draft / PRODUCT).read_bytes()))
        self.assertEqual(self.state["requirement_spec_json_path"], self.state["product_plan_json_path"])
        self.run_node("product_planning", {"action": "confirm"})
        self.stream.assert_called_once()
        self.assertTrue(self.state["requirements_confirmed"])
        self.assertEqual(list(self.draft.rglob("*.json")), [])
        self.assertEqual(list(self.root.rglob("*.md")), [self.root / "specs/product.md"])
        self.assertEqual(list((self.root / "specs").glob("*.json")), [self.root / "specs/product.json"])
        self.assertFalse((self.root / "plans/product-plan.json").exists())
        obj = json.loads((self.root / PRODUCT).read_bytes())
        self.assertEqual(obj["confirmation_status"], "confirmed")
        self.assertNotIn("schema_version", obj)
        self.assertEqual([p["pageId"] for p in obj["pages"]], ["list_page", "form_page"])
        page = obj["pages"][0]
        self.assertNotIn("name", page)
        self.assertEqual(page["path"], "/page/list-page")
        self.assertEqual(page["coverage"][0]["featureId"], "view_bills")
        self.assertEqual(page["actions"][0]["targetPageId"], "form_page")
        self.assertEqual(obj["features"][0]["acceptance"][0]["text"], "金额必须大于 0，失败保留输入。")
        self.assertEqual(obj["productAcceptance"][0]["text"], "成功后列表能看到新增账单。")
        restored = load_stage_artifacts(self.state, "ui_confirmation")
        self.assertEqual(restored["requirement_spec"], self.state["requirement_spec"])
        self.assertEqual(restored["product_plan"], self.state["product_plan"])
        self.assertNotIn("schema_version", restored["product_plan"])
        self.assertNotIn("version", restored["product_plan"])
        pages = restored["product_plan"]["pages"]
        self.assertEqual(pages[0]["path"], "/page/list-page")
        self.assertEqual(len(pages[0]["acceptance_criteria"]), 1)
        self.assertEqual(pages[1]["actions"][0]["behavior"]["steps"][1]["targetPageId"], "list_page")

    def test_page_can_cover_features_from_other_modules(self):
        """主模块由页内首个功能指定，跨模块功能确认和回读后仍保留原归属及验收。"""
        text = (MARKDOWN.replace("# 页面规划", "## 模块 `query` 账单查询\n### 功能 `search` 搜索\n"
                         "按关键词搜索。\n验收项\n- `match` 只展示匹配账单。\n# 页面规划")
                .replace("## 页面 `form_page`", "### 功能 `search` 搜索\n- 信息 `keyword` 关键词\n"
                         "- 业务操作 `filter` 筛选账单\n## 页面 `form_page`"))
        self.stream.return_value = [AIMessageChunk(content=text)]
        self.run_node("requirements")
        self.run_node("product_planning")
        self.assertFalse(self.state["requirements_confirmed"])
        self.run_node("product_planning", {"action": "confirm"})
        saved = read_prd(self.root)
        self.assertEqual(saved.text, text)
        self.assertEqual(saved.spec["app_info"]["name"], "账单")
        self.assertEqual(saved.index["pages"][0]["moduleId"], "bills")
        self.assertEqual(saved.plan["pages"][0]["module_id"], "bills")
        search = next(f for f in saved.spec["features"] if f["id"] == "search")
        self.assertEqual(search["moduleId"], "query")
        self.assertEqual(search["links"][0]["pageId"], "list_page")
        self.assertIn("【搜索】只展示匹配账单。", saved.plan["pages"][0]["acceptance_criteria"])
        self.assertEqual(saved.plan["pages"][0]["actions"][-1]["actionId"], "filter")
        with self.assertRaisesRegex(ValueError, "未定义功能"):
            compile_prd(text.replace("功能 `search` 搜索\n- 信息", "功能 `unknown` 搜索\n- 信息"))

    def test_contract_views_share_one_confirmed_file(self):
        """需求、产品变更分析沿用原字段，引用同一份确认文件。"""
        from app.services.change_contracts import load_confirmed_contract_corpus

        bundle = prepare_prd(self.root, MARKDOWN, confirmed=True)
        persist_prd(self.root, bundle, promote=True)
        corpus = load_confirmed_contract_corpus(self.root.parent)
        spec, plan = corpus.artifacts["requirement-spec"], corpus.artifacts["product-plan"]
        self.assertEqual(spec.document, bundle.spec)
        self.assertEqual(plan.document, bundle.plan)
        self.assertEqual(spec.path, self.root / PRODUCT)
        self.assertEqual(spec.path, plan.path)
        self.assertEqual(spec.artifact_sha256, plan.artifact_sha256)

    def test_edit_reextracts_both_and_stale_confirmation_waits(self):
        """旧版本不能覆盖新编辑，旧确认也不能放行。"""
        self.run_node("requirements")
        old = self.state["requirement_spec"]["sourceSha256"]
        changed = MARKDOWN.replace("大于 0", "大于 100").replace("填写金额。", "输入总金额。")
        saved = self.edit(changed, old)
        self.assertEqual(saved["artifact"]["name"], "product.md")
        self.assertEqual(Path(saved["artifact"]["path"]), self.draft / "specs/product.md")
        self.assertEqual(saved["productPlan"]["pages"][1]["goal"], "输入总金额。")
        self.assertIn("100", saved["requirementSpec"]["features"][0]["acceptance"][0]["text"])
        self.assertTrue(saved["requirementSpecDiff"]["prdChanges"])
        with self.assertRaises(ValueError):
            self.edit(MARKDOWN, old)
        self.state["reviewed_prd_sha256"] = old
        self.run_node("product_planning", {"action":"confirm"})
        self.assertFalse(self.state["requirements_confirmed"])
        self.assertFalse((self.root / PRD).exists())
        self.assertEqual(read_prd(self.draft).text, changed)
        self.stream.assert_called_once()

    def test_invalid_edit_keeps_draft_and_formal_files(self):
        """缺失验收、跨页悬空引用和重复 ID 都不能替换已校验的原稿。"""
        self.run_node("requirements")
        current = read_prd(self.draft)
        for text in [MARKDOWN.replace("验收项\n- `show` 仅显示当月账单。", ""), MARKDOWN.replace("→ `list_page`","→ `unknown`"),
                     MARKDOWN.replace("### 功能 `view_bills`", "### 功能 `add_bill`"),
                     MARKDOWN.split("# 跨页验收")[0], MARKDOWN.replace("`positive`", "")]:
            with self.subTest(text=text[-15:]), self.assertRaises(ValueError):
                self.edit(text, current.spec["sourceSha256"])
            self.assertEqual(current, read_prd(self.draft))
        self.assertFalse((self.root / PRODUCT).exists())

    def test_authorization_ambiguity_and_crlf(self):
        """权限指向组合本身，拒绝子步骤、未授权角色和多义候选。"""
        text = MARKDOWN.replace("无", TABLE).replace("\n","\r\n")
        parsed = compile_prd(text)
        self.assertEqual(parsed.index["authorizationTargets"]["operationRules"][0]["actionId"], "save")
        self.assertEqual(parsed.index["features"][0]["sourceRef"], "L7-L10")
        for wrong in ["`add_bill`", "`add_bill` → `submit`", "`bad` → `save`"]:
            with self.assertRaises(ValueError):
                compile_prd(text.replace("`add_bill` → `save`", wrong))
        with self.assertRaises(ValueError):
            compile_prd(text.replace("| `member` |", "| `member` 除外 |"))

    def test_restricted_actions_share_feature_but_not_rules(self):
        """同页同功能的两个受控操作各自保留名称、授权角色、行号和稳定规则 ID。"""
        setup_workspace(self.root.parent, authorized=True)
        pin = "| 功能操作 | `view_bills` → `pin` | `member` |"
        unpin = "| 功能操作 | `view_bills` → `unpin` | `member` |"
        text = MARKDOWN.replace("账单明细", "账单明细\n- 业务操作 `pin` 置顶账单，显示在首行\n- 业务操作 `unpin` 取消置顶，恢复排序")
        text = text.replace("无", TABLE.rsplit("\n", 1)[0] + "\n" + pin + "\n" + unpin)
        self.stream.return_value = [AIMessageChunk(content=text)]
        self.run_node("requirements")
        self.run_node("product_planning", {"action": "confirm"})
        self.assertTrue(self.state["requirements_confirmed"])
        saved = read_prd(self.root)
        rules = saved.spec["authorization_requirements"]["restrictedOperations"]
        targets = saved.plan["authorizationTargets"]["operationRules"]
        self.assertEqual([r["name"] for r in rules], ["置顶账单", "取消置顶"])
        self.assertEqual([r["sourceRefs"] for r in rules],
                         [[f"L{text.splitlines().index(row) + 1}"] for row in (pin, unpin)])
        self.assertEqual([r["defaultGrantedRoleIds"] for r in rules], [["member"], ["member"]])
        self.assertEqual([t["actionId"] for t in targets], ["pin", "unpin"])
        self.assertEqual([t["ruleId"] for t in targets], [r["ruleId"] for r in rules])
        self.assertNotEqual(rules[0]["ruleId"], rules[1]["ruleId"])
        reordered = compile_prd(text.replace(pin + "\n" + unpin, unpin + "\n" + pin))
        self.assertEqual(reordered.plan["authorizationTargets"]["operationRules"], targets[::-1])
        with self.assertRaisesRegex(ValueError, "权限规则重复"):
            compile_prd(text.replace(unpin, pin))

    def test_permission_identity_uses_resolved_target(self):
        """省略唯一操作和显式引用指向同一目标，页面访问仍按页面判重。"""
        text = MARKDOWN.replace("账单明细", "账单明细\n- 业务操作 `export` 导出账单")
        header = TABLE.rsplit("\n", 1)[0]
        implicit = "| 功能操作 | `view_bills` | `member` |"
        explicit = "| 功能操作 | `view_bills` → `export` | `member` |"
        page = "| 页面访问 | `list_page` | `member` |"
        for rows in ((implicit, explicit), (page, page)):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "权限规则重复"):
                compile_prd(text.replace("无", "\n".join((header, *rows))))

    def test_permission_action_ids_are_page_scoped(self):
        """跨页同名操作可分别授权，同一功能和操作仍无法唯一确定页面时拒绝绑定。"""
        row = "| 功能操作 | `view_bills` → `save` | `member` |"
        text = MARKDOWN.replace("账单明细", "账单明细\n- 业务操作 `save` 保存筛选条件")
        result = compile_prd(text.replace("无", TABLE + "\n" + row))
        targets = result.plan["authorizationTargets"]["operationRules"]
        self.assertEqual([(t["pageId"], t["actionId"]) for t in targets],
                         [("form_page", "save"), ("list_page", "save")])
        self.assertNotEqual(targets[0]["ruleId"], targets[1]["ruleId"])
        ambiguous = MARKDOWN.replace("页面跳转 `open_form`", "页面跳转 `save`")
        with self.assertRaisesRegex(ValueError, "无法唯一绑定"):
            compile_prd(ambiguous.replace("无", TABLE))

    def test_partial_writes_cannot_overwrite_joint_draft(self):
        """单独提供一份残缺的视图时，原稿和验收索引都不能被覆盖。"""
        from app.workspace.product_plan_documents import write_product_plan_documents, write_confirmed_product_plan_documents
        from app.workspace.spec_documents import write_requirement_spec_draft_document
        self.run_node("requirements")
        current = read_prd(self.draft)
        for writer in (write_product_plan_documents, write_requirement_spec_draft_document):
            with self.assertRaisesRegex(ValueError, "不能单独写入"):
                writer(self.state, {"pages": []})
            self.assertEqual(read_prd(self.draft), current)
        with self.assertRaisesRegex(ValueError, "不能单独写入"):
            write_confirmed_product_plan_documents(self.state, {**current.plan, "confirmation_status": "confirmed"})
        self.assertFalse((self.root / PRODUCT).exists())

    def test_index_difference_does_not_block_confirmation(self):
        """原稿未变时，索引中的验收文字差异不阻断确认，正式版仍以原稿为准。"""
        self.run_node("requirements")
        self.run_node("product_planning")
        file = self.draft / PRODUCT
        index = json.loads(file.read_bytes())
        index["features"][0]["acceptance"][0]["text"] = "金额必须大于 1。"
        file.write_bytes(json.dumps(index).encode("utf-8"))

        self.run_node("product_planning", {"action": "confirm"})
        self.assertTrue(self.state["requirements_confirmed"])
        self.stream.assert_called_once()
        saved = json.loads((self.root / PRODUCT).read_bytes())
        self.assertEqual(saved["features"][0]["acceptance"][0]["text"], "金额必须大于 0，失败保留输入。")

    def test_linked_draft_directory_cannot_redirect_writes(self):
        """跨目录链接不能把需要联合保存的原文或索引写到工作区外。"""
        with tempfile.TemporaryDirectory() as other:
            try:
                self.draft.symlink_to(other, target_is_directory=True)
            except (NotImplementedError, OSError):
                self.skipTest("主机未允许创建目录链接")
            with self.assertRaisesRegex(ValueError, "固定位置"):
                persist_prd(self.root, prepare_prd(self.root, MARKDOWN))
            self.assertEqual(list(Path(other).iterdir()), [])

    def test_rollback(self):
        """正式索引提交失败时复原所有文件，保留可重试草稿。"""
        self.run_node("requirements")
        from app.workspace.prd_documents import _replace
        def fail_one(path, data):
            """只拦截产品正式文件。"""
            if path == self.root / PRODUCT:
                raise OSError("未能写入")
            _replace(path, data)
        with patch("app.workspace.prd_documents._replace", side_effect=fail_one), self.assertRaises(OSError):
            self.run_node("product_planning", {"action": "confirm"})
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)
        self.assertFalse((self.root / PRODUCT).exists())

    def test_without_checkpoint_restores_the_first_joint_draft(self):
        """没有检查点和正式版时，仍能恢复同一个确认门，缺少索引不能拼接旧版。"""
        from app.services.planning_recovery_facts import read_planning_document_facts
        self.run_node("requirements")
        facts = read_planning_document_facts(self.state["workspace"])
        self.assertTrue(facts.waiting)
        self.assertEqual(facts.node, "requirement_document_review")
        self.assertEqual(facts.values["requirement_spec"]["sourceSha256"], self.state["requirement_spec"]["sourceSha256"])
        self.assertEqual(facts.values["product_plan_path"], str(self.draft / PRD))
        (self.draft / PRODUCT).rename(self.draft / "specs/partial")
        with self.assertRaisesRegex(ValueError, "索引不完整"):
            read_planning_document_facts(self.state["workspace"])
        self.stream.assert_called_once()

    def test_truncation_keeps_raw_output_outside_the_confirmation_gate(self):
        """即使尾部碰巧能被解析，模型报告长度截断也必须保留原稿并阻断。"""
        self.stream.return_value = [AIMessageChunk(content=MARKDOWN, response_metadata={"finish_reason": "length"})]
        with self.assertRaisesRegex(ValueError, "截断"):
            self.run_node("requirements")
        self.assertEqual((self.draft / "specs/product.rejected.md").read_bytes(), MARKDOWN.encode())
        for path in (PRODUCT, PRD):
            self.assertFalse((self.draft / path).exists())

    def test_changed_page_link_and_deleted_page_are_visible(self):
        """下一迭代即便已清空计划，也能用原稿识别页面删除、承接变化和验收原文变化。"""
        old = MARKDOWN.replace("# 权限要求", "## 页面 `audit_page` 账单核对\n复核记录。\n"
                               "### 功能 `view_bills` 查看账单\n- 信息 `review` 查看明细\n# 权限要求")
        formal = prepare_prd(self.root, old, confirmed=True)
        persist_prd(self.root, formal, promote=True)
        self.model.bind_tools.return_value.invoke.return_value = revision_message(
            (old[old.index("## 页面 `audit_page`"):old.index("# 权限要求")], ""))
        self.run_node("requirements")
        self.stream.assert_not_called()
        self.run_node("product_planning")
        changes = self.state["requirement_spec_diff"]["prdChanges"]
        self.assertTrue(any("删除" in x and "audit_page" in x for x in changes))
        self.assertEqual(self.state["product_plan"]["pages"][-1]["_change_status"], "deleted")
        self.assertEqual(self.state["requirement_spec_diff"]["pages"][-1]["_change_status"], "deleted")
        self.assertEqual(read_prd(self.root).text, old)
        self.run_node("product_planning", {"action": "confirm"})
        self.assertEqual(read_prd(self.root).plan["pages"][-1]["_change_status"], "deleted")
        self.assertEqual(len(read_prd(self.root).index["pages"]), 2)

    def test_ask_then_generate(self):
        """澄清回答带有确认字样也必须重新展示合并原稿。"""
        call = {"name": "ask_user", "id": "q", "args": {"questions":[
            {"header": "范围", "question": "谁能记账？", "type": "text", "id": "reader"}]}}
        self.stream.side_effect = [[AIMessageChunk(content="",tool_calls=[call])],[AIMessageChunk(content=MARKDOWN)]]
        self.run_node("requirements")
        self.assertEqual(self.state["requirement_spec"]["confirmation_status"],"pending_user_input")
        self.assertFalse((self.draft / PRD).exists())
        self.run_node("requirements", {"action":"answer","answers":{"reader":"确认家庭成员"}})
        self.run_node("product_planning")
        self.assertIn("确认家庭成员", self.stream.call_args.args[0])
        self.assertFalse(self.state["requirements_confirmed"])
        self.assertEqual(self.stream.call_count, 2)

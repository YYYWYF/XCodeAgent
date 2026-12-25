"""首稿组装与授权边界回归，覆盖简写、结构纠错、歧义、修订和正式确认隔离。"""

from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from langchain_core.messages import AIMessage

from app.agents.main.prd_generation_repair import inspect_candidate
from app.graph.nodes.merged_prd import generate_document
from app.services.application_config import read_application_config
from app.services.authorization_manifest import compile_authorization_resources
from app.services.prd_action_draft import binding_choices
from app.services.prd_diagnostics import can_edit
from app.services.prd_draft import assemble_prd
from app.services.prd_grants import GrantIssue
from app.services.prd_repair import protect_changes
from app.services.prd_repair_draft import RepairDraft
from app.workspace.prd_documents import PRD, PRODUCT, compile_prd, persist_prd, prepare_prd, read_prd
from tests.test_merged_prd import MARKDOWN, revision_message, setup_workspace
from tests.test_prd_generation import chunk


BRIEF = """# 产品概述
员工提交报销，主管查看汇总。
# 业务参与者
- `employee` 员工：提交
- `leader` 主管：查看
# 功能需求
## 模块 报销
### 功能 填报
输入金额。
验收项
1. 验收`employee` 金额大于 0。
2. 验收：`employee` 金额超过 1000 元必须有凭证。
### 功能 `stats` 查看统计
显示汇总。
验收项
- 验收 主管可以查看汇总。
# 页面规划
## 页面 报销单
填写报销。
### 功能 填报
1. 信息 金额：报销金额
2. 操作 `save` 保存报销
   - 需确认
   - 成功后：返回报销单并刷新
   - 失败后：保留输入
## 页面 `reports` 统计页
查看报销汇总。
### 查看统计
- 信息 `info_1` 报销总额
# 权限要求
- 页面 报销单：员工
- 统计页：主管
- 操作 报销单 → 保存报销：员工
# 业务流程
用户进入报销单并提交。
# 跨页验收
- 场景 `employee` 提交后，主管可以查看统计。"""


class AssemblyTests(TestCase):
    """模型简写只能进入首稿，严格文档和后续授权编译保持同一份业务语义。"""

    def setUp(self):
        """准备独立应用，不访问真实模型。"""
        work = TemporaryDirectory(prefix="业务组装 ")
        self.addCleanup(work.cleanup)
        self.root = setup_workspace(work.name, authorized=True)
        self.state = dict(workspace=work.name, workflow_scope="application_planning", request="报销管理")

    def inspect(self, text):
        """走与正式生成相同的校验入口。"""
        bundle, errors = inspect_candidate(self.root, RepairDraft(text, text, ""))
        self.assertEqual(errors, [])
        return bundle

    def test_catalog_is_deterministic_and_round_trips(self):
        """检查前向预留、重复运行、CRLF 和原文引用，避免编号吞掉角色和数值。"""
        text = BRIEF.replace("\n", "\r\n")
        doc = self.inspect(text)
        self.assertEqual(doc.text, assemble_prd(text))
        self.assertEqual(doc.text, assemble_prd(doc.text))
        self.assertNotIn("\n", doc.text.replace("\r\n", ""))
        self.assertIn("`info_2` 金额", doc.text)
        self.assertEqual(doc.index["features"][0]["acceptance"][1]["text"], "`employee` 金额超过 1000 元必须有凭证。")
        self.assertIn("`employee` 提交后", doc.index["productAcceptance"][0]["text"])
        self.assertEqual(doc.index["pages"], compile_prd(doc.text, menus=doc.index["menus"]).index["pages"])
        self.assertFalse((self.root / PRD).exists())

    def test_combination_and_manifest(self):
        """检查确认标记和失败处理，再用真实资源编译检查角色没有扩大。"""
        doc = self.inspect(BRIEF)
        first = doc.index["pages"][0]
        action = first["actions"][0]
        self.assertTrue(action["requiresConfirmation"])
        self.assertEqual([s["type"] for s in action["steps"]], ["business", "navigation"])
        self.assertEqual(action["steps"][1]["targetPageId"], first["pageId"])
        self.assertIn("失败后保留输入", doc.text)
        self.assertIn("返回报销单并刷新", doc.text)
        manifest = compile_authorization_resources(doc.spec, doc.plan, application_config=read_application_config(self.root.parent))
        actual = {row["roleSeedKey"]: set(row["resourceKeys"])
                  for row in manifest["defaultRoleAuthorization"]["roleResourceGrants"]}
        self.assertEqual(actual, {"employee": {"page_1", "page_1_save"}, "leader": {"reports"}})

    def test_successful_modal_outcome_is_not_page_navigation(self):
        """成功后打开当前页弹窗应保留为业务结果，未声明的页面跳转仍需拒绝。"""
        raw = BRIEF.replace("   - 成功后：返回报销单并刷新", "   - 成功后：打开报销结果弹窗，展示申请编号")
        doc = self.inspect(raw)
        action = doc.index["pages"][0]["actions"][0]
        self.assertEqual(action["type"], "business")
        self.assertTrue(action["requiresConfirmation"])
        self.assertFalse(action.get("steps"))
        self.assertIn("- 业务操作 `save` 需确认 保存报销", doc.text)
        self.assertIn("成功后打开报销结果弹窗，展示申请编号", doc.text)
        self.assertIn("失败后保留输入", doc.text)
        unresolved = raw.replace("打开报销结果弹窗，展示申请编号", "打开未声明页面")
        bundle, errors = inspect_candidate(self.root, RepairDraft(unresolved, unresolved, ""))
        self.assertIsNone(bundle)
        self.assertTrue(any("操作格式无效" in error for error in errors))

    def test_only_unequivocal_step_can_authorize_parent(self):
        """只允许唯一写入加成功跳转映射到组合，不能把多步审批合并授权。"""
        steps = "  1. 业务操作 `submit` 保存，失败保留输入\n  2. 页面跳转 `back` 仅成功后返回 → `list_page`"
        raw = MARKDOWN.replace("无", "- 功能操作 `add_bill` → `submit`：成员")
        self.assertIn("`add_bill` → `save`", self.inspect(raw).text)
        for changed in (steps.replace("保存，", "需确认 保存，"), steps.replace("仅成功后", "未成功后"),
                        steps.replace("  2.", "  2. 业务操作 `approve` 审批\n  3.")):
            with self.subTest(changed=changed), self.assertRaises(GrantIssue):
                assemble_prd(raw.replace(steps, changed))

    def test_readonly_and_conflicts(self):
        """同一只读权限只保留已有页面规则，缺失或冲突时不能自动授予页面。"""
        duplicate = BRIEF.replace("# 业务流程", "- 功能操作 `stats`：主管\n- 页面 统计页：主管\n# 业务流程")
        self.assertEqual(self.inspect(duplicate).text, self.inspect(BRIEF).text)
        for text in (duplicate.replace("`stats`：主管", "`stats`：员工"),
                     duplicate.replace("`stats`：主管", "`stats`：未知"),
                     duplicate.replace("- 统计页：主管\n", "").replace("- 页面 统计页：主管\n", ""),
                     duplicate.replace("- 页面 统计页：主管", "- 页面 统计页：员工"),
                     BRIEF.replace("保存报销：员工", "保存报销：除主管外"),
                     BRIEF.replace("`leader` 主管", "`leader` 员工"),
                     BRIEF.replace("保存报销：员工", "：员工")):
            with self.subTest(text=text[-129:]), self.assertRaises(GrantIssue):
                assemble_prd(text)

    def test_name_ambiguity_does_not_create_a_grant(self):
        """同名操作要求页面限定，只有上下文唯一的操作允许进入草稿。"""
        raw = BRIEF.replace("- 信息 `info_1` 报销总额", "- 信息 `info_1` 报销总额\n- 操作 `store` 保存报销")
        self.assertEqual(len(self.inspect(raw).index["permissionRules"]), 3)
        with patch("app.agents.main.merged_prd.create_chat_model") as model:
            model.return_value.bind_tools.return_value.stream.return_value = chunk(raw.replace("报销单 → 保存报销", "保存报销"))
            result = generate_document(self.state)
            self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_input")
            self.assertFalse(result["requirements_confirmed"])
            self.assertFalse((self.root / "drafts" / PRODUCT).exists())
            model.return_value.bind_tools.return_value.invoke.assert_not_called()

    def test_generic_actor_only_when_application_and_document_agree(self):
        """原稿明示用户操作、无权限且平台关闭授权时才能从业务流程提取用户。"""
        raw = MARKDOWN.replace("`member` 成员：管理账单", "无：未指定业务角色").replace("1. 进入表单", "1. 用户进入表单")
        self.assertIn("`user` 用户", assemble_prd(raw, generic=True))
        self.assertNotIn("`user` 用户", assemble_prd(raw))
        self.assertNotIn("`user` 用户", assemble_prd(raw.replace("用户进入", "进入"), generic=True))
        self.assertNotIn("`user` 用户", assemble_prd(raw.replace("\n无\n", "\n- 页面 账单列表：用户\n"), generic=True))
        self.assertIsNone(inspect_candidate(self.root, RepairDraft(raw, raw, ""))[0])

    def test_coverage_only_moves_evidenced_action(self):
        """未承接功能在原有操作中直接点名时补标题，不添加第二个动作。"""
        raw = MARKDOWN.replace("### 功能 `add_bill` 新增账单\n- 页面跳转", "- 业务操作 `add` 新增账单\n- 页面跳转")
        raw = raw.replace("# 页面规划", "### 功能 `send` 提交预订\n提交预订。\n验收项\n- `sent` 已提交。\n# 页面规划")
        raw = raw.replace("## 页面 `form_page`", "- 业务操作 `send_order` 提交预订信息及预订人数。\n## 页面 `form_page`")
        doc = self.inspect(raw)
        self.assertEqual(doc.text.count("`send_order`"), 1)
        self.assertIn("### 功能 `send` 提交预订\n- 业务操作 `send_order`", doc.text)
        self.assertEqual(assemble_prd(raw, first=False), raw)

    def test_coverage_preserves_page_scoped_authorization(self):
        """按页面和顶层操作授权时可恢复漏写的功能标题，不能改变原授权范围。"""
        text = MARKDOWN.replace("# 页面规划", "### 功能 `void` 作废订单\n作废。\n验收项\n- `stop` 已作废。\n# 页面规划")
        text = text.replace("- 信息 `records` 账单明细", "- 信息 `records` 账单明细\n- 操作 `cancel` 作废订单：作废\n  - 需确认")
        text = text.replace("无", "- 操作 `list_page` → `cancel`：`member`")
        doc = self.inspect(text)
        self.assertEqual(doc.index["permissionRules"][0]["featureId"], "void")
        self.assertEqual(doc.index["permissionRules"][0]["defaultGrantedRoleIds"], ["member"])
        rule = doc.index["authorizationTargets"]["operationRules"][0]
        self.assertEqual((rule["pageId"], rule["actionId"]), ("list_page", "cancel"))
        wrong = text.replace("操作 `list_page`", "功能操作 `view_bills`")
        self.assertNotIn("### 功能 `void` 作废订单\n- 业务操作", assemble_prd(wrong))

    def test_model_can_only_insert_existing_heading_at_allowed_position(self):
        """受限结构修复仅接纳已出现的功能和操作，不能改数字、替换授权或跨页移位。"""
        heading = "### 功能 `send` 提交预订"
        source = MARKDOWN.replace("# 页面规划", heading + "\n提交预订。\n验收项\n- `sent` 已提交。\n# 页面规划")
        action = "- 业务操作 `book` 用户点击提交预订完成登记"
        anchor = "- 信息 `records` 账单明细"
        source = source.replace(anchor, anchor + "\n" + action)
        issues = ["L1: 未承接功能 ['send']"]
        choices = binding_choices(source, issues)
        after = source.replace(action, heading + "\n" + action)
        protect_changes(source, after, issues, placements=choices)
        for bad in (after.replace("大于 0", "大于 100"), source.replace(action, heading.replace("send", "new") + "\n" + action)):
            with self.assertRaises(ValueError):
                protect_changes(source, bad, issues, placements=choices)
        with patch("app.agents.main.merged_prd.create_chat_model") as model:
            editor = model.return_value.bind_tools.return_value
            editor.stream.return_value = chunk(source)
            editor.invoke.return_value = revision_message((action, heading + "\n" + action))
            self.assertFalse(generate_document(self.state)["requirements_confirmed"])
            editor.invoke.assert_called_once()
            self.assertEqual(read_prd(self.root / "drafts").text, after)

    def test_duplicate_requires_verdict_and_preserves_authorization(self):
        """同 ID 的动作只能按固定候选合并，模型否决或试图附加修改则仍需人工澄清。"""
        raw = MARKDOWN.replace("# 页面规划", "### 功能 `void` 作废订单\n作废。\n验收项\n- `stop` 已作废。\n# 页面规划")
        anchor = "- 信息 `records` 账单明细"
        raw = raw.replace(anchor, anchor + "\n- 操作 `cancel` 作废订单：发起作废\n  - 需确认\n  - 成功后：订单已作废"
                          "\n### 功能 `void`\n- 操作 `cancel` 作废订单：确认后将订单作废")
        raw = raw.replace("无", "- 操作 `list_page` → `cancel`：`member`")
        with patch("app.agents.main.merged_prd.create_chat_model") as model:
            editor = model.return_value.bind_tools.return_value
            for args in ({"same_action": False}, {"same_action": True, "edit": "删除授权"}, {"same_action": True}):
                editor.stream.return_value = chunk(raw)
                editor.invoke.return_value = AIMessage(content="", tool_calls=[
                    {"name": "ReviewPrdDuplicate", "args": args, "id": "check"}])
                result = generate_document(self.state)
                self.assertFalse(result["requirements_confirmed"])
                if args != {"same_action": True}:
                    self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_input")
                    self.assertFalse((self.root / "drafts" / PRODUCT).exists())
            doc = read_prd(self.root / "drafts")
            self.assertIn("发起作废", doc.text)
            self.assertIn("确认后将订单作废", doc.text)
            self.assertTrue(doc.index["pages"][0]["actions"][0]["requiresConfirmation"])
            self.assertEqual(doc.index["permissionRules"][0]["defaultGrantedRoleIds"], ["member"])
            self.assertEqual(doc.index["authorizationTargets"]["operationRules"][0]["actionId"], "cancel")

    def test_relocates_page_lead_info_bullets_under_first_feature_without_moving_actions(self):
        """首稿在页面目标后直接写的全页级 `- 信息` 自动归位到首个功能下；未归属 `- 操作` 仍严格拒绝。"""
        anchor = "## 页面 `list_page` 账单列表\n页面目标：查看当月账单。\n### 功能 `view_bills` 查看账单"
        with_lead_info = MARKDOWN.replace(
            anchor,
            "## 页面 `list_page` 账单列表\n页面目标：查看当月账单。\n\n- 信息 页面结构：顶栏高 58px，右侧抽屉宽 392px。\n\n### 功能 `view_bills` 查看账单",
        )
        self.assertNotEqual(with_lead_info, MARKDOWN)
        assembled = assemble_prd(with_lead_info, first=True)
        bundle = prepare_prd(self.root, assembled)
        self.assertIn("顶栏高 58px，右侧抽屉宽 392px", bundle.text)
        list_page = next(p for p in bundle.plan["pages"] if p["pageId"] == "list_page")
        self.assertTrue(any("58px" in str(item.get("description") or "") for item in list_page["information_items"]))

        with_lead_action = MARKDOWN.replace(
            anchor,
            "## 页面 `list_page` 账单列表\n页面目标：查看当月账单。\n\n- 操作 `stray_act` 导出：导出全部账单。\n\n### 功能 `view_bills` 查看账单",
        )
        with self.assertRaisesRegex(ValueError, "缺少说明或说明中存在未归属条目"):
            prepare_prd(self.root, assemble_prd(with_lead_action, first=True))

    def test_normalizes_bare_acceptance_prose_arrow_and_dialog_confirmation(self):
        """首稿中省略 `验收项` 标题、业务说明误用 `→` 及“打开弹窗，确认后”可确定性规范通过，真实非法跳转仍拒绝。"""
        bare = (
            MARKDOWN
            .replace("验收项\n- `positive` 金额大于 0，失败保留输入。", "验收 金额大于 0，失败保留输入。")
            .replace("- 信息 `records` 账单明细",
                     "- 信息 `records` 账单明细\n"
                     "- 操作 `export_json` 导出 JSON：点击导出卡片 → 生成账单 JSON 文件\n"
                     "- 操作 `add_seg` 新增分段：点击新增打开弹窗，确认后追加分段并刷新")
        )
        bundle = prepare_prd(self.root, assemble_prd(bare, first=True))
        self.assertIn("验收项\n- `", bundle.text)
        list_page = next(p for p in bundle.plan["pages"] if p["pageId"] == "list_page")
        by_id = {a["actionId"]: a for a in list_page["actions"]}
        self.assertIn("export_json", by_id)
        self.assertTrue(by_id["add_seg"].get("requiresConfirmation"))

        # 箭头右侧是反引号页面 ID 但目标不存在时，仍按严格跳转校验拒绝。
        bad_jump = MARKDOWN.replace(
            "- 信息 `records` 账单明细",
            "- 信息 `records` 账单明细\n- 操作 `broken_nav` 查看详情 → `missing_page`",
        )
        with self.assertRaisesRegex(ValueError, "不存在"):
            prepare_prd(self.root, assemble_prd(bad_jump, first=True))

    def test_normalizes_hyphen_prefixed_numbered_combo_steps(self):
        """首稿在 `- 组合操作` 下写成 `  - 1. 业务操作` / `  - 2. 页面跳转` 时自动规范为有序步骤并补齐步骤 ID。"""
        mixed = MARKDOWN.replace(
            "  1. 业务操作 `submit` 保存，失败保留输入\n  2. 页面跳转 `back` 仅成功后返回 → `list_page`",
            "  - 1. 业务操作 保存，失败保留输入\n  - 2. 页面跳转 仅成功后返回 → `list_page`",
        )
        bundle = prepare_prd(self.root, assemble_prd(mixed, first=True))
        form_page = next(p for p in bundle.plan["pages"] if p["pageId"] == "form_page")
        save_action = next(a for a in form_page["actions"] if a["actionId"] == "save")
        self.assertEqual(save_action["behavior"]["type"], "sequence")
        self.assertEqual(len(save_action["behavior"]["steps"]), 2)

    def test_explicit_confirmation_and_named_navigation(self):
        """只转换明确的确认前置条件；导航按唯一页面名称定位，负向条件不被改成确认。"""
        raw = MARKDOWN.replace(
            "- 页面跳转 `open_form` 进入表单 → `form_page`",
            "- 跳转 `open_form` 进入账单表单\n- 操作 `withdraw` 撤回：二次确认后执行撤回。")
        actions = self.inspect(raw).index["pages"][0]["actions"]
        self.assertEqual(actions[0]["targetPageId"], "form_page")
        self.assertTrue(actions[1]["requiresConfirmation"])
        no = raw.replace("二次确认后执行撤回", "无需二次确认，可直接撤回")
        self.assertNotIn("`withdraw` 需确认", assemble_prd(no))

    def test_numbered_labels_and_nested_confirmation(self):
        """编号出现在项目符号后或类型后均可识别，确认只在顶层保留一次。"""
        raw = BRIEF.replace("1. 验收", "- 1. 验收：").replace("1. 信息 ", "- 信息1 ").replace(
            "2. 操作 `save` 保存报销", "- 操作2 `save` 保存报销：确认后提交报销")
        doc = self.inspect(raw)
        action = doc.index["pages"][0]["actions"][0]
        self.assertTrue(action["requiresConfirmation"])
        self.assertFalse(any(s.get("requiresConfirmation") for s in action["steps"]))
        self.assertIn("`employee` 金额大于 0", doc.text)
        self.assertEqual(doc.index["permissionRules"][-1]["defaultGrantedRoleIds"], ["employee"])

    def test_no_invented_acceptance_for_undocumented_writes(self):
        """仅逐字复用简单展示事实，不允许格式修复凭空增设写入结果。"""
        old = "按月查看。\n验收项\n- `show` 仅显示当月账单。"
        read = MARKDOWN.replace(old, "展示当月的账单列表。")
        self.assertEqual(self.inspect(read).index["features"][1]["acceptance"][0]["text"], "展示当月的账单列表。")
        unknown = MARKDOWN.replace(old, "修改选中的账单。")
        bundle, issues = inspect_candidate(self.root, RepairDraft(unknown, unknown, ""))
        self.assertIsNone(bundle)
        self.assertFalse(can_edit(unknown, issues))

    def test_unique_result_pair_under_adjacent_feature(self):
        """保存和结果对分散到相邻功能时要求同名，保留目标、失败行为和原来页面的信息。"""
        raw = MARKDOWN.replace("- 信息 `records` 账单明细", "- 信息 `records` 账单明细\n- 操作 `add` 新增账单：录入")
        raw = raw.replace("- 页面跳转 `open_form` 进入表单 → `form_page`",
                          "- 信息 结果：录入结果\n- 成功后：进入账单表单 → `form_page`\n- 失败后：保留金额")
        doc = self.inspect(raw)
        page = doc.index["pages"][0]
        self.assertEqual(page["coverage"][1]["actionIds"], ["add"])
        self.assertEqual(page["actions"][0]["steps"][1]["targetPageId"], "form_page")
        self.assertIn("保留金额", doc.text)
        mismatch = raw.replace("`add` 新增账单：", "`add` 删除账单：")
        self.assertIn("- 成功后：进入账单表单", assemble_prd(mismatch))

    def test_state_flow_reuses_existing_information_only_with_evidence(self):
        """只有多项变更和状态展示在同一处才复用，不能靠功能名称虚构页面承接。"""
        raw = MARKDOWN.replace("# 页面规划", "### 功能 `flow` 账单状态流转\n按规则流转。\n验收项\n- `rule` 不允许越级。\n# 页面规划")
        raw = raw.replace("- 信息 `records` 账单明细", "- 信息 `records` 账单明细和当前状态\n"
                         "- 业务操作 `check` 复核并更新账单状态\n- 业务操作 `close` 关闭并更新账单状态")
        doc = self.inspect(raw)
        self.assertIn("### 功能 `flow` 账单状态流转\n- 复用信息 `records`", doc.text)
        self.assertEqual(len(doc.index["pages"][0]["actions"]), 3)
        self.assertNotIn("复用信息", assemble_prd(raw.replace("复核并更新账单状态", "复核")))
        moves = raw.replace("复核并更新账单状态", "账单复核并进入已复核状态")
        self.assertIn("复用信息", self.inspect(moves).text)
        updated = moves.replace("账单复核并进入已复核状态", "将待审状态账单复核为已复核状态")
        self.assertIn("复用信息", self.inspect(updated).text)
        self.assertNotIn("复用信息", assemble_prd(moves.replace("并进入", "但不能进入")))

    def test_named_view_only_redundancy_needs_matching_page(self):
        """按页面引用只读功能时，同一页面授权和完全相同的获权角色缺一不可。"""
        raw = BRIEF.replace("# 业务流程", "- 操作 `reports` → `stats`：主管\n# 业务流程")
        self.assertEqual(self.inspect(raw).text, self.inspect(BRIEF).text)
        with self.assertRaises(GrantIssue):
            assemble_prd(raw.replace("`stats`：主管", "`stats`：员工"))

    def test_unrestricted_variant_requires_config_and_whole_section(self):
        """应用未启用授权且整节只有无明确限制时才可规范空标记。"""
        raw = MARKDOWN.replace("\n无\n", "\n无明确限制。\n")
        self.assertEqual(assemble_prd(raw, generic=True), MARKDOWN)
        self.assertIn("无明确限制。", assemble_prd(raw))
        mixed = raw.replace("无明确限制。", "无明确限制。\n- 页面 账单列表：成员")
        self.assertIn("无明确限制。", assemble_prd(mixed, generic=True))

    def test_confirmation_in_sentence_and_after_refresh(self):
        """弹出确认和确认后刷新均保留确认，条件句不能当作无条件确认。"""
        ref = "- 信息 `records` 账单明细"
        raw = MARKDOWN.replace(ref, ref + "\n- 操作 `undo` 撤回：弹出二次确认，确认后完成撤回。\n"
                               "- 操作 `cancel` 取消：发起取消并在确认后刷新账单列表\n"
                               "  - 需确认\n  - 成功后：刷新当前账单列表 → `list_page`")
        actions = self.inspect(raw).index["pages"][0]["actions"]
        self.assertTrue(all(a["requiresConfirmation"] for a in actions[:2]))
        self.assertFalse(any(s.get("requiresConfirmation") for s in actions[1]["steps"]))
        self.assertNotIn("`undo` 需确认", assemble_prd(raw.replace("弹出", "当逾期时弹出")))

    def test_repeated_feature_never_moves_across_an_action(self):
        """只跨纯信息段收回同页、同功能的独立操作，保留作用域及业务操作的顺序。"""
        ref = "### 功能 `add_bill` 新增账单\n- 页面跳转 `open_form` 进入表单 → `form_page`"
        raw = MARKDOWN.replace(ref, "### 功能 `add_bill` 新增账单\n- 信息 `entry` 入口\n"
                               "### 功能 `view_bills`\n- 操作 `filter` 筛选当月账单")
        first = self.inspect(raw).index["pages"][0]
        self.assertEqual(first["coverage"][0]["actionIds"], ["filter"])
        unsafe = raw.replace("- 信息 `entry` 入口", "- 操作 `submit` 提交")
        self.assertEqual(assemble_prd(unsafe).count("### 功能 `view_bills`"), 3)

    def test_unknown_id_is_not_a_format_repair(self):
        """已有合法编号但没有定义的页面引用不交给排版编辑器反复修复。"""
        raw = MARKDOWN.replace("### 功能 `view_bills` 查看账单\n- 信息", "### 功能 `unknown`\n- 信息")
        bundle, issues = inspect_candidate(self.root, RepairDraft(raw, raw, ""))
        self.assertIsNone(bundle)
        self.assertFalse(can_edit(raw, issues))

    def test_numbered_outcome_binds_only_to_immediate_parent(self):
        """连续编号的成功结果归到上一项操作，不能跨越空行或跳号。"""
        raw = MARKDOWN.replace("- 页面跳转 `open_form` 进入表单 → `form_page`",
                               "1. 操作 `open_form` 开单：发起开单并进行二次确认。\n2. 成功后：进入表单 → `form_page`")
        action = self.inspect(raw).index["pages"][0]["actions"][0]
        self.assertTrue(action["requiresConfirmation"])
        self.assertEqual(action["steps"][1]["targetPageId"], "form_page")
        self.assertIn("3. 成功后", assemble_prd(raw.replace("2. 成功后", "3. 成功后")))
        self.assertIn("2. 成功后", assemble_prd(raw.replace("2. 成功后", "\n2. 成功后")))
        self.assertNotIn("`open_form` 需确认", assemble_prd(raw.replace("并进行", "且仅逾期时进行")))

    def test_unresolved_page_does_not_recommend_rewriting_intents(self):
        """首稿有其他结构错误时不误报表格格式，补好页面仍核验角色。"""
        raw = BRIEF.replace("### 查看统计", "### 功能 `unknown`")
        doc, issues = inspect_candidate(self.root, RepairDraft(raw, raw, ""))
        self.assertIsNone(doc)
        self.assertTrue(any("功能标题" in error for error in issues))
        self.assertFalse(any("权限表外" in error for error in issues))
        with self.assertRaises(GrantIssue):
            assemble_prd(BRIEF.replace("统计页：主管", "统计页：访客"))

    def test_revision_reuses_identity_after_label_change(self):
        """修订只修改名称，不重新编号或移动已经绑定的页面和操作。"""
        doc = self.inspect(BRIEF)
        pending = persist_prd(self.root, doc)
        state = {**self.state, **pending, "application_planning_interaction": {"action": "revise", "request": "修改页面名称"}}
        with patch("app.agents.main.merged_prd.create_chat_model") as model:
            editor = model.return_value.bind_tools.return_value
            editor.invoke.return_value = revision_message(("## 页面 `reports` 统计页", "## 页面 `reports` 汇总页"))
            self.assertFalse(generate_document(state)["requirements_confirmed"])
        new = read_prd(self.root / "drafts")
        for key in ("pages", "features", "permissionRules", "authorizationTargets"):
            self.assertEqual(doc.index[key], new.index[key])
        self.assertFalse((self.root / PRD).exists())

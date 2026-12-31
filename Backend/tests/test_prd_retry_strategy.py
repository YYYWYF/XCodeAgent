"""通过原有编译与确认节点检查修复边界、显式升级和重启恢复。"""

import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from langchain_core.messages import AIMessage

from app.agents.main.prd_completeness import review_business
from app.agents.main.prd_generation_repair import RepairSession, inspect_candidate
from app.agents.main.prd_retry import choose
from app.graph.nodes.merged_prd import generate_document, review_document
from app.services.planning_retry_strategy import next_retry
from app.services.prd_repair_draft import RepairDraft, _failed, prepare_repair_retry
from app.services.prd_repair_issues import diagnose
from app.services.retry_guidance import RetryGuidance, bind_retry_guidance
from app.workspace.prd_documents import PRD, REJECTED_PRD, prepare_prd, read_prd
from tests.test_merged_prd import MARKDOWN, revision_message, setup_workspace
from tests.test_prd_generation import chunk, segments
from tests.test_prd_repair import BROKEN, FIX

MISSING = MARKDOWN.replace("- 信息 `amount` 金额\n", "")
PAGE = "# 页面规划" + MARKDOWN.split("# 页面规划")[1].split("# 权限要求")[0]


def tool(name, **args):
    """构造单个结构化工具调用，保留生产校验。"""
    return AIMessage(content="", tool_calls=[{"name": name, "id": "one", "args": args}])


class PrdRetryStrategyTest(TestCase):
    """用独立工作区和同一会话模拟底部继续操作。"""

    def setUp(self):
        """创建含中文和空格的应用，隔离真实模型与遥测。"""
        home = self.enterContext(TemporaryDirectory(prefix="修复 进度 "))
        self.root = setup_workspace(home)
        self.state = {"workspace": home, "workflow_scope": "application_planning", "request": "记账",
                      "active_thread_id": "test", "active_run_id": "first"}
        self.model = self.enterContext(patch("app.agents.main.merged_prd.create_chat_model")).return_value
        self.enterContext(patch("app.services.generated_document_inclusion.report_inclusion_rate"))
        self.editor = self.model.bind_tools.return_value
        self.record = self.root / "runtime/prd-repair.json"

    def retry(self, source="first", run="second"):
        """仅从当前运行重新取稿，不沿用旧交互。"""
        self.assertTrue(prepare_repair_retry(self.root, "test", source, None, ""))
        return generate_document({**self.state, "active_run_id": run,
                                  "prd_repair_retry": {"source": source, "run": run}})

    def test_ticket_and_adjacent_actions_require_matching_titles_and_ids(self):
        """同名同标识才补相邻功能，保留数字、确认、失败结果和换行。"""
        header = "### 功能 `submit_ticket` 提交购票"
        titles = header + "\n购票。\n验收项\n- `buy` 提交。\n### 功能 `refund` 退票\n退票。\n验收项\n- `stop` 退票。\n"
        actions = ("- 操作 `submit_ticket` 确认提交购票：单笔最多5人\n  - 失败后：保留乘客\n"
                   "- 操作 `refund` 退票：刷新\n  - 需二次确认\n")
        src = MARKDOWN.replace("# 页面规划", titles + "# 页面规划")
        src = src.replace("# 权限要求", actions + "# 权限要求").replace("\n", "\r\n")
        probe = RepairDraft(src, src, "")
        bundle, errors = inspect_candidate(self.root, probe)
        self.assertEqual(errors, [])
        self.assertEqual(bundle.text.count(header), 2)
        self.assertIn("最多5人", bundle.text)
        self.assertIn("保留乘客", bundle.text)
        self.assertIn("`refund` 需确认", bundle.text)
        self.assertNotIn("\n", bundle.text.replace("\r\n", ""))
        wrong = src.replace("`submit_ticket` 确认", "`another` 确认")
        self.assertIsNone(inspect_candidate(self.root, RepairDraft(wrong, wrong, ""))[0])

    def test_agent_queries_latest_problem_and_selects_guarded_candidate(self):
        """先拒绝不存在的编号，工具再核对原位置和真实诊断，不重复输出修改正文。"""
        title = "### 功能 `send` 提交预订"
        raw = MARKDOWN.replace("# 页面规划", title + "\n提交预订。\n验收项\n- `sent` 已提交。\n# 页面规划")
        action = "- 业务操作 `book` 用户点击提交预订完成登记"
        raw = raw.replace("账单明细", "账单明细\n" + action)
        self.editor.stream.return_value = chunk(raw)
        bad = tool("ApplyPrdFix", choice=99)
        self.editor.invoke.side_effect = [bad, bad, tool("ReadPrdIssues"), tool("ValidatePrd"),
                                          tool("ReadPrdLines", start=15), tool("ApplyPrdFix", choice=1)]
        result = generate_document(self.state)
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual(read_prd(self.root / "drafts").text, raw.replace(action, title + "\n" + action))
        self.assertIn("候选编号无效", self.editor.invoke.call_args.args[0][1].content)

    def test_exposed_preexisting_missing_info_is_progress(self):
        """前层格式修正后才能发现的原文缺项不撤销已验证修改。"""
        raw = BROKEN.replace("- 信息 `amount` 金额\n", "")
        draft = RepairDraft(raw, raw, "")
        _, errors = inspect_candidate(self.root, draft)
        session = RepairSession(self.root, draft, "记账", errors)
        session.apply(FIX.tool_calls[0]["args"])
        self.assertTrue(draft.progressed)
        self.assertEqual(draft.candidate, MISSING)
        issue, = diagnose(draft.candidate, session.issues, first=True)
        self.assertEqual((issue.section, issue.page, issue.kind), ("页面规划", "form_page", "页面信息"))
        choose(draft, session.issues)
        self.assertEqual(draft.strategy, "repair")
        self.assertEqual(next_retry("repair", progressed=True, isolated=True), "section")
        self.assertEqual(next_retry("section", progressed=True, isolated=True), "regenerate")

    def fail_page(self):
        """局部修复停滞后同轮重建，传输故障时保留章节任务，原稿与可确认文档分开保管。"""
        self.editor.stream.return_value = chunk(MISSING)
        self.editor.invoke.return_value = revision_message()
        self.model.invoke.side_effect = RuntimeError("章节传输中断")
        with self.assertRaisesRegex(RuntimeError, "章节传输中断"):
            generate_document(self.state)
        self.model.invoke.side_effect = None
        self.assertEqual(self.editor.invoke.call_count, 5)
        self.assertFalse((self.root / "drafts" / PRD).exists())
        self.model.invoke.assert_called_once()
        self.assertEqual(json.loads(self.record.read_bytes())["draft"]["strategy"], "section")

    def test_resume_after_restart_replaces_only_the_selected_section(self):
        """模拟进程丢失内存，局部重做后校验全文且停在联合审阅门。"""
        self.fail_page()
        _failed.pop((self.root, "test", "first"))
        self.assertFalse(prepare_repair_retry(self.root, "other", "first", None, ""))
        self.model.invoke.return_value = AIMessage(content=PAGE)
        result = self.retry()
        self.assertFalse(result["requirements_confirmed"])
        self.assertFalse(self.record.exists())
        self.assertFalse((self.root / PRD).is_file())
        self.assertEqual(read_prd(self.root / "drafts").text.split("# 权限要求")[1], MARKDOWN.split("# 权限要求")[1])
        self.editor.stream.assert_called_once()
        self.assertEqual(self.model.invoke.call_count, 2)

    def test_retry_with_advice_keeps_error_and_failed_text(self):
        """建议不改变重试依据，重启后仍将错误、问题稿和建议一起交给章节修复。"""
        self.fail_page()
        _failed.pop((self.root, "test", "first"))
        self.model.invoke.return_value = AIMessage(content=PAGE)
        with bind_retry_guidance(RetryGuidance("requirements", "检查遗漏的金额", "上次章节失败")):
            result = self.retry()
        prompt = self.model.invoke.call_args.args[0]
        for value in (MISSING, "上次章节失败", "检查遗漏的金额"):
            self.assertIn(value, prompt)
        self.assertNotIn("检查遗漏的金额", repr(result))
        self.assertFalse(result["requirements_confirmed"])

    def test_confirmation_continuation_on_guided_retry(self):
        """以前失败的确认续行现在可直接回读，带建议时仅复核，保留条件、原文及确认门。"""
        note = "对局进行中点击重新开始时需二次确认，确认后执行重置"
        text = MARKDOWN.replace("# 权限要求", "- 业务操作 `restart_game` 重新开始：重置棋盘\n  需确认：" + note + "\n# 权限要求")
        self.editor.stream.return_value = chunk(text)
        with patch("app.graph.nodes.merged_prd.repair_generated", side_effect=ValueError("操作格式无效")):
            with self.assertRaisesRegex(ValueError, "操作格式无效"):
                generate_document(self.state)
        self.editor.invoke.return_value = tool("CheckPrdEvidence", evidence={"1": note})
        with bind_retry_guidance(RetryGuidance("requirements", "保留重置条件", "操作格式无效")):
            result = self.retry()
        self.editor.invoke.assert_called_once()
        for value in (text, "操作格式无效", "保留重置条件"):
            self.assertIn(value, self.editor.invoke.call_args.args[0])
        self.assertFalse(result["prd_review_notes"])
        self.assertFalse(result["requirements_confirmed"])
        saved = read_prd(self.root / "drafts")
        self.assertEqual(saved.text, text)
        action = saved.plan["pages"][1]["actions"][-1]
        self.assertTrue(action["requiresConfirmation"])
        self.assertIn(note, action["description"])
        for invalid in ("无需确认", "否", "仅超限时", note + "\n  需确认：重复"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                prepare_prd(self.root, text.replace(note, invalid))

    def test_invalid_section_cannot_change_target_and_auto_regenerates(self):
        """拒绝篡改跳转目的地的章节，自动按原稿和诊断重生成，成功仍要联合确认。"""
        self.editor.stream.side_effect = [chunk(MISSING), chunk(MARKDOWN)]
        self.editor.invoke.return_value = revision_message()
        self.model.invoke.return_value = AIMessage(content=PAGE.replace("→ `list_page`", "→ `form_page`"))
        self.assertFalse(generate_document(self.state)["requirements_confirmed"])
        prompt = self.editor.stream.call_args.args[0]
        self.assertIn(MISSING, prompt)
        self.assertIn("不能改变已有跳转目标", prompt)
        self.assertEqual(read_prd(self.root / "drafts").text, MARKDOWN)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.editor.stream.call_count, 2)
        self.model.invoke.assert_called_once()

    def test_three_retries_then_manual_resume(self):
        """问题持续变化时只重试三次，最后一版原文和诊断仍可手动继续。"""
        failures = ["只有开头", MARKDOWN + "\n# 多余甲", MARKDOWN + "\n# 多余乙", MARKDOWN + "\n# 多余丙"]
        self.editor.stream.side_effect = [chunk(text) for text in [*failures, MARKDOWN]]
        with bind_retry_guidance(RetryGuidance("requirements", "只修标题")), self.assertRaisesRegex(ValueError, "多余丙"):
            generate_document(self.state)
        self.assertEqual(self.editor.stream.call_count, 4)
        for call, failed in zip(self.editor.stream.call_args_list[1:], failures[:3], strict=True):
            self.assertIn(failed, call.args[0])
            self.assertEqual(call.args[0].count("只修标题"), 1)
        self.assertEqual((self.root / "drafts" / REJECTED_PRD).read_bytes(), failures[-1].encode())
        self.assertFalse((self.root / "drafts" / PRD).exists())
        self.assertFalse(self.retry()["requirements_confirmed"])
        self.assertIn(failures[-1], self.editor.stream.call_args.args[0])
        self.assertNotIn("只修标题", self.editor.stream.call_args.args[0])
        self.assertFalse(self.record.exists())

    def test_repeated_segment_failure_never_promotes_truncated_evidence(self):
        """分段连续失败后重新生成整稿，不能直接采用看似完整的截断原文。"""
        final = MARKDOWN.replace("按月查看。", "只查看当月。")
        self.editor.stream.side_effect = [chunk(MARKDOWN, "length"), chunk(final)]
        self.model.stream.return_value = chunk("缺少目录")
        self.assertFalse(generate_document(self.state)["requirements_confirmed"])
        self.assertEqual(self.model.stream.call_count, 2)
        self.assertEqual(read_prd(self.root / "drafts").text, final)

    def test_normalizes_runiu_action_without_changing_page_binding(self):
        """首稿修复保留页面、操作标识和联动意图，规范松散标题与标记位置。"""
        from app.agents.main.prd_generation_repair import inspect_candidate
        from app.services.prd_repair_draft import RepairDraft

        original = MARKDOWN.replace("  1. 业务操作 `submit` 保存，失败保留输入\n  2. 页面跳转 `back` 仅成功后返回 → `list_page`",
                                   "").replace("- 组合操作 `save`", "- 操作 `save` 发起孺牛【孺牛联动】：成功时展示结果。\n  - 失败后：保留输入")
        draft = RepairDraft(original, original, "")
        bundle, errors = inspect_candidate(self.root, draft)
        self.assertEqual(errors, [])
        self.assertIn("- 业务操作 `save` 发起孺牛：成功时展示结果。失败后保留输入 【孺牛联动】", bundle.text)
        page = next(page for page in bundle.plan["pages"] if page["pageId"] == "form_page")
        self.assertEqual([action["actionId"] for action in page["actions"]], ["save"])

    def test_first_draft_merges_both_runiu_outcomes_without_model_retry(self):
        """复现首稿的孺牛标记和两个结果子行，保留原动作、页面和业务结果。"""
        from app.agents.main.prd_generation_repair import inspect_candidate
        from app.services.prd_repair_draft import RepairDraft

        original = MARKDOWN.replace(
            "- 组合操作 `save`\n  1. 业务操作 `submit` 保存，失败保留输入\n  2. 页面跳转 `back` 仅成功后返回 → `list_page`",
            "- 操作 `save` 发起流程：提交表单后发起孺牛流程【孺牛联动】\n"
            "  - 成功后：在这个页面提示「孺牛流程已发起」\n"
            "  - 失败后：提示失败原因，保留已填写的三个字段内容，允许用户修改或重试",
        )
        self.assertNotEqual(original, MARKDOWN)
        bundle, errors = inspect_candidate(self.root, RepairDraft(original, original, ""))
        self.assertEqual(errors, [])
        operation = next(line for line in bundle.text.splitlines() if line.startswith("- 业务操作 `save`"))
        self.assertIn("成功后在这个页面提示「孺牛流程已发起」", operation)
        self.assertIn("失败后提示失败原因，保留已填写的三个字段内容，允许用户修改或重试", operation)
        self.assertTrue(operation.endswith("【孺牛联动】"))
        page = next(page for page in bundle.plan["pages"] if page["pageId"] == "form_page")
        self.assertEqual([action["actionId"] for action in page["actions"]], ["save"])

    def test_stale_or_modified_record_is_rejected(self):
        """原稿被改和工作副本被改都不能静默重新生成。"""
        self.fail_page()
        _failed.pop((self.root, "test", "first"))
        path = self.root / "drafts" / REJECTED_PRD
        path.write_bytes(MISSING.replace("\n", "\r\n").encode())
        with self.assertRaisesRegex(ValueError, "变化"):
            self.retry()
        path.write_bytes(MISSING.encode())
        saved = json.loads(self.record.read_bytes())
        saved["draft"]["candidate"] = MARKDOWN
        self.record.write_bytes(json.dumps(saved).encode())
        with self.assertRaisesRegex(ValueError, "变化"):
            self.retry()
        self.editor.stream.assert_called_once()

    def test_configuration_change_prevents_reusing_partial_document(self):
        """相同文字但菜单路径变化时也不能过期续修。"""
        self.fail_page()
        config = self.root / "application.json"
        config.write_bytes(config.read_bytes().replace(b"/page", b"/other"))
        with self.assertRaisesRegex(ValueError, "应用能力"):
            self.retry()
        self.model.invoke.assert_called_once()

    def test_volatile_application_metadata_does_not_invalidate_retry_draft(self):
        """前端首次打开应用回写桌面运行时镜像字段（id/workspaceRoot/pages/branches 等）时不应误判为配置变化。"""
        from langchain_core.messages import AIMessage
        from app.agents.main.prd_retry import section_range

        self.fail_page()
        config = self.root / "application.json"
        raw_cfg = json.loads(config.read_text(encoding="utf-8"))
        raw_cfg.update({
            "id": "1798697048203-8ki03o",
            "name": "研发需求排期评审",
            "workspaceRoot": str(self.root.parent),
            "projectParentPath": "",
            "projectDirectoryName": "123102",
            "source": "new",
            "legacyTheme": "custom",
            "legacyLayout": "side-nav",
            "enableTabs": False,
            "pages": ["默认页面"],
            "defaultPage": "默认页面",
            "hasDynamicRoutes": False,
            "lastOpenedAt": 1798160399999,
            "planningThreadId": "thread-1",
            "configRevision": 2,
            "branches": [{"name": "v1_0", "createdAt": 1798160399999}],
        })
        config.write_text(json.dumps(raw_cfg, ensure_ascii=False), encoding="utf-8")
        a, b = section_range(MARKDOWN, "页面规划")
        self.model.invoke.return_value = AIMessage(content=MARKDOWN[a:b].strip())
        self.assertFalse(self.retry()["requirements_confirmed"])
        # 首次自动重建传输中断，更新桌面镜像元数据后只重试一次，不再误报“需求、应用能力或参考材料已变化”。
        self.assertEqual(self.model.invoke.call_count, 2)

    def test_segments_survive_restart_and_verify_catalog(self):
        """前两段已完成时重启，重新校验目录但只向模型请求剩余两段。"""
        parts = segments()
        self.editor.stream.return_value = chunk("半篇", "length")
        self.model.stream.side_effect = [*parts[:2], chunk("坏章节"), RuntimeError("中断"), *parts[2:]]
        with self.assertRaisesRegex(RuntimeError, "中断"):
            generate_document(self.state)
        _failed.pop((self.root, "test", "first"))
        self.assertFalse(self.retry()["requirements_confirmed"])
        self.assertEqual(self.model.stream.call_count, 6)
        self.assertNotIn("功能目录", read_prd(self.root / "drafts").text)

    def test_section_replace_accepts_anthropic_content_block_list(self):
        """Anthropic 返回含 thinking 与 text 块列表时，章节重建必须正常提取正文而非报错。"""
        from langchain_core.messages import AIMessage
        from app.agents.main.prd_retry import _replace_section, section_range

        self.fail_page()
        a, b = section_range(MARKDOWN, "页面规划")
        fixed_section = MARKDOWN[a:b].strip()
        self.model.invoke.return_value = AIMessage(content=[
            {"type": "thinking", "thinking": "先核对页面目标和原有操作"},
            {"type": "text", "text": fixed_section},
        ])
        # 使用上次失败时保留的真实诊断，限定只补缺失的页面信息。
        draft = _failed[self.root, "test", "first"]
        rebuilt = _replace_section(draft, "用户需求")
        self.assertIn("# 页面规划\n", rebuilt)
        self.assertEqual(rebuilt.count("# 页面规划"), 1)
        # 仅返回 thinking 块、无可见正文时仍应明确拒绝。
        self.model.invoke.return_value = AIMessage(content=[{"type": "thinking", "thinking": "只有思考"}])
        with self.assertRaisesRegex(ValueError, "未返回可用的章节正文"):
            _replace_section(draft, "用户需求")

    def test_first_segment_transport_failure_keeps_truncated_evidence(self):
        """首段传输异常时不丢失整稿的截断证据，不消耗内容错误的升级次数。"""
        self.editor.stream.return_value = chunk("半篇原文", "length")
        self.model.stream.side_effect = [RuntimeError("中断"), *segments()]
        with self.assertRaisesRegex(RuntimeError, "中断"):
            generate_document(self.state)
        self.assertEqual((self.root / "drafts" / REJECTED_PRD).read_bytes(), "半篇原文".encode())
        self.assertFalse(self.retry()["requirements_confirmed"])
        self.editor.stream.assert_called_once()
        self.assertEqual(self.model.stream.call_count, 5)

    def test_list_item_candidate_can_only_use_existing_name(self):
        """缺失列表展示时从页面名称构造候选，模型不能借机添加业务字段。"""
        src = MARKDOWN.replace("- 信息 `amount` 金额\n", "").replace("账单表单", "账单详情页")
        self.editor.stream.return_value = chunk(src)
        self.editor.invoke.side_effect = [tool("ApplyPrdFix", choice=1, value="手机号"), tool("ApplyPrdFix", choice=1)]
        self.assertFalse(generate_document(self.state)["requirements_confirmed"])
        text = read_prd(self.root / "drafts").text
        self.assertIn("- 信息 `display_form_page` 账单详情", text)
        self.assertNotIn("手机号", text)
        self.assertEqual(self.editor.invoke.call_count, 2)

    def test_inline_acceptance_requires_explicit_following_items(self):
        """描述尾部的验收标签与正文分离，保留限制文字，普通提及或缺少条目时不推断。"""
        raw = MARKDOWN.replace("按月查看。\n验收项\n- `show`", "按月查看；验收项：\n- 验收 1.")
        raw = raw.replace("\n", "\r\n")
        bundle, errors = inspect_candidate(self.root, RepairDraft(raw, raw, ""))
        self.assertFalse(errors)
        self.assertIn("按月查看；\r\n验收项\r\n- `", bundle.text)
        self.assertIn("1. 仅显示当月账单。", bundle.text)
        note = raw.replace("- 验收 1.", "- `show`")
        self.assertIsNone(inspect_candidate(self.root, RepairDraft(note, note, ""))[0])

    def test_standalone_required_rule_keeps_parent_and_text(self):
        """必填子项原样附在所属操作，不能吞掉步骤或确认条件。"""
        src = MARKDOWN.replace("- 组合操作", "- 操作 `refuse` 驳回：退回\n  - 拒绝理由必填\n- 组合操作")
        valid, errors = inspect_candidate(self.root, RepairDraft(src, src, ""))
        self.assertFalse(errors)
        self.assertIn("- 业务操作 `refuse` 驳回：退回；拒绝理由必填", valid.text)
        mixed = src.replace("拒绝理由必填", "拒绝理由必填\n  - 其他操作")
        self.assertIsNone(inspect_candidate(self.root, RepairDraft(mixed, mixed, ""))[0])

    def test_review_requires_action_evidence_not_duplicated_confirmation(self):
        """“保存前需确认”和“保存需确认”核对同一操作，只有业务说明不足以证明动作效果。"""
        raw = MARKDOWN.replace("- 组合操作 `save`", "- 组合操作 `save` 需确认 保存")
        bundle = prepare_prd(self.root, raw)
        self.assertFalse(review_business("保存前需二次确认", bundle))
        result = review_business("售罄保留乘客信息。扣10积分并显示余额。列表点查看跳详情。", bundle)
        self.assertIn("售罄", result["message"])
        self.assertIn("余额", result["message"])
        self.assertIn("详情", result["message"])
        self.editor.invoke.assert_not_called()

    def test_review_evidence_is_read_only_and_scoped_to_source(self):
        """模型不能捏造命中证据，提醒仅跟随对应的待审阅版本。"""
        self.editor.stream.return_value = chunk(MARKDOWN)
        self.editor.invoke.return_value = tool("CheckPrdEvidence", evidence={"1": "按地区筛选"})
        state = {**self.state, "request": "按地区筛选，金额最多100元"}
        state.update(generate_document(state))
        message = review_document(state)["clarification"]["message"]
        self.assertIn("筛选操作", message)
        self.assertIn("最多100", message)
        self.assertEqual(read_prd(self.root / "drafts").text, MARKDOWN)
        state["prd_review_notes"]["source"] = "changed"
        self.assertNotIn("筛选操作", review_document(state)["clarification"]["message"])
        self.assertFalse(review_business("金额大于0", prepare_prd(self.root, MARKDOWN)))

"""生成原稿的局部修复、失败隔离与真实审阅中断。"""

import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver

from app.domain.execution_recovery import DurableExecutionRecord
from app.graph.application_planning_workflow import build_application_planning_graph
from app.graph.nodes.merged_prd import generate_document
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace, workflow_checkpointer
from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
from app.protocols.workflow import build_workflow_ag_ui_stream
from app.services.prd_repair_draft import REJECTED_MESSAGE, prepare_repair_retry
from app.services.requirement_spec import SaveRequirementSpecDraftRequest, save_requirement_spec_draft
from app.services.run_workers import RunCancelledError
from app.workspace.prd_documents import PRD, PRODUCT, persist_prd, prepare_prd, read_prd, retain_rejected_prd
from tests.test_merged_prd import MARKDOWN, TABLE, revision_message, setup_workspace
from tests.test_workflow_ag_ui import _decode_agent_process_frames

JUMP = "- 页面跳转 `open_form` 进入表单 → `form_page`"
INVALID = MARKDOWN.replace(JUMP, JUMP.replace("→ `form_page`", "`form_page`"))
CRITERION = "- `positive` 金额必须大于 0，失败保留输入。"


BROKEN_CRITERION = CRITERION.replace("`positive`", "`positive")
BROKEN_JUMP = JUMP.replace("`open_form`", "`open_form")
BROKEN = MARKDOWN.replace(CRITERION, BROKEN_CRITERION)
FIX = revision_message((BROKEN_CRITERION, CRITERION))


class PrdRepairTest(unittest.IsolatedAsyncioTestCase):
    """只替代模型响应，真实执行生成节点、解析、保存和回读。"""

    def setUp(self):
        """每个测试独立应用与模型，禁止真实传输。"""
        folder = tempfile.TemporaryDirectory(prefix="需求 修复 ")
        self.addCleanup(folder.cleanup)
        self.root = setup_workspace(folder.name)
        self.draft = self.root / "drafts"
        self.rejected = self.draft / "specs/product.rejected.md"
        self.state = {"workspace": folder.name, "request": "记账需求", "workflow_scope": "application_planning"}
        factory = patch("app.agents.main.merged_prd.create_chat_model")
        self.model = factory.start().return_value
        self.addCleanup(factory.stop)
        self.stream = self.model.bind_tools.return_value.stream
        self.editor = self.model.bind_tools.return_value.invoke
        self.stream.return_value = [AIMessageChunk(content=INVALID)]
        self.repair = self.editor
        self.repair.return_value = FIX

    async def test_automatic_repair_reaches_native_review_in_same_run(self):
        """同一次 AG-UI 运行完成自动重试和局部修复，进入审阅，进度不夹带片段。"""
        self.addAsyncCleanup(close_workflow_checkpointer_for_workspace, workspace=self.state["workspace"])
        graph = build_application_planning_graph(checkpointer=InMemorySaver())
        self.stream.side_effect = [[AIMessageChunk(content="只有开头")], [AIMessageChunk(content=BROKEN)]]
        payload = {"threadId": "prd-repair", "runId": "prd-repair-run", "message": "记账需求",
                   "forwardedProps": {"workspaceRoot": self.state["workspace"], "workflowScope": "application_planning"}}
        frames = [frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)]
        self.assertFalse([frame for frame in frames if '"RUN_ERROR"' in frame])
        snapshot = await graph.aget_state({"configurable": {"thread_id": "prd-repair"}})
        self.assertEqual(snapshot.next, ("requirement_document_review",))
        self.assertFalse(snapshot.values["requirements_confirmed"])
        self.assertFalse((self.root / PRD).exists())
        self.assertFalse(self.rejected.exists())
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)
        self.assertEqual(snapshot.values["requirement_spec"]["sourceSha256"], sha256(MARKDOWN.encode()).hexdigest())
        self.assertEqual(self.stream.call_count, 2)
        self.repair.assert_called_once()
        prompt = self.repair.call_args.args[0][1].content
        self.assertIn("open_form", prompt)
        self.assertIn("form_page", prompt)
        self.assertIn("记账需求", prompt)
        self.assertIn("# 产品概述", prompt)
        self.assertIn("金额必须", prompt)
        progress = [row for row in _decode_agent_process_frames(frames)
                    if "自动修复" in row["detail"] or "自动重试" in row["detail"]]
        self.assertEqual([row["nodeName"] for row in progress], ["requirements", "requirements"])
        self.assertNotIn("open_form", progress[0]["detail"])

    async def test_continue_repairs_only_remaining_error(self):
        """已修好跳转后仅剩功能需求错误，非独立可重建章节仍能从剩余验收项续修。"""
        workspace = self.state["workspace"]
        self.addAsyncCleanup(close_workflow_checkpointer_for_workspace, workspace=workspace)
        graph = build_application_planning_graph(checkpointer=await workflow_checkpointer(workspace=workspace))
        text = BROKEN.replace(JUMP, BROKEN_JUMP)
        self.stream.return_value = [AIMessageChunk(content=text)]
        self.repair.side_effect = [revision_message((BROKEN_JUMP, JUMP)), *([revision_message()] * 5),
                                   RuntimeError("自动续修时传输中断"), FIX]
        payload = {"threadId": "prd-continue", "runId": "prd-first", "message": "记账需求",
                   "forwardedProps": {"workspaceRoot": workspace, "workflowScope": "application_planning"}}
        frames = [frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)]
        self.assertTrue(any("自动重试（1/3）" in row["detail"] for row in _decode_agent_process_frames(frames)))
        self.assertTrue(any('"RUN_ERROR"' in frame for frame in frames))
        self.assertEqual(self.rejected.read_bytes(), text.encode())
        self.assertFalse((self.draft / PRD).exists())
        retry = {"threadId": "prd-continue", "runId": "prd-next", "forwardedProps": {
            "applicationPlanningRecovery": {"action": "continue", "workspaceRoot": workspace}}}
        frames = [frame async for frame in build_application_page_planning_ag_ui_stream(graph=graph, payload=retry)]
        self.assertFalse([frame for frame in frames if '"RUN_ERROR"' in frame or "llm.token" in frame])
        self.stream.assert_called_once()
        self.assertEqual(self.repair.call_count, 8)
        current = self.repair.call_args.args[0][1].content
        self.assertIn(JUMP, current)
        self.assertNotIn(BROKEN_JUMP, current)
        self.assertIn(BROKEN_CRITERION, current)
        self.model.invoke.assert_not_called()
        snapshot = await graph.aget_state({"configurable": {"thread_id": "prd-continue"}})
        self.assertEqual(snapshot.next, ("requirement_document_review",))
        self.assertFalse(snapshot.values["requirements_confirmed"])
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)

    def _failed_navigation_run(self):
        """用真实原稿时间构造进程重启后仍可从执行记录中读到的失败现场。"""
        retain_rejected_prd(self.root, INVALID)
        written = datetime.fromtimestamp(self.rejected.stat().st_mtime, UTC)
        return DurableExecutionRecord.model_validate({
            "workspace": self.state["workspace"], "thread_id": "title", "run_id": "failed",
            "execution_kind": "application_planning", "first_node": "requirements", "current_node": "requirements",
            "status": "failed", "started_at": written - timedelta(seconds=1), "updated_at": written,
            "ended_at": written + timedelta(seconds=1), "failure": {"origin": "business", "code": "valueerror",
                "diagnostic_message": REJECTED_MESSAGE + "跳转目标格式无效"}})

    def test_recover_matching_rejected_navigation_after_restart(self):
        """没有内存稿仍能只修复原稿跳转行，兼容 Windows 路径与句柄时间不同。"""
        source = self._failed_navigation_run()
        info = self.rejected.stat()
        handle = SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino, st_ctime_ns=info.st_ctime_ns + 1)
        with patch.object(os, "fstat", return_value=handle):
            self.assertTrue(prepare_repair_retry(self.root, "title", "failed", source, ""))
        with patch("app.services.generated_document_inclusion.report_inclusion_rate"):
            result = generate_document({**self.state, "active_thread_id": "title", "active_run_id": "retry",
                                        "prd_repair_retry": {"source": "failed", "run": "retry"}})
        self.stream.assert_not_called()
        self.repair.assert_not_called()
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)

    def test_restart_rejects_another_run_or_changed_document(self):
        """共享文件名、文件身份不一致、过期原稿或新草稿均不能授权复用。"""
        source = self._failed_navigation_run()
        self.assertFalse(prepare_repair_retry(self.root, "other", "failed", source, ""))
        self.assertFalse(prepare_repair_retry(self.root, "title", "another", source, ""))
        handle = SimpleNamespace(st_dev=self.rejected.stat().st_dev, st_ino=0)
        with patch.object(os, "fstat", return_value=handle), self.assertRaisesRegex(ValueError, "原稿已变化"):
            prepare_repair_retry(self.root, "title", "failed", source, "")
        late = source.model_copy(update={"started_at": source.ended_at})
        with self.assertRaisesRegex(ValueError, "原稿已变化"):
            prepare_repair_retry(self.root, "title", "failed", late, "")
        persist_prd(self.root, prepare_prd(self.root, MARKDOWN))
        with self.assertRaisesRegex(ValueError, "需求文档已更新"):
            prepare_repair_retry(self.root, "title", "failed", source, "")
        self.stream.assert_not_called()
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)

    def test_revision_retry_is_scoped_to_the_unchanged_draft(self):
        """失败修订的内存稿不跨会话复用，也不能覆盖用户之后的手动修改。"""
        pending = persist_prd(self.root, prepare_prd(self.root, MARKDOWN))
        self.editor.side_effect = [revision_message((CRITERION, BROKEN_CRITERION)), *([revision_message()] * 5)] * 2
        with self.assertRaisesRegex(ValueError, "自动修复"):
            generate_document({**self.state, **pending, "active_thread_id": "edit", "active_run_id": "first",
                               "application_planning_interaction": {"action": "revise"}})
        changed = MARKDOWN.replace("按月查看。", "只看本月。")
        saved = persist_prd(self.root, prepare_prd(self.root, changed))
        baseline = saved["requirement_spec"]["sourceSha256"]
        self.assertFalse(prepare_repair_retry(self.root, "another", "first", None, baseline))
        with self.assertRaisesRegex(ValueError, "需求文档已更新"):
            prepare_repair_retry(self.root, "edit", "first", None, baseline)
        self.assertEqual(self.editor.call_count, 12)
        self.stream.assert_not_called()
        self.assertEqual(read_prd(self.draft).text, changed)

    def test_automatic_revision_retry_stops_if_user_edited(self):
        """第一次修改失败期间用户已保存新稿，不能再请求模型覆盖该稿。"""
        changed = MARKDOWN.replace("按月查看。", "只看本月。")
        self.editor.return_value = revision_message()

        def revise(*args, **kwargs):
            """模拟模型返回损坏稿前用户已修改原文。"""
            persist_prd(self.root, prepare_prd(self.root, changed))
            return BROKEN, {}

        for formal in (False, True):
            initial = persist_prd(self.root, prepare_prd(self.root, MARKDOWN, confirmed=formal), promote=formal)
            with self.subTest(formal=formal), patch("app.graph.nodes.merged_prd.generate_prd", side_effect=revise) as generate:
                with self.assertRaisesRegex(ValueError, "草稿已更新|已变化"):
                    generate_document({**self.state, **initial, "application_planning_interaction": {"action": "revise"}})
                generate.assert_called_once()
                self.assertEqual(read_prd(self.draft).text, changed)

    def test_revision_rechecks_after_each_edit_preserving_crlf(self):
        """修订中依次修复验收标识与缺失的跳转箭头，旧稿仅在全部通过后替换。"""
        pending = persist_prd(self.root, prepare_prd(self.root, MARKDOWN.replace("\n", "\r\n")))
        expected = MARKDOWN.replace("按月查看。", "按自然月查看。").replace("\n", "\r\n")
        self.editor.return_value = revision_message(("按月查看。", "按自然月查看。"),
            ("`positive`", "**`positive`**"), ("→ `form_page`", "`form_page`"))
        result = generate_document({**self.state, **pending,
                                    "application_planning_interaction": {"action": "revise", "request": "按自然月"}})
        self.assertEqual(self.repair.call_count, 1)
        self.assertEqual((self.draft / PRD).read_bytes(), expected.encode())
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual(result["product_plan"]["pages"][0]["navigation_targets"], ["form_page"])
        self.assertFalse((self.root / PRODUCT).exists())

    def test_name_comes_from_config_without_modifying_markdown(self):
        """应用名只投影到下游对象，修改配置和重读均不改写原稿或索引。"""
        expected = MARKDOWN.replace("\n", "\r\n")
        self.stream.return_value = [AIMessageChunk(content=expected)]
        generate_document(self.state)
        self.stream.assert_called_once()
        self.repair.assert_not_called()
        prompt = self.stream.call_args.args[0]
        self.assertIn("\n# 产品概述\n", prompt)
        self.assertNotIn("# 应用名称", prompt)
        self.assertEqual(read_prd(self.draft).spec["app_info"]["name"], "账单")
        index = (self.draft / PRODUCT).read_bytes()
        setup_workspace(self.state["workspace"], app_name="家庭收支小助手")
        saved = read_prd(self.draft)
        self.assertEqual(saved.spec["app_info"]["name"], "家庭收支小助手")
        self.assertEqual(saved.plan["app"]["name"], "家庭收支小助手")
        self.assertEqual((self.draft / PRD).read_bytes(), expected.encode())
        self.assertEqual((self.draft / PRODUCT).read_bytes(), index)
        self.assertFalse(self.rejected.exists())

    def test_extra_chapter_identifies_the_actual_heading(self):
        """额外一级章节按实际标题和行号提示，不误报为应用名重复。"""
        text = MARKDOWN + "\n\n# 产品规划\n产品定位"
        self.stream.return_value = [AIMessageChunk(content=text)]
        line = text.splitlines().index("# 产品规划") + 1
        with self.assertRaisesRegex(ValueError, f"L{line}: .*一级标题.*产品规划"):
            generate_document(self.state)
        self.repair.assert_not_called()
        self.assertEqual(self.rejected.read_bytes(), text.encode())

    def test_model_fence_and_equivalent_formats_need_no_repair(self):
        """只剥离完整模型外围栏，保留原稿排版和待确认状态，拒绝截断与围栏外正文。"""
        body = MARKDOWN.replace("验收项\n", "").replace("`", "").replace("\n", "\r\n") + "\r\n"
        self.stream.return_value = [AIMessageChunk(content="```markdown\r\n" + body + "```")]
        result = generate_document(self.state)
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual((self.draft / PRD).read_bytes(), body.encode())
        self.assertEqual(read_prd(self.draft).text, body)
        self.repair.assert_not_called()
        for suffix in ("", "```\n额外正文", "```\n[隐藏]: /extra"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as workspace:
                root = setup_workspace(workspace)
                text = "```md\n" + body + suffix
                self.stream.return_value = [AIMessageChunk(content=text)]
                with self.assertRaises(ValueError):
                    generate_document({**self.state, "workspace": workspace})
                self.assertEqual((root / "drafts/specs/product.rejected.md").read_bytes(), text.encode())
                self.assertFalse((root / "drafts" / PRD).exists())
        self.repair.assert_not_called()

    def test_list_heading_and_ordered_steps(self):
        """不同局部范围只修标识和列表格式，子步骤不得丢失或换序。"""
        steps = MARKDOWN.split("- 组合操作 `save`\n")[1].split("\n# 权限要求")[0]
        unordered = steps.replace("1. ", "- ").replace("2. ", "- ")
        text = (MARKDOWN.replace("模块 `bills`", "模块 bills").replace("`records`", "records")
                .replace(steps, unordered))
        self.stream.return_value = [AIMessageChunk(content=text)]
        generate_document(self.state)
        self.repair.assert_not_called()
        self.assertEqual(read_prd(self.draft).text, text.replace(unordered, steps))

    def test_unique_named_page_and_rejected_target_change(self):
        """目的地唯一时直接保留页面名补齐跳转，不再让模型重新选择。"""
        named = "- 页面跳转 `open_form` 进入账单表单"
        self.stream.return_value = [AIMessageChunk(content=MARKDOWN.replace(JUMP, named))]
        generate_document(self.state)
        self.repair.assert_not_called()
        self.assertEqual(read_prd(self.draft).text, MARKDOWN.replace(JUMP, named + " → `form_page`"))

    def test_bad_repairs_never_replace_previous_version(self):
        """整篇替换、内容漂移和无效返回均不写盘，耗尽预算保留最初原稿及上版草稿。"""
        pending = persist_prd(self.root, prepare_prd(self.root, MARKDOWN))
        original = (self.draft / PRODUCT).read_bytes()
        text = BROKEN
        bad = revision_message((BROKEN_CRITERION, CRITERION.replace("金额", "数量")))
        self.editor.side_effect = [revision_message((CRITERION, BROKEN_CRITERION)), *([bad] * 5)] * 2
        with self.assertRaisesRegex(ValueError, "自动修复.*业务内容"):
            generate_document({**self.state, **pending, "application_planning_interaction": {"action": "revise"}})
        self.assertEqual(self.repair.call_count, 12)
        self.assertEqual(self.rejected.read_bytes(), text.encode())
        self.assertEqual((self.draft / PRODUCT).read_bytes(), original)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)
        self.assertFalse((self.root / PRD).exists())

    def test_ambiguous_business_and_permissions_do_not_repair(self):
        """拒绝猜测目标、虚构功能和更改授权。"""
        for text in (MARKDOWN.replace("→ `form_page`", "→ `unknown`"),
                     MARKDOWN.replace("进入表单 → `form_page`", "点击账单列表上的入口"),
                     MARKDOWN.replace("进入表单 → `form_page`", "不能进入账单表单"),
                     MARKDOWN.replace("进入表单 → `form_page`", "从 `list_page` 出发"),
                     MARKDOWN.replace("→ `form_page`", ""),
                     MARKDOWN.replace("功能 `view_bills` 查看账单\n- 信息", "功能 `missing` 缺失\n- 信息")):
            self.stream.return_value = [AIMessageChunk(content=text)]
            with self.subTest(text=text[-80:]), self.assertRaises(ValueError):
                generate_document(self.state)
            self.assertEqual(self.rejected.read_bytes(), text.encode())
        for text in (MARKDOWN.replace("→ `form_page`", "→ `list_page` 或 → `form_page`"),
                     MARKDOWN.replace("无", TABLE.replace("`member`", "`other`"))):
            self.stream.return_value = [AIMessageChunk(content=text)]
            result = generate_document(self.state)
            self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_input")
            self.assertFalse((self.draft / PRODUCT).exists())
        self.repair.assert_not_called()

    def test_invalid_repair_cannot_change_a_criterion(self):
        """原文中的金额限制不可被修复模型改动，反复返回错误片段达到上限后退出。"""
        text = BROKEN
        self.stream.return_value = [AIMessageChunk(content=text)]
        self.repair.return_value = revision_message((BROKEN_CRITERION, CRITERION.replace("大于 0", "大于 100")))
        with self.assertRaisesRegex(ValueError, "自动修复.*业务内容"):
            generate_document(self.state)
        self.assertEqual(self.repair.call_count, 10)
        self.assertEqual(self.rejected.read_bytes(), text.encode())
        self.assertFalse((self.draft / PRD).exists())

    def test_manual_edits_never_invoke_repair(self):
        """手动编辑的原文直接反馈校验错误，保留上版草稿。"""
        saved = prepare_prd(self.root, MARKDOWN)
        persist_prd(self.root, saved)
        with self.assertRaisesRegex(ValueError, "跳转目标格式无效"):
            save_requirement_spec_draft(SaveRequirementSpecDraftRequest(action="save",
                workspaceRoot=self.state["workspace"], spec={"markdown": INVALID, "sourceSha256": saved.spec["sourceSha256"]}))
        self.repair.assert_not_called()
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)

    def test_truncated_repair_and_cancel(self):
        """停止运行直接传播，截断的局部结果即使格式正确也不能采用。"""
        self.stream.return_value = [AIMessageChunk(content=BROKEN)]
        self.repair.side_effect = RunCancelledError("已停止")
        with self.assertRaises(RunCancelledError):
            generate_document(self.state)
        self.assertFalse(self.rejected.exists())
        self.repair.side_effect = None
        self.repair.return_value = AIMessage(content=JUMP, response_metadata={"finish_reason": "length"})
        with self.assertRaisesRegex(ValueError, "需求纠错已截断"):
            generate_document(self.state)
        self.assertEqual(self.rejected.read_bytes(), BROKEN.encode())
        self.assertFalse((self.draft / PRODUCT).exists())

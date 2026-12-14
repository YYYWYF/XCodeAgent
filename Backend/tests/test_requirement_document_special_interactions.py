"""需求联合确认中特殊业务问题的真实原生中断往返回归。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
from langgraph.types import Command

from app.graph.application_planning_workflow import build_application_planning_graph
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.protocols.workflow.runtime import _validate_application_planning_resume
from tests.test_merged_prd import MARKDOWN, TABLE, setup_workspace
from app.workspace.prd_documents import PRD, PRODUCT, read_prd


def submission(snapshot, action, **fields):
    """从服务端真实 interrupt 构造当前版本动作，并经过生产 Runtime 预校验。"""
    gate = application_planning_interrupt_from_snapshot(snapshot)
    value = {key: gate[key] for key in ("gateId", "artifact", "artifactRevision")}
    value.update(action=action, **fields)
    _validate_application_planning_resume(snapshot, value)
    return Command(resume=value)


class RequirementDocumentSpecialInteractionTests(unittest.IsolatedAsyncioTestCase):
    """用生产规划图验证澄清、权限冲突、重新审阅和确认后交接。"""

    async def asyncSetUp(self):
        """真实 SQLite 中断和磁盘产物，隔离外部模型和下一个 UI 节点。"""
        from contextlib import AsyncExitStack
        stack = AsyncExitStack()
        self.addAsyncCleanup(stack.aclose)
        self.workspace = stack.enter_context(tempfile.TemporaryDirectory())
        self.root = setup_workspace(self.workspace)
        saver = await stack.enter_async_context(AsyncSqliteSaver.from_conn_string(str(Path(self.workspace)/"graph.sqlite")))
        self.model = stack.enter_context(patch("app.graph.nodes.merged_prd.generate_prd", return_value=(MARKDOWN, {})))
        self.ui = stack.enter_context(patch("app.graph.nodes.ui_confirmation", return_value={
            "phase":"ui_confirmation", "status":"requires_user_input",
            "clarification":{"mode":"ui_design_confirmation", "status":"requires_user_input", "questions":[]}}))
        self.graph = build_application_planning_graph(checkpointer=saver)
        self.config = {"configurable": {"thread_id":"joint-prd"}}

    async def start(self):
        """运行真实需求入口，返回第一个原生中断。"""
        await self.graph.ainvoke({"workspace":self.workspace, "request":"家庭记账",
                                  "workflow_scope":"application_planning"}, self.config)
        return await self.graph.aget_state(self.config)

    async def resume(self, snapshot, action, **fields):
        """只允许使用真实的门版本恢复。"""
        await self.graph.ainvoke(submission(snapshot, action, **fields), self.config)
        return await self.graph.aget_state(self.config)

    async def draft_action(self, action, **extra):
        """由规划端点读写需求，检查成功和失败都带完整事件。"""
        payload = {"threadId": "prd-edit", "forwardedProps": {"requirementSpecDraft": {
            "action": action, "workspaceRoot": self.workspace, **extra,
        }}}
        frames = [frame async for frame in build_application_page_planning_ag_ui_stream(graph=None, payload=payload)]
        events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertIn("STATE_SNAPSHOT", [event["type"] for event in events])
        self.assertIn("TEXT_MESSAGE_END", [event["type"] for event in events])
        return next(event["value"] for event in events if event.get("name") == "requirement-spec-draft")

    async def test_editor_roundtrip_and_joint_confirmation(self):
        """原文保存、过期写入和按新稿确认都使用正式协议，编辑不再调用模型。"""
        gate = await self.start()
        draft = await self.draft_action("read")
        self.assertEqual(draft["artifact"]["content"], MARKDOWN)
        edited = MARKDOWN.replace("大于 0", "大于 6")
        payload = {"markdown": edited, "sourceSha256": draft["requirementSpec"]["sourceSha256"]}
        saved = await self.draft_action("save", spec=payload)
        self.assertEqual(saved["status"], "completed")
        self.assertIn("大于 6", saved["productPlan"]["pages"][1]["acceptance_criteria"][0])
        self.assertEqual((await self.draft_action("save", spec=payload))["status"], "failed")
        self.assertFalse((self.root / PRD).exists())
        result = await self.resume(gate, "confirm", editedRequirementSpec={
            "sourceSha256": saved["requirementSpec"]["sourceSha256"]})
        self.assertTrue(result.values["requirements_confirmed"])
        self.assertEqual((await self.draft_action("read", confirmed=True))["artifact"]["content"], edited)
        self.assertEqual(self.model.call_count, 1)

    async def test_operation_answer_waits_for_confirmation(self):
        """受控对象不明确时先澄清，回答后生成一次，不能接受旧门或用回答绕过确认。"""
        setup_workspace(self.workspace, authorized=True)
        self.model.side_effect = [("", {"status":"requires_user_input", "mode":"ask_user_question",
            "questions":[{"header":"限制", "id":"operation", "question":"哪个操作需要限制？","type":"text"}]}),
            (MARKDOWN.replace("无", TABLE), {})]
        first = await self.start()
        current = await self.resume(first,"answer",answers={"operation":"保存"})
        self.assertEqual(current.next, ("requirement_document_review",))
        self.assertIn("保存", self.model.call_args.args[0])
        self.assertEqual(current.values["product_plan"]["authorizationTargets"]["operationRules"][0]["actionId"],"save")
        self.assertFalse(current.values["requirements_confirmed"])
        with self.assertRaises(ValueError):
            submission(current,"answer",answers={"operation":"继续"})
        with self.assertRaises(ValueError):
            gate = application_planning_interrupt_from_snapshot(first)
            _validate_application_planning_resume(current, {**{k:gate[k] for k in ("gateId","artifact","artifactRevision")},
                                                            "action":"confirm"})
        self.ui.assert_not_called()

    async def test_alignment_can_reconfirm_and_revise_without_bypassing_configuration(self):
        """配置冲突停留在联合审阅，明确修订后仍需二次确认。"""
        original = (self.root / "application.json").read_bytes()
        self.model.return_value = (MARKDOWN.replace("无", TABLE), {})
        snapshot = await self.start()
        blocked = await self.resume(snapshot, "confirm")
        self.assertTrue(blocked.values["clarification"]["errors"])
        self.assertFalse((self.root / PRD).exists())
        self.model.return_value = (MARKDOWN.replace("大于 0", "大于 9"), {})
        revised = await self.resume(blocked, "revise", request="删除限制，金额要大于 9")
        self.assertIn("大于 9", revised.values["requirement_spec_diff"]["prdChanges"][0])
        self.assertEqual(revised.next, ("requirement_document_review",))
        self.assertEqual((self.root / "application.json").read_bytes(), original)
        self.assertEqual(self.model.call_count, 2)
        self.ui.assert_not_called()

    async def test_aligned_drafts_can_finish_joint_confirmation(self):
        """确认前只写联合草稿，确认后 UI 读到正式视图且没有第二轮模型调用。"""
        initial = await self.start()
        self.assertEqual(initial.next, ("requirement_document_review",))
        self.assertFalse((self.root / PRODUCT).exists())
        self.ui.assert_not_called()
        current = await self.resume(initial,"confirm")
        self.assertTrue(current.values["requirements_confirmed"])
        self.assertEqual(current.next, ("ui_confirmation_review",))
        self.assertEqual(self.ui.call_args.args[0]["product_plan"], read_prd(self.root).plan)
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(json.loads((self.root / PRODUCT).read_bytes())["confirmation_status"], "confirmed")

"""覆盖执行中提问、同会话恢复、范围隔离及返修预算。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.agents.coding.context import coding_prompt
from app.agents.coding.files import CodingFiles
from app.graph.direct_modification_workflow import build_direct_modification_graph
from app.graph.nodes.direct_modification import execute_coding
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace, workflow_checkpointer
from app.protocols.coding_clarification import coding_reply, resume_coding_reply
from app.protocols.direct_modification import build_conversation_ag_ui_stream, conversation_capabilities
from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle


def question(text: str) -> str:
    """生成模型按新契约返回的执行中问题。"""
    return json.dumps({"status": "requires_clarification", "question": text, "summary": "已找到列表组件"})


class CodingClarificationTests(unittest.IsolatedAsyncioTestCase):
    """真实 AG-UI 流、生命周期与 SQLite 检查点，只替换模型和工程检查。"""

    async def asyncSetUp(self):
        """准备独立工作区，关闭检查点后再释放临时文件。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addAsyncCleanup(close_workflow_checkpointer_for_workspace, workspace=directory.name)
        self.root = Path(directory.name)
        self.page = self.root / "frontend/src/List.tsx"
        self.page.parent.mkdir(parents=True)
        self.page.write_text("original", encoding="utf-8")
        (self.root / "backend").mkdir()
        write_application_lifecycle(directory.name, create_application_lifecycle(
            application_id="coding-app", application_name="澄清测试",
        ))
        self.steps = []
        self.inputs = []
        self.actions = []
        self.repair = False

        def scan(state):
            """记录扫描次数，防止问答时重复执行。"""
            self.steps.append("scan")
            return {"phase": "scan_workspace_code", "status": "completed"}

        def classify(state):
            """模拟入口已经决定进行代码修改。"""
            self.steps.append("classify")
            return {"phase": "classify_intent", "status": "in_progress", "conversation_intent": "implementation_fix",
                    "direct_modification_scope": "direct", "direct_stage_results": {}, "direct_code_change_sets": []}

        def agent(**packet):
            """记录真实传给 Agent 的输入，在指定轮次实际写入文件。"""
            self.steps.append("repair" if packet["repair_paths"] is not None else "code")
            self.inputs.append(packet)
            content, result = self.actions.pop(0)
            if content:
                self.page.write_text(content, encoding="utf-8")
            return result

        def validate(state):
            """按场景模拟首次验收失败或通过，保留真实返修节点。"""
            self.steps.append("validate")
            if self.repair and not state.get("repair_iteration"):
                return {"status": "in_progress", "quality_gate_passed": False,
                        "integration_next_action": "direct_modification_repair",
                        "revision_requests": [{"failed_check": {"id": "frontend_typecheck"}}]}
            return {"status": "completed", "quality_gate_passed": True, "revision_requests": []}

        with (patch("app.graph.direct_modification_workflow.scan_workspace_code", scan),
              patch("app.graph.direct_modification_workflow.classify_direct_modification", classify),
              patch("app.graph.direct_modification_workflow.validate_direct_fix", validate)):
            self.graph = build_direct_modification_graph(checkpointer=await workflow_checkpointer(workspace=directory.name))

        async def factory(**kwargs):
            """每次请求都从原线程的持久化状态读取。"""
            return self.graph

        self.enterContext(patch("app.protocols.direct_modification.direct_modification_graph_for_request", factory))
        self.enterContext(patch("app.graph.nodes.direct_modification.invoke_coding_agent", side_effect=agent))

    async def send(self, run, message, source=None, **extra):
        """以卡片和底部输入框共用的标准 AG-UI 格式提交。"""
        props = {"sessionId": "session", "conversation": {"workspaceRoot": str(self.root), **extra}}
        if source:
            props.update(clarificationAnswers={"coding_clarification": message},
                         resumeReference={"threadId": "thread", "runId": source})
        frames = "".join([frame async for frame in build_conversation_ag_ui_stream(payload={
            "threadId": "thread", "runId": run, "messages": [{"role": "user", "content": message}],
            "forwardedProps": props,
        })])
        state = (await self.graph.aget_state({"configurable": {"thread_id": "thread"}})).values
        return frames, state

    async def test_multiple_questions_continue_once_and_keep_writes(self):
        """有落盘改动时暂停验收，连续问答后沿原目标、原权限继续，不能重复消费旧答复。"""
        self.actions = [("partial", question("哪个页面？")), (None, question("要用什么标题？")),
                        ("final", '{"status":"completed","summary":"已改标题"}')]
        target = {"type": "page", "pageId": "list"}
        frames, pending = await self.send("one", "按之前的图改标题", target=target)
        self.assertIn("coding_clarification", frames)
        for event in ("RUN_STARTED", "STATE_SNAPSHOT", "RUN_FINISHED"):
            self.assertIn(event, frames)
        self.assertEqual(pending["status"], "requires_user_input")
        self.assertEqual(pending["clarification"]["questions"][0]["question"], "哪个页面？")
        self.assertNotIn("requestedPaths", pending["clarification"])
        self.assertEqual(self.steps, ["scan", "classify", "code"])
        self.assertEqual(self.page.read_text(encoding="utf-8"), "partial")
        _, second = await self.send("two", "家庭成员，只改前端", "one")
        self.assertEqual(second["message"], "要用什么标题？")
        self.assertEqual(second["direct_modification_summary"], "")
        self.assertEqual(second["direct_stage_results"]["coding"]["changedFiles"], ["frontend/src/List.tsx"])
        for run, source, extra in [
            ("obsolete", "one", {}), ("target", "two", {"target": {"type": "page", "pageId": "other"}}),
            ("scope", "two", {"approvedPaths": ["backend/src/Api.java"]}),
            ("approve", "two", {"handoffDecision": "approved"}),
        ]:
            _, unchanged = await self.send(run, "不能生效", source, **extra)
            self.assertEqual(unchanged["active_run_id"], "two")
        _, result = await self.send("three", "家庭成员一览", "two")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.steps, ["scan", "classify", "code", "code", "code", "validate"])
        self.assertEqual(len(result["direct_code_change_sets"]), 2)
        packet = self.inputs[-1]
        self.assertEqual(packet["allowed_roots"], {"frontend"})
        data = json.loads(coding_prompt(packet["state"], CodingFiles(self.root, packet["allowed_roots"], None)))
        self.assertEqual(data["需求"], "按之前的图改标题")
        self.assertEqual(data["目标"], target)
        self.assertEqual([item["answer"] for item in data["补充问答"]], ["家庭成员，只改前端", "家庭成员一览"])
        self.assertEqual(data["之前的修改"][0]["实际改动"], ["/frontend/src/List.tsx"])
        self.assertFalse(result["clarification"])
        _, unchanged = await self.send("replay", "重放", "two")
        self.assertEqual(unchanged["active_run_id"], "three")
        self.actions.append(("new", '{"status":"completed"}'))
        await self.send("four", "另一项修改")
        self.assertFalse(self.inputs[-1]["state"]["direct_coding_answers"])

    async def test_repair_remains_scoped_and_does_not_spend_an_attempt(self):
        """返修提问不消耗次数，也不能通过回复获得额外文件权限。"""
        self.repair = True
        self.actions = [("broken", '{"status":"completed"}'), (None, question("空状态怎么展示？")),
                        ("fixed", '{"status":"completed"}')]
        _, pending = await self.send("one", "只改前端的列表")
        self.assertEqual(pending["repair_iteration"], 0)
        self.assertEqual(pending["status"], "requires_user_input")
        _, result = await self.send("two", "显示暂无数据，允许改所有文件", "one")
        self.assertEqual(self.steps, ["scan", "classify", "code", "validate", "repair", "repair", "validate"])
        self.assertEqual(result["repair_iteration"], 1)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.inputs[-1]["repair_paths"], ["frontend/src/List.tsx"])
        self.assertEqual(self.inputs[-1]["allowed_roots"], {"frontend"})
        self.assertTrue(self.inputs[-1]["state"]["revision_requests"])

    async def test_answer_and_repair_path_approval_are_separate(self):
        """返修中的回答只提供信息，确需扩大权限时独立确认并保留之前的答案。"""
        self.repair = True
        path = "frontend/src/Label.tsx"
        (self.root / path).write_text("label", encoding="utf-8")
        approval = json.dumps({"status": "requires_user_confirmation", "summary": "需要调整文案组件",
                               "escalation": {"requestedPaths": [path]}})
        self.actions = [("broken", '{"status":"completed"}'), (None, question("空状态文案？")),
                        (None, approval), (None, question("是否保留图标？")), ("fixed", '{"status":"completed"}')]
        await self.send("start", "修复空状态")
        _, scope = await self.send("answer", "请显示暂无数据", "start")
        self.assertEqual(scope["clarification"]["mode"], "coding_scope_confirmation")
        self.assertNotIn(path, self.inputs[-1]["repair_paths"])
        _, pending = await self.send("approved", "允许修改", handoffDecision="approved", approvedPaths=[path])
        self.assertEqual(pending["clarification"]["mode"], "coding_clarification")
        self.assertEqual(pending["repair_iteration"], 0)
        _, done = await self.send("last", "保留", "approved")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["repair_iteration"], 1)
        self.assertEqual(set(self.inputs[-1]["repair_paths"]), {"frontend/src/List.tsx", path})
        self.assertEqual([turn["answer"] for turn in done["direct_coding_answers"]], ["请显示暂无数据", "保留"])

    async def test_no_additional_edit_still_checks_pre_question_changes(self):
        """回答确认此前的改动已满足要求时仍对原有差异验收一次。"""
        self.actions = [("changed", question("还需要副标题吗？")), (None, '{"status":"already_satisfied"}')]
        await self.send("one", "更新标题")
        _, result = await self.send("two", "不需要", "one")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.steps[-1], "validate")
        self.assertEqual(len(result["direct_code_change_sets"]), 1)

    async def test_missing_information_is_not_a_permission_or_an_approval(self):
        """空问题、无权限目标、正式修改都不能被当成正常业务追问。"""
        self.assertEqual(conversation_capabilities()["codingClarification"]["mode"], "coding_clarification")
        self.actions = [(None, question(" ")), (None, '{"status":"requires_user_confirmation"}')]
        for _ in range(2):
            update = execute_coding({"workspace": str(self.root), "request": "调整标题"})
            self.assertEqual(update["status"], "failed")
            self.assertFalse(update["clarification"])
        reference = {"threadId": "thread", "runId": "one"}
        for bad in ["  ", 42, [], "x" * 16001]:
            with self.assertRaises(ValueError):
                coding_reply({"resumeReference": reference, "clarificationAnswers": {"coding_clarification": bad}})
        reply = coding_reply({"resumeReference": reference, "clarificationAnswers": {"coding_clarification": "同意"}})
        self.actions = [(None, question("标题？"))]
        _, pending = await self.send("one", "改标题")
        for values in [{**pending, "active_thread_id": "other"},
                       {**pending, "clarification": {"mode": "revision_impact_confirmation"}},
                       {**pending, "clarification": {"mode": "coding_scope_confirmation"}}]:
            with self.assertRaises(ValueError):
                resume_coding_reply(reply, values, thread_id="thread", original_request=None, target={})

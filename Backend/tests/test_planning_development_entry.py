"""明确进入开发的决定随当前 Thread 保存；旧本地标记和 lifecycle 不参与恢复。"""

import json
import tempfile
import unittest
from pathlib import Path

from langgraph.graph import END, START, StateGraph

from app.graph.state import ProjectState
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace, workflow_checkpointer
from app.protocols.application_page_planning import ApplicationPlanningRecoveryRequest
from app.protocols.planning_recovery import build_planning_recovery_stream


def _template(state):
    """提供模板完成节点；本测试不允许执行任何生成任务。"""
    raise AssertionError("记录进入开发不得执行 Graph")


class PlanningDevelopmentEntryTests(unittest.IsolatedAsyncioTestCase):
    """用真实 SQLite 覆盖未进入、明确进入和冷读取，不依赖应用元数据。"""

    async def asyncSetUp(self):
        """创建模板已完成、尚未进入开发的隔离 checkpoint。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        builder = StateGraph(ProjectState)
        builder.add_node("template_reconcile", _template)
        builder.add_edge(START, "template_reconcile")
        builder.add_edge("template_reconcile", END)
        self.graph = builder.compile(checkpointer=await workflow_checkpointer(workspace=self.workspace))
        self.config = {"configurable": {"thread_id": "planning-thread"}}
        await self.graph.aupdate_state(self.config, {"workspace": self.workspace,
            "workflow_scope": "application_planning", "request": "原规划上下文", "active_run_id": "original-run",
            "phase": "template_preparation", "status": "completed",
            "template_bootstrap": {"status": "completed", "error": ""}}, as_node="template_reconcile")
        self.lifecycle = Path(self.workspace) / ".devagentstudio/application-lifecycle.json"
        self.lifecycle.write_text("unreadable lifecycle", encoding="utf-8")

    async def asyncTearDown(self):
        """关闭并清理本例隔离工作区。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    async def action(self, action):
        """经生产 AG-UI 协议记录或读取，不传旧 Run、hash 或继续凭据。"""
        frames = [frame async for frame in build_planning_recovery_stream(graph=self.graph,
            payload={"threadId": "planning-thread", "runId": "independent-action"}, accept="text/event-stream",
            request=ApplicationPlanningRecoveryRequest(action=action, workspaceRoot=self.workspace, applicationId="app"))]
        events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        result = next(event["value"] for event in events if event.get("name") == "workflow-run")
        self.assertEqual(result["status"], "completed", result)
        return result["state"]

    async def test_completed_template_does_not_mean_entered_development(self):
        """模板完成只恢复原进入开发卡，不把它当成已经进入。"""
        result = await self.action("get")
        self.assertEqual(result["phase"], "completed")
        self.assertFalse(result.get("planning_development_entered", False))
        self.assertEqual(result["applicationPlanningRecovery"]["classification"], "completed")
        self.assertEqual(self.lifecycle.read_text(), "unreadable lifecycle")

    async def test_explicit_entry_survives_checkpoint_reopen_without_running_graph(self):
        """明确动作记录当前 Thread，关闭保存器后仍可读出进入事实及原上下文。"""
        result = await self.action("enter_development")
        self.assertTrue(result["planning_development_entered"])
        self.assertEqual(result["request"], "原规划上下文")
        self.assertEqual(result["active_run_id"], "original-run")
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        builder = StateGraph(ProjectState)
        builder.add_node("template_reconcile", _template)
        builder.add_edge(START, "template_reconcile")
        builder.add_edge("template_reconcile", END)
        self.graph = builder.compile(checkpointer=await workflow_checkpointer(workspace=self.workspace))
        self.assertTrue((await self.action("get"))["planning_development_entered"])
        self.assertEqual(self.lifecycle.read_text(), "unreadable lifecycle")

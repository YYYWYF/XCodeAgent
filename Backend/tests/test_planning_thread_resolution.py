"""验证空阶段会话、阶段交接和二次修改均从本机实际 checkpoint 定位，不依赖 lifecycle。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langgraph.graph import END, START, StateGraph

from app.graph.state import ProjectState
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace, workflow_checkpointer
from app.protocols.application_page_planning import ApplicationPlanningRecoveryRequest
from app.protocols.planning_recovery import build_planning_recovery_stream
from app.services.planning_recovery_facts import read_planning_facts
from app.services.planning_thread_resolution import resolve_planning_thread


def _node(state):
    """只用于构造真实下一节点，不执行模型或生成文档。"""
    return {}


class PlanningThreadResolutionTests(unittest.IsolatedAsyncioTestCase):
    """使用真实 SQLite 根 checkpoint 验证冷打开的 Thread 选择和节点恢复。"""

    async def asyncSetUp(self):
        """准备独立工作区、原设计节点和技术规划生成节点。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        builder = StateGraph(ProjectState)
        builder.add_node("workflow_entry", _node)
        builder.add_node("planning_stage_entry", _node)
        builder.add_node("technical_planning_generate", _node)
        builder.add_edge(START, "workflow_entry")
        builder.add_edge("workflow_entry", "planning_stage_entry")
        builder.add_edge("planning_stage_entry", "technical_planning_generate")
        builder.add_edge("technical_planning_generate", END)
        self.graph = builder.compile(checkpointer=await workflow_checkpointer(workspace=self.workspace))
        # 故意放入不可解析的 lifecycle，定位不应读取或更新它。
        self.lifecycle = Path(self.workspace) / ".devagentstudio/application-lifecycle.json"
        self.lifecycle.write_text("not a lifecycle", encoding="utf-8")

    async def asyncTearDown(self):
        """关闭本例 SQLite 保存器并清理临时工程。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    async def save(self, thread, *, run=None, as_node="workflow_entry", **values):
        """提交真实根 checkpoint，保持阶段和修改身份来自实际执行状态。"""
        await self.graph.aupdate_state({"configurable": {"thread_id": thread}}, {
            "workspace": self.workspace, "workflow_scope": "application_planning",
            "active_run_id": run or thread + "-run", "phase": as_node,
            "status": "running", **values,
        }, as_node=as_node)

    async def test_empty_planning_session_finds_generation_checkpoint(self):
        """没有任何聊天消息也能定位技术规划，并保留未生成文档时的继续节点。"""
        await self.save("design", run="design-run")
        await self.save("planning", as_node="planning_stage_entry", planning_stage_handoff={
            "sourceThreadId": "design", "sourceRunId": "design-run", "targetPhase": "planning",
        })
        selected = await resolve_planning_thread(self.workspace, ["planning", "design"], "design")
        self.assertEqual(selected, "planning")
        facts = await read_planning_facts(self.workspace, selected, self.graph)
        self.assertEqual(facts.node, "technical_planning_generate")
        self.assertFalse(facts.waiting)
        self.assertFalse(facts.running)
        self.assertFalse(facts.values.get("technical_plan"))
        self.assertEqual(self.lifecycle.read_text(), "not a lifecycle")

    async def test_checkpoint_handoff_finds_thread_missing_from_history(self):
        """会话目录尚未保存目标时，也能从已提交的目标现场找回实际执行。"""
        await self.save("design")
        await self.save("planning", as_node="planning_stage_entry", planning_stage_handoff={
            "sourceThreadId": "design", "sourceRunId": "design-run", "targetPhase": "planning",
        })
        self.assertEqual(await resolve_planning_thread(self.workspace, ["design"], "design"), "planning")

    async def test_handoff_wins_over_later_source_snapshot_for_same_run(self):
        """来源回写时间较新也不能复活已交接给技术规划的旧确认门。"""
        await self.save("design")
        await self.save("planning", as_node="planning_stage_entry", planning_stage_handoff={
            "sourceThreadId": "design", "sourceRunId": "design-run", "targetPhase": "planning",
        })
        await self.save("design")
        self.assertEqual(await resolve_planning_thread(self.workspace, ["design", "planning"], "design"), "planning")

    async def test_new_request_in_source_thread_supersedes_old_handoff(self):
        """同一来源 Thread 已收到新请求时，旧阶段交接不能遮掉这次实际执行。"""
        await self.save("design")
        await self.save("planning", as_node="planning_stage_entry", planning_stage_handoff={
            "sourceThreadId": "design", "sourceRunId": "design-run", "targetPhase": "planning",
        })
        await self.save("design", run="new-request")
        self.assertEqual(await resolve_planning_thread(self.workspace, ["planning", "design"], "planning"), "design")

    async def test_formal_revision_restores_latest_modification_not_furthest_stage(self):
        """开发后的新设计修订优先于旧计划；再推进技术后恢复同一次修改的新阶段。"""
        await self.save("old-planning", as_node="technical_planning_generate", status="completed")
        await self.save("development", workflow_scope="", formal_revision={})
        await self.save("revision-design", formal_revision={
            "changeId": "change-two", "sourceThreadId": "development", "sourceRunId": "development-run",
        })
        self.assertEqual(await resolve_planning_thread(self.workspace, ["old-planning"], "old-planning"), "revision-design")
        await self.save("revision-planning", as_node="planning_stage_entry", formal_revision={
            "changeId": "change-two", "sourceThreadId": "development", "sourceRunId": "development-run",
        }, planning_stage_handoff={
            "sourceThreadId": "revision-design", "sourceRunId": "revision-design-run", "targetPhase": "planning",
        })
        self.assertEqual(await resolve_planning_thread(self.workspace, ["revision-design"], "revision-design"), "revision-planning")

    async def test_live_runtime_wins_even_before_first_checkpoint(self):
        """真实运行中的新请求尚未保存首帧，也不能被旧现场抢走。"""
        await self.save("old")
        with patch("app.services.planning_thread_resolution.workflow_run_registry.active_run_ids",
                   side_effect=lambda workspace, thread_id: {"running"} if thread_id == "live" else set()), \
             patch("app.services.planning_thread_resolution.planning_thread_checkpoints", side_effect=AssertionError("真实运行优先，不应读取旧 checkpoint")):
            self.assertEqual(await resolve_planning_thread(self.workspace, ["old", "live"], "old"), "live")

    async def test_resolution_uses_standard_ag_ui_without_graph_or_file_writes(self):
        """定位动作完整返回 AG-UI 事件，不创建 Graph、继续任务或修改已有 checkpoint。"""
        await self.save("planning", as_node="planning_stage_entry")
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        db = Path(self.workspace) / ".devagentstudio/checkpoints/checkpoints.sqlite"
        before = db.read_bytes()
        request = ApplicationPlanningRecoveryRequest(action="resolve_thread", workspaceRoot=self.workspace,
            applicationId="app", candidateThreadIds=["design", "planning"])

        def forbidden_graph(**kwargs):
            """只读 Thread 定位不得初始化执行 Graph。"""
            self.fail("定位不应构造 Graph")

        frames = [frame async for frame in build_planning_recovery_stream(graph=forbidden_graph,
            payload={"threadId": "design", "runId": "locate-run"}, request=request, accept="text/event-stream")]
        events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]
        result = next(event["value"] for event in events if event.get("name") == "planning-thread-resolved")
        self.assertEqual(result["threadId"], "planning")
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertTrue(any(event["type"] == "STATE_SNAPSHOT" for event in events))
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(self.lifecycle.read_text(), "not a lifecycle")

    async def test_without_checkpoint_keeps_empty_stage_identity_for_documents(self):
        """新电脑没有本机数据库时保留空阶段会话身份，不建立执行库。"""
        with tempfile.TemporaryDirectory() as workspace:
            self.assertEqual(await resolve_planning_thread(workspace, ["empty-planning"], "empty-planning"), "empty-planning")
            self.assertEqual(list(Path(workspace).iterdir()), [])

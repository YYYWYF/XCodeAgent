"""真实 SQLite 验证目标接纳后才收口来源确认，生成失败仍保留目标恢复点。"""

import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt

from app.domain.execution_recovery import DurableExecutionRecord, DurableExecutionStatus
from app.domain.application_lifecycle import WorkbenchExecution
from app.graph.state import ProjectState
from app.graph.application_planning_workflow import build_application_planning_graph
from app.persistence.checkpoints import workflow_checkpointer, close_workflow_checkpointer_for_workspace
from app.persistence.execution_recovery import insert_execution, get_execution
from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle, load_application_lifecycle
from app.services.planning_source_handoff import settle_planning_source


def source_confirmation(state):
    """来源停在真实确认中断，只有用户明确交接后才能移除。"""
    interrupt({"mode": "revision_impact_confirmation"})
    return {}


def source_finalized(state):
    """仅用于声明来源 Graph 的原结束边。"""
    return {}


class PlanningSourceHandoffTests(unittest.IsolatedAsyncioTestCase):
    """测试只使用临时工作区，不读取或更新当前用户应用。"""

    async def asyncSetUp(self):
        """创建待确认来源 checkpoint、原执行记录及独立目标线程。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        self.saver = await workflow_checkpointer(workspace=self.workspace)
        builder = StateGraph(ProjectState)
        builder.add_node("classify_intent", source_confirmation)
        builder.add_node("finalize_direct_modification", source_finalized)
        builder.add_edge(START, "classify_intent")
        builder.add_edge("classify_intent", "finalize_direct_modification")
        builder.add_edge("finalize_direct_modification", END)
        self.source = builder.compile(checkpointer=self.saver)
        self.config = {"configurable": {"thread_id": "source"}}
        await self.source.ainvoke({"workspace": self.workspace, "status": "requires_user_input",
            "clarification": {"mode": "revision_impact_confirmation"}}, self.config)
        now = datetime.now(timezone.utc)
        await insert_execution(DurableExecutionRecord(run_id="source-run", thread_id="source",
            workspace=self.workspace, execution_kind="workbench", workflow_scope="conversation",
            first_node="classify_intent", status=DurableExecutionStatus.AWAITING_USER,
            started_at=now, updated_at=now))
        lifecycle = create_application_lifecycle(application_id="handoff", application_name="交接")
        lifecycle.active_executions = {
            run: WorkbenchExecution(runId=run, threadId=thread, ownerSessionId=thread,
                scope="application", targetId="application", phase="conversation",
                status="awaiting_user", startedAt=now, updatedAt=now)
            for run, thread in [("source-run", "source"), ("other-run", "other")]
        }
        write_application_lifecycle(self.workspace, lifecycle)
        self.state = {"workspace": self.workspace, "workflow_scope": "application_planning",
            "active_thread_id": "planning", "active_run_id": "planning-run",
            "request": "修改接口路径", "resume_from": "technical_planning_begin",
            "formal_revision": {"changeId": "change", "sourceThreadId": "source", "sourceRunId": "source-run"}}

    async def asyncTearDown(self):
        """释放临时工作区连接。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    async def test_target_failure_keeps_target_checkpoint_and_closes_source(self):
        """目标已接纳后即使模型失败也恢复目标，不重新弹来源影响确认。"""
        before = await self.source.aget_state(self.config)
        self.assertTrue(before.tasks[0].interrupts)
        async def failed_generation(state):
            """隔离模型，保留真实目标 Graph 的提交及异常边界。"""
            raise RuntimeError("模拟模型失败")

        with patch("app.graph.application_planning_workflow.technical_planning_begin", new=failed_generation):
            target = build_application_planning_graph(checkpointer=self.saver)
            with self.assertRaisesRegex(RuntimeError, "模拟模型失败"):
                await target.ainvoke(self.state, {"configurable": {"thread_id": "planning"}})
        source = await self.source.aget_state(self.config)
        self.assertEqual(source.next, ())
        self.assertEqual(source.values["status"], "completed")
        self.assertEqual(source.values["clarification"], {})
        self.assertFalse(any(task.interrupts for task in source.tasks))
        self.assertEqual((await get_execution(self.workspace, "source-run")).status, DurableExecutionStatus.COMPLETED)
        planning = await target.aget_state({"configurable": {"thread_id": "planning"}})
        self.assertTrue(planning.values["revision_source_handoff_complete"])
        self.assertEqual(planning.values["request"], "修改接口路径")
        self.assertEqual(planning.next, ("technical_planning_begin",))
        # 重复收口不会重建来源确认或运行原 Graph。
        await settle_planning_source(self.state, self.saver)
        self.assertEqual((await self.source.aget_state(self.config)).next, ())
        self.assertEqual(set(load_application_lifecycle(self.workspace).active_executions), {"other-run"})

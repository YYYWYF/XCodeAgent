"""验证指定节点调试只依赖当前 Thread，普通恢复仍保留原执行校验。"""

import asyncio
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.domain.application_lifecycle import WorkbenchExecutionStatus
from app.graph.state import ProjectState
from app.graph.workflow import route_workflow_start
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.workflow.node_debug import is_node_debug_request, read_node_debug_source
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.protocols.workflow.run_control import workflow_run_registry
from app.services.application_lifecycle import (
    ApplicationLifecycleConflictError, create_application_lifecycle, load_application_lifecycle,
    start_workbench_execution, update_workbench_execution, write_application_lifecycle,
)


class WorkflowNodeDebugTests(unittest.IsolatedAsyncioTestCase):
    """用真实 Graph checkpoint 与生命周期锁覆盖新执行及占用保护。"""

    async def asyncSetUp(self) -> None:
        """为每条用例创建独立工作区和已有业务 Thread。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        self.seen: list[dict] = []
        write_application_lifecycle(self.workspace, create_application_lifecycle(
            application_id="app", application_name="节点调试",
        ))

        def entry(state: ProjectState) -> dict:
            """保留生产 START 调度，确保实际进入本轮明确选择的测试节点。"""
            return {}

        def integration(state: ProjectState) -> dict:
            """记录节点收到的真实状态，避免调用模型或运行工程命令。"""
            self.seen.append(dict(state))
            return {"status": "completed", "phase": "integration_test", "quality_gate_passed": True}

        builder = StateGraph(ProjectState)
        builder.add_node("workflow_entry", entry)
        builder.add_node("integration_test", integration)
        builder.add_edge(START, "workflow_entry")
        builder.add_conditional_edges("workflow_entry", route_workflow_start, {"integration_test": "integration_test"})
        builder.add_edge("integration_test", END)
        self.graph = builder.compile(checkpointer=InMemorySaver())
        await self.graph.aupdate_state({"configurable": {"thread_id": "business-thread"}}, {
            "workspace": self.workspace, "request": "原业务测试要求", "active_run_id": "checkpoint-run",
            "active_thread_id": "business-thread", "build_execution_scope": {"type": "application", "targetId": "application"},
            "build_run_id": "build-binding", "tasks": [{"id": "done", "status": "completed"}],
            "code_change_sets": [{"id": "existing-change"}], "test_events": ["原事件"],
            "integration_build_checks_completed": True, "integration_build_results": [{"id": "old-build"}],
            "frontend_performance_decision": "skip", "repair_iteration": 3,
            "quality_gate_passed": True, "test_report_path": "old-report.md",
            "clarification": {"mode": "review_phase_confirmation"},
        }, as_node="integration_test")

    async def asyncTearDown(self) -> None:
        """全部异步执行结束后回收测试工程。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    def payload(self, run_id: str = "new-debug-run") -> dict:
        """同时放入错误旧编号，证明调试只使用请求 Thread 和当前 checkpoint。"""
        return {"threadId": "business-thread", "runId": run_id,
            "messages": [{"role": "user", "content": "从 integration_test 节点重新执行"}],
            "forwardedProps": {"workspaceRoot": self.workspace, "sessionId": "session",
                "workflowDebug": {"enabled": True, "resumeFrom": "integration_test"},
                "resumeReference": {"runId": "missing-receipt", "threadId": "wrong-thread"},
                "resumeExecutionRunId": "another-old-run",
                "buildExecutionScope": {"type": "page", "targetId": "wrong-page"}}}

    async def collect(self, payload: dict, *, allow_test: bool = True) -> list[dict]:
        """经完整 AG-UI Runtime 执行，只替换磁盘计划读取与测试前置业务资格。"""
        with (
            patch("app.protocols.workflow.request._project_plan_start_values", return_value={}),
            patch("app.protocols.workflow.request._debug_resume_values", return_value={}),
            patch("app.protocols.workflow.runtime.read_resume_source", new=AsyncMock(side_effect=AssertionError("调试不应读取旧 Run"))),
        ):
            if allow_test:
                with patch("app.services.development_artifacts.require_test_entry", side_effect=lambda workspace: load_application_lifecycle(workspace)):
                    frames = [frame async for frame in build_workflow_ag_ui_stream(graph=self.graph, payload=payload)]
            else:
                frames = [frame async for frame in build_workflow_ag_ui_stream(graph=self.graph, payload=payload)]
        return [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]

    async def test_debug_uses_current_thread_without_old_run_record(self) -> None:
        """旧编号不存在或互不匹配不阻止新执行，保留 Build 上下文并重新测试。"""
        events = await self.collect(self.payload())
        self.assertFalse([event for event in events if event["type"] == "RUN_ERROR"], events)
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        state = self.seen[0]
        self.assertEqual(state["active_run_id"], "new-debug-run")
        self.assertEqual(state["build_run_id"], "build-binding")
        self.assertEqual(state["tasks"][0]["status"], "completed")
        self.assertEqual(state["build_execution_scope"]["type"], "application")
        self.assertEqual(state["code_change_sets"], [{"id": "existing-change"}])
        self.assertEqual(state["test_events"], ["原事件"])
        self.assertFalse(state["integration_build_checks_completed"])
        self.assertEqual(state["integration_build_results"], [])
        self.assertEqual(state["frontend_performance_decision"], "")
        self.assertEqual(state["repair_iteration"], 0)
        self.assertFalse(state["quality_gate_passed"])
        self.assertIsNone(state["test_report_path"])
        self.assertEqual(state["clarification"], {})
        self.assertEqual(state["resume_execution_run_id"], "")

    async def test_debug_replaces_current_waiting_execution_without_source_run(self) -> None:
        """当前 Thread 的空闲占用可交接，旧聊天编号与当前登记无须相同。"""
        start_workbench_execution(self.workspace, scope="application", target_id="application", page_id=None,
            thread_id="business-thread", run_id="current-waiting", phase="integration_test", owner_session_id="session")
        update_workbench_execution(self.workspace, run_id="current-waiting", phase="integration_test",
            status=WorkbenchExecutionStatus.AWAITING_USER)
        events = await self.collect(self.payload())
        self.assertFalse([event for event in events if event["type"] == "RUN_ERROR"], events)
        self.assertEqual(len(self.seen), 1)
        self.assertNotIn("current-waiting", load_application_lifecycle(self.workspace).active_executions)

    async def test_debug_does_not_replace_running_or_other_session(self) -> None:
        """新的 Run 不能覆盖仍在运行、退出中或属于其他会话的占用。"""
        start_workbench_execution(self.workspace, scope="application", target_id="application", page_id=None,
            thread_id="business-thread", run_id="busy", phase="integration_test", owner_session_id="session")
        for status in (WorkbenchExecutionStatus.RUNNING, WorkbenchExecutionStatus.STOPPING):
            update_workbench_execution(self.workspace, run_id="busy", phase="integration_test", status=status)
            with self.assertRaisesRegex(ApplicationLifecycleConflictError, "仍在运行或退出"):
                start_workbench_execution(self.workspace, scope="application", target_id="application", page_id=None,
                    thread_id="business-thread", run_id="new", phase="integration_test", owner_session_id="session", node_debug=True)
        update_workbench_execution(self.workspace, run_id="busy", phase="integration_test", status=WorkbenchExecutionStatus.STOPPED)
        with self.assertRaisesRegex(ApplicationLifecycleConflictError, "其他会话"):
            start_workbench_execution(self.workspace, scope="application", target_id="application", page_id=None,
                thread_id="business-thread", run_id="new", phase="integration_test", owner_session_id="other", node_debug=True)

    async def test_debug_keeps_workspace_isolation(self) -> None:
        """即使采用共享 checkpoint，调试仍不能读取其他工程的 Thread。"""
        payload = self.payload()
        payload["forwardedProps"]["workspaceRoot"] = str(self.directory.name + "-other")
        with self.assertRaisesRegex(ValueError, "不属于当前应用"):
            await read_node_debug_source(self.graph, payload)

    async def test_debug_keeps_live_thread_and_draining_worker_protection(self) -> None:
        """使用现有实时登记识别运行及退出中的工作，不在生命周期登记时重复查询 Worker。"""
        task = asyncio.create_task(asyncio.Event().wait())
        workflow_run_registry.register("live-run", task, workspace=self.workspace, thread_id="business-thread")
        try:
            events = await self.collect(self.payload())
            self.assertTrue(any(event["type"] == "RUN_ERROR" for event in events))
            self.assertEqual(self.seen, [])
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            # 外层 Task 退出但同步 Worker 尚未退出时，现有登记仍能定位其 Thread。
            with patch("app.protocols.workflow.run_control.active_worker_runs", return_value={"live-run"}):
                events = await self.collect(self.payload("next-debug-run"))
            self.assertTrue(any(event["type"] == "RUN_ERROR" for event in events))
            self.assertEqual(self.seen, [])
        finally:
            workflow_run_registry.unregister("live-run", task)
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    async def test_debug_keeps_test_entry_gate(self) -> None:
        """去掉旧 Run 资格校验不会绕过集成测试自身的开发完成门禁。"""
        events = await self.collect(self.payload(), allow_test=False)
        self.assertEqual(self.seen, [])
        self.assertTrue(any("development_artifacts_incomplete" in json.dumps(event) for event in events), events)

    def test_confirmation_and_recovery_are_not_node_debug(self) -> None:
        """普通确认与恢复没有 workflowDebug，不进入节点调试路径。"""
        for field in ("clarificationAnswers", "workflowAction", "executionRecovery", "planControlAction"):
            payload = self.payload()
            payload["forwardedProps"].pop("workflowDebug")
            payload["forwardedProps"][field] = {"confirm": True}
            self.assertFalse(is_node_debug_request(payload))

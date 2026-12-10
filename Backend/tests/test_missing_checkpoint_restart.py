"""缺失现场时真实重进开发节点，保留目标、确认及并发边界。"""

import tempfile
import unittest
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, END

from app.domain.execution_recovery import DurableExecutionRecord
from app.graph.state import ProjectState
from app.persistence.execution_recovery import insert_execution
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.workflow.lifecycle import fail_workflow_lifecycle
from app.protocols.workflow.resume_source import read_resume_source, WorkflowResumeReference
from app.services.application_lifecycle import start_workbench_execution, load_application_lifecycle
from app.services.business_node_retry import prepare_business_node_retry, retry_action_plan
from app.services.missing_checkpoint_restart import missing_checkpoint_node
from app.services.stage_artifacts import ArtifactStateGraph
from app.services.workspace_checkpoint_reconciliation import reconcile_missing_workspace_checkpoints
from tests.test_workflow_run_control import _write_ready_workbench_lifecycle


class MissingCheckpointRestartTests(unittest.IsolatedAsyncioTestCase):
    """使用真实执行记录和 Graph，验证无现场不等于没有操作入口。"""

    async def asyncSetUp(self):
        """创建只有当前开发身份和执行记录、没有 checkpoint 的工作区。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        _write_ready_workbench_lifecycle(self.workspace)
        start_workbench_execution(self.workspace, scope="page", target_id="page-a", page_id="page-a",
            thread_id="thread", run_id="source", phase="build", owner_session_id="session")
        fail_workflow_lifecycle(self.workspace, run_id="source", phase="build", error=RuntimeError("failed"))
        now = datetime.now(timezone.utc)
        self.source = DurableExecutionRecord(run_id="source", thread_id="thread", owner_session_id="session",
            workspace=self.workspace, execution_kind="workbench", first_node="api_design_readiness_gate",
            current_node="build", status="failed", started_at=now, updated_at=now)
        await insert_execution(self.source)
        self.received = []

        def build(state):
            """记录真实新执行收到的输入，不调用外部模型。"""
            self.received.append(state)
            return {"status": "completed"}

        builder = ArtifactStateGraph(ProjectState)
        builder.add_node("build", build)
        builder.add_edge(START, "build")
        builder.add_edge("build", END)
        self.graph = builder.compile(checkpointer=InMemorySaver())

    async def asyncTearDown(self):
        """关闭本测试可能构建的 SQLite 连接，释放工作区租约。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        from app.workspace.run_lease import workspace_run_leases
        owner = workspace_run_leases.active_owner(workspace_root=self.workspace, project_id=None)
        if owner:
            workspace_run_leases.release_run(workspace_root=self.workspace, run_id=owner.run_id)
        self.directory.cleanup()

    async def test_missing_scene_restarts_recorded_node_in_real_graph(self):
        """默认重进原节点，范围来自当前目标，不把它退回第一次进入的节点。"""
        plan = await retry_action_plan(self.source, self.graph)
        self.assertEqual(plan.primary_action.target_node, "build")
        context = await prepare_business_node_retry(self.source, self.graph)
        try:
            result = await self.graph.ainvoke(context.fork_snapshot.values, context.fork_config)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(len(self.received), 1)
            self.assertEqual(self.received[0]["build_execution_scope"], {"type": "page", "targetId": "page-a"})
            self.assertEqual(self.received[0]["clarification"], {})
            self.assertNotEqual(context.new_run_id, self.source.run_id)
        finally:
            context.workspace_lease.release()

    async def test_projection_exposes_restart_without_creating_checkpoint_database(self):
        """读操作允许展示重新执行，不为构造恢复按钮生成一个空现场。"""
        from app.services.execution_recovery_projection import resolve_execution_recovery_projection
        projection = await resolve_execution_recovery_projection(self.workspace,
            active_workbench_run_ids={self.source.run_id})
        self.assertIsNone(projection.error)
        self.assertEqual(projection.candidates[0].current_node, "build")
        self.assertTrue(projection.candidates[0].can_continue)
        self.assertFalse((Path(self.workspace) / ".devagentstudio/checkpoints/checkpoints.sqlite").exists())

    async def test_attach_releases_lock_but_keeps_restartable_target(self):
        """重新打开工作区不会清掉有节点执行记录的入口，也不保留旧运行锁。"""
        await reconcile_missing_workspace_checkpoints(self.workspace)
        lifecycle = load_application_lifecycle(self.workspace)
        self.assertIn(self.source.run_id, lifecycle.active_executions)
        self.assertEqual(lifecycle.resource_locks.pages, {})
        self.assertFalse((Path(self.workspace) / ".devagentstudio/checkpoints/checkpoints.sqlite").exists())
        from app.workspace.run_lease import workspace_run_leases
        lease = workspace_run_leases.acquire(workspace_root=self.workspace, project_id=None,
            thread_id="thread", run_id="source")
        try:
            await reconcile_missing_workspace_checkpoints(self.workspace)
            self.assertIsNone(workspace_run_leases.active_owner(workspace_root=self.workspace, project_id=None))
        finally:
            lease.release()

    async def test_resume_source_rebuilds_missing_scene_and_keeps_server_target(self):
        """原卡提交缺少现场时从服务端节点重新开始，不接受客户端伪造范围。"""
        from app.protocols.workflow.request import workflow_run_inputs
        payload = {"threadId": "thread", "runId": "new", "request": "继续",
            "forwardedProps": {"workspaceRoot": self.workspace, "sessionId": "session",
                "resumeReference": {"runId": "source", "threadId": "thread"}}}
        graph, values = await read_resume_source(self.graph, payload,
            WorkflowResumeReference(runId="source", threadId="thread"))
        inputs = workflow_run_inputs(payload, server_state=values)
        self.assertIs(graph, self.graph)
        self.assertEqual(inputs["resume_from"], "build")
        self.assertEqual(inputs["resume_values"]["build_execution_scope"], {"type": "page", "targetId": "page-a"})

    async def test_missing_scene_continuation_completes_original_ag_ui_lifecycle(self):
        """沿真实 AG-UI 入口重跑节点，缺失现场不会变成错误回执或缺少终帧。"""
        from app.protocols.workflow import build_workflow_ag_ui_stream
        payload = {"threadId": "thread", "runId": "new-stream", "request": "继续",
            "forwardedProps": {"workspaceRoot": self.workspace, "sessionId": "session",
                "resumeReference": {"runId": "source", "threadId": "thread"}}}
        frames = [frame async for frame in build_workflow_ag_ui_stream(graph=self.graph, payload=payload)]
        events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        self.assertEqual(len(self.received), 1)
        self.assertEqual(self.received[0]["resume_from"], "build")
        self.assertEqual(self.received[0]["selectedPageId"], "page-a")

    async def test_missing_scene_recovery_button_executes_real_node(self):
        """恢复按钮沿原独立 AG-UI 协议重进节点，替换外部工作流工厂以隔离模型。"""
        from app.protocols.execution_recovery import build_execution_recovery_ag_ui_stream
        payload = {"forwardedProps": {"workspaceRoot": self.workspace,
            "executionRecovery": {"action": "continue", "sourceRunId": "source"}}}
        with patch("app.protocols.execution_recovery.recovery_graph_for_execution", AsyncMock(return_value=self.graph)):
            frames = [frame async for frame in build_execution_recovery_ag_ui_stream(payload=payload)]
        events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        self.assertNotIn("RETRY_ENTRY_NOT_FOUND", "".join(frames))
        self.assertEqual(len(self.received), 1)
        self.assertEqual(self.received[0]["resume_from"], "build")

    async def test_missing_scene_does_not_accept_other_session_or_superseded_run(self):
        """缺失现场不撤销身份和最新执行校验。"""
        payload = {"forwardedProps": {"workspaceRoot": self.workspace, "sessionId": "other"}}
        reference = WorkflowResumeReference(runId="source", threadId="thread")
        with self.assertRaisesRegex(ValueError, "其他会话"):
            await read_resume_source(self.graph, payload, reference)
        await insert_execution(self.source.model_copy(update={"run_id": "newer",
            "started_at": self.source.started_at + timedelta(seconds=1)}))
        with self.assertRaisesRegex(ValueError, "新运行替换"):
            await read_resume_source(self.graph, payload, reference)

    async def test_retry_does_not_restart_superseded_missing_scene(self):
        """旧入口点击晚于新执行登记时，不能借现场缺失抢回运行归属。"""
        await insert_execution(self.source.model_copy(update={"run_id": "newer",
            "started_at": self.source.started_at + timedelta(seconds=1)}))
        before = load_application_lifecycle(self.workspace)
        with self.assertRaisesRegex(Exception, "新的执行"):
            await prepare_business_node_retry(self.source, self.graph)
        self.assertEqual(load_application_lifecycle(self.workspace), before)

    async def test_checkpoint_read_error_does_not_restart_or_handoff(self):
        """无法读取与不存在严格区分，读取故障不能重复启动真实操作。"""
        graph = SimpleNamespace(aget_state=AsyncMock(side_effect=OSError("locked")), nodes={"build": None})
        before = load_application_lifecycle(self.workspace)
        with self.assertRaisesRegex(Exception, "暂时无法读取"):
            await prepare_business_node_retry(self.source, graph)
        self.assertEqual(load_application_lifecycle(self.workspace), before)

    def test_missing_internal_repair_scene_rechecks_unit_test(self):
        """内部修复状态缺失时重新测试，不能伪造已批准的修复上下文。"""
        source = self.source.model_copy(update={"current_node": "unit_test_repair"})
        self.assertEqual(missing_checkpoint_node(source,
            SimpleNamespace(nodes={"unit_test": None, "unit_test_repair": None})), "unit_test")
        self.assertEqual(missing_checkpoint_node(source.model_copy(update={"workflow_scope": "conversation"})), "")

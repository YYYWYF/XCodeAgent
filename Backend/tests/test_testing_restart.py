"""集成测试中断后冷打开和整阶段重测的合同回归。"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.domain.execution_recovery import DurableExecutionRecord, DurableExecutionStatus
from app.persistence.checkpoints import close_workflow_checkpointer, workflow_checkpointer
from app.persistence.execution_recovery import insert_execution, update_execution_status
from app.protocols.application_lifecycle import build_application_lifecycle_ag_ui_stream
from app.protocols.execution_recovery import build_execution_recovery_ag_ui_stream
from app.services.application_lifecycle import (
    ensure_application_lifecycle, load_application_lifecycle, start_workbench_execution,
)
from app.services.stage_restart import stage_restart_node, stage_restart_plan
from app.workspace.prd_documents import compile_prd
from tests.test_merged_prd import MARKDOWN


class StageRestartCase(unittest.IsolatedAsyncioTestCase):
    """为整阶段重跑建立独立的工作区、执行索引与真实 AG-UI 读取入口。"""

    phase = "integration_test"
    first_node = "test_phase_confirmation"

    async def asyncSetUp(self):
        """在独立临时目录登记一项没有旧 checkpoint 的中断任务。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addAsyncCleanup(close_workflow_checkpointer)
        self.root = Path(directory.name).resolve()
        self.workspace = str(self.root)
        ensure_application_lifecycle(self.workspace, application_id="app", application_name="测试")
        start_workbench_execution(self.workspace, scope="application", target_id="application", page_id=None,
                                  thread_id="thread", run_id="source", owner_session_id="session",
                                  phase=self.phase)
        now = datetime.now(timezone.utc)
        self.source = DurableExecutionRecord(
            run_id="source", thread_id="thread", workspace=self.workspace, project_id="app",
            execution_kind="workbench", first_node=self.first_node, current_node=self.phase,
            owner_session_id="session", started_at=now, updated_at=now, ended_at=now,
            status=DurableExecutionStatus.INTERRUPTED,
        )
        await insert_execution(self.source)

    async def read(self, *, session=True, action="workspace_attach", thread="thread"):
        """分别模拟从首页打开项目、选中会话和手动同步。"""
        request = {"action": action, "workspaceRoot": self.workspace}
        if session:
            request.update(sessionId="session", sessionThreadId=thread)
            if action == "workspace_attach":
                request["reconcileWorkspace"] = False
        frames = [frame async for frame in build_application_lifecycle_ag_ui_stream(
            payload={"threadId": "control", "runId": "query", "messages": []}, lifecycle_input=request)]
        events = [json.loads(frame.removeprefix("data:").strip()) for frame in frames]
        self.assertEqual(events[-1]["type"], "RUN_FINISHED", events[-1])
        result = next(event["value"] for event in events if event.get("name") == "application-lifecycle")
        return result["lifecycle"]


class TestingRestartTests(StageRestartCase):
    """使用真实工作区索引和 AG-UI 动作，只替换工程构建与外部依赖。"""

    async def test_open_without_checkpoint_does_not_probe_retry_or_remove_testing(self):
        """不存在检查点时仍保留重测动作，首次扫描和会话读取都不做前置产物复核。"""
        # 模拟进程突然退出，旧任务尚未写入中断状态，也没有存活的租约。
        await update_execution_status(workspace=self.workspace, run_id="source", status=DurableExecutionStatus.RUNNING)
        with (
            patch("app.services.stage_prerequisites.regeneration_for_retry", side_effect=AssertionError) as retry,
            patch("app.services.execution_recovery_projection.checkpoint_thread_exists", side_effect=AssertionError) as exists,
            patch("app.services.session_checkpoint_reconciliation.reconcile_session_checkpoint", side_effect=AssertionError) as restore,
            patch("app.services.document_review_assets.project_document_review_availability", side_effect=AssertionError) as review,
        ):
            for state in (await self.read(session=False), await self.read(), await self.read(action="get"),
                          await self.read(thread="visible-test-session")):
                candidate, = state["extensions"]["executionRecovery"]["candidates"]
                self.assertEqual(candidate["executionStatus"], "interrupted")
                self.assertFalse(candidate["canContinue"])
                self.assertEqual(candidate["recoveryActionPlan"]["primaryAction"]["label"], "重新测试")
                self.assertEqual(state["activeExecutions"]["source"]["status"], "failed")
                self.assertIsNone(state["resourceLocks"]["application"])
            for operation in (retry, exists, restore, review):
                operation.assert_not_called()
        self.assertFalse((self.root / ".devagentstudio/checkpoints/checkpoints.sqlite").exists())
        await self.run_fresh_test(candidate)

    async def test_restart_uses_current_files_and_fresh_graph_input(self):
        """带有旧成功结果的线程只从 START 执行新一轮测试，后续确认仍须用户操作。"""
        from app.graph.workflow import workflow_graph_for_request

        graph = await workflow_graph_for_request(workspace=self.workspace, project_id="app")
        config = {"configurable": {"thread_id": "thread"}}
        await graph.aupdate_state(config, {"active_run_id": "source", "owner_session_id": "session",
            "workspace": self.workspace, "quality_gate_passed": True, "repair_iteration": 3,
            "test_report": {"old": True}, "frontend_performance_decision": "skip",
            "integration_build_checks_completed": True, "integration_build_results": [{"passed": True}],
            "status": "completed", "unit_test_gate_passed": True, "build_summary": {"status": "completed"}},
            as_node="test_phase_confirmation")
        saver = await workflow_checkpointer(workspace=self.workspace)
        old_id = (await saver.aget_tuple(config)).config["configurable"]["checkpoint_id"]
        read_tuple = saver.aget_tuple
        old_reads = []

        async def track_checkpoint(config):
            """允许新一轮写入和读取自己的进度，检测是否读回了上次的快照。"""
            snapshot = await read_tuple(config)
            if snapshot and snapshot.config["configurable"]["checkpoint_id"] == old_id:
                old_reads.append(old_id)
            return snapshot

        with patch.object(saver, "aget_tuple", side_effect=AssertionError("不应读取旧存档")) as read:
            await self.read(session=False)
            lifecycle = await self.read()
            read.assert_not_called()
        candidate, = lifecycle["extensions"]["executionRecovery"]["candidates"]
        with patch.object(saver, "aget_tuple", track_checkpoint):
            await self.run_fresh_test(candidate)
            self.assertEqual(old_reads, [])

    async def run_fresh_test(self, candidate):
        """用当前产品文档运行实际测试子图，并验证重测按钮只能使用一次。"""
        plan = candidate["recoveryActionPlan"]
        request = {"forwardedProps": {"workspaceRoot": self.workspace, "executionRecovery": {
            "action": "execute", "incidentId": plan["incidentId"], "actionId": plan["primaryAction"]["actionId"],
        }}}
        # 在打开工作台后更新工程文件，真实节点应读取点击重测时的新版本。
        product = compile_prd(MARKDOWN, confirmed=True)
        for path, content in product.files(self.root / ".devagentstudio").items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        received = []

        def checks(state, *, phase, include_backend_startup, on_progress):
            """跑到真实测试子图的首项构建检查，只替代构建和 Java 启动命令。"""
            self.assertEqual(phase, "build")
            self.assertTrue(include_backend_startup)
            received.append(state)
            return {"test_results": [{"id": name, "name": name, "passed": True, "skipped": False}
                                     for name in ("frontend_install", "frontend_build", "backend_build", "backend_startup")]}

        with (
            patch("app.services.development_artifacts.require_test_entry", side_effect=load_application_lifecycle),
            patch("app.services.checkpoint_execution.read_checkpoint_execution", side_effect=AssertionError) as old,
            patch("app.graph.subgraphs.testing.run_integration_checks", side_effect=checks),
            patch("app.graph.subgraphs.testing.frontend_performance_available", return_value=True),
            patch("app.graph.subgraphs.testing.frontend_build_passed", return_value=True),
        ):
            frames = "".join([frame async for frame in build_execution_recovery_ag_ui_stream(payload=request)])
            old.assert_not_called()
        self.assertEqual(len(received), 1, frames[-1200:])
        state = received[0]
        self.assertNotEqual(state["active_run_id"], "source")
        self.assertEqual(state["requirement_spec"]["sourceSha256"], product.spec["sourceSha256"])
        self.assertEqual(state["repair_iteration"], 0)
        self.assertFalse(state["quality_gate_passed"])
        self.assertFalse(state["integration_build_checks_completed"])
        self.assertEqual(state["integration_build_results"], [])
        self.assertEqual(state["test_report"], {})
        self.assertFalse(state["frontend_performance_decision"])
        self.assertIn("RUN_FINISHED", frames)
        self.assertIn("frontend_performance_confirmation", frames)
        self.assertNotIn("source", load_application_lifecycle(self.workspace).active_executions)
        # 原按钮的重放不得夺回新一轮测试的确认或二次发起测试。
        with patch("app.protocols.execution_recovery.report_action"):
            repeated = "".join([frame async for frame in build_execution_recovery_ag_ui_stream(payload=request)])
        self.assertIn("STALE_RECOVERY_ACTION", repeated)

    async def test_other_stages_live_work_and_confirmations_are_not_restarted(self):
        """保留其他阶段、仍在执行的测试、其他会话及用户待确认卡的原边界。"""
        lifecycle = load_application_lifecycle(self.workspace)
        for node in ("build", "unit_test", "unit_test_repair", "test_phase_confirmation", "review_phase_confirmation", "acceptance_phase_confirmation", "acceptance"):
            self.assertFalse(stage_restart_node(self.source.model_copy(update={"current_node": node})))
        self.assertFalse(stage_restart_node(self.source.model_copy(update={"workflow_scope": "conversation"})))
        for status in (DurableExecutionStatus.RUNNING, DurableExecutionStatus.AWAITING_USER,
                       DurableExecutionStatus.COMPLETED, DurableExecutionStatus.CANCELLED):
            self.assertIsNone(stage_restart_plan(self.source.model_copy(update={"status": status}), lifecycle))
        self.assertIsNone(stage_restart_plan(self.source.model_copy(update={"owner_session_id": "other"}), lifecycle))
        with patch("app.services.checkpoint_execution.execution_is_live", return_value=True):
            self.assertIsNone(stage_restart_plan(self.source, lifecycle))
        repair = self.source.model_copy(update={"current_node": "small_task_repair", "status": DurableExecutionStatus.FAILED})
        self.assertEqual(stage_restart_plan(repair, lifecycle).primary_action.target_node, "integration_test")

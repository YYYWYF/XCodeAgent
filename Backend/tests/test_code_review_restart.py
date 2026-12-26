"""审查中断后工作台直接展示重审，用户操作只从当前工程开始全量扫描。"""

from pathlib import Path
from unittest.mock import patch

from app.domain.execution_recovery import DurableExecutionStatus
from app.graph.workflow import workflow_graph_for_request
from app.persistence.checkpoints import workflow_checkpointer
from app.persistence.execution_recovery import update_execution_status
from app.protocols.execution_recovery import build_execution_recovery_ag_ui_stream
from app.services.application_lifecycle import load_application_lifecycle
from app.services.stage_restart import stage_restart_plan
from tests.test_testing_restart import StageRestartCase


class CodeReviewRestartTests(StageRestartCase):
    """覆盖打开、签发、点击重审和新一轮的确认门。"""

    phase = "code_review"
    first_node = "review_phase_confirmation"

    async def read_restart_request(self):
        """打开项目、切换审查会话及同步均不得读取审查现场或校验前置文件。"""
        with (
            patch("app.services.stage_prerequisites.regeneration_for_retry", side_effect=AssertionError) as retry,
            patch("app.services.execution_recovery_projection.checkpoint_thread_exists", side_effect=AssertionError) as exists,
            patch("app.services.session_checkpoint_reconciliation.reconcile_session_checkpoint", side_effect=AssertionError) as restore,
            patch("app.services.document_review_assets.project_document_review_availability", side_effect=AssertionError) as review,
        ):
            for current in (await self.read(session=False), await self.read(), await self.read(action="get"),
                            await self.read(thread="visible-review-session")):
                candidate, = current["extensions"]["executionRecovery"]["candidates"]
                self.assertFalse(candidate["canContinue"])
                self.assertEqual(candidate["reasonCode"], "REVIEW_STAGE_RESTART")
                plan = candidate["recoveryActionPlan"]
                action = plan["primaryAction"]
                self.assertEqual((action["kind"], action["label"], action["targetNode"]),
                                 ("restart_stage", "重新审查", "code_review"))
                self.assertIsNone(current["resourceLocks"]["application"])
            for operation in (retry, exists, restore, review):
                operation.assert_not_called()
        return {"forwardedProps": {"workspaceRoot": self.workspace, "executionRecovery": {
            "action": "execute", "incidentId": plan["incidentId"], "actionId": action["actionId"],
        }}}

    async def run_scan(self, request, *, issues):
        """模拟只读审查模型，实际走新 Run、审查子图、写报告和用户确认。"""
        file = self.root / "frontend/src/current.ts"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("export const version = 2", encoding="utf-8")
        received = []

        def scan(state, workspace, *, on_tool_activity, review_mode="full", review_files=None):
            """读取点击时的工程，若沿用旧问题、旧文件范围或修复授权则测试失败。"""
            self.assertEqual(workspace, self.workspace)
            self.assertEqual(review_mode, "full")
            self.assertFalse(review_files)
            self.assertEqual(state["code_review_mode"], "full")
            for key in ("code_review_result", "code_review_retry", "code_review_repair_confirmation",
                        "code_review_repair_iteration", "code_review_build_results", "acceptance_phase_confirmation"):
                self.assertFalse(state.get(key), key)
            source = (Path(workspace) / "frontend/src/current.ts").read_text(encoding="utf-8")
            self.assertEqual(source, "export const version = 2")
            received.append(state["active_run_id"])
            return {"status": "completed", "summary": "审查完成", "issues": issues, "review_mode": review_mode}

        with (
            patch("app.graph.subgraphs.code_review.analyze_workspace_code", side_effect=scan),
            patch("app.graph.subgraphs.code_review.run_project_restart_validation", side_effect=AssertionError) as launch,
            patch("app.protocols.execution_recovery.report_action"),
        ):
            with patch("app.services.checkpoint_execution.read_checkpoint_execution", side_effect=AssertionError) as old:
                frames = "".join([frame async for frame in build_execution_recovery_ag_ui_stream(payload=request)])
                old.assert_not_called()
            launch.assert_not_called()
            self.assertEqual(len(received), 1, frames[-1400:])
            self.assertNotEqual(received[0], "source")
            self.assertIn("RUN_FINISHED", frames)
            report = self.root / ".devagentstudio/reports/code-review.md"
            self.assertIn("审查模式：全量审查", report.read_text(encoding="utf-8"))
            current = load_application_lifecycle(self.workspace)
            self.assertNotIn("source", current.active_executions)
            pending = current.active_executions[received[0]].pending_interaction
            self.assertEqual(pending.type, "code_review_repair_confirmation" if issues else "acceptance_phase_confirmation")
            # 新一轮真正的待确认状态仍能重开，不能因同一线程曾中断就始终显示“重新审查”。
            reopened = await self.read()
            self.assertIsNone(reopened["extensions"]["executionRecovery"].get("error"))
            self.assertEqual(reopened["extensions"]["executionRecovery"]["candidates"], [])
            self.assertEqual(reopened["extensions"]["sessionWorkflow"]["runId"], received[0])
            self.assertEqual(reopened["activeExecutions"][received[0]]["pendingInteraction"]["type"], pending.type)
            # 旧按钮不能抢回待确认的新审查，也不能触发第二轮。
            repeated = "".join([frame async for frame in build_execution_recovery_ag_ui_stream(payload=request)])
            self.assertIn("STALE_RECOVERY_ACTION", repeated)
            self.assertEqual(len(received), 1)

    async def test_orphan_without_checkpoint_can_restart_and_wait_for_acceptance(self):
        """原进程直接退出，连 checkpoint 库都没有，仍可重审并停在验收确认。"""
        await update_execution_status(workspace=self.workspace, run_id="source", status=DurableExecutionStatus.RUNNING)
        request = await self.read_restart_request()
        self.assertFalse((self.root / ".devagentstudio/checkpoints/checkpoints.sqlite").exists())
        await self.run_scan(request, issues=[])

    async def test_failed_repair_does_not_reuse_checkpoint_or_approval(self):
        """旧线程即使已批准局部修复也只发起一次新扫描，发现问题后重新等待修复确认。"""
        await update_execution_status(workspace=self.workspace, run_id="source", status=DurableExecutionStatus.FAILED)
        graph = await workflow_graph_for_request(workspace=self.workspace, project_id="app")
        cfg = {"configurable": {"thread_id": "thread"}}
        await graph.aupdate_state(cfg, {
            "active_run_id": "source", "owner_session_id": "session", "workspace": self.workspace,
            "code_review_mode": "diff", "code_review_result": {"issues": [{"id": "old"}]},
            "code_review_repair_confirmation": {"action": "repair_all"}, "code_review_repair_iteration": 3,
            "code_review_retry": {"available": True, "target": "repair"},
            "code_review_build_results": [{"passed": True}], "acceptance_phase_confirmation": {"action": "confirm"},
            "quality_gate_passed": True, "status": "completed",
        }, as_node="review_phase_confirmation")
        saver = await workflow_checkpointer(workspace=self.workspace)
        original = saver.aget_tuple
        old_id = (await original(cfg)).config["configurable"]["checkpoint_id"]
        old_reads = []

        async def track(config):
            """新 Run 可以用自己的记录，不能取回旧快照。"""
            result = await original(config)
            if result and result.config["configurable"]["checkpoint_id"] == old_id:
                old_reads.append(old_id)
            return result

        with patch.object(saver, "aget_tuple", side_effect=AssertionError) as read:
            request = await self.read_restart_request()
            read.assert_not_called()
        with patch.object(saver, "aget_tuple", track):
            await self.run_scan(request, issues=[{"id": "new", "title": "本轮发现的问题"}])
            self.assertEqual(old_reads, [])

    async def test_active_review_and_other_owners_cannot_restart(self):
        """运行中、主动暂停、正常待确认及跨会话不提供重审入口。"""
        lifecycle = load_application_lifecycle(self.workspace)
        for status in (DurableExecutionStatus.RUNNING, DurableExecutionStatus.AWAITING_USER,
                       DurableExecutionStatus.COMPLETED, DurableExecutionStatus.CANCELLED, DurableExecutionStatus.STOPPED):
            self.assertIsNone(stage_restart_plan(self.source.model_copy(update={"status": status}), lifecycle))
        for update in ({"owner_session_id": "other"}, {"workflow_scope": "conversation"},
                       {"current_node": "review_phase_confirmation"}, {"current_node": "acceptance"}):
            self.assertIsNone(stage_restart_plan(self.source.model_copy(update=update), lifecycle))
        with patch("app.services.checkpoint_execution.execution_is_live", return_value=True):
            self.assertIsNone(stage_restart_plan(self.source, lifecycle))

    async def test_previous_repair_advice_cannot_start_a_new_review(self):
        """重审不接受旧修复建议，拒绝后保留原按钮和执行归属。"""
        request = await self.read_restart_request()
        request["forwardedProps"]["executionRecovery"]["retryAdvice"] = "沿用旧修复"
        with patch("app.protocols.execution_recovery.report_action"):
            frames = "".join([frame async for frame in build_execution_recovery_ag_ui_stream(payload=request)])
        self.assertIn("RETRY_ADVICE_NOT_MODEL_DRIVEN", frames)
        self.assertEqual(list(load_application_lifecycle(self.workspace).active_executions), ["source"])
        self.assertEqual((await self.read_restart_request())["forwardedProps"]["executionRecovery"]["actionId"],
                         request["forwardedProps"]["executionRecovery"]["actionId"])

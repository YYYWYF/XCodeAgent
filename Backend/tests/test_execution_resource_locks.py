from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

from app.domain.application_lifecycle import (
    ApplicationLifecycleStage,
    ApplicationLifecycleStatus,
    ExecutionResourceClaim,
    ExecutionResourceType,
    PendingInteractionType,
    WorkbenchExecutionStatus,
)
from app.protocols.workflow.lifecycle import (
    begin_workflow_lifecycle,
    project_workflow_lifecycle_boundary,
)
from app.protocols.workflow.request import workflow_run_inputs
from app.services.application_lifecycle import (
    ApplicationLifecycleConflictError,
    create_application_lifecycle,
    end_workbench_execution,
    expand_workbench_execution_resources,
    load_application_lifecycle,
    start_workbench_execution,
    stop_workbench_execution,
    update_workbench_execution,
    write_application_lifecycle,
)
from app.services.execution_resource_scope import resolve_execution_resource_claims
from app.workspace.task_documents import (
    build_task_plan_pending_json_path,
    write_pending_build_task_plan_atomic,
)
from tests.entity_design_test_utils import confirm_entity_designs


class ExecutionResourceLockTests(unittest.TestCase):
    """验证页面、API、数据源资源锁的解析和完整生命周期。"""

    def test_application_test_entry_consumes_waiting_confirmation_without_checkpoint(self) -> None:
        """全局测试可在刷新后从 Lifecycle 原子接管最后一个开发确认，无需原 checkpoint。"""
        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(directory, scope="page", target_id="orders", page_id="orders",
                thread_id="old-thread", run_id="old-run", phase="test_phase_confirmation")
            waiting = update_workbench_execution(directory, run_id="old-run", phase="test_phase_confirmation",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.TEST_PHASE_CONFIRMATION, pending_payload={})
            with patch("app.services.development_artifacts.require_test_entry", return_value=waiting) as gate:
                payload = begin_workflow_lifecycle({"workspace": directory, "workflow_action": "start_testing",
                    "resume_values": {"build_execution_scope": {"type": "application", "targetId": "application"}}},
                    thread_id="test-thread", run_id="test-run", phase="integration_test")
            assert payload is not None
            self.assertGreaterEqual(gate.call_count, 2)
            self.assertNotIn("old-run", payload["activeExecutions"])
            self.assertEqual(payload["activeExecutions"]["test-run"]["scope"], "application")

    def test_application_test_entry_rejects_incomplete_catalog(self) -> None:
        """绕过前端按钮直接提交时，后台仍阻止未完成的应用进入测试。"""
        from app.services.development_artifacts import DevelopmentArtifactsIncompleteError
        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            with self.assertRaises(DevelopmentArtifactsIncompleteError):
                begin_workflow_lifecycle({"workspace": directory, "workflow_action": "start_testing",
                    "resume_values": {}}, thread_id="test-thread", run_id="test-run", phase="integration_test")
            self.assertFalse(load_application_lifecycle(directory).active_executions)

    def test_confirm_commit_broadcasts_terminal_pending_refresh(self) -> None:
        """Confirm 提交点之后的 lifecycle event 必须立即广播 Pending 终态。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="application",
                target_id="application",
                page_id=None,
                thread_id="thread-confirm",
                run_id="run-confirm",
                phase="prepare_build_tasks",
            )
            state = {"workspace": directory}
            write_pending_build_task_plan_atomic(
                state,
                {
                    "schema_version": "build-dag.v4",
                    "status": "ready",
                    "unit_graph": {
                        "schema_version": "build-unit-graph.v3",
                        "nodes": [],
                        "edges": [],
                        "validation": {"is_valid": True, "errors": []},
                    },
                    "build_units": {},
                    "task_registry": {},
                    "task_graph": {
                        "validation": {"is_valid": True, "errors": []},
                        "nodes": [],
                        "edges": [],
                        "topological_order": [],
                    },
                },
                owner_session_id="session-confirm",
                planning_run_id="planning-confirm",
                workflow_run_id="run-confirm",
                base_confirmed_plan_digest=None,
                input_fingerprint="a" * 64,
                build_execution_scope={"type": "application", "targetId": "application"},
                created_at="2026-09-11T00:00:00Z",
                planning_provenance={
                    "schema_version": "planning-provenance.v2",
                    "review_task_ids": [],
                    "platform_task_ids": [],
                    "new_task_ids": [],
                    "reused_task_ids": [],
                },
            )

            # 模拟 Confirm service 已完成 Formal 原子提交和 Pending 删除，再进入 lifecycle 边界。
            build_task_plan_pending_json_path(state).unlink()
            projected = project_workflow_lifecycle_boundary(
                directory,
                run_id="run-confirm",
                node_name="prepare_build_tasks",
                update={
                    "status": "completed",
                    "build_task_plan_confirmation": {
                        "mode": "build_task_plan_confirmation",
                        "status": "clear",
                        "confirmationStatus": "confirmed",
                    },
                },
            )

        assert projected is not None
        refresh = projected["extensions"]["planningRefresh"]
        self.assertEqual(refresh["source"], "none")
        self.assertEqual(refresh["status"], "idle")

    def test_api_design_completion_keeps_execution_running(self) -> None:
        """API 设计完成后生命周期应进入就绪检查，而不是提前完成 execution。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="endpoint",
                target_id="orders.list",
                page_id=None,
                thread_id="api-thread",
                run_id="api-run",
                phase="api_design",
            )

            projected = project_workflow_lifecycle_boundary(
                directory,
                run_id="api-run",
                node_name="api_design",
                update={"status": "completed"},
            )

            assert projected is not None
            execution = projected["activeExecutions"]["api-run"]
            self.assertEqual(execution["status"], "running")
            self.assertEqual(execution["phase"], "api_design_readiness_gate")

    def test_page_claims_include_related_page_api_and_data_source(self) -> None:
        """页面执行应锁住主页面、导航页面、API 契约及其数据源。"""

        claims = resolve_execution_resource_claims(
            _project_plan(),
            {"type": "page", "targetId": "orders"},
        )

        self.assertEqual(
            {f"{claim.type.value}:{claim.target_id}" for claim in claims},
            {
                "page:orders",
                "page:order-detail",
                "page:order-search",
                "api_contract:orders-api",
                "api_contract:inventory-api",
                "data_source:database",
                "page:inventory",
            },
        )

    def test_shared_api_is_recorded_without_blocking_parallel_page(self) -> None:
        """共享 API 只更新登记归属，不得阻断另一个页面启动。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            plan = _project_plan()
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-orders",
                phase="build",
                resource_claims=resolve_execution_resource_claims(
                    plan, {"type": "page", "targetId": "orders"}
                ),
            )

            overlapping = start_workbench_execution(
                directory,
                scope="page",
                target_id="order-search",
                page_id="order-search",
                thread_id="thread-search",
                run_id="run-search",
                phase="build",
                resource_claims=resolve_execution_resource_claims(
                    plan, {"type": "page", "targetId": "order-search"}
                ),
            )
            self.assertEqual(
                overlapping.resource_locks.api_contracts["orders-api"].run_id,
                "run-search",
            )

            parallel = start_workbench_execution(
                directory,
                scope="page",
                target_id="help",
                page_id="help",
                thread_id="thread-help",
                run_id="run-help",
                phase="build",
                resource_claims=resolve_execution_resource_claims(
                    plan, {"type": "page", "targetId": "help"}
                ),
            )
            self.assertEqual(
                set(parallel.active_executions),
                {"run-orders", "run-search", "run-help"},
            )

    def test_stopped_execution_keeps_locks_until_explicit_end(self) -> None:
        """停止或等待恢复不等于结束，资源锁必须保留到显式结束。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-orders",
                phase="build",
                resource_claims=resolve_execution_resource_claims(
                    _project_plan(), {"type": "page", "targetId": "orders"}
                ),
            )
            stopped = stop_workbench_execution(directory, run_id="run-orders")
            self.assertEqual(stopped.resource_locks.pages["order-detail"].run_id, "run-orders")
            self.assertEqual(stopped.resource_locks.api_contracts["orders-api"].run_id, "run-orders")

            ended = end_workbench_execution(directory, run_id="run-orders")
            self.assertEqual(ended.resource_locks.pages, {})
            self.assertEqual(ended.resource_locks.api_contracts, {})
            self.assertEqual(ended.resource_locks.data_sources, {})

    def test_resume_transfers_repair_expansion_to_new_run(self) -> None:
        """恢复使用新 runId 时应原子转移旧执行的完整扩展锁集合。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            initial = resolve_execution_resource_claims(
                _project_plan(), {"type": "page", "targetId": "orders"}
            )
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="build",
                resource_claims=initial,
            )
            expand_workbench_execution_resources(
                directory,
                run_id="run-old",
                resource_claims=[
                    ExecutionResourceClaim(type=ExecutionResourceType.PAGE, targetId="audit")
                ],
            )

            resumed = start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-new",
                phase="build",
                replaces_run_id="run-old",
                resource_claims=initial,
            )

            self.assertNotIn("run-old", resumed.active_executions)
            self.assertEqual(resumed.resource_locks.pages["audit"].run_id, "run-new")
            self.assertIn("page:audit", resumed.active_executions["run-new"].resource_keys)

    def test_stopped_workflow_retry_transfers_locks_to_new_run(self) -> None:
        """普通停止后的继续执行应由显式旧 runId 原子接管资源锁。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            claims = resolve_execution_resource_claims(
                _project_plan(), {"type": "page", "targetId": "orders"}
            )
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="build",
                resource_claims=claims,
            )
            stop_workbench_execution(directory, run_id="run-old")

            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "resume_values": {
                        "selectedPageId": "orders",
                        "build_execution_scope": {
                            "type": "page",
                            "targetId": "orders",
                        },
                        "execution_resource_claims": [
                            claim.model_dump(mode="json", by_alias=True)
                            for claim in claims
                        ],
                        "resume_execution_run_id": "run-old",
                    },
                },
                thread_id="thread-orders",
                run_id="run-new",
                phase="build",
            )

            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(
                payload["activeExecutions"]["run-new"]["status"],
                "running",
            )
            self.assertEqual(
                payload["resourceLocks"]["apiContracts"]["orders-api"]["runId"],
                "run-new",
            )

    def test_debug_resume_can_replace_plan_adjustment_execution(self) -> None:
        """任务拆分失败后的调试恢复应允许接管等待计划调整的旧执行。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="prepare_build_tasks",
            )
            waiting = update_workbench_execution(
                directory,
                run_id="run-old",
                phase="prepare_build_tasks",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.PLAN_ADJUSTMENT,
                pending_payload={"mode": "build_task_plan_generation_error"},
            )
            self.assertEqual(
                waiting.active_executions["run-old"].status,
                WorkbenchExecutionStatus.AWAITING_USER,
            )

            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "workflow_debug_enabled": True,
                    "resume_from": "prepare_build_tasks",
                    "resume_values": {
                        "selectedPageId": "orders",
                        "build_execution_scope": {
                            "type": "page",
                            "targetId": "orders",
                        },
                        "resume_execution_run_id": "run-old",
                    },
                },
                thread_id="thread-orders",
                run_id="run-new",
                phase="prepare_build_tasks",
            )

            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(
                payload["activeExecutions"]["run-new"]["status"],
                "running",
            )

    def test_selected_debug_node_replaces_api_design_wait_without_ordinary_bypass(self) -> None:
        """所选节点调试可接管 API 设计等待态，普通恢复及运行中接管仍被拒绝。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="api_design_readiness_gate",
            )
            resume_values = {
                "selectedPageId": "orders",
                "build_execution_scope": {"type": "page", "targetId": "orders"},
                "resume_execution_run_id": "run-old",
            }
            with self.assertRaisesRegex(ApplicationLifecycleConflictError, "只有已停止或失败"):
                begin_workflow_lifecycle(
                    {
                        "workspace": directory,
                        "workflow_debug_enabled": True,
                        "resume_from": "development_readiness_gate",
                        "resume_values": resume_values,
                    },
                    thread_id="thread-orders",
                    run_id="run-while-running",
                    phase="development_readiness_gate",
                )
            update_workbench_execution(
                directory,
                run_id="run-old",
                phase="api_design_readiness_gate",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.API_DESIGN,
                pending_payload={"mode": "api_design_required"},
            )
            with self.assertRaisesRegex(ApplicationLifecycleConflictError, "只有已停止或失败"):
                begin_workflow_lifecycle(
                    {"workspace": directory, "resume_values": resume_values},
                    thread_id="thread-orders",
                    run_id="run-ordinary",
                    phase="development_readiness_gate",
                )
            with self.assertRaisesRegex(ApplicationLifecycleConflictError, "只有已停止或失败"):
                begin_workflow_lifecycle(
                    {
                        "workspace": directory,
                        "workflow_debug_enabled": True,
                        "resume_values": resume_values,
                    },
                    thread_id="thread-orders",
                    run_id="run-no-selected-node",
                    phase="development_readiness_gate",
                )
            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "workflow_debug_enabled": True,
                    "resume_from": "development_readiness_gate",
                    "resume_values": resume_values,
                },
                thread_id="thread-orders",
                run_id="run-debug",
                phase="development_readiness_gate",
            )
            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(payload["activeExecutions"]["run-debug"]["status"], "running")

    def test_api_design_refresh_replaces_only_matching_waiting_execution(self) -> None:
        """真实确认请求接替原 API 映射等待态，错误身份不消耗原执行。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory, scope="page", target_id="orders", page_id="orders",
                thread_id="thread-orders", owner_session_id="session-orders",
                run_id="run-old", phase="api_design_readiness_gate",
            )
            update_workbench_execution(
                directory, run_id="run-old", phase="api_design_readiness_gate",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.API_DESIGN,
                pending_payload={
                    "mode": "api_design_required",
                    "developmentTarget": {"type": "page", "id": "orders"},
                },
            )

            def inputs(target: str = "orders", owner: str = "session-orders") -> dict:
                """从现有 AG-UI 请求合同解析检测动作与来源 Run。"""

                return workflow_run_inputs(
                    {"threadId": "thread-orders", "forwardedProps": {
                        "workspaceRoot": directory, "sessionId": owner,
                        "resumeReference": {"runId": "run-old", "threadId": "thread-orders"},
                        "clarificationAnswers": {"api_design_gate": {
                            "action": "refresh", "targetType": "page", "targetId": target,
                        }},
                    }},
                    server_state={"selectedPageId": "orders", "detail_target_type": "page"},
                )

            for invalid, thread, error in (
                (inputs(), "thread-other", "其他对话"),
                (inputs(owner="session-other"), "thread-orders", "其他会话"),
                (inputs(target="other"), "thread-orders", "恢复目标"),
            ):
                with self.assertRaisesRegex(ApplicationLifecycleConflictError, error):
                    begin_workflow_lifecycle(
                        invalid, thread_id=thread, run_id="run-rejected",
                        phase="api_design_readiness_gate",
                    )

            request = inputs()
            stale_request = {**request, "resume_values": {
                **request["resume_values"],
                "lifecycle_interaction_submission": {
                    "runId": "run-old", "id": "stale-interaction", "basedOnRevision": 1,
                },
            }}
            with self.assertRaisesRegex(ApplicationLifecycleConflictError, "API 映射确认已过期"):
                begin_workflow_lifecycle(
                    stale_request, thread_id="thread-orders", run_id="run-stale",
                    phase=request["resume_from"],
                )
            payload = begin_workflow_lifecycle(
                request, thread_id="thread-orders", run_id="run-refresh",
                phase=request["resume_from"],
            )
            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(payload["activeExecutions"]["run-refresh"]["status"], "running")
            self.assertEqual(payload["resourceLocks"]["pages"]["orders"]["runId"], "run-refresh")

    def test_task_plan_action_replaces_awaiting_execution_in_same_thread(self) -> None:
        """Confirm 或 Regenerate 应原子接管原 DAG 待确认 execution。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="prepare_build_tasks",
            )
            update_workbench_execution(
                directory,
                run_id="run-old",
                phase="prepare_build_tasks",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.TASK_PLAN_CONFIRMATION,
                pending_payload={"mode": "build_task_plan_confirmation"},
            )

            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "resume_values": {
                        "selectedPageId": "orders",
                        "build_execution_scope": {
                            "type": "page",
                            "targetId": "orders",
                        },
                        "resume_execution_run_id": "run-old",
                    },
                },
                thread_id="thread-orders",
                run_id="run-new",
                phase="prepare_build_tasks",
            )

            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(payload["activeExecutions"]["run-new"]["status"], "running")

    def test_task_plan_confirmation_is_retryable_when_execution_handoff_fails(self) -> None:
        """TASK_PLAN_CONFIRMATION 必须在 execution 接管写盘成功后才被消费。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="prepare_build_tasks",
            )
            waiting = update_workbench_execution(
                directory,
                run_id="run-old",
                phase="prepare_build_tasks",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.TASK_PLAN_CONFIRMATION,
                pending_payload={"mode": "build_task_plan_confirmation"},
            )
            pending = waiting.active_executions["run-old"].pending_interaction
            assert pending is not None
            submission = {
                "runId": "run-old",
                "id": pending.id,
                "basedOnRevision": pending.based_on_revision,
            }
            workflow_inputs = {
                "workspace": directory,
                "resume_values": {
                    "selectedPageId": "orders",
                    "build_execution_scope": {"type": "page", "targetId": "orders"},
                    "resume_execution_run_id": "run-old",
                    "lifecycle_interaction_submission": submission,
                },
            }

            with patch(
                "app.services.application_lifecycle.write_application_lifecycle",
                side_effect=OSError("execution handoff failed"),
            ):
                with self.assertRaisesRegex(OSError, "execution handoff failed"):
                    begin_workflow_lifecycle(
                        workflow_inputs,
                        thread_id="thread-orders",
                        run_id="run-new",
                        phase="prepare_build_tasks",
                    )

            current = load_application_lifecycle(directory)
            assert current is not None
            preserved = current.active_executions["run-old"].pending_interaction
            assert preserved is not None
            self.assertIsNone(preserved.submitted_at)

            payload = begin_workflow_lifecycle(
                workflow_inputs,
                thread_id="thread-orders",
                run_id="run-new",
                phase="prepare_build_tasks",
            )
            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertIn("run-new", payload["activeExecutions"])

    def test_stopped_workflow_retry_cannot_take_another_thread_locks(self) -> None:
        """显式恢复令牌不能跨对话接管已经停止的资源锁。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="build",
            )
            stop_workbench_execution(directory, run_id="run-old")

            with self.assertRaises(ApplicationLifecycleConflictError):
                begin_workflow_lifecycle(
                    {
                        "workspace": directory,
                        "resume_values": {
                            "selectedPageId": "orders",
                            "build_execution_scope": {
                                "type": "page",
                                "targetId": "orders",
                            },
                            "resume_execution_run_id": "run-old",
                        },
                    },
                    thread_id="thread-other",
                    run_id="run-new",
                    phase="build",
                )

    def test_repair_expansion_overwrites_resource_registration_without_blocking(self) -> None:
        """修复扩展遇到已有登记时仍完整写入，并把同键归属更新为当前运行。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-orders",
                phase="build",
            )
            start_workbench_execution(
                directory,
                scope="page",
                target_id="help",
                page_id="help",
                thread_id="thread-help",
                run_id="run-help",
                phase="build",
            )

            state = expand_workbench_execution_resources(
                directory,
                run_id="run-orders",
                resource_claims=[
                    ExecutionResourceClaim(
                        type=ExecutionResourceType.API_CONTRACT,
                        targetId="new-api",
                    ),
                    ExecutionResourceClaim(type=ExecutionResourceType.PAGE, targetId="help"),
                ],
            )
            self.assertEqual(state.resource_locks.api_contracts["new-api"].run_id, "run-orders")
            self.assertEqual(state.resource_locks.pages["help"].run_id, "run-orders")

    def test_approved_repair_confirmation_adds_structured_resources_on_resume(self) -> None:
        """批准修复确认后，新 run 应同时接管旧锁并增加结构化资源。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="build",
            )
            waiting = update_workbench_execution(
                directory,
                run_id="run-old",
                phase="build",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.REPAIR_SCOPE_CONFIRMATION,
                pending_payload={
                    "mode": "repair_scope_confirmation",
                    "requestedResources": [
                        {"type": "api_contract", "targetId": "audit-api"}
                    ],
                },
            )
            pending = waiting.active_executions["run-old"].pending_interaction
            assert pending is not None

            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "request": "批准修复范围",
                    "resume_values": {
                        "selectedPageId": "orders",
                        "build_execution_scope": {"type": "page", "targetId": "orders"},
                        "execution_resource_claims": [
                            {"type": "page", "targetId": "orders", "role": "primary", "reason": "primary_target"}
                        ],
                        "lifecycle_interaction_submission": {
                            "runId": "run-old",
                            "id": pending.id,
                            "basedOnRevision": pending.based_on_revision,
                        },
                    },
                },
                thread_id="thread-orders",
                run_id="run-new",
                phase="build",
            )

            assert payload is not None
            self.assertEqual(payload["resourceLocks"]["apiContracts"]["audit-api"]["runId"], "run-new")
            self.assertEqual(
                payload["resourceLocks"]["apiContracts"]["audit-api"]["reason"],
                "repair_expansion",
            )

    def test_test_phase_confirmation_can_take_over_waiting_execution_in_new_thread(self) -> None:
        """开发完成确认应允许测试新对话接管 awaiting_user execution。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="test_phase_confirmation",
            )
            waiting = update_workbench_execution(
                directory,
                run_id="run-old",
                phase="test_phase_confirmation",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.TEST_PHASE_CONFIRMATION,
                pending_payload={
                    "mode": "test_phase_confirmation",
                    "testTarget": {
                        "type": "page",
                        "id": "orders",
                        "label": "订单页",
                    },
                },
            )
            pending = waiting.active_executions["run-old"].pending_interaction
            assert pending is not None

            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "resume_values": {
                        "build_execution_scope": {"type": "page", "targetId": "orders"},
                        "resume_execution_run_id": "run-old",
                    },
                },
                thread_id="thread-tests-orders",
                run_id="run-new",
                phase="test_phase_confirmation",
            )

            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(
                payload["activeExecutions"]["run-new"]["threadId"],
                "thread-tests-orders",
            )

            projected = project_workflow_lifecycle_boundary(
                directory,
                run_id="run-new",
                node_name="test_phase_confirmation",
                update={"status": "completed"},
            )

            assert projected is not None
            self.assertEqual(
                projected["activeExecutions"]["run-new"]["phase"],
                "integration_test",
            )

    def test_acceptance_phase_confirmation_can_take_over_in_new_thread(self) -> None:
        """验收阶段确认应允许审查 execution 原子转交到新验收 thread。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-review-orders",
                run_id="run-old",
                phase="acceptance_phase_confirmation",
            )
            waiting = update_workbench_execution(
                directory,
                run_id="run-old",
                phase="acceptance_phase_confirmation",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.ACCEPTANCE_PHASE_CONFIRMATION,
                pending_payload={
                    "mode": "acceptance_phase_confirmation",
                    "message": "代码审查已完成，是否进入验收阶段？",
                },
            )
            pending = waiting.active_executions["run-old"].pending_interaction
            assert pending is not None

            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "resume_values": {
                        "build_execution_scope": {"type": "page", "targetId": "orders"},
                        "resume_execution_run_id": "run-old",
                    },
                },
                thread_id="thread-acceptance-orders",
                run_id="run-new",
                phase="acceptance",
            )

            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(
                payload["activeExecutions"]["run-new"]["threadId"],
                "thread-acceptance-orders",
            )

    def test_frontend_performance_confirmation_can_resume_in_test_thread(self) -> None:
        """性能测试选择应允许同一测试对话接管 awaiting_user execution。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-tests-orders",
                run_id="run-old",
                phase="integration_test",
            )
            update_workbench_execution(
                directory,
                run_id="run-old",
                phase="integration_test",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.FRONTEND_PERFORMANCE_CONFIRMATION,
                pending_payload={"mode": "frontend_performance_confirmation"},
            )

            payload = begin_workflow_lifecycle(
                {
                    "workspace": directory,
                    "resume_values": {
                        "build_execution_scope": {"type": "page", "targetId": "orders"},
                        "resume_execution_run_id": "run-old",
                    },
                },
                thread_id="thread-tests-orders",
                run_id="run-new",
                phase="integration_test",
            )

            assert payload is not None
            self.assertNotIn("run-old", payload["activeExecutions"])
            self.assertEqual(
                payload["activeExecutions"]["run-new"]["threadId"],
                "thread-tests-orders",
            )

    def test_other_resumable_execution_cannot_move_to_new_thread(self) -> None:
        """非测试确认的可恢复执行不得跨对话接管。"""

        with tempfile.TemporaryDirectory() as directory:
            _write_ready_lifecycle(directory)
            start_workbench_execution(
                directory,
                scope="page",
                target_id="orders",
                page_id="orders",
                thread_id="thread-orders",
                run_id="run-old",
                phase="detail_confirmation",
            )
            update_workbench_execution(
                directory,
                run_id="run-old",
                phase="detail_confirmation",
                status=WorkbenchExecutionStatus.STOPPED,
            )

            with self.assertRaises(ApplicationLifecycleConflictError):
                begin_workflow_lifecycle(
                    {
                        "workspace": directory,
                        "resume_values": {
                            "build_execution_scope": {
                                "type": "page",
                                "targetId": "orders",
                            },
                            "resume_execution_run_id": "run-old",
                        },
                    },
                    thread_id="thread-new",
                    run_id="run-new",
                    phase="detail_confirmation",
                )


def _write_ready_lifecycle(directory: str) -> None:
    """写入可进入工作台的最小生命周期测试快照。"""

    state = create_application_lifecycle(application_id="app-1", application_name="商城")
    state = state.model_copy(
        update={

        }
    )
    write_application_lifecycle(directory, state)


def _project_plan() -> dict:
    """返回覆盖共享 API、导航依赖和独立页面的最小正式计划（实体设计已确认）。"""

    plan = {
        "frontend_pages": [
            {
                "pageId": "orders",
                "references": {
                    "endpoint_dependencies": [{"endpoint_id": "orders.list"}],
                    "navigation_targets": [{"targetPageId": "order-detail"}],
                },
            },
            {
                "pageId": "order-search",
                "references": {
                    "endpoint_dependencies": [{"endpoint_id": "orders.list"}],
                },
            },
            {"pageId": "order-detail", "references": {}},
            {
                "pageId": "inventory",
                "references": {
                    "endpoint_dependencies": [{"endpoint_id": "inventory.list"}]
                },
            },
            {"pageId": "help", "references": {}},
        ],
        "api_contracts": [
            {
                "id": "orders-api",
                "entity_ids": ["Order"],
                "endpoints": [{"id": "orders.list"}],
            },
            {
                "id": "inventory-api",
                "entity_ids": ["Inventory"],
                "endpoints": [{"id": "inventory.list"}],
            },
        ],
        "entities": [
            {"id": "Order", "name": "Order", "fields": []},
            {"id": "Inventory", "name": "Inventory", "fields": []},
        ],
    }
    return confirm_entity_designs(plan)


if __name__ == "__main__":
    unittest.main()

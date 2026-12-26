"""独立 `/execution-recovery/run` AG-UI 协议与请求边界。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

from ag_ui.core import (
    CustomEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from app.error_reporting.actions import report_action
from app.domain.execution_recovery import (
    DurableExecutionRecord,
    DurableExecutionStatus,
    RecoveryActionKind,
    RecoveryExecutionError,
)
from app.graph.application_planning_workflow import application_planning_graph_for_request
from app.graph.workflow import workflow_graph_for_request
from app.persistence.execution_recovery import (
    get_execution,
    list_recovery_projection_candidates,
    list_recovery_attempts_from_source,
)
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.application_lifecycle import load_application_lifecycle
from app.services.execution_recovery import recovery_graph_for_execution
from app.services.stage_restart import STAGE_RESTART_PREFIXES, stage_restart_node, stage_restart_plan
from app.services.execution_recovery_executor import (
    NativeRecoveryRuntimeContext,
    WorkflowReentryExecutor,
)
from app.services.execution_recovery_lineage import reconcile_recovery_attempt
from app.services.execution_recovery_lineage import resolve_recovery_lineage_head
from app.services.execution_recovery_lineage import RecoveryLineageState
from app.services.execution_recovery_action_planner import (
    plan_business_node_reentry_action,
    plan_failed_node_reentry_action,
    plan_interrupted_continue_action,
)
from app.services.execution_recovery_reconciliation import (
    reconcile_interrupted_execution_state,
)
from app.services.execution_recovery_source_admission import assess_recovery_source
from app.services.workflow_reentry import BusinessTargetResolver, FailureTargetResolver, InterruptedTargetResolver


_FORBIDDEN_RECOVERY_FIELDS = {
    "node",
    "phase",
    "checkpointId",
    "checkpoint_id",
    "checkpointNs",
    "checkpoint_ns",
    "resumeFrom",
    "resume_from",
    "threadId",
    "thread_id",
    "newRunId",
    "new_run_id",
    "strategy",
    "replaySafe",
    "replay_safe",
    "handler",
    "workflowAction",
    "workflow_action",
}


def execution_recovery_capabilities() -> dict[str, Any]:
    """描述独立 Native Recovery AG-UI 入口的当前请求与错误合同。"""

    return {
        "name": "execution-recovery",
        "endpoint": "/execution-recovery/execute",
        "transport": "ag-ui-sse",
        "retry": {
            "mode": "full-context-node-reexecution",
            "checkpointFields": ["failedNode", "request", "businessContext"],
            "nodeInputs": "current-disk-overrides-checkpoint",
            "confirmation": "explicit-user-confirmation",
            "missingEntry": "dismissible_notice",
            "missingDevelopmentCheckpoint": "restart-recorded-node-from-current-artifacts",
            "integrationTest": "restart-stage-from-current-files-without-source-checkpoint",
            "codeReview": "restart-full-scan-from-current-files-without-source-checkpoint",
            "retryAdviceTargets": ["requirements", "ui_confirmation", "technical_planning",
                                   "technical_planning_begin", "technical_planning_generate", "integration_test"],
            "retryAdviceExcludes": ["continue", "interrupted", "acceptance", "template", "connection", "status_sync"],
        },
        "request": {
            "forwardedProps": {
                "workspaceRoot": "workspace used to locate the Recovery Store",
                "executionRecovery": {
                    "action": "execute | continue | retry_current_failure",
                    "incidentId": "backend-issued current recovery incident",
                    "actionId": "backend-issued recovery action",
                    "sourceRunId": "current failed or interrupted source hint",
                    "retryAdvice": "optional max-4000 guidance for the current failed model-node retry only",
                },
            },
            "clientSelectedFields": ["incidentId", "actionId", "sourceRunId", "retryAdvice"],
            "backendOwnedFields": sorted(_FORBIDDEN_RECOVERY_FIELDS),
        },
    }


def _prepare_recovery_retry_guidance(
    context: NativeRecoveryRuntimeContext, source: DurableExecutionRecord, retry_advice: str,
) -> None:
    """仅给真实失败的模型节点绑定一次性建议，确定性节点和中断继续不接受。"""
    if not retry_advice:
        return
    if source.status is not DurableExecutionStatus.FAILED:
        raise RecoveryExecutionError(
            "RETRY_ADVICE_NOT_MODEL_DRIVEN", "只有失败重试可以携带建议，继续中断执行保持原流程。",
        )
    target = str(context.recovery_plan.target_node or "")
    if target not in {"requirements", "ui_confirmation", "technical_planning", "technical_planning_begin",
                      "technical_planning_generate", "integration_test"}:
        raise RecoveryExecutionError(
            "RETRY_ADVICE_NOT_MODEL_DRIVEN", "当前恢复动作不调用模型，不能携带重试建议。",
        )
    from app.services.retry_guidance import prepare_retry_guidance
    values = getattr(context.fork_snapshot, "values", {})
    failure = getattr(source.failure, "diagnostic_message", None) or (
        values.get("error") if isinstance(values, dict) else ""
    )
    context.retry_guidance = prepare_retry_guidance(target, retry_advice, failure)


def build_execution_recovery_ag_ui_stream(
    *,
    payload: dict[str, Any],
    accept: str | None = None,
) -> AsyncIterator[str]:
    """校验恢复请求并把已准备的 Native context 交给现有 Runtime stream。"""

    encoder = EventEncoder(accept or "text/event-stream")

    async def stream() -> AsyncIterator[str]:
        """准备恢复上下文并输出标准 AG-UI 运行生命周期。"""

        message_id = str(uuid4())
        fallback_thread_id = str(uuid4())
        request_run_id = f"recovery-request-{uuid4().hex[:12]}"
        source_run_id = ""
        workspace = ""
        try:
            workspace, action, source_run_id, incident_id, action_id, retry_advice = _parse_request(payload)
            if action == "execute":
                source_run_id = await _resolve_action_source_run(
                    workspace=workspace,
                    incident_id=incident_id,
                    action_id=action_id,
                )
            source = await _load_requested_recovery_source(workspace=workspace, requested_source_run_id=source_run_id)
            fallback_thread_id = source.thread_id
            if _workspace_identity(source.workspace) != _workspace_identity(workspace):
                raise RecoveryExecutionError("INVALID_EXECUTION_RECOVERY_REQUEST", "工作区与原执行不一致。")
            graph = await recovery_graph_for_execution(source)
            from app.services.checkpoint_execution import resolve_checkpoint_source
            restart_stage = stage_restart_node(source)
            if not restart_stage or source.status is DurableExecutionStatus.CANCELLED:
                source = await resolve_checkpoint_source(source, graph)
            elif retry_advice and restart_stage == "code_review":
                raise RecoveryExecutionError("RETRY_ADVICE_NOT_MODEL_DRIVEN", "重新审查从全量扫描开始，不接受上一轮的修复建议。")
            elif retry_advice and source.status is not DurableExecutionStatus.FAILED:
                raise RecoveryExecutionError("RETRY_ADVICE_NOT_MODEL_DRIVEN", "中断后的重新测试不接受修复建议。")
            allow_stopped = action == "continue" and source.status is DurableExecutionStatus.CANCELLED
            if source.status not in {DurableExecutionStatus.FAILED, DurableExecutionStatus.INTERRUPTED} and not allow_stopped:
                raise RecoveryExecutionError("RECOVERY_SOURCE_NOT_ACTIONABLE", "原执行未失败或中断，请同步当前状态。")
            from app.services.business_node_retry import prepare_business_node_retry
            context = await prepare_business_node_retry(source, graph, allow_stopped=allow_stopped)
            _prepare_recovery_retry_guidance(context, source, retry_advice)
            async for frame in _native_recovery_stream(context, accept):
                yield frame
            return
        except Exception as exc:
            error_code = str(
                getattr(exc, "code", None) or "EXECUTION_RECOVERY_FAILED"
            )
            message = str(exc) or "Execution Recovery failed."
            if error_code != "RETRY_ENTRY_NOT_FOUND":
                report_action(payload, "execution-recovery", "executionRecovery",
                              {"runId": request_run_id, "threadId": fallback_thread_id}, exc, code=error_code)
            yield encoder.encode(
                RunStartedEvent(threadId=fallback_thread_id, runId=request_run_id)
            )
            yield encoder.encode(
                TextMessageStartEvent(messageId=message_id, role="assistant")
            )
            if error_code == "RETRY_ENTRY_NOT_FOUND":
                from app.services.application_lifecycle import application_lifecycle_payload
                lifecycle = load_application_lifecycle(workspace)
                if lifecycle is not None:
                    yield encoder.encode(CustomEvent(name="application-lifecycle", value=application_lifecycle_payload(lifecycle)))
            yield encoder.encode(
                CustomEvent(
                    name="execution-recovery",
                    value={
                        "status": "notice" if error_code == "RETRY_ENTRY_NOT_FOUND" else "failed",
                        "sourceRunId": source_run_id,
                        "errorCode": error_code,
                        "message": message,
                        **(
                            getattr(exc, "details", {})
                            if isinstance(getattr(exc, "details", {}), dict)
                            else {}
                        ),
                    },
                )
            )
            yield encoder.encode(
                TextMessageContentEvent(messageId=message_id, delta=message)
            )
            yield encoder.encode(TextMessageEndEvent(messageId=message_id))
            if error_code == "RETRY_ENTRY_NOT_FOUND":
                yield encoder.encode(StateSnapshotEvent(snapshot={"executionRecovery": {
                    "status": "notice", "message": message, "sourceRunId": source_run_id,
                    "errorCode": error_code,
                }}))
                yield encoder.encode(RunFinishedEvent(threadId=fallback_thread_id, runId=request_run_id,
                    result={"status": "notice", "message": message, "errorCode": error_code}))
            else:
                yield encoder.encode(RunErrorEvent(message=message, code=error_code))


    return stream()


def _reconciled_recovery_frames(
    *,
    encoder: EventEncoder,
    message_id: str,
    thread_id: str,
    run_id: str,
    source_run_id: str,
    reconciliation: str,
    message: str,
) -> list[str]:
    """生成 terminal 或 native interrupt 对账成功时的完整 AG-UI 生命周期。"""

    result = {
        "status": "reconciled",
        "sourceRunId": source_run_id,
        "reconciliation": reconciliation,
    }
    return [
        encoder.encode(RunStartedEvent(threadId=thread_id, runId=run_id)),
        encoder.encode(TextMessageStartEvent(messageId=message_id, role="assistant")),
        encoder.encode(CustomEvent(name="execution-recovery", value=result)),
        encoder.encode(StateSnapshotEvent(snapshot={"executionRecovery": result})),
        encoder.encode(TextMessageContentEvent(messageId=message_id, delta=message)),
        encoder.encode(TextMessageEndEvent(messageId=message_id)),
        encoder.encode(RunFinishedEvent(threadId=thread_id, runId=run_id, result=result)),
    ]


async def _resolve_current_recovery_source(
    *,
    workspace: str,
    requested: DurableExecutionRecord,
    graph: Any,
    allow_current_failed_head: bool = False,
) -> DurableExecutionRecord:
    """以当前 lineage 选择恢复来源；通用重试可从旧提示转向同会话的当前失败。"""

    state_reader = getattr(graph, "aget_state", None)
    if not callable(state_reader):
        raise RecoveryExecutionError(
            "RECOVERY_CHECKPOINT_RUN_INVALID",
            "当前 production Graph 无法读取最新 root checkpoint execution identity。",
        )
    try:
        snapshot = await state_reader(
            {
                "configurable": {
                    "thread_id": requested.thread_id,
                    "checkpoint_ns": "",
                }
            }
        )
    except Exception as exc:
        raise RecoveryExecutionError(
            "RECOVERY_CHECKPOINT_RUN_INVALID",
            "最新 root checkpoint execution identity 无法读取。",
        ) from exc
    values = getattr(snapshot, "values", {})
    values = values if isinstance(values, dict) else {}
    checkpoint_run_id = str(values.get("active_run_id") or "").strip()
    resolution = await resolve_recovery_lineage_head(
        workspace,
        thread_id=requested.thread_id,
        execution_kind=requested.execution_kind,
        authoritative_run_id=checkpoint_run_id,
    )
    if resolution.state is RecoveryLineageState.AMBIGUOUS:
        raise RecoveryExecutionError(
            resolution.reason_code,
            "Recovery lineage 存在多个无法安全解释的当前 head。",
        )
    if resolution.head is None:
        raise RecoveryExecutionError(
            "RECOVERY_SOURCE_NOT_CURRENT",
            "当前没有可用的 recovery source。",
        )
    if resolution.head.run_id != requested.run_id:
        if (
            allow_current_failed_head
            and resolution.head.status is DurableExecutionStatus.FAILED
            and requested.owner_session_id
            and resolution.head.owner_session_id == requested.owner_session_id
            and resolution.head.workflow_scope == requested.workflow_scope
        ):
            return resolution.head
        raise RecoveryExecutionError(
            "RECOVERY_SOURCE_SUPERSEDED",
            "当前 recovery source 已被新的 child execution 替代，请刷新后继续。",
            details={"currentSourceRunId": resolution.head.run_id},
        )
    return requested


async def _load_requested_recovery_source(
    *,
    workspace: str,
    requested_source_run_id: str,
) -> DurableExecutionRecord:
    """只加载动作指定的执行，具体的重测或重试入口随后校验其当前性。"""

    requested = await get_execution(workspace, requested_source_run_id)
    if requested is None:
        raise RecoveryExecutionError(
            "SOURCE_EXECUTION_NOT_FOUND",
            "source execution 不存在。",
        )
    if _workspace_identity(requested.workspace) != _workspace_identity(workspace):
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "workspaceRoot 与 source execution 的 workspace 不一致。",
        )
    if not _workbench_recovery_scope_is_active(workspace, requested):
        raise RecoveryExecutionError(
            "WORKBENCH_PLAN_ENDED",
            "当前计划已结束，不能继续执行或重试。",
        )
    return requested


def _workbench_recovery_scope_is_active(
    workspace: str,
    source: DurableExecutionRecord,
) -> bool:
    """要求 Workbench 恢复来源仍是 lifecycle 登记的当前执行。"""

    if source.execution_kind != "workbench":
        return True
    lifecycle = load_application_lifecycle(workspace)
    return lifecycle is not None and source.run_id in lifecycle.active_executions


async def _resolve_failed_action(
    *, workspace: str, source: DurableExecutionRecord, graph: Any
) -> tuple[Any, Any]:
    """统一在投影和执行前区分异常重入与合法业务失败重入。"""

    if source.failure is None and source.execution_kind == "workbench":
        try:
            plan = await BusinessTargetResolver().resolve(
                workspace=workspace, source=source, graph=graph
            )
        except RecoveryExecutionError as exc:
            return plan_business_node_reentry_action(
                workspace=workspace, source=source, error=exc
            ), None
        return plan_business_node_reentry_action(
            workspace=workspace, source=source, reentry_plan=plan
        ), plan
    admission = assess_recovery_source(source)
    if not admission.admissible:
        return plan_failed_node_reentry_action(
            workspace=workspace,
            source=source,
            error=RecoveryExecutionError(
                admission.reason_code,
                "业务 FAILED 缺少 escaped exception evidence，已阻止 RETRY_FAILED_NODE。",
            ),
        ), None
    try:
        plan = await FailureTargetResolver().resolve(
            workspace=workspace, source=source, graph=graph
        )
    except RecoveryExecutionError as exc:
        return plan_failed_node_reentry_action(
            workspace=workspace, source=source, error=exc
        ), None
    return plan_failed_node_reentry_action(
        workspace=workspace, source=source, reentry_plan=plan
    ), plan


def _parse_request(payload: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    """在协议边界拒绝客户端伪造的恢复定位与执行 authority。"""

    forwarded = payload.get("forwardedProps")
    if not isinstance(forwarded, dict):
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "请求必须通过 forwardedProps 提交 executionRecovery。",
        )
    workspace = str(forwarded.get("workspaceRoot") or "").strip()
    recovery = forwarded.get("executionRecovery")
    if not workspace or not isinstance(recovery, dict):
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "executionRecovery 必须包含 workspaceRoot 和对象值。",
        )
    unexpected = sorted(
        set(recovery) - {"action", "sourceRunId", "incidentId", "actionId", "retryAdvice"}
    )
    if unexpected:
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "executionRecovery 只允许 action、incidentId、actionId、sourceRunId 和 retryAdvice。",
        )
    forbidden = sorted(_FORBIDDEN_RECOVERY_FIELDS.intersection(recovery))
    if forbidden:
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "executionRecovery 不允许客户端提交：" + ", ".join(forbidden),
        )
    action = str(recovery.get("action") or "")
    if action not in {"execute", "continue", "retry_current_failure"}:
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "executionRecovery.action 只支持 execute、continue 或 retry_current_failure。",
        )
    source_run_id = str(recovery.get("sourceRunId") or "").strip()
    incident_id = str(recovery.get("incidentId") or "").strip()
    action_id = str(recovery.get("actionId") or "").strip()
    if action == "execute" and (not incident_id or not action_id):
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "execute 必须提供 Backend 签发的 incidentId 和 actionId。",
        )
    if action != "execute" and not source_run_id:
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "executionRecovery.sourceRunId 不能为空。",
        )
    if action == "execute" and source_run_id:
        raise RecoveryExecutionError(
            "INVALID_EXECUTION_RECOVERY_REQUEST",
            "execute 不允许客户端提交 sourceRunId。",
        )
    retry_advice = recovery.get("retryAdvice") or ""
    if not isinstance(retry_advice, str):
        raise RecoveryExecutionError("INVALID_EXECUTION_RECOVERY_REQUEST", "executionRecovery.retryAdvice 必须是字符串。")
    if action == "continue" and retry_advice.strip():
        raise RecoveryExecutionError("RETRY_ADVICE_NOT_MODEL_DRIVEN", "继续动作不能携带重试建议。")
    if len(retry_advice.strip()) > 4000:
        raise RecoveryExecutionError("INVALID_EXECUTION_RECOVERY_REQUEST", "重试建议最多 4000 字。")
    return workspace, action, source_run_id, incident_id, action_id, retry_advice.strip()


async def _resolve_action_source_run(
    *,
    workspace: str,
    incident_id: str,
    action_id: str,
) -> str:
    """按 Backend 生成的 incident/action 身份寻找当前 source，不接受客户端定位。"""

    lifecycle = load_application_lifecycle(workspace)
    active_workbench_run_ids = set(lifecycle.active_executions) if lifecycle else set()
    records = await list_recovery_projection_candidates(workspace, limit=128)
    for record in records:
        if (
            record.execution_kind == "workbench"
            and record.run_id not in active_workbench_run_ids
        ):
            continue
        if stage_restart_node(record):
            plan = stage_restart_plan(record, lifecycle)
            if (plan and plan.incident_id == incident_id and plan.primary_action
                    and plan.primary_action.action_id == action_id):
                return record.run_id
            continue
        # 整阶段重跑只匹配对应记录，不为查找按钮读取其他阶段的旧现场。
        if action_id.startswith(STAGE_RESTART_PREFIXES):
            continue
        graph_factory = (
            application_planning_graph_for_request
            if record.execution_kind == "application_planning"
            else workflow_graph_for_request
        )
        graph = await recovery_graph_for_execution(record) if record.workflow_scope == "conversation" else await graph_factory(workspace=workspace, project_id=record.project_id)
        from app.services.checkpoint_execution import resolve_checkpoint_source
        record = await resolve_checkpoint_source(record, graph)
        if record.status not in {DurableExecutionStatus.FAILED, DurableExecutionStatus.INTERRUPTED}:
            continue
        from app.services.business_node_retry import retry_action_plan
        action_plan = await retry_action_plan(record, graph)
        if (
            action_plan.incident_id == incident_id
            and action_plan.primary_action is not None
            and action_plan.primary_action.action_id == action_id
        ):
            return record.run_id
    raise RecoveryExecutionError(
        "STALE_RECOVERY_ACTION",
        "恢复动作已经过期，请刷新当前 Recovery Incident。",
    )


async def _reconcile_prepared_lineage(
    workspace: str,
    source_run_id: str,
) -> NativeRecoveryRuntimeContext | None:
    """在解析 canonical head 前收敛同一 source 链上的 pre-runtime child。"""

    attempts = [
        attempt
        for attempt in await list_recovery_attempts_from_source(workspace, source_run_id)
        if attempt.status.value in {"preparing", "handed_off", "finalizing"}
    ]
    if len(attempts) > 1:
        raise RecoveryExecutionError(
            "RECOVERY_LINEAGE_AMBIGUOUS",
            "Recovery source 存在多个未收敛的 child execution。",
        )
    for attempt in attempts:
        child = await get_execution(workspace, attempt.new_run_id)
        if child is None:
            continue
        graph_factory = (
            application_planning_graph_for_request
            if child.execution_kind == "application_planning"
            else workflow_graph_for_request
        )
        graph = await recovery_graph_for_execution(child) if child.workflow_scope == "conversation" else await graph_factory(workspace=workspace, project_id=child.project_id)
        reconciled = await reconcile_recovery_attempt(
            workspace=workspace,
            new_run_id=attempt.new_run_id,
            graph=graph,
        )
        if isinstance(reconciled, NativeRecoveryRuntimeContext):
            return reconciled
    return None


def _workspace_identity(value: str) -> str:
    """把请求和持久记录中的 workspaceRoot 规范化为同一安全比较键。"""

    return str(Path(value).expanduser().resolve(strict=False))


__all__ = [
    "build_execution_recovery_ag_ui_stream",
    "execution_recovery_capabilities",
]


async def _native_recovery_stream(context: NativeRecoveryRuntimeContext, accept: str | None) -> AsyncIterator[str]:
    """统一准备完成后交回原协议流；恢复 claim、fork 和 action authority 不分叉。"""

    try:
        if context.workflow_scope == "conversation":
            from app.protocols.direct_modification import build_conversation_ag_ui_stream
            stream = build_conversation_ag_ui_stream(payload={}, accept=accept, native_recovery_context=context)
        else:
            stream = build_workflow_ag_ui_stream(graph=context.graph, payload={}, accept=accept,
                                                native_recovery_context=context)
        async for frame in stream:
            yield frame
    finally:
        if context.restart_node and not context.runtime_started:
            from app.services.retry_preparation import abandon_prepared_retry
            from app.services.failed_run_cleanup import shield_run_cleanup
            # 包括协议已处理的失败回执：业务未启动也必须恢复原入口，不能遗留 running child。
            await shield_run_cleanup(abandon_prepared_retry(workspace=context.workspace,
                source=context.source_execution, before=context.retry_lifecycle_before_handoff,
                new_run_id=context.new_run_id, lease=context.workspace_lease))

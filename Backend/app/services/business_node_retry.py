"""从完整失败现场读取业务上下文，以最新磁盘输入重新执行原节点。"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from app.domain.execution_recovery import (
    DurableExecutionRecord, DurableExecutionStatus, RecoveryAction, RecoveryActionKind,
    RecoveryActionPlan, RecoveryExecutionError, RecoveryIncidentStatus,
)
from app.services.managed_database_metadata import ManagedMetadataResourceBusyError
from app.services.stage_prerequisites import ArtifactRegeneration
from app.services.testing_restart import fresh_testing_inputs, is_testing_run

NO_RETRY_ENTRY = "找不到恢复入口，请手动发起流程。"
_locks: dict[tuple[str, str], asyncio.Lock] = {}


@dataclass(frozen=True)
class RetryHint:
    """保留现场中的节点和要求，现场缺失时只提供已登记开发节点的重执行提示。"""

    node: str
    request: str


async def read_retry_hint(source: DurableExecutionRecord, graph: Any) -> RetryHint | None:
    """有界读取失败入口，读取故障保留原入口，不能当作节点缺失处理。"""
    from app.services.retry_preparation import await_checkpoint_preparation
    try:
        return await await_checkpoint_preparation(_read_retry_hint(source, graph), source.run_id)
    except TimeoutError as exc:
        raise RecoveryExecutionError("RETRY_CHECKPOINT_UNAVAILABLE",
            "暂时无法读取执行进度，请稍后重试。原恢复入口已保留。") from exc


async def _read_retry_hint(source: DurableExecutionRecord, graph: Any) -> RetryHint | None:
    """读取本 Run 的已提交记录定位节点，与实际执行共用同一入口解释。"""
    from app.services.checkpoint_execution import read_checkpoint_execution
    execution = await read_checkpoint_execution(source, graph)
    return _execution_retry_hint(execution, graph, source)


def _execution_retry_hint(execution, graph, source) -> RetryHint | None:
    """测试修复失败回到完整测试阶段，二次修改和暂停续接保持原节点。"""
    if execution is not None:
        node = "technical_planning_review" if execution.node == "technical_planning_confirm" else execution.node
        if (_failed_test_retry(source) and node == "small_task_repair"):
            node = "integration_test"
        if node in graph.nodes and node not in {"workflow_entry", "handle_failure", "await_user_input", "__end__"}:
            return RetryHint(node=node, request=execution.request)
    if execution is None:
        from app.services.missing_checkpoint_restart import missing_checkpoint_node
        node = missing_checkpoint_node(source, graph)
        if node:
            return RetryHint(node=node, request="继续执行当前开发目标。")
    return None


def _failed_test_retry(source: DurableExecutionRecord) -> bool:
    """只识别主工作流失败重试，避免改变二次修改及正常暂停继续。"""
    return (source.execution_kind == "workbench"
            and source.workflow_scope != "conversation"
            and source.status is DurableExecutionStatus.FAILED)


def _retry_artifact_issue(
    source: DurableExecutionRecord, node: str, graph: Any, state: dict[str, Any],
) -> ArtifactRegeneration | None:
    """仅返回可确认的产物问题，资源繁忙交给有 Run 身份的节点重查。"""
    from app.services.stage_prerequisites import regeneration_for_retry

    try:
        return regeneration_for_retry(source.workspace, node, graph, state=state)
    except ManagedMetadataResourceBusyError:
        return None


async def retry_action_plan(source: DurableExecutionRecord, graph: Any) -> RecoveryActionPlan:
    """用同一轻量节点定位为 Planning 和 Workbench 签发重试或可关闭提示。"""
    hint = await read_retry_hint(source, graph)
    from app.services.application_lifecycle import load_application_lifecycle
    lifecycle = None if source.execution_kind == "application_planning" else load_application_lifecycle(source.workspace)
    execution = lifecycle.active_executions.get(source.run_id) if lifecycle else None
    inputs = {"workspace": source.workspace}
    if execution:
        inputs["build_execution_scope"] = {"type": execution.scope, "targetId": execution.target_id,
            **({"apiContractId": execution.development_target.api_contract_id}
               if execution.development_target and execution.development_target.api_contract_id else {})}
    issue = _retry_artifact_issue(source, hint.node, graph, inputs) if hint else None
    busy = bool(hint and not issue and source.failure
                and source.failure.code == ManagedMetadataResourceBusyError.code)
    recheck_only = bool(issue and source.execution_kind == "workbench" and issue.key != "build_task_plan")
    target = ("api_design_readiness_gate" if issue.key == "build_task_plan" else (
        hint.node if recheck_only else issue.node
    )) if issue else hint.node if hint else ""
    if issue:
        message = f"{issue.name}检查未通过。请处理后重新检查，或结束当前任务。" if recheck_only else issue.message
        reason = "STAGE_PREREQUISITE_INCOMPLETE"
        label = "重新检查" if recheck_only else issue.label
    elif busy:
        message = "数据库操作尚未完成，操作完成后点击继续，重新检查原步骤。"
        reason = "MANAGED_DATABASE_RESOURCE_BUSY"
        label = "继续"
    else:
        message = "读取当前文件，重新执行失败的业务步骤。" if hint else NO_RETRY_ENTRY
        reason = "BUSINESS_NODE_RETRY_READY" if hint else "RETRY_ENTRY_NOT_FOUND"
        label = ("继续生成" if source.execution_kind == "application_planning"
                 and source.status is DurableExecutionStatus.INTERRUPTED else "重试")
    digest = hashlib.sha256(f"{source.run_id}:{source.updated_at}:{target}".encode()).hexdigest()
    action = RecoveryAction(actionId=f"retry:{digest}", kind=RecoveryActionKind.RETRY_BUSINESS_NODE,
                            targetNode=target, label=label,
                            description=message,
                            requiresConfirmation=False) if hint else None
    return RecoveryActionPlan(incidentId=digest, sourceRunId=source.run_id, threadId=source.thread_id,
                              executionKind=source.execution_kind,
                              status=RecoveryIncidentStatus.RECOVERABLE if hint else RecoveryIncidentStatus.NEEDS_ATTENTION,
                              reasonCode=reason, message=message,
                              primaryAction=action, updatedAt=source.updated_at)


async def release_unretryable_execution(source: DurableExecutionRecord) -> Any:
    """等待旧工作真实退出，只释放该失败执行，绝不清理其他会话或磁盘产物。"""
    if source.status not in {DurableExecutionStatus.FAILED, DurableExecutionStatus.INTERRUPTED} and not _stopped_workbench_source(source):
        raise RecoveryExecutionError("RETRY_SOURCE_ACTIVE", "仍在运行或等待确认的执行不能按失败任务释放。")
    from app.services.failed_run_cleanup import require_failed_run_drained
    from app.services.application_lifecycle import (
        _application_lifecycle_lock, application_lifecycle_path, end_workbench_execution,
        load_application_lifecycle, write_application_lifecycle, utc_now, execution_belongs_to_active_revision,
    )
    await require_failed_run_drained(source.run_id)
    from app.workspace.run_lease import workspace_run_leases
    workspace_run_leases.release_run(workspace_root=source.workspace, run_id=source.run_id)
    if source.execution_kind == "application_planning":
        return None
    if load_application_lifecycle(source.workspace) is None:
        return None
    if source.execution_kind == "workbench":
        return end_workbench_execution(source.workspace, run_id=source.run_id, missing_ok=True)
    with _application_lifecycle_lock(application_lifecycle_path(source.workspace)):
        current = load_application_lifecycle(source.workspace)
        if current is None or current.active_run_id not in {None, source.run_id}:
            return current
        active = current.active_formal_revision
        updates = {}
        if current.active_run_id == source.run_id:
            updates["active_run_id"] = None
        if (active is not None and active.planning_run_id == source.run_id
                and active.planning_thread_id == source.thread_id
                and not any(execution_belongs_to_active_revision(current, execution)
                            for execution in current.active_executions.values())):
            # 无业务入口的修订已无法继续，释放其唯一占用；文件和其他会话保持原样。
            updates["active_formal_revision"] = None
        if not updates:
            return current
        return write_application_lifecycle(source.workspace, current.model_copy(update={
            **updates, "updated_at": utc_now(), "revision": current.revision + 1,
        }), expected_revision=current.revision)


def _stopped_workbench_source(source: DurableExecutionRecord) -> bool:
    """只有当前生命周期仍持有的同 Run/Thread/Owner 暂停执行可以主动继续。"""
    if source.status is not DurableExecutionStatus.CANCELLED or source.execution_kind != "workbench":
        return False
    from app.services.application_lifecycle import load_application_lifecycle
    lifecycle = load_application_lifecycle(source.workspace)
    execution = lifecycle.active_executions.get(source.run_id) if lifecycle else None
    return bool(execution and execution.status == "stopped" and execution.thread_id == source.thread_id
                and execution.owner_session_id == source.owner_session_id)


async def prepare_business_node_retry(source: DurableExecutionRecord, graph: Any, *, allow_stopped: bool = False):
    """优先读取失败现场，缺失则从当前成果重建，刷新输入并串行交接一次执行。"""
    if source.execution_kind == "application_planning":
        from app.services.planning_recovery_facts import read_planning_facts, planning_continue_context
        facts = await read_planning_facts(source.workspace, source.thread_id, graph)
        return await planning_continue_context(workspace=source.workspace, thread_id=source.thread_id,
            application_id=source.project_id, graph=graph, facts=facts, run_id=f"retry-{uuid4().hex}")
    if source.status not in {DurableExecutionStatus.FAILED, DurableExecutionStatus.INTERRUPTED} and not (allow_stopped and _stopped_workbench_source(source)):
        raise RecoveryExecutionError("RETRY_SOURCE_ACTIVE", "当前执行不是失败或中断状态。")
    from app.services.application_lifecycle import (
        application_lifecycle_payload, load_application_lifecycle,
        handoff_workbench_execution_for_recovery,
    )
    from app.services.execution_recovery import observe_execution_started
    from app.services.execution_recovery_executor import NativeRecoveryRuntimeContext, _acquire_workspace_lease, _recovery_observability
    from app.services.failed_run_cleanup import require_failed_run_drained
    from app.services.checkpoint_execution import read_checkpoint_execution
    from app.services.retry_node_state import retry_node_state, refresh_retry_node_inputs

    async with _locks.setdefault((source.workspace, source.run_id), asyncio.Lock()):
        restart_testing = is_testing_run(source) and source.status in {
            DurableExecutionStatus.FAILED, DurableExecutionStatus.INTERRUPTED,
        }
        if restart_testing:
            # 重测只接受当前工程和执行身份，不能把旧现场的检查结果、选择或修复进度带入新一轮。
            state = await fresh_testing_inputs(source)
            node = "integration_test"
        else:
            checkpoint = await read_checkpoint_execution(source, graph)
            hint = _execution_retry_hint(checkpoint, graph, source)
            if hint is None:
                await release_unretryable_execution(source)
                raise RecoveryExecutionError("RETRY_ENTRY_NOT_FOUND", NO_RETRY_ENTRY)
            if checkpoint is None:
                from app.persistence.execution_recovery import get_latest_execution_for_thread
                latest = await get_latest_execution_for_thread(source.workspace, thread_id=source.thread_id)
                if latest is not None and latest.run_id != source.run_id:
                    raise RecoveryExecutionError("RECOVERY_SOURCE_SUPERSEDED", "任务已有新的执行，请刷新后操作。")
        await require_failed_run_drained(source.run_id)
        from app.services.failed_execution_reconciliation import reconcile_failed_execution_lifecycle
        reconcile_failed_execution_lifecycle(source)
        lifecycle = load_application_lifecycle(source.workspace)
        execution = lifecycle.active_executions.get(source.run_id) if lifecycle else None
        if not restart_testing:
            node = hint.node
            from app.services.missing_checkpoint_restart import missing_checkpoint_values
            values = checkpoint.values if checkpoint is not None else missing_checkpoint_values(source, node)
            issue = _retry_artifact_issue(source, node, graph, {**values, "workspace": source.workspace})
            # 开发重试只重新检查原节点，不能把“重试”解释为修订上游文档。
            if issue and (source.execution_kind == "application_planning" or issue.key == "build_task_plan"):
                node = "api_design_readiness_gate" if issue.key == "build_task_plan" else issue.node
            state = retry_node_state(values, node, planning=False)
            if issue and node == "technical_planning_begin":
                state["application_planning_recovery_boundary"] = {}
            if _failed_test_retry(source) and node == "integration_test":
                from app.services.integration_test_reentry import fresh_integration_test_fields
                state.update(fresh_integration_test_fields())
            state.update({"workspace": source.workspace, "project_id": source.project_id,
                          "request": hint.request, "resume_from": node,
                          "active_thread_id": source.thread_id,
                          "retry_source_run_id": "" if issue else source.run_id,
                          "owner_session_id": source.owner_session_id or "",
                          "workflow_scope": source.workflow_scope or ""})
        if execution:
            scope = {"type": execution.scope, "targetId": execution.target_id}
            if execution.development_target and execution.development_target.api_contract_id:
                scope["apiContractId"] = execution.development_target.api_contract_id
            state.update(build_execution_scope=scope, selectedPageId=execution.page_id or "")
            if restart_testing:
                state["selected_api_contract_id"] = scope.get("apiContractId", "")
        revision = lifecycle.active_formal_revision if lifecycle else None
        if revision:
            state.update(change_id=revision.change_id, change_target=revision.target.model_dump(mode="json", by_alias=True))
        if node == "template_reconcile":
            state["workflow_action"] = "retry_template_reconcile"
        try:
            # 测试由新 Run 的阶段入口加载最新磁盘输入，准备期间不重复检查。
            if not restart_testing:
                refresh_retry_node_inputs(state, node)
        except ManagedMetadataResourceBusyError:
            # 保留原输入与 Build 绑定，由新 Run 的节点入口重新读取正式产物。
            pass
        if source.workflow_scope == "conversation":
            # 从原失败节点继续，分类、授权、变更集和返修证据均保留。
            state["direct_modification_resume_node"] = node
        new_run = f"retry-{uuid4().hex}"
        observability = _recovery_observability(run_id=new_run, thread_id=source.thread_id,
            project_id=source.project_id, workspace=source.workspace)
        revision_number = lifecycle.revision if lifecycle else None
        before_handoff = lifecycle
        lease = None
        try:
            if source.execution_kind == "workbench":
                lifecycle = handoff_workbench_execution_for_recovery(source.workspace, source_run_id=source.run_id,
                    new_run_id=new_run, thread_id=source.thread_id, phase=node, expected_lifecycle_revision=revision_number)
            lease = _acquire_workspace_lease(
                workspace=source.workspace, source=source, new_run_id=new_run, lifecycle=lifecycle)
            child = await observe_execution_started(workspace=source.workspace, project_id=source.project_id,
                    thread_id=source.thread_id, run_id=new_run, workflow_scope=state["workflow_scope"] or None,
                    first_node=node, owner_session_id=source.owner_session_id)
            state.update(active_run_id=new_run, active_thread_id=source.thread_id, observability=observability,
                         lifecycle=application_lifecycle_payload(lifecycle) if lifecycle else None)
            # 指定一个全新的 checkpoint identity，使 LangGraph 从 START 接受新输入；不读取旧 State。
            config = {
                "configurable": {"thread_id": source.thread_id, "checkpoint_ns": "", "checkpoint_id": str(uuid4())},
                # 嵌套 Agent 重建 Context 时仍能识别本轮取消身份，不能沿用来源 Run。
                "metadata": {"run_id": new_run, "thread_id": source.thread_id, "workspace": source.workspace,
                             "selected_skill_names": list(state.get("selected_skill_names") or [])},
            }
            return NativeRecoveryRuntimeContext(source_execution=source, child_execution=child,
                recovery_plan=SimpleNamespace(target_node=node), new_run_id=new_run, thread_id=source.thread_id,
                project_id=source.project_id, workspace=source.workspace, workflow_scope=state["workflow_scope"] or None,
                graph=graph, fork_config=config, observation_config={"configurable": {"thread_id": source.thread_id}},
                fork_snapshot=SimpleNamespace(values=state), lifecycle_payload=state["lifecycle"],
                workspace_lease=lease, observability=observability, heartbeat_task=None, restart_node=True,
                retry_lifecycle_before_handoff=before_handoff)
        except BaseException as exc:
            from app.services.retry_preparation import abandon_prepared_retry
            from app.services.failed_run_cleanup import shield_run_cleanup
            # 尚未执行业务时撤销交接，不能把原失败入口一起删除。
            await shield_run_cleanup(abandon_prepared_retry(workspace=source.workspace, source=source,
                before=before_handoff, new_run_id=new_run, lease=lease))
            if isinstance(exc, asyncio.CancelledError) or not isinstance(exc, Exception):
                raise
            raise RecoveryExecutionError("RETRY_PREPARATION_FAILED",
                "重试准备未完成，已保留原失败节点和提问，请重试。") from exc

"""主工作流的集成测试与代码审查中断后，从当前工程重新开始该阶段。"""

from __future__ import annotations

import hashlib
from typing import Any

from app.domain.application_lifecycle import ApplicationLifecycle, WorkbenchExecution, WorkbenchExecutionStatus
from app.domain.execution_recovery import (
    DurableExecutionRecord, DurableExecutionStatus, RecoveryAction, RecoveryActionKind,
    RecoveryActionPlan, RecoveryExecutionError, RecoveryIncidentStatus,
)
from app.persistence.execution_recovery import (
    execution_recovery_db_path, get_execution, get_latest_execution_for_thread,
)

_STAGE_ENTRIES = {
    "integration_test": "integration_test",
    "small_task_repair": "integration_test",
    "code_review": "code_review",
}
_RESTART_STATUSES = {DurableExecutionStatus.INTERRUPTED, DurableExecutionStatus.FAILED}
STAGE_RESTART_PREFIXES = ("restart-testing:", "restart-review:")


def stage_restart_node(record: DurableExecutionRecord) -> str | None:
    """只匹配主流程已进入的测试或审查节点，排除阶段确认、单测、二次修改和验收。"""
    if record.execution_kind != "workbench" or record.workflow_scope:
        return None
    return _STAGE_ENTRIES.get(record.current_node or record.first_node)


def _matches_owner(record: DurableExecutionRecord, execution: WorkbenchExecution | None) -> bool:
    """执行索引确定业务节点，工作台登记只校验归属和未消费的交互。"""
    return bool(execution and execution.thread_id == record.thread_id
                and execution.owner_session_id == record.owner_session_id
                and execution.run_id == record.run_id and execution.pending_interaction is None
                and execution.status in {WorkbenchExecutionStatus.RUNNING, WorkbenchExecutionStatus.FAILED})


async def indexed_stage_restart(workspace: str, execution: WorkbenchExecution) -> bool:
    """执行索引已记录整阶段重跑的归属，缺少旧 checkpoint 也保留入口。"""
    if execution.phase not in _STAGE_ENTRIES or not execution_recovery_db_path(workspace).is_file():
        return False
    record = await get_execution(workspace, execution.run_id)
    return bool(record and stage_restart_node(record) and _matches_owner(record, execution)
                and record.status in _RESTART_STATUSES | {DurableExecutionStatus.RUNNING})


async def skip_stage_session_snapshot(workspace: str, session_id: str, thread_id: str) -> bool:
    """中断的测试和审查只展示本地历史与重跑操作，不能复活上一轮确认。"""
    from app.services.application_lifecycle import load_application_lifecycle

    if not execution_recovery_db_path(workspace).is_file():
        return False
    lifecycle = load_application_lifecycle(workspace)
    if lifecycle is None:
        return False
    # 跨阶段确认会创建新会话，执行仍可能沿用上一阶段的线程。
    owned = max((item for item in lifecycle.active_executions.values() if item.owner_session_id == session_id),
                key=lambda item: item.started_at, default=None)
    if owned:
        if owned.phase not in _STAGE_ENTRIES or owned.pending_interaction is not None:
            return False
        thread_id = owned.thread_id
    record = await get_latest_execution_for_thread(workspace, thread_id=thread_id)
    if not (record and record.owner_session_id == session_id and stage_restart_node(record)
            and record.status in _RESTART_STATUSES):
        return False
    # 已结束的执行也不能因打开历史消息而从旧现场重新取得执行归属。
    return _matches_owner(record, owned) if owned else record.run_id not in lifecycle.active_executions


def stage_restart_plan(
    record: DurableExecutionRecord, lifecycle: ApplicationLifecycle | None,
) -> RecoveryActionPlan | None:
    """仅用执行身份签发整阶段重跑按钮，不读取旧现场、计划或远程数据库。"""
    from app.services.checkpoint_execution import execution_is_live

    node = stage_restart_node(record)
    if (not node or record.status not in _RESTART_STATUSES
            or not lifecycle or not _matches_owner(record, lifecycle.active_executions.get(record.run_id))
            or execution_is_live(record)):
        return None
    if node == "code_review":
        action, reason, label = "restart-review", "REVIEW_STAGE_RESTART", "重新审查"
        message = "点击「重新审查」将全量扫描当前工程代码。发现问题后，需重新确认是否修复。"
    else:
        action, reason, label = "restart-testing", "TEST_STAGE_RESTART", "重新测试"
        message = "已保留工程文件。点击「重新测试」将从第一项检查开始，重新运行整个测试阶段。"
    digest = hashlib.sha256(f"{record.run_id}:{record.updated_at}:{action}".encode()).hexdigest()
    return RecoveryActionPlan(
        incidentId=digest, sourceRunId=record.run_id, threadId=record.thread_id,
        executionKind="workbench", status=RecoveryIncidentStatus.RECOVERABLE,
        reasonCode=reason, message=message, updatedAt=record.updated_at,
        primaryAction=RecoveryAction(actionId=f"{action}:{digest}", kind=RecoveryActionKind.RESTART_STAGE,
                                      targetNode=node, label=label, description=message),
    )


async def fresh_stage_inputs(record: DurableExecutionRecord) -> dict[str, Any]:
    """点击后复核最新执行，按当前阶段构造空白输入，由新节点读取工程文件。"""
    from app.services.application_lifecycle import load_application_lifecycle
    from app.services.development_artifacts import require_test_entry
    from app.services.integration_test_reentry import fresh_integration_test_fields
    from app.services.retry_node_state import retry_node_state

    node = stage_restart_node(record)
    if not node:
        raise RecoveryExecutionError("RECOVERY_SOURCE_NOT_ACTIONABLE", "当前任务不能重新执行整个阶段。")
    review = node == "code_review"
    stage = "审查" if review else "测试"
    latest = await get_latest_execution_for_thread(record.workspace, thread_id=record.thread_id)
    if latest != record:
        raise RecoveryExecutionError("RECOVERY_SOURCE_SUPERSEDED", f"{stage}已更新，请刷新后操作。")
    lifecycle = load_application_lifecycle(record.workspace) if review else require_test_entry(record.workspace)
    if not lifecycle or not stage_restart_plan(record, lifecycle):
        raise RecoveryExecutionError("RECOVERY_SOURCE_NOT_ACTIONABLE", f"{stage}仍在运行或已结束，请刷新后操作。")
    execution = lifecycle.active_executions[record.run_id]
    # 审查从只读全量扫描开始，不继承旧问题、修复授权、修复轮次或验收决定。
    fields = {"code_review_mode": "full"} if review else fresh_integration_test_fields()
    state = retry_node_state(fields, node, planning=False)
    state.update(workspace=record.workspace, project_id=record.project_id, application_name=lifecycle.application.name,
                 active_thread_id=record.thread_id, owner_session_id=record.owner_session_id or "",
                 workflow_scope="", request=f"使用当前工程文件重新运行整个{stage}阶段。",
                 selected_endpoint_id=execution.target_id if execution.scope == "endpoint" else "",
                 selected_entity_id=execution.target_id if execution.scope == "data_source" else "")
    return state

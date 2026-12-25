"""主工作流的测试中断只提供整阶段重测，不解释旧 Graph 现场。"""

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

_TEST_NODES = {"integration_test", "small_task_repair"}
_RESTART_STATUSES = {DurableExecutionStatus.INTERRUPTED, DurableExecutionStatus.FAILED}


def is_testing_run(record: DurableExecutionRecord) -> bool:
    """只识别主工作流的集成测试及其内部修复，排除单测、二次修改和后续阶段。"""
    return (record.execution_kind == "workbench" and not record.workflow_scope
            and (record.current_node or record.first_node) in _TEST_NODES)


def _matches_owner(record: DurableExecutionRecord, execution: WorkbenchExecution | None) -> bool:
    """执行索引确定业务节点，工作台登记只校验归属和未消费的交互。"""
    return bool(execution and execution.thread_id == record.thread_id
                and execution.owner_session_id == record.owner_session_id
                and execution.run_id == record.run_id and execution.pending_interaction is None
                and execution.status in {WorkbenchExecutionStatus.RUNNING, WorkbenchExecutionStatus.FAILED})


async def indexed_testing_run(workspace: str, execution: WorkbenchExecution) -> bool:
    """有测试执行记录时无需查旧 checkpoint 是否存在，也不能因缺失而删除重测入口。"""
    if execution.phase not in _TEST_NODES or not execution_recovery_db_path(workspace).is_file():
        return False
    record = await get_execution(workspace, execution.run_id)
    return bool(record and is_testing_run(record) and _matches_owner(record, execution)
                and record.status in _RESTART_STATUSES | {DurableExecutionStatus.RUNNING})


async def skip_test_session_snapshot(workspace: str, session_id: str, thread_id: str) -> bool:
    """已中断的测试没有可继续的消息或审阅卡；原对话由本地历史展示。"""
    from app.services.application_lifecycle import load_application_lifecycle

    if not execution_recovery_db_path(workspace).is_file():
        return False
    lifecycle = load_application_lifecycle(workspace)
    if lifecycle is None:
        return False
    # 从开发确认进入测试会创建新会话，但实际执行可能沿用开发线程。只查本会话的当前执行。
    owned = max((item for item in lifecycle.active_executions.values() if item.owner_session_id == session_id),
                key=lambda item: item.started_at, default=None)
    if owned:
        if owned.phase not in _TEST_NODES or owned.pending_interaction is not None:
            return False
        thread_id = owned.thread_id
    record = await get_latest_execution_for_thread(workspace, thread_id=thread_id)
    if not (record and record.owner_session_id == session_id and is_testing_run(record)
            and record.status in _RESTART_STATUSES):
        return False
    # 已结束的测试也不能因打开历史消息而从旧现场重新取得执行归属。
    return _matches_owner(record, owned) if owned else record.run_id not in lifecycle.active_executions


def testing_restart_plan(
    record: DurableExecutionRecord, lifecycle: ApplicationLifecycle | None,
) -> RecoveryActionPlan | None:
    """用已结束的测试身份签发重测按钮；不读取计划、检查数据库或尝试恢复任务。"""
    from app.services.checkpoint_execution import execution_is_live

    if (not is_testing_run(record) or record.status not in _RESTART_STATUSES
            or not lifecycle or not _matches_owner(record, lifecycle.active_executions.get(record.run_id))
            or execution_is_live(record)):
        return None
    digest = hashlib.sha256(f"{record.run_id}:{record.updated_at}:restart-testing".encode()).hexdigest()
    message = "已保留工程文件。点击「重新测试」将从第一项检查开始，重新运行整个测试阶段。"
    return RecoveryActionPlan(
        incidentId=digest, sourceRunId=record.run_id, threadId=record.thread_id,
        executionKind="workbench", status=RecoveryIncidentStatus.RECOVERABLE,
        reasonCode="TEST_STAGE_RESTART", message=message, updatedAt=record.updated_at,
        primaryAction=RecoveryAction(actionId=f"restart-testing:{digest}", kind=RecoveryActionKind.RESTART_STAGE,
                                      targetNode="integration_test", label="重新测试", description=message),
    )


async def fresh_testing_inputs(record: DurableExecutionRecord) -> dict[str, Any]:
    """仅在用户点击重测时复核最新执行及开发完成事实，后续节点从当前工程加载正式输入。"""
    from app.services.development_artifacts import require_test_entry
    from app.services.integration_test_reentry import fresh_integration_test_fields
    from app.services.retry_node_state import retry_node_state

    latest = await get_latest_execution_for_thread(record.workspace, thread_id=record.thread_id)
    if latest != record:
        raise RecoveryExecutionError("RECOVERY_SOURCE_SUPERSEDED", "测试已更新，请刷新后操作。")
    lifecycle = require_test_entry(record.workspace)
    if not testing_restart_plan(record, lifecycle):
        raise RecoveryExecutionError("RECOVERY_SOURCE_NOT_ACTIONABLE", "测试仍在运行或已结束，请刷新后操作。")
    execution = lifecycle.active_executions[record.run_id]
    state = retry_node_state(fresh_integration_test_fields(), "integration_test", planning=False)
    state.update(workspace=record.workspace, project_id=record.project_id, application_name=lifecycle.application.name,
                 active_thread_id=record.thread_id, owner_session_id=record.owner_session_id or "",
                 workflow_scope="", request="使用当前工程文件重新运行整个测试阶段。",
                 selected_endpoint_id=execution.target_id if execution.scope == "endpoint" else "",
                 selected_entity_id=execution.target_id if execution.scope == "data_source" else "")
    return state

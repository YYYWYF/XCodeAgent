"""开发现场缺失时，从已登记节点和当前成果重新执行，不补造旧 Graph State。"""

from typing import Any

from app.domain.execution_recovery import DurableExecutionRecord, RecoveryExecutionError


# 缺少原始用户要求的自由修改流程不能猜测重放；这里只处理有正式输入的开发节点。
_DEVELOPMENT_NODES = {
    "api_design_readiness_gate", "inspect_workspace", "prepare_build_tasks",
    "authorization_bootstrap", "builtin_authorization_bootstrap", "build",
    "unit_test", "unit_test_repair", "test_phase_confirmation",
}


def missing_checkpoint_node(source: DurableExecutionRecord, graph: Any = None) -> str:
    """只使用执行记录中的原节点；修复内部状态缺失时回到同一单测阶段复测。"""
    if source.execution_kind != "workbench" or source.workflow_scope:
        return ""
    node = source.current_node or source.first_node
    if node not in _DEVELOPMENT_NODES or (graph is not None and node not in getattr(graph, "nodes", {})):
        return ""
    target = "unit_test" if node == "unit_test_repair" else node
    return target if graph is None or target in getattr(graph, "nodes", {}) else ""


def missing_checkpoint_values(source: DurableExecutionRecord, node: str) -> dict[str, Any]:
    """从当前目标和精确 Run 的成果重建输入，保留确认门而不恢复不存在的现场。"""
    from app.services.application_lifecycle import application_lifecycle_payload, load_application_lifecycle
    from app.workspace.task_documents import load_build_execution_record

    lifecycle = load_application_lifecycle(source.workspace)
    execution = lifecycle.active_executions.get(source.run_id) if lifecycle else None
    if execution is None or (execution.thread_id != source.thread_id
            or execution.owner_session_id != source.owner_session_id):
        raise RecoveryExecutionError("WORKBENCH_PLAN_ENDED", "当前任务已结束或归属已变化，请使用当前页面的开发入口。")
    scope = {"type": execution.scope, "targetId": execution.target_id}
    contract = execution.development_target.api_contract_id if execution.development_target else None
    if contract:
        scope["apiContractId"] = contract
    state: dict[str, Any] = {
        "workspace": source.workspace, "project_id": source.project_id,
        "active_run_id": source.run_id, "active_thread_id": source.thread_id,
        "owner_session_id": source.owner_session_id or "", "workflow_scope": "",
        "phase": node, "resume_from": node,
        "request": f"继续执行当前开发目标：{execution.target_id}。",
        "build_execution_scope": scope,
        "selectedPageId": execution.target_id if execution.scope == "page" else "",
        "selected_endpoint_id": execution.target_id if execution.scope == "endpoint" else "",
        "selected_api_contract_id": contract or "",
        "lifecycle": application_lifecycle_payload(lifecycle),
    }
    record = load_build_execution_record(state, source.run_id)
    if record is not None:
        if (record.get("execution_run_id") != source.run_id or record.get("thread_id") != source.thread_id
                or record.get("build_execution_scope") != scope):
            raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "任务成果与当前开发目标不一致，请刷新后操作。")
        # Build 自己校验并读取该 Run 的冻结计划和已提交结果，不寻找其他 Run 的旧成功。
        state["retry_source_run_id"] = source.run_id
    pending = execution.pending_interaction
    if pending is not None:
        state.update(status="requires_user_input", clarification=pending.payload)
    else:
        state.update(status="interrupted", clarification={})
    return state

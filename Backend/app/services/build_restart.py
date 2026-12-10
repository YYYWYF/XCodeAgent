"""Build 节点重新开始时，只保留正式合同与当前工作区事实。"""

from copy import deepcopy
from typing import Any

from app.workspace.task_documents import _TASK_RUNTIME_FIELDS, build_task_plan_sha256


def confirmed_plan_build_handoff(
    state: dict[str, Any], plan: dict[str, Any], *, already_confirmed: bool = False,
) -> dict[str, Any]:
    """新确认计划切换 Build 运行绑定，同计划的重复确认保留原执行进度。"""
    if (already_confirmed and state.get("build_run_id") and state.get("build_run_plan_path")
            and state.get("build_run_plan_sha256") == build_task_plan_sha256(plan)):
        return {}
    # Graph State 按字段合并；仅更新任务计划会留下旧绑定，甚至被旧重试来源再次覆盖。
    # 只清除内存中的上一轮执行信息，已有源码和落盘执行证据仍由原机制读取与保留。
    return {
        "build_run_id": "", "build_run_plan_path": "", "build_run_plan_sha256": "",
        "build_results": [], "build_summary": {}, "build_execution_slice": {},
        "ready_tasks": [], "pending_build_results": [],
        "retry_failed_tasks": False, "retry_source_run_id": "", "build_retry_task_ids": [],
        "build_task_repair_id": "",
        # 上轮点击过的确认是一次性动作，不能替新计划自动跨过下游确认门。
        "test_phase_confirmation": {}, "review_phase_confirmation": {},
        "acceptance_phase_confirmation": {}, "code_review_repair_confirmation": {},
    }


def restart_build_state_fields() -> dict[str, Any]:
    """重生成时撤销旧执行绑定和衍生证据，保留源码与用户选定的目标。"""
    return {
        "tasks": [], "ready_tasks": [], "pending_build_results": [],
        "build_task_plan": {}, "build_results": [], "build_summary": {},
        "build_run_id": "", "build_run_plan_path": "", "build_run_plan_sha256": "",
        "build_execution_slice": {}, "retry_failed_tasks": False,
        "repair_task_plan": {}, "repair_task_plan_path": "", "repair_tasks": [],
        "repair_iteration": 0, "database_change_plan": {}, "database_approval_requests": [],
        "platform_projection_evidence": {}, "route_projection_evidence": {},
        "clarification": {}, "workspace_snapshot": {},
        "workspace_revision": "", "workspace_snapshot_path": "",
        "retry_source_run_id": "", "build_retry_task_ids": [],
        "build_task_repair_id": "",
    }


def restart_build_state(state: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """清除上次 Build 的运行结果，并重新扫描当前磁盘作为本轮上下文。"""
    restarted = {**state, **restart_build_state_fields()}
    return refresh_build_workspace(restarted)


def refresh_build_workspace(state: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """为阶段重试、重启或缺少工作区上下文的独立任务重试扫描当前磁盘。"""

    from app.graph.nodes.workspace_inspection import inspect_workspace

    scanned = inspect_workspace(state, progress_node="build")
    scan_fields = {key: value for key, value in scanned.items() if key.startswith("workspace_")}
    return {**state, "workspace_snapshot": {}, **scan_fields}, scan_fields


def fresh_build_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从正式计划的任务合同重建 pending 清单，不继承过去的完成事实。"""

    runtime_fields = _TASK_RUNTIME_FIELDS | {
        "retry_count", "completed_by_repair", "repair_closed_at", "approved_database_change_plan",
    }
    return [
        {**{key: deepcopy(value) for key, value in task.items() if key not in runtime_fields},
         "status": "pending"}
        for task in tasks
    ]

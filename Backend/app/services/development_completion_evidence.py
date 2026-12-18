"""从当前 Build 绑定及执行切片提取页面一起完成的接口。"""

from typing import Any

from app.domain.development_artifacts import CompletedBuildReference, DevelopmentArtifactProgress, DevelopmentArtifactTarget
from app.services.backend_module_scope import scope_endpoint_keys, task_endpoint_keys
from app.services.build_scheduler import resolve_execution_slice
from app.workspace.task_documents import build_task_plan_sha256


def completed_page_endpoints(
    state: dict[str, Any], *, page_id: str, run_id: str,
) -> list[DevelopmentArtifactTarget]:
    """按接口汇总共享模块任务，记录同轮执行且通过单测门的完成事实。"""

    scope = state.get("build_execution_scope")
    plan = state.get("build_task_plan")
    execution_slice = state.get("build_execution_slice")
    if (state.get("active_run_id") != run_id
            or state.get("unit_test_gate_passed") is not True
            or (state.get("build_summary") or {}).get("status") not in {None, "completed"}
            or not isinstance(scope, dict)
            or scope.get("type") != "page" or scope.get("targetId") != page_id
            or not isinstance(plan, dict)
            or plan.get("confirmation_status") != "confirmed"
            or plan.get("build_execution_scope") != scope
            or not state.get("build_run_id")
            or state.get("build_run_plan_sha256") != build_task_plan_sha256(plan)
            or not isinstance(execution_slice, dict)
            or execution_slice.get("scope") != scope):
        return []
    completed = completed_endpoint_tasks(plan, state.get("tasks"), execution_slice.get("task_ids"))
    return [DevelopmentArtifactTarget(type="endpoint", apiContractId=contract, endpointId=endpoint)
            for contract, endpoint in sorted(completed)]


def completed_endpoint_tasks(plan: dict, tasks: list, slice_ids: list) -> dict[tuple[str, str], set[str]]:
    """登记和历史回读共用同一判据，只返回实际成功且在页面执行范围内的接口任务。"""
    scope = plan["build_execution_scope"]
    registry = plan.get("task_registry")
    if (not isinstance(registry, dict) or not isinstance(tasks, list)
            or not isinstance(slice_ids, list)):
        return {}
    runtime = {task["id"]: task for task in tasks
               if isinstance(task, dict) and isinstance(task.get("id"), str)}
    # 用与调度器相同的依赖闭包过滤累计 DAG；旧接口任务不能因状态成功被补记。
    scoped = resolve_execution_slice(
        build_task_plan=plan,
        tasks=[task for task in registry.values() if isinstance(task, dict)],
        build_execution_scope=scope,
    )
    endpoint_keys = scope_endpoint_keys(scoped["tasks"], scope)
    by_endpoint: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for task in scoped["tasks"]:
        for key in task_endpoint_keys(task) & endpoint_keys:
            by_endpoint.setdefault(key, []).append(task)
    targets = {}
    for (contract_id, endpoint_id), endpoint_tasks in sorted(by_endpoint.items()):
        # 与 Build 汇总一致：修复关闭的任务和已满足任务均属于成功终态。
        if not all(
            task.get("id") in slice_ids
            and runtime.get(task["id"], {}).get("unit_id") == task["unit_id"]
            and runtime.get(task["id"], {}).get("status") in {"completed", "already_satisfied"}
            for task in endpoint_tasks
        ):
            continue
        targets[contract_id, endpoint_id] = {task["id"] for task in endpoint_tasks}
    return targets


def completion_reference(state: dict, target: DevelopmentArtifactTarget, run_id: str) -> CompletedBuildReference | None:
    """用阶段入口重读的构建身份建立引用，不把确认动作的运行 ID 当成构建执行 ID。"""
    from app.services.page_development_files import page_scope

    scope = page_scope(target.page_id or target.endpoint_id, target.api_contract_id)
    plan = state.get("build_task_plan")
    if (state.get("active_run_id") != run_id or state.get("unit_test_gate_passed") is not True
            or (state.get("build_summary") or {}).get("status") != "completed"
            or scope != state.get("build_execution_scope") or not isinstance(plan, dict)
            or plan.get("confirmation_status") != "confirmed" or plan.get("build_execution_scope") != scope
            or state.get("build_run_plan_sha256") != build_task_plan_sha256(plan)
            or not state.get("build_run_id") or not state.get("completed_build_execution_id")):
        return None
    return CompletedBuildReference(
        buildRunId=state["build_run_id"], executionRunId=state["completed_build_execution_id"],
        planSha256=state["build_run_plan_sha256"], sourcePageId=target.page_id,
    )


def register_completion_details(current: DevelopmentArtifactProgress, source: DevelopmentArtifactProgress,
                                reference: CompletedBuildReference | None, *, shared: bool, state: dict) -> bool:
    """与完成标记同事务保存最近一次构建、当前目标及随页面完成的接口单测结论。"""
    changed = current.last_completed_build != reference
    current.last_completed_build = reference
    if not shared and reference is None:
        return changed

    # 独立目标保留自己的前置结论，随页面完成的接口只继承已通过的前置检查。
    prerequisite = current.prerequisite_status
    if shared:
        prerequisite = "passed" if source.prerequisite_status == "passed" else "pending"
    decision = state.get("unit_test_decision")
    unit = source.unit_test_status
    if decision == "skip":
        unit = "skipped"
    elif decision == "run" and state.get("unit_test_gate_passed") is True:
        unit = "completed"
    if shared and unit not in {"completed", "skipped"}:
        unit = "pending"
    if current.prerequisite_status != prerequisite or current.unit_test_status != unit:
        current.prerequisite_status, current.unit_test_status = prerequisite, unit
        changed = True
    return changed

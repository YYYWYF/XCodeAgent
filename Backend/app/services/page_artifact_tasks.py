"""只读投影正式页面开发任务与真实存在的任务关联文件。"""

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.endpoint_completion import SharedEndpointBuild

from app.services.build_scheduler import classify_task_result, resolve_execution_slice
from app.services.build_task_retry_queue import resolve_task_retry_ids, supports_build_task_retry_advice
from app.services.legacy_page_restart import page_restart
from app.services.unit_task_manifest import backend_module_unit_id
from app.workspace.task_documents import load_confirmed_build_task_plan, build_task_plan_json_path


def _retry_unavailable_reason(task: dict, progress: dict | None, retryable: bool) -> str:
    """按真实执行结果解释重试限制，只投影说明，不改变调度资格或保存状态。"""
    if task.get("status") != "failed" or retryable:
        return ""
    if progress is None:
        return "未找到该任务对应的执行记录，无法单独重试。请点击上方“开发”重新发起。"
    if (progress.get("clarification")
            or (progress.get("build_summary") or {}).get("status") == "requires_confirmation"
            or (progress.get("repair_task_plan") or {}).get("decision") == "requires_user_confirmation"):
        return "当前开发正在等待确认，暂不能直接重试。请先处理待确认事项，再刷新概览。"
    # 与调度器一样使用本任务最后一次结果，避免旧失败类型覆盖最新结论。
    result = next((item for item in reversed(progress.get("build_results") or [])
                   if item.get("task_id") == task["id"]), task)
    decision = classify_task_result(result)
    if decision["action"] == "requires_confirmation":
        return "该任务需要先处理审批或确认，暂不能直接重试。请根据失败原因完成相应操作，再继续开发。"
    if decision["action"] == "repair":
        reason = ("任务要求与现有实现存在冲突，需要先修复。" if decision["reason"] == "contract_mismatch"
                  else "代码实现或验收未通过，需要先修复。")
        return reason + "请根据失败原因处理问题，再点击上方“开发”重新发起。"
    return "当前失败类型不支持直接重试。请根据失败原因处理问题，再点击上方“开发”重新发起。"


def page_tasks(workspace: Path, page_id: str, api_contract_id: str | None = None, *,
               shared: "SharedEndpointBuild | None" = None) -> dict[str, Any]:
    """复用调度器范围裁剪，拒绝把其他页面任务计入所选页面进度。"""
    from app.services.page_development_files import page_build_record, page_scope
    restart = page_restart(workspace, page_id, api_contract_id)
    saved = (shared.record, shared.plan) if shared else page_build_record(workspace, page_id, api_contract_id,
                                                                        current_only=True)
    progress = saved[0].get("progress") if saved else None
    if saved:
        _, plan = saved
        registry = dict(plan.get("task_registry") or {})
        for task in (progress or {}).get("tasks", []):
            if isinstance(task, dict) and task.get("id") in registry:
                registry[task["id"]] = task
        plan = {**plan, "task_registry": registry}
    else:
        plan = load_confirmed_build_task_plan(workspace)
        if restart and plan and restart.replaces(plan):
            return {"tasks": [], "files": [], "taskPlanAvailable": False}
    if plan is None:
        if build_task_plan_json_path({"workspace": str(workspace)}).exists():
            raise ValueError("当前开发计划尚未确认或正式计划校验未通过。")
        return {"tasks": [], "files": [], "taskPlanAvailable": False}
    registry = plan.get("task_registry")
    if not isinstance(registry, dict):
        raise ValueError("正式开发计划缺少有效任务注册表。")
    tasks = list(registry.values())
    if any(not isinstance(task, dict) or not task.get("id") for task in tasks):
        raise ValueError("正式开发任务记录不完整。")
    # 共享页面中的其他接口、页面任务和前端任务都不能进入本接口的任务列表或重试入口。
    selected = [task for task in tasks if task["id"] in shared.task_ids] if shared else resolve_execution_slice(
        build_task_plan=plan, tasks=tasks,
        build_execution_scope=page_scope(page_id, api_contract_id),
    )["tasks"]
    retryable: set[str] = set()
    # 刚绑定 Build 时只有计划，尚无执行进度；此时展示计划任务，不计算重试资格。
    if progress is not None and not shared:
        try:
            retryable = resolve_task_retry_ids({**progress,
                "build_task_plan": plan, "build_execution_scope": page_scope(page_id, api_contract_id)}, None)
        except ValueError:
            # 不满足瞬时失败资格或仍需确认时，只展示原因，不提供越过门禁的按钮。
            pass
    task_ids = {task["id"] for task in selected}
    names = {task["id"]: str(task.get("title") or task["id"]) for task in tasks}
    projected = []
    files: dict[str, list[str]] = {}
    for task in selected:
        dependencies = task.get("dependencies", [])
        if not isinstance(dependencies, list):
            raise ValueError(f"任务 {task['id']} 的依赖记录无效。")
        # 原始逐任务结果也是保存成果；任务概要缺少原因时读取该任务最新的失败详情。
        last_result = next((item for item in reversed((progress or {}).get("build_results") or [])
                            if item.get("task_id") == task["id"]), {})
        failure_reason = (task.get("failure_reason") or last_result.get("failure_reason")
                          or "") if task.get("status") == "failed" else ""
        projected.append({
            "id": task["id"], "title": str(task.get("title") or task["id"]),
            "description": str(task.get("description") or ""),
            "owner": str(task.get("owner") or ""),
            "unitId": str(task.get("unit_id") or ""),
            "scope": ("endpoint" if api_contract_id else "page") if task.get("unit_id") ==
                (backend_module_unit_id(api_contract_id) if api_contract_id else f"page:{page_id}") else "dependency",
            # 文件中未提交结果的 running 不能在重开后冒充真实运行。
            "status": "pending" if task.get("status") == "running" else str(task.get("status") or "unknown"),
            "failureReason": str(failure_reason or ""),
            "retryable": task["id"] in retryable,
            "retryAdviceAvailable": task["id"] in retryable and supports_build_task_retry_advice(task),
            "retryUnavailableReason": _retry_unavailable_reason(
                task, progress, task["id"] in retryable),
            "updatedAt": str(task.get("updated_at") or ""),
            "dependencies": [{"id": key, "title": names.get(key, key), "inScope": key in task_ids}
                             for key in dependencies if isinstance(key, str)],
        })
        # target_files 只说明计划关联；必须真实存在且位于工作区内，才展示为可浏览文件。
        for target in task.get("target_files", []) if isinstance(task.get("target_files"), list) else []:
            if not isinstance(target, str) or Path(target).is_absolute():
                continue
            path = (workspace / target).resolve()
            if path.is_relative_to(workspace) and path.is_file():
                relative = path.relative_to(workspace).as_posix()
                files.setdefault(relative, []).append(task["id"])
    return {
        "tasks": projected, "taskPlanAvailable": True,
        "buildExecutionRunId": str(saved[0].get("execution_run_id") or "") if saved else None,
        "files": [{"path": path, "taskIds": ids} for path, ids in sorted(files.items())],
        "taskPlanConfirmedAt": str(plan.get("confirmed_at") or ""),
    }

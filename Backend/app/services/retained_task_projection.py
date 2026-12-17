"""统一任务生成与确认时对正式基线的当前职责投影。"""

from collections.abc import Mapping, Sequence

from app.services.build_task_reuse_contracts import ReuseFacts
from app.services.task_input_freshness import task_covers_current_input
from app.services.task_generation_policy import required_bootstrap_source_types


def project_retained_tasks(
    tasks: Sequence[dict], *, project_plan: Mapping, build_context: Mapping,
    reuse_facts: ReuseFacts, planning_unit_ids: set[str],
) -> list[dict]:
    """保留本轮配置检查及未重编译的已完成前端详细设计任务。"""
    include_bootstrap = bool(required_bootstrap_source_types(build_context))
    design_tasks = {
        task["id"] for task in tasks if task.get("frontend_design") and task.get("status") in {"completed", "already_satisfied"}
        and task["unit_id"] not in planning_unit_ids
    }
    retained = []
    for task in tasks:
        if task["id"] in design_tasks:
            # 范围外已完成任务保留历史合同，已被本轮裁剪的先决任务无需再次执行。
            retained.append({**task, "dependencies": [key for key in task.get("dependencies", ()) if key in design_tasks]})
        elif include_bootstrap and task["unit_id"] == "backend:bootstrap" and task_covers_current_input(task, project_plan, build_context):
            retained.append(task)
    return retained

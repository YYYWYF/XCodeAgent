"""比较开发计划的实际合同，忽略排版、运行进度和确认来源等非开发内容。"""

from typing import Any


def build_plan_content(plan: dict[str, Any]) -> dict[str, Any]:
    """复用任务运行字段过滤；对象键序无关，依赖集合按身份排序，实际说明保持原文。"""
    from app.workspace.task_documents import _build_task_planning_projection

    content = _build_task_planning_projection(plan)
    for field in ("confirmed_at", "confirmed_from", "created_at", "updated_at", "generated_at", "version", "summary"):
        content.pop(field, None)
    registry = content.get("task_registry")
    if isinstance(registry, dict):
        for task in registry.values():
            if isinstance(task, dict) and isinstance(task.get("dependencies"), list):
                task["dependencies"] = sorted(task["dependencies"])
    return content


def same_build_plan(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """只在两侧都有完整任务合同与相同实际内容时允许继续，空对象不算相同计划。"""
    return (isinstance(left.get("task_registry"), dict)
            and isinstance(right.get("task_registry"), dict)
            and build_plan_content(left) == build_plan_content(right))

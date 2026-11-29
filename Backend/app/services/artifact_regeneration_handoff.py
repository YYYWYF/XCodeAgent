"""根据当前失败事实选择工作台任务重规划入口。"""


def needs_task_regeneration(state: dict) -> bool:
    """只消费后端明确的来源失效信号，不把普通代码失败误路由为重规划。"""
    return any(item.get("failure_handling") == "replan_build_dag"
               for item in (state.get("repair_task_plan") or {}).get("terminal_failures", []))

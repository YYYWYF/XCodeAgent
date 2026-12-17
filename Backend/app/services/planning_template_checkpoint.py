"""独立模板任务与原规划 Thread 共用 checkpoint，不向应用元数据写执行进度。"""

from pathlib import Path
from typing import Any


async def save_template_task_state(workspace: str | Path, thread_id: str, *, status: str,
                                   error: str = "") -> dict[str, Any]:
    """记录模板节点的真实状态和错误，供停止、重开及原失败卡恢复。"""
    from app.graph.application_planning_workflow import application_planning_graph_for_request

    graph = await application_planning_graph_for_request(workspace=str(workspace))
    config = {"configurable": {"thread_id": thread_id}}
    task = {"status": status, "error": error}
    update = {"template_bootstrap": task, "phase": "template_preparation", "status": status,
              "template_start_pending": False,
              "application_planning_interaction": {}, "clarification": {}, "error": error or None}
    # 模板是技术确认后的独立任务，不推进任何生成或审阅节点。
    await graph.aupdate_state(config, update, as_node="template_reconcile")
    return task

"""从本机实际运行和 checkpoint 交接关系定位当前规划 Thread，不读取共享 lifecycle。"""

from pathlib import Path

from app.protocols.workflow.run_control import workflow_run_registry
from app.services.recovery_checkpoint import planning_thread_checkpoints


async def resolve_planning_thread(workspace: str, thread_ids: list[str], preferred_thread: str) -> str:
    """历史只提供候选身份；真实运行优先，再按实际交接与最新业务现场选择，不按阶段高低排序。"""
    candidates = list(dict.fromkeys([*thread_ids, preferred_thread]))
    # 已有实时现场时直接使用，不等待旧 checkpoint 或文档读取。
    running = [thread_id for thread_id in candidates
               if workflow_run_registry.active_run_ids(workspace, thread_id=thread_id)]
    if running:
        return preferred_thread if preferred_thread in running else running[0]
    heads = await planning_thread_checkpoints(workspace)
    planning = {}
    for thread_id, checkpoint in heads.items():
        values = checkpoint["channel_values"]
        if values.get("workflow_scope") != "application_planning":
            continue
        if values.get("workspace") and Path(values["workspace"]).resolve() != Path(workspace).resolve():
            continue
        planning[thread_id] = checkpoint

    # 历史尚未登记目标 Thread 时，仍能从其真实现场发现正在运行的规划。
    running = [thread_id for thread_id in planning
               if workflow_run_registry.active_run_ids(workspace, thread_id=thread_id)]
    if running:
        return max(running, key=lambda thread_id: heads.get(thread_id, {}).get("ts", ""))

    superseded = set()
    for checkpoint in planning.values():
        values = checkpoint["channel_values"]
        for handoff in (values.get("planning_stage_handoff"), values.get("formal_revision")):
            if not handoff:
                continue
            source = planning.get(handoff.get("sourceThreadId"))
            # 交接只替代原来源执行；来源 Thread 后来收到新请求时，仍按新现场参与恢复。
            if source and source["channel_values"].get("active_run_id") == handoff.get("sourceRunId"):
                superseded.add(handoff["sourceThreadId"])
    current = {thread_id: checkpoint for thread_id, checkpoint in planning.items() if thread_id not in superseded}
    if current:
        return max(current, key=lambda thread_id: current[thread_id]["ts"])
    # 没有本机现场时保留阶段会话身份，后续既有读取流程再按工程文档恢复原卡片。
    return preferred_thread

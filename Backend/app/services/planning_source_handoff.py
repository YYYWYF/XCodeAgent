"""目标规划已接纳后收口来源确认，不使用 lifecycle 证明交接资格。"""

from app.domain.execution_recovery import DurableExecutionStatus
from app.graph.direct_modification_workflow import build_direct_modification_graph
from app.persistence.execution_recovery import get_execution, update_execution_status
from app.services.application_lifecycle import load_application_lifecycle, complete_workbench_execution


async def settle_planning_source(state: dict, checkpointer) -> None:
    """目标入口的 checkpoint 已落盘，来源确认转为已交接并释放原执行占用。"""
    revision = state.get("formal_revision") or {}
    source_thread = revision.get("sourceThreadId")
    if not source_thread:
        return
    workspace = state["workspace"]
    source_graph = build_direct_modification_graph(checkpointer=checkpointer)
    await source_graph.aupdate_state({"configurable": {"thread_id": source_thread}}, {
        "status": "completed", "phase": "conversation", "clarification": {},
        "formal_revision": revision,
        "message": "已确认进入正式修改流程，已转入规划会话。",
    }, as_node="finalize_direct_modification")
    source_run = revision["sourceRunId"]
    # 更新原执行仅用于收口；记录是否存在不影响目标规划继续。
    if await get_execution(workspace, source_run) is not None:
        await update_execution_status(workspace=workspace, run_id=source_run,
            status=DurableExecutionStatus.COMPLETED, ended=True)
        lifecycle = load_application_lifecycle(workspace)
        if lifecycle is not None:
            complete_workbench_execution(workspace, run_id=source_run, missing_ok=True)

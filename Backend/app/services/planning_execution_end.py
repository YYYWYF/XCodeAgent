"""停止开发前的真实执行，保留原 Thread checkpoint 与原确认卡。"""

from app.domain.execution_recovery import DurableExecutionStatus
from app.persistence.execution_recovery import get_execution, update_execution_status


async def end_planning_execution(workspace: str, thread_id: str) -> None:
    """只停止该 Thread 的实时任务，停止结果不写入应用生命周期。"""
    from app.protocols.workflow.run_control import workflow_run_registry
    from app.services.ui_design_generation_pool import get_ui_design_generation_pool
    from app.services.recovery_checkpoint import checkpoint_thread_exists
    from app.graph.application_planning_workflow import application_planning_graph_for_request
    from app.workspace.run_lease import workspace_run_leases

    async with get_ui_design_generation_pool().planning_stop(workspace):
        run_ids = set(workflow_run_registry.active_run_ids(workspace, thread_id=thread_id))
        if await checkpoint_thread_exists(workspace, thread_id):
            graph = await application_planning_graph_for_request(workspace=workspace)
            snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
            source = str((snapshot.values or {}).get("active_run_id") or "")
            if source:
                run_ids.add(source)
        for run_id in run_ids:
            outcome = await workflow_run_registry.cancel_and_wait(run_id, workspace=workspace, ending=True)
            if outcome not in {"cancelled", "not_running"}:
                raise RuntimeError("后台仍在退出，请再次点击停止生成。")
            record = await get_execution(workspace, run_id)
            if record and record.execution_kind == "application_planning":
                await update_execution_status(workspace=workspace, run_id=run_id,
                    status=DurableExecutionStatus.CANCELLED, ended=True)
            workspace_run_leases.release_run(workspace_root=workspace, run_id=run_id)
        # 不重写原生 interrupt；确认中的用户重开后仍看到原卡片，生成中的节点仍可继续。

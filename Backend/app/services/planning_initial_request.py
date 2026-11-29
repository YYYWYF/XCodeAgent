"""新迭代的首次需求输入保存在本机 Thread，不借用生命周期阶段。"""


async def save_initial_request_state(workspace: str, thread_id: str, application_id: str) -> None:
    """记录用户已发起新迭代且正在等待需求输入，重开后恢复原输入卡。"""
    from app.graph.application_planning_workflow import application_planning_graph_for_request

    graph = await application_planning_graph_for_request(workspace=workspace, project_id=application_id)
    await graph.aupdate_state({"configurable": {"thread_id": thread_id}}, {
        "workspace": workspace, "project_id": application_id, "workflow_scope": "application_planning",
        "active_thread_id": thread_id, "planning_scope_id": thread_id,
        "phase": "requirements", "status": "requires_user_input",
        "awaiting_initial_request": True, "clarification": {},
    }, as_node="template_reconcile")

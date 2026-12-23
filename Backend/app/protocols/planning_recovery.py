"""创建规划的节点继续入口：实时任务、Thread 现场、工程文档依次提供事实。"""

import inspect
from typing import Any, AsyncIterator
from uuid import uuid4

from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.protocols.workflow.projection import _workflow_summary, _workflow_visual_payload
from app.services.planning_recovery_facts import read_planning_facts, planning_fact_payload, planning_continue_projection


def build_planning_recovery_stream(*, graph: Any, payload: dict, request: Any, accept: str | None) -> AsyncIterator[str]:
    """沿既有 AG-UI 协议读取或继续，不要求客户端带回旧 hash、版本或令牌。"""
    if request.action == "development_entry":
        async def development_entry() -> AgUiActionResult:
            """仅读开发 Thread 的交接回执，不重建 Graph 或消费任何确认。"""
            from app.services.revision_continuation_handoff import read_revision_build_entries
            entries = await read_revision_build_entries(request.workspaceRoot, str(payload.get("threadId") or ""))
            return AgUiActionResult(data={"entries": entries}, message="已读取开发交接记录。")
        return build_ag_ui_action_stream(payload=payload, event_name="revision-development-entry", state_key="revisionDevelopmentEntry",
            operation=development_entry, accept=accept, register_workspace_run=False,
            run_id_prefix="revision-development-entry", error_message_prefix="读取开发交接记录失败")
    if request.action == "resolve_thread":
        async def locate() -> AgUiActionResult:
            """只定位本机当前规划现场，不创建 Graph、确认门或执行数据库。"""
            from app.services.planning_thread_resolution import resolve_planning_thread

            thread_id = await resolve_planning_thread(request.workspaceRoot, request.candidateThreadIds, str(payload.get("threadId") or ""))
            return AgUiActionResult(data={"threadId": thread_id}, message="已定位当前规划会话。")

        return build_ag_ui_action_stream(payload=payload, event_name="planning-thread-resolved", state_key="planningThread",
            operation=locate, accept=accept, run_id_prefix="planning-thread-resolution", register_workspace_run=False,
            error_message_prefix="定位当前规划会话失败")

    async def read_graph():
        """只解析当前工作区的 Graph，保留生产与隔离测试的同一调用约定。"""
        value = graph(workspace=request.workspaceRoot, project_id=request.applicationId) if callable(graph) else graph
        return await value if inspect.isawaitable(value) else value

    async def operation() -> AgUiActionResult:
        """等待确认时重建原生卡片；生成未完成时只展示继续入口，不自动生成。"""
        thread_id = str(payload.get("threadId") or "")
        from app.services.recovery_checkpoint import checkpoint_thread_exists
        # 普通文档读取不建立空执行库；只有确有现场或需要重建确认门才创建 Graph。
        active_graph = await read_graph() if not callable(graph) or await checkpoint_thread_exists(request.workspaceRoot, thread_id) else None
        # 直接传入的 Graph 也可以使用内存保存器，不能把没有 SQLite 文件当成没有现场。
        snapshot = await active_graph.aget_state({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}) if active_graph else None
        facts = await read_planning_facts(request.workspaceRoot, thread_id, active_graph, snapshot=snapshot)
        if request.action in {"enter_development", "edit_step"}:
            from app.protocols.application_planning_run_lock import application_planning_run_lock
            from app.protocols.planning_step_navigation import reopen_planning_step

            async with application_planning_run_lock(thread_id):
                if request.action == "edit_step" and not active_graph:
                    raise ValueError("当前线程没有可编辑的技术规划。")
                active_graph = active_graph or await read_graph()
                config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
                snapshot = await active_graph.aget_state(config)
                facts = await read_planning_facts(request.workspaceRoot, thread_id, active_graph, snapshot=snapshot)
                if request.action == "edit_step":
                    await reopen_planning_step(active_graph, request, facts, thread_id)
                else:
                    if facts.running or facts.waiting or facts.node != "completed":
                        raise ValueError("请先确认最新技术规划并完成模板准备。")
                    await active_graph.aupdate_state(config,
                        {**facts.values, "planning_development_entered": True}, as_node="template_reconcile")
                snapshot = await active_graph.aget_state(config)
                facts = await read_planning_facts(request.workspaceRoot, thread_id, active_graph, snapshot=snapshot)
        if facts.origin == "documents" and facts.waiting:
            from app.services.document_review_rebuild import prepare_document_review
            await prepare_document_review(request.workspaceRoot, application_id=request.applicationId, thread_id=thread_id)
            active_graph = await read_graph()
            facts = await read_planning_facts(request.workspaceRoot, thread_id, active_graph)
        projection = await planning_continue_projection(facts, thread_id, active_graph)
        result = planning_fact_payload(facts, thread_id)
        if facts.waiting and facts.snapshot is not None:
            from app.protocols.application_planning_interrupt import project_application_planning_interrupt
            result = project_application_planning_interrupt(result, facts.snapshot)
        elif not facts.waiting:
            result.pop("clarification", None)
            result.pop("application_planning_interrupt", None)
        result.update(applicationPlanningRecovery=projection.to_payload())
        # UI 页面代码由工程文件提供；恢复确认卡时继续沿用原有预览与页面状态投影。
        if str(result.get("phase") or "") == "ui_confirmation":
            from app.protocols.application_page_planning import _with_page_code
            from app.services.ui_design_manifest import present_ui_pages
            from app.workspace.spec_documents import load_ui_designs_json, ui_designs_json_path
            manifest = load_ui_designs_json(ui_designs_json_path(result))
            if manifest.get("pages"):
                result["ui_designs"] = _with_page_code(manifest, result)
                if isinstance(result.get("clarification"), dict):
                    result["clarification"]["pages"] = present_ui_pages(result["ui_designs"], result.get("product_plan") or {})
        if projection.classification == "ready_to_continue":
            result.update(message=str((result.get("template_bootstrap") or {}).get("error") or projection.message))
        elif projection.classification == "completed":
            result.update(status="completed")
        summary = _workflow_summary(result, [])
        summary["message"] = str((result.get("template_bootstrap") or {}).get("error") or projection.message)
        return AgUiActionResult(data=_workflow_visual_payload(run_id=str(result.get("active_run_id") or "documents:" + thread_id),
            thread_id=thread_id, summary=summary, events=[], result=result), message=projection.message)

    async def continued() -> AsyncIterator[str]:
        """点击后重新取得当前节点事实，再交给原执行器；确认现场始终优先。"""
        active_graph = await read_graph()
        thread_id = str(payload.get("threadId") or "")
        facts = await read_planning_facts(request.workspaceRoot, thread_id, active_graph)
        if facts.running or facts.waiting or facts.node == "completed":
            async for frame in read_stream():
                yield frame
            return
        from app.services.planning_recovery_facts import planning_continue_context
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        context = await planning_continue_context(workspace=request.workspaceRoot, thread_id=thread_id,
            application_id=request.applicationId, graph=active_graph, facts=facts,
            run_id=str(payload.get("runId") or "planning-" + uuid4().hex))
        async for frame in build_workflow_ag_ui_stream(graph=active_graph, payload=payload, accept=accept, native_recovery_context=context):
            yield frame

    def read_stream():
        """保留标准动作的完整开始、消息、快照、结果和结束事件。"""
        return build_ag_ui_action_stream(payload=payload, event_name="workflow-run", state_key="workflow", operation=operation,
            accept=accept, run_id_prefix="application-planning-recovery", register_workspace_run=False,
            error_message_prefix="恢复应用规划失败")

    async def guarded_continue() -> AsyncIterator[str]:
        """准备阶段的业务错误也经完整 AG-UI 动作收口，不产生无事件的 HTTP 异常。"""
        try:
            async for frame in continued():
                yield frame
        except Exception as error:
            async def rejected(reason=error):
                """把继续准备失败交给统一动作错误协议。"""
                raise reason
            async for frame in build_ag_ui_action_stream(payload=payload, event_name="workflow-run", state_key="workflow",
                operation=rejected, accept=accept, run_id_prefix="application-planning-continue",
                error_message_prefix="继续生成失败", register_workspace_run=False):
                yield frame

    return guarded_continue() if request.action == "continue" else read_stream()

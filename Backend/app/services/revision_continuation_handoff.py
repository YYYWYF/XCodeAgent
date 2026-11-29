"""以规划及开发 Thread 的 checkpoint 承接开发交接，不签发恢复凭据。"""

import asyncio
import inspect
from pathlib import Path

_handoff_locks: dict[tuple[str, str], asyncio.Lock] = {}


def revision_continuation(state: dict) -> dict:
    """确认及模板节点完成后只返回下一步的线程身份，不改变任何确认门。"""
    revision = state["formal_revision"]
    return {"changeId": revision["changeId"], "formalBranch": revision["formalBranch"],
            "action": "continue_revision_build", "planningThreadId": state["active_thread_id"]}


async def read_revision_build_entries(workspace: str, thread_id: str) -> dict:
    """只读目标开发线程的接纳记录，未开始的线程不创建 checkpoint 文件。"""
    from app.services.recovery_checkpoint import checkpoint_thread_exists
    from app.persistence.checkpoints import workflow_checkpointer

    if not await checkpoint_thread_exists(workspace, thread_id):
        return {}
    saver = await workflow_checkpointer(workspace=workspace)
    saved = await saver.aget_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}})
    return dict(saved.checkpoint["channel_values"].get("revision_build_entries") or {}) if saved else {}


def build_revision_handoff_stream(*, graph, payload: dict, accept):
    """同一修改串行入场，重复请求返回已有开发现场，不重发修改或运行 Agent。"""
    from app.domain.application_revision import RevisionContinuationRequest
    from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
    from app.protocols.workflow.projection import _workflow_summary, _workflow_visual_payload
    from app.protocols.workflow.runtime import build_workflow_ag_ui_stream

    async def stream():
        """在原 AG-UI 运行之前读取对应规划上下文；失败仍走原错误事件流。"""
        try:
            props = payload.get("forwardedProps") or {}
            reference = RevisionContinuationRequest.model_validate(props.get("revisionContinuation"))
            workspace = str(props.get("workspaceRoot") or payload.get("workspace") or "")
            project_id = (props.get("application") or {}).get("id")
            target = graph(workspace=workspace, project_id=project_id) if callable(graph) else graph
            target = await target if inspect.isawaitable(target) else target
            key = (str(Path(workspace).resolve()), reference.change_id)
            async with _handoff_locks.setdefault(key, asyncio.Lock()):
                snapshot = await target.aget_state({"configurable": {"thread_id": payload["threadId"]}})
                values = dict(snapshot.values or {})
                if reference.change_id in (values.get("revision_build_entries") or {}):
                    async def existing():
                        """重复交接只展示当前执行和确认卡，不能消费或重建原确认门。"""
                        return AgUiActionResult(data=_workflow_visual_payload(
                            run_id=str(values.get("active_run_id") or payload.get("runId") or ""),
                            thread_id=payload["threadId"], summary=_workflow_summary(values, []), events=[], result=values),
                            message="已恢复本次修改的开发交接。")
                    delegate = build_ag_ui_action_stream(payload=payload, event_name="workflow-run", state_key="workflow",
                        operation=existing, accept=accept, register_workspace_run=False,
                        run_id_prefix="revision-handoff", error_message_prefix="恢复开发交接失败")
                else:
                    from app.graph.application_planning_workflow import build_application_planning_graph
                    from app.protocols.application_planning_interrupt import project_application_planning_interrupt
                    saved = await target.checkpointer.aget_tuple({"configurable": {"thread_id": reference.planning_thread_id}})
                    source_scope = (saved.checkpoint.get("channel_values") or {}).get("workflow_scope") if saved else ""
                    source_graph = (build_application_planning_graph(checkpointer=target.checkpointer)
                                    if source_scope == "application_planning" else target)
                    source = await source_graph.aget_state({"configurable": {"thread_id": reference.planning_thread_id}})
                    source_values = dict(source.values or {})
                    if source.next or not source_values.get("revision_continuation"):
                        async def current_node():
                            """仍在确认或生成时返回原卡片，交接动作不能跳过真实节点。"""
                            result = project_application_planning_interrupt(source_values, source)
                            return AgUiActionResult(data=_workflow_visual_payload(
                                run_id=str(result.get("active_run_id") or ""), thread_id=reference.planning_thread_id,
                                summary=_workflow_summary(result, []), events=[], result=result), message="已恢复当前规划节点。")
                        delegate = build_ag_ui_action_stream(payload=payload, event_name="workflow-run", state_key="workflow",
                            operation=current_node, accept=accept, register_workspace_run=False,
                            run_id_prefix="revision-handoff", error_message_prefix="读取当前规划失败")
                    else:
                        delegate = build_workflow_ag_ui_stream(graph=target, payload=payload, accept=accept,
                            _server_resume_state={**source_values, "workflow_scope": ""})
                async for frame in delegate:
                    yield frame
        except Exception as error:
            async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload, accept=accept, _source_error=error):
                yield frame
    return stream()


async def persist_revision_build_entry(graph, *, inputs: dict, state: dict, thread_id: str, run_id: str):
    """登记执行成功后保存真实入口、原提问和接纳记录；重启后不再重复启动交接。"""
    from app.services.retry_preparation import await_checkpoint_preparation

    snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    entries = dict((snapshot.values or {}).get("revision_build_entries") or {})
    entries[state["change_id"]] = {"runId": run_id, "planningThreadId": inputs["revision_planning_thread_id"]}
    state["revision_build_entries"] = entries
    entry = {**state, "workspace": inputs["workspace"], "project_id": inputs.get("project_id"),
             "workflow_scope": inputs.get("workflow_scope") or "",
             "resume_from": inputs["resume_from"], "phase": inputs["resume_from"],
             "status": "in_progress"}
    # workflow_entry 无业务副作用；沿原有路由提交 next=实际开发入口，统一重试可直接定位。
    return await await_checkpoint_preparation(graph.aupdate_state(
        {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
        entry, as_node="workflow_entry",
    ), run_id)

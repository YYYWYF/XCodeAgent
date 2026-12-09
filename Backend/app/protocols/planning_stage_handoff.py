"""在既有 AG-UI 端点交接阶段线程，只承接服务端状态，不复制旧会话执行历史。"""

from copy import deepcopy
import inspect
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.graph.application_planning_revision import (
    cleared_design_change_context,
    invalidated_downstream_planning_state,
)
from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot, project_application_planning_interrupt
from app.protocols.application_planning_run_lock import application_planning_run_lock
from app.protocols.workflow.projection import _workflow_summary, _workflow_visual_payload


class PlanningStageHandoffRequest(BaseModel):
    """目标线程由 AG-UI 信封提供，客户端只能声明来源和预期版本。"""

    model_config = ConfigDict(extra="forbid")
    workspaceRoot: str = Field(min_length=1)
    applicationId: str = Field(min_length=1)
    sourceThreadId: str = Field(min_length=1, max_length=512)
    sourceRunId: str = Field(min_length=1, max_length=512)
    targetPhase: Literal["product", "planning"]

_DESIGN_REVIEW_NODES = frozenset({
    "requirements_review", "requirement_document_review", "ui_confirmation_review", "planning_stage_entry",
})


def _prepare_design_handoff(state: dict[str, Any], node: str, waiting: bool) -> None:
    """保留设计阶段已有审阅门，否则从已确认的设计恢复到原计划入口门。"""
    if state.get("planning_development_entered"):
        raise ValueError("应用已进入开发阶段。如需新增或调整需求，请在开发阶段提出。")
    state.update(
        **invalidated_downstream_planning_state(),
        technical_plan_baseline={}, technical_plan_baseline_origin="",
        technical_plan_candidate_diff={}, technical_plan_diff={},
        technical_plan_failed_confirm_sha256=[], technical_plan_generation_input_sha256="",
        template_bootstrap={}, template_preparation=None, template_reconcile_pending=False,
        planning_development_entered=False,
    )
    if waiting and node in _DESIGN_REVIEW_NODES:
        state["resume_from"] = node
        return

    # 计划和模板属于下游，不能把它们的中断、文档绑定或生成游标带回设计。
    # 入口只保留已确认的设计内容；新的修改仍走原意图识别及逐级确认。
    if any((state.get(key) or {}).get("confirmation_status") != "confirmed"
           for key in ("requirement_spec", "product_plan", "ui_designs")):
        raise ValueError("请先完成需求和 UI 确认，再交接设计会话。")
    state.update(
        **cleared_design_change_context(),
        phase="planning_stage_entry", status="requires_user_input", resume_from="planning_stage_entry",
        clarification={}, document_review={}, application_planning_review_route="",
        design_interaction_context={}, design_revision_intent={}, product_stage_conversation=False,
        product_conversation_result={}, conversation_response="",
    )


async def handoff_planning_stage(graph: Any, request: PlanningStageHandoffRequest, target_thread: str) -> dict[str, Any]:
    """从来源 checkpoint 读取业务事实，在目标线程恢复对应阶段的等待点。"""
    active_graph = graph(workspace=request.workspaceRoot, project_id=request.applicationId) if callable(graph) else graph
    if inspect.isawaitable(active_graph):
        active_graph = await active_graph
    async with application_planning_run_lock(f"stage-handoff:{Path(request.workspaceRoot).resolve()}"):
        if request.sourceThreadId == target_thread:
            return _handoff_workflow(await active_graph.aget_state({"configurable": {"thread_id": target_thread}}), target_thread)
        async with application_planning_run_lock(request.sourceThreadId), application_planning_run_lock(target_thread):
            target_config = {"configurable": {"thread_id": target_thread}}
            existing = await active_graph.aget_state(target_config)
            identity = request.model_dump()
            if existing.values and (existing.values or {}).get("planning_stage_handoff") == identity:
                return _handoff_workflow(existing, target_thread)
            source = await active_graph.aget_state({"configurable": {"thread_id": request.sourceThreadId}})
            from app.services.planning_recovery_facts import read_planning_facts
            facts = await read_planning_facts(request.workspaceRoot, request.sourceThreadId, active_graph, snapshot=source)
            if facts.running:
                raise ValueError("规划仍在执行，请停止或等待本轮结束后再切换会话。")
            imported = deepcopy(facts.values)
            # 本轮界面作用域随 checkpoint 交接，阶段线程变化不重置用户的浏览选择。
            imported["planning_scope_id"] = imported.get("planning_scope_id") or request.sourceThreadId
            imported.pop("lifecycle", None)
            pending = application_planning_interrupt_from_snapshot(source)
            for key in ("timeline", "build_events", "test_events", "code_review_events", "observability", "application_planning_interrupt"):
                imported.pop(key, None)
            imported.update(active_thread_id=target_thread, active_run_id=f"stage-{uuid4().hex}",
                planning_stage_handoff=identity, application_planning_interaction={}, resume_from="",
                revision_continuation={}, application_planning_confirmation={}, error=None)
            if request.targetPhase == "product":
                _prepare_design_handoff(imported, facts.node, bool(pending) or facts.waiting)
                await active_graph.ainvoke(imported, target_config)
            elif pending or facts.waiting:
                imported["resume_from"] = facts.node
                await active_graph.ainvoke(imported, target_config)
            else:
                imported["clarification"] = {"status": "requires_user_input", "mode": "planning_conversation", "questions": []}
                await active_graph.aupdate_state(target_config, imported, as_node="template_reconcile")
            target = await active_graph.aget_state(target_config)
            return _handoff_workflow(target, target_thread)


def _handoff_workflow(snapshot: Any, thread_id: str) -> dict[str, Any]:
    """直接返回目标 checkpoint 的节点和确认状态，不投影生命周期。"""
    result = project_application_planning_interrupt(dict(snapshot.values), snapshot)
    result.pop("lifecycle", None)
    return _workflow_visual_payload(run_id=result["active_run_id"], thread_id=thread_id,
                                    summary=_workflow_summary(result, []), events=[], result=result)


def build_planning_stage_handoff_stream(*, graph: Any, payload: dict, raw: Any, accept: str | None = None):
    """使用标准 AG-UI 完整生命周期交接，业务失败不伪装成网络断连。"""

    async def operation() -> AgUiActionResult:
        """校验交接输入并返回目标线程的当前确认状态。"""

        request = PlanningStageHandoffRequest.model_validate(raw)
        workflow = await handoff_planning_stage(graph, request, str(payload.get("threadId") or ""))
        return AgUiActionResult(data={"workflow": workflow}, message="阶段会话已交接，原有产物仍按确认门推进。")

    return build_ag_ui_action_stream(payload=payload, event_name="planning-stage-handoff", state_key="planningStageHandoff",
        run_id_prefix="planning-stage-handoff", operation=operation, accept=accept,
        error_message_prefix="阶段会话交接失败", register_workspace_run=False)

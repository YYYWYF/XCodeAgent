"""在开发前回到已到达的技术规划步骤，重新签发原生确认门。"""

from uuid import uuid4

from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.services.workspace_bootstrap.coordinator import template_mutation_coordinator

REVIEW_FIELDS = ("active_run_id", "phase", "status", "clarification", "error",
                 "application_planning_confirmation", "application_planning_recovery_boundary",
                 "template_bootstrap", "template_preparation", "template_reconcile_pending", "template_start_pending",
                 "revision_continuation", "document_review")


async def restore_planning_review(graph, config: dict, review: dict) -> None:
    """还原未受修改影响的审阅或模板准备状态。"""
    values = {**review["values"], "technical_planning_step": 4, "technical_planning_reached_step": 5,
              "technical_planning_review_return": {}, "resume_from": "", "application_planning_review_route": ""}
    if review["waiting"]:
        values["resume_from"] = "technical_planning_review"
        config = await graph.aupdate_state(config, values, as_node="workflow_entry")
        await graph.ainvoke(None, config)
    else:
        # 模板待办由确认状态恢复，点击生成或重试才重新执行。
        await graph.aupdate_state(config, values, as_node="template_reconcile")


async def reopen_planning_step(graph, request, facts, thread_id: str) -> None:
    """校验正在查看的规划现场，并从选中步骤恢复编辑。"""
    state = facts.values
    if facts.running or template_mutation_coordinator.has_active_mutation(request.workspaceRoot):
        raise ValueError("当前规划或模板仍在执行，请等待本轮结束。")
    if state.get("planning_development_entered"):
        raise ValueError("应用已进入开发阶段，技术规划步骤仅供查看。")
    if (facts.origin != "checkpoint" or not state.get("technical_planning_inputs")
            or state.get("project_id") != request.applicationId
            or state.get("active_run_id") != request.sourceRunId):
        raise ValueError("当前技术规划已更新，请同步后再切换步骤。")
    pending = application_planning_interrupt_from_snapshot(facts.snapshot)
    if (pending or {}).get("gateId") != request.gateId:
        raise ValueError("当前步骤已更新，请重新选择。")
    review = state.get("technical_planning_review_return") or {}
    setup = bool(pending and pending["phase"] == "planning_stage_entry")
    current = int(state.get("technical_planning_step") or 0)
    if setup:
        available = max(current, state.get("technical_planning_reached_step") or 0)
    elif pending and pending["phase"] != "technical_planning":
        raise ValueError("请在技术规划阶段切换步骤。")
    else:
        reviewing = pending and pending["clarification"].get("mode") == "technical_plan_confirmation"
        if reviewing or (not pending and state.get("application_planning_confirmation")):
            available = 5
            review = {"waiting": bool(pending), "node": facts.node,
                      "values": {key: state.get(key) for key in REVIEW_FIELDS}}
        else:
            available = current
    if request.step is None or not 1 <= request.step <= available:
        raise ValueError("请先确认前置步骤，再打开此步骤。")

    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    if request.step == 5:
        if not review:
            raise ValueError("请先汇总最新规划。")
        if review["waiting"]:
            from app.workspace.plan_documents import technical_plan_draft_json_path

            draft = technical_plan_draft_json_path(state)
            if not draft.is_file() or not draft.with_suffix(".md").is_file():
                raise ValueError("技术规划草稿已清空，请重新生成规划。")
        await restore_planning_review(graph, config, review)
        return
    # 返回编辑时暂存审阅和模板结果，未改变确认内容即可恢复。
    config = await graph.aupdate_state(config, {
        "active_run_id": "planning-step-" + uuid4().hex,
        "technical_planning_step": request.step,
        "technical_planning_setup_id": uuid4().hex,
        "technical_planning_reached_step": available,
        "technical_planning_visited_step": max(available, state.get("technical_planning_visited_step") or 0),
        "technical_planning_review_return": review,
        "phase": "planning_stage_entry", "status": "requires_user_input",
        "resume_from": "planning_stage_entry",
        "application_planning_interaction": {}, "application_planning_review_route": "",
        "application_planning_confirmation": {}, "application_planning_recovery_boundary": {},
        "document_review": {}, "clarification": {}, "error": None,
        "template_bootstrap": {}, "template_preparation": None, "template_reconcile_pending": False,
        "template_start_pending": False,
        "revision_continuation": {},
    }, as_node="workflow_entry")
    await graph.ainvoke(None, config)

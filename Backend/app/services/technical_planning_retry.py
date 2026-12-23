"""技术规划重试的输入整理，继续复用原 begin/generate/commit 节点。"""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from app.domain.application_planning_interaction import PlanningConversationTarget
from app.domain.application_planning_recovery import (
    ApplicationPlanningOperation,
    ApplicationPlanningRecoveryBoundary,
    application_planning_boundary_payload,
    parse_application_planning_boundary,
)
from app.workspace.plan_documents import load_project_plan_json, current_technical_plan_json_path
from app.services.technical_plan_carryover import drop_generated_fields


TECHNICAL_PLANNING_RETRY_NODES = frozenset({
    "technical_planning_begin", "technical_planning_generate", "technical_planning_commit",
})


@dataclass(frozen=True)
class TechnicalPlanningMessageRevision:
    """绑定节点选择后仍未变化的规划 checkpoint 与用户本轮执行要求。"""

    request: str
    checkpoint_id: str
    target_node: Literal["technical_planning", "design_intent_analysis"] = "technical_planning"
    conversation_target: PlanningConversationTarget | None = None




def technical_planning_clarification_request(
    state: dict[str, Any], request: str, answers: dict[str, Any] | None = None,
) -> str:
    """补充当前技术修改的问题时保留原意，普通新修改仍仅使用本轮文字。"""

    from app.domain.technical_plan_changeset import CLARIFICATION_MODE
    from app.services.requirement_clarification import requirement_clarification_request

    clarification = state.get("clarification") or {}
    if clarification.get("mode") != CLARIFICATION_MODE:
        return request.strip()
    original = str(state.get("design_change_generation_request") or state.get("request") or "")
    # 底部输入没有卡片答案键，须带上原问题才能理解“前者”等简短答复。
    if not answers and request.strip():
        questions = [item["question"] for item in clarification.get("questions", []) if item.get("question")]
        if questions:
            original += "\n\n本轮澄清问题：\n" + "\n".join(questions)
    # 复用已有问答转文本规则，保留问题、选项含义、其他补充和原修改要求。
    return requirement_clarification_request(original, clarification, answers or {}, request)


def uses_stepwise_technical_planning(state: dict[str, Any]) -> bool:
    """判断当前技术规划线程是否处于分步技术规划向导模式（步骤 1-5）。"""

    return bool(state.get("technical_planning_inputs")) or state.get("phase") == "planning_stage_entry"


def prepare_technical_planning_retry(
    state: dict[str, Any], *, target_node: str = "technical_planning_begin",
    new_request: str | None = None, allow_initial_generation: bool = False,
) -> dict[str, Any]:
    """保留上次业务要求，以当前已有技术规划为基线重新进入原生成链路。"""

    if new_request is not None and uses_stepwise_technical_planning(state):
        raise ValueError("请返回技术配置，修改并确认对应的清单或契约后重新汇总。")

    interaction = state.get("application_planning_interaction") or {}
    interaction_request = interaction.get("request") if interaction.get("action") in {"answer", "revise", "design_change"} else ""
    request = str(
        interaction_request
        or state.get("design_change_generation_request")
        or state.get("design_change_request")
        or state.get("request")
        or ""
    ).strip()
    if not request:
        raise ValueError("技术规划重试缺少上次用户要求。")
    # 已落盘的正式/待确认计划优先；无落盘计划时保留当前事务已有计划。
    path = current_technical_plan_json_path(state)
    readable = path.is_file()
    baseline = load_project_plan_json(path, hydrate_detail_designs=True) if readable else state.get("technical_plan")
    baseline = deepcopy(baseline) if isinstance(baseline, dict) and baseline else {}
    # 正式文件和展示状态可能带派生字段；生成基线只保留业务内容。
    baseline = drop_generated_fields(baseline)
    if new_request is not None:
        # 显式 @技术规划可重新发起首次生成，旧计划只是可选基线；普通修订仍要求已有计划。
        if not baseline and not allow_initial_generation:
            raise ValueError("当前尚无技术规划，请使用上方重试入口重新生成。")
        if not new_request.strip():
            raise ValueError("技术规划修改要求不能为空。")
        request = technical_planning_clarification_request(state, new_request)
    previous = parse_application_planning_boundary(state.get("application_planning_recovery_boundary"))
    formal_revision = bool(state.get("change_id"))
    operation = (
        ApplicationPlanningOperation.REVISE if formal_revision and new_request is None
        else ApplicationPlanningOperation.REPAIR
    )
    source_run_id = str(state.get("active_run_id") or "")
    if previous and previous.boundary is ApplicationPlanningRecoveryBoundary.INPUT_COMMITTED:
        # 仅保留尚未完成 begin 交接的来源；已进入生成的上一轮归属以该轮 Run 为准。
        source_run_id = str(state.get("technical_plan_repair_source_run_id") or source_run_id)
    return {
        "request": request,
        # 清空原 interaction 后，生成节点仍须读取同一笔已冻结的业务要求，
        # 不能回退到更早一轮残留的 design_change_generation_request。
        "design_change_generation_request": request,
        **({"design_change_request": request, "design_change_generation_request": request} if new_request is not None else {}),
        "technical_plan": baseline,
        "application_planning_recovery_boundary": application_planning_boundary_payload(
            operation_id=f"technical-plan-{uuid4().hex}", operation=operation,
            boundary=(
                ApplicationPlanningRecoveryBoundary.GENERATION_READY
                if target_node == "technical_planning_generate"
                else ApplicationPlanningRecoveryBoundary.INPUT_COMMITTED
            ),
            gate_id=previous.gate_id if previous else None,
            artifact_revision=previous.artifact_revision if previous else None,
        ),
        "application_planning_interaction": {},
        "technical_plan_candidate": {},
        "technical_plan_candidate_markdown": "",
        "technical_plan_candidate_sha256": "",
        "technical_plan_repair_candidate": {},
        "technical_plan_repair_errors": [],
        # 手动发起的新修改不继承失败卡的章节限制。网络失败原地继续时保留当前步骤。
        "technical_retry_active": "" if new_request is not None else state.get("technical_retry_active", ""),
        "technical_retry_next": "",
        # 只保留内部存储身份；片段正文由生成入口按当前输入摘要读取。
        "technical_plan_generation_input_sha256": str(state.get("technical_plan_generation_input_sha256") or ""),
        "technical_plan_repair_source_run_id": source_run_id,
        "clarification": {},
        "error": None,
        "status": "running",
    }

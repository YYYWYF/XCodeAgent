from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, interrupt

from app.domain.technical_plan_changeset import CLARIFICATION_MODE
from app.services.technical_planning_retry import technical_planning_clarification_request

from app.domain.application_planning_interaction import (
    ApplicationPlanningArtifact,
    ApplicationPlanningInteraction,
    application_planning_artifact_revision,
    application_planning_gate_id,
)
from app.domain.application_planning_recovery import (
    ApplicationPlanningOperation,
    ApplicationPlanningRecoveryBoundary,
    application_planning_boundary_payload,
    parse_application_planning_boundary,
)
from app.graph.application_planning_revision import (
    begin_current_artifact_revision,
)
from app.graph.state import ProjectState


ARTIFACT_BY_NODE: dict[str, ApplicationPlanningArtifact] = {
    "requirements": "requirement_spec",
    "requirement_document": "requirement_document",
    "ui_confirmation": "ui_designs",
    "planning_stage_entry": "ui_designs",
    "technical_planning": "technical_plan",
}

CONFIRMATION_MODE_BY_ARTIFACT: dict[ApplicationPlanningArtifact, str] = {
    "requirement_document": "requirement_document_confirmation",
    "ui_designs": "ui_design_confirmation",
    "technical_plan": "technical_plan_confirmation",
}


class ApplicationPlanningRoutingError(ValueError):
    """表示创建规划审阅恢复缺少合法的服务端路由事实。"""


@dataclass(frozen=True)
class ApplicationPlanningReviewResumeDecision:
    """封装审阅恢复的状态更新与目标节点，分离业务决策和 Graph 调度。"""

    update: dict[str, Any]
    target_node: Literal[
        "requirements",
        "product_planning",
        "ui_confirmation",
        "planning_stage_entry",
        "technical_planning_begin",
        "technical_planning_confirm",
        "technical_planning_review",
        "design_intent_analysis",
    ]


def application_planning_review_payload(
    state: ProjectState,
    node_name: str,
) -> dict[str, Any]:
    """从 checkpoint 中的待确认产物构造原生 interrupt 公开载荷。"""

    artifact = ARTIFACT_BY_NODE[node_name]
    artifact_value = (
        {"requirement_spec": state.get("requirement_spec"), "product_plan": state.get("product_plan")}
        if artifact == "requirement_document"
        else state.get(artifact)
    )
    clarification = state.get("clarification")
    if node_name == "planning_stage_entry":
        step = int(state.get("technical_planning_step") or 0)
        clarification = {
            "mode": "planning_stage_entry_confirmation",
            "status": "requires_user_input",
            "question_schema": "devagentstudio.planning-stage-entry.v1",
            "questions": [],
            "assumptions": [],
            "message": "请在应用产物中完成当前技术规划步骤。" if step else "UI 设计已确认。请进入计划阶段配置技术规划。",
            "technicalPlanningStep": step,
            "technicalPlanningReachedStep": max(step, state.get("technical_planning_reached_step") or 0),
            "technicalPlanningVisitedStep": max(step, state.get("technical_planning_visited_step") or 0),
            "planningInputs": state.get("technical_planning_inputs", {}) if step else {},
        }
        # 仅首次开发修订门携带原意见；保存或切步会换发 setupId，不重复打开编辑器。
        if step == 4 and state.get("technical_contract_revision") and state.get("technical_planning_setup_id") == state.get("change_id"):
            clarification["contractRevision"] = state["technical_contract_revision"]
    revision_source = {
        "artifact": artifact_value,
        "clarification": clarification,
    }
    if node_name == "planning_stage_entry":
        # 导航进度仅用于步骤条展示，不参与当前步骤的确认身份。
        revision_source["clarification"] = {key: value for key, value in clarification.items()
                                            if key not in {"technicalPlanningReachedStep", "technicalPlanningVisitedStep"}}
    if node_name == "planning_stage_entry" and state.get("technical_planning_setup_id"):
        revision_source["setupId"] = state["technical_planning_setup_id"]
    if artifact == "technical_plan" and state.get("technical_plan_source_sha256"):
        revision_source["sourceSha256"] = state["technical_plan_source_sha256"]
    revision = application_planning_artifact_revision(revision_source)
    return {
        "type": "application_planning_review",
        "gateId": application_planning_gate_id(artifact, revision),
        "artifact": artifact,
        "artifactRevision": revision,
        "phase": node_name,
        "clarification": clarification or {},
    }


def validate_application_planning_review_action(
    state: ProjectState,
    node_name: str,
    submission: ApplicationPlanningInteraction,
) -> None:
    """按当前审阅门的产物和 clarification 状态校验动作组合。"""

    # 校验必须使用当前 interrupt 对外展示的同一份载荷。计划阶段入口的 clarification
    # 是根据已确认/跳过的 UI 状态动态合成的，不会写回 checkpoint；若继续读取 state，
    # 就会把上一阶段遗留状态误判为“当前门禁未等待用户输入”。
    clarification = application_planning_review_payload(state, node_name).get("clarification")
    clarification = clarification if isinstance(clarification, dict) else {}
    mode = str(clarification.get("mode") or "")
    effective_node_name = _effective_application_planning_review_node(state, node_name)
    # 恢复请求会先经过 runtime 预校验，再进入 Graph 的 interrupt 恢复函数。
    # 已错误挂到 requirements 的联合需求文档 checkpoint 必须在两层都按真实语义校验，
    # 同时保留原 interrupt 的 gateId/artifact/revision，避免把当前卡片判为过期。
    artifact = ARTIFACT_BY_NODE[effective_node_name]
    status = str(clarification.get("status") or "")
    questions = clarification.get("questions")
    has_questions = isinstance(questions, list) and bool(questions)
    if status != "requires_user_input":
        raise ValueError(f"当前 {node_name} 审阅门不在等待用户输入状态，拒绝 action={submission.action}。")

    if submission.action == "design_change":
        # 底部设计聊天可以从任意正式产物审阅门进入统一的设计意图路由。
        return

    if effective_node_name == "planning_stage_entry":
        step = int(clarification.get("technicalPlanningStep") or 0)
        if not step and submission.action == "ui_action":
            ui_action = submission.ui_action or {}
            page_id = str(ui_action.get("pageId") or "").strip()
            designs = state.get("ui_designs")
            pages = designs.get("pages") if isinstance(designs, dict) else []
            target = next(
                (page for page in pages or [] if isinstance(page, dict) and page.get("pageId") == page_id),
                None,
            )
            if (
                ui_action.get("action") != "restore_ui_design" or not page_id
                or not target or target.get("status") != "skipped"
            ):
                raise ValueError("只能恢复当前设计清单中已跳过的页面。")
            return
        expected = "confirm_planning_step" if step else "enter_planning"
        if step > 1 and submission.action == "back_to_technical_configuration" and not submission.answers:
            return
        if submission.action != expected:
            raise ValueError("请在技术规划产物页确认当前步骤。" if step else "计划阶段入口只允许 action=enter_planning、恢复已跳过设计稿或设计变更。")
        if step:
            from app.services.technical_planning_configuration import validate_step_confirmation

            validate_step_confirmation(state, step, submission.answers)
        return

    if submission.action == "answer":
        # 产品规划的操作归属也是待回答问题，答案由原 ProductPlan 节点处理；
        # 回答只补齐业务事实，之后仍停在需求文档联合确认门。
        product_operation_question = (
            artifact == "requirement_document"
            and mode == "authorization_operation_action_resolution"
        )
        technical_revision_question = artifact == "technical_plan" and mode == CLARIFICATION_MODE
        if (artifact != "requirement_spec" and not product_operation_question and not technical_revision_question) or not has_questions:
            raise ValueError(
                f"当前 {artifact} 审阅门不允许 action=answer；澄清问题必须存在且不能提交确认卡答案。"
            )
        if not submission.answers and not submission.request.strip():
            raise ValueError("需求澄清 action=answer 必须提供回答内容。")
        return

    expected_mode = CONFIRMATION_MODE_BY_ARTIFACT.get(artifact)
    if artifact == "technical_plan" and submission.action == "back_to_technical_configuration" and not submission.answers:
        if mode in {
            "technical_plan_confirmation",
            "technical_plan_generation_error",
            "project_plan_dependency_validation_error",
            "project_plan_revision_required",
        }:
            return
    if submission.action == "revise" and mode in {
        "technical_plan_generation_error",
        "project_plan_dependency_validation_error",
        "project_plan_revision_required",
    }:
        # 技术计划生成或依赖校验失败时，修订动作表示用户授权重新生成当前产物。
        return
    if not expected_mode or mode != expected_mode:
        raise ValueError(
            f"当前 {artifact} clarification.mode={mode or 'unknown'} 不允许 action={submission.action}。"
        )
    if artifact == "technical_plan" and state.get("technical_plan_source_sha256"):
        from app.graph.nodes.technical_plan_edit import current_technical_draft

        # 在消费中断前核对磁盘版本，避免确认卡覆盖另一个窗口刚刚保存的内容。
        current_technical_draft(state)
    if submission.action == "ui_action" and artifact != "ui_designs":
        raise ValueError("只有 ui_designs 审阅门允许 action=ui_action。")
    if submission.action not in {"confirm", "revise", "ui_action"}:
        raise ValueError(
            f"当前 {artifact} 审阅门不允许 action={submission.action}。"
        )


def resume_application_planning_review(
    state: ProjectState,
    node_name: str,
    config: RunnableConfig | None = None,
) -> Command[Any]:
    """通过共享审阅决策恢复正式产物审阅门，并保留普通节点的 Command 路由。"""

    decision = prepare_application_planning_review_resume(state, node_name, config)
    return Command(update=decision.update, goto=decision.target_node)


def prepare_application_planning_review_resume(
    state: ProjectState,
    node_name: str,
    config: RunnableConfig | None = None,
) -> ApplicationPlanningReviewResumeDecision:
    """集中完成审阅恢复校验并返回可持久化的状态更新和目标节点。"""

    payload = application_planning_review_payload(state, node_name)
    submission = ApplicationPlanningInteraction.model_validate(interrupt(payload))
    if node_name == "planning_stage_entry":
        # AG-UI 已将动作与 checkpoint 挂起的原门逐项核对；节点重跑沿用同一份门身份。
        resume_gate = ((config or {}).get("metadata") or {}).get("planning_resume_gate")
        if isinstance(resume_gate, dict) and resume_gate.get("phase") == node_name:
            payload = {**payload, **resume_gate}
    from app.services.document_review_assets import require_current_document_review
    require_current_document_review(state)
    if submission.gate_id != payload["gateId"]:
        raise ValueError("提交的创建规划确认卡已经过期，请刷新后重试。")
    if submission.artifact != payload["artifact"]:
        raise ValueError("创建规划交互与当前待确认产物不匹配。")
    if submission.artifact_revision != payload["artifactRevision"]:
        raise ValueError("待确认产物已经更新，请基于最新版本重新提交。")

    effective_node_name = _effective_application_planning_review_node(state, node_name)
    saved_step = None
    if effective_node_name == "planning_stage_entry" and submission.action == "confirm_planning_step":
        from app.workspace.planning_input_documents import read_planning_inputs

        receipt = submission.answers.get("technicalPlanningStep")
        step = state.get("technical_planning_step")
        if (not isinstance(receipt, dict) or set(receipt) != {"step", "stayOnStep", "affectedStep"}
                or receipt["step"] != step or type(receipt["stayOnStep"]) is not bool
                or (receipt["stayOnStep"] and step != 4) or receipt["affectedStep"] not in {None, 2, 3, 4}):
            raise ValueError("技术规划确认已更新，请刷新后重新确认。")
        saved_step = read_planning_inputs(state["workspace"]), receipt
    else:
        validate_application_planning_review_action(state, effective_node_name, submission)
    runtime_update = _application_planning_runtime_update(config)
    if submission.action == "revise" and effective_node_name == "requirement_document":
        # 待确认需求卡是明确修改授权，直接进入合并需求生成，不再让分类器选择整份重生成。
        revision = begin_current_artifact_revision(state, node_name="requirements", request=submission.request)
        return ApplicationPlanningReviewResumeDecision(
            update={
                **runtime_update, **revision, "document_review": {}, "resume_from": "",
                "request": submission.request.strip(),
                # 先让原 Markdown 编辑同步读取当前文件；新候选成功后才更新这些路径。
                "requirement_spec_path": state.get("requirement_spec_path") or "",
                "requirement_spec_json_path": state.get("requirement_spec_json_path") or "",
                "application_planning_interaction": submission.model_dump(by_alias=False, exclude_none=True),
                "requirement_changeset_context": {}, "requirement_revision_product_candidate": {},
            },
            target_node="requirements",
        )
    if submission.action == "design_change":
        # 需求+产品规划合并确认门上的“修改”可能涉及任一产物，统一走设计意图分析，
        # 由分类器路由到最早受影响产物并级联重新生成下游。
        if not submission.request.strip():
            raise ValueError("设计变更必须提供明确的修改要求。")
        return ApplicationPlanningReviewResumeDecision(
            update={
                **runtime_update,
                # 已明确授权新修改，后续生成不再继承旧文档的重建绑定。
                "document_review": {},
                # design_change 会提前跳转到意图分析；在跳转前就消费旧 START
                # 指令，避免意图分析失败时 checkpoint 继续保留错误入口。
                "resume_from": "",
                "request": submission.request.strip(),
                "design_conversation_target": submission.conversation_target,
                "design_interaction_origin": effective_node_name,
                # 问答可能返回同一审阅门，暂存其完整确认语义，不能只恢复节点名。
                "design_interaction_context": {
                    "clarification": dict(payload.get("clarification") or {}),
                    "request": str(state.get("request") or ""),
                    "requirement_revision_id": str(state.get("requirement_revision_id") or ""),
                },
                "application_planning_interaction": {},
                "requirement_revision_id": uuid4().hex,
                "clarification": {},
            },
            target_node="design_intent_analysis",
        )

    # 确认按钮的控制文案不是业务提问，后续节点及失败重试继续保留真实用户要求。
    business_request = str(state.get("request") or "").strip()
    retry_control = (
        effective_node_name == "technical_planning"
        and submission.is_technical_planning_retry()
        and payload.get("clarification", {}).get("mode") == "technical_plan_generation_error"
    )
    if (effective_node_name == "technical_planning" and state.get("technical_planning_inputs")
            and submission.action == "revise" and not retry_control):
        raise ValueError("请返回技术配置，修改并确认对应的清单或契约后重新汇总。")
    if submission.action in {"answer", "revise"} and submission.request.strip() and not retry_control:
        business_request = submission.request.strip()
    technical_answer = (
        effective_node_name == "technical_planning"
        and payload.get("clarification", {}).get("mode") == CLARIFICATION_MODE
        and submission.action == "answer"
    )
    if technical_answer:
        business_request = technical_planning_clarification_request(state, submission.request, submission.answers)

    update: dict[str, Any] = {
        **runtime_update,
        # 显式动作通过版本核验后，后续正常确认/修改不再继承本轮重建绑定。
        "document_review": {},
        # 原生 interrupt 已精确决定恢复节点，本轮开始后必须消费旧 START 指令。
        "resume_from": "",
        "request": business_request,
        # 用户开始处理原审阅门后，上一轮普通产品对话的 preserve 提示已经消费；
        # 后续正式生成必须按新 artifact revision 决定展示，不能继续隐藏卡片。
        "product_conversation_result": {},
        "application_planning_interaction": submission.model_dump(
            by_alias=False,
            exclude_none=True,
        ),
    }
    if effective_node_name == "technical_planning" and submission.action in {"answer", "revise"}:
        # 内置重试沿用同一生成输入，不能拿上游修改原文覆盖下游生成指令。
        generation_request = (
            str(state.get("design_change_generation_request") or "").strip()
            if retry_control else ""
        ) or business_request
        # begin 会消费 interaction；两个入口字段必须保留同一笔本轮要求。
        update["design_change_generation_request"] = generation_request
        update["application_planning_interaction"]["request"] = generation_request
    if effective_node_name == "planning_stage_entry":
        if submission.action == "ui_action":
            # 恢复已跳过页面是明确回退：重新进入原 UI 节点，由节点重开同一审阅门。
            update["ui_design_action"] = dict(submission.ui_action or {})
            return ApplicationPlanningReviewResumeDecision(
                update=update,
                target_node="ui_confirmation",
            )
        step = int(state.get("technical_planning_step") or 0)
        update["technical_contract_revision"] = {}
        if submission.action == "enter_planning" and step == 0:
            from app.services.technical_planning_inputs import resume_confirmed_configuration

            # 只在重新入场时接续选型，显式返回技术配置仍打开第一步。
            saved_step = resume_confirmed_configuration(state)
            if saved_step is not None:
                step = 1
        if submission.action == "back_to_technical_configuration":
            step = 0
        next_step = step + 1
        if saved_step is not None:
            inputs, confirmation = saved_step
            update["technical_planning_inputs"] = inputs
            if step == 1 and state.get("workspace"):
                update["technical_configuration_scope"] = state.get("planning_scope_id") or state.get("active_thread_id", "")
                # 技术配置步骤 1 可能更新了页面根路由并重编 product.json / ui-designs.json，
                # 同步刷新 checkpoint 中的上游产物，使后续步骤与规划生成使用最新页面路径。
                from pathlib import Path
                from app.branding import WORKSPACE_ARTIFACT_DIR
                from app.workspace.prd_documents import PRD, PRODUCT, read_prd

                artifact_dir = Path(state["workspace"]).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR
                if (artifact_dir / PRD).is_file() and (artifact_dir / PRODUCT).is_file():
                    refreshed_prd = read_prd(artifact_dir)
                    update["requirement_spec"] = refreshed_prd.spec
                    update["product_plan"] = refreshed_prd.plan
                ui_path = artifact_dir / "specs" / "ui-designs.json"
                if ui_path.is_file():
                    import json

                    try:
                        update["ui_designs"] = json.loads(ui_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        pass
            # 单份与批量确认都只刷新当前步骤，只有「生成规划」可以推进。
            if confirmation["stayOnStep"]:
                next_step = step
            elif step == 2 and any(inputs.get("sources", [])):
                # 增量确认后已有正式绑定，直接使用能同时处理已绑定与未绑定行的契约门。
                next_step = 4
            elif step == 3 and not inputs["items"]:
                # 空清单没有待确认契约，点击生成后直接进入汇总节点。
                next_step = 5
            reached = max(step, state.get("technical_planning_reached_step") or 0)
            affected = confirmation["affectedStep"]
            if affected is not None:
                reached = min(reached, affected)
                update.update(technical_planning_review_return={}, technical_plan={}, technical_plan_diff={},
                              technical_plan_json_path="", technical_plan_source_sha256="",
                              technical_plan_candidate={}, technical_plan_candidate_markdown="",
                              technical_plan_resource_review=None,
                              technical_plan_candidate_diff={}, technical_plan_candidate_sha256="",
                              technical_plan_repair_candidate={}, technical_plan_repair_errors=[],
                              project_plan={}, project_plan_path="", project_plan_json_path="",
                              template_start_pending=False, template_reconcile_pending=False,
                              application_planning_confirmation={}, application_planning_recovery_boundary={})
            update["technical_planning_reached_step"] = max(next_step, reached)
            update["technical_planning_visited_step"] = max(
                step, reached, state.get("technical_planning_visited_step") or 0,
            )
        if next_step <= 4:
            return ApplicationPlanningReviewResumeDecision(
                update={**update, "technical_planning_step": next_step,
                        "technical_planning_setup_id": uuid4().hex,
                        "phase": "planning_stage_entry", "status": "requires_user_input"},
                target_node="planning_stage_entry",
            )
        update["application_planning_recovery_boundary"] = _technical_input_boundary(
            operation=(
                ApplicationPlanningOperation.REGENERATE
                if isinstance(state.get("technical_plan"), dict) and state.get("technical_plan")
                else ApplicationPlanningOperation.INITIAL
            ),
            gate_id=payload["gateId"],
            artifact_revision=payload["artifactRevision"],
        )
        update["technical_planning_review_return"] = {}
        update["technical_planning_reached_step"] = 4
        return ApplicationPlanningReviewResumeDecision(
            update=update,
            target_node="technical_planning_begin",
        )
    if effective_node_name == "technical_planning" and submission.action == "back_to_technical_configuration":
        return ApplicationPlanningReviewResumeDecision(
            update={
                **update,
                "technical_planning_step": 1,
                "technical_planning_setup_id": uuid4().hex,
                "phase": "planning_stage_entry",
                "status": "requires_user_input",
                "clarification": {},
            },
            target_node="planning_stage_entry",
        )
    if effective_node_name == "requirement_document":
        # 阶段入口会重读磁盘，提前冻结用户看到的文档指纹。
        update["reviewed_prd_sha256"] = (state.get("requirement_spec") or {}).get("sourceSha256", "")
    if submission.edited_requirement_spec is not None:
        update["edited_requirement_spec"] = submission.edited_requirement_spec
    if submission.requirement_spec_feedback:
        update["requirement_spec_feedback"] = submission.requirement_spec_feedback
    if submission.ui_action is not None:
        update["ui_design_action"] = submission.ui_action
    if submission.action == "revise" or technical_answer:
        clarification = payload.get("clarification")
        clarification = clarification if isinstance(clarification, dict) else {}
        repair = clarification.get("mode") in {
            "technical_plan_generation_error",
            "project_plan_dependency_validation_error",
            CLARIFICATION_MODE,
        }
        if not repair:
            # generation error 的 revise 属于失败候选续修，必须保留 repair candidate/errors；
            # 只有用户直接修订正式产物时才开启新的 baseline revision transaction。
            update.update(
                begin_current_artifact_revision(
                    state,
                    node_name=effective_node_name,
                    request=submission.request,
                )
            )
        operation = ApplicationPlanningOperation.REPAIR if repair else ApplicationPlanningOperation.REVISE
        # 只有本次失败卡的内置重试能丢弃无法定位的工作副本，普通修改仍走原修订流程。
        update["technical_retry_active"] = ""
        update["technical_retry_next"] = ""
        if retry_control:
            previous = parse_application_planning_boundary(state.get("application_planning_recovery_boundary"))
            strategy = state.get("technical_retry_next", "")
            if (previous and previous.repair_unlocated) or strategy == "regenerate":
                operation = ApplicationPlanningOperation.REGENERATE
            elif strategy in {"repair", "section"}:
                update["technical_retry_active"] = strategy
        update["application_planning_recovery_boundary"] = _technical_input_boundary(
            operation=operation,
            gate_id=payload["gateId"],
            artifact_revision=payload["artifactRevision"],
        )
        if effective_node_name == "technical_planning":
            # 已校验的失败审阅动作先把来源写进 checkpoint；begin 才做 lifecycle CAS 交接。
            update["technical_plan_repair_source_run_id"] = (
                str(state.get("active_run_id") or "")
                if clarification.get("mode") in {"technical_plan_generation_error", CLARIFICATION_MODE}
                else ""
            )
        if effective_node_name == "ui_confirmation":
            update["ui_design_action"] = {
                "action": "adjust_pages",
                "pageIds": [],
                "instruction": submission.request.strip(),
            }
    target_node = (
        "product_planning"
        if effective_node_name == "requirement_document"
        else (
            "technical_planning_begin"
            if effective_node_name == "technical_planning"
            and (submission.action == "revise" or technical_answer)
            else (
                "technical_planning_confirm"
                if effective_node_name == "technical_planning"
                else effective_node_name
            )
        )
    )
    return ApplicationPlanningReviewResumeDecision(
        update=update,
        target_node=target_node,
    )


def _effective_application_planning_review_node(
    state: ProjectState,
    node_name: str,
) -> str:
    """修正已挂起在需求节点、但实际携带联合需求文档确认的当前 checkpoint。"""

    clarification = state.get("clarification")
    clarification = clarification if isinstance(clarification, dict) else {}
    if (
        node_name == "requirements"
        and clarification.get("mode") == "requirement_document_confirmation"
    ):
        # 旧的非修改回复把 requirement_document 误返回 requirements_review。
        # 保留已发给客户端的 gate 身份，但按 clarification 的真实语义续跑。
        return "requirement_document"
    return node_name


def _application_planning_runtime_update(
    config: RunnableConfig | None,
) -> dict[str, Any]:
    """门禁校验通过后再提取本轮运行元数据，避免失败恢复污染 pending writes。"""

    if not isinstance(config, dict):
        return {}
    metadata = config.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    configurable = config.get("configurable")
    configurable = configurable if isinstance(configurable, dict) else {}
    thread_id = str(
        metadata.get("thread_id") or configurable.get("thread_id") or ""
    ).strip()
    run_id = str(metadata.get("run_id") or "").strip()
    update: dict[str, Any] = {}
    if thread_id:
        update["active_thread_id"] = thread_id
    if run_id:
        update["active_run_id"] = run_id
    for metadata_key, state_key in (
        ("selected_skill_names", "selected_skill_names"),
        ("workspace", "workspace"),
        ("project_id", "project_id"),
        ("editor_mode", "editor_mode"),
        ("workflow_scope", "workflow_scope"),
    ):
        if metadata_key in metadata and metadata[metadata_key] is not None:
            update[state_key] = metadata[metadata_key]
    return update


def requirements_review(
    state: ProjectState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """暂停 RequirementSpec 审阅并持久化后继路由事实。"""

    decision = prepare_application_planning_review_resume(state, "requirements", config)
    return {
        **decision.update,
        "application_planning_review_route": decision.target_node,
    }


def route_requirements_review(state: ProjectState) -> str:
    """从 Durable Graph State 读取需求审阅后继，并对缺失或非法值 fail closed。"""

    target = str(state.get("application_planning_review_route") or "").strip()
    allowed = {
        "requirements",
        "product_planning",
        "design_intent_analysis",
    }
    if target not in allowed:
        raise ApplicationPlanningRoutingError(
            "requirements_review 缺少合法的服务端路由事实。"
        )
    return target


def requirement_document_review(
    state: ProjectState,
    config: RunnableConfig,
) -> Command[Literal["requirements", "product_planning", "design_intent_analysis"]]:
    """暂停联合需求文档审阅并恢复到产品规划或设计意图分析。"""

    return resume_application_planning_review(state, "requirement_document", config)


def ui_confirmation_review(
    state: ProjectState,
    config: RunnableConfig,
) -> Command[Literal["ui_confirmation", "design_intent_analysis"]]:
    """暂停 UiDesign 审阅并恢复到 UI 动作或设计意图分析。"""

    return resume_application_planning_review(state, "ui_confirmation", config)


def technical_planning_review(
    state: ProjectState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """暂停 TechnicalPlan 审阅并持久化 begin/confirm/design-change 后继路由。"""

    decision = prepare_application_planning_review_resume(state, "technical_planning", config)
    return {
        **decision.update,
        "application_planning_review_route": decision.target_node,
    }


def planning_stage_entry(
    state: ProjectState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """暂停在计划阶段入口并持久化 begin 后继，只有显式动作才能开始 TechnicalPlan。"""

    decision = prepare_application_planning_review_resume(state, "planning_stage_entry", config)
    return {
        **decision.update,
        "application_planning_review_route": decision.target_node,
    }


def route_planning_stage_entry(state: ProjectState) -> str:
    """从入口 checkpoint 读取服务端决定的 TechnicalPlan begin 后继。"""

    target = str(state.get("application_planning_review_route") or "").strip()
    if target not in {"planning_stage_entry", "ui_confirmation", "technical_planning_begin", "design_intent_analysis"}:
        raise ApplicationPlanningRoutingError("计划阶段入口缺少合法的服务端路由事实。")
    return target


def route_technical_planning_review(state: ProjectState) -> str:
    """从 TechnicalPlan review checkpoint 读取服务端决定的 durable 后继。"""

    target = str(state.get("application_planning_review_route") or "").strip()
    if target not in {
        "technical_planning_begin",
        "technical_planning_confirm",
        "technical_planning_review",
        "planning_stage_entry",
        "design_intent_analysis",
    }:
        raise ApplicationPlanningRoutingError(
            "technical_planning_review 缺少合法的服务端路由事实。"
        )
    return target


def _technical_input_boundary(
    *,
    operation: ApplicationPlanningOperation,
    gate_id: str,
    artifact_revision: str,
) -> dict[str, Any]:
    """记录技术规划入口的操作和原确认卡身份，不对请求或当前规划计算内容指纹。"""
    return application_planning_boundary_payload(
        operation_id=f"technical-plan-{uuid4().hex}",
        operation=operation,
        boundary=ApplicationPlanningRecoveryBoundary.INPUT_COMMITTED,
        gate_id=gate_id,
        artifact_revision=artifact_revision,
    )


def pending_review_node(state: ProjectState) -> str:
    """返回设计闲聊结束后需要重新挂起的原审阅门节点。"""

    origin = str(state.get("design_interaction_origin") or "requirements")
    if origin == "product_planning":
        return "requirement_document_review"
    if origin == "planning_stage_entry":
        return "planning_stage_entry"
    return (
        f"{origin}_review"
        if origin in ARTIFACT_BY_NODE
        else "requirements_review"
    )

"""Application Planning TechnicalPlan 的事务化 Graph 节点。"""

from __future__ import annotations

from copy import deepcopy
import logging
from typing import Any
from uuid import uuid4

from app.domain.application_revision import RevisionTarget
from app.domain.application_planning_recovery import (
    ApplicationPlanningRecoveryBoundary,
    ApplicationPlanningOperation,
    application_planning_boundary_payload,
    application_planning_sha256,
    parse_application_planning_boundary,
)
from app.graph.nodes.common import workspace_from_state

logger = logging.getLogger("uvicorn.error")
from app.graph.state import ProjectState
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from app.services.technical_plan_carryover import (
    carryover_source, drop_generated_fields,
    read_technical_plan_carryover,
)
from app.domain.technical_plan_changeset import CLARIFICATION_MODE
from app.tools.ask_user import AskUserQuestion, build_ask_user_payload
from app.services.technical_plan_merger import (
    preserve_deletion_records,
    prune_unbased_deletions,
    strip_change_status,
    technical_plan_revision_diff,
)
from app.agents.main.technical_plan_revision import generate_technical_plan_revision
from app.services.application_planning_persistence import (
    confirm_application_planning_artifacts,
)
from app.services.development_change_snapshot import write_change_snapshot
from app.workspace.plan_documents import (
    commit_technical_plan_document,
    current_technical_plan_json_path,
    load_project_plan_json,
    technical_plan_json_path,
)


def _deleted_page_ids(state: ProjectState) -> set[str]:
    """取本轮需求标记为删除的页面 ID。

    优先读 `requirement_spec_diff`（带标记的展示版）；没有时回退读 `requirement_spec`
    上的标记（部分路径直接沿用带标记的规格）。两者都是同一份需求事实。
    """

    for value in (state.get("requirement_spec_diff"), state.get("requirement_spec")):
        pages = value.get("pages") if isinstance(value, dict) else None
        if not isinstance(pages, list):
            continue
        deleted = {
            str(page.get("pageId") or "").strip()
            for page in pages
            if isinstance(page, dict)
            and str(page.get("_change_status") or "") == "deleted"
            and str(page.get("pageId") or "").strip()
        }
        if deleted:
            return deleted
    return set()


def _technical_plan_transaction_baseline(state: ProjectState, workspace: str) -> dict[str, Any]:
    """取 TechnicalPlan **事务恢复基线**：优先 state 中的上一版，缺失时回退读磁盘。

    这份基线用于 boundary 摘要、续跑和冷进入判定，回答“本次生成从哪一版继续修改”。
    冷进入的首次审阅使用迭代 carryover；续用当前草稿时，本基线同时作为该轮审阅差异基线，
    让上一轮新增内容在本轮显示未变更。开发全量变更仍由 change snapshot 独立对比 carryover。

    **不能直接返回 `state["technical_plan"]`**：换分支派生新迭代时，checkpoint 里可能
    残留更早一轮的旧技术规划，它描述的是别的分支的现状，拿来当基线会把整份计划标错。
    只有基线变更块（`technical_plan_baseline_origin`）标记为 `resumed` 时才沿用 state；
    其余情况一律以磁盘 / 交接记录为准。没有磁盘依据时返回空 dict，按首轮创建处理。

    首轮要显示"全部新增"是展示层的事；technical_plan_revision_diff 仅计算标记，
    不决定哪些模型内容可被采纳，也不能用基线补回或覆盖操作结果。
    """

    if state.get("technical_plan_baseline_origin") == "resumed":
        current = state.get("technical_plan")
        if isinstance(current, dict) and current:
            return drop_generated_fields(deepcopy(current))
    # 生产阶段入口已把磁盘当前规划加载到 state，直接把其业务内容作为本次修改基础。
    current = state.get("technical_plan")
    if isinstance(current, dict) and current:
        return drop_generated_fields(deepcopy(current))
    path = current_technical_plan_json_path(state)
    if path.is_file() or path.with_suffix(".md").is_file():
        plan = load_project_plan_json(path, hydrate_detail_designs=True)
        if isinstance(plan, dict) and plan:
            return drop_generated_fields(plan)
    carried = read_technical_plan_carryover(workspace)
    return drop_generated_fields(carried) if carried else {}


def _technical_plan_review_baseline(
    state: ProjectState,
    workspace: str,
    *,
    transaction_baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """取冷进入后首次审阅的迭代初始基线。

    `technical-plan-carryover.json` 只供新迭代第一次生成比较；续用当前草稿的后续修订，
    由 begin/generate 改用事务基线，确保每次修改都与上一轮已展示内容比较。
    没有交接记录时回退到事务基线，保持首轮创建行为。
    """

    carried = read_technical_plan_carryover(workspace)
    if carried:
        return drop_generated_fields(carried)
    if transaction_baseline is not None:
        return transaction_baseline
    return _technical_plan_transaction_baseline(state, workspace)


def _technical_operation(state: ProjectState) -> ApplicationPlanningOperation:
    """读取本次操作类型；boundary 只提供操作元数据，不决定节点能否继续。"""
    boundary = parse_application_planning_boundary(
        state.get("application_planning_recovery_boundary")
    )
    if boundary is not None:
        return boundary.operation
    if state.get("change_id"):
        return ApplicationPlanningOperation.REVISE
    return ApplicationPlanningOperation.REPAIR if state.get("technical_plan") else ApplicationPlanningOperation.INITIAL


def _technical_request(state: ProjectState) -> str:
    """从当前交互或服务端设计变更上下文读取 TechnicalPlan 请求。"""

    interaction = state.get("application_planning_interaction")
    if isinstance(interaction, dict) and interaction.get("action") in {"answer", "revise", "design_change"}:
        return str(interaction.get("request") or "").strip()
    return str(
        state.get("design_change_generation_request")
        or state.get("design_change_request")
        or state.get("request")
        or ""
    ).strip()


def _technical_workspace(state: ProjectState) -> str:
    """从当前节点输入取工作区，不读取生命周期来定位或允许生成。"""
    return workspace_from_state(state)


def _boundary_payload_for_state(
    state: ProjectState,
    *,
    boundary: ApplicationPlanningRecoveryBoundary,
    candidate: Any | None = None,
    repair_unlocated: bool = False,
) -> dict[str, Any]:
    """沿用当前操作身份记录节点进度，不保存或比较请求与输入基线的内容指纹。"""

    current = parse_application_planning_boundary(state.get("application_planning_recovery_boundary"))
    return application_planning_boundary_payload(
        operation_id=current.operation_id if current else f"technical-plan-{uuid4().hex}",
        operation=_technical_operation(state),
        boundary=boundary,
        gate_id=current.gate_id if current else None,
        artifact_revision=current.artifact_revision if current else None,
        candidate=candidate,
        repair_unlocated=repair_unlocated,
    )


async def technical_planning_begin(state: ProjectState) -> dict[str, Any]:
    """整理当前 TechnicalPlan 输入并推进到模型生成阶段，不检查旧 boundary 状态。"""

    workspace = _technical_workspace(state)
    operation = _technical_operation(state)
    request = _technical_request(state)
    if operation is ApplicationPlanningOperation.REVISE and not request:
        raise ValueError("TechnicalPlan revise 必须提供明确的修改要求。")

    # 冷进入先取迭代 carryover；续用当前草稿时，下方把审阅基线推进到本轮修改前的上一版。
    transaction_baseline = _technical_plan_transaction_baseline(state, workspace)
    technical_plan_baseline = _technical_plan_review_baseline(
        state, workspace, transaction_baseline=transaction_baseline,
    )
    # 沿用 state 里的规划当基线，说明这是同一轮已提交计划的续跑 / 重试；
    # 否则是冷进入（新迭代、换分支派生），state 里的旧规划不可信。
    # 比较前先剥掉展示 / 派生字段：`_technical_plan_transaction_baseline` 返回的已是干净版，
    # state 里可能是带 `_change_status` 的展示版，直接比较会因多出的标记误判成
    # "不是同一份"，把本应续跑的场景错当成冷进入而清空计划。
    state_plan_business = (
        drop_generated_fields(deepcopy(state.get("technical_plan")))
        if isinstance(state.get("technical_plan"), dict) and state.get("technical_plan")
        else {}
    )
    technical_plan_baseline_origin = (
        "resumed"
        if state.get("technical_plan_baseline_origin") == "resumed"
        or (
            bool(state_plan_business)
            and transaction_baseline == state_plan_business
        )
        else ""
    )
    if technical_plan_baseline_origin == "resumed":
        # 每次修订只展示相对上一版草稿的变化；整轮开发范围仍由 change snapshot 独立对比 carryover。
        technical_plan_baseline = transaction_baseline

    change_id = str(state.get("change_id") or "").strip()
    # 需求/设计正式修订已经拥有自己的 revision，不得再次按技术专项修订入场。
    active_revision = state.get("formal_revision") or {}
    design_revision = (
        active_revision.get("formalBranch") == "design_stage_revision"
    )
    if operation is ApplicationPlanningOperation.REVISE and change_id and not design_revision:
        target = state.get("change_target")
        if not isinstance(target, dict) or not target:
            raise ValueError("TechnicalPlan formal revision 缺少 change target。")
        target_model = RevisionTarget.model_validate(target)
    # 冷进入 begin 且 state 残留了别的分支的旧规划：不能带着它进 generate，
    # 否则整份计划被当成"上一版现状"，合并后既丢了本轮产出、又全部标错。
    # 判定依据是基线取值来源，而不是"baseline 是否非空"——旧规划可能在下一轮
    # 已作废，derived 分支不会把它登记进交接记录，此时 state 有值但基线为空。
    cold_stale_plan = (
        technical_plan_baseline_origin != "resumed"
        and isinstance(state.get("technical_plan"), dict)
        and bool(state.get("technical_plan"))
    )
    if operation is ApplicationPlanningOperation.REGENERATE:
        # 仅在本次重试入口清除同一输入的待修稿、成功片段和截断标记。
        # 后续若生成中断，继续 generate 时仍可复用新一轮已经完成的内容。
        TechnicalPlanFragmentStore(workspace).clear(state.get("technical_plan_generation_input_sha256", ""))
    return {
        "phase": "technical_planning_begin",
        "status": "running",
        # 每轮从已校验的输入捕获基线；后续候选提交不得覆盖它，冷进入沿 checkpoint 读取。
        "technical_plan_baseline": technical_plan_baseline,
        # 基线来源：本轮已写入 state 的规划视为沿用旧值，冷进入 / 新迭代按磁盘重算。
        "technical_plan_baseline_origin": technical_plan_baseline_origin,
        **((
            {"technical_plan": {}, "project_plan": {}}
        ) if cold_stale_plan else {}),
        "resume_from": "",
        "application_planning_recovery_boundary": _boundary_payload_for_state(
            state,
            boundary=ApplicationPlanningRecoveryBoundary.GENERATION_READY,
        ),
        "application_planning_interaction": {},
        "technical_plan_candidate": {},
        "technical_plan_candidate_markdown": "",
        "technical_plan_candidate_sha256": "",
        "technical_plan_repair_source_run_id": "",
        "timeline": ["technical_planning_begin"],
    }


def _active_page_ids(plan: dict[str, Any]) -> set[str]:
    """以稳定页面身份比较技术基线与上游范围，删除记录和路由都不参与比较。"""

    pages = plan.get("pages")
    return {
        page["pageId"] for page in pages
        if isinstance(page, dict) and isinstance(page.get("pageId"), str)
        and page.get("_change_status") != "deleted"
    } if isinstance(pages, list) else set()


def technical_planning_generate(state: ProjectState) -> dict[str, Any]:
    """生成和校验候选并保存内部片段，不写正式文档或消费确认。"""

    operation = _technical_operation(state)
    requirement_spec = state.get("requirement_spec")
    if not isinstance(requirement_spec, dict):
        raise ValueError("TechnicalPlan 必须读取已确认的 RequirementSpec。")

    # 仅在模型节点读取规划助手；这些 import 不能移动到 begin/commit，确保副作用边界清晰。
    from app.graph.nodes.planning import (
        _attach_technical_plan_contracts,
        _generate_valid_technical_plan,
        _project_plan_validation_errors,
        _technical_planning_requirement_spec,
    )

    technical_requirement = _technical_planning_requirement_spec(
        state,
        requirement_spec,
    )
    request = _technical_request(state)
    inputs = state.get("technical_planning_inputs")
    if inputs:
        from app.services.planning_contracts import verify_contracts
        from app.services.technical_planning_configuration import _validate_business_capabilities
        from app.services.technical_planning_inputs import evidence
        from app.workspace.planning_input_documents import planning_capabilities

        # 重新读取已选中的结构；不让过期草稿或资源名称代替真实证据。
        try:
            config = technical_requirement["application_config"]
            _validate_business_capabilities(config, state)
            inputs = {**inputs, **planning_capabilities(config)}
            if inputs["runiu"] and not inputs.get("usage", "").strip():
                raise ValueError("请返回 API 契约步骤填写孺牛审批的使用位置和用途。")
            if not inputs["runiu"]:
                inputs.pop("usage", None)
            resources = evidence(_technical_workspace(state), inputs)
            groups = verify_contracts(
                inputs, resources, state=state,
                login=config["auth"]["enable"],
                frontend_only=bool(inputs.get("frontendOnly")),
            )
        except ValueError as exc:
            return _technical_generation_failure(state, [str(exc)], {})
    if request:
        technical_requirement = {
            **technical_requirement,
            "planning_adjustment_request": request,
        }
    existing_plan = (
        deepcopy(state.get("technical_plan"))
        if isinstance(state.get("technical_plan"), dict)
        and state.get("technical_plan")
        else None
    )
    # 首轮无基线才整份生成；待确认卡修订与携带上一版基线的新迭代都走原子 ChangeSet。
    workspace = workspace_from_state(state)
    # 后续修订与上一版草稿比较；仅新迭代第一次生成使用冻结的 carryover。
    baseline = (
        drop_generated_fields(deepcopy(existing_plan))
        if existing_plan is not None
        else (_technical_plan_review_baseline(state, workspace) or None)
    )
    # 阶段重试也可能重新读取旧草稿；页面范围不一致时它只能作差异基线。
    # 新迭代的 carryover 与页面范围稳定的专项修订，继续保留原 ChangeSet 链路。
    product_plan = technical_requirement.get("confirmed_product_plan")
    upstream_refresh = (
        existing_plan is not None
        and isinstance(product_plan, dict)
        and product_plan.get("confirmation_status") == "confirmed"
        and _active_page_ids(existing_plan) != _active_page_ids(product_plan)
        and (
            operation in {ApplicationPlanningOperation.INITIAL, ApplicationPlanningOperation.REPAIR}
            or (state.get("formal_revision") or {}).get("formalBranch") == "design_stage_revision"
        )
    )
    generation_fragments = {}
    revision_base = existing_plan or baseline
    new_iteration_revision = (
        existing_plan is None
        and revision_base is not None
        and bool(request)
        and bool(read_technical_plan_carryover(workspace))
    )
    edits_current_plan = (
        existing_plan is not None and not upstream_refresh
        and (bool(request) or operation in {ApplicationPlanningOperation.REVISE, ApplicationPlanningOperation.REPAIR})
    )
    # 整份重试仍保留原规划用于比较差异，但不把旧稿交给模型做增量修改。
    regenerate = operation is ApplicationPlanningOperation.REGENERATE
    direct_revision = not regenerate and (new_iteration_revision or edits_current_plan)
    retry_active = state.get("technical_retry_active", "") if operation is ApplicationPlanningOperation.REPAIR else ""
    if inputs:
        from app.services.technical_planning_assembly import assemble_plan

        # 逐接口产物汇总后的可审阅正文由最终规划生成，不能复用其他生成方式留下的旧稿。
        generation_fragments.pop("source", None)
        try:
            plan = assemble_plan(technical_requirement, inputs, groups, resources)
            plan = _attach_technical_plan_contracts(state, plan)
            plan["confirmation_status"] = "pending_user_confirmation"
        except (TypeError, ValueError) as exc:
            return _technical_generation_failure(state, [str(exc)], generation_fragments)
        errors, failed_candidate = [], None
    elif direct_revision:
        from app.workspace.technical_plan_documents import read_technical
        # 旧版没有 Markdown，须核对模型即将使用的 JSON 与实际读取的版本一致。
        legacy_digest = ""
        if new_iteration_revision:
            source = carryover_source(workspace)
        else:
            document = read_technical(current_technical_plan_json_path(state))
            source, legacy_digest = document.text, document.legacy_digest
            if legacy_digest and document.plan != revision_base:
                raise ValueError("旧版技术规划已变化，请重新发起修改。")
        plan, errors = generate_technical_plan_revision(
            state, technical_requirement, revision_base, request, source=source, output=generation_fragments,
            allow_clarification=edits_current_plan,
        )
        if questions := generation_fragments.get("questions"):
            return _technical_generation_failure(state, questions, generation_fragments, clarify=True)
        if plan is None:
            return _technical_generation_failure(state, errors, generation_fragments)
        # 模型生成期间外部修改过 JSON 时，不能把旧候选绑定到新版本。
        if legacy_digest and read_technical(current_technical_plan_json_path(state)).legacy_digest != legacy_digest:
            raise ValueError("旧版技术规划已变化，请重新发起修改。")
        failed_candidate = None
    else:
        # 分章节重试仅适用于模型生成，已确认契约的汇总和当前规划修订各自处理失败。
        if retry_active == "section":
            technical_requirement["technical_retry_section"] = True
        if existing_plan and not upstream_refresh and not regenerate:
            # 无明确修改要求的复核继续基于当前结构化规划。
            from app.workspace.technical_plan_documents import read_technical
            generation_fragments["source"] = read_technical(current_technical_plan_json_path(state)).text
            technical_requirement["technical_plan_repair_source"] = generation_fragments["source"]
        plan, errors, failed_candidate = _generate_valid_technical_plan(
            state, technical_requirement, None if upstream_refresh or regenerate else existing_plan,
            generation_fragments=generation_fragments,
        )
    if plan is None:
        # 只在真实业务纠错耗尽后升级。未生成候选或传输故障继续当前步骤。
        from app.services.planning_retry_strategy import next_retry
        strategy = retry_active
        if "repair_progress" in generation_fragments:
            strategy = next_retry(retry_active, progressed=generation_fragments["repair_progress"],
                                  isolated=generation_fragments["repair_isolated"])
            hint = {"section": "重试将重做出错章节或片段。", "regenerate": "点击重试将重新生成整份技术规划。",
                    "repair": "重试将基于原稿和校验错误重新修复。"}[strategy]
            errors = [*errors]
            if errors and hint not in errors[0]:
                errors[0] = (errors[0].removesuffix("重试将基于原稿和校验错误重新修复。")
                             .removesuffix("重试将从未完成片段继续。") + hint)
        # 生成失败不写正式文档；审阅节点把错误作为当前业务交互展示。
        return {
            "phase": "technical_planning_generate",
            "status": "requires_user_input",
            "technical_retry_next": strategy,
            "technical_retry_active": "",
            "technical_plan_repair_candidate": failed_candidate or {},
            "technical_plan_repair_source_run_id": "",
            "technical_plan_repair_errors": errors[:12],
            "technical_plan_generation_input_sha256": generation_fragments.get("input_sha256", ""),
            "application_planning_recovery_boundary": _boundary_payload_for_state(
                state,
                boundary=ApplicationPlanningRecoveryBoundary.REVIEW_READY,
                repair_unlocated=generation_fragments.get("unlocated", False),
            ),
            "technical_plan_candidate": {},
            "technical_plan_candidate_markdown": "",
            "technical_plan_candidate_sha256": "",
            "clarification": _technical_generation_error_payload(errors),
            "timeline": ["technical_planning_generate"],
        }
    # 结果已经由生成/原子修订确定，基线只负责展示与现行开发删除记录。
    # 不做白名单、按页签合并、类型补回或模型候选兜底。
    candidate = preserve_deletion_records(existing_plan or baseline, plan)
    # 所有技术规划删除记录只对正式版本负责，草稿新增后撤回的内容不带入开发。
    formal_path = technical_plan_json_path(state)
    deletion_baseline = (
        load_project_plan_json(formal_path)
        if formal_path.is_file() else read_technical_plan_carryover(workspace)
    )
    candidate = prune_unbased_deletions(candidate, deletion_baseline)
    resource_review = None
    if inputs:
        from app.services.technical_planning_review import build_review
        from app.workspace.technical_plan_documents import append_resource_review
        from app.workspace.technical_plan_projection import business
        from app.workspace.technical_plan_source import render_source

        try:
            resource_review = build_review(candidate, inputs, resources)
            generation_fragments["source"] = append_resource_review(render_source(business(candidate)), resource_review)
        except ValueError as exc:
            return _technical_generation_failure(state, [str(exc)], generation_fragments)
    merged_with_status = technical_plan_revision_diff(baseline, candidate)
    # 只校验最终候选；不使用物化/修复返回值再次修改已核验的操作结果。
    try:
        validation_plan = _attach_technical_plan_contracts(state, candidate)
        errors = _project_plan_validation_errors(validation_plan, state)
    except (TypeError, ValueError) as exc:
        errors = [str(exc)]
    if errors:
        if inputs:
            return _technical_generation_failure(state, errors, generation_fragments)
        return {
            "phase": "technical_planning_generate",
            "status": "requires_user_input",
            "technical_plan_repair_candidate": candidate,
            "technical_plan_repair_errors": errors[:12],
            "technical_plan_generation_input_sha256": generation_fragments.get("input_sha256", ""),
            "application_planning_recovery_boundary": _boundary_payload_for_state(
                state, boundary=ApplicationPlanningRecoveryBoundary.REVIEW_READY,
            ),
            "technical_plan_candidate": {},
            "technical_plan_candidate_markdown": "",
            "technical_plan_candidate_sha256": "",
            "technical_plan_candidate_diff": {},
            "clarification": _technical_generation_error_payload(errors),
            "timeline": ["technical_planning_generate"],
        }
    candidate_sha256 = application_planning_sha256(candidate)
    # 展示版必须随候选一起流转：它不参与校验，但 commit 落盘后前端读的是 `technical_plan`，
    # 只有独立字段才能带着 `_change_status` 抵达确认界面。它经 checkpoint 传递给 commit，
    # 绝不能放进 `technical_plan`（校验会拒绝该字段，下一轮基线也会被污染）。
    return {
        "phase": "technical_planning_generate",
        "status": "running",
        # 清理可能残留的展示态；本轮的展示版走 `technical_plan_candidate_diff`。
        "technical_plan": {},
        "project_plan": {},
        "technical_plan_candidate": candidate,
        "technical_plan_resource_review": resource_review,
        "technical_plan_candidate_markdown": generation_fragments.get("source", ""),
        "technical_plan_candidate_sha256": candidate_sha256,
        "technical_plan_candidate_diff": merged_with_status,
        "technical_plan_diff": merged_with_status,
        "application_planning_recovery_boundary": _boundary_payload_for_state(
            state,
            boundary=ApplicationPlanningRecoveryBoundary.CANDIDATE_COMMITTED,
            candidate=candidate,
        ),
        "technical_plan_repair_candidate": {},
        "technical_plan_repair_errors": [],
        "technical_plan_generation_input_sha256": generation_fragments.get("input_sha256", ""),
        "technical_plan_repair_source_run_id": "",
        "timeline": ["technical_planning_generate"],
    }


def _technical_generation_failure(
    state: ProjectState, errors: list[str], fragments: dict[str, Any], *, clarify: bool = False,
) -> dict[str, Any]:
    """将变更集规划、原子操作或全局校验失败接回原错误门，保留当前草稿。"""

    clarification = _technical_generation_error_payload(errors)
    clarification["message"] = "技术修订未完成，原草稿已保留，请核对修改要求及关联引用。"
    if state.get("technical_planning_inputs"):
        clarification["planningAssembly"] = True
        clarification["message"] = "请核对本次规划。\n" + "\n".join(errors[:12])
    if clarify:
        clarification = build_ask_user_payload([
            AskUserQuestion(header=f"修改范围{index + 1}", question=question, type="text")
            for index, question in enumerate(errors[:8])
        ])
        clarification.update(mode=CLARIFICATION_MODE, message="请补充技术规划修改信息，已有规划已保留。")
    return {
        "phase": "technical_planning_generate",
        "status": "requires_user_input",
        "technical_plan_repair_candidate": {},
        "technical_plan_repair_errors": [] if clarify else errors[:12],
        "technical_plan_generation_input_sha256": fragments.get("input_sha256", ""),
        "technical_plan_repair_source_run_id": "",
        "application_planning_recovery_boundary": _boundary_payload_for_state(
            state, boundary=ApplicationPlanningRecoveryBoundary.REVIEW_READY,
        ),
        "technical_plan_candidate": {},
        "technical_plan_candidate_markdown": "",
        "technical_plan_candidate_sha256": "",
        "technical_plan_candidate_diff": {},
        "clarification": clarification,
        "timeline": ["technical_planning_generate"],
    }


def _technical_generation_error_payload(errors: list[str]) -> dict[str, Any]:
    """把模型生成失败转换为仅供当前 TechnicalPlan 审阅门消费的错误载荷。"""

    return {
        "mode": "technical_plan_generation_error",
        "status": "requires_user_input",
        "message": "技术规划自动修复后仍未通过校验。",
        "errors": [str(error).strip() for error in errors if str(error).strip()][:8],
        "questions": [],
    }


def technical_planning_commit(state: ProjectState) -> dict[str, Any]:
    """按当前候选原子保存 TechnicalPlan 草稿，保留原用户确认门。"""

    candidate = state.get("technical_plan_candidate")
    if not isinstance(candidate, dict) or not candidate:
        raise ValueError("TechnicalPlan candidate 缺失，拒绝执行 commit。")
    # checkpoint 中已有当前候选，按该候选继续提交，不以旧摘要判断能否继续。
    candidate_sha256 = application_planning_sha256(candidate)
    # 展示版只用于确认界面的分区与徽标；剥离标记后必须与候选完全一致，
    # 否则说明展示版被篡改，宁可退回不带标记的视图也不能给用户看错的分区。
    display_plan = state.get("technical_plan_candidate_diff")
    display_plan = (
        deepcopy(display_plan)
        if isinstance(display_plan, dict)
        and display_plan
        and application_planning_sha256(strip_change_status(display_plan)) == candidate_sha256
        else {}
    )
    workspace = _technical_workspace(state)
    json_path = commit_technical_plan_document(
        state, candidate,
        expected_sha256=candidate_sha256, text=state.get("technical_plan_candidate_markdown") or None,
    )
    from app.workspace.technical_plan_documents import read_technical
    from pathlib import Path
    source = read_technical(Path(json_path))
    TechnicalPlanFragmentStore(workspace).clear(str(state.get("technical_plan_generation_input_sha256") or ""))
    from app.graph.nodes.planning import _planning_confirmation_payload
    clarification = _planning_confirmation_payload(state, candidate)
    if review := state.get("technical_plan_resource_review"):
        clarification.update(planningAssembly=True, planningResourceReview=review)

    # 确认界面保留变更展示；下次修改直接读取当前磁盘计划，不保存输入一致性凭据。
    committed_plan = display_plan or candidate
    return {
        "phase": "technical_planning",
        "status": "requires_user_input",
        # 确认界面读取的正式计划带本轮变更标记；校验 / 入库始终用剥离标记的候选。
        "technical_plan": committed_plan,
        "technical_plan_source_sha256": source.digest,
        "technical_plan_diff": display_plan,
        "technical_plan_candidate_diff": {},
        "technical_plan_generation_input_sha256": "",
        "technical_retry_active": "",
        "technical_retry_next": "",
        "project_plan": candidate,
        "technical_plan_json_path": json_path,
        "project_plan_path": json_path,
        "project_plan_json_path": json_path,
        "clarification": clarification,
        "technical_plan_resource_review": None,
        "application_planning_recovery_boundary": _boundary_payload_for_state(
            {**state, "technical_plan": committed_plan},
            boundary=ApplicationPlanningRecoveryBoundary.ARTIFACT_COMMITTED,
            candidate=candidate,
        ),
        "technical_plan_candidate": {},
        "technical_plan_candidate_markdown": "",
        "technical_plan_candidate_sha256": "",
        "timeline": ["technical_planning_commit"],
    }


def technical_planning_confirm(state: ProjectState) -> dict[str, Any]:
    """确认当前 TechnicalPlan 并执行既有 continuation/template 收口逻辑。"""

    plan = state.get("technical_plan")
    if not isinstance(plan, dict) or not plan:
        raise ValueError("TechnicalPlan 正式候选缺失，无法确认。")
    # 确认界面拿到的计划带本轮 `_change_status` 展示标记；确认、校验、落盘一律用剥离后的干净版，
    # 开发变更稍后按正式规划与迭代基线独立计算。
    # 否则标记会被校验当成非法字段，也会跟着正式产物写进 git。
    plan = strip_change_status(plan)
    from app.graph.nodes.planning import (
        _attach_technical_plan_contracts,
        _project_plan_dependency_error_payload,
        _project_plan_validation_errors,
    )
    from app.graph.application_planning_revision import cleared_design_change_context

    request = _technical_request(state)
    confirmed_plan = {
        **plan,
        "confirmation_status": "confirmed",
    }
    confirmed_plan = _attach_technical_plan_contracts(state, confirmed_plan)
    validation_errors = _project_plan_validation_errors(confirmed_plan, state)
    endpoint_designs = None
    if inputs := state.get("technical_planning_inputs"):
        from app.services.planning_contracts import verify_contracts
        from app.services.technical_planning_configuration import _validate_business_capabilities
        from app.services.technical_planning_inputs import evidence
        from app.workspace.planning_input_documents import planning_capabilities

        # 正式确认前只核对证据是否仍有效，不再次调用模型。
        try:
            from app.services.application_config.repository import ApplicationConfigRepository

            config = ApplicationConfigRepository(_technical_workspace(state)).load()
            _validate_business_capabilities(config, state)
            inputs = {**inputs, **planning_capabilities(config)}
            if inputs["runiu"] and not inputs.get("usage", "").strip():
                raise ValueError("请返回 API 契约步骤填写孺牛审批的使用位置和用途。")
            if not inputs["runiu"]:
                inputs.pop("usage", None)
            resources = evidence(_technical_workspace(state), inputs)
            from app.services.technical_planning_review import build_review
            from app.workspace.plan_documents import technical_plan_draft_json_path
            from app.workspace.technical_plan_documents import append_resource_review, read_technical

            verify_contracts(
                inputs, resources, state=state,
                login=config["auth"]["enable"],
                frontend_only=bool(inputs.get("frontendOnly")),
            )
            review = build_review(confirmed_plan, inputs, resources)
            document = read_technical(technical_plan_draft_json_path(state))
            if document.markdown != append_resource_review(document.text, review):
                validation_errors.append("资源规划与当前配置或来源选择不一致，请重新生成规划。")
            else:
                from app.services.planning_runiu_mapping import validated_runiu_designs

                endpoint_designs = validated_runiu_designs(_technical_workspace(state), confirmed_plan, inputs, resources)
        except ValueError as exc:
            validation_errors.append(str(exc))
    # 确认动作只校验并提交当前版本，不是重新生成授权。任何失败都停在原生错误审阅门，
    # 只有用户提交修改意见才回到 begin/generate，避免内容每次稍变就绕过摘要去重。
    if validation_errors:
        failed_confirm_sha256 = list(state.get("technical_plan_failed_confirm_sha256") or [])
        confirmed_business_sha256 = application_planning_sha256(drop_generated_fields(confirmed_plan))
        return {
            "phase": "technical_planning",
            "status": "requires_user_input",
            "clarification": _project_plan_dependency_error_payload(validation_errors),
            "technical_plan_repair_errors": validation_errors[:12],
            "technical_plan_failed_confirm_sha256": list(
                dict.fromkeys([*failed_confirm_sha256, confirmed_business_sha256])
            )[-8:],
            "application_planning_review_route": "",
            "application_planning_interaction": {},
            "timeline": ["technical_planning_confirm"],
        }

    workspace = _technical_workspace(state)
    technical_plan_json = commit_technical_plan_document(
        {**state, "technical_planning_inputs": {**inputs, "verifiedResources": resources}} if inputs else state,
        confirmed_plan,
        expected_source=state.get("technical_plan_source_sha256") or "",
        expected_plan=plan,
        endpoint_designs=endpoint_designs,
    )
    confirmation = confirm_application_planning_artifacts(
        {
            **state,
            "technical_plan": confirmed_plan,
            "technical_plan_json_path": technical_plan_json,
        }
    )
    # 开发资格独立基于最终正式规划与迭代起始基线计算，不能复制计划审阅标记。
    write_change_snapshot(
        workspace, technical_plan=confirmed_plan, product_plan=state.get("product_plan") or {},
        change_id=state.get("change_id") or None,
    )
    revision_continuation: dict[str, Any] = {}
    from app.services.template_state import template_state_path
    template_reconcile_pending = template_state_path(workspace).is_file()
    return {
        "phase": "technical_planning_confirm",
        "planning_development_entered": False,
        "status": "completed",
        "technical_plan": confirmed_plan,
        "project_plan": confirmed_plan,
        "technical_plan_json_path": technical_plan_json,
        "project_plan_path": technical_plan_json,
        "project_plan_json_path": technical_plan_json,
        "application_planning_confirmation": confirmation,
        "revision_continuation": revision_continuation,
        "template_reconcile_pending": template_reconcile_pending,
        "template_start_pending": True,
        # 确认成功，失败记录不再有约束意义，清空以免影响下一轮修订。
        "technical_plan_failed_confirm_sha256": [],
        "technical_plan_repair_errors": [],
        "application_planning_review_route": "",
        "application_planning_interaction": {},
        "timeline": ["technical_planning_confirm"],
        **cleared_design_change_context(),
    }


__all__ = [
    "technical_planning_begin",
    "technical_planning_commit",
    "technical_planning_confirm",
    "technical_planning_generate",
]

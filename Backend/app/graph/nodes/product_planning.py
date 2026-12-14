from __future__ import annotations

from app.agents.model_operations import model_operation
from app.branding import WORKSPACE_ARTIFACT_DIR

import logging
import json
import re
from pathlib import Path
from typing import Any

from langgraph.config import get_stream_writer

from app.agents.main.product_planner import plan_product_with_chat_model
from app.agents.main.document_sync import sync_product_plan_from_markdown
from app.graph.nodes.confirmation import user_confirmed_text
from app.graph.nodes.requirements import (
    formal_requirement_baseline,
    prepare_requirement_spec_confirmation,
)
from app.graph.state import ProjectState
from app.services.generated_document_inclusion import write_generated_documents
from app.services.data_source_policy import datasource_type_from_artifact
from app.services.application_config import read_application_config
from app.services.authorization_manifest import (
    compile_authorization_resources,
    validate_authorization_configuration_projection,
)
from app.services.model_transport_retry import run_with_transport_retry
from app.services.product_plan import (
    authorization_operation_action_coverage,
    authorization_operation_action_coverage_errors,
    create_product_plan,
    requirement_spec_sha256,
    validate_product_plan,
)
from app.services.product_plan_carryover import (
    read_product_plan_carryover,
    reconcile_product_plan_ids,
)
from app.services.requirement_spec_merger import (
    CHANGE_STATUS_FIELD,
    prune_unbased_deleted_pages,
)
from app.tools.ask_user import AskUserQuestion, build_ask_user_payload
from app.workspace.product_plan_documents import (
    confirmed_product_plan_json_path,
    confirmed_product_plan_markdown_path,
    edited_product_plan_markdown,
    product_plan_draft_json_path,
    product_plan_draft_markdown_path,
    write_confirmed_product_plan_documents,
    write_product_plan_documents,
)
from app.workspace.spec_documents import (
    confirmed_requirement_spec_json_path,
    confirmed_requirement_spec_markdown_path,
    requirement_spec_draft_json_path,
    requirement_spec_draft_markdown_path,
    write_confirmed_requirement_spec_document,
    write_requirement_spec_draft_document,
)


logger = logging.getLogger("uvicorn.error")
_PRODUCT_PLAN_GENERATION_ATTEMPTS = 3


class ProductPlanOperationCoverageError(ValueError):
    """表示模型重试后仍缺少可确定绑定的受限业务操作。"""

    def __init__(self, candidate: dict[str, Any], coverage: list[dict[str, Any]]) -> None:
        """保存最后一个候选及其待用户消歧的操作规则。"""

        self.candidate = candidate
        self.coverage = coverage
        names = "、".join(str(item.get("name") or "") for item in coverage)
        super().__init__(f"受限操作无法唯一映射到产品 action：{names}")


def _product_planning_token(token: str) -> None:
    """把产品规划模型的流式文本投射到 AG-UI。"""

    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer({"type": "llm.token", "token": token, "node": "product_planning"})


def _has_explicit_submission(state: ProjectState) -> bool:
    """确保创建流程只消费原生中断恢复产生的产品交互。"""

    return state.get("workflow_scope") != "application_planning" or bool(
        state.get("application_planning_interaction")
    )


def _user_confirmed(request: str) -> bool:
    """识别产品对 ProductPlan 的明确确认。"""

    return user_confirmed_text(
        request,
        positive_signals=("正确", "确认产品规划", "产品规划没问题", "继续", "无误"),
        negative_signals=("修改", "调整", "补充", "不对", "不正确", "重新生成"),
    )


def _application_planning_interaction(state: ProjectState) -> dict[str, Any]:
    """读取当前创建规划的结构化 ProductPlan 动作。"""

    value = state.get("application_planning_interaction")
    return value if isinstance(value, dict) and value else {}


def _product_planning_request(state: ProjectState, interaction: dict[str, Any]) -> str:
    """选择 ProductPlan 的结构化请求，避免创建流程重新解释中文确认词。"""

    if state.get("workflow_scope") == "application_planning" and interaction:
        return str(interaction.get("request") or "").strip()
    return str(state.get("request") or "")


def _confirmation_payload(plan: dict[str, Any]) -> dict[str, Any]:
    """构造 ProductPlan 产品确认交互。"""

    payload = build_ask_user_payload(
        [
            AskUserQuestion(
                header="需求文档确认",
                question=(
                    "需求内容已合并为一份完整需求文档。请确认应用信息、用户角色、功能模块、"
                    "页面目标、业务信息、核心操作、页面跳转、孺牛联动意图和产品验收标准。"
                    "正确时回复“确认需求文档，继续”；需要调整时直接写出修改意见。"
                ),
                type="text",
                placeholder="例如：确认需求文档，继续 / 订单列表需要增加批量导出操作。",
            )
        ]
    )
    payload["mode"] = "requirement_document_confirmation"
    payload["message"] = "请确认完整需求文档后再进入 UI 设计。"
    payload["plan_summary"] = plan.get("app", {}).get("name", "未命名应用")
    return payload


def _confirmed_payload(plan: dict[str, Any]) -> dict[str, Any]:
    """构造 ProductPlan 已确认的清理载荷。"""

    return {
        "mode": "requirement_document_confirmation",
        "status": "clear",
        "question_schema": "gemini_cli.ask_user.v1",
        "questions": [],
        "assumptions": [],
        "message": "需求文档已确认，可以进入 UI 设计。",
        "plan_summary": plan.get("app", {}).get("name", "未命名应用"),
    }


def _validation_retry_feedback(user_feedback: str, errors: list[str]) -> str:
    """把有界校验错误回灌给模型，避免把内部重试转嫁给用户。"""

    diagnostics = "\n".join(f"- {error}" for error in errors[:8])
    repair_instruction = (
        "系统 ProductPlan 一致性校验未通过。请自行修复下列问题并返回完整 ProductPlan；"
        "原始模型 JSON 的根对象只能包含 app、business_flows、pages、external_integrations、product_acceptance_criteria。"
        "authorizationTargets 是服务端在原始 JSON 格式校验通过后确定性生成的内部字段，"
        "即使需求包含权限规则也必须从你的 JSON 中完全删除；"
        "对于每条“缺少受限操作 action”诊断，必须补充一个 name 完全相同的唯一普通产品 action；"
        "对于“受限操作 action 重复”诊断，必须只保留一个同名 action；"
        "对于 pageId 或 actionId 的格式诊断，必须使用 lower_snake_case 重写错误 ID；"
        "lower_snake_case 只能包含小写字母、数字和单个下划线（例如页面 order_list、操作 export），"
        "不得使用大写、连字符、空格或中文。pageId 必须原样使用 RequirementSpec 中对应页面的 pageId；"
        "操作权限资源键超长时，缩短对应 actionId，使用页面内唯一的短名，省去重复的页面前缀；"
        "不要要求用户重试，也不要解释校验过程：\n"
        f"{diagnostics}"
    )
    return f"{user_feedback}\n\n{repair_instruction}" if user_feedback else repair_instruction


def _deleted_page_ids_from_diff(
    requirement_spec: dict[str, Any],
    requirement_spec_diff: dict[str, Any] | None,
) -> set[str]:
    """取出本轮标记为删除的页面 ID。

    `requirement_spec` 是剥离标记的干净版，`_change_status` 只存在于
    `requirement_spec_diff`（需求侧 merger 的展示版）。两处都找不到就返回空集。
    """

    source = (
        requirement_spec_diff
        if isinstance(requirement_spec_diff, dict) and requirement_spec_diff.get("pages")
        else requirement_spec
    )
    return {
        str(page.get("pageId") or "").strip()
        for page in (source.get("pages") or [])
        if isinstance(page, dict)
        and str(page.get(CHANGE_STATUS_FIELD) or "") == "deleted"
        and str(page.get("pageId") or "").strip()
    }


def _generate_valid_product_plan(
    requirement_spec: dict[str, Any],
    *,
    existing_plan: dict[str, Any] | None,
    user_feedback: str,
    carried_pages: dict[str, Any] | None = None,
    business_operation: str | None = None,
    deleted_page_ids: set[str] | None = None,
    runiu_enabled: bool = False,
) -> dict[str, Any]:
    """执行生成、校验、反馈修复的有界循环，只向下游返回合格计划。"""

    initial_operation = business_operation or (
        "revise_product_plan" if existing_plan and user_feedback else "generate_product_plan"
    )

    retry_feedback = user_feedback
    retry_base = existing_plan
    last_errors: list[str] = []
    last_candidate: dict[str, Any] | None = None
    last_coverage: list[dict[str, Any]] = []
    for attempt in range(1, _PRODUCT_PLAN_GENERATION_ATTEMPTS + 1):
        try:
            with model_operation(
                "repair_product_plan" if attempt > 1 else initial_operation,
                business_stage="requirements",
            ):
                candidate = run_with_transport_retry(
                    lambda: plan_product_with_chat_model(
                        requirement_spec,
                        existing_plan=retry_base,
                        user_feedback=retry_feedback,
                        on_token=_product_planning_token,
                        carried_pages=carried_pages,
                        deleted_page_ids=deleted_page_ids,
                        runiu_enabled=runiu_enabled,
                    ),
                    operation_name="产品规划模型调用",
                )
            last_coverage = authorization_operation_action_coverage(
                requirement_spec,
                candidate,
            )
            last_errors = [
                *authorization_operation_action_coverage_errors(
                    requirement_spec,
                    candidate,
                ),
                *validate_product_plan(
                    candidate, requirement_spec, deleted_page_ids=deleted_page_ids,
                ),
            ]
            last_candidate = candidate
        except ValueError as exc:
            candidate = None
            last_errors = [str(exc)]
        if not last_errors and candidate is not None:
            return candidate
        logger.warning(
            "product_plan_validation_retry: attempt=%s/%s errors=%s",
            attempt,
            _PRODUCT_PLAN_GENERATION_ATTEMPTS,
            last_errors,
        )
        if candidate is not None:
            retry_base = candidate
        retry_feedback = _validation_retry_feedback(user_feedback, last_errors)
    generic_operation_error = (
        "ProductPlan.authorizationTargets.operationRules 必须与已确认 restrictedOperations 一一对应。"
    )
    non_coverage_errors = [
        error
        for error in last_errors
        if error != generic_operation_error
        and not error.startswith("缺少受限操作 action：")
        and not error.startswith("受限操作 action 重复：")
    ]
    if last_candidate is not None and last_coverage and not non_coverage_errors:
        raise ProductPlanOperationCoverageError(last_candidate, last_coverage)
    raise ValueError(
        "ProductPlan 自动修复达到上限后仍未通过一致性校验：" + "；".join(last_errors)
    )


def _repair_existing_product_plan(
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any],
    errors: list[str],
    *,
    deleted_page_ids: set[str] | None = None,
    runiu_enabled: bool = False,
) -> dict[str, Any]:
    """先确定性重建旧计划，仍不合格时再进入模型自修复循环。"""

    canonical = create_product_plan(
        requirement_spec,
        agent_plan=existing_plan,
        deleted_page_ids=deleted_page_ids,
        runiu_enabled=runiu_enabled,
    )
    remaining_errors = validate_product_plan(
        canonical, requirement_spec, deleted_page_ids=deleted_page_ids,
    )
    if not remaining_errors:
        return canonical
    return _generate_valid_product_plan(
        requirement_spec,
        existing_plan=canonical,
        user_feedback=_validation_retry_feedback("", errors),
        business_operation="repair_product_plan",
        deleted_page_ids=deleted_page_ids,
        runiu_enabled=runiu_enabled,
    )


def _operation_coverage_clarification(
    requirement_spec: dict[str, Any],
    coverage: list[dict[str, Any]],
) -> dict[str, Any]:
    """构造无法由模型唯一消歧时的产品 action 归属选择题。"""

    pages = [
        item
        for item in requirement_spec.get("pages", [])
        if isinstance(item, dict) and str(item.get("pageId") or "").strip()
    ]
    questions: list[dict[str, Any]] = []
    for item in coverage:
        rule_id = str(item["ruleId"])
        name = str(item["name"])
        candidates = item.get("candidates") if isinstance(item.get("candidates"), list) else []
        if candidates:
            options = [
                {
                    "label": f"{candidate['pageName']} · {candidate['actionName']}",
                    "value": f"action:{candidate['pageId']}:{candidate['actionId']}",
                    "description": "将该权限规则绑定到此现有产品操作。",
                }
                for candidate in candidates
            ]
            question = f"受限操作“{name}”出现了多个同名 action，请选择实际需要受限的操作。"
        else:
            options = [
                {
                    "label": str(page.get("name") or page["pageId"]),
                    "value": f"page:{page['pageId']}",
                    "description": f"在该页面补充“{name}”这一受限操作。",
                }
                for page in pages
            ]
            question = f"需求已确认受限操作“{name}”，但需求文档未包含该操作；请选择它所属的页面。"
        questions.append(
            {
                "id": f"authorization_operation_rule_{rule_id}",
                "header": "受限操作归属",
                "dimension": "权限操作",
                "question": question,
                "type": "choice",
                "multiSelect": False,
                "allowOther": False,
                "options": options,
            }
        )
    return {
        "mode": "authorization_operation_action_resolution",
        "status": "requires_user_input",
        "question_schema": "gemini_cli.ask_user.v1",
        "questions": questions,
        "message": "无法自动确定受限操作对应的产品 action；请完成归属选择后继续。",
    }


def _selected_answer(value: object) -> str:
    """读取选择题的单选值，兼容 AG-UI 的 selected 数组表达。"""

    if isinstance(value, dict):
        selected = value.get("selected")
        if isinstance(selected, list):
            return str(selected[0] if selected else "").strip()
        return str(selected or "").strip()
    return str(value or "").strip()


def _resolve_operation_coverage(
    requirement_spec: dict[str, Any],
    candidate: dict[str, Any],
    coverage: list[dict[str, Any]],
    answers: dict[str, Any],
    *,
    deleted_page_ids: set[str] | None = None,
) -> dict[str, Any]:
    """按用户选择补齐缺失 action 或确定重复 action 的唯一权限绑定。"""

    selected_actions: dict[str, tuple[str, str]] = {}
    plan = create_product_plan(
        requirement_spec,
        agent_plan=candidate,
        deleted_page_ids=deleted_page_ids,
    )
    for item in coverage:
        rule_id = str(item["ruleId"])
        selection = _selected_answer(answers.get(f"authorization_operation_rule_{rule_id}"))
        if not selection:
            raise ValueError(f"请为受限操作“{item['name']}”选择归属。")
        if selection.startswith("page:"):
            page_id = selection.removeprefix("page:").strip()
            page = next(
                (item for item in plan["pages"] if item.get("pageId") == page_id),
                None,
            )
            if not isinstance(page, dict):
                raise ValueError("受限操作归属页面不存在，请刷新后重试。")
            normalized_rule_id = re.sub(r"[^a-z0-9]+", "_", rule_id.lower()).strip("_")
            action_id = f"authorized_{normalized_rule_id or 'action'}"
            page["actions"].append(
                {
                    "actionId": action_id,
                    "name": str(item["name"]),
                    "description": str(item["description"]),
                    "requiresConfirmation": False,
                    "behavior": {
                        "type": "business",
                        "expectedResult": f"已完成{item['name']}操作。",
                    },
                }
            )
        elif selection.startswith("action:"):
            selected_value = selection.removeprefix("action:").strip()
            page_id, separator, action_id = selected_value.partition(":")
            if not separator or not page_id or not action_id:
                raise ValueError("受限操作归属选择缺少 pageId/actionId，请刷新后重试。")
            selected_actions[rule_id] = (page_id, action_id)
        else:
            raise ValueError("受限操作归属选择无效，请刷新后重试。")

    # 新增 action 后重建服务端派生映射；重复项再以用户选中的 action 覆盖唯一目标。
    plan = create_product_plan(
        requirement_spec, agent_plan=plan,
        deleted_page_ids=deleted_page_ids,
    )
    operation_rules = plan["authorizationTargets"]["operationRules"]
    operation_rules.extend(
        {"ruleId": rule_id, "pageId": page_id, "actionId": action_id}
        for rule_id, (page_id, action_id) in selected_actions.items()
    )
    return plan


def _operation_coverage_update(
    state: ProjectState,
    candidate: dict[str, Any],
    coverage: list[dict[str, Any]],
) -> dict[str, Any]:
    """保存无法自动修复的候选，并以原生 AG-UI 澄清等待用户选择。"""

    markdown_path, json_path = write_generated_documents(
        state, [product_plan_draft_markdown_path(state)],
        write_product_plan_documents, state, candidate,
    )
    return {
        "phase": "product_planning",
        "status": "requires_user_input",
        "product_plan": candidate,
        "product_plan_path": markdown_path,
        "product_plan_json_path": json_path,
        "clarification": _operation_coverage_clarification(state["requirement_spec"], coverage),
        "timeline": ["product_planning"],
    }


def _inherit_page_change_status(
    product_plan: dict[str, Any],
    requirement_spec: dict[str, Any],
    requirement_spec_diff: dict[str, Any] | None,
) -> dict[str, Any]:
    """把需求侧的逐页 `_change_status` 同步到 ProductPlan 的页面上。

    需求文档与产品规划是同一份"页面清单"的两个视角：需求侧由 merger 标好
    新增/修改/删除/未变更，产品侧必须沿用同一结论，用户才能在产品规划里看到
    "这页本轮被删了"。不能各自判定 —— 两边口径分叉会直接误导用户。

    标记来源优先 `requirement_spec_diff`：`requirement_spec` 是剥离标记的干净版
    （写盘与校验用），带标记的展示版单独存在 diff 里（见 requirements 节点）。
    两者都没有标记时原样返回，不做任何改动。

    `_change_status` 只是展示标记，正式写盘前会被剥离（与需求侧一致）。
    """

    marked_source = (
        requirement_spec_diff
        if isinstance(requirement_spec_diff, dict) and requirement_spec_diff.get("pages")
        else requirement_spec
    )
    status_by_page = {
        str(page.get("pageId") or "").strip(): str(page.get(CHANGE_STATUS_FIELD) or "").strip()
        for page in (marked_source.get("pages") or [])
        if isinstance(page, dict)
    }
    if not any(status_by_page.values()):
        return product_plan
    pages = product_plan.get("pages")
    if not isinstance(pages, list):
        return product_plan
    synced: list[Any] = []
    for page in pages:
        if not isinstance(page, dict):
            synced.append(page)
            continue
        status = status_by_page.get(str(page.get("pageId") or "").strip())
        synced.append({**page, CHANGE_STATUS_FIELD: status} if status else page)
    return {**product_plan, "pages": synced}


def _without_page_change_status(product_plan: dict[str, Any]) -> dict[str, Any]:
    """落盘前的 ProductPlan 页面处理。

    **刻意保留 `_change_status`**：开发阶段的工作台目录要逐页标注"本轮新增 / 修改 /
    继承 / 删除"，它必须随正式产物一起落盘。字段只是展示用的变更类型，不改变任何
    产品语义；保留它比让开发阶段再去别处拼一份更不易出错。

    函数名保持原样，仅作为"落盘前最后一个加工点"沿用；实际不再剥离。
    """

    return product_plan


def _ordered_page_ids(artifact: dict[str, Any]) -> list[str]:
    """按顺序取产物（RequirementSpec 或 ProductPlan）的 pageId 列表。"""
    return [
        str(page.get("pageId") or "")
        for page in (artifact.get("pages") or [])
        if isinstance(page, dict)
    ]


def _pending_product_plan_update(
    state: ProjectState,
    plan: dict[str, Any],
    requirement_spec: dict[str, Any],
    *,
    generated: bool = False,
) -> dict[str, Any]:
    """保存自动修复后的新版本，并保持正式产物必须重新确认的门禁。

    必须同时回写 `requirement_spec`：调用方是按**传入的**这份 spec 校验并重建 plan 的，
    只回写 plan 会让 graph state 自相矛盾（plan 绑新 spec、spec 还是旧的）。一旦矛盾，
    下一轮确认的 existing 校验必然失败（sha256 与 pages 双双对不上）→ 再修一次 → 又弹
    确认卡，永远无法收敛。

    这里只回写 state，**不重写需求草稿文件** —— 草稿持有用户的最新编辑，用这份 spec
    覆盖它会直接毁掉用户的修改。
    generated 仅在调用模型修复后置为 True，用户选择后的确定性归并不算 AI 生成。
    """

    pending = {**plan, "confirmation_status": "pending_user_confirmation"}
    pending_requirement = {
        **requirement_spec,
        "confirmation_status": "pending_user_confirmation",
    }
    if generated:
        markdown_path, json_path = write_generated_documents(
            state, [product_plan_draft_markdown_path(state)],
            write_product_plan_documents, state, pending,
        )
    else:
        markdown_path, json_path = write_product_plan_documents(state, pending)
    return {
        "phase": "product_planning",
        "status": "requires_user_input",
        "requirement_spec": pending_requirement,
        "product_plan": pending,
        "product_plan_path": markdown_path,
        "product_plan_json_path": json_path,
        "clarification": _confirmation_payload(pending),
        "timeline": ["product_planning"],
    }


def _configuration_alignment_update(
    state: ProjectState,
    requirement_spec: dict[str, Any],
    product_plan: dict[str, Any],
    errors: list[str],
) -> dict[str, Any]:
    """将配置投影不一致留在联合确认阶段，禁止错误候选流入 TechnicalPlan。"""

    pending_requirement = {
        **requirement_spec,
        "confirmation_status": "pending_user_confirmation",
    }
    pending_product = {
        **product_plan,
        "confirmation_status": "pending_user_confirmation",
    }
    requirement_path = write_requirement_spec_draft_document(
        state,
        pending_requirement,
    )
    product_path, product_json_path = write_product_plan_documents(state, pending_product)
    return {
        "phase": "product_planning",
        "status": "requires_user_input",
        "requirement_spec": pending_requirement,
        "requirement_spec_path": requirement_path,
        "requirement_spec_json_path": str(requirement_spec_draft_json_path(state)),
        "product_plan": pending_product,
        "product_plan_path": product_path,
        "product_plan_json_path": product_json_path,
        "clarification": {
            **_confirmation_payload(pending_product),
            # 配置投影问题继续使用联合确认卡，复用已有编辑、修订和确认动作。
            # 确认时仍重新同步 Markdown 并检查配置，不能将诊断变成无可提交的特殊门。
            "errors": list(errors),
            "message": "本次修订的应用配置与需求/产品权限规则不一致："
            + "；".join(errors)
            + " 请修订两份草稿后再次联合确认。",
        },
        "timeline": ["product_planning"],
    }


def product_planning(state: ProjectState) -> dict[str, Any]:
    """复用联合确认节点，不在产品规划再次调用模型或单独写入文档。"""
    from app.graph.nodes.merged_prd import review_document

    return review_document(state)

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
    PRODUCT_PLAN_SCHEMA_VERSION,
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
        existing_plan=existing_plan,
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


def _runiu_enabled_for_state(state: ProjectState) -> bool:
    """读取当前 application.json 的孺牛能力开关，失败时按关闭处理。"""

    workspace = str(state.get("workspace") or "").strip()
    if not workspace:
        return False
    try:
        application = read_application_config(workspace)
    except Exception:
        return False
    runiu = application.get("runiu")
    return isinstance(runiu, dict) and runiu.get("enabled") is True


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
        existing_plan=candidate,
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
        requirement_spec, agent_plan=plan, existing_plan=plan,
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
    """生成、修订并联合确认 RequirementSpec 与 ProductPlan。"""

    requirement_spec = state.get("requirement_spec")
    if not isinstance(requirement_spec, dict):
        raise ValueError("产品规划必须读取已校验的 RequirementSpec 草稿。")
    runiu_enabled = _runiu_enabled_for_state(state)
    # 需求卡直接修订已经在同一 ChangeSet 原子修改并校验两份文档。
    # 此处只接回原联合确认门，不再调用整份生成器或按旧页面内容合并覆盖。
    revised_product = state.get("requirement_revision_product_candidate")
    if isinstance(revised_product, dict) and revised_product:
        # 删除墓碑只用于展示与开发清理，校验页面一一对应时必须沿需求 diff 排除它们。
        deleted_page_ids = _deleted_page_ids_from_diff(
            requirement_spec, state.get("requirement_spec_diff"),
        )
        errors = validate_product_plan(
            revised_product, requirement_spec, deleted_page_ids=deleted_page_ids,
        )
        if errors:
            raise ValueError("联合需求修订产品候选未通过校验：" + "；".join(errors[:12]))
        plan_view = _inherit_page_change_status(
            revised_product, requirement_spec, state.get("requirement_spec_diff"),
        )
        markdown_path = str(state.get("product_plan_path") or "")
        json_path = str(state.get("product_plan_json_path") or "")
        if not markdown_path or not json_path:
            raise ValueError("联合需求修订缺少已提交的两份草稿路径。")
        return {
            "phase": "product_planning", "status": "requires_user_input", "product_plan": plan_view,
            "product_plan_path": markdown_path, "product_plan_json_path": json_path,
            "requirement_revision_product_candidate": {}, "clarification": _confirmation_payload(plan_view),
            "timeline": ["product_planning"],
        }
    # 本轮删除的页面：需求侧把它们保留在 spec 里（供后续清理），但产品计划不应包含。
    # 后续所有校验 / 修复都必须带上这份集合，否则"模型正确删页"会被判成"页面缺失"。
    deleted_page_ids = _deleted_page_ids_from_diff(
        requirement_spec, state.get("requirement_spec_diff")
    )
    interaction = _application_planning_interaction(state)
    application_planning_scope = state.get("workflow_scope") == "application_planning"
    request = _product_planning_request(state, interaction)
    action = str(interaction.get("action") or "")
    # 阶段磁盘加载用空对象表示尚无产物；首次生成不能把它当作历史版本校验。
    existing = state.get("product_plan") or None
    # 修订游标由上游提交到 checkpoint；旧产品稿只作为本次生成基线，
    # 不可先修补或直接恢复旧确认卡而跳过最新需求的完整产品规划。
    revision_generation = (
        state.get("design_change_submission") is True
        and state.get("design_change_generation_target") == "product_planning"
        and bool(str(state.get("design_change_generation_request") or "").strip())
        and not interaction
    )
    clarification = state.get("clarification")
    if (
        isinstance(existing, dict)
        and action == "answer"
        and isinstance(clarification, dict)
        and clarification.get("mode") == "authorization_operation_action_resolution"
    ):
        coverage = authorization_operation_action_coverage(requirement_spec, existing)
        answers = interaction.get("answers") if isinstance(interaction.get("answers"), dict) else {}
        resolved = _resolve_operation_coverage(
            requirement_spec,
            existing,
            coverage,
            answers,
            deleted_page_ids=deleted_page_ids,
        )
        errors = validate_product_plan(
            resolved, requirement_spec, deleted_page_ids=deleted_page_ids,
        )
        if errors:
            raise ValueError("受限操作归属处理后 ProductPlan 仍未通过校验：" + "；".join(errors))
        return _pending_product_plan_update(state, resolved, requirement_spec)
    if isinstance(existing, dict):
        if (
            existing.get("schema_version") != PRODUCT_PLAN_SCHEMA_VERSION
            or "frontend_pages" in existing
        ):
            raise ValueError(
                f"当前流程只接受 {PRODUCT_PLAN_SCHEMA_VERSION}，不读取或迁移历史 ProductPlan。"
            )
        # 用户明确确认、且 plan 的页面集合已与 spec 对不上时，不要在这里提前返回。
        # 同一次 run 里 requirements 节点可能刚按用户编辑更新过 spec（增删页面），此时
        # plan 必然暂时对不上 —— 那是正常的中间态，不是需要用户再确认的问题。下面的
        # 确认分支会按新 spec 重建 pages 并一次走完；若在这里以"plan 需修复"为由提前返回，
        # 用户会白点一次确认、看到同一张卡片弹两次。
        # 只在**页面集合不一致**时才让路：plan 与 spec 页面一致、仅其他字段待修（如
        # navigation_targets 未同步）时仍走这里的确定性修复，不改变既有的修复语义。
        confirming = (
            action == "confirm" if application_planning_scope else _user_confirmed(request)
        )
        pages_drifted = _ordered_page_ids(existing) != _ordered_page_ids(requirement_spec)
        if not revision_generation and not (confirming and pages_drifted):
            existing_errors = validate_product_plan(
                existing, requirement_spec, deleted_page_ids=deleted_page_ids,
            )
            if existing_errors:
                logger.warning("existing_product_plan_validation_errors: %s", existing_errors)
                try:
                    repaired = _repair_existing_product_plan(
                        requirement_spec,
                        existing,
                        existing_errors,
                        deleted_page_ids=deleted_page_ids,
                        runiu_enabled=runiu_enabled,
                    )
                except ProductPlanOperationCoverageError as exc:
                    return _operation_coverage_update(state, exc.candidate, exc.coverage)
                return _pending_product_plan_update(state, repaired, requirement_spec, generated=True)
    if (
        isinstance(existing, dict)
        and existing.get("confirmation_status") == "pending_user_confirmation"
        and not _has_explicit_submission(state)
        and not revision_generation
    ):
        markdown_path, json_path = write_product_plan_documents(state, existing)
        return {
            "phase": "product_planning",
            "status": "requires_user_input",
            "product_plan": existing,
            "product_plan_path": markdown_path,
            "product_plan_json_path": json_path,
            "clarification": _confirmation_payload(existing),
            "timeline": ["product_planning"],
        }

    if isinstance(existing, dict) and (
        action == "confirm"
        if application_planning_scope
        else _user_confirmed(request)
    ):
        # 联合确认先在内存中准备两份最终候选；任何校验失败都不能写入单独正式产物。
        confirmed_requirement_spec, requirement_markdown = prepare_requirement_spec_confirmation(
            state,
            requirement_spec,
            datasource_type=datasource_type_from_artifact(requirement_spec, fallback="database"),
        )
        formal_baseline = formal_requirement_baseline(state)
        formal_page_ids = {
            str(page.get("pageId") or "").strip()
            for page in formal_baseline.get("pages") or []
            if isinstance(page, dict) and str(page.get("pageId") or "").strip()
        }
        # 只有正式基线中已有的页面才需要向下游传递删除清理记录。
        confirmed_deleted_page_ids = deleted_page_ids & formal_page_ids
        requirement_pages_pruned = (
            _ordered_page_ids(requirement_spec)
            != _ordered_page_ids(confirmed_requirement_spec)
        )
        edited_markdown = edited_product_plan_markdown(state, existing)
        synchronized = (
            sync_product_plan_from_markdown(
                existing,
                confirmed_requirement_spec,
                edited_markdown,
                runiu_enabled=runiu_enabled,
            )
            if edited_markdown is not None
            else (
                # 用户在需求文档里增删页面时，ProductPlan 的 pages 必须同步增删：否则
                # 联合确认会以"pages 与 RequirementSpec 不一致"为由反复打回，用户每点
                # 一次确认就多消耗一轮修复。create_product_plan 按 spec 重建 pages，并用
                # agent_plan 保留模型已写下的页面内容。只在页面集合真的不同时才重建，
                # 未变更时不重算，避免无谓改写已确认的计划内容。
                create_product_plan(
                    confirmed_requirement_spec,
                    agent_plan=existing,
                    existing_plan=existing,
                    deleted_page_ids=confirmed_deleted_page_ids,
                    runiu_enabled=runiu_enabled,
                )
                if _ordered_page_ids(existing)
                != _ordered_page_ids(confirmed_requirement_spec)
                else existing
            )
        )
        product_pages_before_pruning = _ordered_page_ids(synchronized)
        synchronized = prune_unbased_deleted_pages(synchronized, formal_baseline)
        product_pages_pruned = product_pages_before_pruning != _ordered_page_ids(synchronized)
        confirmed = {
            **synchronized,
            "confirmation_status": "confirmed",
            "requirement_spec_sha256": requirement_spec_sha256(confirmed_requirement_spec),
        }
        errors = validate_product_plan(
            confirmed, confirmed_requirement_spec, deleted_page_ids=confirmed_deleted_page_ids,
        )
        if errors:
            logger.warning("confirmed_product_plan_validation_errors: %s", errors)
            try:
                repaired = _repair_existing_product_plan(
                    confirmed_requirement_spec,
                    synchronized,
                    errors,
                    deleted_page_ids=confirmed_deleted_page_ids,
                    runiu_enabled=runiu_enabled,
                )
            except ProductPlanOperationCoverageError as exc:
                return _operation_coverage_update(state, exc.candidate, exc.coverage)
            return _pending_product_plan_update(state, repaired, confirmed_requirement_spec, generated=True)
        application_file = Path(str(state.get("workspace") or "")) / WORKSPACE_ARTIFACT_DIR / "application.json"
        if application_planning_scope and application_file.is_file():
            # 正式修订进入规划前已提交配置，所有规划预检只读取唯一事实源。
            try:
                effective_application_config = read_application_config(
                    str(state.get("workspace") or ""),
                )
            except ValueError as exc:
                # 配置损坏也属于联合确认前的阻断，保留原草稿和修改入口，不能抛出门外。
                return _configuration_alignment_update(
                    state, confirmed_requirement_spec, confirmed,
                    [f"应用配置校验未通过，请核对权限开关和初始管理员 subjectId：{exc}"],
                )
            projection_errors = validate_authorization_configuration_projection(
                effective_application_config,
                confirmed_requirement_spec,
                confirmed,
            )
            if not projection_errors:
                try:
                    # 联合确认时重新编译与阅读视图相同的资源，禁止界面预览绕过正式校验。
                    compile_authorization_resources(
                        confirmed_requirement_spec, confirmed, application_config=effective_application_config,
                    )
                except ValueError as exc:
                    projection_errors = [str(exc)]
            if projection_errors:
                return _configuration_alignment_update(
                    state,
                    confirmed_requirement_spec,
                    confirmed,
                    projection_errors,
                )
        # 两份正式文件与草稿在全部校验后才连续提交；写入中断时必须恢复完整状态。
        # 否则“需求已确认、产品未确认”会绕过联合确认门禁。
        artifact_paths = (
            confirmed_requirement_spec_markdown_path(state),
            confirmed_requirement_spec_json_path(state),
            confirmed_product_plan_markdown_path(state),
            confirmed_product_plan_json_path(state),
            requirement_spec_draft_markdown_path(state),
            requirement_spec_draft_json_path(state),
            product_plan_draft_markdown_path(state),
            product_plan_draft_json_path(state),
        )
        artifact_backup = tuple(path.read_bytes() if path.is_file() else None for path in artifact_paths)
        try:
            requirement_path = write_confirmed_requirement_spec_document(
                state,
                confirmed_requirement_spec,
                markdown=requirement_markdown,
            )
            markdown_path, json_path = write_confirmed_product_plan_documents(
                state,
                confirmed,
                markdown=(
                    None
                    if requirement_pages_pruned or product_pages_pruned
                    else edited_markdown
                ),
            )
            # 写入后立即回读两份 JSON，确保下游只能看到同一轮联合确认的绑定产物。
            persisted_spec = json.loads(confirmed_requirement_spec_json_path(state).read_text(encoding="utf-8"))
            persisted_plan = json.loads(confirmed_product_plan_json_path(state).read_text(encoding="utf-8"))
            if (
                persisted_spec.get("confirmation_status") != "confirmed"
                or persisted_plan.get("confirmation_status") != "confirmed"
                or persisted_plan.get("requirement_spec_sha256")
                != requirement_spec_sha256(persisted_spec)
            ):
                raise ValueError("联合确认产物回读校验失败。")
        except Exception:
            for path, original in zip(artifact_paths, artifact_backup, strict=True):
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(original)
            raise
        return {
            "phase": "product_planning",
            "status": "completed",
            "requirement_spec": confirmed_requirement_spec,
            "requirements_confirmed": True,
            "requirement_spec_path": requirement_path,
            "requirement_spec_json_path": str(confirmed_requirement_spec_json_path(state)),
            "edited_requirement_spec": {},
            "requirement_spec_feedback": "",
            "product_plan": confirmed,
            "product_plan_path": markdown_path,
            "product_plan_json_path": json_path,
            "clarification": _confirmed_payload(confirmed),
            "timeline": ["product_planning"],
        }

    feedback = (
        request
        if isinstance(existing, dict)
        and (
            action == "revise" or not interaction
            if application_planning_scope
            else bool(request)
        )
        else ""
    )
    try:
        plan = _generate_valid_product_plan(
            requirement_spec,
            existing_plan=existing if isinstance(existing, dict) else None,
            user_feedback=feedback,
            carried_pages=read_product_plan_carryover(str(state.get("workspace") or "")),
            # 删除标记只存在于 diff 版里：干净版 spec 已剥离 `_change_status`。
            deleted_page_ids=_deleted_page_ids_from_diff(
                requirement_spec, state.get("requirement_spec_diff")
            ),
            runiu_enabled=runiu_enabled,
        )
    except ProductPlanOperationCoverageError as exc:
        return _operation_coverage_update(state, exc.candidate, exc.coverage)
    # 还原上一轮的稳定 ID：模型重新生成整份计划时可能把 itemId 一起改名，
    # 那会让上一轮按旧 ID 产出的设计稿对不上、继承被拒（见 product_plan_carryover）。
    # 未变的页面已在 _normalized_pages 里整份沿用，这里只兜"需求确实变了"的残余情况。
    reconcile_product_plan_ids(plan, read_product_plan_carryover(str(state.get("workspace") or "")))
    # 页面变更状态沿用需求侧结论（新增/修改/删除/未变更），供产品规划文档分区展示。
    plan_view = _inherit_page_change_status(
        plan,
        requirement_spec,
        state.get("requirement_spec_diff"),
    )
    markdown_path, json_path = write_generated_documents(
        state, [product_plan_draft_markdown_path(state)],
        # 落盘的是干净版：`_change_status` 只是本轮展示视图，不是产物业务事实。
        write_product_plan_documents, state, _without_page_change_status(plan_view),
    )
    return {
        "phase": "product_planning",
        "status": "requires_user_input",
        "product_plan": plan_view,
        "product_plan_path": markdown_path,
        "product_plan_json_path": json_path,
        "clarification": _confirmation_payload(plan_view),
        "timeline": ["product_planning"],
    }

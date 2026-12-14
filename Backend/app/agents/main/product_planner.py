from __future__ import annotations

import json
import logging
from typing import Any, Callable

from langchain_core.messages import AIMessage, AIMessageChunk

from app.agents.messages import _coerce_content_text
from app.agents.model_factory import create_chat_model, thinking_disabled_kwargs
from app.config import Settings
from app.services.authorization_manifest import RESOURCE_KEY_MAX_LENGTH
from app.services.product_plan import create_product_plan, validate_product_plan_model_output
from app.utils.model_output import extract_json_object
from json_repair import repair_json

logger = logging.getLogger(__name__)


def _model_product_plan_view(
    plan: dict[str, Any],
    deleted_page_ids: set[str] | None = None,
) -> dict[str, Any]:
    """只把当前模型契约允许的产品语义字段提供给修订轮次。

    `deleted_page_ids` 的页面会从 `pages` 里剔除：修订轮次要求"保留既有页面"，
    若待删页仍出现在 Existing ProductPlan 里，模型会照它保留下来，与删除指令冲突。
    """

    view = {
        key: plan.get(key, [] if key == "external_integrations" else None)
        for key in (
            "app",
            "business_flows",
            "pages",
            "external_integrations",
            "product_acceptance_criteria",
        )
    }
    deleted = {str(item).strip() for item in (deleted_page_ids or set()) if str(item).strip()}
    pages = view.get("pages")
    if deleted and isinstance(pages, list):
        view["pages"] = [
            page
            for page in pages
            if not (
                isinstance(page, dict)
                and str(page.get("pageId") or "").strip() in deleted
            )
        ]
    return view


def _deleted_page_ids(
    requirement_spec: dict[str, Any],
    deleted_page_ids: set[str] | None = None,
) -> set[str]:
    """取本轮要求删除的页面 ID。

    优先用调用方显式传入的集合：产品规划拿到的是**剥离标记的干净版** spec
    （`_change_status` 写盘前就被剥掉了），只看 spec 上的标记永远是空集。
    兜底再读 spec 自身的标记，兼容直接带标记调用的情况。
    """

    if deleted_page_ids:
        return {str(item).strip() for item in deleted_page_ids if str(item).strip()}
    return {
        str(page.get("pageId") or "").strip()
        for page in (requirement_spec.get("pages") or [])
        if isinstance(page, dict)
        and str(page.get("_change_status") or "") == "deleted"
        and str(page.get("pageId") or "").strip()
    }


def _spec_without_deleted_pages(
    requirement_spec: dict[str, Any],
    deleted_page_ids: set[str] | None = None,
) -> dict[str, Any]:
    """给模型的 RequirementSpec 视图：剔除已删除页面，避免它"照着清单补回来"。

    删除意图已经通过 `deleted_page_instruction` 单独告知；这里再把页面清单也对齐，
    否则模型会看到一份"包含待删页面"的 spec，与指令自相矛盾。
    """

    deleted_pages = _deleted_page_ids(requirement_spec, deleted_page_ids)
    pages = requirement_spec.get("pages")
    if not deleted_pages or not isinstance(pages, list):
        return requirement_spec
    return {
        **requirement_spec,
        "pages": [
            page
            for page in pages
            if not (
                isinstance(page, dict)
                and str(page.get("pageId") or "").strip() in deleted_pages
            )
        ],
    }


def _product_plan_json_example(
    requirement_spec: dict[str, Any],
    deleted_page_ids: set[str] | None = None,
) -> str:
    """按 RequirementSpec 页面身份生成完整且可直接遵循的 JSON 响应结构示例。"""

    pages: list[dict[str, Any]] = []
    deleted_pages = _deleted_page_ids(requirement_spec, deleted_page_ids)
    for source in requirement_spec.get("pages", []):
        if not isinstance(source, dict):
            continue
        page_id = str(source.get("pageId") or source.get("id") or "page")
        # 已删除页面不进示例：示例是"照抄结构"，列出来等于让模型把它写回去。
        if page_id in deleted_pages:
            continue
        pages.append(
            {
                "pageId": page_id,
                "name": str(source.get("name") or "页面名称"),
                "path": str(source.get("path") or f"/{page_id}"),
                "module_id": str(source.get("module_id") or "core"),
                "description": str(source.get("description") or "页面说明"),
                "goal": "<填写该页面的产品目标>",
                "information_items": [
                    {
                        "itemId": f"{page_id}-primary-information",
                        "label": "<填写业务信息名称>",
                        "description": "<填写用户在该页面需要理解的业务信息>",
                    }
                ],
                "actions": [
                    {
                        "actionId": "primary_action",
                        "name": "<填写用户主动操作名称；纯展示页面删除此示例并返回空数组>",
                        "description": "<填写操作意图>",
                        "requiresConfirmation": False,
                        "behavior": {
                            "type": "business",
                            "expectedResult": "<填写可见或业务结果>",
                        },
                    }
                ],
                "navigation_targets": [],
                "acceptance_criteria": ["<填写页面级产品验收标准>"],
            }
        )
    app_info = requirement_spec.get("app_info")
    app_info = app_info if isinstance(app_info, dict) else {}
    example = {
        "app": {
            "name": str(app_info.get("name") or "未命名应用"),
            "summary": str(app_info.get("summary") or requirement_spec.get("summary") or ""),
        },
        "business_flows": requirement_spec.get("business_flows", []),
        "pages": pages,
        "external_integrations": [],
        "product_acceptance_criteria": ["<填写产品级验收标准>"],
    }
    return json.dumps(example, ensure_ascii=False, indent=2)


def _normalize_product_plan_root(agent_plan: Any) -> Any:
    """归一化模型常见的根字段结构错误，避免可确定的格式问题反复回喂模型重试。

    已知模型错误模式：把 app.name / app.summary 直接放到根级别（输出 name、summary
    而非嵌套 app 对象）。检测到根级别有 name/summary 且没有 app 时，把它们包进 app
    对象，让后续校验通过。其他未知字段不处理，仍由校验报错。
    """

    if not isinstance(agent_plan, dict):
        return agent_plan
    has_app = isinstance(agent_plan.get("app"), dict)
    has_root_name = "name" in agent_plan
    has_root_summary = "summary" in agent_plan
    if has_app or not (has_root_name or has_root_summary):
        return agent_plan
    app_obj = dict(agent_plan.get("app") or {})
    if has_root_name:
        app_obj["name"] = agent_plan.pop("name")
    if has_root_summary:
        app_obj["summary"] = agent_plan.pop("summary")
    agent_plan["app"] = app_obj
    logger.warning(
        "product_plan_root_normalized: 模型把 name/summary 放在根级别，已自动包进 app 对象。"
    )
    return agent_plan


def _authorization_operation_action_instruction(requirement_spec: dict[str, Any]) -> str:
    """把已确认的业务操作权限转换为模型必须覆盖的产品 action 约束。"""

    authorization = requirement_spec.get("authorization_requirements")
    authorization = authorization if isinstance(authorization, dict) else {}
    if not isinstance(authorization.get("restrictedOperations"), list):
        return ""
    operation_names = [
        str(item.get("name") or "").strip()
        for item in authorization.get("restrictedOperations", [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    if not operation_names:
        return ""
    names = "、".join(f"“{name}”" for name in operation_names)
    return (
        "权限操作覆盖约束：以下是已确认的业务受限操作："
        f"{names}。每一项必须在某个页面的 actions 中各出现且只出现一次，"
        "对应 action.name 必须与该名称完全相同；这些 action 仍是普通产品 action，"
        f"平台派生的 pageId_actionId 权限资源键最长 {RESOURCE_KEY_MAX_LENGTH} 个字符；"
        "请使用页面内简短且唯一的 actionId，省去重复的 pageId 前缀。"
        "不要输出任何权限、角色或 authorizationTargets 字段。\n"
    )


def _product_planning_prompt(
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any] | None = None,
    user_feedback: str = "",
    deleted_page_ids: set[str] | None = None,
    runiu_enabled: bool = False,
) -> str:
    """构造只负责产品语义、不包含技术实现的产品规划提示。"""

    revision_context = (
        "Treat the latest product feedback as an incremental patch to the existing ProductPlan, never "
        "as a replacement plan. Start from the complete existing plan, change only facts explicitly "
        "affected by the feedback or by the confirmed RequirementSpec, and preserve every unrelated "
        "page goal, information item, action, navigation target, state requirement, acceptance criterion, "
        "and app summary. RequirementSpec pageId and every actionId must use lower_snake_case; preserve stable pageId, itemId, actionId, and stepId values for unchanged "
        "product concepts. Return the complete merged ProductPlan, not a patch and not a plan describing "
        "only the latest feedback.\n"
        f"Existing ProductPlan:\n{json.dumps(_model_product_plan_view(existing_plan, deleted_page_ids), ensure_ascii=False)}\n\n"
        if existing_plan
        else "Create a new ProductPlan from the validated RequirementSpec draft in this same requirement-document stage.\n"
    )
    authorization_operation_instruction = _authorization_operation_action_instruction(
        requirement_spec
    )
    # 已删除页面：模型不让它出现在最终 ProductPlan 里，但**必须知道有这回事**，
    # 否则会按"页面消失"自由补一页回来。删除由平台在模型输出后确定性剔除，
    # 模型只需保证不把它写进输出。
    deleted_pages = _deleted_page_ids(requirement_spec, deleted_page_ids)
    deleted_page_instruction = (
        "The user explicitly asked to DELETE these pages in this iteration: "
        f"{', '.join(sorted(deleted_pages))}. "
        "They are marked `_change_status=\"deleted\"` in the RequirementSpec and must NOT appear "
        "in your output pages array, and nothing may navigate to them. Do not replace them with a "
        "page covering the same purpose.\n"
        if deleted_pages
        else ""
    )
    return (
        "You are the product-planning model for an app-generation workflow.\n"
        "This is a product-only boundary. Do not design APIs, schemas, database tables, technical "
        "architecture, data sources, persistence choices, code files, React components, or visual layout. "
        "Never ask the product reviewer to confirm data-source or storage decisions.\n"
        "Return one complete JSON object without markdown fences. The root object must contain exactly "
        "app, business_flows, pages, external_integrations, and product_acceptance_criteria. Never return frontend_pages "
        "or any other root field. Do not return assumptions or product "
        "risks. Product uncertainty must be resolved during requirements clarification, while technical "
        "risk belongs to later technical planning and execution.\n"
        "When the RequirementSpec contains authorization rules, still do not return authorizationTargets: "
        "it is an internal derived field that the server creates only after validating this raw JSON. "
        "Your response must omit it completely, together with every other authorization mapping or field.\n"
        "All page acceptance_criteria and product_acceptance_criteria must describe only observable "
        "product behavior for users of the generated application. Never include DevAgent Studio workflow "
        "stages, preview availability, code generation, build/compile/lint/typecheck status, automated "
        "or integration tests, quality gates, or conditions for entering user acceptance.\n"
        "The page set is immutable: pages must match RequirementSpec.pages one-to-one by pageId, name, "
        "path, module_id, and description. For each page add: goal, information_items, actions, "
        "navigation_targets, and acceptance_criteria.\n"
        "information_items MUST be JSON objects shaped exactly as "
        "{itemId, label, description}; never serialize objects as strings. itemId is stable within its page.\n"
        "An action is an explicit user-triggered intent that changes visible UI state, changes a result set, "
        "navigates, submits or mutates business information, downloads/exports, or opens an external target. "
        "Passive viewing, reading, browsing, scrolling, noticing content, or the mere presence of information "
        "is NOT an action; express it in information_items or acceptance_criteria instead. A display-only page "
        "may therefore have an empty actions list.\n"
        "Every real action must have stable actionId, name, description, requiresConfirmation boolean, and "
        "a product-readable behavior object. behavior.type is one of business, navigation, interface, external, "
        "or sequence; behavior.expectedResult states the visible/business outcome in product language. "
        "navigation also requires targetPageId; external requires externalTarget; sequence requires ordered "
        "steps shaped {stepId,type,expectedResult,targetPageId? or externalTarget?}, where step type cannot be "
        "sequence. Use interface for opening/closing dialogs, switching tabs, expanding regions, or other "
        "purely local presentation changes. Use business for querying, submitting, mutating, exporting, or "
        "other domain outcomes whose implementation is decided later. Actions must not contain endpoint ids, HTTP "
        "details, schemas, data sources, database operations, or implementation guesses.\n"
        "external_integrations records product-level external-system intent for later technical planning. "
        "When the user explicitly says a page action must call the Runiu system, add one item shaped "
        "{integrationId,system,pageId,actionId,purpose,required} with system=\"runiu\" and required=true. "
        "If the user explicitly says the action must not call Runiu, omit the item. If the user has not "
        "expressed a Runiu dependency, return an empty array. Do not guess this dependency. "
        "Do not put URL, HTTP method, request fields, response fields, schema, or client details here. "
        f"The application-level Runiu capability is {'enabled' if runiu_enabled else 'disabled'}; "
        "when it is disabled, external_integrations must be an empty array.\n"
        "Every actionId must be lower_snake_case: it may contain only lowercase English letters, digits, and "
        "single underscores, must start with a letter, and must never use camelCase, PascalCase, hyphens, spaces, "
        "or Chinese. For new actions, prefer short IDs unique within the page, such as export on order_list.\n"
        "navigation_targets may only reference pageIds declared in the same plan. Never return authorizationTargets, authorization, "
        "permissions, allowed_roles, role IDs, role assignments, resource keys, policy keys, or the fixed /roles "
        "system page. Every navigation behavior targetPageId must also appear "
        "in that page's navigation_targets, including a targetPageId equal to the current pageId. "
        "Do not generate state_requirements: page states (loading/empty/error/success/validation) "
        "are an implementation concern decided during UI design, not a product-plan field. "
        "If a page genuinely needs a product-level state requirement, express it in acceptance_criteria.\n"
        "Follow this complete JSON response structure exactly. Replace angle-bracket placeholders with "
        "product facts; do not add keys. For navigation/external/sequence behavior, replace the behavior "
        "object with the exact type-specific fields described above.\n"
        f"{authorization_operation_instruction}"
        f"{deleted_page_instruction}"
        f"Complete JSON response example:\n{_product_plan_json_example(requirement_spec, deleted_page_ids)}\n\n"
        f"{revision_context}"
        f"Latest product feedback:\n{user_feedback}\n\n"
        f"Validated RequirementSpec draft:\n{json.dumps(_spec_without_deleted_pages(requirement_spec, deleted_page_ids), ensure_ascii=False)}"
    )


def _invoke_product_planner(
    requirement_spec: dict[str, Any],
    *,
    existing_plan: dict[str, Any] | None = None,
    user_feedback: str = "",
    on_token: Callable[[str], None] | None = None,
    deleted_page_ids: set[str] | None = None,
    runiu_enabled: bool = False,
) -> str:
    """调用产品规划 ChatModel，并可选透传流式文本。"""

    model = create_chat_model(
        Settings.from_env(),
        extra_model_kwargs=thinking_disabled_kwargs(),
    )
    prompt = _product_planning_prompt(
        requirement_spec,
        existing_plan,
        user_feedback,
        deleted_page_ids,
        runiu_enabled,
    )
    if on_token is None:
        result = model.invoke(prompt)
        return _coerce_content_text(getattr(result, "content", "")) or ""

    accumulated = ""
    for chunk in model.stream(prompt):
        # 流式模型返回 AIMessageChunk；非流式边界情况返回完整 AIMessage，
        # 两者都要提取 content，否则非流式时 accumulated 永远为空。
        if not isinstance(chunk, (AIMessageChunk, AIMessage)):
            continue
        token = _coerce_content_text(chunk.content)
        if token:
            accumulated += token
            on_token(token)
    return accumulated


def plan_product_with_chat_model(
    requirement_spec: dict[str, Any],
    *,
    existing_plan: dict[str, Any] | None = None,
    user_feedback: str = "",
    on_token: Callable[[str], None] | None = None,
    carried_pages: dict[str, Any] | None = None,
    deleted_page_ids: set[str] | None = None,
    runiu_enabled: bool = False,
) -> dict[str, Any]:
    """生成经过确定性归一化的 ProductPlan。

    `carried_pages` 透传给 `create_product_plan`：上一轮未变的页面整份沿用，
    不让模型重写（见 `app/services/product_plan_carryover.py`）。
    """

    agent_note = _invoke_product_planner(
        requirement_spec,
        existing_plan=existing_plan,
        user_feedback=user_feedback,
        on_token=on_token,
        deleted_page_ids=deleted_page_ids,
        runiu_enabled=runiu_enabled,
    )
    agent_plan = extract_json_object(agent_note)
    if not isinstance(agent_plan, dict) or not agent_plan.get("pages"):
        # extract_json_object 回退到嵌套对象（如 app）或返回 None 时，模型输出可能
        # 被 max_tokens 截断。用 json_repair 尝试修复截断的根对象，恢复 business_flows/
        # pages/product_acceptance_criteria 等根级字段。json_repair 会自动补全缺失的
        # 括号和引号，对截断 JSON 做最大努力恢复。
        try:
            repaired = repair_json(
                agent_note,
                return_objects=True,
                ensure_ascii=False,
                skip_json_loads=True,
            )
        except Exception:
            repaired = None
        if isinstance(repaired, dict) and repaired.get("pages"):
            logger.warning(
                "product_plan_json_repair_applied: extract_json_object 回退到嵌套对象，"
                "已用 json_repair 修复截断的根对象。"
            )
            agent_plan = repaired
    agent_plan = _normalize_product_plan_root(agent_plan)
    format_errors = validate_product_plan_model_output(
        agent_plan, requirement_spec, deleted_page_ids=deleted_page_ids
    )
    if format_errors:
        raise ValueError("ProductPlan 模型 JSON 格式校验失败：" + "；".join(format_errors))
    plan = create_product_plan(
        requirement_spec,
        agent_plan=agent_plan,
        existing_plan=existing_plan,
        carried_pages=carried_pages,
        runiu_enabled=runiu_enabled,
        # 已删页面先排除，再由 _append_deleted_pages 统一以 deleted 标记追加，
        # 避免它们被 spec 页面集合"复活"并打断确认。
        deleted_page_ids=deleted_page_ids,
    )
    return _append_deleted_pages(
        plan, requirement_spec, existing_plan, deleted_page_ids
    )


def _append_deleted_pages(
    plan: dict[str, Any],
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any] | None,
    deleted_page_ids: set[str] | None,
) -> dict[str, Any]:
    """把本轮删除的页面以 `_change_status="deleted"` 追加到 ProductPlan 末尾。

    删除页**不交给模型生成**（模型只产出要保留的页面），但必须出现在 ProductPlan 里：
    UI 设计稿清单、页面绑定、构建范围都以 ProductPlan 为入口，只有留在这里，
    下游才能显示"已删除"并据此清理设计稿与页面代码。

    页面内容优先取上一轮 ProductPlan 的同名条目（保留原有页面名/路径，便于用户识别），
    取不到时退回 RequirementSpec 里的定义。
    """

    deleted = {str(item).strip() for item in (deleted_page_ids or set()) if str(item).strip()}
    if not deleted:
        return plan
    existing_by_id = {
        str(page.get("pageId") or "").strip(): page
        for page in (existing_plan or {}).get("pages") or []
        if isinstance(page, dict) and str(page.get("pageId") or "").strip()
    }
    spec_by_id = {
        str(page.get("pageId") or "").strip(): page
        for page in requirement_spec.get("pages") or []
        if isinstance(page, dict) and str(page.get("pageId") or "").strip()
    }
    pages = list(plan.get("pages") or [])
    present = {str(page.get("pageId") or "").strip() for page in pages if isinstance(page, dict)}
    # 按 RequirementSpec 的页面顺序插入，保证产品计划与需求文档的页面集合完全对齐；
    # 追加到末尾会让联合确认以"顺序不一致"为由反复打回。
    spec_order = [
        str(page.get("pageId") or "").strip()
        for page in requirement_spec.get("pages") or []
        if isinstance(page, dict) and str(page.get("pageId") or "").strip()
    ]
    deleted_pages: list[dict[str, Any]] = []
    for page_id in spec_order:
        if page_id not in deleted or page_id in present:
            continue
        source = existing_by_id.get(page_id) or spec_by_id.get(page_id) or {}
        deleted_pages.append(
            {
                "pageId": page_id,
                "name": str(source.get("name") or page_id),
                "path": str(source.get("path") or f"/page/{page_id}"),
                "module_id": str(source.get("module_id") or "core"),
                "description": str(source.get("description") or ""),
                "goal": str(source.get("goal") or ""),
                "information_items": source.get("information_items") or [],
                "actions": source.get("actions") or [],
                "navigation_targets": source.get("navigation_targets") or [],
                "acceptance_criteria": source.get("acceptance_criteria") or [],
                "_change_status": "deleted",
            }
        )
    if not deleted_pages:
        return {**plan, "pages": pages}
    # 按 RequirementSpec 顺序合并保留页与删除页，保证两边的页面序列完全一致。
    by_id = {
        str(page.get("pageId") or "").strip(): page
        for page in [*pages, *deleted_pages]
        if isinstance(page, dict)
    }
    ordered = [by_id[pid] for pid in spec_order if pid in by_id]
    # spec 之外的页面（正常情况下不存在）保持原顺序附在后面，避免静默丢页。
    ordered.extend(page for page in pages if page not in ordered)
    return {**plan, "pages": ordered}

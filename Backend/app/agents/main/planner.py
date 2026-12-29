from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
import logging
from typing import Any, Callable

from langchain_core.messages import AIMessage, AIMessageChunk

from app.agents.model_operations import model_operation, observe_model_operation, technical_plan_operation
from app.agents.main.technical_plan_language import repair_technical_plan_chinese_prose
from app.agents.main.technical_plan_feedback import technical_plan_feedback_prompt
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_line_repair import REPAIR_PREFIX
from app.agents.main.technical_plan_fragment_output import check_output_finish
from app.agents.main.technical_plan_editor import (
    TechnicalPlanCandidateError,
    edit_technical_plan_with_agent,
    has_editable_technical_plan_candidate,
)
from app.agents.messages import _coerce_content_text
from app.agents.model_factory import create_chat_model
from app.config import Settings
from app.services.frontend_page_tree import flatten_frontend_pages
from app.services.data_source_policy import DatasourceType
from app.services.project_plan import (
    apply_project_plan_feedback,
    create_project_plan,
    create_technical_plan,
)
from app.utils.model_output import (
    extract_json_object,
    extract_json_root_object_with_repair,
)


logger = logging.getLogger(__name__)

_TECHNICAL_PLAN_MODEL_ROOT_KEYS = (
    "architecture",
    "entities",
    "api_contracts",
    "pages",
)


BACKEND_TECH_STACK_REQUIREMENT = (
    "Backend technology stack is fixed and non-negotiable: "
    "development language Java8; framework Springboot; database MySQL8; cache Redis. "
    "ProjectPlan.architecture.backend and architecture.data must explicitly mention this stack, "
    "and api/data planning must not choose Node.js, Python, Go, PostgreSQL, SQLite, MongoDB, "
    "or any alternative backend/database/cache stack."
)
DATASOURCE_PENDING_REQUIREMENT = (
    "The application has no app-level data source type. Do NOT emit data_source on any entity and "
    "do NOT emit a data_sources section in ProjectPlan. Entities define business semantics only; "
    "physical sources and field mappings are confirmed per Endpoint in the API-design workspace. "
    "Do not require an independent entity-design stage. API contracts still bind entity_ids and keep "
    "schemas, operations, endpoint ids, methods and paths. Keep the default Java8 + Springboot + "
    "MySQL8 + Redis architecture boundary in ProjectPlan.architecture."
)

TECHNICAL_PLAN_LANGUAGE_REQUIREMENT = (
    "语言要求：所有面向用户的自然语言内容必须使用简体中文，包括 architecture.frontend/backend/data、"
    "实体描述、字段 label/description、接口分组 name、Endpoint name/summary、"
    "Schema description 及页面依赖 trigger。不得生成英文说明句子；已有基线中的英文说明也须改写为中文，"
    "保持原有业务含义和技术决策。JSON 键、稳定 ID、字段名、类型枚举、HTTP 方法、接口路径、"
    "Schema 引用和错误码保持技术标识符格式；React、Java8、Springboot、MySQL8、Redis 等技术名称可保留。"
    "返回前逐项检查上述说明字段，确保没有遗漏的英文句子。\n"
)

TECHNICAL_PLAN_FINAL_LANGUAGE_REQUIREMENT = (
    "\n最终输出语言复核（优先级高于前文示例及 Existing TechnicalPlan 中的写法）："
    "以下面向用户的字段都必须写成简体中文完整句子：architecture.frontend、architecture.backend、"
    "architecture.data；entities[].description、entities[].fields[].label 和 description；"
    "api_contracts[].name、api_contracts[].endpoints[].name 和 summary；每个 Schema 属性的 description；"
    "pages[].references.endpoint_dependencies[].trigger。不要保留这些字段中的英文句子。"
    "若旧计划或输入上下文在这些字段中包含英文，先忠实翻译成中文再返回；英文技术名词和代码标识符可保留。"
    "只改写上述自然语言值，不得改变 ID、字段名、类型、接口方法与路径、引用关系或业务语义。"
    "返回前逐字段复核，确保说明内容是中文。\n"
)

TECHNICAL_PLAN_CONTRACT_LANGUAGE_FINAL_REQUIREMENT = (
    "\n最终语言复核：你只返回 api_contracts，但其中接口分组 name、Endpoint name/summary 和 Schema 属性 description "
    "都是面向用户的自然语言，必须用简体中文书写。若旧计划或上文示例为英文，先翻译成中文再返回；"
    "保留 ID、字段名、类型、路径和引用关系。\n"
)


def _planning_prompt(
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any] | None = None,
    datasource_type: DatasourceType | None = None,
) -> str:
    """构造项目规划提示；实体保留业务定义，物理数据来源由 Endpoint 字段映射决定。"""

    datasource_requirement = (
        f"{DATASOURCE_PENDING_REQUIREMENT}\n{BACKEND_TECH_STACK_REQUIREMENT}"
    )
    revision_context = (
        "Update the existing ProjectPlan using planning_adjustment_request from the RequirementSpec. "
        "The latest user feedback overrides conflicting older plan content. Return the complete updated "
        "plan, including full page, data source, and API lists; omitted items are treated as removed.\n"
        f"Existing ProjectPlan:\n{json.dumps(existing_plan, ensure_ascii=False)}\n\n"
        if existing_plan
        else "Create a new complete ProjectPlan.\n"
    )
    return (
        "You are the technical-planning model for an app-generation workflow.\n"
        "This is a planning-only boundary. Do not call tools, do not call subagents, "
        "do not delegate tasks, and do not generate or modify code.\n"
        "Create a developer-facing TechnicalPlan from the confirmed RequirementSpec. When the input "
        "contains confirmed_product_plan and confirmed_ui_design_manifest, they are immutable upstream "
        "product decisions. Do not redesign layouts, components, page goals, product actions, or visual "
        "states. Design only architecture, API contracts, schemas, data sources, permissions, and the "
        "technical references needed to implement the confirmed UI.\n"
        f"{TECHNICAL_PLAN_LANGUAGE_REQUIREMENT}\n"
        f"{datasource_requirement}\n"
        "Never assign, infer, or persist a data source type on entities or as a top-level "
        "data_sources section; entities stay source-free. Physical bindings belong to Endpoint API design.\n"
        "If RequirementSpec.app_info.route_root_path is present and non-empty, treat it as the fixed page root route prefix. "
        "All emitted page paths and all non-empty menu unique_path values must stay under that root prefix.\n"
        "If RequirementSpec.app_info.menu_enabled is true, the application uses menus. In that case, no business page may use the bare root route "
        "or the bare route_root_path as its final page path. Even the home/dashboard page must use an extra leaf segment such as '/home', "
        "'/dashboard', or another concrete business segment under the nearest menu route or under route_root_path.\n"
        "If RequirementSpec.app_info.menu_enabled is false or absent, pages may follow the existing non-menu routing pattern.\n"
        "Route generation is strict. Always emit final absolute routes that start with '/'. "
        "Do not emit relative route fragments such as 'role', 'management/role', or './role'. "
        "Do not emit placeholder routes such as '/menu', '/group', '/temp', or '/page' unless they are real business routes.\n"
        "Menu/page routing rules:\n"
        "A. If route_root_path is '/root' and a menu has a non-empty route for management, emit that menu unique_path as '/root/management'.\n"
        "B. If a page belongs under that routed menu, emit the page path as its final full child route, for example '/root/management/role' or '/root/management/resource'. A page path must not equal an ancestor menu unique_path.\n"
        "C. If a menu is only a visual grouping node and should not own a route, emit unique_path as an empty string ''. In that case child pages must stay directly under the nearest non-empty ancestor route, for example '/root/role'.\n"
        "D. Never duplicate prefixes. If route_root_path is '/root', do not emit '/root/root/management' or '/root/root/role'.\n"
        "E. Child page paths must represent the final user-facing route, not just the leaf segment.\n"
        "F. If menu_enabled is true, the home/dashboard page path cannot be '/root' or '/'. It must be something like '/root/home' or '/root/dashboard'.\n"
        "G. Dynamic/detail pages with route parameters such as ':id' are hidden routable pages and must not by themselves cause a parent menu to be created. If a module has only one visible menu page plus dynamic/detail pages, keep the visible page as the menu leaf instead of wrapping it in a parent menu.\n"
        "H. If clicking a menu should render a page directly, model that clickable item as a page leaf. Do not create a separate menu node with the same route as that page.\n"
        "Route examples to follow strictly:\n"
        "- Valid: route_root_path='/root', menu unique_path='/root/management', page path='/root/management/role'.\n"
        "- Valid: route_root_path='/root', menu unique_path='', page path='/root/role'. The empty-route menu is only a grouping node and does not add '/management' or any other segment.\n"
        "- Valid: route_root_path='/root', one visible page path='/root/management' plus hidden detail page path='/root/management/:id' can appear as page leaves without a parent menu.\n"
        "- Valid: menu_enabled=true, route_root_path='/root', home page path='/root/home'.\n"
        "- Invalid: route_root_path='/root', menu unique_path='/management'. The root prefix is missing.\n"
        "- Invalid: route_root_path='/root', menu unique_path='/root/management', page path='role', 'management/role', or '/root/role' for a page that belongs under that routed menu.\n"
        "- Invalid: route_root_path='/root', menu unique_path='/root/management' with a direct child page path='/root/management'. Use unique_path='' or make the page path a child route like '/root/management/list'.\n"
        "- Invalid: route_root_path='/root', menu unique_path='', page path='/root/management/role' when 'management' is only the menu name and the menu itself has no route.\n"
        "- Invalid: menu_enabled=true, route_root_path='/root', home page path='/root'.\n"
        "- Invalid: menu_enabled=true, home page path='/'.\n"
        "- Invalid: route_root_path='/root', menu unique_path='/root/root/management', page path='/root/root/management/role', or placeholder menu routes like '/menu'.\n"
        "If you are unsure, prefer fewer menu route levels and emit the page's final absolute path directly, but never omit the required root prefix and never emit relative fragments.\n"
        "Return only one JSON object, without markdown fences or commentary.\n"
        "The JSON object must include these top-level keys:\n"
        "- requirements_overview: app goal, roles, modules, flows, acceptance focus\n"
        "- project_acceptance_criteria: user-visible product outcomes for the generated application only; "
        "never include DevAgent Studio workflow stages, preview availability, code generation, build/compile/"
        "lint/typecheck status, automated or integration tests, quality gates, or conditions for entering "
        "user acceptance\n"
        "- architecture: frontend, backend, data, testing\n"
        "- api_contracts: the only source of business field definitions. Every item must use exactly "
        "{id, entity_ids, resource, base_path, authentication, schemas, endpoints}. id and "
        "entity_ids are required; entity_ids is a non-empty array of RequirementSpec entity ids "
        "and is the only contract binding (one contract may involve multiple entities, for "
        "example an order contract references the order, customer and product entities). Never "
        "emit data_source_id: contracts bind entities only; later stages resolve each entity's "
        "confirmed EntityDesign when data-source context is required. Always use the key id, never "
        "contract_id or contractId. Each contract "
        "contains compact JSON-Schema-like schemas and endpoints. Endpoints contain stable id, method, path, summary, "
        "parameters [{name, in, required, schema}], request_schema_ref, response_schema_ref, "
        "error_codes, and authentication. CRITICAL schema placement rule: every schema referenced by "
        "an endpoint's request_schema_ref or response_schema_ref MUST be defined inside the SAME "
        "contract's own schemas object, keyed by its bare schema name. NEVER reference a schema that "
        "lives in a different contract. If several endpoints across contracts need the same response "
        "shape (e.g. a shared statistics or summary payload), define a separate copy of that schema "
        "inside EACH contract that uses it, named to match its owner resource (for example a "
        "duty-records statistics response belongs to the duty-records contract, not the personnel "
        "contract). Do not reuse one contract's schemas from another contract.\n"
        "Canonical api_contracts example. Follow this exact shape and reference style; adapt names and fields "
        "to the RequirementSpec:\n"
        "{\n"
        '  "id": "inventory_api",\n'
        '  "entity_ids": ["Inventory"],\n'
        '  "resource": "InventoryItem",\n'
        '  "base_path": "/api/inventory",\n'
        '  "authentication": {"required": true},\n'
        '  "schemas": {\n'
        '    "InventoryItem": {\n'
        '      "type": "object",\n'
        '      "properties": {"id": {"type": "string"}, "name": {"type": "string"}},\n'
        '      "required": ["id", "name"]\n'
        "    },\n"
        '    "InventoryListResponse": {\n'
        '      "type": "object",\n'
        '      "properties": {"items": {"type": "array", "items": {"$ref": "InventoryItem"}}, "total": {"type": "integer"}},\n'
        '      "required": ["items", "total"]\n'
        "    }\n"
        "  },\n"
        '  "endpoints": [\n'
        '    {"id": "inventory.list", "method": "GET", "path": "/api/inventory", "summary": "查询库存列表", '
        '"parameters": [], "request_schema_ref": null, "response_schema_ref": "InventoryListResponse", '
        '"error_codes": [], "authentication": {"required": true}}\n'
        "  ]\n"
        "}\n"
        "Schema reference format rule: inside ProjectPlan api_contracts, schema names are bare strings. "
        "Use \"$ref\": \"InventoryItem\", request_schema_ref: \"InventoryItem\", and "
        "response_schema_ref: \"InventoryListResponse\". Do NOT use #/definitions/..., "
        "#/components/schemas/..., components, definitions, schema_definitions, or OpenAPI document wrappers.\n"
        "- frontend_pages: menu tree plus page leaves. CRITICAL: the page leaf set (every pageId) MUST come from "
        "RequirementSpec.pages and match them one-to-one. You may NOT invent, merge, rename, or omit any page. "
        "Your only job is to wrap them with a menu tree and attach references {permissions, endpoint_dependencies, "
        "navigation_targets, action_implementations}. Never change an existing pageId, name, module_id, or path. "
        "A menu node uses exactly {name, unique_path, children}. "
        "Each child may be another menu node or a page leaf. Every page leaf must still include unique non-empty "
        "pageId, unique path, module_id, description, and references {permissions, endpoint_dependencies "
        "[{endpoint_id, usage, trigger, required_for_initial_load}], navigation_targets "
        "[{targetPageId, trigger}], action_implementations}. Menu nodes must never contain pageId/path/module_id/description/references. "
        "ProductPlan already owns whether an action is business, navigation, interface, external, or sequence; "
        "UiManifest already owns control mappings and local UI effects. Do not classify or restate those decisions. "
        "action_implementations contains ONLY technical endpoint choices needed by product behavior.type=business. "
        "Decide from the confirmed requirements whether each business action or step needs an API; frontend-only "
        "behavior may omit the binding, and action_implementations may be empty. For a direct action needing an API "
        "use {actionId, endpointId}. For a sequence use {actionId, stepBindings:[{stepId,endpointId}]}, including "
        "only business steps that need an API. Do not create an API merely to bind an action. "
        "Do not emit action_implementations for navigation, interface, or external actions/steps. Never emit "
        "bindingType, targetPageId, localEffect, externalTarget, UI behavior, button behavior, or visual feedback "
        "inside TechnicalPlan. Every selected endpointId must also appear in that page's endpoint_dependencies. "
        "If a menu node owns a real route, its unique_path must be the final absolute route, not a relative segment. "
        "If a menu unique_path is non-empty, every descendant page path must extend from that menu path with at least one child segment; it must not equal the menu unique_path. "
        "If the application has a root route prefix, every non-empty menu unique_path and every page path must extend from that root prefix. "
        "If a menu unique_path is empty, treat that menu as a pure grouping node and let child pages remain directly under the nearest non-empty ancestor route. "
        "Dynamic/detail pages with path parameters are hidden routable pages and do not count as visible menu leaves when deciding whether a parent menu is needed. "
        "Do not emit duplicate root permissions, endpoint_dependencies, navigation_targets, action_implementations, data_dependencies, "
        "or states fields\n"
        "- entities: omit this field. Entities belong to the technical planning stage; do not "
        "generate or copy entities in the ProjectPlan. Do not emit a top-level data_sources field.\n"
        "- permission_model: roles, page access, operation permissions\n"
        "- engineering_design: developer-only decisions using exactly these arrays: module_boundaries and "
        "data_models. Use concrete technical objects or concise engineering statements to name module ownership "
        "and model entities, relations, fields, constraints, and indexes. Do not put product behavior, UI layout, "
        "navigation, dialogs, tabs, button semantics, or stakeholder-facing acceptance prose here.\n"
        "- risks: planning risks and items to refine later\n\n"
        "API contracts are the canonical backend/frontend boundary. The first generated ProjectPlan must "
        "derive each contract from pages, "
        "page operations, feature modules, business flows and acceptance criteria. Do not emit generic "
        "full CRUD for every data source; include only operations required by the business plan.\n"
        "already satisfy the following non-negotiable dependency contract:\n"
        "0. If api_contracts is non-empty, every contract must bind to pages and feature modules.\n"
        "1. Every page leaf inside frontend_pages has a non-empty and globally unique pageId.\n"
        "2. Every page leaf inside frontend_pages has a non-empty and globally unique path.\n"
        "2.1 Every non-empty menu node unique_path is globally unique among menu nodes.\n"
        "2.1.1 Every non-empty menu unique_path is an absolute final route string beginning with '/'.\n"
        "2.2 If a menu unique_path is non-empty, every descendant page path must start with menu unique_path + '/' and must not equal that menu unique_path.\n"
        "2.3 If route_root_path is present, every non-empty menu unique_path and every page path must equal route_root_path or start with route_root_path + '/'.\n"
        "2.4 If a menu unique_path is empty, descendant page paths must start from the nearest non-empty ancestor route or directly from route_root_path.\n"
        "2.5 If menu_enabled is true, no page path may equal '/' or route_root_path itself; every page path must contain at least one business leaf segment beyond the nearest menu route or route_root_path.\n"
        "3. Every data-backed page declares endpoint_dependencies using only endpoint_id values declared in "
        "api_contracts. Do not leave API selection to a later stage.\n"
        "3.1 Every ProductPlan business action and every business step inside a sequence has exactly one "
        "endpoint implementation. ProductPlan navigation/external decisions and UiManifest interface effects "
        "must not be repeated in TechnicalPlan.\n"
        "4. Every navigation_targets[].targetPageId names another declared frontend pageId.\n"
        "5. Do not emit data_dependencies as an independent source of truth; the backend derives it from "
        "endpoint_dependencies through API contracts.\n"
        "6. Every endpoint request_schema_ref and response_schema_ref resolves to a schema defined in "
        "the SAME contract that owns the endpoint. Cross-contract schema references are forbidden; "
        "duplicate the schema into each contract that needs it instead.\n"
        "Before returning, perform this dependency audit yourself and correct the plan in the same response. "
        "The deterministic PageImplementationContract compiler will copy permissions, endpoint_dependencies, "
        "navigation_targets, confirmed product actions, and UI manifest references verbatim. There is no later "
        "page-detail design stage.\n"
        "Pages may only reference contract endpoints and valid targetPageId values, and must not define "
        "additional fields. Define reusable "
        "project-level endpoints here rather than inventing them per page. Keep ids stable and reuse "
        "ids from RequirementSpec whenever possible. Before returning, internally audit whether the "
        "plan contains the information needed to derive API contracts, page inventory, entity "
        "bindings, dependencies, roles, flows, and acceptance criteria. Resolve ordinary omissions "
        "with explicit assumptions and risks in this one plan; do not return questions or defer them "
        "to later confirmation rounds.\n"
        f"{revision_context}RequirementSpec:\n"
        f"{json.dumps(requirement_spec, ensure_ascii=False)}\n"
        f"{TECHNICAL_PLAN_FINAL_LANGUAGE_REQUIREMENT}"
    )


def _invoke_live_chat_model(
    requirement_spec: dict[str, Any],
    *,
    existing_plan: dict[str, Any] | None = None,
    datasource_type: DatasourceType | None = None,
    settings: Settings | None = None,
    on_token: Callable[[str], None] | None = None,
    generation_fragments: dict[str, Any] | None = None,
) -> str:
    """首版技术规划优先整份生成，明确截断后再分段，其他规划仍透传数据源实现边界。

    只有分段流程的后端联合目录开启思考，整份生成将输出预算留给 Markdown 正文。
    """

    active_settings = settings or Settings.from_env()
    if isinstance(requirement_spec.get("confirmed_product_plan"), dict):
        def invoke_fragment(prompt: str) -> str:
            """沿用模型回调与取消协议，仅在后端联合目录请求中开启思考。"""

            return _invoke_prompt_with_chat_model(
                prompt,
                settings=active_settings,
                on_token=None if prompt.startswith((REPAIR_PREFIX, "生成阶段：catalog_joint_repair")) else on_token,
                thinking_enabled=prompt.startswith("生成阶段：catalog_registry（"),
            )

        sections = generate_technical_plan_sections(
            requirement_spec, invoke=invoke_fragment, fragments=generation_fragments,
            max_output_tokens=active_settings.default_max_tokens,
        )
        return json.dumps(sections, ensure_ascii=False)
    return _invoke_prompt_with_chat_model(
        _planning_prompt(requirement_spec, existing_plan, datasource_type),
        settings=active_settings,
        on_token=on_token,
    )


def _invoke_prompt_with_chat_model(
    prompt: str,
    *,
    settings: Settings,
    on_token: Callable[[str], None] | None = None,
    thinking_enabled: bool = False,
) -> str:
    """调用无工具聊天模型执行给定规划提示，并按需转发流式文本。"""

    thinking: dict[str, str | int] = {"type": "enabled" if thinking_enabled else "disabled"}
    if thinking_enabled and settings.model_transport == "direct" and settings.model_provider == "anthropic":
        # 原生 Anthropic 要求思考预算低于总输出上限。
        thinking["budget_tokens"] = 1024
        settings = replace(
            settings,
            default_max_tokens=max(settings.default_max_tokens, 2048),
        )
    model = create_chat_model(settings, extra_model_kwargs={"thinking": thinking})
    if on_token is None:
        # 未订阅公开输出时沿用完整调用；有订阅时逐片段提取正文并过滤思考内容。
        result = model.invoke(prompt)
        check_output_finish(result)
        text = _coerce_content_text(getattr(result, "content", ""))
        return text

    accumulated_text = ""
    for chunk in model.stream(prompt):
        check_output_finish(chunk)
        # 流式模型返回 AIMessageChunk；非流式边界情况返回完整 AIMessage，
        # 两者都要提取 content，否则非流式时 accumulated_text 永远为空。
        if isinstance(chunk, (AIMessageChunk, AIMessage)):
            token = _coerce_content_text(chunk.content)
            if token:
                accumulated_text += token
                on_token(token)
    return accumulated_text


def _technical_action_binding_repair_prompt(
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any],
    binding_issues: list[dict[str, Any]],
) -> str:
    """仅投射受影响产品动作、现有 Endpoint 目录和页面绑定，构造选择型修复提示词。"""

    product_plan = (
        requirement_spec.get("confirmed_product_plan")
        if isinstance(requirement_spec.get("confirmed_product_plan"), dict)
        else {}
    )
    targets = {
        (
            str(issue.get("pageId") or "").strip(),
            str(issue.get("actionId") or "").strip(),
        )
        for issue in binding_issues
    }
    affected_actions = [
        {"pageId": page_id, "action": deepcopy(action)}
        for page in product_plan.get("pages", [])
        if isinstance(page, dict)
        for page_id in [str(page.get("pageId") or "").strip()]
        for action in page.get("actions", [])
        if isinstance(action, dict)
        and (page_id, str(action.get("actionId") or "").strip()) in targets
    ]
    endpoint_catalog = [
        {
            "contractId": str(contract.get("id") or "").strip(),
            "entityIds": [
                str(entity_id).strip()
                for entity_id in contract.get("entity_ids", [])
                if str(entity_id).strip()
            ],
            "endpoints": [
                {
                    key: endpoint.get(key)
                    for key in ("id", "name", "method", "path", "summary")
                    if endpoint.get(key) is not None
                }
                for endpoint in contract.get("endpoints", [])
                if isinstance(endpoint, dict) and str(endpoint.get("id") or "").strip()
            ],
        }
        for contract in existing_plan.get("api_contracts", [])
        if isinstance(contract, dict) and str(contract.get("id") or "").strip()
    ]
    affected_page_ids = {page_id for page_id, _ in targets}
    current_bindings = [
        {
            "pageId": page.get("pageId"),
            "action_implementations": deepcopy(
                (
                    page.get("references")
                    if isinstance(page.get("references"), dict)
                    else {}
                ).get("action_implementations", [])
            ),
        }
        for page in existing_plan.get("pages", [])
        if isinstance(page, dict)
        and str(page.get("pageId") or "").strip() in affected_page_ids
    ]
    return (
        "You repair only missing TechnicalPlan business Action-to-Endpoint selections. First determine whether every "
        "issue can be correctly implemented using only the existing Endpoint catalog. Return exactly one JSON "
        "object. If every issue has a semantically suitable existing Endpoint, return exactly "
        "{\"status\": \"resolved\", \"bindings\": [...]}. If any "
        "issue requires an Endpoint that does not currently exist, do not guess, substitute, approximate, or reuse "
        "an unrelated Endpoint. Return exactly {\"status\": \"requires_full_repair\", \"reason\": "
        "\"no_suitable_endpoint\", \"bindings\": []}. An Endpoint being syntactically available does not make it "
        "suitable: its method, path, summary, and business meaning must implement the confirmed ProductPlan action "
        "semantics. Do not return architecture, entities, api_contracts, pages, ProductPlan, UI information, "
        "authorization, markdown, or commentary. Choose only endpointId values that already exist in the supplied "
        "Endpoint catalog; never create or rename an Endpoint. ProductPlan already decides whether an action or step "
        "is business, so do not reclassify behavior. For a resolved direct business action, return exactly {pageId, "
        "actionId, endpointId}. For a resolved sequence, return exactly {pageId, actionId, stepBindings:[{stepId, "
        "endpointId}]} and cover every and only requiredStepIds. A resolved result must contain one binding for every "
        "issue and no unrelated binding. The backend will close endpoint_dependencies deterministically.\n\n"
        f"Structured binding issues:\n{json.dumps(binding_issues, ensure_ascii=False)}\n\n"
        f"Affected confirmed ProductPlan actions:\n{json.dumps(affected_actions, ensure_ascii=False)}\n\n"
        f"Existing Endpoint catalog:\n{json.dumps(endpoint_catalog, ensure_ascii=False)}\n\n"
        f"Current bindings on affected pages:\n{json.dumps(current_bindings, ensure_ascii=False)}\n"
        f"{technical_plan_feedback_prompt(requirement_spec)}"
    )


def repair_technical_plan_action_bindings_with_chat_model(
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any],
    binding_issues: list[dict[str, Any]],
    *,
    on_token: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """让模型只返回已有 Endpoint 的业务 Action Binding Patch。"""

    settings = Settings.from_env()
    response_text = _invoke_prompt_with_chat_model(
        _technical_action_binding_repair_prompt(
            requirement_spec,
            existing_plan,
            binding_issues,
        ),
        settings=settings,
        on_token=on_token,
    )
    parsed = extract_json_object(response_text)
    if not isinstance(parsed, dict):
        raise ValueError("Action Binding 修复模型未返回有效 JSON object。")
    return parsed


def _technical_contract_ids_for_errors(
    existing_plan: dict[str, Any],
    validation_errors: list[str],
) -> list[str]:
    """依据 Contract、Endpoint 和 Schema 标识定位需要修复的 API Contract。"""

    error_text = "\n".join(str(error) for error in validation_errors)
    target_ids: list[str] = []
    for contract in existing_plan.get("api_contracts", []):
        if not isinstance(contract, dict):
            continue
        contract_id = str(contract.get("id") or "").strip()
        if not contract_id:
            continue
        endpoint_ids = [
            str(endpoint.get("id") or "").strip()
            for endpoint in contract.get("endpoints", [])
            if isinstance(endpoint, dict)
        ]
        markers = [contract_id, *[value for value in endpoint_ids if value]]
        if any(marker in error_text for marker in markers):
            target_ids.append(contract_id)
    return target_ids


def technical_plan_contract_repair_applicable(
    existing_plan: dict[str, Any],
    validation_errors: list[str],
    contract_validation_errors: list[str],
) -> bool:
    """仅在全部错误均来自 Contract 定义校验时允许定向修复。"""

    contract_error_set = {
        str(error).strip()
        for error in contract_validation_errors
        if str(error).strip()
    }
    return (
        bool(validation_errors)
        and all(str(error).strip() in contract_error_set for error in validation_errors)
        and bool(_technical_contract_ids_for_errors(existing_plan, validation_errors))
    )


def _technical_page_endpoint_ids(page: dict[str, Any]) -> set[str]:
    """汇总页面依赖和业务动作实现中的 Endpoint，供 Contract 修复定位关联动作。"""

    references = page.get("references") if isinstance(page.get("references"), dict) else {}
    endpoint_ids = {
        str(dependency.get("endpoint_id") or "")
        for dependency in references.get("endpoint_dependencies", [])
        if isinstance(dependency, dict) and str(dependency.get("endpoint_id") or "").strip()
    }
    for implementation in references.get("action_implementations", []):
        if not isinstance(implementation, dict):
            continue
        endpoint_id = str(implementation.get("endpointId") or "").strip()
        if endpoint_id:
            endpoint_ids.add(endpoint_id)
        endpoint_ids.update(
            str(binding.get("endpointId") or "").strip()
            for binding in implementation.get("stepBindings", [])
            if isinstance(binding, dict) and str(binding.get("endpointId") or "").strip()
        )
    return endpoint_ids


def _technical_contract_repair_prompt(
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any],
    validation_errors: list[str],
    contract_ids: list[str],
) -> str:
    """只投射失败 Contract 及其关联实体、页面动作，构造定向修复提示词。"""

    target_id_set = set(contract_ids)
    target_contracts = [
        contract
        for contract in existing_plan.get("api_contracts", [])
        if isinstance(contract, dict) and contract.get("id") in target_id_set
    ]
    bound_entity_ids = {
        str(entity_id)
        for contract in target_contracts
        for entity_id in contract.get("entity_ids", [])
        if str(entity_id).strip()
    }
    entity_context = [
        entity
        for entity in existing_plan.get("entities", [])
        if isinstance(entity, dict) and str(entity.get("id") or "") in bound_entity_ids
    ]
    target_endpoint_ids = {
        str(endpoint.get("id") or "")
        for contract in target_contracts
        for endpoint in contract.get("endpoints", [])
        if isinstance(endpoint, dict) and str(endpoint.get("id") or "").strip()
    }
    related_page_ids = {
        str(page.get("pageId") or "")
        for page in existing_plan.get("pages", [])
        if isinstance(page, dict)
        and bool(_technical_page_endpoint_ids(page) & target_endpoint_ids)
    }
    product_plan = requirement_spec.get("confirmed_product_plan")
    product_actions = [
        {"pageId": page.get("pageId"), "actions": page.get("actions", [])}
        for page in (product_plan or {}).get("pages", [])
        if isinstance(page, dict) and str(page.get("pageId") or "") in related_page_ids
    ]
    return (
        "You repair API Contracts inside an existing TechnicalPlan. Return exactly one JSON object with the sole "
        "top-level key api_contracts. Return complete replacement objects for exactly the requested contract ids; "
        "do not return architecture, entities, pages, markdown, or commentary. Preserve stable contract ids, endpoint "
        "ids, paths, Chinese names, and unrelated valid semantics. Every Contract and Endpoint must contain a non-empty "
        "name with at least one Chinese character; Endpoint summary remains its detailed description. Resolve every "
        "schema reference inside the same contract. Decide "
        "whether a request body exists from operation semantics, not HTTP method: bodyless commands may use null "
        "request_schema_ref; operations that consume body fields must define and reference a real request schema. "
        "Never add an empty request schema only to silence validation.\n\n"
        f"{TECHNICAL_PLAN_LANGUAGE_REQUIREMENT}\n"
        f"Requested contract ids:\n{json.dumps(contract_ids, ensure_ascii=False)}\n\n"
        f"Validation errors:\n{json.dumps(validation_errors[:12], ensure_ascii=False)}\n\n"
        f"Contracts to repair:\n{json.dumps(target_contracts, ensure_ascii=False)}\n\n"
        f"Bound entities:\n{json.dumps(entity_context, ensure_ascii=False)}\n\n"
        f"Related confirmed product actions:\n{json.dumps(product_actions, ensure_ascii=False)}\n"
        f"{technical_plan_feedback_prompt(requirement_spec)}"
        f"{TECHNICAL_PLAN_CONTRACT_LANGUAGE_FINAL_REQUIREMENT}"
    )


def repair_technical_plan_api_contracts_with_chat_model(
    requirement_spec: dict[str, Any],
    existing_plan: dict[str, Any],
    validation_errors: list[str],
    *,
    on_token: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """让模型只替换报错 API Contract，并确定性合并回完整 TechnicalPlan。"""

    contract_ids = _technical_contract_ids_for_errors(existing_plan, validation_errors)
    if not contract_ids:
        raise ValueError("TechnicalPlan 校验错误无法定位到具体 API Contract。")
    settings = Settings.from_env()
    response_text = _invoke_prompt_with_chat_model(
        _technical_contract_repair_prompt(
            requirement_spec,
            existing_plan,
            validation_errors,
            contract_ids,
        ),
        settings=settings,
        on_token=on_token,
    )
    response = extract_json_object(response_text)
    repaired_contracts = response.get("api_contracts")
    if not isinstance(repaired_contracts, list):
        raise ValueError("TechnicalPlan Contract 修复结果缺少 api_contracts 数组。")
    repaired_by_id = {
        str(contract.get("id") or ""): contract
        for contract in repaired_contracts
        if isinstance(contract, dict) and str(contract.get("id") or "").strip()
    }
    if set(repaired_by_id) != set(contract_ids):
        raise ValueError("TechnicalPlan Contract 修复结果必须完整且只能包含指定 Contract。")
    merged_contracts = [
        deepcopy(repaired_by_id.get(str(contract.get("id") or ""), contract))
        for contract in existing_plan.get("api_contracts", [])
        if isinstance(contract, dict)
    ]
    repaired_plan = create_technical_plan(
        requirement_spec,
        agent_plan={
            "architecture": deepcopy(existing_plan.get("architecture", {})),
            "entities": deepcopy(existing_plan.get("entities", [])),
            "api_contracts": merged_contracts,
            "pages": deepcopy(existing_plan.get("pages", [])),
        },
    )
    return repair_technical_plan_chinese_prose(
        repaired_plan,
        invoke_model=lambda prompt: _invoke_prompt_with_chat_model(prompt, settings=settings),
        planning_context=requirement_spec,
    )


def _materialize_technical_plan_candidate(
    requirement_spec: dict[str, Any], agent_plan: dict[str, Any], *,
    datasource_type: DatasourceType | None = None,
) -> dict[str, Any]:
    """物化当前候选；平台拒绝模型字段时仍保留已解析内容，不能从零重写。"""

    try:
        return create_technical_plan(requirement_spec, agent_plan=agent_plan, datasource_type=datasource_type)
    except (TypeError, ValueError) as exc:
        raise TechnicalPlanCandidateError(str(exc), agent_plan) from exc


def plan_project_with_chat_model(
    requirement_spec: dict[str, Any],
    *,
    existing_plan: dict[str, Any] | None = None,
    datasource_type: DatasourceType | None = None,
    on_token: Callable[[str], None] | None = None,
    generation_fragments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """直接调用聊天模型生成 ProjectPlan 或创建流程的 TechnicalPlan。"""

    business_operation = technical_plan_operation(requirement_spec, existing_plan)

    settings = Settings.from_env()
    if (
        isinstance(requirement_spec.get("confirmed_product_plan"), dict)
        and has_editable_technical_plan_candidate(existing_plan)
    ):
        # 当前候选只在 Markdown 原稿上修复，原文和解析结果一同交回调用方。
        with model_operation(business_operation, business_stage="technical_planning"):
            agent_plan = edit_technical_plan_with_agent(
                requirement_spec, existing_plan, settings=settings, on_token=on_token, output=generation_fragments,
            )
        return _materialize_technical_plan_candidate(
            requirement_spec, agent_plan, datasource_type=datasource_type,
        )
    with model_operation(business_operation, business_stage="technical_planning"):
        agent_note = _invoke_live_chat_model(
            requirement_spec,
            existing_plan=existing_plan,
            datasource_type=datasource_type,
            settings=settings,
            on_token=on_token,
            generation_fragments=generation_fragments,
        )
    planning_source = "direct_chat_model"

    if isinstance(requirement_spec.get("confirmed_product_plan"), dict):
        agent_plan = _parse_technical_plan_model_output(agent_note)
        from app.workspace.technical_plan_source import parse_source, preamble, render_source
        from app.workspace.technical_plan_projection import business

        fragments = generation_fragments if generation_fragments is not None else {}
        pending = fragments.get("pending", {})
        body = fragments.pop("body", None)
        if pending.get("key") == "final":
            # 全部生成片段已通过，恢复最终业务校验的工作副本，不重放模型。
            fragments["source"] = pending["text"]
            agent_plan = parse_source(pending["text"])
        elif body is not None:
            newline = "\r\n" if "\r\n" in body else "\n"
            fragments["source"] = preamble(agent_plan["architecture"]).replace("\n", newline) + body
        else:
            fragments["source"] = render_source(business(agent_plan))
        candidate = _materialize_technical_plan_candidate(
            requirement_spec, agent_plan, datasource_type=datasource_type,
        )
        if pending.get("key") != "final":
            if body is None:
                fragments["source"] = render_source(business(candidate))
            else:
                fragments["source"] = preamble(candidate["architecture"]).replace("\n", newline) + body
        return candidate
    agent_plan = extract_json_object(agent_note)
    plan = create_project_plan(
        requirement_spec,
        agent_note=agent_note,
        planning_source=planning_source,
        agent_plan=agent_plan,
        authoritative_agent_plan=True,
        datasource_type=datasource_type,
    )
    # 保留技术规划模型来源，便于会话恢复与产物审计时识别生成边界。
    plan["planned_by"] = {
        "agent": "chat-model",
        "mode": "direct",
        "model": settings.model_name,
        "source": planning_source,
    }
    return plan


def _parse_technical_plan_model_output(agent_note: str) -> dict[str, Any]:
    """恢复并校验 TechnicalPlan 模型根结构，拒绝嵌套对象或类型漂移。"""

    result = extract_json_root_object_with_repair(agent_note)
    if not isinstance(result, dict):
        raise ValueError("TechnicalPlan 模型输出无法恢复为完整 JSON root object。")
    missing_keys = [key for key in _TECHNICAL_PLAN_MODEL_ROOT_KEYS if key not in result]
    if missing_keys:
        logger.warning(
            "technical_plan_json_root_incomplete missing_keys=%s invalid_sections=[]",
            missing_keys,
        )
        raise ValueError(
            "TechnicalPlan 模型输出根对象不完整，缺少字段："
            + "、".join(missing_keys)
        )
    invalid_sections = [
        key
        for key, expected_type in (
            ("architecture", dict),
            ("entities", list),
            ("api_contracts", list),
            ("pages", list),
        )
        if not isinstance(result[key], expected_type)
    ]
    invalid_item_sections = [
        key
        for key in ("entities", "api_contracts", "pages")
        if isinstance(result[key], list)
        and any(not isinstance(item, dict) for item in result[key])
    ]
    invalid_sections = list(dict.fromkeys([*invalid_sections, *invalid_item_sections]))
    if invalid_sections:
        logger.warning(
            "technical_plan_json_root_incomplete missing_keys=[] invalid_sections=%s",
            invalid_sections,
        )
        raise ValueError(
            "TechnicalPlan 模型输出根对象字段类型错误："
            + "、".join(invalid_sections)
        )
    return result


def _plan_pages_for_repair(existing_plan: dict[str, Any]) -> list[dict[str, Any]]:
    """从已有计划中提取扁平页面列表，供修复路径当作 requirement_spec.pages 使用。

    TechnicalPlan 的当前页面事实已经是扁平 pages；旧 ProjectPlan 才需要从
    frontend_pages 菜单树中提取叶子，避免把菜单节点误当成业务页面。
    """
    if existing_plan.get("artifact_type") == "technical-plan":
        return [page for page in existing_plan.get("pages", []) if isinstance(page, dict)]
    pages = existing_plan.get("frontend_pages", [])
    flat = flatten_frontend_pages(pages)
    if flat:
        return flat
    return pages


@observe_model_operation("revise_technical_plan", business_stage="technical_planning")
def revise_project_plan_with_chat_model(
    existing_plan: dict[str, Any],
    user_feedback: str,
    *,
    datasource_type: DatasourceType | None = None,
    on_token: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """按最新反馈修订 ProjectPlan，并保持实体数据源由实体设计负责。"""
    requirement_spec = {
        "version": existing_plan.get("requirement_spec_version", "0.1.0"),
        "app_info": {
            "name": existing_plan.get("app", {}).get("name", "未命名应用"),
            "summary": existing_plan.get("app", {}).get("summary", user_feedback),
            "target": existing_plan.get("requirements_overview", {}).get(
                "target",
                "生成一个可在本地运行的前后端应用工程。",
            ),
            "route_root_path": existing_plan.get("app", {}).get("route_root_path", ""),
            "menu_enabled": existing_plan.get("app", {}).get("menu_enabled", False),
        },
        "requirements_overview": existing_plan.get("requirements_overview", {}),
        "user_roles": existing_plan.get("permission_model", {}).get("roles")
        or existing_plan.get("requirements_overview", {}).get("roles", []),
        "feature_modules": existing_plan.get("requirements_overview", {}).get(
            "modules",
            [],
        ),
        "pages": _plan_pages_for_repair(existing_plan),
        "entities": existing_plan.get("entities", []),
        "business_flows": existing_plan.get("business_flows", []),
        "acceptance_criteria": existing_plan.get("acceptance_criteria", []),
        "planning_adjustment_request": user_feedback,
    }
    revised = plan_project_with_chat_model(
        requirement_spec,
        existing_plan=existing_plan,
        datasource_type=datasource_type,
        on_token=on_token,
    )
    revised = apply_project_plan_feedback(
        revised,
        user_feedback,
    )
    revised["planning_source"] = "direct_chat_model_revision"
    revised["confirmation_status"] = "pending_user_confirmation"
    return revised

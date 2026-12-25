"""前端静态数据模块保留的执行提示词。"""

from __future__ import annotations

import json
from typing import Any

from app.agents.code_graph_guidance import CODE_GRAPH_TASK_EXECUTION_GUIDANCE
from app.observability.build_instrumentation import record_prompt
from app.services.template_state import validate_template_context
from app.workspace.virtual_paths import VIRTUAL_WORKSPACE_PATH_INSTRUCTIONS


def _app_name_from_plan(project_plan: dict[str, Any]) -> str:
    """从静态任务原提示需要的应用字段读取名称。"""
    app = project_plan.get("app") or {}
    if isinstance(app, dict):
        name = app.get("name") or app.get("appName")
        if name:
            return str(name)
    return ""


def _page_template_instruction(page_template: dict[str, Any] | None) -> str:
    """保留旧执行提示中的模板参考说明。"""
    if not page_template:
        return ""
    template_id = str(page_template.get("id") or "")
    template_name = str(page_template.get("name") or "")
    template_path = str(page_template.get("sourcePath") or "")
    if not template_path:
        return ""
    return (
        f"## User-Selected Page Template: {template_name} ({template_id})\n"
        f"The user selected a page template for this design target. Before writing any code, "
        f"use read_file on the virtual path `/{template_path}/index.tsx` and optionally "
        f"`/{template_path}/types.ts` and `/{template_path}/api.ts` to study the template's "
        f"component structure, ProTable / ProForm configuration patterns, data types, and "
        f"API integration style. Use these patterns as the primary reference when generating "
        f"the page for this task. Adapt the template structure to match the page's specific "
        f"requirements as described in the task and ProjectPlan, but keep the overall "
        f"component selection, layout conventions, and data-fetching pattern consistent with "
        f"the template.\n\n"
    )


def _ui_design_reference_instruction(ui_designs: dict[str, Any] | None) -> str:
    """构造 UI设计稿参考指令：pageId → 设计稿虚拟路径映射，让 agent 还原视觉。

    仿照 _page_template_instruction 的"read_file 读参考代码再生成"模式。设计稿是
    UI确认阶段生成并经用户确认的纯视觉 React+antd+pro-components mockup，落盘在
    /.devagentstudio/ui-design/pages/<page_key>/index.tsx。**只有 status == "confirmed"
    的页才会进入参考清单**——未生成 / 生成失败 / 已取消的页面对前端 agent 完全透明，
    让它基于 ProductPlan / TechnicalPlan / 模板技能直接实现，不去 read 一份不存在或
    未通过校验的设计稿。
    """

    if not isinstance(ui_designs, dict):
        return ""
    pages = ui_designs.get("pages")
    if not isinstance(pages, list) or not pages:
        return ""
    entries: list[dict[str, str]] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        # 只引用已确认的设计稿；其它状态（pending / generating / generation_failed /
        # cancelled）一律不进入参考清单。
        if str(page.get("status") or "").strip() != "confirmed":
            continue
        page_id = str(page.get("pageId") or "").strip()
        page_key = str(page.get("page_key") or "").strip()
        if not page_id or not page_key:
            continue
        entries.append(
            {
                "pageId": page_id,
                "designPath": f"/.devagentstudio/ui-design/pages/{page_key}/index.tsx",
                "name": str(page.get("name") or page_id),
            }
        )
    if not entries:
        return ""
    return (
        "## UI Design Reference (MUST READ BEFORE WRITING EACH PAGE)\n"
        "For each frontend page task, the task's unit_id is `page:<pageId>`. Before writing "
        "the page, find the matching pageId in the design reference map below and use "
        "`read_file` on its designPath. The design file is a pure-visual React + antd + "
        "@ant-design/pro-components mockup created and confirmed by the user during the UI "
        "design phase. You MUST faithfully reproduce its visual structure: page layout, "
        "component selection (ProTable / ProForm / ProCard / ProList / ModalForm / "
        "DrawerForm / StepsForm), column definitions, form fields, card sections, and the "
        "overall page composition. The design's visual choices are the PRIMARY reference for "
        "what the page should look like.\n\n"
        "CRITICAL — the design is pure-visual; you MUST adapt it into real business code:\n"
        "- The design uses a static in-memory `dataSource` array. You MUST replace it with "
        "business API functions (from ProjectPlan.api_contracts and the task's endpoint_ids), "
        "with page queries managed by `useRequest` and ProTable consuming `dataSource`/`loading`, "
        "OR the in-memory API module when ProjectPlan.data_sources declares "
        "type=static with effective_source=frontend_mock. Never ship the design's raw visual "
        "sample array as the runtime data source.\n"
        "- Elements marked `data-preview-only=\"true\"` are UI-review tooling (for example a "
        "state switcher), not product UI. Omit them from the runtime page.\n"
        "- Implement only the ProductPlan actions identified by `data-action-id`. Follow the "
        "confirmed, deterministically compiled PageImplementationContract actionBindings exactly: endpoint actions call the "
        "declared endpoint, navigation actions route to the declared page, and local/external/sequence "
        "actions use the upstream ProductPlan/UiManifest behavior. Never guess that every control needs an API "
        "or reinterpret a non-endpoint behavior as a TechnicalPlan decision.\n"
        "- The design has no route params. Add React Router params (e.g. :id) and "
        "useSearchParams per the page's path and navigation requirements.\n"
        "- Keep the design's Pro component choices and layout intact; only swap the data "
        "and interaction layer. Do NOT downgrade a ProCard to antd Card, a ProTable to antd "
        "Table, or a ModalForm to antd Modal.\n"
        "- If a design file is missing or unreadable for a pageId, fall back to the "
        "confirmed page contract, frontend-engineering-standards and /frontend/AGENTS.md "
        "to generate that page; do not block or "
        "fail the task.\n\n"
        f"Design reference map (pageId → designPath):\n"
        f"{json.dumps(entries, ensure_ascii=False, indent=2)}\n\n"
    )


def _task_frontend_source_types(tasks: list[dict[str, Any]]) -> set[str]:
    """从当前前端任务的 source_refs 提取来源，避免使用项目级静态标记污染页面。"""

    source_types: set[str] = set()
    for task in tasks:
        source_refs = task.get("source_refs")
        if not isinstance(source_refs, dict):
            continue
        designs = source_refs.get("endpoint_designs")
        if not isinstance(designs, list):
            continue
        for design in designs:
            if not isinstance(design, dict):
                continue
            for snapshot in design.get("sourceSnapshots") or []:
                if isinstance(snapshot, dict) and snapshot.get("sourceType"):
                    source_types.add(str(snapshot["sourceType"]).strip())
    return source_types


def _frontend_generation_prompt(
    *,
    project_plan: dict[str, Any],
    build_task_plan: dict[str, Any],
    tasks: list[dict[str, Any]],
    page_template: dict[str, Any] | None = None,
    ui_designs: dict[str, Any] | None = None,
) -> str:
    """构造前端执行提示词，并观察已注入内容的大小。"""
    app_name = _app_name_from_plan(project_plan)
    # 静态模块继续使用原来的完整上下文和执行路径。
    scoped_project_plan = project_plan
    # 直接平铺到根目录，不再嵌套 apps/<app_name>/ 前缀
    frontend_root = "frontend"
    # 静态规则只由当前派发任务的来源引用触发，不读取整个 ProjectPlan 的数据源清单。
    task_source_types = _task_frontend_source_types(tasks)
    has_static_data_source = "static" in task_source_types
    context_value = build_task_plan.get("template_context")
    template_context = validate_template_context(context_value) if context_value else {}
    authorization_effective = "authorization" in template_context.get("effective_capabilities", {})
    data_source_instruction = (
        "## CRITICAL: Data source is STATIC with effective_source=frontend_mock\n"
        "The data source for this page's entities declares type=static. Implement the approved "
        "API contracts as a frontend in-memory data-access module. This page MUST "
        "use **in-memory mock functions** for all data — do NOT call real backend APIs, do NOT "
        "use `service.get('/api/...')`, and do NOT configure a real backend proxy in vite.config.ts. "
        "Instead, write the mock data layer in `src/apis/<biz>Api.ts` following the page template's "
        "`api.ts` pattern: a module-level in-memory array of fake records, a `delay(ms)` helper to "
        "simulate network latency, and async functions (fetchList/update/delete/...) that filter/"
        "paginate/mutate the in-memory array and return `{ data, success, total }` (list) or "
        "`{ success }` (mutation). The page component imports these functions and calls them from "
        "ProTable's `request` / button handlers, exactly like the template. Keep `service.ts` "
        "untouched. Do NOT modify vite.config.ts to add a mock plugin. Keep all runtime records "
        "inside the API module; page components must never contain standalone business-data arrays. "
        "Only implement operations and fields declared by the approved contracts.\n\n"
        if has_static_data_source
        else ""
    )
    static_skill_requirement = (
        "3. `/.devagentstudio/builtin-skills/frontend-static-data-generate/SKILL.md` — "
        "static frontend:data tasks: module-level in-memory records, async contract "
        "functions, exact fields/operations, and the prohibition on backend APIs or page-local "
        "business arrays. READ THIS before writing a static data module.\n"
        if has_static_data_source
        else ""
    )
    from app.services.template_reconcile.desired import is_frontend_only_application

    architecture = project_plan.get("architecture") if isinstance(project_plan, dict) else None
    frontend_only = is_frontend_only_application(
        project_plan.get("application_config") if isinstance(project_plan, dict) else None
    ) or (isinstance(architecture, dict) and set(architecture) == {"frontend"})
    if frontend_only:
        service_response_instruction = (
            "## Template service response boundary (Pure-Frontend External API)\n"
            "`src/apis/service.ts` is the platform-owned HTTP client for pure-frontend projects. "
            "It proxies development requests through `/__api_proxy__` to `BACKEND_URL` in `frontend/.env` "
            "and resolves directly to raw `response.data` without `returnCode`/`SUC0000` checking or `body` unwrapping.\n"
            "For every external API endpoint, use the exact method, path (do NOT prepend `/api`), and raw "
            "request/response field names from the approved contract. Type the request as `service.get<T>()`, "
            "`service.post<T>()`, `service.put<T>()`, or `service.delete<T>()` and return the service result directly.\n"
            "Keep `src/apis/service.ts` unchanged. Pages and components consume the generated business API functions.\n\n"
        )
    else:
        service_response_instruction = (
            "## Template service response boundary\n"
            "`src/apis/service.ts` is the platform-owned HTTP client. Its response interceptor "
            "validates the backend response envelope, handles the business return code, and "
            "resolves a successful request to its business body.\n"
            "For a real backend endpoint, `response_schema_ref` describes the business value `T` "
            "returned by service. Import service using the template's existing export style and "
            "type the request as `service.get<T>()`, `service.post<T>()`, `service.put<T>()`, or "
            "`service.delete<T>()`.\n"
            "Export each business API function as `Promise<T>` and return the service result "
            "directly. For an endpoint without a response schema, await the corresponding "
            "`service.<method><void>()` call and return normally.\n"
            "For a Runiu launch with no business body, a fulfilled call means success even "
            "when its resolved body is null. Show 发起孺牛成功 after await returns; handle "
            "a rejected call in the failure branch and never read a success flag from the body.\n"
            "Keep `src/apis/service.ts` unchanged. Pages and components consume the generated "
            "business API functions. Static frontend data modules continue to return their "
            "contract business values directly.\n\n"
        )
    incremental_api_module_instruction = (
        "## Incremental API Contract module rule\n"
        "For every `frontend.api_module` task, the declared target file is the canonical "
        "`frontend/src/apis/<biz>Api.ts` for that task's API Contract. If that file already "
        "exists, read it before editing. Preserve every existing formal Endpoint export and "
        "its compliant implementation, then add only the Endpoint responsibilities declared by the "
        "current task. If the existing implementation already satisfies the current API Contract and applicable "
        "engineering rules, preserve it unchanged and return already_satisfied. "
        "Never rewrite a compliant implementation solely to match an example, a non-mandatory "
        "style preference, or an equivalent implementation pattern. "
        "Only modify concrete contract or engineering violations within the current task scope. "
        "A retained Endpoint may remain in the file even when it is not in the "
        "current task's required list; it is not an error and must not be deleted. Never "
        "create a second per-Endpoint API module, split one Contract into multiple files, or "
        "remove existing exports because this task is an incremental PlanningRun. Pages must "
        "continue importing all business API functions from the shared Contract module.\n\n"
    )
    authorization_boundary = (
        "## Authorization boundary\n"
        "A task may contain platform-owned `source_refs.authorization.actions`. This is the only action-permission input. "
        "For every listed action, add this exact named import in the task file that renders the controlled interaction: "
        "`import { RESOURCES } from '@/constants/resources';`. Do not use a relative path, barrel export, default import, or alias. "
        "Then use the existing template `Permission` component and wrap exactly one real interaction with the supplied `RESOURCES` reference. "
        "Do not create AuthProvider instances, permission caches, authorization API clients, resource catalogs, role-management UI, route guards, menus, routers, or shared authorization files. "
        "The platform has already generated route registration before this task starts; do not modify "
        "`src/constants/resources.ts` or `src/constants/routes.tsx`.\n\n"
        if authorization_effective
        else "## Platform route boundary\n"
        "Authorization is not effective for this application. Do not import RESOURCES, create permission wrappers, authorization clients, role-management UI, route guards, menus, routers, or shared authorization files. Do not modify shared menu or route files.\n\n"
    )
    prompt = (
        "You are the Frontend Generation Agent in an app-generation workflow.\n"
        "Execute only the approved frontend tasks below. Modify code only within "
        "each task's allowed_paths. Implement layout, components, interactions, "
        "permissions, API integration, loading/empty/error states. "
        "ProjectPlan.api_contracts is the only source of API fields. Render and submit only "
        "fields declared by the task's endpoint_ids, schema refs, and response_bindings; "
        "do not infer or add frontend-only API fields.\n"
        "Do not modify RequirementSpec, ProductPlan, TechnicalPlan, API contracts, or "
        "the task DAG. If an API contract or page plan cannot be implemented, "
        "return a change_request instead of silently changing it.\n"
        f"{VIRTUAL_WORKSPACE_PATH_INSTRUCTIONS}\n"
        f"Frontend path convention: all frontend code for this application MUST be placed "
        f"under the virtual path `/{frontend_root}/` (resolved from ProjectPlan.app.name = "
        f"'{app_name}'). Use /frontend/AGENTS.md for the actual project structure. "
        f"Every `src/...` path is relative to `/{frontend_root}/`, "
        f"so `src/pages/<PageKey>/index.tsx` becomes `/{frontend_root}/src/pages/<PageKey>/"
        f"index.tsx` in filesystem tool calls. Treat every allowed_paths entry as relative "
        f"to virtual root '/'. Do NOT write to `Frontend/src/`, bare `src/`, or `/app/"
        f"frontend/` — those are wrong for this workspace. Before writing, use list_files "
        f"on `/{frontend_root}/src/pages/` to confirm the scaffolded page directories.\n\n"
        + CODE_GRAPH_TASK_EXECUTION_GUIDANCE
        + "\n\n"
        + _page_template_instruction(page_template)
        + _ui_design_reference_instruction(ui_designs)
        + data_source_instruction
        + service_response_instruction
        + incremental_api_module_instruction
        + authorization_boundary
        + "For business APIs, import functions from `src/apis/` "
        "and invoke them through `useRequest`; page and component code must never call `fetch`, `axios`, or `service` directly. "
        "If a declared action cannot be uniquely located, return that task as failed rather than guessing.\n\n"
        + "## Required core documents (MUST READ BEFORE WRITING ANY CODE)\n"
        "Before generating or modifying any frontend code, use read_file(limit=400) to read "
        "both core documents completely and follow their instructions:\n"
        "1. `/.devagentstudio/builtin-skills/frontend-engineering-standards/SKILL.md` — "
        "general frontend coding standards for APIs, requests, components and React.\n"
        "2. `/frontend/AGENTS.md` — workspace document describing the current project's "
        "architecture, template capabilities and managed boundaries; it is not a built-in Skill.\n"
        "Read only relevant sections of frontend-engineering-standards/references/ as needed "
        "for the current task; do not read all references up front. "
        "Only after reading all required documents may you start writing code.\n\n"
        + static_skill_requirement
        + "## Required final report\n"
        "Return one JSON object with `task_results`, containing exactly one result for each "
        "approved task. Each result must contain `task_id`, `status` "
        "(`completed`, `already_satisfied`, or `failed`), and `summary`. Use "
        "`already_satisfied` only when the exact target state already exists without writing. "
        "The scheduler independently validates every acceptance_check from workspace diffs and "
        "generated source; your natural-language claim is never acceptance evidence. A "
        "semantically similar file at "
        "another path never satisfies a task. Use `failed` plus `failure_category` and "
        "`failure_reason` when implementation could not be completed. Do not use free-form text "
        "outside the final JSON object. The JSON must be syntactically valid: escape every "
        "double quote inside summary text and do not wrap the object in a Markdown fence.\n\n"
        "## Verification boundary\n"
        "Do not run project-level dependency installation, build, lint, typecheck, unit-test, "
        "or dev-server commands during this task. Do not call `pnpm install`, `npm install`, "
        "or `npx tsc`. The outer integration-test phase performs the repository checks after "
        "all owner tasks complete. If a dependency or command appears to be missing, report "
        "it in the final JSON instead of installing dependencies or creating temporary scripts.\n\n"
        f"Approved frontend tasks:\n{(task_text := json.dumps(tasks, ensure_ascii=False, indent=2))}\n\n"
        f"BuildTaskPlan summary:\n{json.dumps(build_task_plan.get('summary', {}), ensure_ascii=False, indent=2)}\n\n"
        f"ProjectPlan context:\n{(plan_text := json.dumps(scoped_project_plan, ensure_ascii=False, indent=2))}"
    )
    record_prompt(prompt, task_context=task_text, project_plan=plan_text)
    return prompt

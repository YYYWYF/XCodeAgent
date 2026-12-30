"""按接口生成临时预览，确认后保存正文与结构化契约。"""
import json
import re
from copy import deepcopy
from hashlib import sha256

from app.agents.main.technical_plan_line_errors import RowIssue, TableIssue
from app.agents.main.planning_requirement_contract import (
    REQUIREMENT_RULES, feasibility_requirements, related_fields, requirement_context,
)
from app.services.frontend_only_contract_rules import (
    default_frontend_base_path,
    expected_external_spec,
    validate_frontend_only_external_contract,
)
from app.services.runiu_endpoint import RUNIU_API_BASE_PATH, RUNIU_FAILURE_CODE, RUNIU_SUCCESS_CODE


RUNIU_RESPONSE_NOTE = f"响应使用统一格式 returnCode、errorMsg、body。成功为 {RUNIU_SUCCESS_CODE}，失败为 {RUNIU_FAILURE_CODE}，body 固定为 null。"
from app.services.planning_inventory_revision import contract_basis
from app.services.planning_composition import composition_resources
from app.services.planning_contract_questions import (
    MARKER,
    check_inferred,
)
from app.services.technical_planning_inputs import Resource, check_sources, evidence


def fingerprint(items: list, source: dict, resources: list, *, state: dict | None = None,
                basis: str | None = None) -> str:
    """绑定用途、所属页面和真实结构，不受同表被其他接口使用的影响。"""
    # 取数说明与详细编排仅在开发时使用，修改说明不改变对外契约的依据。
    source = {key: value for key, value in source.items()
              if key not in {"rules", "usageRules"} and (key != "operations" or source["kind"] == "compose")}
    selected = [{k: v for k, v in r.items() if k != "apis"} for r in resources]
    # 共享的外部接口可能被其他行先引用，汇总时按内容排序保持单接口指纹稳定。
    selected.sort(key=lambda r: (r.get("sourceId", ""), r.get("table", ""), json.dumps(r, sort_keys=True)))
    # 清单分组排序不改变共享接口的业务内容。运行时始终取已确认需求，离线读取沿用清单依据。
    ordered = sorted(items, key=lambda row: row["pageId"])
    business = contract_basis(state, ordered) if state is not None else basis or contract_basis({}, ordered)
    inputs = [ordered, source, selected, business]
    return sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def validate_group(group: dict, name: str, login: bool, *, expected_external: dict | None = None) -> dict:
    """使用正式契约校验器检查单接口、鉴权、参数类型引用及纯前端外部 API 严格对齐。"""
    from app.agents.main.technical_plan_generation_validation import validate_contract

    endpoints = group.get("endpoints")
    if not isinstance(endpoints, list) or len(endpoints) != 1 or not isinstance(endpoints[0], dict):
        raise ValueError(f"「{name}」需要且仅允许一个接口，请重新生成。")
    if endpoints[0].get("name") != name:
        raise RowIssue(f"生成的接口名称「{endpoints[0].get('name', '')}」与清单「{name}」不一致。",
                       {"接口": endpoints[0]["id"]}, title="接口 " + group["id"])
    if not all(group.get(k) for k in ("id", "name", "base_path")):
        raise ValueError("接口分组缺少标识、名称或路径前缀。")
    group = {**group, "entity_ids": []}
    try:
        result = validate_contract({"api_contracts": [group]}, {"entities": []}, group)
    except ValueError as exc:
        # 缺定义时应补数据类型表，不能通过删掉请求或响应引用来消除错误。
        from app.services.api_contract_validation import _collect_schema_refs
        from app.services.api_schema_refs import body_type_name, resolve_body_schema

        refs = [endpoints[0].get(key) for key in ("request_schema_ref", "response_schema_ref")]
        missing = {body_type_name(ref) for ref in [*refs, *_collect_schema_refs(group)]
                   if ref and resolve_body_schema(group["schemas"], ref) is None}
        if missing:
            raise TableIssue(f"{exc} 请补齐类型 {'、'.join(sorted(missing))}，保留所有已有定义。",
                             "数据类型 " + group["id"], columns="所属对象 字段 类型 必填 可空 说明", append=True) from exc
        raise
    ep = result["endpoints"][0]
    if not login and (result["authentication"]["required"] or ep["authentication"]["required"]):
        raise ValueError("应用未开启登录，请修改契约鉴权。")
    if not ep["id"].startswith(result["id"] + ".") or not (ep["path"] + "/").startswith(result["base_path"].rstrip("/") + "/"):
        raise RowIssue(f"接口标识或路径超出分组范围。分组为 {result['id']}，路径前缀为 {result['base_path']}。",
                       {"接口": ep["id"]}, title="接口 " + result["id"])
    if expected_external is not None:
        validate_frontend_only_external_contract(result, expected_external)
    return result


def _schema_structure(schema: dict) -> dict:
    """只在合并比较时忽略普通说明和必填字段顺序，保留推断标记及其依据。"""
    result = schema.copy()
    if MARKER not in schema.get("description", ""):
        result.pop("description", None)
    # 只遍历类型节点，避免误删名为 description 的业务字段或改动默认值。
    if "properties" in schema:
        result["properties"] = {name: _schema_structure(prop) for name, prop in schema["properties"].items()}
    if "items" in schema:
        result["items"] = _schema_structure(schema["items"])
    if "required" in schema:
        result["required"] = sorted(schema["required"])
    return result


def merge_groups(contracts: dict) -> list:
    """合并同一业务组，拒绝冲突的路由及同名不同定义的类型。"""
    groups, routes, ids, prefixes = {}, set(), set(), {}
    for record in contracts.values():
        group = record["group"]
        ep = group["endpoints"][0]
        route = (ep["method"], re.sub(r"\{[^}]+\}", "{}", ep["path"]).rstrip("/"))
        # 工作区按接口 ID 存文件，大小写不同的同名文件在 Windows 上可能互相覆盖。
        if route in routes or ep["id"].casefold() in ids:
            raise RowIssue(f"「{ep['name']}」与其他接口的标识或路由重复，请修改。",
                           {"接口": ep["id"]}, title="接口 " + group["id"])
        routes.add(route)
        ids.add(ep["id"].casefold())
        gid = group["id"]
        target = groups.setdefault(gid, {**deepcopy(group), "endpoints": [], "schemas": {}})
        if (prefixes.setdefault(group["base_path"], gid) != gid or
                any(target[k] != group[k] for k in ("base_path", "name", "authentication"))):
            raise RowIssue(f"「{ep['name']}」与其他契约分组冲突，请复用已有分组标识、名称、路径和鉴权。",
                           {"标识": gid}, title="接口分组")
        target["endpoints"].append(deepcopy(ep))
        for key, schema in group["schemas"].items():
            existing = target["schemas"].setdefault(key, schema)
            if existing != schema and _schema_structure(existing) != _schema_structure(schema):
                raise RowIssue(f"「{ep['name']}」分组内类型 {key} 与已有定义冲突，请修改类型名称或复用原定义。",
                               {"所属对象": key}, title="数据类型 " + gid)
    return list(groups.values())


def scope(data: dict, name: str, source: dict, workspace: str, *, frontend_only: bool = False, state: dict | None = None) -> tuple:
    """只读取当前接口的来源，不传入其他接口的表结构。"""
    items = [i for i in data["items"] if i["name"] == name]
    if not items:
        raise ValueError("接口清单已变更，请重新选择。")
    check_sources(
        items[:1],
        [source],
        frontend_only=frontend_only,
        backend_source_id=str(data.get("backendSourceId") or ""),
    )
    resources = evidence(workspace, {
        "items": items[:1], "sources": [source], "builtin": data.get("builtin"), "frontendOnly": frontend_only,
        "tablePlans": data.get("tablePlans", []),
    })
    basis = data.get("inventoryBasis", {}).get("contracts", {}).get(name)
    return items, resources, fingerprint(items, source, resources, state=state, basis=basis)


def _check_application_paths(group: dict, markdown: str) -> None:
    """按完整路径段校验应用路由，一次定位需要共同修正的分组和接口行。"""
    from app.agents.main.technical_plan_line_errors import PlanLineError
    from app.agents.main.technical_plan_locations import line_index

    paths = {"接口分组": group["base_path"], "接口 " + group["id"]: group["endpoints"][0]["path"]}
    invalid = set()
    for title, path in paths.items():
        segments = path.split("/", 3)
        if segments[:2] != ["", "api"] or segments[2:3] == ["api"]:
            invalid.add(title)
    if invalid:
        lines = [row.number for row in line_index(markdown) if row.title in invalid
                 and ("路径前缀" in row.cells or "路径" in row.cells)]
        raise PlanLineError("分组路径前缀和接口完整路径必须以 /api 开头且不能重复，请保留业务路径。", *lines)


class MultipleEndpointsError(ValueError):
    """单接口生成稿混入其他接口，参数和类型也可能跨接口混用。"""


def parse_contract_markdown(
    markdown: str, name: str, login: bool,
    *, requires_login: bool = False, expected_external: dict | None = None, runiu_generation: bool = False,
    runiu_page_slug: str = "", existing_groups: tuple | list = (),
) -> dict:
    """用同一套规则编译生成预览和待确认的契约正文。"""
    from app.workspace.technical_plan_source import _contracts, render_single_contract, SINGLE_ENDPOINT_COLUMNS, Tables

    doc = Tables(markdown, prefix="# 技术规划\n\n")
    groups = _contracts(doc, standalone=True, requires_login=requires_login)
    if runiu_generation and len(groups) == 1:
        # 独立错误码章节属于模型生成的多余输出，孺牛调用的成功和失败都由响应体表示。
        doc.pending.pop(f"错误码 {groups[0]['id']}", None)
    doc.finish()
    if len(groups) != 1:
        raise ValueError("请只生成当前接口的一个分组。")
    group = groups[0]
    count = len(group["endpoints"])
    if count > 1:
        raise MultipleEndpointsError(
            f"生成稿包含 {count} 个接口。请根据原始输入重新输出「{name}」的完整单接口契约。"
            "排除其他接口、它们的参数及当前接口未引用的类型。逐项对照上一版，保留用户未要求删除的字段。"
        )
    if not count:
        raise TableIssue(
            f"「{name}」的接口定义表有 {count} 条记录，应仅包含「{name}」一条。"
            "请保留当前接口的标识、方法和路径，不要复制同组其他接口或同时列出修改前后两个版本。",
            "接口 " + group["id"], columns=SINGLE_ENDPOINT_COLUMNS,
        )
    if runiu_generation:
        _set_runiu_route(group, runiu_page_slug, existing_groups)
        _set_runiu_response(group)
        markdown = render_single_contract(group)
    # 纯前端直连沿用上游原始路径；孺牛先生成平台指定的 /api/runiu 路由。
    if expected_external is None:
        _check_application_paths(group, markdown)
    record = {"group": validate_group(group, name, login, expected_external=expected_external), "markdown": markdown}
    return record


def _runiu_slug(value: str) -> str:
    """把已确认页面的英文路由或标识转成业务路径段。"""
    camel = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", value)
    return re.sub(r"[^a-z0-9]+", "-", camel.lower()).strip("-")


def _set_runiu_route(group: dict, page_slug: str, existing_groups: tuple | list) -> None:
    """在固定分组下分配业务路径，所有已登记接口均参与占用检查。"""
    endpoint = group["endpoints"][0]
    match = re.fullmatch(re.escape(RUNIU_API_BASE_PATH) + r"/([a-z0-9]+(?:-[a-z0-9]+)*)(?:/new)*/?",
                         endpoint["path"])
    existing = [entry for current in existing_groups for entry in current["endpoints"]]
    occupied = {entry["path"].rstrip("/") for entry in existing}
    candidate = match[1] if match else ""
    # 模型可基于目录复用已有的相近业务路径，否则使用关联页面的路由名。
    slug = candidate or page_slug
    if not slug:
        raise ValueError("孺牛接口缺少页面业务路径，请按页面名称生成小写短横线路径。")
    path = RUNIU_API_BASE_PATH + "/" + slug
    while path in occupied:
        path += "/new"

    established = next((current for current in existing_groups if current["base_path"] == RUNIU_API_BASE_PATH), None)
    group_id = established["id"] if established else "runiu"
    if established is None:
        group_ids = {current["id"] for current in existing_groups}
        while group_id in group_ids:
            group_id += "Api"
    group.update(id=group_id, name=established["name"] if established else "孺牛 API", base_path=RUNIU_API_BASE_PATH)
    parts = re.split("[-/]", path.removeprefix(RUNIU_API_BASE_PATH + "/"))
    identifier = group_id + "." + parts[0] + "".join(part.capitalize() for part in parts[1:])
    existing_ids = {entry["id"].casefold() for entry in existing}
    while identifier.casefold() in existing_ids:
        identifier += "New"
    endpoint.update(id=identifier, method="POST", path=path)


def _referenced_schemas(group: dict, *, include_response: bool) -> dict:
    """从参数和报文的根类型出发，收集当前接口直接及间接使用的定义。"""
    from app.services.api_contract_validation import _collect_schema_refs
    from app.services.api_schema_refs import body_type_name

    endpoint = group["endpoints"][0]
    schemas = group["schemas"]
    pending = [body_type_name(endpoint.get("request_schema_ref") or ""),
               *_collect_schema_refs({"parameters": endpoint["parameters"]})]
    if include_response:
        pending.append(body_type_name(endpoint.get("response_schema_ref") or ""))
    used = {}
    while pending:
        name = pending.pop()
        if name in schemas and name not in used:
            used[name] = schemas[name]
            pending.extend(_collect_schema_refs(schemas[name]))
    return used


def _set_runiu_response(group: dict) -> None:
    """保留请求使用的类型，以空业务响应体和固定错误码描述统一 HTTP 响应。"""
    endpoint = group["endpoints"][0]
    group["schemas"] = _referenced_schemas(group, include_response=False)
    summary = endpoint["summary"].strip()
    if RUNIU_RESPONSE_NOTE not in summary:
        summary = f"{summary} {RUNIU_RESPONSE_NOTE}".strip()
    endpoint.update(response_schema_ref=None, error_codes=[RUNIU_FAILURE_CODE], summary=summary)


def confirmed_login(items: list[dict], login_enabled: bool) -> bool:
    """读取同名接口已确认的访问要求，并校验应用配置仍允许该要求。"""
    required = {item.get("requiresLogin", None if login_enabled else False) for item in items}
    if required == {False}:
        return False
    if required == {True} and login_enabled:
        return True
    raise ValueError(f"请返回页面/API 清单核对「{items[0]['name']}」的访问要求。")


def source_instructions(source: dict) -> str:
    """只提供对外字段设计约束，来源可行性由前一步判断。"""
    if source["kind"] == "compose":
        return "计算和聚合字段说明业务口径。下拉选项的 code、name 禁止改为 value、label。"
    if source["kind"] == "table":
        return "按实际列定义字段，沿用真实唯一键和类型，不虚构 id。数据库非空不等于请求必填。"
    return "保留上游标识含义、类型、单位和数组层级，不虚构 id 或响应字段。"


def _endpoint_authorization_context(state: dict, items: list[dict], *, authorization_enabled: bool) -> list[dict]:
    """提取与当前接口所属页面及绑定操作匹配的受控权限规则及默认授权角色。"""
    if not authorization_enabled:
        return []
    spec = state.get("requirement_spec") or {}
    product = state.get("product_plan") or {}
    auth = spec.get("authorization_requirements") if isinstance(spec.get("authorization_requirements"), dict) else {}
    targets = product.get("authorizationTargets") if isinstance(product.get("authorizationTargets"), dict) else {}
    role_names = {
        str(role.get("id") or "").strip(): str(role.get("name") or role.get("id") or "").strip()
        for role in spec.get("user_roles") or []
        if isinstance(role, dict) and str(role.get("id") or "").strip()
    }
    page_names = {
        str(page.get("pageId") or "").strip(): str(page.get("name") or page.get("pageId") or "").strip()
        for page in product.get("pages") or []
        if isinstance(page, dict) and str(page.get("pageId") or "").strip()
    }
    op_targets = {
        str(item.get("ruleId") or "").strip(): (
            str(item.get("pageId") or "").strip(),
            str(item.get("actionId") or "").strip(),
        )
        for item in targets.get("operationRules") or []
        if isinstance(item, dict) and str(item.get("ruleId") or "").strip()
    }
    item_pages = {str(item.get("pageId") or "").strip() for item in items if str(item.get("pageId") or "").strip()}
    item_actions = {
        (str(item.get("pageId") or "").strip(), str(binding.get("actionId") or "").strip())
        for item in items
        for binding in item.get("bindings") or []
        if isinstance(binding, dict) and str(binding.get("actionId") or "").strip()
    }

    def format_roles(role_ids: list) -> list[str]:
        """格式化规则默认授权角色，保留角色名与稳定 ID。"""
        result = []
        for raw in role_ids or []:
            role_id = str(raw or "").strip()
            if not role_id:
                continue
            name = role_names.get(role_id)
            result.append(f"{name} ({role_id})" if name and name != role_id else role_id)
        return result

    matched = []
    for rule in auth.get("restrictedPages") or []:
        if not isinstance(rule, dict):
            continue
        page_id = str(rule.get("targetPageId") or "").strip()
        if page_id in item_pages:
            matched.append({
                "kind": "页面访问",
                "target": f"{page_names.get(page_id, page_id)} ({page_id})",
                "roles": format_roles(rule.get("defaultGrantedRoleIds") or []),
            })
    for rule in auth.get("restrictedOperations") or []:
        if not isinstance(rule, dict):
            continue
        rule_id = str(rule.get("ruleId") or "").strip()
        pair = op_targets.get(rule_id)
        if pair and pair in item_actions:
            page_id, action_id = pair
            action_name = str(rule.get("name") or action_id).strip()
            matched.append({
                "kind": "功能操作",
                "target": f"{page_names.get(page_id, page_id)} / {action_name} ({action_id})",
                "roles": format_roles(rule.get("defaultGrantedRoleIds") or []),
            })
    return matched


def preview(state: dict, request, config: dict) -> dict:
    """按当前接口场景生成可审阅的结构化契约，问题和草稿均不写入线程。"""
    from app.agents.main.planning_contract_feasibility import Feasible, analyze_feasibility
    from app.agents.main.planning_contract_prompt import contract_prompt, contract_repair_context
    from app.agents.main.planning_output_repair import generate_checked, repair_markdown
    from app.agents.main.technical_plan_markdown_fields import unwrap_markdown

    from app.workspace.planning_input_documents import planning_capabilities

    data = state["technical_planning_inputs"]
    capabilities = planning_capabilities(config)
    frontend_only = capabilities["frontendOnly"]
    runiu_enabled = capabilities["runiu"] and not frontend_only
    source = Resource.model_validate(request.source).model_dump()
    from app.services.planning_table_actions import prepare_source
    from app.services.planning_runiu_mapping import requires_runiu, runiu_mapping_draft

    selected_items = [item for item in data["items"] if item["name"] == request.target]
    required = runiu_enabled and requires_runiu(state.get("product_plan") or {}, selected_items)
    if required and source["kind"] != "external":
        return {"source": source, "question": "当前操作需要联动孺牛，请选择已登记的孺牛 API。"}
    source, data, changes, question = prepare_source(state, request, source, frontend_only)
    if question:
        return {"question": question, "source": source, "problemKind": "unmatched"}
    items, resources, stamp = scope(data, request.target, source, state["workspace"], frontend_only=frontend_only, state=state)
    requirements = requirement_context(state, items)
    # 问题与正式需求和原契约绑定，跨版本回答不能复用。物理资源核验仍沿用契约指纹。
    original = data.get("contracts", {}).get(request.target, {})
    review_stamp = sha256(json.dumps([stamp, requirements, original], sort_keys=True).encode()).hexdigest()
    review = state.get("contract_review")
    history, inferred = "", set()
    # 批次已核对正式版本。表结构变化时，补充说明也要用新列重新分析，不能套用旧问题的回答。
    conflict = review.problems.conflict if review else None
    decision = request.decisions
    retry_source = bool(conflict and decision and conflict.kind in {"source", "revision_source"} and (
        decision.mode == "supplement" or
        (review.stamp != review_stamp and decision.mode == "explain" and decision.note.strip())
    ))
    if retry_source:
        feedback = review.feedback or conflict.change or ""
        if decision.mode == "explain":
            history = "本次补充的数据来源说明：" + decision.note.strip()
    elif review and request.decisions is not None:
        if review.stamp != review_stamp:
            raise ValueError("需求或来源结构已变化，请重新分析后回答。")
        history, inferred = review.resolve(request.decisions, frontend_only)
        feedback = request.decisions.note if review.problems.conflict else review.feedback
    elif review and review.stamp == review_stamp:
        raise ValueError("来源结构未变化，请先处理当前问题再生成契约。")
    else:
        feedback = request.feedback
    expected_external = expected_external_spec(resources, source, frontend_only=frontend_only)
    login = bool(config["auth"]["enable"])
    requires_login = confirmed_login(items, login)
    authorization_enabled = (not frontend_only) and bool((config.get("authorization") or {}).get("enabled"))
    others = {n: c for n, c in data.get("contracts", {}).items() if n != request.target}
    existing_groups = merge_groups(others)
    # 单接口修订只向模型提供当前契约，其他契约留在服务端校验路由、标识和类型冲突。
    previous = original.get("group") or request.previous
    purposes = {item["name"]: item.get("purpose", "") for item in data["items"]}
    directory = [] if previous else [{"id": g["id"], "name": g["name"], "base_path": g["base_path"],
                  "schemas": g["schemas"],
                  "routes": [[e["id"], e["method"], e["path"], e["name"], purposes.get(e["name"]) or e.get("summary", "")]
                             for e in g["endpoints"]]}
                 for g in existing_groups]
    context = {
        "target": request.target, "kind": source["kind"], "items": items,
        "pages": data.get("pages", []), "inventory": items if previous else data["items"],
        "resources": composition_resources(resources), "directory": directory, "feedback": feedback,
        "history": history, "inferred": inferred,
        "requiresLogin": requires_login,
        "authorization": _endpoint_authorization_context(
            state, items, authorization_enabled=authorization_enabled,
        ),
    }
    # 未选资源的纯计算或后续补充依赖场景，仍可按需求确定接口字段。
    requirements_only = source["kind"] == "compose" and not (source["tables"] or source["operations"])
    if requirements_only:
        context.update(requirementsOnly=True, relatedFields="" if previous else related_fields(data, items))
    if source["kind"] == "table":
        selected = {(t["sourceId"], t["table"]) for t in source["tables"]}
        context["tableDesigns"] = [{"table": p["table"], "description": p["description"]}
                                   for p in data.get("tablePlans", []) if (p["sourceId"], p["table"]) in selected]
    if previous:
        context["previous"] = {k: v for k, v in previous.items() if k != "entity_ids"}
    if frontend_only and expected_external is None:
        raise ValueError("所选外部 API 缺少方法或路径，请补充接口定义。")
    runiu = next((row for row in resources if row.get("runiuRelatedKey")), None) if source["kind"] == "external" else None
    # 配置关闭后不能继续用已绑定的模板操作，也不能把它当成普通外部接口生成。
    if runiu and not runiu_enabled:
        return {"source": source, "problemKind": "unmatched", "question": "当前应用配置不支持所选操作，请重新选择数据来源。"}
    if required and not runiu:
        return {"source": source, "question": "当前操作需要联动孺牛，请选择已登记的孺牛 API。"}
    if requirements_only:
        rules = REQUIREMENT_RULES
    else:
        rules = "" if frontend_only else source_instructions(source)
    # 已选来源直接核对，回答和重新选源均使用当前结构，不复用上一轮结论。
    analysis = analyze_feasibility(
        context, state=state, runiu=bool(runiu),
        frontend_only=frontend_only, stamp=review_stamp, data=data,
    )
    if not isinstance(analysis, Feasible):
        if changes:
            analysis.update(proposal=request.proposal, changes=changes)
        return {"source": source, **analysis}
    # 正式需求全文继续绑定澄清指纹；模型只取清单用途之外的约束。
    context["requirements"] = feasibility_requirements(
        state, items, revision=bool(previous or feedback or history or requirements_only),
    )
    context["runiu"] = bool(runiu)
    page_slug = ""
    if runiu:
        page_id = items[0]["pageId"]
        page = next((row for row in context["pages"] if row["pageId"] == page_id), {})
        page_slug = _runiu_slug((page.get("path") or "").rstrip("/").rsplit("/", 1)[-1]) or _runiu_slug(page_id)
        rules = ("## 孺牛模板联动\n"
                  "本接口调用已登记的孺牛流程。为每个已登记请求字段定义唯一应用入参，"
                  "应用字段用与原字段同义的小驼峰，使用字段描述及需求确定类型。"
                  "应用接口使用 POST 和固定前缀 /api/runiu。按使用页面名称翻译为英文小写短横线路径段，"
                  "例如「应用上线」使用 /api/runiu/app-online。首次生成时参考目录中的路径、名称及用途，"
                  "已有路径表达相近业务时直接给出同一个基础路径，例如 /api/runiu/submit-homework，"
                  "无论该接口是否为孺牛。由平台确定性追加 /new 直至路径可用。"
                  "不要沿用上一版不符合当前规则的路径，也不要复制孺牛来源路径 /。"
                  "孺牛 HTTP 响应使用统一格式 returnCode、errorMsg、body，业务体恒为 null。"
                  "仅生成请求和接口身份，响应体和错误码两列留空，不输出错误码章节。"
                  "此规则优先于通用写操作响应规则。"
                  "工单由模板持久化，禁止创建实体、改写流程 Key 或虚构字段。")
    prompt = contract_prompt(context, rules, frontend_only=frontend_only)

    def check(raw: str, retry: bool) -> dict:
        """只重新编译本接口，沿用同一批已确认来源、授权和其他接口。"""
        body = unwrap_markdown(raw.strip())[0].strip()
        # 业务增量只随本轮草稿传给界面，不进入正式契约正文和结构化索引。
        impact = re.search(r"(?m)^<!--\s*需求增量：[ \t]*([^\r\n]+?)\s*-->\s*\Z", body)
        if impact:
            body = body[:impact.start()].rstrip()
        record = parse_contract_markdown(
            body, request.target, login,
            requires_login=requires_login, expected_external=expected_external, runiu_generation=bool(runiu),
            runiu_page_slug=page_slug, existing_groups=existing_groups,
        )
        if frontend_only and expected_external is not None and record["group"].get("base_path") == "/":
            # 纯前端单段外部 API 若被模型写为根路径 /，按其前导静态路径段归一化并同步重写 Markdown。
            normalized_base = default_frontend_base_path(expected_external["path"])
            if normalized_base != "/":
                from app.workspace.technical_plan_source import render_single_contract

                updated_group = {**record["group"], "base_path": normalized_base}
                record = parse_contract_markdown(
                    render_single_contract(updated_group),
                    request.target,
                    login,
                    requires_login=requires_login,
                    expected_external=expected_external,
                )
        if retry:
            group = record["group"]
            unrelated = group["schemas"].keys() - _referenced_schemas(group, include_response=True).keys()
            if unrelated:
                raise ValueError("修复稿包含当前接口未引用的类型：" + "、".join(sorted(unrelated)))
        check_inferred(record["group"], inferred)
        if runiu:
            group = record["group"]
            try:
                runiu_mapping_draft(group, group["endpoints"][0], runiu)
            except ValueError as exc:
                return {"source": source, "question": str(exc), "problemKind": "gap"}
        record["fingerprint"] = stamp
        merge_groups({**others, request.target: record})
        if changes:
            record["proposal"] = request.proposal
            record["changes"] = changes
        result = {"contract": record, "source": source}
        if previous and impact:
            result["requirementAddition"] = impact.group(1).strip()[:1000]
        return result

    def repair(raw, error, facts, invoke):
        """混入多个接口时单独改接口表会留下悬空参数，使用原有的一次纠错额度重发完整契约。"""
        if isinstance(error, MultipleEndpointsError):
            return None
        return repair_markdown(raw, error, facts, invoke)

    return generate_checked(prompt, check, repair=repair,
                            context=lambda raw: contract_repair_context(context, raw, frontend_only=frontend_only))


def confirm_one(state: dict, data: dict, answer: dict) -> dict:
    """单接口抽屉只提交目标行，其他行的来源以服务端保存内容为准。"""
    from pydantic import Field
    from app.services.planning_contract_confirmation import apply_contracts
    from app.services.technical_planning_inputs import InputModel

    class Confirmation(InputModel):
        """同一接口出现在多页时，目标行应具有完全相同的来源。"""

        step: int
        target: str = Field(min_length=1, max_length=128)
        contract: dict
        sources: list[Resource | None] = Field(max_length=160)
        usage: str = Field(max_length=1000)

    payload = Confirmation.model_validate(answer)
    approved_draft = False
    if state.get("active_thread_id"):
        from app.workspace.planning_contract_drafts import batch_store

        with batch_store(state) as batch:
            row = batch.entries.get(payload.target)
            if row and (row.execution or row.status != "ready" or row.contract != payload.contract):
                raise ValueError("该接口有待处理的问题或新的生成结果，请刷新进度后查看。")
            approved_draft = row is not None
    # 未绑定工作区预览的提交没有字段推断授权。
    if not approved_draft and "【推断生成】" in str(payload.contract.get("markdown", "")):
        raise ValueError("请先核对推断字段并通过工作区预览确认契约。")
    if len(payload.sources) != len(data["items"]):
        raise ValueError("接口清单已变化，请重新确认。")
    selected = None
    for item, source in zip(data["items"], payload.sources, strict=True):
        if item["name"] != payload.target:
            continue
        if not source:
            raise ValueError("请选择当前接口来源。")
        ref = source.model_dump()
        ref["tables"].sort(key=lambda t: (t["sourceId"], t["table"]))
        if selected is not None and selected != ref:
            raise ValueError("共用接口必须使用相同来源。")
        selected = ref
    if selected is None:
        raise ValueError("接口清单已变化，请重新确认。")
    return apply_contracts(state, data, {payload.target: {"source": selected, "contract": payload.contract}}, payload.usage)


def verify_contracts(data: dict, resources: list, *, login: bool, frontend_only: bool = False,
                     state: dict | None = None) -> list:
    """按本次选中的清单核对正文和真实结构，再与已有契约一起校验路由和类型。"""
    records = data.get("contracts", {})
    for name in dict.fromkeys(i["name"] for i in data["items"]):
        items = [i for i in data["items"] if i["name"] == name]
        source = data["sources"][data["items"].index(items[0])]
        if frontend_only and (not isinstance(source, dict) or source.get("kind") != "external"):
            raise ValueError(f"纯前端模式仅支持外部 API，「{name}」请返回数据来源重新选择。")
        scoped_resources = [r for r in resources if name in r["apis"]]
        basis = data.get("inventoryBasis", {}).get("contracts", {}).get(name)
        stamp = fingerprint(items, source, scoped_resources, state=state, basis=basis)
        record = records.get(name, {})
        if record.get("fingerprint") != stamp:
            raise ValueError(f"「{name}」尚未确认或来源、需求发生变化，请重新生成契约。")
        expected_external = expected_external_spec(scoped_resources, source, frontend_only=frontend_only)
        if frontend_only and expected_external is None:
            raise ValueError(f"「{name}」所选外部 API 缺少方法或路径，请补充接口定义。")
        if not isinstance(record.get("markdown"), str) or not record["markdown"].strip():
            raise ValueError(f"「{name}」缺少契约预览，请重新生成。")
        try:
            compiled = parse_contract_markdown(
                record["markdown"], name, login, requires_login=confirmed_login(items, login),
                expected_external=expected_external,
            )
        except ValueError as exc:
            raise ValueError(f"「{name}」契约正文无效，{exc}") from exc
        if compiled != {key: value for key, value in record.items() if key != "fingerprint"}:
            raise ValueError(f"「{name}」的 Markdown 正文与契约索引不一致，请重新确认。")
        if any(resource.get("runiuRelatedKey") for resource in scoped_resources):
            group = compiled["group"]
            endpoint = group["endpoints"][0]
            if (endpoint["method"] != "POST" or group["base_path"] != RUNIU_API_BASE_PATH or not
                    re.fullmatch(re.escape(RUNIU_API_BASE_PATH) + r"/[a-z0-9]+(?:-[a-z0-9]+)*(?:/new)*", endpoint["path"])):
                raise ValueError(f"「{name}」缺少有效的孺牛应用业务路径，请重新生成契约。")
            if endpoint["response_schema_ref"] is not None or endpoint["error_codes"] != [RUNIU_FAILURE_CODE]:
                raise ValueError(f"「{name}」必须使用固定孺牛响应，请重新生成契约。")
        if frontend_only:
            check_inferred(compiled["group"], set())
    return merge_groups(records)

"""大 Contract 的内部 Schema 目录、字段组和接口批次提示词。"""

import json

from app.agents.main.technical_plan_feedback import technical_plan_feedback_prompt
from app.agents.main.technical_plan_generation_prompts import (
    API_RECORD_IDENTITY_RULE, API_SCHEMA_RULES, CONTRACT_RULES, FIELD_RULES, MARKDOWN_RULES,
    LIST_QUERY_RULE, WRITE_RESPONSE_RULE, markdown_opening,
    RUNIU_API_RULE, scoped_runiu_integrations,
)
from app.agents.main.technical_plan_contract_batch_validation import schema_refs


def _context(requirement: dict, catalog: dict, spec: dict, endpoint_ids: set | None = None) -> str:
    """只投射本业务 Contract 所需实体、产品事实和公开登录能力。"""

    pages = [{key: page[key] for key in ("pageId", "goal", "information_items", "actions") if key in page}
        for page in requirement["confirmed_product_plan"].get("pages", []) if page["pageId"] in spec["page_ids"]]
    if endpoint_ids is not None:
        # 接口批次只读取关联动作，防止模型被整页动作诱导重新展开整个 Contract。
        slots = {(binding["pageId"], binding["actionId"]) for binding in catalog["action_bindings"]
            if binding["endpointId"] in endpoint_ids}
        pages = [{**page, "actions": [action for action in page.get("actions", [])
            if (page["pageId"], action["actionId"]) in slots]} for page in pages]
    rules = MARKDOWN_RULES + API_SCHEMA_RULES + API_RECORD_IDENTITY_RULE + LIST_QUERY_RULE + WRITE_RESPONSE_RULE
    integrations = scoped_runiu_integrations(requirement, pages)
    if integrations:
        rules += RUNIU_API_RULE
    return rules + "\n" + json.dumps({
        "external_integrations": integrations,
        "contract": {key: spec[key] for key in ("id", "name", "entity_ids", "base_path")},
        "entities": [entity for entity in catalog["entities"] if entity["id"] in spec["entity_ids"]],
        "pages": pages, "authentication_enabled": bool((requirement.get("application_config") or {}).get("auth", {}).get("enable")),
    }, ensure_ascii=False) + "\n" + technical_plan_feedback_prompt(requirement)


def schema_plan_prompt(requirement: dict, catalog: dict, spec: dict) -> str:
    """先固定共享 Schema 名称和字段所有权，目录不展开每个属性的定义。"""

    return ("生成阶段：contract_schema_plan（同一 Contract 的内部 Schema 目录）。\n"
        + _context(requirement, catalog, spec)
        + "只写两张 Markdown 表，不展开属性定义。类型名用字母开头的字母数字下划线。"
        "字段、必填字段、引用分别用逗号分隔，没有写无。必填字段仅列请求体必填属性。"
        "引用列必须包含所有直接引用，包括嵌套、数组元素和联合类型分支。后续字段批次按此冻结目录生成。"
        "同一类型只声明一次。对象写 object，非对象可写基础类型或 Item[]，此时字段与必填字段写无。"
        "接口引用表必须完整且仅覆盖以下接口，没有请求体写无，非 DELETE 必须有响应。\n"
        "#### 类型目录\n\n| 类型名 | 类型 | 字段 | 必填字段 | 引用 |\n| --- | --- | --- | --- | --- |\n"
        "| OrderOutput | object | code, items | 无 | Item |\n| Item | object | name | 无 | 无 |\n\n"
        "#### 接口引用\n\n| 接口 | 请求体 | 响应体 |\n| --- | --- | --- |\n| orders.read | 无 | OrderOutput |\n\n"
        "实体响应以已声明字段为准，不自动补充未声明的创建时间、更新时间或操作者等审计字段。"
        "响应必须覆盖 ProductPlan information_items 要展示的数据。关联记录的编号、名称等展示投影可以是只读传输字段，"
        "不必伪造成当前实体字段；页面要展示名称时，直接提供名称。"
        "应在当前读取响应中提供必要展示字段，或明确复用页面初始加载的其他读取；弹窗选择接口不能冒充初始展示数据来源。"
        "需要从列表选择记录时，列表项 Schema 应包含后续操作所需的记录标识。"
        "禁止跨 Contract 引用。只读冻结接口目录：" + json.dumps(spec["endpoints"], ensure_ascii=False)
        + markdown_opening(group_login=bool((requirement.get("application_config") or {}).get("auth", {}).get("enable"))))


def schema_fields_prompt(requirement: dict, catalog: dict, spec: dict, plan: dict, schema: dict, fields: list[str]) -> str:
    """为一个对象生成指定属性组，共享引用和必填性均由目录固定。"""

    return ("生成阶段：contract_schema_fields（同一 Schema 的字段组）。\n" + _context(requirement, catalog, spec)
        + FIELD_RULES
        + "只返回一张 Markdown 字段表，完整且仅包含当前 fields。所属对象统一填 schema.name。"
        "必填性已冻结，无需必填列。使用 registry 中的类型名。若 schema.references 漏登记共享对象，"
        "仍填写真实类型名，由平台回到类型目录修正，禁止内联绕过。\n\n"
        "| 所属对象 | 字段 | 类型 | 说明 |\n| --- | --- | --- | --- |\n| OrderOutput | items | Item[] | 订单明细 |\n\n"
        + json.dumps({"schema": schema, "fields": fields,
            "registry": [{"name": item["name"], "base": item["base"], "fields": item["fields"]} for item in plan["schemas"]]}, ensure_ascii=False)
        + "\n以上是只读输入。首行直接写字段表头，至少包含所属对象、字段、类型。不要添加标题或导语。")


def endpoint_batch_prompt(requirement: dict, catalog: dict, spec: dict, plan: dict, schemas: dict, endpoints: list) -> str:
    """只展开当前接口及其 Schema 引用闭包，禁止重复生成或覆盖 Schema。"""

    ids = {endpoint["id"] for endpoint in endpoints}
    refs = [item for item in plan["endpoint_refs"] if item["endpointId"] in ids]
    needed = {item[key] for item in refs for key in ("request_schema_ref", "response_schema_ref") if item[key]}
    pending = list(needed)
    while pending:
        name = pending.pop()
        for child in schema_refs(schemas[name]) - needed:
            needed.add(child)
            pending.append(child)
    boundary = (f"本次只生成 {len(endpoints)} 个接口，返回的接口 ID 集合必须恰好为："
        + json.dumps([endpoint["id"] for endpoint in endpoints], ensure_ascii=False) + "。\n")
    rules = (boundary + CONTRACT_RULES + FIELD_RULES
        + "沿用 endpoint_refs 的冻结请求与响应引用，由平台自动填入，不输出请求体、响应体或类型目录。\n")
    context = {
        "endpoints": endpoints,
        "endpoint_refs": refs,
        "authentication": plan["authentication"],
        "schemas": {name: schemas[name] for name in schemas if name in needed},
    }
    return (
        "生成阶段：contract_endpoints（同一 Contract 的接口批次）。\n"
        + rules
        + "\n共享规则与业务上下文\n"
        + _context(requirement, catalog, spec, ids)
        + "\n当前批次的只读输入\n"
        + json.dumps(context, ensure_ascii=False)
        + "\n以上目录和 Schema 仅用于读取，严禁原样回传。"
        "只写当前批次的接口 Markdown。\n"
        + boundary
        + markdown_opening(endpoints[0])
    )

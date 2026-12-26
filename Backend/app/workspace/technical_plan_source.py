"""技术规划原稿的单向编译。解析函数不接收既有规划、验收索引或表格模板。"""

from app.agents.main.technical_plan_line_errors import PlanLineError, at_row, unique_rows
from app.agents.main.technical_plan_markdown_fields import flag, names, optional_id
from app.workspace.technical_plan_tables import MISSING, Tables, read_schemas, schema_row, table


ARCHITECTURE = {"前端": "frontend", "后端": "backend", "数据": "data"}
SINGLE_GROUP_COLUMNS = "标识 名称 路径前缀"
SINGLE_ENDPOINT_COLUMNS = "接口 名称 方法 路径 请求体 响应体 错误码 说明"


def _unique(rows: list[dict], key: str) -> list[dict]:
    """稳定身份由原文提供，拒绝空值和重复记录。"""
    ids = [row[key] for row in rows]
    if not all(ids) or len(set(ids)) != len(ids):
        raise ValueError(f"{key}为空或重复。")
    return rows


def entity_field(item: dict) -> dict:
    """按原行检查字段，供正式编译和失败后的逐行诊断共用。"""
    with at_row(item):
        field = {"name": item["字段"], "label": item["名称"], "type": item["类型"],
                 "required": flag(item["必填"], "必填"), "description": item["说明"]}
        raw = item.get("枚举值", "")
        if field["type"] == "enum":
            values = names(raw, identifiers=False)
            if not values:
                raise ValueError(f"枚举字段 {item['字段']} 缺少枚举值。")
            field["enum_values"] = values
        elif raw not in {"", "无", MISSING}:
            raise ValueError("只有枚举字段才能填写枚举值。")
        return field


def read_entity_fields(doc: Tables, title: str, entity_name: str = "") -> list[dict]:
    """整篇和分段生成共用字段表的必填、枚举及重复字段检查。"""
    fields = doc.rows(title, "字段 名称 类型 必填 说明", optional={"枚举值"}, required=True, entity_name=entity_name)
    return [entity_field(item) for item in unique_rows(fields, "字段")]


def _entities(doc: Tables) -> list[dict]:
    """从目录和字段表还原实体，物理表名在业务编译后按配置绑定。"""
    entities = []
    rows = doc.rows("实体", "标识 名称 说明", optional={"模块"}, required=True)
    for row in unique_rows(rows, "标识"):
        entity = {"id": row["标识"], "name": row["名称"], "description": row["说明"], "fields": []}
        if row.get("模块"):
            entity["module_id"] = row["模块"]
        entity["fields"] = read_entity_fields(doc, "实体字段 " + entity["id"], entity["name"])
        entities.append(entity)
    return entities


def read_contract(doc: Tables, row: dict, endpoint_rows: list, *, standalone: bool = False,
                  requires_login: bool = False) -> dict:
    """编译一个独立接口分组，全局身份仍由调用者统一核验。"""
    with at_row(row):
        group = {"id": row["标识"], "name": row["名称"], "base_path": row["路径前缀"],
                 "entity_ids": [] if standalone else names(optional_id(row["关联实体"])), "endpoints": [],
                 "authentication": {"required": False if standalone else flag(row["需要登录"], "需要登录")}}
    columns = SINGLE_ENDPOINT_COLUMNS if standalone else "接口 名称 方法 路径 请求体 响应体 需要登录 错误码 说明"
    rows = doc.rows("接口 " + group["id"], columns, required=True)
    endpoint_rows.extend(rows)
    for item in unique_rows(rows, "接口"):
        with at_row(item):
            group["endpoints"].append({
                "id": item["接口"], "name": item["名称"], "method": item["方法"], "path": item["路径"],
                "summary": item["说明"], "parameters": [], "error_codes": names(item["错误码"]),
                "request_schema_ref": optional_id(item["请求体"]) or None,
                "response_schema_ref": optional_id(item["响应体"]) or None,
                "authentication": {"required": requires_login if standalone else flag(item["需要登录"], "需要登录")},
            })
    read_schemas(doc, group, single_type=standalone)
    return group


def _contracts(doc: Tables, *, standalone: bool = False, requires_login: bool = False) -> list[dict]:
    """先建接口目录，再按同组引用挂接参数与数据类型。"""
    endpoint_rows = []
    # 单接口预览只解析业务契约，正式规划原文仍按完整章节校验。
    columns = SINGLE_GROUP_COLUMNS if standalone else "标识 名称 路径前缀 关联实体 需要登录"
    groups = doc.rows("接口分组", columns, required=True)
    contracts = [read_contract(doc, row, endpoint_rows, standalone=standalone, requires_login=requires_login)
                 for row in unique_rows(groups, "标识")]
    unique_rows(endpoint_rows, "接口")
    return contracts


def _pages(doc: Tables) -> list[dict]:
    """无接口页面用「无」显式登记，组合步骤按原稿顺序绑定。"""
    pages = []
    for title in list(doc.pending):
        if not title.startswith("页面依赖 "):
            continue
        pid = title.removeprefix("页面依赖 ")
        deps = doc.rows(title, "接口 首屏加载 用途 调用时机")
        references = {"endpoint_dependencies": []}
        for dep in unique_rows(deps, "接口"):
            with at_row(dep):
                references["endpoint_dependencies"].append({
                    "endpoint_id": dep["接口"], "required_for_initial_load": flag(dep["首屏加载"], "首屏加载"),
                    "usage": dep["用途"], "trigger": dep["调用时机"],
                })
        actions = {}
        rows = doc.rows("页面操作 " + pid, "操作 步骤 接口")
        for row in rows:
            aid, step, eid = row["操作"], optional_id(row["步骤"]), row["接口"]
            if not aid or not eid:
                raise PlanLineError(f"页面 {pid} 的操作和接口不能为空。", row.number)
            action = actions.setdefault(aid, {"actionId": aid})
            if "endpointId" in action or (not step and "stepBindings" in action):
                # 一次提供同一动作涉及的所有行，不能把中间的其他操作一起交给模型。
                lines = [item.number for item in rows if item["操作"] == aid]
                raise PlanLineError(f"页面操作重复或混用了直接调用和组合步骤：{aid}", *lines, duplicate=True)
            if step and any(item["stepId"] == step for item in action.get("stepBindings", [])):
                lines = [item.number for item in rows if item["操作"] == aid and item["步骤"] == step]
                raise PlanLineError(f"页面操作 {aid} 的步骤 {step} 重复。", *lines, duplicate=True)
            if step:
                action.setdefault("stepBindings", []).append({"stepId": step, "endpointId": eid})
            else:
                action["endpointId"] = eid
        references["action_implementations"] = list(actions.values())
        pages.append({"pageId": pid, "references": references})
    return _unique(pages, "pageId")


def parse_source(text: str, *, prefix: str = "") -> dict:
    """编译四段可编辑事实，不从 JSON 复制任何字段、类型或页面。"""
    doc = Tables(text, prefix=prefix)
    arch = {}
    for row in unique_rows(doc.rows("架构", "范围 说明", required=True), "范围"):
        if row["范围"] not in ARCHITECTURE:
            raise ValueError("架构范围只能为前端、后端或数据。")
        arch[ARCHITECTURE[row["范围"]]] = row["说明"]
    plan = {"architecture": arch, "entities": _entities(doc), "api_contracts": _contracts(doc), "pages": _pages(doc)}
    doc.finish()
    return plan


def preamble(arch: dict) -> str:
    """生成平台提供的固定架构开头，模型只需提供后面的原文。"""
    return "# 技术规划\n\n" + table("架构", [
        {"范围": name, "说明": arch[key]} for name, key in ARCHITECTURE.items() if key in arch
    ]) + "\n\n"


def _yes(value) -> str:
    """输出可读的布尔列。"""
    return "是" if value else "否"


def _contract_tables(group: dict, *, standalone: bool = False) -> list[str]:
    """截断后分段组装原稿，数组和联合类型复用同一套字段语法。"""
    gid = group["id"]
    endpoints = group.get("endpoints", [])
    rows = [{"接口": e["id"], "名称": e.get("name", ""), "方法": e.get("method", ""), "路径": e.get("path", ""),
             "请求体": e.get("request_schema_ref"), "响应体": e.get("response_schema_ref"),
             **({} if standalone else {"需要登录": _yes((e.get("authentication") or {}).get("required"))}),
             "错误码": e.get("error_codes", []), "说明": e.get("summary", "")} for e in endpoints]
    sections = [table("接口 " + gid, rows)]
    params = [{"接口": e["id"], "位置": p["in"], "参数": p["name"], **schema_row(p["schema"], p.get("required"))}
              for e in endpoints for p in e.get("parameters", [])]
    if params:
        sections.append(table("请求参数 " + gid, params))
    if group.get("schemas"):
        sections.append(render_contract_types(group))
    return sections


def render_contract_types(group: dict) -> str:
    """契约正文与生成提示共用同一份类型表，保留字段引用和约束。"""
    fields = []
    for owner, definition in group["schemas"].items():
        if props := definition.get("properties"):
            for name, schema in props.items():
                fields.append({"所属对象": owner, "字段": name, **schema_row(schema, name in definition.get("required", []))})
        else:
            fields.append({"所属对象": owner, "字段": MISSING, **schema_row(definition, False)})
    return table("数据类型 " + group["id"], fields)


def render_single_contract(group: dict) -> str:
    """将结构化契约投影成单接口表格，鉴权仅保留在内部索引中。"""
    summary = table("接口分组", [{"标识": group["id"], "名称": group["name"], "路径前缀": group["base_path"]}])
    return "\n\n".join([summary, *_contract_tables(group, standalone=True)])


def render_source(plan: dict) -> str:
    """仅用于从分段结果组装首份原文，已存在的原文不经过本函数重新排版。"""
    entities, groups = plan.get("entities", []), plan.get("api_contracts", [])
    sections = [table("实体", [{"标识": e["id"], "名称": e.get("name", ""), "说明": e.get("description", ""),
                                  **({"模块": e["module_id"]} if e.get("module_id") else {})} for e in entities])]
    for entity in entities:
        sections.append(table("实体字段 " + entity["id"], [
            {"字段": f["name"], "名称": f.get("label", ""), "类型": f.get("type", ""),
             "必填": _yes(f.get("required")), "枚举值": f.get("enum_values", []), "说明": f.get("description", "")}
            for f in entity.get("fields", [])]))
    sections.append(table("接口分组", [
        {"标识": g["id"], "名称": g.get("name", ""), "路径前缀": g.get("base_path", ""),
         "关联实体": g.get("entity_ids", []), "需要登录": _yes((g.get("authentication") or {}).get("required"))}
        for g in groups]))
    for group in groups:
        sections.extend(_contract_tables(group))
    for page in plan.get("pages", []):
        pid, refs = page["pageId"], page.get("references", {})
        sections.append(table("页面依赖 " + pid, [
            {"接口": d["endpoint_id"], "首屏加载": _yes(d.get("required_for_initial_load")),
             "用途": d.get("usage", ""), "调用时机": d.get("trigger", "")}
            for d in refs.get("endpoint_dependencies", [])]))
        actions = [{"操作": a["actionId"], "步骤": step.get("stepId", ""), "接口": step["endpointId"]}
                   for a in refs.get("action_implementations", []) for step in a.get("stepBindings", [a])]
        if actions:
            sections.append(table("页面操作 " + pid, actions))
    return preamble(plan.get("architecture", {})) + "\n\n".join(sections) + "\n"

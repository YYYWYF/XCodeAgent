"""按统一分类展示后端任务使用的端点事实。"""

import json
import re

from app.services.backend_business_schema import schema_lines, table_row
from app.services.backend_snapshot_table import database_snapshot_table
from app.services.runiu_endpoint import is_runiu_snapshot, runiu_request, runiu_snapshot


def _literal(value):
    """保留合同值的类型和结构，避免字符串与布尔值等发生混淆。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _value_cells(right):
    """将已配置右值分成来源类别、字段或值、来源值类型三列。"""
    locations = {"request_body": "请求体字段", "path": "路径参数", "query": "查询参数", "header": "请求头"}
    types = {str: "string", bool: "boolean", int: "integer", float: "number", list: "array", dict: "object", type(None): "null"}
    if right["kind"] == "endpoint":
        field = right["endpointField"]
        return locations.get(field["location"], field["location"]), field["path"], field["type"]
    if right["kind"] == "fixed":
        value = right.get("value")
        return "固定值", _literal(value), types[type(value)]
    description = right["businessDescription"]
    if right.get("endpointFields"):
        description += "；接口依赖 " + _literal([
            f"{item['location']}.{item['path']}" for item in right["endpointFields"]
        ])
    if right.get("builtinFields"):
        description += "；内置依赖 " + _literal(right["builtinFields"])
    origin = {"endpoint": "接口字段规则", "builtin": "内置字段规则"}.get(right.get("origin"), "业务规则")
    return origin, description, "未声明"


def _binding_header(target):
    """为各类绑定生成相同的四列表头。"""
    return [target + " | 来源类型 | 来源字段或值 | 来源值类型", "--- | --- | --- | ---"]


def _query_group(query):
    """保留嵌套条件和重复列，按表限定列名，避免逐条重复整份字段元数据。"""
    parts = []
    for item in query["items"]:
        if item["kind"] == "group":
            parts.append(_query_group(item))
            continue
        condition = {"列": item["table"] + "." + item["column"], "运算符": item["operator"]}
        right = item.get("right")
        if right and right["kind"] == "fixed":
            condition["固定值"] = right["value"]
        elif right:
            origin, value, kind = _value_cells(right)
            condition[origin] = value
            if kind != "未声明":
                condition["类型"] = kind
        parts.append(condition)
    return {query["join"].upper(): parts}


def _write_rows(writes):
    """按目标列展示数据库写入绑定。"""
    rows = _binding_header("目标列")
    targets = {(w.get("sourceId"), w.get("schema"), w.get("table")) for w in writes}
    for write in writes:
        right = write["right"]
        target = write["column"]
        if len(targets) > 1:
            target = ".".join(filter(None, (write.get("sourceId"), write.get("schema"), write.get("table"), target)))
        rows.append(table_row((target, *_value_cells(right))))
    return rows


def _parameter_line(parameter):
    """将一个 HTTP 参数显示成一行，保留位置、类型及其余约束。"""
    data = dict(parameter)
    raw_schema = data.pop("schema", {})
    schema = dict(raw_schema) if isinstance(raw_schema, dict) else {"schema": raw_schema}
    location = data.pop("in", "")
    name = data.pop("name", "")
    kind = schema.pop("type", data.pop("type", None))
    required = data.pop("required", None)
    parts = [location, name, kind if isinstance(kind, str) else _literal(kind) if kind else "",
             {True: "必填", False: "可选"}.get(required, "")]
    for attributes in (schema, data):
        description = attributes.pop("description", "")
        if description:
            parts.append(description)
        if attributes:
            parts.append(_literal(attributes))
    return " · ".join(filter(None, parts))


def _external_operation(snapshot):
    """按上游操作展示一次身份与完整传输签名，字段展开索引已包含在原始结构中。"""
    details = snapshot["details"]
    operation = dict(details["operation"])
    identity = (snapshot["sourceId"], details.get("directoryId"), operation.pop("id", None))
    lines = ["上游：" + " · ".join(filter(None, (snapshot.get("name"), *identity))),
             "操作：" + " ".join(filter(None, (operation.pop("method", ""), operation.pop("path", ""),
                                                operation.pop("name", ""))))]
    for key, title in (("pathParameters", "路径参数"), ("queryParameters", "查询参数"), ("headers", "请求头")):
        for parameter in operation.pop(key, []):
            lines.append(title + "：" + _parameter_line(parameter))
    for key, title in (("requestStructure", "上游请求体"), ("responseStructure", "上游响应体")):
        schema = operation.pop(key, None)
        if schema is not None:
            lines.extend([title, *schema_lines(schema)])
    extra = {key: value for key, value in operation.items() if value != ""}
    if extra:
        lines.append("操作属性：" + _literal(extra))
    return lines


def _external_field(field, binding):
    """在已选操作内简写字段；引用其他上游时保留其身份。"""
    keys = ("sourceId", "directoryId", "operationId")
    name = f"{field['section']}.{field['path']}"
    if any(field.get(key) != binding.get(key) for key in keys):
        return "/".join(field[key] for key in keys) + " " + name
    return name


def _mapping_row(mapping, binding):
    """将接口字段的取值规则整理成行，保留复合处理的来源、依赖与转换说明。"""
    endpoint_field = mapping["endpointField"]
    target = endpoint_field["path"]
    if endpoint_field["side"] == "request":
        target = endpoint_field["location"] + "." + target
    if mapping["mappingType"] == "value_mapping":
        right = mapping["right"]
        return table_row((target, *_value_cells(right)))
    if mapping["mappingType"] == "business_description":
        return table_row((target, "业务说明", mapping["businessDescription"], "未声明"))
    sources = mapping["sourceFields"]
    if (mapping["processingType"] == "direct" and len(sources) == 1
            and not mapping.get("endpointFields") and not mapping.get("builtinFields")):
        field = sources[0]
        if field["sourceType"] == "database":
            name = ".".join(filter(None, (field["sourceId"], field.get("schema"), field["table"], field["column"])))
            origin = "数据库列"
        elif field["sourceType"] == "external_api":
            name, origin = _external_field(field, binding), "上游字段"
        else:
            name, origin = field["path"], "静态字段"
        cells = origin, name, field["type"]
    else:
        details = {k: v for k, v in mapping.items()
                   if k not in {"endpointField", "mappingType"}}
        cells = "组合或转换规则", _literal(details), "、".join(field["type"] for field in sources)
    return table_row((target, *cells))


def endpoint_fact_lines(design, *, route=False):
    """按同一组栏目展示一个接口；只有路由任务展示 HTTP 绑定与认证。"""
    endpoint = design.get("endpointContract", {})
    identity = design.get("endpointId") or endpoint.get("id")
    lines = ["## 接口 " + " · ".join(filter(None, (identity, endpoint.get("name"))))]
    descriptions = []
    composing = design.get("composition") is not None
    for source in (None if composing else design.get("implementationDescription"), endpoint.get("summary") if not route else None):
        if source:
            descriptions.extend(part.strip() for part in re.split(r"(?<=[。！？])", source) if part.strip())
    if descriptions:
        lines.append("业务说明：" + "".join(dict.fromkeys(descriptions)))
    if composing:
        # 编排中的重复步骤、缩进和先后顺序都具有业务意义，不参与普通说明的拆句去重。
        lines.extend(["### 业务编排（已确认）", design["implementationDescription"]])
        if not design.get("sourceSnapshots"):
            lines.append("纯业务计算，未选择数据表或外部 API。")
    if route:
        lines.append(f"路由：{endpoint['method']} {endpoint['path']}")
    bindings = []
    for key, title in (("request_schema_ref", "请求体"), ("response_schema_ref", "响应体")):
        if endpoint.get(key):
            bindings.append(title + "：" + endpoint[key])
    if endpoint.get("parameters"):
        bindings.extend("请求参数：" + _parameter_line(parameter) for parameter in endpoint["parameters"])
    elif route and not endpoint.get("request_schema_ref"):
        bindings.append("未声明请求参数或请求体。")
    if bindings:
        lines.extend(["### 请求与响应", *bindings])

    snapshots = design.get("sourceSnapshots", [])
    binding = design.get("sourceBinding") or {}
    runiu = runiu_snapshot(design)
    if snapshots or binding or design.get("databaseOperation"):
        lines.append("### 数据源")
        if design.get("databaseOperation"):
            lines.append("数据库操作：" + design["databaseOperation"])
        if binding.get("sourceType") == "static":
            lines.append("静态 JSON，执行时从本接口的 staticData 读取完整原值。")
        elif design.get("databaseJoins"):
            lines.append("联查主表：" + _literal(binding))
        elif binding and not snapshots:
            lines.append(_literal(binding))
        for snapshot in snapshots:
            if is_runiu_snapshot(snapshot):
                lines.append("孺牛模板服务 RuNiuApplicationService.createRuNiuTicket")
            elif snapshot.get("sourceType") == "external_api" and snapshot.get("details", {}).get("operation"):
                lines.extend(_external_operation(snapshot))
            else:
                lines.append(database_snapshot_table(snapshot) or _literal(snapshot))

    if design.get("databaseWrites"):
        lines.extend(["### 写入规则", *_write_rows(design["databaseWrites"])])
    if design.get("databaseJoins"):
        lines.extend(["### 联查方案", _literal(design["databaseJoins"])])
    if design.get("databaseQuery"):
        lines.extend(["### 查询规则", _literal(_query_group(design["databaseQuery"]))])

    if runiu:
        lines.extend(["### 孺牛关联 Key 和有序工单字段", _literal(runiu_request(design, runiu))])
    elif design.get("externalApiBindings"):
        lines.extend(["### 上游入参绑定", *_binding_header("目标上游参数")])
        for item in design["externalApiBindings"]:
            target = _external_field(item["externalField"], binding)
            lines.append(table_row((target, *_value_cells(item["right"]))))

    if route and endpoint.get("authentication"):
        auth = dict(endpoint["authentication"])
        lines.append("### 认证")
        if "required" in auth:
            lines.append("需要认证：" + ("是" if auth.pop("required") else "否"))
        if auth:
            lines.append(_literal(auth))
    for side, title, label in (("request", "请求字段绑定", "目标请求字段"),
                               ("response", "返回绑定", "目标响应字段")):
        mappings = [item for item in design.get("fieldMappings", [])
                    if item["endpointField"]["side"] == side]
        if mappings:
            lines.extend(["### " + title, *_binding_header(label)])
            lines.extend(_mapping_row(item, binding) for item in mappings)
    if not route and endpoint.get("error_codes"):
        lines.append("### 失败")
        lines.append("合同错误码：" + "、".join(endpoint["error_codes"]))
    return lines

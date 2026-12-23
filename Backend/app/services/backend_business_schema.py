"""为单接口业务规划选择并展示正式 DTO 定义。"""

from app.services.api_schema_refs import body_type_name
import json
from collections.abc import Mapping

from app.services.api_schema_refs import normalize_local_schema_ref


def _references(node):
    """枚举 Schema 内嵌的本地类型引用。"""
    if isinstance(node, Mapping):
        if isinstance(node.get("$ref"), str):
            yield node["$ref"]
        for key, child in node.items():
            if key in {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"} and isinstance(child, Mapping):
                for definition in child.values():
                    yield from _references(definition)
            elif key not in {"default", "example", "examples", "enum", "const"}:
                yield from _references(child)
    elif isinstance(node, (tuple, list)):
        for child in node:
            yield from _references(child)


def business_schema_selectors(contract, indexes, *, request_only=False):
    """只授权本批接口的请求、响应类型及其可达引用，循环和共享类型只读取一次。"""
    content = contract.content
    schemas = content.get("schemas", {})
    keys = ("request_schema_ref",) if request_only else ("request_schema_ref", "response_schema_ref")
    pending = [content["endpoints"][i].get(key) for i in indexes for key in keys]
    if request_only:
        for index in indexes:
            for parameter in content["endpoints"][index].get("parameters", ()):
                pending.extend(_references(parameter.get("schema", {})))
    selected = set()
    while pending:
        name = body_type_name(normalize_local_schema_ref(pending.pop(), contract_id=content["id"]))
        if name in schemas and name not in selected:
            selected.add(name)
            pending.extend(_references(schemas[name]))
    return {"/schemas/" + name.replace("~", "~0").replace("/", "~1") for name in selected}


def table_row(values):
    """转义表格分隔符并将多行值限制在单元格内。"""
    return " | ".join(str(value).replace("|", "\\|").replace("\r", "").replace("\n", "\\n") for value in values)


def schema_lines(schema):
    """逐字段展示正式定义，复杂结构和附加约束保留原始取值。"""
    def compact(value):
        """紧凑展示嵌套结构、枚举和显式空值。"""
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return [compact(schema)]
    lines = ["字段 | 类型 | 必填 | 含义及约束", "--- | --- | --- | ---"]
    for key, field in schema["properties"].items():
        field = dict(field) if isinstance(field, dict) else {"schema": field}
        kind = field.pop("type", None)
        description = field.pop("description", "")
        constraints = " ".join(part for part in (description, compact(field) if field else "") if part)
        lines.append(table_row((key, kind if isinstance(kind, str) else compact(kind) if kind else "见约束",
                                "是" if key in schema.get("required", []) else "否", constraints)))
    extra = {k: v for k, v in schema.items() if k not in {"required", "properties"} and (k, v) != ("type", "object")}
    if extra:
        lines.append("类型约束：" + compact(extra))
    return lines

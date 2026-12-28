"""将正式接口设计投影为 Business Agent 使用的紧凑只读输入。"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Any

from app.services.backend_mapping_sources import snapshot_key, source_key, validate_mapping_sources
from app.services.runiu_endpoint import is_runiu_snapshot, runiu_request, runiu_snapshot


def _sources(design: dict[str, Any]) -> tuple[dict[str, Any], dict[tuple[str, ...], str]]:
    """按经过核对的快照顺序分配别名，每张表或每个操作只展开一次。"""
    sources: dict[str, Any] = {}
    aliases: dict[tuple[str, ...], str] = {}
    binding = design.get("sourceBinding") or {}
    if binding.get("sourceType") == "static":
        aliases[source_key(binding)] = "static_1"
        sources["static_1"] = {"sourceType": "static", "data": deepcopy(design["staticData"])}
    counts = Counter()
    for snapshot in design.get("sourceSnapshots", ()):
        details = snapshot["details"]
        key = snapshot_key(snapshot)
        kind = key[0]
        counts[kind] += 1
        alias = f"{kind}_{counts[kind]}"
        aliases[key] = alias
        source = {"sourceType": kind, "sourceId": snapshot["sourceId"]}
        if snapshot.get("name"):
            source["name"] = snapshot["name"]
        if is_runiu_snapshot(snapshot):
            source.update({"sourceType": "runiu", "operationId": details["operation"]["id"]})
        elif kind == "external_api":
            source.update({"directoryId": details["directoryId"],
                           "connection": deepcopy(details.get("connection") or {}),
                           "operation": deepcopy(details["operation"])})
        else:
            source.update({"schema": details["schema"], "table": details["table"],
                           "columns": _columns(details.get("columns") or [])})
        sources[alias] = source
    return sources, aliases


def _columns(columns: list[Any]) -> dict[str, Any]:
    """将列名提升为键，只删除重复的必填标记和未设置的默认值。"""

    result = {}
    for column in columns:
        if not isinstance(column, dict):
            result[str(column)] = {}
            continue
        name = column.get("name") or column.get("column_name")
        result[str(name)] = {key: deepcopy(value) for key, value in column.items()
                             if key not in {"name", "column_name"}
                             and not (key == "required" and "nullable" in column)
                             and not (key == "defaultValue" and value is None)}
    return result


def _request(field: dict[str, Any]) -> str:
    """保留请求位置与完整字段路径，避免同名参数混淆。"""

    return f"{field['location']}.{field['path']}"


def _source_ref(field: dict[str, Any], aliases: dict[tuple[str, ...], str]) -> str:
    """直接映射和组合依赖都使用同一来源别名，根数组保留紧邻别名的 []。"""
    alias = aliases[source_key(field)]
    if field["sourceType"] == "static":
        path = field["path"]
        return f"{alias}{path}" if path.startswith("[]") else f"{alias}.{path}"
    path = field["column"] if field["sourceType"] == "database" else f"{field['section']}.{field['path']}"
    return f"{alias}.{path}"


def _business(rule: dict[str, Any], aliases: dict[tuple[str, ...], str]) -> dict[str, Any]:
    """保留规则声明的依赖，只传递内置字段名称，不读取或注入运行时值。"""

    dependencies = {}
    if rule.get("sourceFields"):
        dependencies["sources"] = [_source_ref(item, aliases) for item in rule["sourceFields"]]
    if rule.get("endpointFields"):
        dependencies["requests"] = [_request(item) for item in rule["endpointFields"]]
    if rule.get("builtinFields"):
        dependencies["builtins"] = list(rule["builtinFields"])
    return {"business": rule["businessDescription"],
            **({"dependencies": dependencies} if dependencies else {})}


def _value(rule: dict[str, Any], aliases: dict[tuple[str, ...], str]) -> dict[str, Any]:
    """压缩统一右值，同时保留固定值的原始类型。"""

    if rule["kind"] == "endpoint":
        return {"request": _request(rule["endpointField"])}
    if rule["kind"] == "fixed":
        return {"fixed": deepcopy(rule["value"])}
    return _business(rule, aliases)


def _query(query: dict[str, Any], aliases: dict[tuple[str, ...], str]) -> dict[str, Any]:
    """保留查询树分组、重复条件及运算符，仅压缩字段身份和右值。"""

    items = []
    for item in query.get("items") or []:
        if item.get("kind") == "group":
            items.append(_query(item, aliases))
        else:
            items.append({"column": _source_ref(item, aliases), "operator": item["operator"],
                          **({"value": _value(item["right"], aliases)} if item.get("right") else {})})
    return {"join": query.get("join", "and"), "items": items}


def business_api_design(design: dict[str, Any]) -> dict[str, Any]:
    """生成 Business 专用投影，不修改正式接口设计或其他阶段的输入。"""

    validate_mapping_sources(design)
    sources, aliases = _sources(design)
    result: dict[str, Any] = {"sources": sources}
    if design.get("composition") is not None:
        # 编排资源身份与完整来源快照配套使用，规则原文决定跨步骤取值，不合成普通字段映射。
        return {**result, "composition": deepcopy(design["composition"]),
                "implementationDescription": design["implementationDescription"]}
    if design.get("databaseOperation"):
        result["databaseOperation"] = design["databaseOperation"]
    if design.get("databaseJoins"):
        main = design["sourceBinding"]
        result["mainTable"] = aliases[source_key(main)]
        result["databaseJoins"] = [
            {"kind": join["kind"], "table": aliases[source_key({**main, "table": join["table"]})], "keys": [
                {"left": _source_ref({**main, "column": pair["mainColumn"]}, aliases),
                 "right": _source_ref({**main, "table": join["table"], "column": pair["right"]["column"]}, aliases)}
                for pair in join["keys"]]}
            for join in design["databaseJoins"]
        ]
    if design.get("databaseQuery"):
        result["databaseQuery"] = _query(design["databaseQuery"], aliases)
    writes: dict[str, dict[str, Any]] = {}
    for item in design.get("databaseWrites") or []:
        alias = aliases[source_key(item)]
        values = writes.setdefault(alias, {})
        if item["column"] in values:
            raise ValueError("Business 投影包含重复的数据库写入列。")
        values[item["column"]] = _value(item["right"], aliases)
    if writes:
        groups = [{"source": alias, "values": values} for alias, values in writes.items()]
        result["databaseWrites"] = groups[0] if len(groups) == 1 else groups
    if snapshot := runiu_snapshot(design):
        result["runiu"] = runiu_request(design, snapshot)
    elif design.get("externalApiBindings"):
        result["externalApiBindings"] = [
            {"target": _source_ref(item["externalField"], aliases), "value": _value(item["right"], aliases)}
            for item in design["externalApiBindings"]
        ]
    requests = {}
    responses = {}
    for item in design.get("fieldMappings") or []:
        # 请求字段可能在不同位置同名，也可能和返回字段同名；请求处理不产生响应赋值。
        field = item["endpointField"]
        is_request = field.get("side") == "request"
        mappings = requests if is_request else responses
        path = _request(field) if is_request else field["path"]
        if path in mappings:
            raise ValueError(f"Business 投影包含重复的字段绑定：{path}。")
        if item["mappingType"] == "value_mapping":
            mappings[path] = _value(item["right"], aliases)
        elif item.get("processingType") == "direct":
            mappings[path] = {"source": _source_ref(item["sourceFields"][0], aliases)}
        else:
            mappings[path] = _business(item, aliases)
    if requests:
        result["requestMappings"] = requests
    result["fieldMappings"] = responses
    if design.get("implementationDescription"):
        result["implementationDescription"] = design["implementationDescription"]
    return result

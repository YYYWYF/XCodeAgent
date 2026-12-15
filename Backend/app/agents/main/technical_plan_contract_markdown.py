"""将模型的接口 Markdown 编译为既有契约片段，随后仍执行正式校验。"""

import json
import re

from app.agents.main.technical_plan_contract_batch_validation import contract_body, schema_refs
from app.agents.main.technical_plan_line_errors import PlanLineError, at_row, unique_rows
from app.agents.main.technical_plan_markdown_fields import (
    NAME, OPTIONS, field_schema, field_type, flag, markdown_blocks, names, object_table, optional_id, plain, section_title,
    table_note, table_rows,
)


_SECTIONS = {"接口", "请求参数", "请求体", "响应体", "类型目录", "接口引用"}
_GROUP_LOGIN = re.compile(r"分组登录[：:]\s*(是|否|true|false)", re.IGNORECASE)


def _heading(node) -> str:
    """标题文字决定章节含义，正文和代码块不能充当标题。"""
    if node.type != "heading":
        raise ValueError(f"第 {node.map[0]+1} 行正文或表格缺少所属章节，请先写接口或对应的表格标题。")
    return section_title(node.children[0].content)


def _section_name(node) -> str:
    """从标题中取章节名，保留 ID、名称和类型供后续严格校验。"""
    words = _heading(node).split(maxsplit=1) if node.type == "heading" else []
    return words[0] if words else ""


def _document(output: str, *, fields_only: bool = False) -> tuple[list, list[str]]:
    """识别承载数据的章节，排版分组不依赖固定位置、数量或标题层级。"""
    nodes, lines = markdown_blocks(output)
    content = []
    for i, node in enumerate(nodes):
        if node.type == "paragraph" and table_note(node.children[0].content) and (
            (i and nodes[i-1].type == "table") or (i+1 < len(nodes) and nodes[i+1].type == "table")
        ):
            continue
        name = _section_name(node)
        if node.type == "heading" and name not in _SECTIONS:
            # 加粗或冒号等价写法也不能把元数据伪装成可跳过的分组标题。
            if name in {"分组登录", "需要登录", "错误码"}:
                raise ValueError(f"第 {node.map[0]+1} 行登录声明或错误码请单独写成正文。")
            # 分组可包裹其他标题、分组登录声明或单独生成的字段表。
            # 未识别的章节若有自己的正文或表格，必须报错，避免内容被归给相邻接口。
            following = nodes[i + 1] if i + 1 < len(nodes) else None
            if following is not None and (
                following.type == "heading"
                or (not content and following.type == "paragraph" and _GROUP_LOGIN.fullmatch(following.children[0].content))
                or (fields_only and following.type == "table")
            ):
                continue
            raise ValueError(f"第 {node.map[0]+1} 行无法归属章节「{_heading(node)}」，请使用本阶段规定的章节名。")
        content.append(node)
    return content, lines


def _authentication(nodes: list, enabled: bool) -> dict:
    """应用未启用登录时可省略分组声明，启用时要求显式给出默认值。"""
    if nodes and nodes[0].type == "paragraph":
        match = _GROUP_LOGIN.fullmatch(nodes[0].children[0].content)
        if match:
            nodes.pop(0)
            required = flag(match[1], "分组登录")
            if not enabled and required:
                raise ValueError("当前应用未启用登录。")
            return {"required": required}
    if enabled:
        raise ValueError("首行需写明分组登录：是或否。")
    return {"required": False}


def _schema_name(name: str) -> str:
    """类型名不得与基础类型或保留字冲突。"""
    if not re.fullmatch(NAME, name) or field_type(name) != {"$ref": name}:
        raise ValueError(f"无效的对象名：{name}")
    return name


def _root_type(value: str) -> dict:
    """非对象根仅允许标量或数组，具名对象直接用标题引用，避免别名被规范化为空对象。"""
    schema = field_type(plain(value))
    if "type" not in schema:
        raise ValueError("根类型请写基础类型或数组，引用已有对象时直接写对象名。")
    return schema


def parse_plan(output: str, enabled: bool) -> dict:
    """从两张表冻结共享类型、对象字段和接口的请求及响应引用。"""
    nodes, lines = _document(output)
    auth = _authentication(nodes, enabled)
    if len(nodes) != 4 or _heading(nodes[0]) != "类型目录" or _heading(nodes[2]) != "接口引用":
        raise ValueError("需要 #### 类型目录 和 #### 接口引用 两张表。")
    schemas, refs = [], []
    for row in table_rows(nodes[1], lines, {"类型名", "类型", "字段", "必填字段", "引用"}):
        with at_row(row):
            fields = names(row["字段"])
            if any(not re.fullmatch(NAME, name) for name in fields):
                raise ValueError(f"字段名无效：{row['字段']}")
            base = {"type": "object"} if row["类型"] == "object" else _root_type(row["类型"])
            schemas.append({"name": _schema_name(row["类型名"]), "base": base, "fields": fields,
                "required": names(row["必填字段"]), "references": names(row["引用"])})
    for row in table_rows(nodes[3], lines, {"接口", "请求体", "响应体"}):
        with at_row(row):
            refs.append({"endpointId": row["接口"],
                "request_schema_ref": _schema_name(row["请求体"]) if optional_id(row["请求体"]) else None,
                "response_schema_ref": _schema_name(row["响应体"]) if optional_id(row["响应体"]) else None})
    return {"authentication": auth, "schemas": schemas, "endpoint_refs": refs}


def parse_fields(output: str, schema: dict) -> dict:
    """一个字段批次只读取一张表，所属对象和必填性都来自已校验的目录。"""
    nodes, lines = _document(output, fields_only=True)
    if len(nodes) != 1:
        raise ValueError("字段批次只需一张 Markdown 字段表。")
    definitions = object_table(nodes[0], lines, request=False, frozen=schema)
    return {"properties": definitions[schema["name"]]["properties"]}


def _parameters(node, lines: list[str]) -> list[dict]:
    """逐项转换参数并保留路径、查询和请求头的独立命名空间。"""
    params, seen = [], set()
    rows = table_rows(node, lines, {"参数", "位置", "类型", "必填"}, OPTIONS)
    for row in unique_rows(rows, "位置", "参数"):
        with at_row(row):
            location, name = row["位置"], row["参数"]
            required = flag(row["必填"], "必填")
            if location not in {"path", "query", "header"} or not name or (location, name) in seen:
                raise ValueError(f"参数位置或名称无效或重复：{location}.{name}")
            if location == "path" and not required:
                raise ValueError(f"路径参数 {name} 必须为必填。")
            seen.add((location, name))
            params.append({"name": name, "in": location, "required": required, "schema": field_schema(row)})
    return params


def _metadata(endpoint: dict, paragraphs: list, enabled: bool) -> None:
    """匹配冻结路由并读取可选的中文摘要、登录覆盖和错误码。"""
    entries = [(node.map[0]+i+1, plain(line)) for node in paragraphs
               for i, line in enumerate(node.children[0].content.splitlines()) if line.strip()]
    route = f"{endpoint['method']} {endpoint['path']}"
    if entries and entries[0][1] != route:
        raise PlanLineError(f"接口 {endpoint['id']} 必须沿用目录路由 {route}，仅回复方法和路径。",
                            paragraphs[0].map[0]+1, route=route)
    if not entries:
        raise ValueError(f"接口 {endpoint['id']} 必须沿用目录路由 {route}。")
    seen = set()
    for number, line in entries[1:]:
        if _GROUP_LOGIN.fullmatch(line):
            raise ValueError("分组登录仅在整份契约开头声明，单个接口请使用需要登录。")
        match = re.fullmatch(r"(需要登录|错误码)[：:]\s*(.*)", line)
        key = match[1] if match else "摘要"
        if key in seen:
            raise ValueError(f"接口 {endpoint['id']} 出现重复{key}。")
        seen.add(key)
        try:
            if key == "需要登录":
                required = flag(match[2], key)
                if required and not enabled:
                    raise ValueError("当前应用未启用登录。")
                endpoint["authentication"] = {"required": required}
            elif key == "错误码":
                codes = names(match[2])
                if any(not re.fullmatch(r"[\w.-]+", code) for code in codes):
                    raise ValueError("错误码只填写逗号分隔的标识。")
                endpoint["error_codes"] = codes
            else:
                endpoint["summary"] = line
        except ValueError as exc:
            raise PlanLineError(str(exc), number) from exc


def _section(title: str, table, lines: list[str], endpoint: dict, schemas: dict, pinned: bool) -> None:
    """请求与响应可引用已定义对象，重复附表时逐个核对完整定义。"""
    if title == "请求参数":
        if table is None:
            raise ValueError("请求参数标题下缺少参数表。")
        endpoint["parameters"] = _parameters(table, lines)
        return
    match = re.fullmatch(r"(请求体|响应体)\s+(`?[\w]+`?)(?:\s*=\s*(.+))?", title)
    if not match:
        raise ValueError(f"未知接口章节：{title}")
    request = match[1] == "请求体"
    key = "request_schema_ref" if request else "response_schema_ref"
    root = plain(match[2])
    endpoint[key] = None if root == "无" else _schema_name(root)
    if pinned and (table or match[3]):
        raise ValueError("接口批次不得重写冻结的类型定义。")
    if root == "无" and (table or match[3]):
        raise ValueError("无请求体或响应体时不能附带定义。")
    definitions = object_table(table, lines, request=request) if table else {}
    if match[3]:
        if root in definitions:
            raise ValueError(f"类型 {root} 已在标题中定义。")
        definitions[root] = _root_type(match[3])
    for name, definition in definitions.items():
        if name in schemas:
            # 只忽略对象键的顺序，保留数值类型、数组顺序、说明和全部约束的差异。
            if json.dumps(schemas[name], sort_keys=True) != json.dumps(definition, sort_keys=True):
                raise ValueError(f"接口 {endpoint['id']} 的类型 {name} 与已有定义冲突，请统一定义或使用不同类型名。")
            continue
        schemas[_schema_name(name)] = definition


def _endpoints(nodes, lines, expected, auth, enabled, schemas, pinned=None) -> list[dict]:
    """按目录校验所属接口，拒绝遗漏、重名、跨批次或越权写入。"""
    registry = {item["id"]: item for item in expected}
    result = {}
    while nodes:
        heading = nodes.pop(0)
        title = _heading(heading)
        match = re.fullmatch(r"接口\s+(\S+)\s+(.+)", title)
        key = plain(match[1]) if match else ""
        if key not in registry or key in result or match[2].strip() != registry[key]["name"]:
            choices = [(eid, item["name"]) for eid, item in registry.items() if eid not in result]
            if not choices:
                raise ValueError(f"当前批次必须恰好返回 {len(expected)} 个接口，存在多余章节，无法仅修改标题。")
            raise PlanLineError(f"接口标题与目录不符或重复：{title}。当前批次必须恰好返回 {len(expected)} 个接口，剩余接口：{choices}",
                                heading.map[0]+1)
        endpoint = {**registry[key], "authentication": auth, "parameters": [], "error_codes": [],
            "request_schema_ref": None, "response_schema_ref": None}
        if pinned is not None:
            for field in ("request_schema_ref", "response_schema_ref"):
                endpoint[field] = pinned[key][field]
        paragraphs = []
        while nodes and nodes[0].type == "paragraph":
            paragraphs.append(nodes.pop(0))
        _metadata(endpoint, paragraphs, enabled)
        seen = set()
        while nodes and _section_name(nodes[0]) != "接口":
            kind = _section_name(nodes[0])
            heading = nodes.pop(0)
            title = _heading(heading)
            if kind in seen:
                raise ValueError(f"接口 {key} 重复声明 {kind}。")
            seen.add(kind)
            table = nodes.pop(0) if nodes and nodes[0].type == "table" else None
            try:
                _section(title, table, lines, endpoint, schemas, pinned is not None)
            except PlanLineError:
                raise
            except ValueError as exc:
                if table is not None:
                    raise
                raise PlanLineError(str(exc), heading.map[0]+1) from exc
            if pinned is not None and kind in {"请求体", "响应体"}:
                field = "request_schema_ref" if kind == "请求体" else "response_schema_ref"
                if endpoint[field] != pinned[key][field]:
                    raise PlanLineError(f"接口批次不得改变冻结 Schema 引用。{kind}应为 {pinned[key][field] or '无'}。",
                                        heading.map[0]+1)
        if pinned is None and endpoint["method"] != "DELETE" and not endpoint["response_schema_ref"]:
            raise ValueError(f"接口 {key} 缺少响应体，请用 #### 响应体 后接类型名。")
        if pinned is None and endpoint["method"] in {"POST", "PUT", "PATCH"} and "请求体" not in seen:
            raise ValueError(f"接口 {key} 缺少请求体声明，无请求体请写 #### 请求体 无。")
        result[key] = endpoint
    if set(registry) != set(result):
        raise ValueError(f"缺少接口：{sorted(set(registry) - set(result))}")
    return list(result.values())


def parse_endpoints(output: str, endpoints: list, plan: dict, enabled: bool) -> dict:
    """接口批次自动沿用冻结引用，显式填写的引用仍交由批次校验核对。"""
    nodes, lines = _document(output)
    pinned = {item["endpointId"]: item for item in plan["endpoint_refs"]}
    return {"endpoints": _endpoints(nodes, lines, endpoints, plan["authentication"], enabled, {}, pinned)}


def parse_contract(output: str, spec: dict, enabled: bool) -> dict:
    """组装普通契约并沿请求、响应和参数引用检查闭合，防止对象拼错后静默丢失。"""
    nodes, lines = _document(output)
    auth = _authentication(nodes, enabled)
    schemas = {}
    endpoints = _endpoints(nodes, lines, spec["endpoints"], auth, enabled, schemas)
    pending = {item[key] for item in endpoints for key in ("request_schema_ref", "response_schema_ref") if item[key]}
    pending.update(schema_refs(endpoints))
    seen = set()
    while pending:
        name = pending.pop()
        if name not in schemas:
            raise ValueError(f"类型 {name} 缺少定义，请在所属对象列补全。")
        seen.add(name)
        pending.update(schema_refs(schemas[name]) - seen)
    if set(schemas) - seen:
        raise ValueError(f"存在未被接口引用的对象：{sorted(set(schemas) - seen)}")
    return {"api_contracts": [contract_body(spec, {"authentication": auth}, schemas, endpoints)]}

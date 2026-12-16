"""整稿首版只展开模型明确选用的标准响应，正式文档仍走原有表格编译器。"""

import re

from app.agents.main.technical_plan_line_errors import PlanLineError, PlanRow, unique_rows
from app.agents.main.technical_plan_markdown_fields import NAME, OPTIONS, field_type, flag
from app.services.api_contract_validation import _collect_schema_refs
from app.workspace.technical_plan_tables import Tables, section_ranges, table


_ENDPOINT = "接口 名称 方法 路径 请求体 响应体 需要登录 错误码 说明"
_PARAMETER = "接口 位置 参数 类型 必填"
_PAGE = re.compile(rf"分页\(({NAME})\)")
_RECEIPT = "标准回执"


def _reachable(roots: set[str], links: dict[str, set[str]]) -> set[str]:
    """沿数组、联合类型和嵌套对象追踪引用，循环引用只访问一次。"""
    todo = list(roots)
    seen = set()
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(links.get(name, ()))
    return seen


def infer_response_flags(doc: Tables, gid: str, rows: list[PlanRow]) -> None:
    """只给可证明为响应专用的字段补否，请求、共享和未引用类型不能猜测。"""
    try:
        endpoints = doc.rows("接口 " + gid, _ENDPOINT)
        parameters = doc.rows("请求参数 " + gid, _PARAMETER, optional=OPTIONS)
    except PlanLineError as exc:
        raise PlanLineError(f"「{doc.current}」{exc.reason}", *exc.numbers) from exc

    inputs = {ep["请求体"] for ep in endpoints}
    outputs = set()
    for ep in endpoints:
        response = ep["响应体"]
        page = _PAGE.fullmatch(response)
        outputs.add(page[1] if page else response)

    # 引用解析失败时直接定位原始行，不能把未完成的推导误报成所有响应字段都漏填必填。
    for param in parameters:
        try:
            inputs.update(_collect_schema_refs(field_type(param["类型"])))
        except ValueError as exc:
            detail = "没有参数时请删除该空行。" if not any(v for k, v in param.items() if k != "接口") else str(exc)
            raise PlanLineError(f"「请求参数 {gid}」{param['接口']} {detail}", param.number) from exc
    links = {}
    for row in rows:
        if "类型" not in row:
            raise PlanLineError(f"「数据类型 {gid}」{row['所属对象']} 缺少属性「类型」。", row.number)
        try:
            refs = _collect_schema_refs(field_type(row["类型"]))
        except ValueError as exc:
            raise PlanLineError(f"「数据类型 {gid}」{row['所属对象']} {exc}", row.number) from exc
        links.setdefault(row["所属对象"], set()).update(refs)
    response_only = _reachable(outputs, links) - _reachable(inputs, links)
    for row in rows:
        if row["所属对象"] in response_only:
            row.setdefault("必填", "否")


def _page_parameters(params: list[dict], eid: str, title: str) -> None:
    """合并已明确的额外限制，存在冲突时交回纠错，不覆盖自定义分页策略。"""
    for name, default in (("current", "1"), ("pageSize", "20")):
        existing = next((p for p in params if p["接口"] == eid and p["参数"] == name), None)
        if existing is None:
            params.append({"接口": eid, "位置": "query", "参数": name, "类型": "integer",
                           "必填": "否", "默认值": default})
            continue
        if (existing["位置"] != "query" or existing["类型"] != "integer"
                or flag(existing["必填"], "必填") or existing.get("默认值") not in (None, "", default)):
            raise ValueError(f"「{title}」{eid} 的 {name} 与标准分页冲突，请改用完整自定义响应或修正参数。")
        existing["默认值"] = default


def _expand_group(doc: Tables, gid: str, endpoints: list[dict]) -> dict[str, list[dict]]:
    """按组共享标准回执，同组不同列表项分别展开分页，保留所有业务类型。"""
    pages = {ep["接口"]: match[1] for ep in endpoints if (match := _PAGE.fullmatch(ep["响应体"]))}
    writes = [ep for ep in endpoints if ep["响应体"] == _RECEIPT]
    if not pages and not writes:
        return {}
    unique_rows(endpoints, "接口")
    api, types, query = "接口 " + gid, "数据类型 " + gid, "请求参数 " + gid
    fields = doc.rows(types, "所属对象 字段 类型 必填", optional=OPTIONS)
    params = doc.rows(query, _PARAMETER, optional=OPTIONS) if pages else []
    items = set(pages.values())
    owners = {row["所属对象"] for row in fields}
    generated = {}

    for ep in endpoints:
        eid = ep["接口"]
        if eid in pages:
            item = pages[eid]
            if item not in owners:
                raise ValueError(f"「{api}」{eid} 的分页列表项 {item} 未在「{types}」中定义。")
            name = "PageResult" if len(items) == 1 else item + "PageResult"
            ep["响应体"] = name
            generated[name] = {"total": "integer", "current": "integer", "pageSize": "integer", "list": item + "[]"}
            _page_parameters(params, eid, query)
        elif ep["响应体"] == _RECEIPT:
            if ep["方法"] not in {"POST", "PUT", "PATCH", "DELETE"}:
                raise ValueError(f"「{api}」{eid} 不能用标准回执，请定义实际响应。")
            ep["响应体"] = "OperationResult"
            generated["OperationResult"] = {"success": "boolean"}

    for name, properties in generated.items():
        if name in owners:
            raise ValueError(f"「{types}」{name} 与「{api}」的标准响应重名，请保留一种定义。")
        fields.extend({"所属对象": name, "字段": key, "类型": kind, "必填": "否"}
                      for key, kind in properties.items())
    return {api: endpoints, **({query: params} if pages else {}), types: fields}


def expand_standard_responses(source: str) -> str:
    """只改明确选择简写的接口组，缺失的标准节插在对应接口之后。"""
    if "分页(" not in source and _RECEIPT not in source:
        return source
    doc = Tables(source, prefix="# 技术规划\n\n")
    ranges = section_ranges(source)
    edits = {}
    for title in ranges:
        if not title.startswith("接口 "):
            continue
        gid = title.removeprefix("接口 ")
        group = _expand_group(doc, gid, doc.rows(title, _ENDPOINT))
        for key, rows in group.items():
            anchor = key if key in ranges else title
            edits.setdefault(anchor, []).append(table(key, rows))

    # 逆序应用整节替换，后面章节的长度变化不影响原始偏移和其他分组。
    for title, (start, end) in reversed(ranges.items()):
        if title not in edits:
            continue
        original = source[start:end]
        newline = "\r\n" if original.partition("\n")[0].endswith("\r") else "\n"
        rendered = "\n\n".join(edits[title]).replace("\n", newline)
        source = source[:start] + rendered + original[len(original.rstrip("\r\n")):] + source[end:]
    return source

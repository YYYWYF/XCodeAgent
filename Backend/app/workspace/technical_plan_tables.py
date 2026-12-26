"""技术规划原文的章节和表格。解析时只接受原文字段，不需要先知道任何对象或行数。"""

from __future__ import annotations

import html
import re

from markdown_it.tree import SyntaxTreeNode

from app.agents.main.technical_plan_line_errors import PlanLineError, PlanRow, TableIssue, at_row, unique_rows
from app.agents.main.technical_plan_markdown_fields import (
    field_schema, flag, section_title, source_blocks, structure_label, table_note, table_rows,
)

CONSTRAINTS = {
    "枚举值": "enum", "最小值": "minimum", "最大值": "maximum", "默认值": "default",
    "格式": "format", "最小长度": "minLength", "最大长度": "maxLength",
    "最少项": "minItems", "最多项": "maxItems", "正则表达式": "pattern",
}
MISSING = "—"


def cell(value) -> str:
    """格式化布尔值、默认值和枚举，不把零和 false 误当作空值。"""
    if isinstance(value, list):
        return ", ".join(cell(v) for v in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


def _escape(value: str) -> str:
    """一行对应一条记录，保留正文中的换行、竖线、反引号及实体字符。"""
    value = html.escape(value, quote=False).replace("|", "&#124;").replace(chr(96), "&#96;")
    value = value.replace("\n", "&#10;").replace("\r", "&#13;").replace("\t", "&#9;")
    return re.sub(r"^ +| +$", lambda m: "&#32;" * len(m[0]), value)


def table(title: str, rows: list[dict]) -> str:
    """分段生成时只合并一次，空目录和无调用页面也必须明确出现在原文中。"""
    if not rows:
        return f"## {title}\n\n无"
    headers = list(dict.fromkeys(k for row in rows for k in row))
    lines = ["## " + title, "", "| " + " | ".join(headers) + " |", "| " + " | ".join(["---"]*len(headers)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(_escape(cell(row.get(k, ""))) for k in headers) + " |")
    return "\n".join(lines)


def _sections(nodes: list[SyntaxTreeNode]) -> dict[str, int]:
    """解析、章节读取与局部编辑共用同一组顶层二级标题，排除代码围栏内的伪标题。"""
    result: dict[str, int] = {}
    for i, node in enumerate(nodes):
        if node.type != "heading" or node.tag != "h2":
            continue
        if node.markup != "##":
            raise ValueError("请使用独立的二级标题 ## 章节名。")
        title = section_title(node.children[0].content)
        if not title or title in result:
            raise ValueError(f"重复或空白章节「{title}」。")
        result[title] = i
    return result


def section_ranges(text: str) -> dict[str, tuple[int, int]]:
    """用 AST 行号回到原文字符偏移，保留 CRLF 及原有标题样式。"""
    nodes = source_blocks(text)
    indexes = _sections(nodes)
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    starts = [offsets[nodes[i].map[0]] for i in indexes.values()] + [len(text)]
    return {title: (starts[i], starts[i+1]) for i, title in enumerate(indexes)}


def _empty(block: SyntaxTreeNode) -> bool:
    """空清单只接受单独的无或只有这一项的无序列表。"""
    if block.type == "bullet_list" and len(block.children) == 1 and len(block.children[0].children) == 1:
        block = block.children[0].children[0]
    return block.type == "paragraph" and structure_label(block.children[0].content.strip().rstrip("。.")).strip() == "无"


def _section_table(title: str, body: list[SyntaxTreeNode], offset: int, entity_name: str) -> SyntaxTreeNode | None:
    """每节只消费一张表或显式空清单。未能证明是排版说明的正文仍须进入表格。"""
    if len(body) == 1 and _empty(body[0]):
        return None
    table_node = None
    for block in body:
        if block.type == "table" and table_node is None:
            table_node = block
        elif block.type != "paragraph" or not table_note(block.children[0].content, entity_name):
            raise ValueError(f"第 {block.map[0]+1-offset} 行「{title}」只允许一张表格或无，请将业务规则写入表内。")
    if table_node is None:
        raise ValueError(f"「{title}」应填写一张表格或无。")
    return table_node


class Tables:
    """以章节标题为键消费所有表格，拒绝漏读、重复或未识别的内容。"""

    def __init__(self, text: str, *, prefix: str = ""):
        """按标题切分完整章节，说明段落不改变后续表格的原始行号。"""
        self.offset = prefix.count("\n")
        text = prefix + text
        self.pending = {}
        self.current = ""
        nodes, self.lines = source_blocks(text), text.splitlines()
        if (not nodes or nodes[0].type != "heading" or nodes[0].markup != "#"
                or section_title(nodes[0].children[0].content) != "技术规划"
                or any(line.strip() for line in self.lines[:nodes[0].map[0]])):
            raise ValueError("技术规划原文必须以「# 技术规划」开头。")
        indexes = _sections(nodes)
        if len(nodes) > 1 and next(iter(indexes.values()), None) != 1:
            raise ValueError(f"第 {nodes[1].map[0]+1-self.offset} 行应为二级章节标题。")
        ends = [*indexes.values(), len(nodes)][1:]
        for (name, start), end in zip(indexes.items(), ends, strict=True):
            self.pending[name] = nodes[start+1:end]

    def rows(self, title: str, columns: str, *, optional=(), required=False, entity_name: str = "",
             row_errors: list[PlanLineError] | None = None) -> list[dict]:
        """校验各列并拆解转义，业务解析器根据表头读值。"""
        self.current = title
        if title not in self.pending:
            if required:
                raise TableIssue(f"缺少「{title}」表格。", title, columns=columns)
            return []
        try:
            node = _section_table(title, self.pending.pop(title), self.offset, entity_name)
            if node is None:
                return []
            rows = table_rows(node, self.lines, set(columns.split()), set(optional), offset=self.offset, row_errors=row_errors)
        except PlanLineError:
            raise
        except ValueError as exc:
            raise TableIssue(str(exc), title, columns=columns) from exc
        return [PlanRow({k: html.unescape(v) for k, v in row.items()}, row.number) for row in rows]

    def finish(self) -> None:
        """拒绝没有所属实体、分组或页面的章节。"""
        if self.pending:
            title = next(iter(self.pending))
            raise ValueError(
                f"未知章节「{title}」，没有对应的实体、接口分组或页面；"
                "若为多余或空占位章节请用 remove 删除整节，若标题有误请检查章节名称。"
            )


def _type(schema: dict) -> str:
    """将引用、数组和联合类型写成可编辑的类型表达式。"""
    if "$ref" in schema:
        return schema["$ref"]
    if schema.get("type") == "array":
        return _type(schema["items"]) + "[]"
    for union in ("oneOf", "anyOf"):
        if union in schema:
            return union + "(" + ", ".join(_type(item) for item in schema[union]) + ")"
    return schema.get("type", "object")


def schema_row(schema: dict, required: bool | None) -> dict:
    """把已验证片段转成带约束的 Markdown 行，可空与必填相互独立。"""
    return {"类型": _type(schema), "必填": MISSING if required is None else ("是" if required else "否"),
            "可空": "是" if schema.get("nullable") else "否",
            **{name: cell(schema[key]) for name, key in CONSTRAINTS.items() if key in schema},
            "说明": schema.get("description", "")}


def _read_schema(row: dict, *, single_type: bool = False) -> dict:
    """约束只来源于原文的明确列，说明里的示例数值不覆盖用户编辑。"""
    if single_type and re.search(r"\b(?:oneOf|anyOf)\s*\(", row["类型"], re.IGNORECASE):
        raise ValueError("单接口契约字段需要一个确定的类型，允许 null 时请填写「可空」。")
    if row["类型"] == "object":
        if any(row.get(k) for k in CONSTRAINTS) or flag(row.get("可空", "否"), "可空"):
            raise ValueError("对象请通过具名类型定义字段和约束。")
        schema = {"type": "object", "properties": {}, "required": []}
    else:
        schema = field_schema({**row, "说明": ""})
    if row.get("说明"):
        schema["description"] = row["说明"]
    return schema


def read_schemas(doc: Tables, group: dict, *, single_type: bool = False) -> None:
    """直接按对象、属性、参数身份建树，重复或断开的引用不能被字典覆盖。"""
    gid = group["id"]
    optional = {*CONSTRAINTS, "说明", "可空"}
    schemas = {}
    fields = doc.rows(f"数据类型 {gid}", "所属对象 字段 类型 必填", optional=optional)
    for row in unique_rows(fields, "所属对象", "字段"):
        with at_row(row):
            owner, name = row["所属对象"], row["字段"]
            if not owner or not name:
                raise ValueError("所属对象和字段名不能为空。")
            schema = _read_schema(row, single_type=single_type)
            if name == MISSING:
                if owner in schemas or flag(row["必填"], "必填"):
                    raise ValueError(f"根类型 {owner} 重复或被标记为必填。")
                schemas[owner] = schema
                continue
            parent = schemas.setdefault(owner, {"type": "object", "properties": {}, "required": []})
            if "properties" not in parent or name in parent["properties"]:
                raise ValueError(f"数据类型重复或冲突：{owner}.{name}")
            parent["properties"][name] = schema
            if flag(row["必填"], "必填"):
                parent["required"].append(name)
    group["schemas"] = schemas
    endpoints = {ep["id"]: ep for ep in group["endpoints"]}
    seen = set()
    params = doc.rows(f"请求参数 {gid}", "接口 位置 参数 类型 必填", optional=optional)
    for row in unique_rows(params, "接口", "位置", "参数"):
        with at_row(row):
            eid, location, name = row["接口"], row["位置"], row["参数"]
            if eid not in endpoints or not name or location not in {"path", "query", "header"}:
                raise ValueError(f"请求参数身份无效：{eid} / {location} / {name}")
            if (eid, location, name) in seen:
                raise ValueError(f"请求参数重复：{eid} / {location} / {name}")
            seen.add((eid, location, name))
            param = {"in": location, "name": name, "schema": _read_schema(row, single_type=single_type)}
            if row["必填"] != MISSING:
                param["required"] = flag(row["必填"], "必填")
            if location == "path" and not param.get("required"):
                raise ValueError(f"路径参数 {name} 必须为必填。")
            endpoints[eid]["parameters"].append(param)

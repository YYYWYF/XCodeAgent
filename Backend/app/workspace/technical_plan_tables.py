"""技术规划原文的章节和表格。解析时只接受原文字段，不需要先知道任何对象或行数。"""

from __future__ import annotations

import html
import re

from app.agents.main.technical_plan_line_errors import PlanRow, at_row, unique_rows
from app.agents.main.technical_plan_markdown_fields import (
    field_schema, flag, markdown_blocks, section_title, table_rows,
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


def section_ranges(text: str) -> dict[str, tuple[int, int]]:
    """按原始字符偏移定位标题，局部编辑不改变其余空白、行尾和章节顺序。"""
    found = list(re.finditer(r"(?m)^##[ \t]+([^\r\n]+)", text))
    result = {}
    for i, match in enumerate(found):
        title = section_title(match[1])
        if not title or title in result:
            raise ValueError(f"重复或空白章节「{title}」。")
        result[title] = (match.start(), found[i+1].start() if i+1 < len(found) else len(text))
    return result


class Tables:
    """以章节标题为键消费所有表格，拒绝漏读、重复或未识别的内容。"""

    def __init__(self, text: str, *, prefix: str = ""):
        """只允许明确标题、表格及空清单，避免静默丢弃段落。"""
        self.offset = prefix.count("\n")
        text = prefix + text
        self.pending = {}
        self.current = ""
        if not re.match(r"^#[ \t]+技术规划", text):
            raise ValueError("技术规划原文必须以「# 技术规划」开头。")
        nodes, lines = markdown_blocks(text)
        if nodes[0].type != "heading" or nodes[0].children[0].content.strip() != "技术规划":
            raise ValueError("技术规划原文必须以「# 技术规划」开头。")
        for i in range(1, len(nodes), 2):
            title = nodes[i]
            if title.type != "heading" or title.tag != "h2" or i + 1 >= len(nodes):
                raise ValueError(f"第 {title.map[0]+1-self.offset} 行应为章节标题和一张表格。")
            name = section_title(title.children[0].content)
            block = nodes[i+1]
            if name in self.pending:
                raise ValueError(f"重复章节「{name}」。")
            if block.type == "paragraph" and block.children[0].content.strip() == "无":
                block = None
            elif block.type != "table":
                raise ValueError(f"「{name}」应填写一张表格或无。")
            self.pending[name] = (block, lines)
        if list(self.pending) != list(section_ranges(text)):
            raise ValueError("请使用独立的二级标题 ## 章节名。")

    def rows(self, title: str, columns: str, *, optional=(), required=False) -> list[dict]:
        """校验各列并拆解转义，业务解析器根据表头读值。"""
        self.current = title
        if title not in self.pending:
            if required:
                raise ValueError(f"缺少「{title}」表格。")
            return []
        node, lines = self.pending.pop(title)
        if node is None:
            return []
        rows = table_rows(node, lines, set(columns.split()), set(optional), offset=self.offset)
        return [PlanRow({k: html.unescape(v) for k, v in row.items()}, row.number) for row in rows]

    def finish(self) -> None:
        """拒绝没有所属实体、分组或页面的章节。"""
        if self.pending:
            raise ValueError(f"未知章节「{next(iter(self.pending))}」，请检查章节名称。")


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
    variants = schema.get("anyOf") or []
    nullable = len(variants) == 2 and variants[1] == {"type": "null"}
    base = variants[0] if nullable else schema
    return {"类型": _type(base), "必填": MISSING if required is None else ("是" if required else "否"),
            "可空": "是" if nullable else "否",
            **{name: cell(base[key]) for name, key in CONSTRAINTS.items() if key in base},
            "说明": schema.get("description", "")}


def _read_schema(row: dict) -> dict:
    """约束只来源于原文的明确列，说明里的示例数值不覆盖用户编辑。"""
    if row["类型"] == "object":
        if any(row.get(k) for k in CONSTRAINTS) or flag(row.get("可空", "否"), "可空"):
            raise ValueError("对象请通过具名类型定义字段和约束。")
        schema = {"type": "object", "properties": {}, "required": []}
    else:
        schema = field_schema({**row, "说明": ""})
    if row.get("说明"):
        schema["description"] = row["说明"]
    return schema


def read_schemas(doc: Tables, group: dict) -> None:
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
            schema = _read_schema(row)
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
            param = {"in": location, "name": name, "schema": _read_schema(row)}
            if row["必填"] != MISSING:
                param["required"] = flag(row["必填"], "必填")
            if location == "path" and not param.get("required"):
                raise ValueError(f"路径参数 {name} 必须为必填。")
            endpoints[eid]["parameters"].append(param)

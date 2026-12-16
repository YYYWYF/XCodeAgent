"""只在技术规划整稿生成时将数据类型列表组装为可编辑的标准表格。"""

import re

from app.agents.main.technical_plan_line_errors import PlanLineError, PlanRow, unique_rows
from app.agents.main.technical_plan_markdown_fields import OPTIONS
from app.agents.main.technical_plan_draft_responses import infer_response_flags
from app.workspace.technical_plan_tables import Tables, section_ranges, table


_REQUIRED = ("所属对象", "字段", "类型", "必填")


def _type_rows(title: str, body: str, first_line: int, doc: Tables) -> list[PlanRow]:
    """每个对象下按字段分行，属性只按第一个等号拆分，保留正则和说明原文。"""
    rows: list[PlanRow] = []
    for number, line in enumerate(body.splitlines(), first_line):
        if not line.strip():
            continue
        match = re.fullmatch(r"([ \t]*)-[ \t]+([^=]+)=(.*)", line)
        if not match:
            raise PlanLineError(f"「{title}」请逐行写 - 属性=值，不能混入表格或其他正文。", number)
        indent, name, value = match.groups()
        name, value = name.strip(), value.strip()
        if not indent:
            if name != "所属对象":
                raise PlanLineError(f"「{title}」每个类型都从 - 所属对象=类型名 开始，其余属性需缩进。", number)
            rows.append(PlanRow({}, number))
        elif not rows:
            raise PlanLineError(f"「{title}」属性缺少所属对象。", number)
        elif name == "字段" and "字段" in rows[-1]:
            # 新字段只继承所属对象，不继承上一个字段的约束或必填标记。
            rows.append(PlanRow({"所属对象": rows[-1]["所属对象"]}, number))
        row = rows[-1]
        if name not in _REQUIRED and name not in OPTIONS:
            raise PlanLineError(f"「{title}」未知属性「{name}」。", number)
        if name in row:
            raise PlanLineError(f"「{title}」属性「{name}」重复。", number)
        if not value:
            raise PlanLineError(f"「{title}」属性「{name}」不能为空，无需设置的可选属性请省略。", number)
        row[name] = value

    if any("必填" not in row for row in rows):
        infer_response_flags(doc, title.removeprefix("数据类型 "), rows)
    for row in rows:
        missing = [name for name in _REQUIRED if name not in row]
        if missing:
            field = row.get("字段", "未指定字段")
            raise PlanLineError(f"「{title}」{row['所属对象']}.{field} 缺少属性「{'、'.join(missing)}」。", row.number)
    return rows


def assemble_draft_types(source: str) -> tuple[str, dict[str, str]]:
    """只替换可无损组装的数据类型节，坏节留给同一轮整稿纠错，不改其他章节或行尾。"""
    if not re.search(r"(?m)^[ \t]*-[ \t]+", source):
        return source, {}
    errors = {}
    doc = Tables(source, prefix="# 技术规划\n\n")
    parts = []
    cursor = 0
    # 复用正式章节边界，不匹配代码围栏中的伪标题。诊断行号按组装后的可编辑正文计算。
    line = 1
    for title, (start, end) in section_ranges(source).items():
        if not title.startswith("数据类型 "):
            continue
        heading, _, body = source[start:end].partition("\n")
        # 空清单和标准表格仍由现有编译器识别；只处理带属性的列表。
        if not re.match(r"\s*-[ \t]+", body) or ("=" not in body and "所属对象" not in body):
            continue
        prefix = source[cursor:start] + heading + "\n"
        parts.append(prefix)
        line += prefix.count("\n")
        try:
            rows = _type_rows(title, body, line, doc)
            unique_rows(rows, "所属对象", "字段")
        except PlanLineError as exc:
            errors[title] = f"「{title}」{exc}" if exc.duplicate else str(exc)
        else:
            # 先放固定四列，再由原表格生成器按出现顺序合并有值的可选列并转义单元格。
            ordered = [{**{key: row[key] for key in _REQUIRED}, **row} for row in rows]
            rendered = table(title, ordered).partition("\n")[2]
            newline = "\r\n" if heading.endswith("\r") else "\n"
            body = rendered.replace("\n", newline) + body[len(body.rstrip("\r\n")):]
        parts.append(body)
        line += body.count("\n")
        cursor = end
    return "".join(parts) + source[cursor:], errors

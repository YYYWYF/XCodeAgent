"""技术规划的接口表格。按列名、类型和明确的数值短语编译字段。"""

import json
import math
import re

from markdown_it import MarkdownIt
from markdown_it.rules_block.table import escapedSplit
from markdown_it.tree import SyntaxTreeNode

from app.agents.main.technical_plan_line_errors import PlanLineError, PlanRow, at_row, unique_rows

NAME = r"[A-Za-z][A-Za-z0-9_]*"
SCALARS = {"string", "number", "integer", "boolean"}
OPTIONS = {"可空", "枚举值", "说明", "最小值", "最大值", "默认值", "格式", "最小长度", "最大长度", "最少项", "最多项", "正则表达式"}


def plain(value: str) -> str:
    """允许模型用一对反引号突出技术标识。"""
    text = value.strip()
    return text[1:-1] if re.fullmatch(r"`[^`]+`", text) else text


def section_title(value: str) -> str:
    """统一二级标题与标识之间的空白及标识外层反引号，原文位置和标识大小写不变。"""
    parts = value.split(maxsplit=1)
    if len(parts) < 2:
        return value.strip()
    return parts[0] + " " + plain(parts[1])


def unwrap_markdown(output: str) -> tuple[str, int]:
    """仅剥离唯一且闭合的 Markdown 外围栏，保留正文行尾并返回首行偏移。"""
    if not output.lstrip().startswith(("```", "~~~")):
        return output, 0
    tokens = MarkdownIt("commonmark").parse(output)
    if len(tokens) != 1 or tokens[0].type != "fence" or tokens[0].info.strip().lower() not in {"", "md", "markdown"}:
        return output, 0
    token = tokens[0]
    start, end = token.map
    lines = output.splitlines(keepends=True)
    # Markdown 解析器可能忽略围栏外的链接定义，不能把额外正文当作排版丢掉。
    if any(line.strip() for line in lines[:start] + lines[end:]):
        raise ValueError("Markdown 围栏外不能附加其他内容。")
    closing = lines[end - 1].strip(" \t\r\n")
    if end <= start + 1 or len(closing) < len(token.markup) or set(closing) != {token.markup[0]}:
        raise ValueError("Markdown 围栏没有闭合。")
    # 逐行修复以模型返回的文本为准，正式原稿则不保留围栏占用的空行。
    return "".join(lines[start + 1:end - 1]), start + 1


def markdown_blocks(output: str) -> tuple[list, list[str]]:
    """解析整篇原稿，保留源行用于表格校验和报错。"""
    body, offset = unwrap_markdown(output)
    text = "\n" * offset + body
    parser = MarkdownIt("commonmark").enable("table")
    nodes = SyntaxTreeNode(parser.parse(text)).children
    if not nodes:
        raise ValueError("接口 Markdown 不能为空。")
    return nodes, text.splitlines()


def table_rows(node, lines: list[str], columns: set[str], optional: set[str] = frozenset(), *, offset: int = 0) -> list[PlanRow]:
    """表格解析器会自动补列和截列，先按源行核对宽度，禁止静默丢失约束。"""
    if node.type != "table":
        raise ValueError(f"第 {node.map[0]+1} 行应是包含 {'、'.join(sorted(columns))} 的 Markdown 表格。")
    header, rows = [], []
    for row in node.walk():
        if row.type != "tr":
            continue
        line = row.map[0]
        cells = [plain(cell.children[0].content) for cell in row.children]
        if not header:
            header = cells
            invalid = set(header) - columns - optional
            missing = columns - set(header)
            if invalid or missing or len(header) != len(set(header)):
                affected = [line + 1 - offset]
                # 非法可选列里的值不能换个列名就保留下来，只允许同时修正该列实际占用的行。
                if invalid and not missing:
                    indices = [i for i, name in enumerate(header) if name in invalid]
                    for data in node.walk():
                        if data.type == "tr" and data.map[0] != line and any(
                                plain(data.children[i].children[0].content) for i in indices):
                            affected.append(data.map[0] + 1 - offset)
                raise PlanLineError(f"表头错误，检查重复列，缺少 {sorted(missing)}，未知 {sorted(invalid)}。"
                                    f"允许的可选列为 {sorted(optional)}。", *affected)
            continue
        raw = escapedSplit(lines[line].strip())
        if raw and not raw[0]:
            raw.pop(0)
        if raw and not raw[-1]:
            raw.pop()
        if len(raw) != len(header):
            raise PlanLineError("列数与表头不符，联合类型请用 oneOf 或 anyOf。", line + 1 - offset)
        rows.append(PlanRow(dict(zip(header, cells, strict=True)), line + 1 - offset))
    if not rows:
        raise ValueError(f"第 {node.map[0]+1} 行的表格缺少数据行。")
    return rows


def flag(value: str, label: str) -> bool:
    """布尔列接受明确的中英文布尔值，仅可空列留空时沿用省略整列的默认值。"""
    if value.casefold() in {"是", "true"}:
        return True
    if value.casefold() in {"否", "false"} or (label == "可空" and not value):
        return False
    raise ValueError(f"{label} 必须填写是或否。")


def names(value: str) -> list[str]:
    """读取逗号分隔的清单，保留顺序并拒绝空项与重复值。"""
    if not value or value == "无":
        return []
    values = [plain(item) for item in re.split("[,，]", value)]
    if not all(values) or len(set(values)) != len(values):
        raise ValueError(f"清单包含空项或重复项：{value}")
    return values


def field_type(value: str, depth: int = 0) -> dict:
    """解析具名类型、基础类型、数组后缀和联合类型，限制异常嵌套深度。"""
    value = value.strip()
    if depth > 24:
        raise ValueError("字段类型嵌套过深。")
    if value.endswith("[]"):
        return {"type": "array", "items": field_type(value[:-2], depth + 1)}
    if value in SCALARS:
        return {"type": value}
    union = re.fullmatch(r"(oneOf|anyOf)\((.+)\)", value)
    if union:
        # 只在当前括号层切分，嵌套的联合和数组保留完整类型。
        body = union[2]
        branches = []
        start = level = 0
        for pos, char in enumerate(body + ","):
            if char == "(":
                level += 1
            elif char == ")":
                level -= 1
            elif char in ",，" and level == 0:
                branch = field_type(body[start:pos], depth + 1)
                if branch in branches:
                    raise ValueError(f"联合类型有重复分支：{value}")
                branches.append(branch)
                start = pos + 1
            if level < 0:
                raise ValueError(f"类型括号不匹配：{value}")
        if level or len(branches) < 2:
            raise ValueError(f"联合类型至少需要两个有效分支：{value}")
        return {union[1]: branches}
    if re.fullmatch(NAME, value) and value not in {"null", "object", "array", "oneOf", "anyOf"}:
        return {"$ref": value}
    raise ValueError(f"字段类型无效：{value}")


def _literal(value: str, kind: str):
    """数值与布尔枚举按声明类型读取，字符串保留前导零。"""
    if kind == "string":
        return value
    if kind == "boolean" and value in ("true", "false"):
        return value == "true"
    if kind in {"number", "integer"} and re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?", value):
        number = json.loads(value)
        if isinstance(number, int) or (kind == "number" and math.isfinite(number)):
            return number
    raise ValueError(f"{value} 不符合 {kind} 类型。")


def _numeric_bounds(row: dict, kind: str) -> dict:
    """只提取数值字段中独立的上下限短语，与专用列交叉核对，不改动说明原文。"""
    bounds = {}
    for column, key in (("最小值", "minimum"), ("最大值", "maximum")):
        if row.get(column):
            bounds[key] = _literal(row[column], kind)
    # 按完整短语匹配，避免把示例、单位、日期和其他字段的数字当成本字段边界。
    for part in re.split(r"[，；;。]|,(?!\d)", row.get("说明", "")):
        match = re.fullmatch(r"(最小值?|最大值?|>=|<=|≥|≤)\s*(?:为|是|[：:=])?\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", part.strip())
        if not match:
            continue
        key = "minimum" if match[1] in {"最小", "最小值", ">=", "≥"} else "maximum"
        value = _literal(match[2], kind)
        if key in bounds and bounds[key] != value:
            label = "最小值" if key == "minimum" else "最大值"
            raise ValueError(f"{label}存在冲突：{bounds[key]} 与 {value}，请只保留一个明确的{label}。")
        bounds[key] = value
    if "minimum" in bounds and "maximum" in bounds and bounds["minimum"] > bounds["maximum"]:
        raise ValueError("最小值不能超过最大值。")
    return bounds


def field_schema(row: dict) -> dict:
    """先约束非空值，再包裹可空分支。必填属于父对象，与可空互相独立。"""
    schema = field_type(row["类型"])
    kind = schema.get("type")
    if row.get("枚举值"):
        if kind not in SCALARS:
            raise ValueError("枚举值只适用于基础类型。")
        values = [_literal(plain(item), kind) for item in re.split("[,，]", row["枚举值"])]
        if "" in values or len(values) != len(set(values)):
            raise ValueError("枚举值不能为空或重复。")
        schema["enum"] = values
    if kind in {"integer", "number"}:
        schema.update(_numeric_bounds(row, kind))
    elif row.get("最小值") or row.get("最大值"):
        raise ValueError(f"{row['类型']} 不支持最小值或最大值。")
    for low, high, minimum, maximum, allowed in (
        ("最小长度", "最大长度", "minLength", "maxLength", {"string"}),
        ("最少项", "最多项", "minItems", "maxItems", {"array"}),
    ):
        for column, key in ((low, minimum), (high, maximum)):
            if row.get(column):
                if kind not in allowed:
                    raise ValueError(f"{row['类型']} 不支持{column}。")
                schema[key] = _literal(row[column], "integer")
                if schema[key] < 0:
                    raise ValueError(f"{column}不得为负。")
        if minimum in schema and maximum in schema and schema[minimum] > schema[maximum]:
            raise ValueError(f"{low}不能超过{high}。")
    if row.get("正则表达式"):
        if kind != "string":
            raise ValueError("正则表达式只适用于字符串。")
        schema["pattern"] = row["正则表达式"]
    if row.get("格式"):
        if kind not in SCALARS:
            raise ValueError("格式只适用于基础类型。")
        schema["format"] = row["格式"]
    if row.get("默认值"):
        default = _literal(row["默认值"], kind)
        if "enum" in schema and default not in schema["enum"]:
            raise ValueError("默认值不在枚举范围内。")
        schema["default"] = default
    if flag(row.get("可空", "否"), "可空"):
        schema = {"anyOf": [schema, {"type": "null"}]}
    if row.get("说明"):
        schema["description"] = row["说明"]
    return schema


def object_table(node, lines: list[str], *, request: bool, frozen: dict | None = None) -> dict:
    """将平铺表格分组，拒绝重复字段，批次必填性以冻结目录为准。"""
    required_columns = {"所属对象", "字段", "类型"}
    if request and frozen is None:
        required_columns.add("必填")
    definitions = {}
    rows = table_rows(node, lines, required_columns, OPTIONS | {"必填"})
    for row in unique_rows(rows, "所属对象", "字段"):
        with at_row(row):
            owner, name = row["所属对象"], row["字段"]
            if not re.fullmatch(NAME, owner) or not re.fullmatch(NAME, name):
                raise ValueError(f"无效的对象或字段名：{owner}.{name}")
            if frozen and owner != frozen["name"]:
                raise ValueError(f"当前字段组只允许定义 {frozen['name']}。")
            obj = definitions.setdefault(owner, {"type": "object", "properties": {}})
            if name in obj["properties"]:
                raise ValueError(f"字段重复键：{owner}.{name}")
            try:
                obj["properties"][name] = field_schema(row)
                if "必填" in row:
                    required = flag(row["必填"], "必填")
                    if frozen and required != (name in frozen["required"]):
                        raise ValueError("必填列与冻结目录不一致。")
                    if required and not request and frozen is None:
                        raise ValueError("响应字段不声明必填。")
                    if required:
                        obj.setdefault("required", []).append(name)
            except ValueError as exc:
                raise ValueError(f"{owner}.{name}：{exc}") from exc
    return definitions

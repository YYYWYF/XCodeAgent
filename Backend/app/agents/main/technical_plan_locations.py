"""按结构化诊断、表内身份和原始行号定位技术规划错误，不对全文做模糊文本搜索。"""

from dataclasses import dataclass
import html
import re

from pydantic import ValidationError

from app.agents.main.technical_plan_catalog_conflict import CatalogContractConflict
from app.agents.main.technical_plan_contract_batch_validation import schema_refs
from app.agents.main.technical_plan_line_errors import PlanLineError, RowIssue
from app.agents.main.technical_plan_markdown_fields import (
    field_type, header_name, markdown_blocks, plain, section_title, table_note,
)


@dataclass(frozen=True)
class Line:
    """一条可定位的标题、表头或数据行。"""

    number: int
    title: str
    cells: dict[str, str]
    header: int = 0
    kind: str = ""
    expected: str = ""


def line_index(text: str) -> list[Line]:
    """仅失败时重建本次原文坐标，保持与解析器相同的 Markdown 分词及转义规则。"""
    nodes, lines = markdown_blocks(text)
    title = ""
    result = []
    for node in nodes:
        if node.type == "heading":
            title = section_title(node.children[0].content)
            result.append(Line(node.map[0]+1, title, {}))
        if node.type == "paragraph" and title.startswith("接口 "):
            if table_note(node.children[0].content):
                continue
            for number in range(*node.map):
                meta = re.match(r"(需要登录|错误码)[：:]", plain(lines[number]))
                if meta:
                    result.append(Line(number+1, title, {}, kind="metadata", expected=meta[1]))
                elif number == node.map[0]:
                    result.append(Line(number+1, title, {}, kind="route"))
        if node.type != "table":
            continue
        headers = []
        for row in node.walk():
            if row.type != "tr":
                continue
            values = [html.unescape(plain(cell.children[0].content)) for cell in row.children]
            number = row.map[0]+1
            if not headers:
                headers, start = [header_name(value) for value in values], number
                result.append(Line(number, title, {}, number))
            else:
                result.append(Line(number, title, dict(zip(headers, values, strict=True)), start))
    return result


def _path_rows(rows: list[Line], path: tuple, section: str) -> list[Line]:
    """按已知校验对象的数组下标取原始记录，局部校验的下标只在对应分组内使用。"""
    if not path:
        return []
    key, *rest = path
    candidates = []
    if key == "pages" and len(rest) >= 2 and rest[1] == "references":
        # 单页文案校验总是从 pages[0] 起算。最终整体校验按原文页面依赖章节的顺序取页。
        if not section.startswith("页面 "):
            return []
        return _path_rows(rows, tuple(rest[1:]), section)
    if key in ("entities", "contracts", "api_contracts"):
        title = "实体" if key == "entities" else "接口分组"
        candidates = [r for r in rows if r.title == title]
        if section and section.startswith(("接口 ", "实体字段 ")) and len(rest) >= 2:
            return _path_rows(rows, tuple(rest[1:]), section)
        if not candidates and rest[:1] == [0] and len(rest) > 1 and rest[1] in ("fields", "schemas", "endpoints"):
            # 分段字段或契约没有总目录，校验器创建的单项外层不占用 Markdown 行。
            return _path_rows(rows, tuple(rest[1:]), "")
    elif key == "fields":
        candidates = [r for r in rows if r.title.split(" ")[0] == "实体字段" and (not section or r.title == section)]
    elif key == "endpoints":
        candidates = [r for r in rows if "方法" in r.cells and (not section or r.title == section)]
    elif key == "schemas" and len(rest) >= 3 and rest[1] == "properties":
        candidates = [r for r in rows if r.cells.get("所属对象") == rest[0] and r.cells.get("字段") == rest[2]
                      and (not section or r.title == section.replace("接口 ", "数据类型 ", 1))]
        return candidates if len(candidates) == 1 else []
    elif key == "references" and rest and rest[0] in ("endpoint_dependencies", "action_implementations"):
        table = "页面依赖 " if rest.pop(0) == "endpoint_dependencies" else "页面操作 "
        candidates = [r for r in rows if r.title == table + section.removeprefix("页面 ")]
    if not rest or not isinstance(rest[0], int) or rest[0] >= len(candidates):
        return []
    current = candidates[rest[0]]
    if len(rest) > 1 and rest[1] in ("fields", "endpoints", "schemas"):
        nested = ("实体字段 " if key == "entities" else "接口 ") + current.cells.get("标识", "")
        return _path_rows(rows, tuple(rest[1:]), nested)
    return [current]


def _find(rows: list[Line], issue: ValueError, section: str) -> list[Line]:
    """仅识别校验器明确给出的字段路径或业务身份；没有对应记录时不允许扩大修复范围。"""
    if isinstance(issue, CatalogContractConflict):
        if not any("endpoints" in group for group in issue.contracts):
            return [r for r in rows if r.title == "接口分组" and r.cells.get("标识") in issue.contract_ids]
        return [r for r in rows if "方法" in r.cells and r.cells.get("接口") in issue.endpoint_ids]
    if isinstance(issue, ValidationError):
        return _path_rows(rows, issue.errors(include_input=False)[0]["loc"], section)
    message = str(issue).split("；")[0]
    path = re.match(r"TechnicalPlan 字段 (\S+) 的自然语言", message)
    if path:
        keys = tuple(int(k) if k.isdigit() else k for k in re.split(r"[.\[\]]+", path[1]) if k)
        return _path_rows(rows, keys, section)
    if match := re.match(r"实体 (\S+) 的枚举字段 (\S+) 缺少", message):
        return [r for r in rows if r.title in ("实体字段", "实体字段 " + match[1]) and r.cells.get("字段") == match[2]]
    if match := re.match(r"页面 (\S+) 的 (?:业务 |直接业务 |组合 )?(?:操作|action|业务步骤) ([^\s。]+)", message):
        action, _, step = match[2].partition("/")
        return [r for r in rows if r.title == "页面操作 " + match[1] and r.cells.get("操作") == action
                and (not step or r.cells.get("步骤") == step)]
    if match := re.match(r"(?:Page|页面) (\S+) (?:references unknown endpoint |引用[了]?不存在的 endpoint：)([^。\s]+)", message):
        return [r for r in rows if r.title == "页面依赖 " + match[1] and r.cells.get("接口") == match[2].rstrip(".")]
    if match := re.fullmatch(r"Schema (\S+) references unknown schema (\S+)\.", message):
        # 类型可包含数组或联合分支，按同一分组、所属对象及实际引用定位，禁止按子串误匹配。
        return [r for r in rows if r.title.startswith("数据类型 ")
                and (not section or r.title == section.replace("接口 ", "数据类型 ", 1))
                and r.title.removeprefix("数据类型 ") + "." + r.cells.get("所属对象", "") == match[1]
                and r.cells.get("类型", "object") != "object"
                and match[2] in schema_refs(field_type(r.cells["类型"]))]
    if match := re.match(r"(?:Contract \S+ 接口目录越界：|TechnicalPlan )?Endpoint (\S+) ", message):
        return [r for r in rows if "方法" in r.cells and r.cells.get("接口") == match[1]]
    if match := re.match(r"类型 (\S+) 缺少定义", message):
        return [r for r in rows if r.cells.get("类型", "").removesuffix("[]") == match[1]]
    if match := re.match(r"冻结 Schema 目录 (\S+) 漏声明引用", message):
        return [r for r in rows if r.cells.get("类型名") == match[1]]
    return []


def locate(text: str, error: ValueError) -> tuple[list[Line], bool]:
    """原生行号优先，其次精确的表格身份，拒绝未定位或匹配多处的普通诊断。"""
    index = line_index(text)
    issue = getattr(error, "issue", error)
    if isinstance(issue, PlanLineError):
        error = issue
        selected = [r for r in index if r.number in error.numbers]
        if error.route:
            selected = [Line(r.number, r.title, {}, kind="route", expected=error.route) for r in selected if r.kind == "route"]
        return (selected, error.duplicate) if len(selected) == len(error.numbers) else ([], False)
    rows = [r for r in index if r.cells]
    section = getattr(error, "section", "")
    if not section and (match := re.match(r"TechnicalPlan 字段 pages\[(\d+)\]\.references\.", str(issue))):
        pages = [r.title.removeprefix("页面依赖 ") for r in index
                 if not r.header and not r.kind and r.title.startswith("页面依赖 ")]
        if int(match[1]) < len(pages):
            section = "页面 " + pages[int(match[1])]
    if isinstance(issue, RowIssue):
        selected = [r for r in rows if (not issue.title or r.title == issue.title)
                    and all(r.cells.get(key) == val for key, val in issue.identity.items())]
        duplicate = issue.duplicate and bool(selected)
        return (selected, duplicate) if duplicate or len(selected) == 1 else ([], False)
    selected = _find(rows, issue, section)
    if match := re.match(r"类型 (\S+) 缺少定义", str(issue)):
        selected.extend(r for r in index if not r.header and r.title in ("请求体 " + match[1], "响应体 " + match[1]))
    return (selected, False) if len(selected) == 1 or isinstance(issue, CatalogContractConflict) else ([], False)

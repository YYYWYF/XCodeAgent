"""仅在首稿按 Markdown 的实际列表归属整理简写，不跨操作、功能和页面提取内容。"""

import re

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

from app.services.prd_action_results import NEGATIVE_CONFIRM, confirmation_note
from app.services.prd_catalog import ending
from app.services.prd_format import chapter_label, labeled, plain_id
from app.services.prd_inline import ARROW, CODE, empty_marker, identified_text, marker_label

_LISTS = {"bullet_list", "ordered_list"}
_PAGE_KINDS = {"信息", "复用信息", "操作", "跳转", "业务操作", "页面跳转", "组合操作"}
_ACCEPT = {"验收", "验收项", "验收标准", "验收条件"}
_OUTCOME = {"成功后", "失败后", "成功时", "失败时", "成功", "失败"}
_CONFIRM = r"(?:(?:需要?|须)(?:二次)?确认|二次确认)"


def _paragraph(item: SyntaxTreeNode) -> str:
    """仅折叠同一段落中明确缩进的续行，不跨过空段、列表或代码块。"""
    if not item.children or item.children[0].type != "paragraph":
        return ""
    value = item.children[0].children[0].content
    if "\n" not in value:
        return value
    # Markdown 的惰性续行可能是丢失列表符的另一操作。结构起始词必须交给严格校验。
    parts = value.splitlines()
    if any(re.match(r"(?:操作|信息|跳转|业务操作|页面跳转|组合操作|失败后|成功后|需确认|[-*+] |\d+[.)] )", p.lstrip())
           for p in parts[1:]):
        return ""
    return re.sub(r"(?<=[：:，。；、])\n\s*", "", value).replace("\n", " ")


def _replace(lines: list[str], item: SyntaxTreeNode, row: str) -> None:
    """仅覆盖被读取的段落，保留段尾换行和其余节点的原始行号。"""
    start, stop = item.children[0].map
    if stop > start+1 and any(not r.startswith((" ", "\t")) for r in lines[start+1:stop]):
        return
    lines[start] = row + ending(lines[stop-1])
    for n in range(start+1, stop):
        lines[n] = ""


def _result(value: str, line: int) -> str:
    """确认说明保留原文，成功失败只转换显式结果标签，重复、未知及空结果不得合并。"""
    if NEGATIVE_CONFIRM.fullmatch(value.rstrip("。.")):
        return value
    value = re.sub(rf"^\*\*({_CONFIRM}|成功后?|成功时|失败后?|失败时)[：:]\*\*", r"\1：", value)
    match = re.fullmatch(rf"(?:{_CONFIRM}|\*\*{_CONFIRM}\*\*)\s*(.*)", value)
    if match:
        suffix = match[1].strip()
        if suffix in {"", "。", ".", "：", ":"}:
            return "需确认"
        if re.fullmatch(r"（.+）[。.]?|\(.+\)[。.]?", suffix):
            return "需确认：" + confirmation_note(suffix, line)
        if re.fullmatch(r"[:：]\s*\S.*", suffix):
            return "需确认：" + confirmation_note(suffix[1:].strip(), line)
    label = labeled(value, _OUTCOME)
    if label and label[1]:
        return label[0][:2] + "后：" + label[1]
    return ""


def _children(lines: list[str], item: SyntaxTreeNode, kind: str) -> None:
    """只接受同一动作的直接子项。组合步骤保持原顺序，成败结果不转换为执行步骤。"""
    group = item.children[1:]
    if not group or any(node.type not in _LISTS for node in group):
        return
    steps = kind == "组合操作"
    changes = []
    for node in group:
        for child in node.children:
            if len(child.children) != 1 or not (value := _paragraph(child)):
                return
            if steps:
                if node.type != "ordered_list":
                    return  # 无序及混合步骤沿用首稿现有的整组校验。
                label = labeled(value, {"操作", "跳转", "业务操作", "页面跳转"})
                if not label or not label[1]:
                    return
                name = {"操作": "业务操作", "跳转": "页面跳转"}.get(label[0], label[0])
                number = re.match(r"^\s*(\d+)[.)]\s+", lines[child.map[0]])
                if not number:
                    return
                row = f"  {number[1]}. {name} {plain_id(label[1])}"
            elif kind in {"操作", "业务操作"} and (result := _result(value, child.map[0]+1)):
                row = "  - " + result
            else:
                return
            changes.append((child, row))
    end = item.children[0].map[1]
    for child, row in changes:
        start, stop = child.children[0].map
        for n in range(end, start):
            if not lines[n].strip():
                lines[n] = ""
        _replace(lines, child, row)
        end = stop


def _page_item(lines: list[str], item: SyntaxTreeNode, value: str, in_feature: bool) -> None:
    """在页面位置识别目标、信息和动作，先读显式 ID，再交给目录分配缺失的编号。"""
    if not in_feature and len(item.children) == 1 and re.match(r"^(?:页面目标|\*\*页面目标\*\*)\s*[:：]", value):
        _replace(lines, item, value)
        return
    label = labeled(value, _PAGE_KINDS)
    if not label or not label[1]:
        return
    kind, body = label
    body = plain_id(body)
    if kind == "信息":
        body = re.sub(r"^\*\*([\u3400-\u9fff][^*`\n]+?)\*\*(?=[：:])", r"\1", body)
    if kind in {"跳转", "页面跳转"}:
        body = re.sub(rf"({ARROW}\s*)\*\*({CODE})\*\*", r"\1\2", body)
    # 连续编号的平级结果仍须由目录检查前一项序号，不能提前抹掉序号。
    ordered = re.match(r"^(\d+[.)])\s+", lines[item.map[0]])
    prefix = ordered[1] if ordered and kind in {"操作", "跳转", "信息"} else "-"
    _replace(lines, item, f"{prefix} {kind} {body}")
    _children(lines, item, kind)


def _simple_item(section: str, value: str, acceptance: bool) -> str:
    """按章节限定可补编号的清单，损坏 ID、引用和未声明的授权保持原样。"""
    if section == "业务参与者":
        label = labeled(value, {"角色", "参与者"})
        if label and identified_text(plain_id(label[1])):
            return "- " + plain_id(label[1])
    if section == "功能需求":
        label = labeled(value, _ACCEPT)
        if label and label[1]:
            return "- 验收 " + label[1]
        if acceptance and re.match(r"^[\u3400-\u9fff]", value) and not re.match(
                r"验收|待定|待补|示例[：:]|说明[：:]|无[。.]?$", value):
            return "- 验收 " + value
    if section == "跨页验收":
        label = labeled(value, {"场景"})
        if label and label[1]:
            return "- 场景 " + label[1]
        if re.match(r"^[\u3400-\u9fff]", value):
            return "- " + value
    if section == "权限要求":
        label = labeled(value, {"页面访问", "操作", "功能操作", "页面"})
        if label and label[1] and re.search("[：:]", label[1]):
            return "- " + label[0] + " " + plain_id(label[1])
    return ""


def normalize_lists(lines: list[str]) -> list[str]:
    """按顶层 Markdown 节点和源行定位处理，代码围栏、引用及嵌套清单不作为独立声明。"""
    nodes = SyntaxTreeNode(MarkdownIt().enable("table").parse("".join(lines))).children
    section, feature, acceptance = "", False, False
    for i, node in enumerate(nodes):
        if node.type == "heading" and node.tag != "h4":
            feature, acceptance = node.tag == "h3", False
            if node.tag == "h1":
                section = chapter_label(node.children[0].content)
            continue
        if section == "功能需求" and feature and node.type in {"heading", "paragraph"}:
            last = node.map[1]-1
            if marker_label(lines[last]) in {"验收项", "验收标准", "验收条件"}:
                lines[last] = "验收项" + ending(lines[last])
                acceptance = True
            elif node.tag == "h4" and marker_label(node.children[0].content) == "验收项":
                acceptance = True
            continue
        if section in {"权限要求", "跨页验收"} and nodes[i-1].tag == "h1" and (
                i+1 == len(nodes) or nodes[i+1].tag == "h1"):
            # 只有独占整个章节的一条声明才能代表空清单。
            single = node.type in _LISTS and len(node.children) == 1
            row = lines[node.map[0]].strip()
            if single:
                row = re.sub(r"^(?:[-+*]|\d+[.)])\s+", "", row)
            other = any(r.strip() for r in lines[node.map[0]+1:node.map[1]])
            if (single or node.type == "paragraph") and not other and empty_marker(row, cross=section == "跨页验收"):
                lines[node.map[0]] = "无" + ending(lines[node.map[0]])
                continue
        if node.type not in _LISTS:
            continue
        for item in node.children:
            value = _paragraph(item)
            if not value:
                continue
            if section == "页面规划":
                _page_item(lines, item, value, feature)
            elif len(item.children) == 1:
                # 验收、场景等在正式文档中支持续行。只整理首行标签，保留后续正文和换行。
                first = item.children[0].children[0].content.split("\n", 1)[0]
                if row := _simple_item(section, first, acceptance):
                    start = item.map[0]
                    lines[start] = row + ending(lines[start])
    return "".join(lines).splitlines(keepends=True)

"""需求文档的公共排版规则。只识别约定的结构位置，不替换正文中的同名文字。"""

import re

from markdown_it import MarkdownIt

from app.services.prd_inline import CODE, marker_label

CHAPTERS = {"产品概述", "业务参与者", "功能需求", "页面规划", "权限要求", "业务流程", "跨页验收"}
_HEADINGS = CHAPTERS | {"功能目录", "页面目录"}
_NUMBER = re.compile(r"^(?:[0-9]+|[一二三四五六七八九十]+)[.、．]\s*")
_LABEL = re.compile(r"^(?:\*\*([^*：:\s]+)[：:]?\*\*|([^*：:\s`]+))(?=[\s：:`]|$)[ \t　]*[：:]?[ \t　]*")
_BOLD_ID = re.compile(rf"^\*\*({CODE})\*\*(?=[ \t　：:]|$)")


def chapter_label(value: str) -> str:
    """只对已知章名去除编号，未知、重复和缺失章节仍由调用方拒绝。"""
    label = marker_label(value)
    plain = marker_label(_NUMBER.sub("", label))
    return plain if plain in _HEADINGS else label


def labeled(value: str, names: set[str]) -> tuple[str, str] | None:
    """完整匹配结构标签，允许加粗、冒号和留白，避免截断“验收项”等较长词。"""
    value = re.sub(r"^\*\*([^*：:\s]+)[：:]\*\*", r"**\1**：", value)
    match = _LABEL.match(value)
    if not match:
        return None
    name = match[1] or match[2]
    if name not in names:
        return None
    return name, value[match.end():]


def plain_id(value: str) -> str:
    """只处理标识所在位置的完整加粗 ID，保留损坏标识以供诊断。"""
    return _BOLD_ID.sub(r"\1", value)


def heading_view(text: str) -> str:
    """整稿、分段、目录和重建共用标题视图，保留原始换行、标题层级、ID 和名称。"""
    text = text.removeprefix("\ufeff")
    lines = text.splitlines(keepends=True)
    for token in MarkdownIt().parse(text):
        if token.type != "heading_open" or token.level or token.markup not in {"#", "##", "###", "####"}:
            continue
        n = token.map[0]
        row = lines[n].rstrip("\r\n")
        marker = token.markup
        value = row.lstrip()[len(marker):].strip()
        if marker == "#":
            title = chapter_label(value)
            if title not in _HEADINGS:
                continue
        elif marker == "####":
            if marker_label(value) not in {"验收项", "验收标准", "验收条件"}:
                continue
            title = "验收项"
        else:
            match = labeled(value, {"功能"} if marker == "###" else {"模块", "页面"})
            if not match or not match[1]:
                continue
            kind, body = match
            body = re.sub(rf"^({CODE})[ \t　]*[：:][ \t　]*(?=\S)", r"\1 ", plain_id(body))
            title = kind + " " + body
        lines[n] = marker + " " + title + lines[n][len(row):]
    return "".join(lines)


def permission_header(value: str) -> str:
    """权限表头仅忽略间距和 ID 的大小写，不将禁止角色等其它列当成授权。"""
    return re.sub(r"(?i)id$", "ID", "".join(marker_label(value).split()))


def grant_cell(value: str) -> str:
    """只在整格均为角色 ID 时去掉加粗和句号，角色是否存在、重复仍需单独核对。"""
    stripped = re.sub(r"[。.]\s*$", "", value.strip()).rstrip()
    token = rf"(?:{CODE}|\*\*{CODE}\*\*)"
    if not re.fullmatch(rf"{token}(?:\s*[,，、]\s*{token})*", stripped):
        return value
    return stripped.replace("**", "")

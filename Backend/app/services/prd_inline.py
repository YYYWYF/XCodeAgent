"""需求 Markdown 的行内格式。只解析结构标记，不改写原稿或猜测引用。"""

import re

from app.services.prd_repair import PrdFormatError

ID = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*"
CODE = rf"(?:`{ID}`|{ID})"
ARROW = r"(?:→|->)"


def marker_label(text: str) -> str:
    """识别固定栏目名，允许冒号在加粗标记的内侧或外侧。"""
    value = text.strip().rstrip("：:").strip()
    if value.startswith("**") and value.endswith("**"):
        value = value[2:-2].strip().rstrip("：:").strip()
    return value


def empty_marker(text: str, *, cross: bool = False) -> bool:
    """只认整项空声明，跨页验收的专用空表达不能被用来清空权限。"""
    name = r"无(?:跨页(?:场景|验收项?))?" if cross else "无"
    return bool(re.fullmatch(rf"(?:(?:{name}|\*\*{name}\*\*)\s*[。.]?|\*\*{name}[。.]\*\*)", text.strip()))


def identified_text(text: str, kinds: tuple[str, ...] = (), *, multiline=False) -> tuple[str, str, str] | None:
    """只在约定位置读取 ID。裸标识需要独立边界，带反引号的标识允许紧邻正文。"""
    if not multiline and "\n" in text:
        return None
    kind = ""
    if kinds:
        prefix = re.match(r"[^`a-zA-Z0-9_\n]+", text)
        if not prefix or (kind := marker_label(prefix[0])) not in kinds:
            return None
        text = text[prefix.end():]
        if not text.startswith("`") and not re.search(r"[\s：:]$|[：:]\*\*$", prefix[0]):
            return None
    match = re.match(rf"`({ID})`|({ID})(?=[ \t:：]|$)", text)
    if not match:
        return None
    key = match[1] or match[2]
    detail = text[match.end():].strip()
    return kind, key, re.sub(r"^[:：]\s*", "", detail)


def implicit_acceptance(nodes) -> bool:
    """省略标记时只允许说明段落加一张尾列表，排除显式命名的业务规则或示例清单。"""
    if len(nodes) < 2 or nodes[-1].type not in {"ordered_list", "bullet_list"}:
        return False
    for node in nodes[:-1]:
        if node.type != "paragraph" or re.search(r"(?m)^\s*(?:\*\*)?验收项", node.children[0].content):
            return False
    # 没有显式标记时不得借助模型修补普通列表，使其变成验收要求。
    for item in nodes[-1].children:
        if len(item.children) != 1 or item.children[0].type != "paragraph":
            return False
        fields = identified_text(item.children[0].children[0].content, multiline=True)
        if not fields or not fields[2]:
            return False
    last = nodes[-2].children[0].content.splitlines()[-1].strip()
    return not last.endswith((":", "：", ":**", "：**")) and not marker_label(last).endswith(
        ("规则", "示例", "例子", "如下", "清单", "步骤", "条件"))


def navigation(description: str, line: int, page_names: dict[str, str]) -> tuple[str, str]:
    """提取唯一的显式页面引用，保留目标后的业务说明，并在操作行报告错误。"""
    # 说明里可能有“菜单 → 详情”这样的操作路径，只认箭头后带明确 ID 的引用。
    targets = list(re.finditer(ARROW + rf"\s*(?:`({ID})`|({ID})(?=$|[\s。；;，,、！!（(或和/]|[.](?!\w)))", description))
    if len(targets) > 1:
        raise ValueError(f"L{line}: 跳转目标不唯一，请只保留一个目标页面 ID")
    target = targets[0] if targets else None
    if not target:
        malformed = "`" in description or re.search(ARROW + r"\s*[^\s。.;；]", description)
        reason = "跳转目标格式无效" if malformed else "缺少跳转目标"
        message = f"{reason}，请写成 说明 → `target_page_id`"
        # 只修复已有 ID 的写法，或补上原文点名的唯一页面。没有依据时不能由模型挑选页面。
        ids = set(re.findall(r"[a-zA-Z0-9_]+", description)) & page_names.keys()
        named = {key for key, name in page_names.items() if name in description}
        candidates = ids | named
        if len(candidates) == 1:
            key = next(iter(candidates))
            # 仅出现页面名称可能是在描述入口位置。没有 ID 时，要求明确写出目的地。
            destination = r"(?:进入|返回|前往|跳转到|打开)\s*" + re.escape(page_names[key]) + r"[。.]?"
            if not ids and (malformed or not re.fullmatch(destination, description)):
                raise ValueError(f"L{line}: {message}")
            if ids and not re.search(r"(?:→|->)\s*" + re.escape(key) + r"(?![a-zA-Z0-9_])|"
                                     + r"`" + re.escape(key) + r"`[。.]?$", description):
                raise ValueError(f"L{line}: {message}")
            raise PrdFormatError(line, message, f"保留操作和说明，唯一目标写成 → `{key}`。"
                                 "原文只写了页面名称时，保留名称并在末尾追加目标。",
                                 target=key, append_target=not ids)
        raise ValueError(f"L{line}: {message}")
    before, suffix = description[:target.start()].strip(), description[target.end():]
    # 并列 ID 或再次指定页面会产生歧义，说明中提到的普通字段则原样保留。
    key = target[1] or target[2]
    if (re.search(ARROW, suffix) or re.match(r"[\s、,，/或和]*`", suffix)
            or re.match(rf"[\s、,，/或和]+{ID}(?![a-zA-Z0-9_])", suffix)
            or any(word in page_names for word in re.findall(r"[a-zA-Z0-9_]+", suffix))):
        raise ValueError(f"L{line}: 跳转目标不唯一，请只保留一个目标页面 ID")
    if key not in page_names:
        raise ValueError(f"L{line}: 跳转目标不存在：{key}")
    if not before:
        raise ValueError(f"L{line}: 操作说明不能为空")
    # 单独的句末标点不进入操作名称。附加说明仍参与组合操作、二次确认等语义检查。
    if suffix.strip(" \t。.;；！!"):
        before += suffix
    return key, before.strip()

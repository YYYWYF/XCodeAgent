"""需求 Markdown 的行内格式。只解析结构标记，不改写原稿或猜测引用。"""

import re

from app.services.prd_repair import PrdFormatError

CODE = r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)*)`"
ARROW = r"(?:→|->)"


def marker_label(text: str) -> str:
    """识别固定栏目名，允许冒号在加粗标记的内侧或外侧。"""
    value = text.strip().rstrip("：:").strip()
    if value.startswith("**") and value.endswith("**"):
        value = value[2:-2].strip().rstrip("：:").strip()
    return value


def empty_marker(text: str) -> bool:
    """空清单和权限表外的冲突检查使用同一套“无”标记。"""
    return bool(re.fullmatch(r"(?:无|\*\*无\*\*)\s*[。.]?", text.strip()))


def identified_text(text: str, kinds: tuple[str, ...] = ()) -> tuple[str, str, str] | None:
    """以反引号定位 ID，允许类型、ID 和说明之间紧邻、留空或用冒号分隔。"""
    match = re.fullmatch(r"([^`\n]*)" + CODE + r"(.*)", text)
    if not match:
        return None
    prefix, key, detail = match.groups()
    kind = marker_label(prefix)
    if (kinds and kind not in kinds) or (not kinds and prefix.strip()):
        return None
    return kind, key, re.sub(r"^[:：]\s*", "", detail.strip())


def navigation(description: str, line: int, page_names: dict[str, str]) -> tuple[str, str]:
    """提取唯一的显式页面引用，保留目标后的业务说明，并在操作行报告错误。"""
    # 说明里可能有“菜单 → 详情”这样的操作路径，只认箭头后带明确 ID 的引用。
    target = re.search(ARROW + r"\s*" + CODE, description)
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
    if (re.search(ARROW, suffix) or re.match(r"[\s、,，/或和]*`", suffix)
            or any(key in page_names for key in re.findall(CODE, suffix))):
        raise ValueError(f"L{line}: 跳转目标不唯一，请只保留一个目标页面 ID")
    if target[1] not in page_names:
        raise ValueError(f"L{line}: 跳转目标不存在：{target[1]}")
    if not before:
        raise ValueError(f"L{line}: 操作说明不能为空")
    # 单独的句末标点不进入操作名称。附加说明仍参与组合操作、二次确认等语义检查。
    if suffix.strip(" \t。.;；！!"):
        before += suffix
    return target[1], before.strip()

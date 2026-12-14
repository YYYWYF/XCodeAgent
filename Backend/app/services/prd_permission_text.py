"""仅整理权限清单的展示文字，需求原文和规划使用的完整业务说明保持不变。"""

import re
from typing import Any

NAME_LIMIT = 32
DESCRIPTION_LIMIT = 128
_LINE_BREAKS_AND_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def _display_text(value: str, limit: int) -> str:
    """按初始化接口的 UTF-16 长度限制整理单行文字，并为超长文本保留省略号位置。"""
    parts = _LINE_BREAKS_AND_CONTROLS.split(value)
    text = " ".join(filter(None, (part.strip() for part in parts)))
    units = 0
    for index, char in enumerate(text):
        # 补充平面字符占两个单元，按完整字符截断，刚好达到上限时保留原文。
        units += 2 if ord(char) > 0xFFFF else 1
        if units >= limit:
            if units == limit and index == len(text) - 1:
                return text
            return text[:index].rstrip() + "…"
    return text


def project_permission_labels(rows: list[dict[str, Any]]) -> None:
    """只改新建清单行，阻止不同的原名在整理后变成无法区分的同名项。"""
    seen: dict[str, tuple[str, str]] = {}
    for row in rows:
        if "roleSeedKey" in row:
            target = f"角色 {row['roleSeedKey']}"
        elif row["type"] == "operation":
            # 用需求文档中的页面 ID 和操作 ID 定位，避免用户猜测拼接后的资源键。
            _, page_id, action_id = row["targetResourceRef"].split(":")
            target = f"操作 {page_id}/{action_id}"
        else:
            kind = "页面" if row["type"] == "page" else "系统资源"
            target = f"{kind} {row['resourceKey']}"
        original = row["name"]
        name = _display_text(original, NAME_LIMIT)
        if not name:
            raise ValueError(f"{target} 的名称为空，请在需求文档中填写名称。")
        if name in seen and seen[name][0] != original:
            raise ValueError(f"{seen[name][1]} 和{target} 的名称整理后相同，请在需求文档中改用不同的短名称。")
        seen[name] = (original, target)
        row["name"] = name
        row["description"] = _display_text(row["description"], DESCRIPTION_LIMIT)

"""首稿页面纠错只使用当前文档中的功能、页面和展示依据。"""

import re

from app.services.prd_inline import ARROW, CODE, ID, identified_text, marker_label


def missing_features(errors: list[str]) -> set[str]:
    """把覆盖错误拆成独立的功能，允许在多轮中逐个解决。"""
    return {key for error in errors if "未承接功能" in error for key in re.findall(rf"'({ID})'", error)}


def _catalog(text: str) -> tuple[dict[str, str], dict[str, str], dict[str, list[str]]]:
    """收集功能名称及其原始说明和验收文字，页面上的同名标题不算定义。"""
    features, pages, evidence = {}, {}, {}
    section = feature = ""
    for row in text.splitlines():
        if row.startswith("# "):
            section, feature = marker_label(row[2:]), ""
        elif section == "功能需求":
            if row.startswith("## "):
                feature = ""
            elif row.startswith("### "):
                entry = identified_text(row[4:], ("功能",))
                feature = entry[1] if entry else ""
                if entry:
                    features[feature] = entry[2]
                    evidence[feature] = []
            elif feature and row.strip() and marker_label(row) != "验收项":
                evidence[feature].append(re.sub(rf"^[-*+]\s+{CODE}\s+", "", row.strip()))
        elif section == "页面规划" and row.startswith("## "):
            entry = identified_text(row[3:], ("页面",))
            if entry:
                pages[entry[1]] = entry[2]
    return features, pages, evidence


def reference_fixes(text: str, errors: list[str]) -> dict[int, str]:
    """仅允许修正已报错的 ID，目的地或功能全名必须在原行唯一指向已声明对象。"""
    if not any("未定义功能" in error or "跳转目标不存在" in error for error in errors):
        return {}
    features, pages, _ = _catalog(text)
    lines = text.splitlines()
    fixes = {}
    for error in errors:
        match = re.fullmatch(rf"L(\d+): (未定义功能 |跳转目标不存在：)({ID})", error)
        if not match or not 0 < int(match[1]) <= len(lines):
            continue
        index, old = int(match[1]) - 1, match[3]
        row = lines[index]
        if match[2].startswith("未定义"):
            ref = identified_text(row[4:], ("功能",)) if row.startswith("### ") else None
            if not ref or ref[1] != old or not ref[2]:
                continue
            targets = [key for key, name in features.items() if name == ref[2]]
            prefix = r"^(### 功能\s+)"
        else:
            # 来源页、否定描述和只有错误编号的跳转不足以确定真实去向。
            if re.search(r"不|禁止|无需", row):
                continue
            targets = [key for key, name in pages.items() if name and re.search(
                rf"(?:进入|返回|前往|跳转到|打开)\s*{re.escape(name)}[。.]?\s*{ARROW}", row)]
            prefix = rf"({ARROW}\s*)"
        if len(targets) == 1:
            fixed, count = re.subn(prefix + rf"(?:`{old}`|{old}(?![a-z0-9_]))", rf"\g<1>`{targets[0]}`", row)
            if count == 1:
                fixes[index] = fixed
    return fixes


def coverage_evidence(text: str, errors: list[str]) -> dict[str, list[str]]:
    """未承接功能可以补充展示信息，但信息必须来自这个功能自己的描述或验收项。"""
    missing = missing_features(errors)
    if not missing:
        return {}
    features, _, evidence = _catalog(text)
    return {f"### 功能 `{key}` {name}": evidence[key] for key, name in features.items() if key in missing and name}


def _supported_information(detail: str, evidence: list[str]) -> bool:
    """展示说明须有连续原文，带栏目名时名称和正文分别核对，不能由别的功能借用。"""
    if len(detail) < 2:
        return False
    if any(detail in value for value in evidence):
        return True
    label, separator, description = detail.partition("：")
    return bool(separator and len(label) >= 2 and len(description) >= 2
                and any(label in value for value in evidence)
                and any(description in value for value in evidence))


def check_coverage_block(before: list[str], index: int, inserted: list[str], evidence: dict[str, list[str]]) -> bool:
    """只在页面已有功能组之间或页尾插入完整展示组，避免把后续操作挂到新标题下。"""
    if not evidence or not inserted or inserted[0] not in evidence:
        return False
    following = next((row for row in before[index:] if row.strip()), "# ")
    # 第一个功能决定页面主模块，插入内容不能抢占该位置，也不能导致旧信息重新编号。
    start = next((i for i in range(index-1, -1, -1) if before[i].startswith(("## ", "# "))), -1)
    if (start < 0 or not before[start].startswith("## 页面 ")
            or not any(row.startswith("### ") for row in before[start:index])
            or not following.startswith(("# ", "## ", "### "))):
        raise ValueError("请在目标页最后一个功能之后插入，不能改变已有操作的归属")
    if len(inserted) % 2:
        raise ValueError("每个未承接功能标题下须补一项原文已有的展示信息")
    end = next((i for i in range(index, len(before)) if before[i].startswith(("## ", "# "))), len(before))
    used = {entry[1] for row in before[start:end] if row.startswith("- ")
            and (entry := identified_text(row[2:], ("信息",)))}
    for title, row in zip(inserted[::2], inserted[1::2], strict=True):
        info = identified_text(row[2:], ("信息",)) if row.startswith("- ") else None
        if not info or not _supported_information(info[2], evidence.get(title, [])):
            raise ValueError("展示内容须逐字摘自对应功能的说明或验收项，不能新增字段或操作")
        if info[1] in used:
            raise ValueError("请为新信息使用页内唯一的 ID，保留原有信息编号")
        used.add(info[1])
    return True

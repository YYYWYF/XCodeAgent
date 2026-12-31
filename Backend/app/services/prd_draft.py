"""仅对模型的需求稿展开简写。用户保存、正式确认和磁盘回读仍使用严格解析器。"""

import re

from app.services.prd_action_draft import expand_actions
from app.services.prd_action_results import check_confirmation_scope
from app.services.prd_catalog import prepare_catalog
from app.services.prd_draft_lists import normalize_lists
from app.services.prd_format import grant_cell, heading_view, permission_header
from app.services.prd_grants import compile_intents
from app.services.prd_inline import ARROW, CODE, ID, identified_text, marker_label
from app.services.prd_repair import PrdFormatError

HEADER = "| 受控类型 | 功能或页面 ID | 默认授权角色 ID |"
RULE = re.compile(rf"[-*+]\s+(页面访问|功能操作)\s+({CODE}(?:\s*{ARROW}\s*{CODE})?)\s*[:：]\s*(.+)")
STRUCTURAL = re.compile(rf"^(\s*(?:#{{2,3}}|[-+*]|\d+[.)])\s+(?:(?:模块|功能|页面|信息|复用信息|业务操作|组合操作|页面跳转)\s+)?)\*\*({CODE})\*\*(?=\s|[：:]|$)")


def _roles(cell: str, known: set[str]) -> str:
    """只展开全部已声明且不重复的 ID 清单，保留否定、中文和附注供澄清。"""
    original = cell.strip()
    value = grant_cell(original)
    if re.fullmatch(rf"`{ID}(?:\s*[,，、]\s*{ID})+`", value):
        value = value[1:-1]
    if not re.fullmatch(rf"{CODE}(?:\s*[,，、]\s*{CODE})*", value):
        return original
    keys = [word.strip("`") for word in re.findall(CODE, value)]
    if not set(keys) <= known or len(keys) != len(set(keys)) or value == original:
        return original
    return ", ".join(f"`{key}`" for key in keys)


def _permissions(lines: list[str], roles: set[str]) -> list[str]:
    """完整列表可转换成正式表格。已有表格只按实际列名处理授权列。"""
    rows = [RULE.fullmatch(line.strip()) for line in lines if line.strip()]
    if rows and all(rows):
        newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
        table = [HEADER, "| --- | --- | --- |"]
        for match in rows:
            kind, subject, grants = match.groups()
            table.append(f"| {kind} | {subject} | {_roles(grants, roles)} |")
        return [newline.join(table) + (newline if lines[-1].endswith("\n") else "")]
    index = None
    for n, line in enumerate(lines):
        cells = line.split("|")
        start = int(not cells[0].strip())
        fields = cells[start:len(cells)-int(not cells[-1].strip())]
        if len(fields) != 3:
            continue
        labels = [permission_header(part) for part in fields]
        if set(labels) == {"受控类型", "功能或页面ID", "默认授权角色ID"}:
            index = labels.index("默认授权角色ID")
        elif index is not None:
            cell = fields[index]
            formatted = _roles(cell, roles)
            if formatted != cell.strip():
                cells[start+index] = cell.replace(cell.strip(), formatted)
                lines[n] = "|".join(cells)
    return lines


def _actions(lines: list[str], n: int) -> None:
    """只整理首稿中无权限引用的明确组合关系，保留顶层 ID 和用户确认标记。"""
    if n + 1 >= len(lines):
        return
    first, second = lines[n:n+2]
    # 连续两个明确的有序子步骤已经表达组合，只修复父项类型。
    if (first.startswith("- 业务操作 ") and n+2 < len(lines)
            and re.match(r"^  1\. (?:业务操作|页面跳转) ", second)
            and re.match(r"^  2\. (?:业务操作|页面跳转) ", lines[n+2])):
        lines[n] = first.replace("- 业务操作 ", "- 组合操作 ", 1)
        return
    head = re.fullmatch(rf"- 组合操作 ({CODE})(?: +(.+?))?", first.rstrip())
    one = re.fullmatch(rf"  1\. 业务操作 {CODE} (.+)", second.rstrip())
    if head and one and "需确认" not in first and "【孺牛联动】" not in first:
        rest = next((line for line in lines[n+2:] if line.strip()), "")
        if rest.startswith((" ", "\t")):
            return
        # 只有一个业务步骤时没有先后依赖，确认仍作用于同一顶层操作。
        detail = one[1]
        prefix = "需确认 " if detail.startswith("需确认 ") else ""
        label = (head[2] + "，") if head[2] else ""
        lines[n] = f"- 业务操作 {head[1]} {prefix}{label}{detail.removeprefix(prefix)}" + first[len(first.rstrip()):]
        lines[n+1] = ""
    action = re.fullmatch(rf"- 业务操作 ({CODE}) (.+)", first.rstrip())
    if not action or not re.match(rf"- 页面跳转 {CODE} .+成功后", second):
        return
    verb = re.match(rf"- 页面跳转 {CODE} (.+?)成功后", second)
    same_action = verb and len(verb[1]) >= 2 and action[2].removeprefix("需确认 ").startswith(verb[1])
    if (not (same_action or re.search(r"成功(?:时|后|则|[，。；])", first)) or "【孺牛联动】" in first
            or "需确认" in second or re.search(r"未成功|不成功|非成功|失败后|失败时跳转", first + second)):
        return
    # 同一功能恰有这一对操作，且原文明确给出成功依赖，才合并为有序步骤。
    if any(line.startswith("- ") and not line.startswith("- 信息 ") for line in _siblings(lines, n, -1)) or any(
            line.startswith("- ") and not line.startswith("- 信息 ") for line in _siblings(lines, n+1, 1)):
        return
    newline = "\r\n" if first.endswith("\r\n") else "\n"
    lines[n] = f"- 组合操作 {action[1]}{newline}  1. " + first[2:]
    lines[n+1] = "  2. " + second[2:]


def _siblings(lines: list[str], n: int, direction: int):
    """只观察同一功能的其他行，标题是明确边界。"""
    n += direction
    while 0 <= n < len(lines) and not lines[n].startswith("#"):
        yield lines[n]
        n += direction


def _page_items(lines: list[str], start: int, end: int) -> None:
    """仅处理新稿独立信息项。不改已被复用的 ID，不合并描述不同的信息。"""
    info = re.compile(rf"^[-+] 信息 ({CODE})\s+(.+)")
    used = set()
    block = "".join(lines[start:end])
    for n in range(start, end):
        match = info.match(lines[n])
        if not match:
            continue
        key = match[1].strip("`")
        if key in used and not re.search(rf"复用信息\s+`?{key}(?![a-z0-9_])", block):
            suffix = 2
            while re.search(rf"\b{key}_{suffix}\b", block) or f"{key}_{suffix}" in used:
                suffix += 1
            key = f"{key}_{suffix}"
            lines[n] = lines[n][:match.start(1)] + f"`{key}`" + lines[n][match.end(1):]
        used.add(key)


def _confirm_marker(line: str, number: int) -> str:
    """只移动独立的正向确认标记，保留确认条件、否定说明和其余原文。"""
    match = re.match(rf"^(\s*(?:[-+*]|\d+\.) (?:组合操作|业务操作|页面跳转) {CODE} )"
                     r"([^，。；：:]{1,24})[，,；;：:]\s*(?:需要?|须)(?:二次)?确认(?=[，,；;：:。\s]|$)", line)
    if match and not re.search(r"不|无|免|如果|仅|当|无需|已确认|需确认", match[2]):
        check_confirmation_scope(match[2], number)
        return match[1] + "需确认 " + match[2] + line[match.end():]
    return line


def _missing_heading(lines: list[str], features: dict[str, str]) -> None:
    """只有一个未承接功能且唯一缺标题页面在原文中直接点名该功能时，恢复缺失的引用行。"""
    unbound = set(features)
    page, blocks = False, []
    for n, line in enumerate(lines):
        if line.startswith("# "):
            page = marker_label(line[2:]) == "页面规划"
        if not page:
            continue
        if line.startswith("## "):
            blocks.append([])
        elif blocks:
            blocks[-1].append(n)
            if line.startswith("### "):
                ref = identified_text(line[4:].strip(), ("功能",))
                if ref:
                    unbound.discard(ref[1])
    missing = [block for block in blocks if not any(lines[n].startswith("### ") for n in block)]
    if len(missing) == len(unbound) == 1:
        key = next(iter(unbound))
        name = features[key]
        rows = missing[0]
        if len(name) < 2 or list(features.values()).count(name) != 1:
            return
        item = next((n for n in rows if lines[n].startswith("- ")), None)
        if item is not None and any(re.search(rf"(^|[：:，。；、 ]){re.escape(name)}", lines[n]) for n in rows):
            newline = "\r\n" if lines[item].endswith("\r\n") else "\n"
            lines[item] = f"### 功能 `{key}` {name}{newline}" + lines[item]


_BARE_ACCEPTANCE = re.compile(r"^(?:[-+*]\s+)?验收(?:\s+|[：:])")


def _normalize_feature_acceptance(lines: list[str]) -> None:
    """将首稿功能块末尾省略了 `验收项` 标题或列表符的 `验收 ...` 行补齐为规范验收列表。

    仅在 `# 功能需求` 的 `### 功能` 块尚无独立 `验收项` 标记且前面已有功能说明时生效，
    绝不编造新验收项或改写原文字。
    """
    in_features = False
    feature_ranges: list[tuple[int, int]] = []
    current_start: int | None = None
    for idx, line in enumerate(lines):
        if line.startswith("# "):
            if current_start is not None:
                feature_ranges.append((current_start, idx))
                current_start = None
            in_features = marker_label(line[2:]) == "功能需求"
        elif in_features and line.startswith("## "):
            if current_start is not None:
                feature_ranges.append((current_start, idx))
                current_start = None
        elif in_features and line.startswith("### "):
            if current_start is not None:
                feature_ranges.append((current_start, idx))
            current_start = idx
    if current_start is not None:
        feature_ranges.append((current_start, len(lines)))

    for start, end in reversed(feature_ranges):
        if any(
            marker_label(lines[i].strip()) == "验收项"
            or re.search(r"验收项[：:]?\s*$", lines[i].strip())
            for i in range(start + 1, end)
        ):
            continue
        non_empty = [i for i in range(start + 1, end) if lines[i].strip()]
        if len(non_empty) < 2:
            continue
        first_acc = next((i for i in non_empty if _BARE_ACCEPTANCE.match(lines[i].strip())), None)
        if first_acc is None or first_acc == non_empty[0]:
            continue
        trailing = [i for i in non_empty if i >= first_acc]
        if not all(_BARE_ACCEPTANCE.match(lines[i].strip()) for i in trailing):
            continue
        for i in trailing:
            stripped = lines[i].lstrip()
            if not stripped.startswith(("- ", "+ ", "* ")):
                lines[i] = "- " + stripped
        nl = "\r\n" if lines[first_acc].endswith("\r\n") else "\n"
        lines.insert(first_acc, f"验收项{nl}")


_PAGE_LEAD_INFO = re.compile(r"^[-+*]\s+(?:信息|复用信息)(?=\s|$)")


def _relocate_page_lead_info(lines: list[str]) -> None:
    """将首稿中误写在 `## 页面` 与首个 `### 功能` 之间的全页级 `- 信息` 归位到首个功能下。

    仅在页面已存在页面目标段落且全部前置列表项都是纯展示 `- 信息`/`- 复用信息` 时移动，
    绝不猜测 `- 操作`/`- 跳转` 的功能归属，保留原文、编号和行尾换行符不变。
    """
    in_pages = False
    page_ranges: list[tuple[int, int]] = []
    current_start: int | None = None
    for idx, line in enumerate(lines):
        if line.startswith("# "):
            if current_start is not None:
                page_ranges.append((current_start, idx))
                current_start = None
            in_pages = marker_label(line[2:]) == "页面规划"
        elif in_pages and line.startswith("## "):
            if current_start is not None:
                page_ranges.append((current_start, idx))
            current_start = idx
    if current_start is not None:
        page_ranges.append((current_start, len(lines)))

    # 倒序处理各页面块，避免索引偏移相互影响。
    for start, end in reversed(page_ranges):
        first_feature = next((i for i in range(start + 1, end) if lines[i].startswith("### ")), None)
        if first_feature is None:
            continue
        has_goal = False
        first_list: int | None = None
        for i in range(start + 1, first_feature):
            stripped = lines[i].strip()
            if not stripped:
                continue
            if re.match(r"^(?:[-+*]|\d+[.)])\s", stripped):
                first_list = i
                break
            has_goal = True
        if not has_goal or first_list is None:
            continue
        lead_indices: list[int] = []
        valid = True
        for i in range(first_list, first_feature):
            raw = lines[i]
            if not raw.strip():
                continue
            if raw[0].isspace() or not _PAGE_LEAD_INFO.match(raw):
                valid = False
                break
            lead_indices.append(i)
        if not valid or not lead_indices:
            continue
        moved = [lines[i] for i in lead_indices]
        for i in reversed(lead_indices):
            del lines[i]
        insert_at = first_feature - len(lead_indices) + 1
        lines[insert_at:insert_at] = moved


_COMBO_UNORDERED_STEP = re.compile(
    r"^[ \t]+[-*+]\s+(?:\d+[.)]\s+)?(业务操作|页面跳转|操作|跳转)(\s+.+)"
)


def _normalize_combo_steps(lines: list[str]) -> None:
    """将首稿 `- 组合操作` 下误写成无序或 `- 1.` 混合列表的子步骤规范为标准有序步骤 `  1. `。

    仅当该组合操作的全部缩进子行都明确是 `业务操作`/`页面跳转`/`操作`/`跳转` 时转换，
    保留原有顺序、标识、确认标记、跳转目标及行尾换行符不变。
    """
    in_pages = False
    n = 0
    while n < len(lines):
        line = lines[n]
        if line.startswith("# "):
            in_pages = marker_label(line[2:]) == "页面规划"
            n += 1
            continue
        if not in_pages or not line.startswith("- 组合操作 "):
            n += 1
            continue
        j = n + 1
        step_indices: list[int] = []
        while j < len(lines):
            raw = lines[j]
            if not raw.strip():
                j += 1
                continue
            if not raw[0].isspace():
                break
            step_indices.append(j)
            j += 1
        if step_indices and all(_COMBO_UNORDERED_STEP.match(lines[i].rstrip("\r\n")) for i in step_indices):
            for order, idx in enumerate(step_indices, 1):
                body = lines[idx].rstrip("\r\n")
                nl = lines[idx][len(body):]
                match = _COMBO_UNORDERED_STEP.match(body)
                assert match is not None
                kind = {"操作": "业务操作", "跳转": "页面跳转"}.get(match[1], match[1])
                lines[idx] = f"  {order}. {kind}{match[2]}{nl}"
        n = j


def assemble_prd(text: str, *, first: bool = True, generic: bool = False) -> str:
    """从同稿唯一功能定义补充页内标题，限于结构位置消除 ID 加粗和有序步骤的排版差异。"""
    lines = (heading_view(text) if first else text).splitlines(keepends=True)
    if first:
        _normalize_feature_acceptance(lines)
        lines = normalize_lists(lines)
        _relocate_page_lead_info(lines)
        _normalize_combo_steps(lines)
        text = "".join(lines)
        catalog = prepare_catalog(lines, generic=generic)
        lines = expand_actions(lines, catalog)
    section, features, roles = "", {}, set()
    group = None
    page_start = None
    actions = first and bool(re.search(r"(?m)^# 权限要求\s+无[。.]?\s*(?:^# |\Z)", text))
    for n, line in enumerate(lines):
        if first and line.startswith(("# ", "## ")) and page_start is not None:
            _page_items(lines, page_start, n)
            page_start = None
        if line.startswith("# "):
            section = marker_label(line[2:])
        elif section == "页面规划" and line.startswith("## "):
            page_start = n+1
        if section == "权限要求":
            if group is None and not line.startswith("# "):
                group = n
            continue
        if section not in {"业务参与者", "功能需求", "页面规划", "跨页验收"}:
            continue
        line = STRUCTURAL.sub(r"\1\2", line)
        if section == "页面规划":
            if first:
                # 孺牛联动标记已明确这是业务操作，只规范顶层标签和标记位置。
                body = line.rstrip("\r\n")
                marker = "【孺牛联动】"
                if body.startswith("- ") and body.count(marker) == 1:
                    fields = identified_text(body[2:], ("操作", "业务操作", "组合操作"))
                    if fields and marker in fields[2]:
                        body = body.replace(marker, "").rstrip()
                        if fields[0] == "操作":
                            body = re.sub(r"^- 操作(?=[ \t：:`])", "- 业务操作", body)
                        # 失败说明属于同一业务操作，吸收明确的失败说明行，保留真正子步骤供校验。
                        if fields[0] != "组合操作" and n + 1 < len(lines):
                            failure = re.fullmatch(r"[ \t]+[-*+]\s+(失败(?:时|后)?[：:][^\r\n]+)\s*", lines[n + 1])
                            if failure:
                                body += " " + failure[1].strip()
                                lines[n + 1] = ""
                        line = body + " " + marker + line[len(line.rstrip("\r\n")):]
            line = _confirm_marker(line, n+1)
        lines[n] = line
        if actions and section == "页面规划" and line.startswith("- "):
            _actions(lines, n)
        if section == "业务参与者":
            row = identified_text(re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line.strip()))
            if row and row[2]:
                roles.add(row[1])
        if line.startswith("### "):
            identity = identified_text(line[4:].strip(), ("功能",))
            if not identity:
                continue
            _, key, name = identity
            if section == "功能需求" and name:
                features[key] = name if key not in features else ""
            if section == "页面规划" and not name and features.get(key):
                lines[n] = line.rstrip("\r\n") + " " + features[key] + line[len(line.rstrip("\r\n")):]
    if first and page_start is not None:
        _page_items(lines, page_start, len(lines))
    if first:
        _missing_heading(lines, features)
    if group is not None:
        end = next((i for i in range(group, len(lines)) if lines[i].startswith("# ")), len(lines))
        intents = compile_intents(lines, group, end) if first else None
        lines[group:end] = intents or _permissions(lines[group:end], roles)
    return "".join(lines)


def fix_known_format(text: str, issue: PrdFormatError) -> str:
    """解析器已唯一定位跳转目标或组合列表时按原文修标记，不改操作次序、目标或说明。"""
    lines = text.splitlines(keepends=True)
    start = issue.line - 1
    if issue.target:
        row = lines[start]
        if issue.append_target:
            body = row.rstrip()
            lines[start] = body + f" → `{issue.target}`" + row[len(body):]
        else:
            lines[start] = re.sub(rf"`{re.escape(issue.target)}`(?=[。.]?\s*$)", f"→ `{issue.target}`", row)
    elif issue.end > issue.line and "组合操作" in str(issue):
        block = lines[start:issue.end]
        if all(re.match(r"^\s+[-*+]\s+(?:\d+[.)]\s+)?(业务操作|页面跳转)", line) for line in block):
            for i, row in enumerate(block):
                lines[start+i] = re.sub(r"^(\s+)[-*+]\s+(?:\d+[.)]\s+)?", rf"\g<1>{i+1}. ", row)
    return "".join(lines)

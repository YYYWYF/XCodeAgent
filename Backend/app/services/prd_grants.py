"""将首稿授权意图编译为平台的页面和顶层操作规则。只接受实际存在且唯一的对象。"""

import re
from dataclasses import dataclass

from app.services.prd_catalog import ending, unique
from app.services.prd_format import grant_cell
from app.services.prd_inline import ARROW, CODE, ID
from app.services.prd_parser import ParsedPrd, parse_prd

INTENT = re.compile(r"[-+*]\s+(?:(页面访问|功能操作|页面|操作)\s+)?([^：:|]+?)\s*[:：]\s*([^|]+)")
HEADER = "| 受控类型 | 功能或页面 ID | 默认授权角色 ID |"


class GrantIssue(ValueError):
    """无法无歧义编译的原始意图，保留行号供外层澄清。"""


@dataclass(frozen=True)
class Operation:
    """页面和动作共同确定一次授权，功能用于生成正式的 Markdown 引用。"""

    page: str
    feature: str
    key: str
    name: str
    step: str
    children: tuple[str, ...]


def _operations(doc: ParsedPrd) -> list[Operation]:
    """只给单次业务操作加成功跳转的组合建立等价入口，多次写入、独立确认均不映射。"""
    result = []
    for page in doc.product["pages"]:
        pid = page["pageId"]
        for action in page["actions"]:
            aid = action["actionId"]
            label = doc.pages[pid]["actions"][aid]
            name = re.split(r"[：:，,。；;]| → ", label["text"], maxsplit=1)[0].strip()
            steps = action.get("steps", [])
            step = ""
            if (len(steps) == 2 and steps[0]["type"] == "business" and steps[1]["type"] == "navigation"
                    and not any(s.get("requiresConfirmation") for s in steps)
                    and re.search(r"成功(?:后|时)", label["steps"][1]["text"])
                    and not re.search(r"未成功|失败|不成功|取消时", label["steps"][1]["text"])):
                step = steps[0]["stepId"]
            result.append(Operation(pid, label["feature"], aid, name, step, tuple(s["stepId"] for s in steps)))
    return result


def _allowed(raw: str, roles: dict[str, str], line: int) -> tuple[list[str], str]:
    """支持中文角色全名或完整 ID，拒绝否定、模糊匹配、重复角色及未知名称。"""
    grouped = re.fullmatch(rf"`{ID}(?:\s*[,，、]\s*{ID})+`", raw)
    if grouped:
        raw = raw[1:-1]
    keys = [unique(roles, name) for name in re.split(r"[,，、]", raw)]
    if not all(keys) or len(keys) != len(set(keys)):
        raise GrantIssue(f"L{line}: 引用未知角色或重复角色")
    if not grouped and keys == [word.strip().strip("`") for word in re.split(r"[,，、]", raw)]:
        return keys, raw
    return keys, ", ".join(f"`{key}`" for key in keys)


def _read_only(doc: ParsedPrd, feature: str) -> str:
    """只有唯一页面上仅供展示的功能，才有资格核对是否重复描述了相同的页面授权。"""
    links = [(p["pageId"], c) for p in doc.product["pages"] for c in p["coverage"] if c["featureId"] == feature]
    if len(links) == 1 and links[0][1].get("itemIds") and not links[0][1].get("actionIds"):
        return links[0][0]
    return ""


def _bind(doc: ParsedPrd, operations: list[Operation], kind: str, subject: str, line: int) -> tuple[str, str, str]:
    """显式功能引用只能在该功能下绑定。无前缀时页面与动作共用唯一性检查。"""
    parts = [item.strip() for item in re.split(ARROW, subject)]
    pages = {key: page["name"] for key, page in doc.pages.items()}
    features = {key: meta[0] for key, meta in doc.features.items()}
    page = unique(pages, parts[0])
    if not kind and len(parts) == 1 and page:
        if any(parts[0] in {op.name, op.key, f"`{op.key}`"} for op in operations):
            raise GrantIssue(f"L{line}: 权限对象无法定位，请明确是页面访问还是操作")
        kind = "页面"
    if kind in {"页面访问", "页面"}:
        if not page or len(parts) != 1:
            raise GrantIssue(f"L{line}: 权限对象无法定位，请核对页面")
        return "页面访问", page, f"`{page}`"
    scoped = operations
    key = parts[-1]
    if len(parts) > 2 or not all(parts):
        raise GrantIssue(f"L{line}: 权限对象无法定位")
    if kind == "功能操作":
        feature = unique(features, parts[0])
        scoped = [op for op in operations if op.feature == feature]
        if len(parts) == 1:
            read = _read_only(doc, feature)
            if read:
                return "只读", read, ""
            key = ""
    elif len(parts) == 2:
        scoped = [op for op in operations if op.page == page]
    matches = [op for op in scoped if not key or key in {op.key, f"`{op.key}`", op.name}]
    if page and len(parts) == 2 and kind == "操作" and not scoped:
        # 纯展示页可能重复列出“页面 → 只读功能”，仍须另有同范围的显式页面授权。
        feature = unique(features, key)
        if feature and _read_only(doc, feature) == page:
            return "只读", page, ""
    if key and not matches:
        # 未命中顶层动作才检查步骤，且同名步骤在所有候选中也必须唯一。
        nested = [op for op in scoped if key.strip("`") in op.children]
        if len(nested) == 1 and nested[0].step == key.strip("`"):
            matches = nested
    if len(matches) != 1:
        raise GrantIssue(f"L{line}: 权限无法唯一绑定，请明确页面和顶层操作")
    op = matches[0]
    return "功能操作", f"{op.page}/{op.key}", f"`{op.feature}` → `{op.key}`"


def compile_intents(lines: list[str], start: int, end: int) -> list[str] | None:
    """先只读核对页面结构，再一次性生成授权表。任何一行失败都不提交部分权限。"""
    rows = [(n, INTENT.fullmatch(lines[n].strip())) for n in range(start, end) if lines[n].strip()]
    if not rows or not all(match for _, match in rows):
        return None
    # 仅为收集可授权对象创建临时解析视图。此副本不会进入返回值、持久化或正式校验。
    try:
        doc = parse_prd("".join(lines[:start] + ["无\n"] + lines[end:]))
    except ValueError:
        return None
    roles = {key: re.split(r"[：:\s]", text, maxsplit=1)[0] for key, text in doc.roles.items()}
    operations = _operations(doc)
    table = [HEADER, "| --- | --- | --- |"]
    grants, views = {}, []
    for n, match in rows:
        kind, subject, raw = match.groups()
        ids, cell = _allowed(grant_cell(raw.strip()), roles, n+1)
        binding, target, ref = _bind(doc, operations, kind or "", subject, n+1)
        if binding == "只读":
            views.append((n, target, set(ids)))
        elif target in grants:
            if grants[target] != set(ids):
                raise GrantIssue(f"L{n+1}: 同一权限对象的授权范围冲突")
        else:
            grants[target] = set(ids)
            table.append(f"| {binding} | {ref} | {cell} |")
    for n, page, ids in views:
        if grants.get(page) != ids:
            raise GrantIssue(f"L{n+1}: 权限无法唯一绑定，只读信息没有对应操作或页面授权不一致")
    newline = ending(lines[start]) or "\n"
    return [newline.join(table) + ending(lines[end-1])]

"""把编译诊断绑定到章节、页面及原稿内已有的可选动作。"""
from dataclasses import dataclass
import re

from app.services.prd_action_draft import binding_choices
from app.services.prd_diagnostics import can_edit, clarification_reason, issue_counts
from app.services.prd_format import chapter_label
from app.services.prd_inline import identified_text
from app.services.prd_page_repair import missing_features, reference_fixes


@dataclass(frozen=True)
class Issue:
    """定位事实只用于选择安全修复方式，不能代替文档编译。"""

    message: str
    line: int
    section: str
    page: str
    feature: str
    action: str
    kind: str
    route: str


def diagnose(text: str, errors: list[str], *, first: bool) -> list[Issue]:
    """优先使用真实报错行；全局未承接诊断使用候选操作定位，不能拿 L1 当作编辑位置。"""
    rows = text.splitlines()
    choices = binding_choices(text, errors) if first else {}
    references = reference_fixes(text, errors) if first else {}
    result = []
    for error in errors:
        line = int(match[1]) if (match := re.match(r"L(\d+):", error)) else 0
        section = page = feature = action = ""
        missing = "未承接功能" in error
        info = re.search(r"页面 ([a-z0-9_]+) 的 information_items", error)
        if missing:
            line = next(iter(choices))+1 if len(choices) == 1 else 0
        if info:
            line = next((n for n, row in enumerate(rows, 1)
                         if row.startswith((f"## 页面 \x60{info[1]}\x60", f"## 页面 {info[1]} "))), 0)
        for row in rows[:line]:
            if row.startswith("# "):
                section, page, feature, action = chapter_label(row[2:]), "", "", ""
            elif row.startswith("## "):
                value = identified_text(row[3:], ("页面",))
                page, feature, action = value[1] if value else "", "", ""
            elif row.startswith("### "):
                value = identified_text(row[4:], ("功能",))
                feature, action = value[1] if value else "", ""
            elif row.startswith("- "):
                value = identified_text(row[2:], ("组合操作", "页面跳转", "业务操作", "操作"))
                action = value[1] if value else ""
        if missing or info:
            section = "页面规划"
        if missing:
            feature = "、".join(re.findall(r"'([a-z][a-z0-9_]*)'", error))
        kind = "功能归属" if missing else "页面信息" if info else "引用" if "不存在" in error or "未定义功能" in error else "格式"
        if clarification_reason([error]):
            kind, route = "业务歧义", "澄清"
        elif missing and choices:
            route = "候选"
        elif first and (missing or line-1 in references):
            route = "局部"
        elif can_edit(text, [error]):
            route = "排版"
        else:
            route = "章节" if section in {"页面规划", "跨页验收"} else "重新生成"
        result.append(Issue(error, line, section, page, feature, action, kind, route))
    return result


def can_repair(text: str, errors: list[str], *, first: bool) -> bool:
    """初次判断和每轮复验统一分流，业务澄清优先于首稿局部修复。"""
    if clarification_reason(errors):
        return False
    if can_edit(text, errors):
        return True
    return first and any(p.route in {"候选", "局部"} for p in diagnose(text, errors, first=True))


def advances(before: str, old: list[str], after: str, new: list[str]) -> bool:
    """只允许消除原错，或揭示前一层解析失败时已存在且完全未动的页面缺项。"""
    previous, remaining = issue_counts(old), issue_counts(new)
    if remaining < previous:
        return True
    if not previous - remaining:
        return False
    # 后续业务校验才能发现的缺项，要能从原文独立证实。不能只按错误个数或阶段放行。
    for problem in remaining - previous:
        if missing := missing_features([problem]):
            # 解析器在整篇页面都能读取之后才检查覆盖。仅允许原稿已经漏掉的功能浮现。
            if any(re.search(rf"(?m)^### 功能 `?{key}`?(?:\s|$)", before.partition("# 页面规划")[2])
                   for key in missing):
                return False
            continue
        match = re.match(r"页面 ([a-z0-9_]+) 的 information_items 必须是含非空", problem)
        if not match:
            return False
        pattern = rf"(?ms)^## 页面 \x60?{match[1]}\x60? [^\n]+\n.*?(?=^##? |\Z)"
        original, current = re.findall(pattern, before), re.findall(pattern, after)
        if len(original) != 1 or original != current or re.search(r"信息|复用信息", original[0]):
            return False
    return True

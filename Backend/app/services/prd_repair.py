"""需求原稿的可修复格式诊断。按原稿和诊断限定自动修改范围。"""

import re
from difflib import SequenceMatcher


class PrdFormatError(ValueError):
    """仅由解析器对已定位的排版错误抛出，普通业务校验错误不进入自动修复。"""

    def __init__(self, line: int, message: str, hint: str, *, end: int | None = None,
                 target: str = "", append_target: bool = False):
        """记录原稿的闭区间及允许补充的结构标记，保持原有行号报错格式。"""
        super().__init__(f"L{line}: {message}")
        self.line = line
        self.end = end or line
        self.hint = hint
        self.target = target
        self.append_target = append_target


def _normalized(row: str) -> str:
    """仅忽略结构排版。ID、数值、否定词、标点、顺序、授权表格分隔符均参与核对。"""
    body = re.sub(r"^\s*(?:#{1,6}|[-*+]|\d+[.)])\s+", "", row)
    return body.replace("`", "").replace("**", "").strip()


def _information_evidence(text: str, issues: list[str]) -> dict[int, str]:
    """页面缺少信息时只准引用本页既有名称或目标中的连续原文，不凭空发明展示字段。"""
    scope = {}
    for issue in issues:
        match = re.search(r"页面 ([a-z0-9_]+) 的 information_items", issue)
        if not match:
            continue
        name, feature = "", False
        for i, line in enumerate(text.splitlines()):
            if line.startswith(("# ", "## ")):
                name = line if re.match(rf"## 页面 `?{match[1]}`?\s+", line) else ""
                feature = False
            elif name:
                if line.startswith("### "):
                    feature = True
                if feature:
                    scope[i+1] = name
                elif line.strip():
                    name += "\n" + line
    return scope


def protect_changes(source: str, candidate: str, issues: list[str], *,
                    placements: dict[int, set[str]] | None = None, first: bool = False) -> None:
    """整批原子核对修改范围，即使修后能通过解析也不准删除条目或改写业务条件。"""
    from app.services.prd_page_repair import check_coverage_block, coverage_evidence, reference_fixes

    before, after = source.splitlines(), candidate.splitlines()
    locations = {int(m[1])-1 for error in issues if "未承接功能" not in error and (m := re.match(r"L(\d+):", error))}
    evidence = _information_evidence(source, issues)
    coverage = coverage_evidence(source, issues) if first else {}
    references = reference_fixes(source, issues) if first else {}
    for tag, i, j, a, b in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            # 只忽略候选标题紧邻的空行。原有列表层级、步骤空行与正文仍逐行保护。
            inserted = [line for line in after[a:b] if line.strip()]
            if placements and len(inserted) == 1 and inserted[0] in placements.get(i, set()):
                continue
            if check_coverage_block(before, i, inserted, coverage):
                continue
            if len(inserted) == 1:
                info = re.fullmatch(r"- 信息 `?[a-z][a-z0-9_]*`? (.+)", inserted[0])
                if info and info[1] in evidence.get(i, ""):
                    continue
                if inserted[0] == "验收项" and any(issue.startswith(f"L{i+1}:") and "验收项" in issue for issue in issues):
                    continue
        if tag != "replace" or j-i != b-a:
            raise ValueError("不得增删业务内容，保留功能、验收项、步骤及授权。")
        for offset, row in enumerate(after[a:b]):
            line = i+offset
            old = before[line]
            if row == references.get(line):
                continue
            if line not in locations or "|" in old or _normalized(old) != _normalized(row):
                raise ValueError(f"L{line+1}: 修复改动了业务内容、标识或无关行")
            if old.lstrip().startswith(("-", "*", "+")) and len(old)-len(old.lstrip()) != len(row)-len(row.lstrip()):
                raise ValueError("不得改变原操作或步骤的归属")

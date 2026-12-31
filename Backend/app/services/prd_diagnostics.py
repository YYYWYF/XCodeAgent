"""完整编译失败时独立收集诊断。局部读出的数据不进入工作流，也不作为可保存的索引。"""

import re
from collections import Counter

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

from app.services.prd_grants import INTENT
from app.services.prd_format import chapter_label, permission_header
from app.services.prd_inline import ID, identified_text
from app.services.prd_parser import (
    action, empty_section, entries, feature_body, identity, inline, items, page_content, permission_row,
    permission_grants, permission_table, sections,
)


def collect_issues(text: str, failure: ValueError, *, first: bool = False) -> list[str]:
    """按功能、页面、操作和授权行分别检查，依赖对象有损坏时跳过相关派生错误。"""
    lines = text.splitlines()
    errors = str(failure).removeprefix("需求文档校验失败：").split("；") if str(failure).startswith(
        "需求文档校验失败：") else [str(failure)]

    def inspect(fn, *args):
        """捕获单元的业务错误，任何程序异常仍正常上抛。"""
        try:
            return fn(*args)
        except ValueError as exc:
            errors.append(str(exc))
            return None

    tree = SyntaxTreeNode(MarkdownIt().enable("table").parse(text.removeprefix("\ufeff")))
    groups = {chapter_label(inline(h)): nodes for h, nodes in sections(tree.children, "h1") if nodes}
    roles = inspect(entries, groups["业务参与者"], 1) if "业务参与者" in groups else None
    features, pages, names = {}, {}, {}
    for module, body in sections(groups.get("功能需求", []), "h2"):
        parent = inspect(identity, module, "模块")
        for heading, children in sections(body, "h3"):
            feature = inspect(identity, heading, "功能")
            if feature and parent:
                if feature[0] in features:
                    errors.append(f"L{heading.map[0]+1}: 功能 ID 重复")
                features[feature[0]] = parent[0]
            inspect(feature_body, heading, children, lines)
    blocks = []
    for heading, body in sections(groups.get("页面规划", []), "h2"):
        page = inspect(identity, heading, "页面")
        if page:
            names[page[0]] = page[1]
            blocks.append((page[0], body))
    for key, body in blocks:
        if not body:
            continue
        local = {"items": {}, "actions": {}}
        parsed = inspect(page_content, body, features, local, names) if features else None
        if parsed:
            pages[key] = {"coverage": parsed[0]}
            continue
        for heading, children in sections(body, "h3"):
            ref = inspect(identity, heading, "功能")
            if ref and features and ref[0] not in features:
                errors.append(f"L{heading.map[0]+1}: 未定义功能 {ref[0]}")
            try:
                for item, value, _ in items(children, heading.map[0]+1):
                    if not identified_text(value, ("信息", "复用信息")):
                        inspect(action, item, {}, names)
            except ValueError as exc:
                errors.append(str(exc))
    permissions = groups.get("权限要求")
    # 其他章节出错时，合法的首稿授权简写还没有上下文可供编译。不要用正式表格的
    # 报错引导重试改写权限。严格编译已失败，修复后仍会完整绑定并核验每条授权。
    intents = first and permissions and all(
        INTENT.fullmatch(row.strip()) for row in lines[permissions[0].map[0]:permissions[-1].map[1]] if row.strip())
    if permissions and not intents and not empty_section(permissions):
        table = inspect(permission_table, permissions)
        if table and len(table.children) == 2 and roles:
            headers = [permission_header(inline(c)) for c in table.children[0].children[0].children]
            if sorted(headers) == sorted(["受控类型", "功能或页面ID", "默认授权角色ID"]):
                ids = {entry["id"] for entry in roles}
                seen = {}
                for row in table.children[1].children:
                    # 对缺列先报结构错误，不将 Markdown 自动补出的空单元格误报成业务歧义。
                    raw = lines[row.map[0]].strip().removeprefix("|").removesuffix("|").split("|")
                    if len(raw) != 3 or not all(cell.strip() for cell in raw):
                        errors.append(f"L{row.map[0]+1}: 权限表应有三个非空列")
                        continue
                    # 授权列可独立判断，页面依赖不完整时不误报操作绑定问题。
                    grants = inline(row.children[headers.index("默认授权角色ID")])
                    inspect(permission_grants, grants, ids, row.map[0]+1)
                    if len(pages) == len(blocks) and pages:
                        inspect(permission_row, row, headers, ids, features, pages, seen, [], {})
    cross = groups.get("跨页验收")
    if cross and not empty_section(cross, cross=True):
        inspect(entries, cross, len(lines))
    return list(dict.fromkeys(errors))


def issue_counts(errors: list[str]) -> Counter:
    """忽略插行引起的行号偏移，按错误原因及出现次数判断进展。"""
    return Counter(re.sub(r"^L\d+: ", "", issue) for issue in errors)


def clarification_reason(errors: list[str]) -> str:
    """只有涉及真实业务选择的歧义才向用户询问，禁止补造角色或删除权限。"""
    for error in errors:
        if "确认条件存在限制或冲突" in error:
            return "请说明该操作是否需要确认，以及哪些情况下才需要确认。"
        if any(item in error for item in ("授权列只能", "引用未知角色", "权限无法唯一绑定", "权限对象无法定位", "授权范围冲突")):
            return "请说明受限制的页面或操作，以及具体允许哪些业务角色使用。"
        if "页内操作 ID 重复" in error:
            return "同一页面出现了重复操作，请说明这是一项操作还是两项不同的操作，以及各自的授权。"
        if "跳转目标不唯一" in error:
            return "请说明该操作完成后应进入哪个页面。"
    return ""


def can_edit(text: str, errors: list[str]) -> bool:
    """原稿缺少正文、损坏到不能定位或属于外部配置时，禁止让编辑模型填造整篇。"""
    if text.lstrip().startswith(("```", "~~~")) or not all(f"# {name}" in text for name in ("产品概述", "功能需求", "页面规划", "权限要求")):
        return False
    # 排版修复可以补反引号，不能创造不存在的标识。缺失时直接保留原稿并让下次生成使用诊断。
    lines = text.splitlines()
    for error in errors:
        feature = re.match(r"L(\d+): 功能标题或标识无效", error)
        if feature and 0 < int(feature[1]) <= len(lines):
            # 已有完整 ID 但没有可回填的名称，排版编辑器不能替它发明功能或更改关联。
            current = lines[int(feature[1])-1]
            if re.fullmatch(rf"### 功能 `{ID}`\s*", current):
                return False
        invalid = re.match(r"L(\d+): 操作格式无效", error)
        if invalid and 0 < int(invalid[1]) <= len(lines):
            row = lines[int(invalid[1])-1]
            if not re.search(r"(?:业务操作|页面跳转|组合操作|复用信息|信息)\s+", row):
                return False
        missing = re.match(r"L(\d+): 需要唯一的验收项列表", error)
        if missing:
            # 没有可整理的条目就不能由排版编辑器创造验收条件。
            start = int(missing[1])
            stop = next((n for n in range(start, len(lines)) if lines[n].startswith("#")), len(lines))
            if not any(re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", row) for row in lines[start:stop]):
                return False
        match = re.match(r"L(\d+): 需要明确的 ID 和原文", error)
        if match and 0 < int(match[1]) <= len(lines):
            row = lines[int(match[1])-1]
            if not re.search(rf"(?<![a-zA-Z0-9_]){ID}(?![a-zA-Z0-9_])", row):
                return False
    # 只有能由受限编辑工具实际处理的结构错误才进入模型循环。缺事实时反复请求相同编辑没有意义。
    fixable = ("标题或标识无效", "应为列表", "需要明确的 ID 和原文", "验收项标记",
               "需要唯一的验收项列表", "操作格式无效", "组合操作缺少有序步骤",
               "标题层级不正确", "信息项层级错误", "缺少行内正文", "information_items 必须是含非空")
    return any(item in error for error in errors for item in fixable)

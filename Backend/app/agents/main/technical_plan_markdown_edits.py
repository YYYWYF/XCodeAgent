"""模型只提交原文片段。修改按章节限定范围，整批在内存回放。"""

from app.agents.main.technical_plan_markdown_fields import section_title
from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import TechnicalPlanChangeSet
from app.workspace.technical_plan_tables import section_ranges


def read_section(document: dict, path: str) -> tuple[bool, str | None]:
    """读取原始 Markdown 章节，保留表格与行尾。"""
    source = document["markdown"]
    if path == "/":
        return True, source
    bounds = section_ranges(source).get(section_title(path.removeprefix("/")))
    return (True, source[slice(*bounds)]) if bounds else (False, None)


def _replace_body(section: str, before: str, value: str) -> str:
    """唯一匹配整条表格行并清空时删除物理行，局部单元格和多行编辑仍按原片段执行。"""
    if not value and "\n" not in before and before.strip().startswith("|") and before.strip().endswith("|"):
        start = section.index(before)
        end = start + len(before)
        # 只处理完整的一行，片段两侧若有其他单元格，不能吃掉其换行或内容。
        left = section.rfind("\n", 0, start) + 1
        right = section.find("\n", end)
        right = len(section) if right == -1 else right + 1
        if not section[left:start].strip() and not section[end:right].strip():
            return section[:left] + section[right:]
    return section.replace(before, value, 1)


def apply_markdown_edits(document: dict, changeset: TechnicalPlanChangeSet, *, request: str) -> dict:
    """按顺序核验唯一旧片段，保留其他字符。任何失败都不发布中间状态。"""
    intent = changeset.intents[0]
    if changeset.base_sha256 != application_planning_sha256(document) or intent.source_text != request:
        raise ValueError("技术规划原稿或请求已变化，请根据最新原稿修改。")
    source = document["markdown"]
    for operation in intent.operations:
        path = operation.path
        title = section_title(path.removeprefix("/"))
        if not path.startswith("/") or not title or "\n" in path or "\r" in path:
            raise ValueError("path 必须是 / 加二级标题，例如 /接口 orders。")
        bounds = section_ranges(source).get(title)
        newline = "\r\n" if "\r\n" in source else "\n"

        def fragment(value: object) -> str:
            """只接受模型提供的 Markdown 字符串，不把对象序列化进原稿。"""
            if not isinstance(value, str):
                raise ValueError("技术规划修改值必须是 Markdown 原文片段。")
            return value.replace("\r\n", "\n").replace("\n", newline)

        if operation.op == "add":
            if bounds:
                raise ValueError(f"已有「{title}」，新增行请用 replace 包含相邻原文。")
            body = fragment(operation.value)
            if not body.strip() or section_ranges(body):
                raise ValueError("新增章节只填写该节表格或无。")
            source += newline * 2 + "## " + title + newline * 2 + body
            continue
        if operation.op not in {"replace", "remove"} or bounds is None:
            raise ValueError(f"只支持新增、替换或删除实际 Markdown 章节内容：{path}。")
        a, b = bounds
        section = source[a:b]
        before = fragment(operation.expected_before)
        if not before.strip() or section.count(before) != 1:
            raise ValueError(f"「{title}」中旧原文不匹配或不唯一，请逐字复制含稳定标识的完整行。")
        if operation.op == "remove":
            if before.strip() != section.strip():
                raise ValueError("删除章节需核对整节原文，删除单行请用 replace。")
            source = source[:a] + source[b:]
        else:
            updated = _replace_body(section, before, fragment(operation.value))
            if section_ranges(updated).get(title) != (0, len(updated)):
                raise ValueError(
                    "替换不得更改或添加二级标题；如需删除多余章节请改用 op=remove（expectedBefore 填含标题的整节原文），"
                    "如需更改标题请先 remove 再 add。"
                )
            source = source[:a] + updated + source[b:]
    if source == document["markdown"]:
        raise ValueError("本次修改未产生实际变化。")
    return {"markdown": source}

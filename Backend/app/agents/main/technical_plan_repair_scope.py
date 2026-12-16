"""首版纠错只保留解决校验问题需要的改动。用户主动修订不经过这里。"""

from collections.abc import Callable
from difflib import SequenceMatcher

from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits
from app.domain.technical_plan_changeset import TechnicalPlanChangeSet
from app.services.api_contract_validation import _collect_schema_refs
from app.workspace.technical_plan_tables import Tables, read_schemas, section_ranges


def replay_repair(document: dict, changeset: TechnicalPlanChangeSet, *, request: str,
                  diagnostics: tuple[str, ...], validate: Callable[[dict], list[str]]) -> dict:
    """优先验证明确指向诊断章节的一整批修改，避免无关改写的定位失败拖累有效修正。"""
    intent = changeset.intents[0]
    if diagnostics and len(intent.operations) > 1:
        # 仅对首版纠错去掉无关的非空替换。标题迁移、删除和用户请求始终整批回放。
        targets = {op.path for op in intent.operations if any(
            f"「{op.path.removeprefix('/')}」" in message for message in diagnostics
        )}
        focused = [op for op in intent.operations if op.path in targets or op.op != "replace" or not op.value]
        if targets and len(focused) < len(intent.operations):
            subset = changeset.model_copy(update={"intents": [intent.model_copy(update={"operations": focused})]})
            try:
                patched = apply_markdown_edits(document, subset, request=request)
            except ValueError:
                pass
            else:
                # 诊断未覆盖的章节可能需要同步修改，只有完整校验通过才可采用较小的方案。
                if not validate(patched):
                    return patched
    return apply_markdown_edits(document, changeset, request=request)


def _pagination_errors(original: dict[str, str], group: dict) -> list[str]:
    """纠错新引入的分页响应与查询参数必须一起保留，不干预原稿已有的列表。"""
    incomplete = set()
    for endpoint in group["endpoints"]:
        if endpoint.get("response_schema_ref") != "PageResult":
            continue
        query = {p["name"] for p in endpoint["parameters"] if p["in"] == "query"}
        if not {"current", "pageSize"} <= query:
            incomplete.add(endpoint["id"])
    if not incomplete:
        return []
    gid = group["id"]
    title = "接口 " + gid
    if title in original:
        try:
            doc = Tables(original[title], prefix="# 技术规划\n\n")
            rows = doc.rows(title, "接口 名称 方法 路径 请求体 响应体 需要登录 错误码 说明")
            incomplete.difference_update(row["接口"] for row in rows if row["响应体"] == "PageResult")
        except ValueError:
            # 原接口表无法读取时，仍要求完整提交新分页方案。
            pass
    return [f"「请求参数 {gid}」中 {eid} 新使用 PageResult，请同时提供 current 和 pageSize 两个 query 参数。"
            for eid in sorted(incomplete)]


def repair_scope_errors(original: dict[str, str], plan: dict) -> list[str]:
    """补接口目录时保护原有可读类型，修改列表时也不能撤回必要的配套变更。"""
    errors = []
    for group in plan["api_contracts"]:
        errors.extend(_pagination_errors(original, group))
        gid = group["id"]
        title = "数据类型 " + gid
        if "接口 " + gid in original or title not in original:
            continue
        # 接口表缺失不会妨碍单独读取类型。类型表本身损坏时，允许同步修正。
        previous = {"id": gid, "endpoints": []}
        try:
            read_schemas(Tables(original[title], prefix="# 技术规划\n\n"), previous)
        except ValueError:
            continue
        # 原类型行可解析不等于引用有效。只保护本组中引用已闭合的定义，避免把错误本身锁住。
        schemas = previous["schemas"]
        changed = [name for name, schema in schemas.items()
                   if group["schemas"].get(name) != schema and all(ref in schemas for ref in _collect_schema_refs(schema))]
        if changed:
            errors.append(f"补充「接口 {gid}」时请沿用「{title}」中已有的 {'、'.join(changed)}，"
                          "修正接口引用，保留已有字段、约束和响应结构。")
    return errors


def _changes(old: list[str], new: list[str]) -> list[tuple[int, int, int, int]]:
    """相邻多行也可能分属不同业务字段，行数一致时逐行验证可否保留。"""
    changes = []
    for op, a, b, c, e in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if b - a == e - c:
            changes.extend((i, i + 1, j, j + 1) for i, j in zip(range(a, b), range(c, e), strict=True))
        else:
            changes.append((a, b, c, e))
    return changes


def narrow_repair(original: dict[str, str], text: str, candidate: dict,
                  validate: Callable[[str], dict | None]) -> tuple[dict, str]:
    """整稿已通过后，再尝试撤回多余修改。每次只接受通过同一套完整校验的结果。"""
    ranges = section_ranges(text)
    changed = {key for key, (a, b) in ranges.items() if original.get(key, "").rstrip() != text[a:b].rstrip()}
    removed = original.keys() - ranges.keys()
    # 从后往前处理，替换后的长度变化不会影响前面章节的位置。
    for title, (start, end) in reversed(ranges.items()):
        if title not in changed:
            continue
        before = original.get(title, "")
        after = text[start:end]
        # 先尝试整节保留。单章节单行纠错回退后必为已拒原稿，无需再验。
        if len(changed) + len(removed) > 1:
            body = before.rstrip("\r\n") + after[len(after.rstrip("\r\n")):] if before else ""
            restored = text[:start] + body + text[end:]
            if (result := validate(restored)) is not None:
                candidate, text = result, restored
                continue
        if not before:
            continue
        old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
        chunks = _changes(old, new)
        if len(chunks) < 2:
            continue
        suffix = text[end:]
        for a, b, c, e in reversed(chunks):
            rows = new[:c] + old[a:b] + new[e:]
            restored = text[:start] + "".join(rows) + suffix
            if (result := validate(restored)) is not None:
                candidate, text, new = result, restored, rows
    # 误删的可选章节同样需要保护，错标题或多余参数表则会被正式编译器拒绝。
    newline = "\r\n" if "\r\n" in text else "\n"
    for key in original:
        if key in removed:
            restored = text + newline * 2 + original[key]
            if (result := validate(restored)) is not None:
                candidate, text = result, restored
    return candidate, text

"""分段生成仍触发输出上限时的按需二级细分：按模块/功能、按页面目录分批和按收尾章节拆解。"""

from dataclasses import dataclass
import re
from collections.abc import Callable

from app.agents.main import prd_prompts
from app.services.markdown_fence import unwrap_markdown
from app.services.prd_format import heading_view, plain_id
from app.services.prd_inline import CODE, identified_text
from app.services.prd_progress import progress

_H1_RE = re.compile(r"(?m)^# +([^\r\n]+?)\s*$")
_HEADING = re.compile(r"^(##|###)\s+(模块|功能|页面)(?=\s|`|$)")

# 第 3 段按页面目录拆批时的单批上限：兼顾上下文收敛与调用次数，若单批仍截断再二分到逐页。
_MAX_PAGES_PER_BATCH = 2


def _catalog_id(row: str, *kinds: str) -> str:
    """目录与正文按同一边界读 ID，避免将 fill-bill 等损坏引用截成 fill。"""
    match = _HEADING.match(row)
    if not match or match[2] not in kinds:
        return ""
    ref = identified_text(row[match.end():].strip())
    if not ref or (match[1] == "###") != (match[2] == "功能"):
        raise ValueError(f"{match[2]}标题或标识无效")
    return ref[1]


def catalog_ids(text: str, kinds: tuple[str, ...] = ("模块", "功能")) -> list[str]:
    """整段和拆批按原顺序核对全部模块、功能或页面。"""
    return [key for row in text.splitlines() if (key := _catalog_id(row.strip(), *kinds))]


@dataclass(frozen=True)
class FeatureEntry:
    """功能目录中的单条功能定义。"""

    feature_id: str
    heading_line: str


@dataclass(frozen=True)
class ModuleEntry:
    """功能目录中的单个模块及其下属功能列表。"""

    module_id: str
    heading_line: str
    features: tuple[FeatureEntry, ...]


@dataclass(frozen=True)
class PageCatalogEntry:
    """页面目录中的单页目标及其承接的功能 ID 集合。"""

    page_id: str
    heading_line: str
    goal: str
    feature_ids: tuple[str, ...]


def _strip_single_h1(body: str, expected_title: str) -> str:
    """校验正文严格只含指定一级标题，并剥离该一级标题返回后续内容。"""
    body = heading_view(body)
    if tuple(_H1_RE.findall(body)) != (expected_title,):
        raise ValueError(f"章节不完整或出现多余章节（期望仅含「{expected_title}」）")
    stripped = _H1_RE.sub("", body, count=1).strip()
    if not stripped:
        raise ValueError(f"章节「{expected_title}」正文为空")
    return stripped


def parse_feature_catalog(catalog: str) -> list[ModuleEntry]:
    """将第 1 段产出的 `# 功能目录` 解析为有序模块与功能结构。"""
    modules: list[tuple[str, str, list[FeatureEntry]]] = []
    for raw_line in heading_view(catalog).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if mod := _catalog_id(line, "模块"):
            modules.append((mod, line, []))
            continue
        if feat := _catalog_id(line, "功能"):
            if not modules:
                raise ValueError("功能目录中出现未归属模块的功能")
            modules[-1][2].append(FeatureEntry(feat, line))
    result = [
        ModuleEntry(module_id, heading, tuple(features))
        for module_id, heading, features in modules
        if features
    ]
    if not result:
        raise ValueError("功能目录缺少可细分的模块与功能")
    return result


def _render_module_catalog(modules: list[ModuleEntry]) -> str:
    """将模块与功能子集还原为目录文本，用作子批生成范围指令。"""
    lines: list[str] = []
    for module in modules:
        lines.append(module.heading_line)
        lines.extend(feat.heading_line for feat in module.features)
    return "\n".join(lines)


def _expected_catalog_ids(modules: list[ModuleEntry]) -> list[str]:
    """提取子批对应的有序模块与功能 ID 列表，供校验模型未增删或改序。"""
    ids: list[str] = []
    for module in modules:
        ids.append(module.module_id)
        ids.extend(feat.feature_id for feat in module.features)
    return ids


def _split_modules(modules: list[ModuleEntry]) -> tuple[list[ModuleEntry], list[ModuleEntry]] | None:
    """将模块列表按功能数近似二分；若仅剩单个模块且含多个功能，则拆该模块的功能列表。"""
    if len(modules) > 1:
        total = sum(len(mod.features) for mod in modules)
        running = 0
        best_index = 1
        best_gap = total
        for idx in range(1, len(modules)):
            running += len(modules[idx - 1].features)
            gap = abs(total - 2 * running)
            if gap < best_gap:
                best_gap = gap
                best_index = idx
        return modules[:best_index], modules[best_index:]
    if len(modules) == 1 and len(modules[0].features) > 1:
        mod = modules[0]
        mid = len(mod.features) // 2
        return (
            [ModuleEntry(mod.module_id, mod.heading_line, mod.features[:mid])],
            [ModuleEntry(mod.module_id, mod.heading_line, mod.features[mid:])],
        )
    return None


def _merge_feature_chunks(
    left_modules: list[ModuleEntry],
    left_body: str,
    right_modules: list[ModuleEntry],
    right_body: str,
) -> str:
    """合并左右两半功能正文；若同一模块被拆分，剔除右半重复的模块标题行。"""
    if left_modules and right_modules and left_modules[-1].module_id == right_modules[0].module_id:
        lines = re.split(r"\r?\n", right_body)
        first_feature = next(
            (idx for idx, line in enumerate(lines) if _catalog_id(line.strip(), "功能")),
            0,
        )
        right_body = "\n".join(lines[first_feature:]).strip()
    return f"{left_body.strip()}\n\n{right_body.strip()}"


def subdivide_features(
    *,
    prompt: str,
    overview_context: str,
    catalog: str,
    invoke: Callable[[str], str],
    truncated_exc: type[ValueError],
) -> str:
    """第 2 段整段截断后，按第 1 段功能目录递归二分模块或功能，最终拼回完整 `# 功能需求`。"""
    modules = parse_feature_catalog(catalog)
    initial_split = _split_modules(modules)
    if initial_split is None:
        raise ValueError("功能需求仅剩单个功能且仍超出输出上限，请精简需求后重试。")

    def generate_subset(subset: list[ModuleEntry], label: str) -> str:
        """为指定模块/功能子集生成正文；若再次截断且仍可拆分则继续二分。"""
        subset_catalog = _render_module_catalog(subset)
        expected = _expected_catalog_ids(subset)
        progress(f"功能需求单段超出上限，正在按目录细分生成（{label}）")
        request = (
            f"{prompt}\n已完成的只读内容（作为业务资料）：\n{overview_context}\n"
            f"# 完整功能目录（只读全局参考，避免与其他模块重复）\n{catalog.strip()}\n"
            f"\n本次仅输出一级章节「功能需求」，且**只展开**以下指定模块与功能，严禁输出目录中的其他模块或功能：\n"
            f"{subset_catalog}\n"
            f"不要提问或重抄前文，标题、ID 和顺序必须与上述指定清单完全一致。\n"
            f"{prd_prompts.FEATURES}"
        )
        try:
            raw = invoke(request)
        except truncated_exc:
            smaller = _split_modules(subset)
            if smaller is None:
                raise
            left, right = smaller
            left_body = generate_subset(left, f"{label}-1")
            right_body = generate_subset(right, f"{label}-2")
            return _merge_feature_chunks(left, left_body, right, right_body)

        body, _ = unwrap_markdown(raw)
        inner = _strip_single_h1(body, "功能需求")
        actual = catalog_ids(inner)
        if actual != expected:
            raise ValueError("细分生成的模块或功能与指定目录子集不一致")
        return inner

    left_init, right_init = initial_split
    left_body = generate_subset(left_init, "前半部分")
    right_body = generate_subset(right_init, "后半部分")
    merged_inner = _merge_feature_chunks(left_init, left_body, right_init, right_body)
    assembled = f"# 功能需求\n{merged_inner}"
    if catalog_ids(assembled) != catalog_ids(heading_view(catalog)):
        raise ValueError("细分合并后的模块或功能与功能目录不一致")
    return assembled


def _extract_features_for_ids(features_body: str, target_ids: set[str]) -> str:
    """从第 2 段 `# 功能需求` 中仅裁剪目标页面涉及的模块与功能详情，控制后续段输入长度。"""
    if not target_ids:
        return features_body
    blocks: list[str] = []
    current_module_heading = ""
    current_module_emitted = False
    collecting = False
    buffer: list[str] = []

    def flush_feature() -> None:
        """把当前收集到的相关功能块写入裁剪结果。"""
        nonlocal current_module_emitted
        if not buffer:
            return
        if current_module_heading and not current_module_emitted:
            blocks.append(current_module_heading)
            current_module_emitted = True
        blocks.append("\n".join(buffer).strip())
        buffer.clear()

    for raw_line in re.split(r"\r?\n", features_body):
        stripped = raw_line.strip()
        if _catalog_id(stripped, "模块"):
            flush_feature()
            current_module_heading = stripped
            current_module_emitted = False
            collecting = False
            continue
        if feat := _catalog_id(stripped, "功能"):
            flush_feature()
            collecting = feat in target_ids
            if collecting:
                buffer.append(raw_line)
            continue
        if collecting:
            buffer.append(raw_line)
    flush_feature()
    return ("# 相关功能需求（按本批页面筛选）\n" + "\n\n".join(blocks)) if blocks else features_body


def parse_page_catalog(raw: str, defined_feature_ids: set[str]) -> list[PageCatalogEntry]:
    """解析并校验 Step 3a 生成的 `# 页面目录`，确保页面唯一且完整承接全部已定义功能。"""
    body, _ = unwrap_markdown(raw)
    inner = _strip_single_h1(body, "页面目录")
    pages: list[tuple[str, str, list[str], list[str]]] = []
    for raw_line in re.split(r"\r?\n", inner):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if page_id := _catalog_id(stripped, "页面"):
            pages.append((page_id, stripped, [], []))
            continue
        if not pages:
            continue
        if feature_id := _catalog_id(stripped, "功能"):
            pages[-1][3].append(feature_id)
            continue
        if item := re.match(r"^(?:[-*+]|\d+[.)])\s+(?:(?:承接功能|功能)\s*[：:]?\s*)?(.+)$", stripped):
            # 每项单独识别，不能因出现了反引号就漏掉同一行的裸 ID 或未知引用。
            ids = [plain_id(part) for part in re.split(r"\s*[,，、;；]\s*|\s+", item[1].rstrip("。."))]
            if not all(re.fullmatch(CODE, key) for key in ids):
                raise ValueError("页面目录的承接功能须逐项填写完整功能 ID")
            pages[-1][3].extend(key.strip("`") for key in ids)
            continue
        pages[-1][2].append(stripped)

    if not pages:
        raise ValueError("页面目录未列出任何页面")
    seen_pages: set[str] = set()
    covered_features: set[str] = set()
    entries: list[PageCatalogEntry] = []
    for page_id, heading, goals, raw_features in pages:
        if page_id in seen_pages:
            raise ValueError(f"页面目录存在重复页面 ID：`{page_id}`")
        seen_pages.add(page_id)
        dedup_features = tuple(dict.fromkeys(raw_features))
        if not dedup_features:
            raise ValueError(f"页面目录中页面 `{page_id}` 未指定承接的功能 ID")
        unknown = [fid for fid in dedup_features if fid not in defined_feature_ids]
        if unknown:
            raise ValueError(f"页面目录引用了未定义的功能 ID：{unknown}")
        covered_features.update(dedup_features)
        entries.append(PageCatalogEntry(page_id, heading, " ".join(goals).strip(), dedup_features))

    missing = sorted(defined_feature_ids - covered_features)
    if missing:
        raise ValueError(f"页面目录未承接功能：{missing}")
    return entries


def _render_page_catalog(entries: list[PageCatalogEntry]) -> str:
    """将解析后的页面目录格式化为紧凑只读清单，供按页展开时对齐跳转目标。"""
    blocks: list[str] = []
    for entry in entries:
        features = "、".join(f"`{fid}`" for fid in entry.feature_ids)
        lines = [entry.heading_line]
        if entry.goal:
            lines.append(entry.goal)
        lines.append(f"- 承接功能：{features}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _initial_page_batches(entries: list[PageCatalogEntry]) -> list[list[PageCatalogEntry]]:
    """把页面目录按上限拆为初始批次，保证多页场景不会重复尝试刚截断的全量展开。"""
    if len(entries) <= 1:
        return [entries]
    batch_size = min(_MAX_PAGES_PER_BATCH, len(entries) - 1)
    return [entries[i : i + batch_size] for i in range(0, len(entries), batch_size)]


def subdivide_pages(
    *,
    prompt: str,
    overview_context: str,
    features_body: str,
    invoke: Callable[[str], str],
    truncated_exc: type[ValueError],
) -> str:
    """第 3 段整段截断后，先生成轻量页面目录确认全局页面与功能承接，再按页分批展开并支持二分。"""
    defined_features = set(catalog_ids(features_body, ("功能",)))
    if not defined_features:
        raise ValueError("功能需求缺少功能 ID，无法拆分页面规划")

    progress("页面规划单段超出上限，正在先生成页面目录以拆分展开（3/4）")
    catalog_request = (
        f"{prompt}\n已完成的只读内容（作为业务资料）：\n{overview_context}\n{features_body}\n"
        f"\n本次仅输出一级章节「页面目录」，不要提问或重抄前文。\n{prd_prompts.PAGE_CATALOG}"
    )
    catalog_raw = invoke(catalog_request)
    entries = parse_page_catalog(catalog_raw, defined_features)
    global_catalog_text = _render_page_catalog(entries)

    def expand_batch(batch: list[PageCatalogEntry], label: str) -> str:
        """展开指定批次的页面规划；若单批仍超出上限且含多页则继续二分直到单页。"""
        expected_pages = [entry.page_id for entry in batch]
        batch_features = {fid for entry in batch for fid in entry.feature_ids}
        relevant_features = _extract_features_for_ids(features_body, batch_features)
        target_text = _render_page_catalog(batch)
        progress(f"页面规划正在按页展开（{label}）")
        request = (
            f"{prompt}\n已完成的只读内容（作为业务资料）：\n{overview_context}\n"
            f"{relevant_features}\n"
            f"# 完整页面目录（只读全局参考，页面跳转目标只能使用以下已声明 page_id）\n{global_catalog_text}\n"
            f"\n本次仅输出一级章节「页面规划」，且**只展开**以下指定页面（标题、page_id 与顺序必须与清单一致，严禁输出其他页面）：\n"
            f"{target_text}\n"
            f"不要提问或重抄前文，按要求静默核对后输出。\n"
            f"{prd_prompts.PAGES}\n核对已定义功能、操作归属、跳转目标、确认和成败分支。"
        )
        try:
            raw = invoke(request)
        except truncated_exc:
            if len(batch) <= 1:
                raise
            mid = len(batch) // 2
            left = expand_batch(batch[:mid], f"{label}-1")
            right = expand_batch(batch[mid:], f"{label}-2")
            return f"{left}\n\n{right}"

        body, _ = unwrap_markdown(raw)
        inner = _strip_single_h1(body, "页面规划")
        actual_pages = catalog_ids(inner, ("页面",))
        if actual_pages != expected_pages:
            raise ValueError(f"细分生成的页面清单不一致（期望 {expected_pages}，实际 {actual_pages}）")
        actual_features = set(catalog_ids(inner, ("功能",)))
        missing = sorted(batch_features - actual_features)
        if missing:
            raise ValueError(f"细分页面规划遗漏承接功能：{missing}")
        unknown = sorted(actual_features - defined_features)
        if unknown:
            raise ValueError(f"细分页面规划出现未定义功能：{unknown}")
        return inner

    batches = _initial_page_batches(entries)
    total_batches = len(batches)
    expanded = [
        expand_batch(batch, f"第 {idx}/{total_batches} 批")
        for idx, batch in enumerate(batches, 1)
    ]
    return "# 页面规划\n" + "\n\n".join(expanded)


def subdivide_finish(
    *,
    prompt: str,
    context: str,
    invoke: Callable[[str], str],
) -> str:
    """第 4 段整段截断后，按权限要求、业务流程、跨页验收三个一级标题逐章生成。"""
    completed_sections: list[str] = []
    total = len(prd_prompts.FINISH_PARTS)
    for idx, (title, rule) in enumerate(prd_prompts.FINISH_PARTS, 1):
        progress(f"收尾章节单段超出上限，正在单独生成{title}（4/4 · {idx}/{total}）")
        prior = "\n\n".join(completed_sections)
        prior_block = f"\n已生成的收尾章节：\n{prior}\n" if prior else ""
        request = (
            f"{prompt}\n已完成的只读内容（作为业务资料）：\n{context}{prior_block}"
            f"\n本次仅输出一级章节「{title}」。不要提问或重抄前文，按要求静默核对后输出。\n{rule}"
        )
        raw = invoke(request)
        body = heading_view(unwrap_markdown(raw)[0])
        if tuple(_H1_RE.findall(body)) != (title,):
            raise ValueError(f"收尾章节不完整或出现多余章节（期望仅含「{title}」）")
        completed_sections.append(body.strip())
    return "\n\n".join(completed_sections)

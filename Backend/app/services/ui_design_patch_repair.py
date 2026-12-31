"""UI 设计稿校验失败时的局部补丁修复：只改报错片段，避免整页重写导致“修 A 丢 B”。"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.utils.model_output import extract_json_root_object_with_repair

logger = logging.getLogger(__name__)
# 同时匹配边界/AST 报错的 `L123 ` 与 esbuild 报错的 `<stdin>:123:0:`，精准展开上下文切片。
_LINE_LOCATOR_RE = re.compile(r"(?:\bL(\d{1,6})(?=\s)|<stdin>:(\d{1,6}):\d+:)")
_MAX_EDITS_PER_BATCH = 64
_CONTEXT_RADIUS = 6
_MAX_FULL_CODE_CHARS_IN_PATCH_PROMPT = 110_000


class TsxEdit(BaseModel):
    """单条精确文本替换补丁，要求 old_string 在当前代码中唯一命中。"""

    model_config = ConfigDict(extra="ignore", strict=True, hide_input_in_errors=True)

    old_string: str = Field(min_length=1, max_length=20_000)
    new_string: str = Field(max_length=30_000)


class TsxPatchBatch(BaseModel):
    """模型返回的一批局部 TSX 补丁。"""

    model_config = ConfigDict(extra="ignore", strict=True, hide_input_in_errors=True)

    edits: list[TsxEdit] = Field(min_length=1, max_length=_MAX_EDITS_PER_BATCH)


def _normalize_newlines(text: str) -> str:
    """统一换行为 LF 以便跨平台（Windows/macOS）精确匹配。"""

    return text.replace("\r\n", "\n").replace("\r", "\n")


def apply_tsx_patch_batch(code: str, batch: TsxPatchBatch) -> tuple[str, int, list[str]]:
    """按顺序应用唯一命中的局部补丁，保留原文件换行风格并返回 (新代码, 成功数, 未命中说明)。"""

    use_crlf = "\r\n" in code
    current = _normalize_newlines(code)
    applied = 0
    skipped: list[str] = []
    for index, edit in enumerate(batch.edits, 1):
        old = _normalize_newlines(edit.old_string)
        new = _normalize_newlines(edit.new_string)
        if old == new:
            continue
        count = current.count(old)
        if count == 1:
            current = current.replace(old, new, 1)
            applied += 1
        elif count == 0:
            skipped.append(f"edit#{index}: old_string 未在代码中找到")
        else:
            skipped.append(f"edit#{index}: old_string 命中 {count} 处（不唯一）")
    if use_crlf:
        current = current.replace("\n", "\r\n")
    return current, applied, skipped


def extract_error_line_snippets(code: str, errors: list[str], *, max_windows: int = 12) -> str:
    """把报错中提到的 `L<行号>` 展开成带上下文的源码切片，便于模型精确复制 old_string。"""

    joined = "\n".join(errors)
    raw_lines = sorted({int(match.group(1) or match.group(2)) for match in _LINE_LOCATOR_RE.finditer(joined)})
    if not raw_lines:
        return ""
    lines = _normalize_newlines(code).splitlines()
    total = len(lines)
    if not total:
        return ""
    # 合并重叠行号窗口，避免重复贴出同一片段。
    windows: list[tuple[int, int]] = []
    for line_no in raw_lines[:max_windows]:
        start = max(1, line_no - _CONTEXT_RADIUS)
        end = min(total, line_no + _CONTEXT_RADIUS)
        if windows and start <= windows[-1][1] + 1:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))
    blocks: list[str] = []
    for start, end in windows:
        snippet = "\n".join(lines[start - 1 : end])
        blocks.append(f"/* lines {start}-{end} (verbatim, copy exact lines for old_string) */\n{snippet}")
    return "\n\n".join(blocks)


def build_patch_repair_prompt(
    page_brief: str,
    page_key: str,
    prev_code: str,
    errors: list[str],
    *,
    boundary_rules: str,
    missing_details: str = "",
) -> str:
    """构造局部 JSON 补丁修复提示词：模型只需返回极短的 edits 补丁，不重写整份 2000 行代码。"""

    error_block = "\n".join(f"- {e}" for e in errors)
    snippets = extract_error_line_snippets(prev_code, errors)
    snippet_block = (
        f"\n--- EXACT SNIPPETS AROUND REPORTED LINES ---\n{snippets}\n--- END SNIPPETS ---\n"
        if snippets
        else ""
    )
    # 常规文件直接附完整只读代码供精准锚定；极端超大文件退化为首尾 + 报错窗口切片。
    if len(prev_code) <= _MAX_FULL_CODE_CHARS_IN_PATCH_PROMPT:
        code_section = f"--- CURRENT CODE (read-only; patch ONLY the broken parts) ---\n{prev_code}\n--- END CURRENT CODE ---\n"
    else:
        lines = _normalize_newlines(prev_code).splitlines()
        head = "\n".join(lines[:120])
        tail = "\n".join(lines[-120:])
        code_section = (
            f"--- CURRENT CODE EXCERPTS (total {len(lines)} lines) ---\n"
            f"/* lines 1-120 */\n{head}\n\n"
            f"/* lines {max(1, len(lines) - 119)}-{len(lines)} */\n{tail}\n"
            "--- END CURRENT CODE EXCERPTS ---\n"
        )
    return (
        "You are fixing validation errors in an existing React + antd5 + @ant-design/pro-components "
        f".tsx page (`{page_key}`). DO NOT rewrite the entire file.\n"
        "Return ONLY a compact JSON object with surgical search-and-replace edits:\n"
        '{"edits":[{"old_string":"exact verbatim substring from current code","new_string":"replacement"}]}\n\n'
        "CRITICAL patch rules:\n"
        "- Return raw JSON ONLY (no markdown fences, no commentary, no thinking preamble).\n"
        "- Each `old_string` MUST match the CURRENT CODE verbatim and uniquely (include 1-3 surrounding lines if needed for uniqueness).\n"
        "- Keep every already-valid part of the file untouched; ONLY add missing imports/bindings, fix reported syntax/import issues, or annotate reported unowned controls.\n"
        "- For missing `data-information-item-id` / `data-action-id` items, attach static `data-information-item-id=\"...\"` / `data-action-id=\"...\"` + `data-control-id=\"...\"` (and `data-ui-effect=\"...\"` for interface actions) onto the matching visible element or section in the page. NEVER repeat `data-action-id` or `data-information-item-id` twice on the SAME JSX tag — nest separate parent/child `<div>` or `<span>` elements when one widget handles multiple actions (e.g. click + double-click + hover) or multiple info items.\n"
        "- EVERY edit MUST keep JSX opening and closing tags strictly balanced: NEVER add an opening `<div ...>` in one edit without its matching closing `</div>` in the same edit (or a paired edit at the exact matching closing tag). When adding a second `data-action-id` (such as a `hover_*` action) or `data-information-item-id` to an existing widget, prefer placing it on an existing inner child `<div>`/`<span>` inside that widget rather than inserting an unclosed wrapper tag.\n"
        "- For reported unowned Buttons/Inputs/Selects in error/empty states, modal footers, drawer close buttons, or preview-only controls, add `data-preview-only=\"true\"` (or bind the matching declared ProductPlan ID).\n\n"
        + boundary_rules
        + "--- PAGE SUMMARY ---\n"
        f"{page_brief}\n"
        "--- END PAGE SUMMARY ---\n\n"
        + code_section
        + snippet_block
        + "\n--- VALIDATION ERRORS TO FIX ---\n"
        f"{error_block}\n"
        "--- END ERRORS ---\n"
        + missing_details
        + '\nReturn ONLY the JSON object `{"edits":[...]}` now.'
    )


def apply_or_extract_repair(
    prev_code: str,
    raw_text: str,
    extract_full_tsx: Callable[[str], str],
) -> tuple[str, str, list[str]]:
    """优先解析并应用局部 JSON 补丁；若模型直接返回完整 TSX 则平滑回退整稿提取。

    返回 ``(candidate_code, mode, notes)``，其中 mode 为 ``"patch"`` / ``"full"`` / ``"empty"``。
    """

    data = extract_json_root_object_with_repair(raw_text, log_diagnostics=False)
    if isinstance(data, dict) and isinstance(data.get("edits"), list):
        try:
            batch = TsxPatchBatch.model_validate(data)
        except ValidationError as exc:
            logger.warning("ui_design_patch_invalid errors=%s", len(exc.errors()))
        else:
            patched, applied, skipped = apply_tsx_patch_batch(prev_code, batch)
            if applied > 0:
                # 保护已有默认导出不被坏补丁截断或误删，避免局部补丁把整页破坏为空导出。
                if re.search(r"\bexport\s+default\b", prev_code) and not re.search(r"\bexport\s+default\b", patched):
                    return prev_code, "empty", ["补丁误删了 export default 导出，已拒绝应用"]
                return patched, "patch", skipped
            return prev_code, "empty", skipped or ["补丁未产生任何有效改动"]
    # 模型偶发忽略 JSON 格式直接返回完整 TSX（或单测直接返回完整代码）：平滑接纳。
    if re.search(r"\bexport\s+default\b", raw_text):
        extracted = extract_full_tsx(raw_text)
        if extracted:
            return extracted, "full", []
    return prev_code, "empty", ["未收到有效的 JSON 补丁或完整 TSX 代码"]

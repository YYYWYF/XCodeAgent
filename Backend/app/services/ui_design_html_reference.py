"""从已落盘的 HTML 原型（单文件或工程 ZIP）提取有界视觉骨架与样式规范，供 UI 设计稿高保真还原。"""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.requirement_document_formats import (
    _DATA_URL_END,
    _DATA_URL_HEADER,
    _decode_html,
    _embedded_asset_note,
    _is_embedded_asset,
)
from app.services.requirement_document_parser import MAX_MATERIAL_FILE_BYTES
from app.services.requirement_html_bundle import (
    _CSS_IMPORT_RE,
    _LocalAssetScanner,
    _decode_text_asset,
    resolve_local_asset_path,
)
from app.services.requirement_materials import RequirementDocumentRecord

_MAX_CSS_CHARS = 14_000
_MAX_HTML_CHARS = 10_000
_MAX_HINTS_CHARS = 4_000
_MAX_CSS_FILES = 16
_STYLE_TAG_RE = re.compile(r"<style\b[^>]*>([\s\S]*?)</style>", re.IGNORECASE)
_SCRIPT_TAG_RE = re.compile(r"<script\b([^>]*)>([\s\S]*?)</script>", re.IGNORECASE)
_BODY_TAG_RE = re.compile(r"<body\b[^>]*>([\s\S]*?)</body>", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
# 提取单文件 Web Component / 脚本内嵌样式与页面骨架字符串（例如 SHADOW_CSS / MARKUP）。
_JS_DOUBLE_STRING_ASSIGN_RE = re.compile(
    r"""(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*("(?:\\.|[^"\\])*")""",
)
_JS_TEMPLATE_ASSIGN_RE = re.compile(
    r"""(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*`([^`]{80,40000})`""",
)
# 提取前端原型脚本中声明的色板、团队/状态颜色与视觉尺寸常量。
_JS_VISUAL_CONST_RE = re.compile(
    r"""(?:const|let|var)\s+([A-Za-z_$][\w$]*(?:COLOR|PALETTE|THEME|STATUS|STYLE|WIDTH|HEIGHT|LEFT_W|BAR|LINE_COLOR|TEAM_COLOR|BADGE)[A-Za-z0-9_$]*)\s*=\s*([^\n;]{2,600})""",
    re.IGNORECASE,
)


def _compact_data_urls(text: str) -> str:
    """将内嵌图片/字体 Data URL 压缩为极短占位说明，避免占用视觉参考上下文预算。"""
    parts: list[str] = []
    start = 0
    for header in _DATA_URL_HEADER.finditer(text):
        if header.start() < start or not _is_embedded_asset(header):
            continue
        boundary = _DATA_URL_END.search(text, header.end())
        stop = boundary.start() if boundary else len(text)
        parts.extend((text[start:header.start()], _embedded_asset_note(header, stop)))
        start = stop
    return "".join([*parts, text[start:]]) if parts else text


def _compact_css(raw_css: str) -> str:
    """移除冗余注释与连续空行，尽量在预算内完整保留变量、色值、布局与组件样式。"""
    cleaned = _compact_data_urls(_CSS_COMMENT_RE.sub("", raw_css))
    lines = [line.rstrip() for line in cleaned.splitlines() if line.strip()]
    return "\n".join(lines)


def _compact_html_markup(raw_markup: str) -> str:
    """剥离脚本、样式块和注释，压缩多余空白，保留完整语义 DOM 结构与类名。"""
    text = _SCRIPT_TAG_RE.sub("", raw_markup)
    text = _STYLE_TAG_RE.sub("", text)
    text = _HTML_COMMENT_RE.sub("", text)
    text = _compact_data_urls(text)
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def _looks_like_css(name: str, text: str) -> bool:
    """判断脚本内嵌字符串是否为样式表内容（含 CSS 变量、:host 或规则块）。"""
    if "css" in name.lower() or "style" in name.lower():
        return "{" in text and ":" in text
    return (":host" in text or ":root" in text) and "{" in text and "--" in text


def _looks_like_html_markup(name: str, text: str) -> bool:
    """判断脚本内嵌字符串是否为页面主结构 HTML 片段。"""
    lower_name = name.lower()
    if any(token in lower_name for token in ("markup", "html", "template", "layout")):
        return bool(re.search(r"<(?:header|main|section|aside|footer|nav|table|div)\b", text, re.IGNORECASE))
    return len(text) >= 160 and bool(re.search(r"<(?:header|main|section|aside|footer)\b", text, re.IGNORECASE))


def _extract_embedded_script_assets(script_texts: list[str]) -> tuple[list[str], list[str], list[str]]:
    """从内联或外链脚本中提取内嵌样式、模板骨架以及色板/状态色常量。"""
    embedded_css: list[str] = []
    embedded_html: list[str] = []
    visual_hints: list[str] = []
    seen_hints: set[str] = set()

    for script in script_texts:
        for match in _JS_DOUBLE_STRING_ASSIGN_RE.finditer(script):
            name, literal = match.group(1), match.group(2)
            if len(literal) < 80 or len(literal) > 60_000:
                continue
            try:
                decoded = json.loads(literal)
            except ValueError:
                continue
            if not isinstance(decoded, str):
                continue
            if _looks_like_css(name, decoded):
                embedded_css.append(decoded)
            elif _looks_like_html_markup(name, decoded):
                embedded_html.append(decoded)

        for match in _JS_TEMPLATE_ASSIGN_RE.finditer(script):
            name, decoded = match.group(1), match.group(2)
            if _looks_like_css(name, decoded):
                embedded_css.append(decoded)
            elif _looks_like_html_markup(name, decoded):
                embedded_html.append(decoded)

        for match in _JS_VISUAL_CONST_RE.finditer(script):
            line = f"{match.group(1)} = {match.group(2).strip()}"
            if line not in seen_hints:
                seen_hints.add(line)
                visual_hints.append(line)
                if len(visual_hints) >= 24:
                    break

    return embedded_css, embedded_html, visual_hints


def _collect_local_css_and_scripts(
    root: Path,
    batch_id: str,
    html_path: str,
    html_text: str,
) -> tuple[list[tuple[str, str]], list[str]]:
    """安全读取同 batch 目录内 HTML 引用的本地 CSS（含 @import）与轻量 JS，供视觉规格提取。"""
    from app.services.requirement_material_browser import _read_batch_resource

    scanner = _LocalAssetScanner(html_path)
    try:
        scanner.feed(html_text)
        scanner.close()
    except Exception:
        return [], []

    css_blocks: list[tuple[str, str]] = []
    js_texts: list[str] = []
    css_queue: list[str] = []
    seen_css: set[str] = set()
    seen_js: set[str] = set()

    for ref in scanner.refs:
        if ref.kind == "style":
            css_queue.append(ref.path)
        elif ref.kind == "script" and ref.path not in seen_js and len(seen_js) < 16:
            seen_js.add(ref.path)
            try:
                raw = _read_batch_resource(root, batch_id, ref.path, 512 * 1024)
            except ValueError:
                raw = None
            if raw:
                decoded = _decode_text_asset(raw)
                if decoded:
                    js_texts.append(decoded)

    while css_queue and len(css_blocks) < _MAX_CSS_FILES:
        css_path = css_queue.pop(0)
        if css_path in seen_css:
            continue
        seen_css.add(css_path)
        try:
            raw = _read_batch_resource(root, batch_id, css_path, 512 * 1024)
        except ValueError:
            raw = None
        if not raw:
            continue
        decoded = _decode_text_asset(raw)
        if not decoded or not decoded.strip():
            continue
        css_blocks.append((css_path, decoded))
        for match in _CSS_IMPORT_RE.finditer(decoded):
            target = match.group(1) or match.group(2) or match.group(3) or ""
            resolved = resolve_local_asset_path(css_path, target)
            if resolved and resolved not in seen_css and PurePosixPath(resolved).suffix.lower() == ".css":
                css_queue.append(resolved)

    return css_blocks, js_texts


def extract_html_visual_reference(
    workspace: str | Path,
    record: RequirementDocumentRecord,
) -> dict[str, str] | None:
    """读取已落盘 HTML 原型及同包 CSS，输出有界 DOM 骨架、样式规范与色板提示；原文件缺失时安全返回 None。"""
    if record.kind != "html":
        return None
    from app.services.requirement_material_browser import _document_path
    from app.services.requirement_material_images import _safe_read

    root = Path(workspace).resolve()
    try:
        target, directories = _document_path(root, record)
        raw = _safe_read(target, lambda: directories, MAX_MATERIAL_FILE_BYTES)
    except (FileNotFoundError, OSError, ValueError):
        return None
    if not raw:
        return None
    try:
        html_text = _decode_html(raw)
    except ValueError:
        return None

    batch_id = record.relative_path.split("/")[2]
    local_css, local_js = _collect_local_css_and_scripts(root, batch_id, record.name, html_text)

    # 先剥离 <script> 再匹配 <style>，避免脚本拼装字符串里的 '<style>' + CSS + '</style>' 混入样式。
    html_without_scripts = _SCRIPT_TAG_RE.sub("", html_text)
    inline_css = [match.group(1) for match in _STYLE_TAG_RE.finditer(html_without_scripts) if match.group(1).strip()]
    inline_scripts = [match.group(2) for match in _SCRIPT_TAG_RE.finditer(html_text) if match.group(2).strip()]
    embedded_css, embedded_html, visual_hints = _extract_embedded_script_assets([*inline_scripts, *local_js])

    # 1. 汇总 CSS（内联 <style> + 同包外链 css/*.css + 脚本内嵌 SHADOW_CSS），按预算截断。
    css_sections: list[str] = []
    if inline_css:
        css_sections.append("\n".join(inline_css))
    for css_path, css_text in local_css:
        css_sections.append(f"/* {css_path} */\n{css_text}")
    if embedded_css:
        css_sections.append("\n".join(embedded_css))
    css_output = _compact_css("\n\n".join(css_sections))
    if len(css_output) > _MAX_CSS_CHARS:
        css_output = css_output[:_MAX_CSS_CHARS].rstrip() + "\n/* ...已按预算截断其余样式... */"

    # 2. 汇总 HTML DOM 结构（优先正文 <body>，若为 Web Component 空壳则补充脚本内嵌 MARKUP）。
    body_match = _BODY_TAG_RE.search(html_text)
    body_markup = _compact_html_markup(body_match.group(1) if body_match else html_text)
    html_parts: list[str] = []
    if body_markup:
        html_parts.append(body_markup)
    if embedded_html and len(body_markup) < 600:
        for snippet in embedded_html:
            cleaned = _compact_html_markup(snippet)
            if cleaned and cleaned not in body_markup:
                html_parts.append(cleaned)
    html_output = "\n\n".join(html_parts).strip()
    if len(html_output) > _MAX_HTML_CHARS:
        html_output = html_output[:_MAX_HTML_CHARS].rstrip() + "\n<!-- ...已按预算截断其余结构... -->"

    # 3. 汇总脚本中的视觉色板/状态色常量提示。
    hints_output = "\n".join(visual_hints).strip()
    if len(hints_output) > _MAX_HINTS_CHARS:
        hints_output = hints_output[:_MAX_HINTS_CHARS].rstrip()

    if not html_output and not css_output and not hints_output:
        return None
    excerpt: dict[str, str] = {}
    if html_output:
        excerpt["htmlStructure"] = html_output
    if css_output:
        excerpt["cssStyles"] = css_output
    if hints_output:
        excerpt["visualHints"] = hints_output
    return excerpt


def enrich_html_reference_results(
    workspace: str | Path,
    thread_id: str,
    results: tuple[dict[str, Any], ...],
) -> tuple[dict[str, Any], ...]:
    """为页面绑定的 HTML 参考材料补充真实 DOM 骨架与 CSS 样式摘录；文件缺失或非 HTML 原样保留。"""
    if not results or not any(item.get("kind") == "html" for item in results):
        return results
    from app.services.requirement_materials import read_requirement_material_manifest

    manifest = read_requirement_material_manifest(workspace)
    if manifest is None or (thread_id and manifest.thread_id and manifest.thread_id != thread_id):
        return results
    docs_by_id = {doc.material_id: doc for doc in manifest.documents if doc.kind == "html"}
    enriched: list[dict[str, Any]] = []
    for item in results:
        if item.get("kind") != "html" or item.get("visualExcerpt"):
            enriched.append(item)
            continue
        record = docs_by_id.get(str(item.get("materialId") or ""))
        excerpt = extract_html_visual_reference(workspace, record) if record is not None else None
        if excerpt:
            enriched.append({**item, "visualExcerpt": excerpt})
        else:
            enriched.append(item)
    return tuple(enriched)


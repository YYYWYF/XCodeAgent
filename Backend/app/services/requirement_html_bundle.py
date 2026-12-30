"""HTML 工程 ZIP 的同包本地样式/脚本关联解析与只读预览内联工具。"""

from __future__ import annotations

import base64
import json
import posixpath
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote

from app.services.requirement_document_archive import ArchiveFile, safe_virtual_path
from app.services.requirement_document_formats import (
    FORMAT_CONTENT_LIMIT,
    MaterialBoundary,
    ParsedContent,
    _DATA_URL_END,
    _DATA_URL_HEADER,
    _decode_html,
    _embedded_asset_note,
    _is_embedded_asset,
)

MAX_BUNDLE_ASSET_COUNT = 64
MAX_BUNDLE_INLINE_BYTES = 16 * 1024 * 1024
_MAX_PACKAGE_JSON_BYTES = 512 * 1024
_STYLE_SUFFIXES = {".css"}
_SCRIPT_SUFFIXES = {".js", ".mjs", ".cjs", ".json"}
_REACT_CONFIG_FILES = {
    "next.config.js", "next.config.mjs", "next.config.ts", "next.config.cjs",
    "craco.config.js", "craco.config.ts", "craco.config.cjs",
}
_VUE_CONFIG_FILES = {
    "vue.config.js", "vue.config.mjs", "vue.config.ts", "vue.config.cjs",
    "nuxt.config.js", "nuxt.config.mjs", "nuxt.config.ts", "nuxt.config.cjs",
}
_REACT_PACKAGES = {
    "react", "react-dom", "react-scripts", "next", "umi", "@umijs/max",
    "@vitejs/plugin-react", "@vitejs/plugin-react-swc",
}
_VUE_PACKAGES = {
    "vue", "nuxt", "nuxt3", "@vue/cli-service", "@vitejs/plugin-vue", "@vitejs/plugin-vue2",
    "vue-router", "pinia", "vuex",
}


def detect_unsupported_frontend_framework(files: Sequence[ArchiveFile]) -> str | None:
    """检测 HTML ZIP 是否属于暂不支持的 React / Vue 框架工程；命中返回框架标签，否则返回 None。"""
    has_react = False
    has_vue = False
    package_candidates: list[bytes] = []
    for item in files:
        parts = PurePosixPath(item.path).parts
        if any(part == "node_modules" for part in parts):
            continue
        base = parts[-1].lower()
        if base.endswith((".tsx", ".jsx")) or base in _REACT_CONFIG_FILES:
            has_react = True
        if base.endswith(".vue") or base in _VUE_CONFIG_FILES:
            has_vue = True
        if base == "package.json" and len(parts) <= 2 and len(item.data) <= _MAX_PACKAGE_JSON_BYTES:
            package_candidates.append(item.data)
    if not has_react and not has_vue:
        for raw in package_candidates:
            try:
                parsed = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(parsed, dict):
                continue
            for field in ("dependencies", "devDependencies", "peerDependencies"):
                deps = parsed.get(field)
                if not isinstance(deps, dict):
                    continue
                for pkg in deps:
                    lower = str(pkg).lower()
                    if lower in _REACT_PACKAGES:
                        has_react = True
                    if lower in _VUE_PACKAGES:
                        has_vue = True
    if has_react and has_vue:
        return "React / Vue"
    if has_react:
        return "React"
    if has_vue:
        return "Vue"
    return None
_IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}
_EXTERNAL_SCHEMES = ("http:", "https:", "//", "data:", "blob:", "javascript:", "mailto:", "tel:", "file:")
_CSS_IMPORT_RE = re.compile(
    r"""@import\s+(?:url\(\s*)?(?:"([^"]+)"|'([^']+)'|([^)\s;]+))\s*\)?[^;]*;""",
    re.IGNORECASE,
)
_CSS_URL_RE = re.compile(r"""url\(\s*(?:"([^"]+)"|'([^']+)'|([^)\s]+))\s*\)""", re.IGNORECASE)
_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[\s\S]{0,200}?\s+from\s+)?|export\s+[\s\S]{0,120}?\s+from\s+)["'](\.{1,2}/[^"'\n]+)["']""",
)
_HTML_COMMENT_OR_LINK_RE = re.compile(r"(<!--[\s\S]*?-->)|(<link\b[^>]*>)", re.IGNORECASE)
_HTML_COMMENT_OR_SCRIPT_RE = re.compile(
    r"(<!--[\s\S]*?-->)|(<script\b([^>]*)>([\s\S]*?)</script>)",
    re.IGNORECASE,
)
_HTML_COMMENT_OR_IMG_RE = re.compile(r"(<!--[\s\S]*?-->)|(<img\b[^>]*>)", re.IGNORECASE)
_ATTR_RE = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""")
_CLOSE_SCRIPT_RE = re.compile(r"</(script)", re.IGNORECASE)
_CLOSE_STYLE_RE = re.compile(r"</(style)", re.IGNORECASE)
_BODY_CLOSE_RE = re.compile(r"</body>", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _AssetRef:
    """HTML 文档中声明的同包本地资源引用。"""

    kind: str  # "style" | "script"
    path: str
    line: int


def resolve_local_asset_path(base_virtual_path: str, raw_ref: str) -> str | None:
    """把相对或根相对资源地址规范到同一 ZIP 虚拟根目录内，拒绝外链与路径穿越。"""
    ref = unescape(raw_ref or "").strip()
    if not ref or ref.startswith("#") or ref.lower().startswith(_EXTERNAL_SCHEMES):
        return None
    if "\\" in ref or "\x00" in ref:
        return None
    clean = unquote(ref.split("#", 1)[0].split("?", 1)[0]).strip()
    if not clean or "\\" in clean or "\x00" in clean:
        return None
    if clean.startswith("/"):
        joined = clean.lstrip("/")
    else:
        base_dir = posixpath.dirname(base_virtual_path)
        joined = posixpath.join(base_dir, clean) if base_dir else clean
    normalized = posixpath.normpath(joined)
    if normalized in {"", ".", ".."} or normalized.startswith("../") or normalized.startswith("/"):
        return None
    try:
        return safe_virtual_path(normalized)
    except ValueError:
        return None


class _LocalAssetScanner(HTMLParser):
    """按文档出现顺序提取 HTML 内外链样式表与脚本的本地引用路径及行号。"""

    def __init__(self, html_path: str) -> None:
        """初始化基准路径与收集列表。"""
        super().__init__(convert_charrefs=True)
        self.html_path = html_path
        self.refs: list[_AssetRef] = []

    def _inspect(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """识别 <link rel=stylesheet> 与 <script src> 指向的本地相对资源。"""
        lower_tag = tag.lower()
        attr_map = {key.lower(): (value or "") for key, value in attrs}
        line = self.getpos()[0]
        if lower_tag == "link":
            href = attr_map.get("href", "")
            rel = attr_map.get("rel", "").lower().split()
            resolved = resolve_local_asset_path(self.html_path, href)
            if resolved and ("stylesheet" in rel or PurePosixPath(resolved).suffix.lower() in _STYLE_SUFFIXES):
                self.refs.append(_AssetRef("style", resolved, line))
        elif lower_tag == "script":
            src = attr_map.get("src", "")
            resolved = resolve_local_asset_path(self.html_path, src)
            if resolved and PurePosixPath(resolved).suffix.lower() in _SCRIPT_SUFFIXES:
                self.refs.append(_AssetRef("script", resolved, line))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """处理普通开始标签。"""
        self._inspect(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """处理自闭合标签。"""
        self._inspect(tag, attrs)


def _decode_text_asset(raw: bytes) -> str | None:
    """将文本类 CSS/JS 字节安全解码为字符串，二进制或含空字节的文件返回 None。"""
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("gb18030")
        except UnicodeDecodeError:
            return None


def _compact_css_data_urls(text: str) -> str:
    """压缩外链 CSS 中的内嵌图片/字体 Data URL 载荷，减少无效 Token 占用。"""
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


def _discover_transitive_refs(asset_kind: str, asset_path: str, text: str, resources: dict[str, bytes]) -> list[_AssetRef]:
    """发现外链 CSS 的 @import 及 JS 相对 import，按同包路径进一步补充上下文。"""
    found: list[_AssetRef] = []
    if asset_kind == "style":
        for match in _CSS_IMPORT_RE.finditer(text):
            raw_target = match.group(1) or match.group(2) or match.group(3) or ""
            resolved = resolve_local_asset_path(asset_path, raw_target)
            if resolved and resolved in resources and PurePosixPath(resolved).suffix.lower() in _STYLE_SUFFIXES:
                found.append(_AssetRef("style", resolved, 1))
    elif asset_kind == "script":
        for match in _JS_IMPORT_RE.finditer(text):
            raw_target = match.group(1)
            for candidate in (raw_target, f"{raw_target}.js", f"{raw_target}.mjs", f"{raw_target}.css", f"{raw_target}/index.js"):
                resolved = resolve_local_asset_path(asset_path, candidate)
                if not resolved or resolved not in resources:
                    continue
                suffix = PurePosixPath(resolved).suffix.lower()
                if suffix in _STYLE_SUFFIXES:
                    found.append(_AssetRef("style", resolved, 1))
                    break
                if suffix in _SCRIPT_SUFFIXES:
                    found.append(_AssetRef("script", resolved, 1))
                    break
    return found


def enrich_html_with_bundle_assets(
    html_path: str,
    raw: bytes,
    parsed: ParsedContent,
    resources: dict[str, bytes],
) -> ParsedContent:
    """将 HTML 引用的同包本地 CSS/JS 静态文本并入模型输入，保留文件级分段边界与容量上限。"""
    if not resources:
        return parsed
    html_text = _decode_html(raw)
    scanner = _LocalAssetScanner(html_path)
    try:
        scanner.feed(html_text)
        scanner.close()
    except Exception:
        return parsed
    if not scanner.refs:
        return parsed

    queue: list[_AssetRef] = list(scanner.refs)
    seen: set[str] = set()
    parts: list[str] = [parsed.content]
    boundaries: list[MaterialBoundary] = list(parsed.boundaries)
    issues: list[str] = list(parsed.issues)
    total_chars = len(parsed.content)
    truncated = False
    attached = 0

    while queue and attached < MAX_BUNDLE_ASSET_COUNT:
        ref = queue.pop(0)
        if ref.path in seen or ref.path not in resources:
            continue
        seen.add(ref.path)
        text = _decode_text_asset(resources[ref.path])
        if text is None or not text.strip():
            continue
        if ref.kind == "style":
            body = _compact_css_data_urls(text).strip()
            label = "样式声明"
            boundary_label = f"[外链样式 {ref.path}]"
            header = f"[行 {ref.line}][{label}] /* {ref.path} */\n"
        else:
            body = text.strip()
            label = "脚本静态内容，不执行"
            boundary_label = f"[外链脚本 {ref.path}]"
            header = f"[行 {ref.line}][{label}] // {ref.path}\n"

        block = f"{header}{body}"
        remaining = FORMAT_CONTENT_LIMIT - total_chars - 1
        if remaining <= len(header) + 32:
            truncated = True
            break
        if len(block) > remaining:
            block = block[:remaining]
            truncated = True

        # 记录精确字符偏移边界，让超长工程在 64KB 分片时优先在文件间切分并携带文件名上下文。
        offset = total_chars + 1
        parts.append(block)
        total_chars += 1 + len(block)
        boundaries.append(MaterialBoundary(offset, ref.kind, boundary_label))
        boundaries.append(MaterialBoundary(total_chars, ref.kind))
        attached += 1

        if not truncated:
            for child in _discover_transitive_refs(ref.kind, ref.path, text, resources):
                if child.path not in seen:
                    queue.append(child)

    if attached == 0:
        return parsed
    if truncated:
        issues.append("同包外链样式/脚本总长度达到单份材料解析上限，尾部已按安全配额截断。")
    return ParsedContent("\n".join(parts), issues, boundaries)


def _parse_tag_attrs(raw_attrs: str) -> dict[str, str]:
    """解析单个 HTML 标签属性字典（属性名统一小写）。"""
    result: dict[str, str] = {}
    for match in _ATTR_RE.finditer(raw_attrs):
        name = match.group(1).lower()
        value = match.group(2) if match.group(2) is not None else (
            match.group(3) if match.group(3) is not None else (match.group(4) or "")
        )
        result[name] = value
    return result


def _inline_css_assets(
    css_path: str,
    css_text: str,
    read_asset: Callable[[str, int], bytes | None],
    budget: list[int],
    visited: set[str],
) -> str:
    """递归内联 CSS 中的本地 @import 与图片 url(...)，始终受剩余字节配额约束。"""
    def replace_import(match: re.Match[str]) -> str:
        """展开同包本地 @import 样式表，防止循环引用。"""
        raw_target = match.group(1) or match.group(2) or match.group(3) or ""
        resolved = resolve_local_asset_path(css_path, raw_target)
        if not resolved or resolved in visited or PurePosixPath(resolved).suffix.lower() not in _STYLE_SUFFIXES:
            return match.group(0)
        data = read_asset(resolved, budget[0])
        if data is None:
            return match.group(0)
        decoded = _decode_text_asset(data)
        if decoded is None:
            return match.group(0)
        budget[0] = max(0, budget[0] - len(data))
        visited.add(resolved)
        return _inline_css_assets(resolved, decoded, read_asset, budget, visited)

    def replace_url(match: re.Match[str]) -> str:
        """将 CSS 内引用的本地图片转为 data URL，外链保持原样交由离线 CSP 拦截。"""
        raw_target = match.group(1) or match.group(2) or match.group(3) or ""
        resolved = resolve_local_asset_path(css_path, raw_target)
        if not resolved:
            return match.group(0)
        mime = _IMAGE_MIME_BY_SUFFIX.get(PurePosixPath(resolved).suffix.lower())
        if not mime:
            return match.group(0)
        data = read_asset(resolved, budget[0])
        if data is None:
            return match.group(0)
        budget[0] = max(0, budget[0] - len(data))
        encoded = base64.b64encode(data).decode("ascii")
        return f'url("data:{mime};base64,{encoded}")'

    expanded = _CSS_IMPORT_RE.sub(replace_import, css_text)
    return _CSS_URL_RE.sub(replace_url, expanded)


def build_inlined_html_bundle(
    html_path: str,
    html_text: str,
    read_asset: Callable[[str, int], bytes | None],
    max_total_bytes: int = MAX_BUNDLE_INLINE_BYTES,
) -> str | None:
    """将 HTML 引用的同包本地 CSS、JS 与图片内联为独立离线预览文档；若无本地资源返回 None。"""
    budget = [max(0, max_total_bytes - len(html_text.encode("utf-8")))]
    inlined_count = 0
    deferred_scripts: list[str] = []

    def replace_link(match: re.Match[str]) -> str:
        """将同包本地 <link rel=stylesheet> 替换为安全的内联 <style>。"""
        nonlocal inlined_count
        if match.group(1) is not None:
            return match.group(1)
        tag = match.group(2)
        attrs = _parse_tag_attrs(tag[len("<link"):-1].rstrip("/"))
        rel = attrs.get("rel", "").lower().split()
        href = attrs.get("href", "")
        resolved = resolve_local_asset_path(html_path, href)
        if not resolved or not ("stylesheet" in rel or PurePosixPath(resolved).suffix.lower() in _STYLE_SUFFIXES):
            return tag
        data = read_asset(resolved, budget[0])
        if data is None:
            return tag
        decoded = _decode_text_asset(data)
        if decoded is None:
            return tag
        budget[0] = max(0, budget[0] - len(data))
        expanded = _inline_css_assets(resolved, decoded, read_asset, budget, {resolved})
        safe_css = _CLOSE_STYLE_RE.sub(r"<\/\1", expanded)
        inlined_count += 1
        return f'<style data-material-asset="{escape(resolved, quote=True)}">\n{safe_css}\n</style>'

    def replace_script(match: re.Match[str]) -> str:
        """将同包本地 <script src> 替换为内联脚本；<head> 中带 defer 的脚本延后至 </body> 前。"""
        nonlocal inlined_count
        if match.group(1) is not None:
            return match.group(1)
        full_tag, raw_attrs = match.group(2), match.group(3)
        attrs = _parse_tag_attrs(raw_attrs)
        src = attrs.get("src", "")
        resolved = resolve_local_asset_path(html_path, src)
        if not resolved or PurePosixPath(resolved).suffix.lower() not in _SCRIPT_SUFFIXES:
            return full_tag
        data = read_asset(resolved, budget[0])
        if data is None:
            return full_tag
        decoded = _decode_text_asset(data)
        if decoded is None:
            return full_tag
        budget[0] = max(0, budget[0] - len(data))
        safe_js = _CLOSE_SCRIPT_RE.sub(r"<\/\1", decoded)
        script_type = attrs.get("type", "").strip()
        type_attr = f' type="{escape(script_type, quote=True)}"' if script_type else ""
        inlined = f'<script{type_attr} data-material-asset="{escape(resolved, quote=True)}">\n{safe_js}\n</script>'
        inlined_count += 1
        if "defer" in attrs and script_type.lower() != "module":
            deferred_scripts.append(inlined)
            return ""
        return inlined

    def replace_img(match: re.Match[str]) -> str:
        """将同包本地 <img src> 替换为 data URL，确保离线沙盒能直接渲染本地图片。"""
        nonlocal inlined_count
        if match.group(1) is not None:
            return match.group(1)
        tag = match.group(2)
        attrs = _parse_tag_attrs(tag[len("<img"):-1].rstrip("/"))
        src = attrs.get("src", "")
        resolved = resolve_local_asset_path(html_path, src)
        if not resolved:
            return tag
        mime = _IMAGE_MIME_BY_SUFFIX.get(PurePosixPath(resolved).suffix.lower())
        if not mime:
            return tag
        data = read_asset(resolved, budget[0])
        if data is None:
            return tag
        budget[0] = max(0, budget[0] - len(data))
        encoded = base64.b64encode(data).decode("ascii")
        data_url = f"data:{mime};base64,{encoded}"
        updated = re.sub(
            r"""(\bsrc\s*=\s*)(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+)""",
            lambda m: f'{m.group(1)}"{data_url}"',
            tag,
            count=1,
            flags=re.IGNORECASE,
        )
        inlined_count += 1
        return updated

    bundled = _HTML_COMMENT_OR_LINK_RE.sub(replace_link, html_text)
    bundled = _HTML_COMMENT_OR_SCRIPT_RE.sub(replace_script, bundled)
    bundled = _HTML_COMMENT_OR_IMG_RE.sub(replace_img, bundled)

    if deferred_scripts:
        joined_deferred = "\n".join(deferred_scripts)
        if _BODY_CLOSE_RE.search(bundled):
            bundled = _BODY_CLOSE_RE.sub(lambda _: f"\n{joined_deferred}\n</body>", bundled, count=1)
        else:
            bundled = f"{bundled}\n{joined_deferred}"

    return bundled if inlined_count > 0 else None

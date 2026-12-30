"""DOCX、Markdown 与 HTML 的纯静态内容提取，不执行材料中的任何指令。"""

from __future__ import annotations

import hashlib
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from io import BytesIO, StringIO
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

# 解析配额约束内存与异常膨胀，不是模型单次输入配额；超限不截尾。
FORMAT_CONTENT_LIMIT = 2_000_000
_MAX_DOCX_XML_BYTES = 8 * 1024 * 1024
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


@dataclass(frozen=True, slots=True)
class MaterialBoundary:
    """解析文本中的真实 HTML 区域起止，不从材料正文猜测 DOM。"""

    offset: int
    tag: str
    label: str = ""


@dataclass(frozen=True)
class ParsedContent:
    """解析文本、静态限制与可选 HTML 区域边界，不保存第二份正文。"""

    content: str
    issues: list[str]
    boundaries: list[MaterialBoundary] = field(default_factory=list)


class _ContentBuffer:
    """按行累计带出处的文本，在解析时就检查展开字符数。"""

    def __init__(self) -> None:
        """使用字符串流存储，不为大量短行保留单独的字符串对象。"""
        self._stream = StringIO(newline="\n")
        self._has_parts = False
        self.size = 0

    def append(self, text: str) -> int:
        """计入真实换行并拒绝超限，返回本段在提取文本中的起点。"""
        offset = self.size + int(self._has_parts)
        if offset + len(text) > FORMAT_CONTENT_LIMIT:
            raise ValueError("材料解析内容过多，超出安全解析上限。")
        if self._has_parts:
            self._stream.write("\n")
        self._stream.write(text)
        self._has_parts = True
        self.size = offset + len(text)
        return offset

    def text(self) -> str:
        """返回含原位置标记的完整模型输入。"""
        return self._stream.getvalue()


def _xml(data: bytes, label: str) -> ET.Element:
    """拒绝 DTD/实体声明并使用标准解析器，不解析外部实体。"""
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ValueError(f"{label} 包含不支持的 XML 实体声明。")
    try:
        return ET.fromstring(data)
    except (ET.ParseError, ValueError):
        raise ValueError(f"{label} 的 XML 结构无效。") from None


def _docx_part(package: zipfile.ZipFile, name: str) -> bytes:
    """只读取固定 XML 部件，按大小上限读取且不触及其它 ZIP 条目。"""
    try:
        info = package.getinfo(name)
        if info.flag_bits & 0x1 or info.file_size > _MAX_DOCX_XML_BYTES:
            raise ValueError("DOCX XML 部件加密或过大。")
        with package.open(info) as stream:
            data = stream.read(_MAX_DOCX_XML_BYTES + 1)
        if len(data) != info.file_size:
            raise ValueError("DOCX XML 部件大小不一致。")
        return data
    except KeyError:
        raise ValueError("DOCX 缺少主文档，无法解析。") from None
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError):
        raise ValueError("DOCX 部件无法读取，请重新导出文档。") from None


def _relationships(package: zipfile.ZipFile) -> dict[str, tuple[str, bool]]:
    """读取图片关系目标；外部图片仅记录存在性，绝不发起网络请求。"""
    name = "word/_rels/document.xml.rels"
    if name not in package.namelist():
        return {}
    root = _xml(_docx_part(package, name), "DOCX 图片关系")
    result: dict[str, tuple[str, bool]] = {}
    for relation in root.findall(f"{_REL}Relationship"):
        if relation.get("Type", "").endswith("/image") and relation.get("Id"):
            result[relation.get("Id", "")] = (relation.get("Target", ""), relation.get("TargetMode") == "External")
    return result


def _image_source(target: str, external: bool) -> str:
    """将包内图片目标规范为来源标签，越界目标只提示而不读取。"""
    if external:
        return "外部图片（未获取）"
    if not target or "\\" in target or "\x00" in target:
        return "图片路径无效"
    normalized = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("word", target))
    if normalized == ".." or normalized.startswith("../"):
        return "图片路径无效"
    return normalized


def _paragraph_text(paragraph: ET.Element, relationships: dict[str, tuple[str, bool]]) -> tuple[str, int]:
    """按 XML 顺序拼接文字、换行、制表符与内嵌图片来源。"""
    parts: list[str] = []
    images = 0
    for node in paragraph.iter():
        if node.tag == f"{_W}t":
            parts.append(node.text or "")
        elif node.tag == f"{_W}tab":
            parts.append("\t")
        elif node.tag == f"{_W}br":
            parts.append("\n")
        elif node.tag == f"{_A}blip":
            relation_id = node.get(f"{_R}embed") or node.get(f"{_R}link")
            if relation_id:
                target, external = relationships.get(relation_id, ("未知图片来源", False))
                parts.append(f"[内嵌图片：{_image_source(target, external)}]")
                images += 1
    return "".join(parts).strip(), images


def _heading_level(paragraph: ET.Element) -> int | None:
    """从段落样式或大纲级别识别标题，不根据文字臆造章节。"""
    properties = paragraph.find(f"{_W}pPr")
    if properties is None:
        return None
    style = properties.find(f"{_W}pStyle")
    value = style.get(f"{_W}val", "") if style is not None else ""
    match = re.search(r"(?:heading|标题)\s*([1-6])", value, re.IGNORECASE)
    if match:
        return int(match.group(1))
    outline = properties.find(f"{_W}outlineLvl")
    if outline is not None and outline.get(f"{_W}val", "").isdigit():
        level = int(outline.get(f"{_W}val", "")) + 1
        return level if 1 <= level <= 6 else None
    return None


def _append_table(buffer: _ContentBuffer, table: ET.Element, number: int, relationships: dict[str, tuple[str, bool]]) -> int:
    """逐行逐列写入来源，并显式标出 Word 声明的表头行。"""
    images = 0
    for row_number, row in enumerate(table.findall(f"{_W}tr"), 1):
        header = row.find(f"{_W}trPr/{_W}tblHeader")
        label = "[表头]" if header is not None and header.get(f"{_W}val") not in {"0", "false", "off"} else ""
        for column_number, cell in enumerate(row.findall(f"{_W}tc"), 1):
            paragraphs: list[str] = []
            for paragraph in cell.iter(f"{_W}p"):
                text, count = _paragraph_text(paragraph, relationships)
                images += count
                if text:
                    paragraphs.append(text)
            buffer.append(f"[表格 {number}][行 {row_number}][列 {column_number}]{label} " + " / ".join(paragraphs))
    return images


def _parse_docx(raw: bytes) -> ParsedContent:
    """按正文顺序提取标题、段落、表格和图片关系，保留可引用的位置。"""
    try:
        with zipfile.ZipFile(BytesIO(raw)) as package:
            names = [entry.filename.casefold() for entry in package.infolist()]
            if len(names) != len(set(names)):
                raise ValueError("DOCX 包含重复部件，无法安全解析。")
            document = _xml(_docx_part(package, "word/document.xml"), "DOCX 主文档")
            relationships = _relationships(package)
    except ValueError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError):
        raise ValueError("DOCX 文件损坏或格式无效。") from None
    body = document.find(f"{_W}body")
    if body is None:
        raise ValueError("DOCX 缺少正文。")
    buffer = _ContentBuffer()
    paragraph_number = table_number = image_count = 0
    for child in body:
        if child.tag == f"{_W}p":
            paragraph_number += 1
            text, count = _paragraph_text(child, relationships)
            image_count += count
            if text:
                heading = _heading_level(child)
                labels = f"[段落 {paragraph_number}]" + (f"[标题 {heading}]" if heading else "")
                if child.find(f"{_W}pPr/{_W}numPr") is not None:
                    labels += "[列表]"
                buffer.append(labels + " " + text)
        elif child.tag == f"{_W}tbl":
            table_number += 1
            image_count += _append_table(buffer, child, table_number, relationships)
    if not buffer.size:
        raise ValueError("DOCX 未提取到正文内容。")
    issues = ["文档含内嵌图片，已保留来源位置；图片语义需结合图像识别核对。"] if image_count else []
    return ParsedContent(buffer.text(), issues)


def _markdown_table_cell(text: str) -> str:
    """转义 Markdown 表格单元内的竖线并折叠换行为 <br/>，保持单行表格语法有效。"""
    escaped = text.replace("|", "\\|")
    return "<br/>".join(line.strip() for line in escaped.splitlines() if line.strip())


def _render_docx_table_markdown(table: ET.Element, relationships: dict[str, tuple[str, bool]]) -> str:
    """将 Word 表格转换为标准 Markdown 表格，供只读原文面板清晰展示。"""
    rows: list[list[str]] = []
    for row in table.findall(f"{_W}tr"):
        cells: list[str] = []
        for cell in row.findall(f"{_W}tc"):
            paragraphs: list[str] = []
            for paragraph in cell.iter(f"{_W}p"):
                text, _ = _paragraph_text(paragraph, relationships)
                if text:
                    paragraphs.append(text)
            cells.append(_markdown_table_cell("\n".join(paragraphs)))
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    padded = [row + [""] * (width - len(row)) for row in rows]
    header = "| " + " | ".join(padded[0]) + " |"
    divider = "| " + " | ".join("---" for _ in range(width)) + " |"
    body_lines = ["| " + " | ".join(row) + " |" for row in padded[1:]]
    return "\n".join([header, divider, *body_lines])


def render_docx_markdown(raw: bytes) -> str:
    """按原文档顺序将 DOCX 标题、段落、列表与表格还原为易读 Markdown 原文。"""
    try:
        with zipfile.ZipFile(BytesIO(raw)) as package:
            names = [entry.filename.casefold() for entry in package.infolist()]
            if len(names) != len(set(names)):
                raise ValueError("DOCX 包含重复部件，无法安全解析。")
            document = _xml(_docx_part(package, "word/document.xml"), "DOCX 主文档")
            relationships = _relationships(package)
    except ValueError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError):
        raise ValueError("DOCX 文件损坏或格式无效。") from None
    body = document.find(f"{_W}body")
    if body is None:
        raise ValueError("DOCX 缺少正文。")
    buffer = _ContentBuffer()
    previous_was_list = False
    for child in body:
        if child.tag == f"{_W}p":
            text, _ = _paragraph_text(child, relationships)
            if not text:
                continue
            heading = _heading_level(child)
            is_list = child.find(f"{_W}pPr/{_W}numPr") is not None
            if heading:
                if buffer.size:
                    buffer.append("")
                buffer.append(f"{'#' * heading} {text}")
                previous_was_list = False
            elif is_list:
                if buffer.size and not previous_was_list:
                    buffer.append("")
                buffer.append(f"- {text}")
                previous_was_list = True
            else:
                if buffer.size:
                    buffer.append("")
                buffer.append(text)
                previous_was_list = False
        elif child.tag == f"{_W}tbl":
            table_md = _render_docx_table_markdown(child, relationships)
            if table_md:
                if buffer.size:
                    buffer.append("")
                buffer.append(table_md)
                previous_was_list = False
    return buffer.text()


_MARKDOWN_LINE_ENDINGS = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85  ]")


def _parse_markdown(raw: bytes) -> ParsedContent:
    """按原分行语义逐行提取，保留标题、长行、空行及源行号。"""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Markdown 必须使用 UTF-8 编码。") from None
    if "\x00" in text:
        raise ValueError("Markdown 包含无效控制字符。")
    buffer, start, number, has_text = _ContentBuffer(), 0, 1, False
    # 分界逐个迭代，避免在展开配额校验之前创建完整的行列表。
    for newline in _MARKDOWN_LINE_ENDINGS.finditer(text):
        line = text[start:newline.start()]
        nonempty = bool(line.strip())
        buffer.append(f"[行 {number}] {line}" if nonempty else "")
        has_text = has_text or nonempty
        start, number = newline.end(), number + 1
    if start < len(text):
        line = text[start:]
        nonempty = bool(line.strip())
        buffer.append(f"[行 {number}] {line}" if nonempty else "")
        has_text = has_text or nonempty
    if not has_text:
        raise ValueError("Markdown 文档不能为空。")
    return ParsedContent(buffer.text(), [])


_HTML_REGIONS = frozenset("head body main section article aside header footer nav form dialog table details".split())
_DATA_URL_HEADER = re.compile(
    r"(?<![\w/.:])data:(?P<mime>[\w.+-]{1,40}/[\w.+-]{1,40})?(?:;[\w.+%=-]{1,80}){0,5},", re.IGNORECASE,
)
_DATA_URL_END = re.compile(r"[\s'\"()<>,]")
_HTML_ASSET_URL_ATTRS = {"src", "href", "poster", "data", "xlink:href"}


def _is_embedded_asset(header: re.Match[str]) -> bool:
    """区分常见二进制资源和可能含关键内容的文本内嵌文档。"""
    mime = (header["mime"] or "").lower()
    return mime.startswith(("image/", "font/", "audio/", "video/")) or mime in {
        "application/font-woff", "application/vnd.ms-fontobject", "application/octet-stream",
    }


def _embedded_asset_note(header: re.Match[str], end: int) -> str:
    """保留资源 MIME 与未送模型的数据字符数，不解码或访问资源。"""
    return f"[内嵌资源 {header['mime']}，数据体 {end - header.end()} 字符]"


class _HTMLMaterialParser(HTMLParser):
    """输出静态证据和真实区域标记，只压缩重复样式与内嵌资源载荷。"""

    def __init__(self) -> None:
        """初始化带全局配额的文本流、资源统计和区域标记。"""
        super().__init__(convert_charrefs=True)
        self.buffer = _ContentBuffer()
        self.boundaries: list[MaterialBoundary] = []
        self.scripts = self.external_resources = self.compacted = 0
        self.raw_tag: str | None = None
        self.styles: dict[bytes, int] = {}

    def _attribute_value(self, key: str, text: str) -> str:
        """只压缩已知资源属性，在脚本和事件属性中保留完整静态线索。"""
        value = text.strip()
        if key in _HTML_ASSET_URL_ATTRS and (header := _DATA_URL_HEADER.match(value)) and _is_embedded_asset(header):
            self.compacted += 1
            return _embedded_asset_note(header, len(value))
        if key in {"srcset", "style"}:
            return self._without_payload(text)
        return text

    def _without_payload(self, text: str) -> str:
        """只压缩明确的内嵌二进制资源，不吞掉相邻代码和 srcset 候选项。"""
        parts: list[str] = []
        start = 0
        for header in _DATA_URL_HEADER.finditer(text):
            if header.start() < start or not _is_embedded_asset(header):
                continue
            boundary = _DATA_URL_END.search(text, header.end())
            stop = boundary.start() if boundary else len(text)
            parts.extend((text[start:header.start()], _embedded_asset_note(header, stop)))
            self.compacted += 1
            start = stop
        return "".join([*parts, text[start:]]) if parts else text

    def _start(self, tag: str, attrs: list[tuple[str, str | None]], *, closed: bool) -> None:
        """完整保留元素语义，只为可定位的非自闭合页面区域建立边界。"""
        line = self.getpos()[0]
        values = " ".join(key if value is None else f'{key}="{self._attribute_value(key, value)}"' for key, value in attrs)
        offset = self.buffer.append(f"[行 {line}] <{tag}{(' ' + values) if values else ''}>")
        if not closed and tag in _HTML_REGIONS:
            region_id = next((value for key, value in attrs if key == "id" and value), "")
            region_id = " ".join(region_id[:120].split())
            label = f"[行 {line}] <{tag}{' #' + region_id if region_id else ''}>"
            self.boundaries.append(MaterialBoundary(offset, tag, label))
        if not closed and tag in {"script", "style"}:
            self.raw_tag = tag
        if tag == "script":
            self.scripts += 1
        for key, value in attrs:
            if key in {"src", "href", "poster", "data"} and value and value.strip().lower().startswith(("http:", "https:", "//")):
                self.external_resources += 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """记录普通开始标签及其真实区域。"""
        self._start(tag, attrs, closed=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """记录自闭合元素，不把它变成未结束的页面区域。"""
        self._start(tag, attrs, closed=True)
        if tag in {"script", "style"}:
            self.clear_cdata_mode()

    def handle_endtag(self, tag: str) -> None:
        """标记真实闭合位置，便于后续分段恢复外层区域。"""
        offset = self.buffer.append(f"[行 {self.getpos()[0]}] </{tag}>")
        if tag in _HTML_REGIONS:
            self.boundaries.append(MaterialBoundary(offset, tag))
        if self.raw_tag == tag:
            self.raw_tag = None

    def handle_data(self, data: str) -> None:
        """保留静态脚本线索；整段重复样式用原出处引用，不改变不同样式。"""
        line = self.getpos()[0]
        if self.raw_tag and data.strip():
            text = data
            if self.raw_tag == "style":
                # 以原 CSS 识别重复块；数据体同长不代表是同一个引用。
                digest = hashlib.sha256(data.encode("utf-8")).digest()
                previous = self.styles.get(digest)
                if previous is None:
                    self.styles[digest] = line
                    text = self._without_payload(data)
                else:
                    self.compacted += 1
                    text = f"[相同样式见行 {previous}]"
            label = "脚本静态内容，不执行" if self.raw_tag == "script" else "样式声明"
            self.buffer.append(f"[行 {line}][{label}]\n{text}")
        elif not self.raw_tag and (text := re.sub(r"\s+", " ", data).strip()):
            self.buffer.append(f"[行 {line}] {text}")

    def handle_comment(self, data: str) -> None:
        """保留原注释作为材料数据，不把其中的文本当成资源指令。"""
        self.buffer.append(f"[行 {self.getpos()[0]}][注释] {data}")

    def handle_decl(self, decl: str) -> None:
        """保留文档声明辅助判断原型结构。"""
        self.buffer.append(f"[行 {self.getpos()[0]}][声明] {decl}")


def _decode_html(raw: bytes) -> str:
    """默认 UTF-8，仅对明确声明的中文编码使用本地解码器。"""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        match = re.search(br"<meta[^>]+charset\s*=\s*['\"]?\s*([a-zA-Z0-9_-]+)", raw[:8192], re.IGNORECASE)
        encoding = match.group(1).decode("ascii").lower() if match else ""
        if encoding not in {"gbk", "gb2312", "gb18030"}:
            raise ValueError("HTML 编码无法确认，请使用 UTF-8 或明确声明 GBK/GB18030。") from None
        try:
            return raw.decode("gb18030")
        except UnicodeDecodeError:
            raise ValueError("HTML 编码与声明不一致。") from None


def parse_document(path: str, raw: bytes) -> ParsedContent:
    """按扩展名分派 DOCX 或 Markdown，不把旧 DOC 当作 DOCX。"""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".docx":
        return _parse_docx(raw)
    if suffix == ".md":
        return _parse_markdown(raw)
    raise ValueError("仅支持 DOCX 和 UTF-8 Markdown 文档。")


def parse_html(path: str, raw: bytes) -> ParsedContent:
    """使用标准 HTMLParser 静态解析，不请求资源、不运行 JavaScript。"""
    if PurePosixPath(path).suffix.lower() != ".html":
        raise ValueError("仅支持 HTML 原型文件。")
    parser = _HTMLMaterialParser()
    try:
        parser.feed(_decode_html(raw))
        # HTMLParser 默认不交付未闭合 script/style 的尾部，先解除文本模式以完整保留。
        unclosed = parser.raw_tag
        if unclosed:
            parser.handle_data(parser.rawdata)
            parser.rawdata = ""
            parser.clear_cdata_mode()
            parser.raw_tag = None
        parser.close()
    except ValueError:
        raise
    except Exception:
        raise ValueError("HTML 无法静态解析，请检查文件结构。") from None
    if not parser.buffer.size:
        raise ValueError("HTML 未提取到可分析内容。")
    issues: list[str] = []
    if parser.scripts:
        issues.append(f"包含 {parser.scripts} 个脚本，仅分析静态线索；动态内容与效果仍需核对。")
    if parser.external_resources:
        issues.append(f"记录到 {parser.external_resources} 个外部资源引用，未访问或下载。")
    if unclosed:
        issues.append("原型尾部脚本或样式缺少结束标签，已保留为静态文本。")
    if parser.compacted:
        issues.append("已压缩内嵌资源数据或重复样式，原型文件仍保留完整内容。")
    return ParsedContent(parser.buffer.text(), issues, parser.boundaries)

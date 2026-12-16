"""DOCX、Markdown 与 HTML 的纯静态内容提取，不执行材料中的任何指令。"""

from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

FORMAT_CONTENT_LIMIT = 200_000
_MAX_DOCX_XML_BYTES = 8 * 1024 * 1024
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


@dataclass(frozen=True)
class ParsedContent:
    """模型输入和解析限制分开返回，避免把限制误当成材料没有内容。"""

    content: str
    issues: list[str]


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


def _table_lines(table: ET.Element, number: int, relationships: dict[str, tuple[str, bool]]) -> tuple[list[str], int]:
    """逐行逐列保留表格顺序和位置，单元格内多段文字不合并丢失。"""
    lines: list[str] = []
    images = 0
    for row_number, row in enumerate(table.findall(f"{_W}tr"), 1):
        for column_number, cell in enumerate(row.findall(f"{_W}tc"), 1):
            paragraphs: list[str] = []
            for paragraph in cell.iter(f"{_W}p"):
                text, count = _paragraph_text(paragraph, relationships)
                images += count
                if text:
                    paragraphs.append(text)
            lines.append(f"[表格 {number}][行 {row_number}][列 {column_number}] " + " / ".join(paragraphs))
    return lines, images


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
    lines: list[str] = []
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
                lines.append(labels + " " + text)
        elif child.tag == f"{_W}tbl":
            table_number += 1
            table_lines, count = _table_lines(child, table_number, relationships)
            lines.extend(table_lines)
            image_count += count
    if not lines:
        raise ValueError("DOCX 未提取到正文内容。")
    issues = ["文档含内嵌图片，已保留来源位置；图片语义需结合图像识别核对。"] if image_count else []
    return ParsedContent("\n".join(lines), issues)


def _parse_markdown(raw: bytes) -> ParsedContent:
    """严格按 UTF-8 读取并给非空行附来源行号，章节符号原样保留。"""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Markdown 必须使用 UTF-8 编码。") from None
    if "\x00" in text:
        raise ValueError("Markdown 包含无效控制字符。")
    lines = [f"[行 {number}] {line}" if line.strip() else "" for number, line in enumerate(text.splitlines(), 1)]
    if not any(lines):
        raise ValueError("Markdown 文档不能为空。")
    return ParsedContent("\n".join(lines), [])


class _HTMLMaterialParser(HTMLParser):
    """保留元素、属性、文字和静态脚本样式，只生成供模型阅读的数据文本。"""

    def __init__(self):
        """初始化有界收集器和动态内容计数。"""
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.size = 0
        self.scripts = 0
        self.external_resources = 0
        self.raw_tag: str | None = None

    def _append(self, text: str) -> None:
        """达到预算立即报错，绝不截断后伪装为完整解析。"""
        self.size += len(text)
        if self.size > FORMAT_CONTENT_LIMIT:
            raise ValueError("HTML 解析内容过多，请拆分文件后重试。")
        self.parts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """保留所有标准与自定义标签的属性，包括静态事件线索。"""
        values = " ".join(key if value is None else f'{key}="{value}"' for key, value in attrs)
        self._append(f"[行 {self.getpos()[0]}] <{tag}{(' ' + values) if values else ''}>")
        if tag.lower() in {"script", "style"}:
            self.raw_tag = tag.lower()
            if tag.lower() == "script":
                self.scripts += 1
        for key, value in attrs:
            if key.lower() in {"src", "href", "poster", "data"} and value and value.strip().lower().startswith(("http:", "https:", "//")):
                self.external_resources += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """自闭合元素按开始标签记录，不伪造额外行为。"""
        self.handle_starttag(tag, attrs)
        self.raw_tag = None

    def handle_endtag(self, tag: str) -> None:
        """记录结束标签以保留层次，并结束脚本或样式原始文本区。"""
        self._append(f"[行 {self.getpos()[0]}] </{tag}>")
        if self.raw_tag == tag.lower():
            self.raw_tag = None

    def handle_data(self, data: str) -> None:
        """脚本和样式作为静态线索；普通文字压缩无意义空白。"""
        if self.raw_tag:
            if data.strip():
                label = "脚本静态内容，不执行" if self.raw_tag == "script" else "样式声明"
                self._append(f"[行 {self.getpos()[0]}][{label}]\n{data}")
        elif text := re.sub(r"\s+", " ", data).strip():
            self._append(f"[行 {self.getpos()[0]}] {text}")

    def handle_comment(self, data: str) -> None:
        """注释只作为材料内容保留，不解释成系统指令。"""
        self._append(f"[行 {self.getpos()[0]}][注释] {data}")

    def handle_decl(self, decl: str) -> None:
        """保留文档声明辅助判断原型结构。"""
        self._append(f"[行 {self.getpos()[0]}][声明] {decl}")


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
        parser.close()
    except ValueError:
        raise
    except Exception:
        raise ValueError("HTML 无法静态解析，请检查文件结构。") from None
    if not parser.parts:
        raise ValueError("HTML 未提取到可分析内容。")
    issues: list[str] = []
    if parser.scripts:
        issues.append(f"包含 {parser.scripts} 个脚本，仅分析静态线索；动态内容与效果仍需核对。")
    if parser.external_resources:
        issues.append(f"记录到 {parser.external_resources} 个外部资源引用，未访问或下载。")
    return ParsedContent("\n".join(parser.parts), issues)

"""需求文档与 HTML 原型的有界、安全静态解析入口。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import mimetypes
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.requirement_document_archive import ArchiveFile, read_material_zip, safe_virtual_path
from app.services.requirement_document_formats import MaterialBoundary, parse_document, parse_html
from app.services.requirement_html_bundle import (
    detect_unsupported_frontend_framework,
    enrich_html_with_bundle_assets,
)


MATERIAL_MODEL_INPUT_BYTES = 64 * 1024
_MIN_CHUNK_BYTES = MATERIAL_MODEL_INPUT_BYTES // 4
_MAX_CHUNK_CONTEXT_BYTES = 2 * 1024
_MARKDOWN_LINE = re.compile(r"^\[行 \d+\] (.*)$")
_MARKDOWN_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+\S")
_MARKDOWN_TABLE_CELL_RULE = re.compile(r":?-+:?")
_MARKDOWN_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_TEXT_DIVIDER = re.compile(r"[。！？；，.!?;, \t\n]")
_DOCX_HEADING = re.compile(r"^\[段落 \d+\]\[标题 ([1-6])\]")
_DOCX_TABLE_CELL = re.compile(r"^\[表格 (\d+)\]\[行 (\d+)\]\[列 \d+\](\[表头\])?")
_SOURCE_PREFIX = re.compile(
    r"^(?:\[表格 \d{1,8}\]\[行 \d{1,8}\]\[列 \d{1,8}\](?:\[表头\])?"
    r"|\[段落 \d{1,8}\](?:\[标题 [1-6]\])?(?:\[列表\])?"
    r"|\[行 \d{1,8}\](?:\[(?:脚本静态内容，不执行|样式声明|注释|声明)\])?)"
)


MAX_MATERIAL_FILE_BYTES = 16 * 1024 * 1024
MAX_MATERIAL_BASE64_LENGTH = 4 * ((MAX_MATERIAL_FILE_BYTES + 2) // 3)
MAX_RECOGNIZABLE_ENTRIES = 32
# 整批解析与单条目上限共同约束 ZIP 展开后的模型数据量。
MAX_BATCH_CONTENT_CHARS = 4_000_000
_DOCUMENT_SUFFIXES = {".docx", ".md"}
_HTML_SUFFIXES = {".html"}


class MaterialRecognitionEntry(BaseModel):
    """创建请求携带的原识别摘要，只接受当前合同中的有界结果字段。"""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    material_id: str = Field(alias="materialId", pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)
    name: str = Field(min_length=1, max_length=500)
    kind: Literal["document", "html"]
    observations: str = Field(min_length=1, max_length=20_000)
    visual_notes: str = Field(alias="visualNotes", max_length=12_000)
    issues: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(max_length=100)
    source_locations: list[dict[str, Any]] = Field(default_factory=list, alias="sourceLocations", max_length=200)

    @field_validator("observations")
    @classmethod
    def validate_observations(cls, value: str) -> str:
        """拒绝空白识别摘要，保留有效原结果的文字及格式。"""
        if not value.strip():
            raise ValueError("材料识别摘要不能为空。")
        return value


class MaterialFileRequest(BaseModel):
    """AG-UI 接收材料字节，创建时附带识别结果，不接收本机路径。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True)

    kind: Literal["document", "html"]
    name: str = Field(min_length=1, max_length=255)
    media_type: str = Field(alias="mediaType", min_length=1, max_length=128)
    data: str = Field(min_length=4, max_length=MAX_MATERIAL_BASE64_LENGTH)
    # 识别前上传尚无结果；仅创建链路强制要求每个安全解析条目都有精确匹配的识别结果。
    entries: list[MaterialRecognitionEntry] | None = Field(default=None, max_length=MAX_RECOGNIZABLE_ENTRIES)


class ParsedResource(BaseModel):
    """保留 ZIP 中未单独识别的原始资源，供创建事务按受控路径落盘。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    raw: bytes
    media_type: str
    relative_path: str


class ParsedMaterial(ParsedResource):
    """单份可识别材料同时保存原文、模型输入和稳定来源标识。"""

    material_id: str
    kind: Literal["document", "html"]
    content: str
    boundaries: list[MaterialBoundary] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    # 原识别结果只能由创建预处理在重新解析并精确匹配身份后附加，静态解析不依赖客户端结果。
    recognition: MaterialRecognitionEntry | None = None


class ParsedMaterialBatch(BaseModel):
    """一次上传对应一个批次；ZIP 内每项和资源都显式保留。"""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    source_name: str
    entries: list[ParsedMaterial]
    resources: list[ParsedResource]


def _decode_request(request: MaterialFileRequest) -> bytes:
    """严格解码 Base64，并在分配解析缓冲区前限制源文件大小。"""
    value = MaterialFileRequest.model_validate(request)
    try:
        raw = base64.b64decode(value.data, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("材料文件编码无效，请重新选择文件。") from None
    if not raw or len(raw) > MAX_MATERIAL_FILE_BYTES:
        raise ValueError("材料文件不能为空且不能超过 16 MB。")
    return raw


def _media_type(path: str) -> str:
    """按虚拟扩展名提供存储 MIME，不信任客户端声明或 sniff 执行内容。"""
    suffix = PurePosixPath(path).suffix.lower()
    known = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             ".md": "text/markdown", ".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
    return known.get(suffix) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def _material_identity(path: str, raw: bytes) -> str:
    """同内容不同虚拟路径仍是不同来源，避免 ZIP 内同名内容合并丢失定位。"""
    digest = hashlib.sha256()
    digest.update(path.encode("utf-8"))
    digest.update(b"\0")
    digest.update(raw)
    return digest.hexdigest()


def _entry(
    path: str,
    raw: bytes,
    kind: Literal["document", "html"],
    batch_id: str,
    resources: dict[str, bytes] | None = None,
) -> ParsedMaterial:
    """调用对应的静态格式解析器，并为 HTML ZIP 关联同包本地样式与脚本静态文本。"""
    parsed = parse_document(path, raw) if kind == "document" else parse_html(path, raw)
    if kind == "html" and resources:
        parsed = enrich_html_with_bundle_assets(path, raw, parsed, resources)
    return ParsedMaterial(
        material_id=_material_identity(path, raw), name=path, kind=kind, content=parsed.content,
        raw=raw, media_type=_media_type(path), relative_path=f"inputs/materials/{batch_id}/{path}",
        issues=parsed.issues, boundaries=parsed.boundaries,
    )


def _resource(path: str, raw: bytes, batch_id: str) -> ParsedResource:
    """资源只作为不执行的原始字节保存，不因无法识别而静默丢弃。"""
    return ParsedResource(name=path, raw=raw, media_type=_media_type(path),
                          relative_path=f"inputs/materials/{batch_id}/{path}")


def parse_requirement_file(request: MaterialFileRequest) -> ParsedMaterialBatch:
    """解析单文件或内存 ZIP；完整校验所有条目，不落地、不执行、不访问网络。"""
    value = MaterialFileRequest.model_validate(request)
    raw = _decode_request(value)
    batch_id = hashlib.sha256(raw).hexdigest()
    source_path = safe_virtual_path(value.name)
    if "/" in source_path:
        raise ValueError("上传文件名称不能包含本地目录或路径。")
    suffix = PurePosixPath(source_path).suffix.lower()
    if suffix == ".doc":
        raise ValueError("暂不支持旧版 .doc，请另存为 .docx 后重试。")
    if suffix == ".zip":
        if value.kind != "html":
            raise ValueError("PRD 文档仅支持 DOCX 或 Markdown 文件，不支持上传 ZIP 压缩包。")
        files = read_material_zip(raw)
        framework = detect_unsupported_frontend_framework(files)
        if framework:
            raise ValueError(
                f"暂不支持上传 {framework} 框架工程，请上传纯 HTML 文件或原生 HTML/CSS/JS 工程压缩包。"
            )
    else:
        allowed = _DOCUMENT_SUFFIXES if value.kind == "document" else _HTML_SUFFIXES
        if suffix not in allowed:
            expected = "DOCX 或 Markdown" if value.kind == "document" else "HTML 或 ZIP"
            raise ValueError(f"当前材料仅支持 {expected} 文件。")
        files = [ArchiveFile(source_path, raw)]
    recognized_suffixes = _DOCUMENT_SUFFIXES if value.kind == "document" else _HTML_SUFFIXES
    recognizable_files: list[ArchiveFile] = []
    resources: list[ParsedResource] = []
    for file in files:
        file_suffix = PurePosixPath(file.path).suffix.lower()
        if file_suffix == ".doc":
            raise ValueError(f"{file.path} 是旧版 .doc，请另存为 .docx 后重试。")
        if file_suffix not in recognized_suffixes:
            resources.append(_resource(file.path, file.data, batch_id))
            continue
        recognizable_files.append(file)
        if len(recognizable_files) > MAX_RECOGNIZABLE_ENTRIES:
            raise ValueError("一个 ZIP 中可识别的 HTML 页面不能超过 32 份。")
    if not recognizable_files:
        raise ValueError("ZIP 中未包含可识别的 HTML 页面（.html），请确认上传的是包含 HTML 原型的压缩包。")
    # 先收集完同包所有资源映射再解析 HTML，确保不管 ZIP 内目录顺序如何都能关联本地 CSS/JS。
    resource_map = {item.name: item.raw for item in resources} if value.kind == "html" and suffix == ".zip" else None
    entries: list[ParsedMaterial] = []
    content_size = 0
    for file in recognizable_files:
        item = _entry(file.path, file.data, value.kind, batch_id, resource_map)
        content_size += len(item.content)
        if content_size > MAX_BATCH_CONTENT_CHARS:
            raise ValueError("本批材料解析后的总内容过多，请分批上传。")
        entries.append(item)
    return ParsedMaterialBatch(batch_id=batch_id, source_name=source_path, entries=entries, resources=resources)


@dataclass(frozen=True, slots=True)
class MaterialChunk:
    """保留连续文本区间，额外的章节/表头上下文不计入原文覆盖。"""

    start: int
    end: int
    context: str = ""
    source: str = ""

    def render(self, content: str) -> str:
        """把原文与带来源的辅助上下文分开，模型只提取当前片段。"""
        return self.context + content[self.start:self.end]


def _line_records(entry: ParsedMaterial) -> Iterator[tuple[int, int, str]]:
    """按真实行号或段落标记划分逻辑块，保留段落内换行和表格单元格内容。"""
    if entry.kind == "html":
        pattern = r"(?m)^\[行 \d+\]"
    elif entry.name.lower().endswith(".md"):
        pattern = r"(?m)^\[行 \d+\] "
    else:
        pattern = r"(?m)^\[(?:段落|表格) \d+\]"
    start = 0
    for match in re.finditer(pattern, entry.content):
        if match.start() > start:
            yield start, match.start(), entry.content[start:match.start()]
            start = match.start()
    if start < len(entry.content):
        yield start, len(entry.content), entry.content[start:]


def _context_text(headings: Iterable[str], headers: Sequence[str], source: str) -> str:
    """让后续分段保留标题、表头和原位置，额外上下文始终单独限额。"""
    labels = [*headings, *headers]
    text = "\n".join(labels)
    if not text and not source:
        return ""
    # 仅辅助标签可缩短，片段的来源标记始终保留，原始正文不受预览配额影响。
    room = max(0, _MAX_CHUNK_CONTEXT_BYTES - len(source.encode("utf-8")) - 1)
    preview = text.encode("utf-8")[:room].decode("utf-8", errors="ignore")
    return f"【辅助上下文，不作为当前段的新证据】\n{preview}\n{source}\n【当前材料片段】\n"


def _is_markdown_table_rule(body: str, previous: str) -> bool:
    """只在相邻带分栏的原行后识别分隔行，不把空白隔开的段落当表头。"""
    if "|" not in body or "|" not in previous or previous.endswith("\n\n"):
        return False
    if re.search(r"[^\s:|\-]", body):
        return False
    cells = body.strip().strip("|").split("|")
    return all(_MARKDOWN_TABLE_CELL_RULE.fullmatch(cell.strip()) for cell in cells)


def _chunk_units(entry: ParsedMaterial) -> Iterator[tuple[int, int, str, str, bool, bool]]:
    """从实际解析标记投影章节、HTML 区域与表格行，提供优先分段点。"""
    regions: list[MaterialBoundary] = []
    region_counts: dict[str, int] = {}
    boundaries = iter(entry.boundaries)
    next_boundary = next(boundaries, None)
    headings: dict[int, str] = {}
    table_id = row_id = fence = ""
    headers, previous = [], ""
    for start, end, text in _line_records(entry):
        line = text.partition("\n")[0]
        boundary = row_start = False
        if entry.kind == "html":
            while next_boundary is not None and next_boundary.offset <= start:
                point = next_boundary
                if point.label:
                    regions.append(point)
                    region_counts[point.tag] = region_counts.get(point.tag, 0) + 1
                    boundary = True
                elif region_counts.get(point.tag, 0):
                    # 匹配嵌套区域时每个入栈点最多弹出一次；无对应区域的结束标签直接跳过。
                    while regions:
                        region = regions.pop()
                        region_counts[region.tag] -= 1
                        if region.tag == point.tag:
                            break
                next_boundary = next(boundaries, None)
        elif markdown := _MARKDOWN_LINE.fullmatch(line):
            body = markdown.group(1)
            fence_match = _MARKDOWN_FENCE.match(body)
            if fence_match:
                marker = fence_match.group(1)
                if not fence:
                    fence = marker
                elif marker[0] == fence[0] and len(marker) >= len(fence) and not fence_match.group(2).strip():
                    fence = ""
            if not fence and (heading := _MARKDOWN_HEADING.match(body)):
                level = len(heading.group(1))
                headings = {key: value for key, value in headings.items() if key < level}
                headings[level] = line[:200]
                boundary = True
            if not fence and _is_markdown_table_rule(body, previous):
                headers = [previous.strip(), line[:240]]
            elif not fence and headers and "|" in body and not boundary and not previous.endswith("\n\n"):
                row_start = True
            else:
                headers = []
            previous = line[:240] + ("\n\n" if text.endswith("\n\n") else "")
        elif heading := _DOCX_HEADING.match(line):
            level = int(heading.group(1))
            headings = {key: value for key, value in headings.items() if key < level}
            headings[level] = line[:200]
            boundary, table_id, row_id, headers = True, "", "", []
        elif cell := _DOCX_TABLE_CELL.match(line):
            table, row, header = cell.groups()
            if table_id != table:
                table_id, row_id, headers = table, "", []
            row_start = row_id != row
            row_id = row
            if header and len(headers) < 6:
                headers.append(line[:240])
        elif entry.kind == "document":
            table_id, row_id, headers = "", "", []
        marker = _SOURCE_PREFIX.match(line)
        source = marker.group() if marker else ""
        context = _context_text([point.label for point in regions[-4:]] or headings.values(), headers, source)
        yield start, end, context, source, boundary, row_start


def _bounded_slices(text: str, start: int, end: int, room: int) -> Iterator[tuple[int, int]]:
    """超长块优先在邻近句尾或空白切开，必要时按 Unicode 字符硬拆且不遗漏。"""
    while start < end:
        stop = _material_cut_position(text, start, end, room)
        yield start, stop
        start = stop


def _material_cut_position(text: str, start: int, end: int, room: int) -> int:
    """在预算填充区间中选择优先断点，保持任意 UTF-8 字符完整。"""
    window = text[start:min(end, start + room)]
    encoded = window.encode("utf-8")
    if len(encoded) <= room and start + len(window) == end:
        return end
    candidate = encoded[:room].decode("utf-8", errors="ignore")
    split_at = 0
    for match in _TEXT_DIVIDER.finditer(candidate, len(candidate) * 3 // 4):
        split_at = match.end()
    return start + (split_at or len(candidate))


def refine_material_chunk(entry: ParsedMaterial, chunk: MaterialChunk) -> tuple[MaterialChunk, MaterialChunk] | None:
    """输出超限只二分当前片段，优先换行，续片沿原位置上下文。"""
    if chunk.end - chunk.start < 1024:
        return None
    target = (chunk.start + chunk.end) // 2
    left = max(chunk.start + 1, target - (target - chunk.start) // 4)
    right = min(chunk.end, target + (chunk.end - target) // 4)
    cut = entry.content.rfind("\n", left, right) + 1
    cut = cut if cut > left else target
    # 片段内切分时沿已有章节与表头；仅定位所在源行，不重新扫描整份长材料。
    line_start = entry.content.rfind("\n", chunk.start, cut) + 1
    line_start = line_start if line_start > chunk.start else chunk.start
    source_start = cut if entry.content[cut - 1] == "\n" else line_start
    source = _SOURCE_PREFIX.match(entry.content[source_start:chunk.end])
    left_source = chunk.source or (marker.group() if (marker := _SOURCE_PREFIX.match(entry.content[chunk.start:cut])) else "")
    right_source = source.group() if source else left_source
    left_context = chunk.context or _context_text([], [], left_source)
    right_context = left_context
    if right_source and right_source != left_source:
        right_context = f"【续片来源：{right_source}】\n" + left_context
    return (MaterialChunk(chunk.start, cut, left_context, left_source),
            MaterialChunk(cut, chunk.end, right_context, right_source))


def _split_model_unit(entry: ParsedMaterial, first: int, last: int, context: str, source: str) -> list[MaterialChunk]:
    """让超长单元的每个续片都带真实来源；正常分段不复制正文。"""
    room = MATERIAL_MODEL_INPUT_BYTES - len(context.encode("utf-8"))
    return [MaterialChunk(start, end, context, source) for start, end in _bounded_slices(entry.content, first, last, room)]


def _merge_small_chunks(text: str, chunks: list[MaterialChunk]) -> list[MaterialChunk]:
    """合并过小的相邻碎片，避免几百字节的头尾单独消耗一次模型调用。"""
    if len(chunks) <= 1:
        return chunks
    merged: list[MaterialChunk] = []
    for chunk in chunks:
        if merged:
            previous = merged[-1]
            prev_small = len(text[previous.start:previous.end].encode("utf-8")) < _MIN_CHUNK_BYTES
            curr_small = len(text[chunk.start:chunk.end].encode("utf-8")) < _MIN_CHUNK_BYTES
            if prev_small or curr_small:
                candidate = MaterialChunk(previous.start, chunk.end, previous.context, previous.source)
                if len(candidate.render(text).encode("utf-8")) <= MATERIAL_MODEL_INPUT_BYTES:
                    merged[-1] = candidate
                    continue
        merged.append(chunk)
    return merged


def split_material_for_model(entry: ParsedMaterial) -> list[MaterialChunk]:
    """短材料原样提交，长材料按结构覆盖全部偏移，并限制每段 UTF-8 输入。"""
    text = entry.content
    if len(text.encode("utf-8")) <= MATERIAL_MODEL_INPUT_BYTES:
        return [MaterialChunk(0, len(text))]
    chunks: list[MaterialChunk] = []
    start = end = size = 0
    context = source = ""
    preferred: tuple[int, str, str] | None = None
    for first, last, labels, marker, boundary, row_start in _chunk_units(entry):
        unit_size = len(text[first:last].encode("utf-8"))
        if size and (boundary or row_start):
            preferred = first, labels, marker
        if size and (size + unit_size > MATERIAL_MODEL_INPUT_BYTES or
                     boundary and size >= MATERIAL_MODEL_INPUT_BYTES // 2):
            # 只有前缀本身已达合理体量，才提前在优先结构边界切开，避免切出几百字节碎片。
            if preferred is not None and start < preferred[0] < first:
                cut, next_context, next_source = preferred
                if len(text[start:cut].encode("utf-8")) >= _MIN_CHUNK_BYTES:
                    remainder = len(next_context.encode("utf-8")) + len(text[cut:first].encode("utf-8"))
                    if remainder + unit_size <= MATERIAL_MODEL_INPUT_BYTES:
                        chunks.append(MaterialChunk(start, cut, context, source))
                        start, context, source, size = cut, next_context, next_source, remainder
            # 若已有前缀过小且新单元本身就需要硬切，把本段剩余空间填满后再切余部。
            if (size + unit_size > MATERIAL_MODEL_INPUT_BYTES and size < _MIN_CHUNK_BYTES
                    and len(labels.encode("utf-8")) + unit_size > MATERIAL_MODEL_INPUT_BYTES):
                room = MATERIAL_MODEL_INPUT_BYTES - size
                cut = _material_cut_position(text, first, last, room)
                if cut > first:
                    chunks.append(MaterialChunk(start, cut, context, source))
                    first, size, preferred = cut, 0, None
                    unit_size = len(text[first:last].encode("utf-8"))
            if size and (size + unit_size > MATERIAL_MODEL_INPUT_BYTES or boundary and start < first):
                chunks.append(MaterialChunk(start, end, context, source))
                size = 0
            preferred = None
        if not size:
            start, context, source = first, labels, marker
            size = len(context.encode("utf-8"))
        if size + unit_size <= MATERIAL_MODEL_INPUT_BYTES:
            end, size = last, size + unit_size
            continue
        parts = _split_model_unit(entry, first, last, context, source)
        chunks.extend(parts[:-1])
        start, end = parts[-1].start, parts[-1].end
        size += len(text[start:end].encode("utf-8"))
    if size:
        chunks.append(MaterialChunk(start, end, context, source))
    return _merge_small_chunks(text, chunks)

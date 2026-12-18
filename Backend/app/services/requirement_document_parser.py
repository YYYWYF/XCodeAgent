"""需求文档与 HTML 原型的有界、安全静态解析入口。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import mimetypes
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.requirement_document_archive import ArchiveFile, read_material_zip, safe_virtual_path
from app.services.requirement_document_formats import FORMAT_CONTENT_LIMIT, parse_document, parse_html

MAX_MATERIAL_FILE_BYTES = 16 * 1024 * 1024
MAX_MATERIAL_BASE64_LENGTH = 4 * ((MAX_MATERIAL_FILE_BYTES + 2) // 3)
MAX_RECOGNIZABLE_ENTRIES = 32
MAX_BATCH_CONTENT_CHARS = 1_000_000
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


def _entry(path: str, raw: bytes, kind: Literal["document", "html"], batch_id: str) -> ParsedMaterial:
    """调用对应的静态格式解析器，并生成只位于材料目录内的目标路径。"""
    parsed = parse_document(path, raw) if kind == "document" else parse_html(path, raw)
    if len(parsed.content) > FORMAT_CONTENT_LIMIT:
        raise ValueError(f"{path} 解析后的内容过多，请拆分为较小的材料后重试。")
    return ParsedMaterial(
        material_id=_material_identity(path, raw), name=path, kind=kind, content=parsed.content,
        raw=raw, media_type=_media_type(path), relative_path=f"inputs/materials/{batch_id}/{path}",
        issues=parsed.issues,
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
        files = read_material_zip(raw)
    else:
        allowed = _DOCUMENT_SUFFIXES if value.kind == "document" else _HTML_SUFFIXES
        if suffix not in allowed:
            expected = "DOCX、Markdown 或 ZIP" if value.kind == "document" else "HTML 或 ZIP"
            raise ValueError(f"当前材料仅支持 {expected} 文件。")
        files = [ArchiveFile(source_path, raw)]
    recognized_suffixes = _DOCUMENT_SUFFIXES if value.kind == "document" else _HTML_SUFFIXES
    entries: list[ParsedMaterial] = []
    resources: list[ParsedResource] = []
    content_size = 0
    for file in files:
        file_suffix = PurePosixPath(file.path).suffix.lower()
        if file_suffix == ".doc":
            raise ValueError(f"{file.path} 是旧版 .doc，请另存为 .docx 后重试。")
        if file_suffix not in recognized_suffixes:
            resources.append(_resource(file.path, file.data, batch_id))
            continue
        item = _entry(file.path, file.data, value.kind, batch_id)
        content_size += len(item.content)
        if content_size > MAX_BATCH_CONTENT_CHARS:
            raise ValueError("本批材料解析后的总内容过多，请分批上传。")
        entries.append(item)
        if len(entries) > MAX_RECOGNIZABLE_ENTRIES:
            raise ValueError("一个 ZIP 中可识别的文档或 HTML 页面不能超过 32 份。")
    if not entries:
        raise ValueError("ZIP 中没有可识别的 DOCX、Markdown 或 HTML 材料。")
    return ParsedMaterialBatch(batch_id=batch_id, source_name=source_path, entries=entries, resources=resources)

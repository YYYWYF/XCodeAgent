"""上传 ZIP 的全目录安全校验和有界内存读取，不解压到磁盘。"""

from __future__ import annotations

import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath

MAX_ARCHIVE_ENTRIES = 128
MAX_ARCHIVE_FILE_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE_TOTAL_BYTES = 64 * 1024 * 1024
MAX_COMPRESSION_RATIO = 300
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.IGNORECASE)
_WINDOWS_INVALID = set('<>:"|?*')


@dataclass(frozen=True)
class ArchiveFile:
    """已通过路径、类型和配额验证的普通文件。"""

    path: str
    data: bytes


def _safe_segment(segment: str) -> None:
    """同时拒绝 Windows 设备名、ADS、尾点空格和控制字符。"""
    if (not segment or segment in {".", ".."} or segment != segment.rstrip(" .")
            or _WINDOWS_RESERVED.match(segment) or any(ord(char) < 32 or ord(char) == 127 for char in segment)
            or any(char in _WINDOWS_INVALID for char in segment)):
        raise ValueError("ZIP 包含无效或不兼容 Windows 的路径。")


def safe_virtual_path(raw_path: str) -> str:
    """按 POSIX ZIP 语义验证路径，不通过全局替换掩盖反斜杠穿越。"""
    if not raw_path or "\x00" in raw_path or "\\" in raw_path:
        raise ValueError("材料名称或 ZIP 路径无效。")
    if raw_path.startswith("/") or _WINDOWS_DRIVE.match(raw_path):
        raise ValueError("ZIP 不允许绝对路径或 Windows 驱动器路径。")
    source = raw_path[:-1] if raw_path.endswith("/") else raw_path
    parts = source.split("/")
    for part in parts:
        _safe_segment(part)
    if len(source) > 500:
        raise ValueError("ZIP 路径过长，请缩短目录或文件名。")
    return PurePosixPath(source).as_posix()


def _path_key(path: str) -> str:
    """按大小写及 Unicode 规范化检测跨平台重名，原始名称仍用于展示。"""
    return unicodedata.normalize("NFC", path).casefold()


def _validate_type(entry: zipfile.ZipInfo) -> None:
    """只允许未加密的普通文件和目录，拒绝链接、设备及 FIFO。"""
    if entry.flag_bits & 0x1:
        raise ValueError("不支持加密 ZIP，请先解密后重新压缩。")
    mode = (entry.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(mode)
    if file_type and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise ValueError("ZIP 不允许符号链接或特殊文件。")
    if entry.is_dir() and file_type and not stat.S_ISDIR(mode):
        raise ValueError("ZIP 目录条目类型无效。")


def _decode_zip_filename(entry: zipfile.ZipInfo) -> str:
    """还原未置 UTF-8 标志位（bit 11）的 ZIP 中文文件名，兼容 macOS Finder（UTF-8）与中文 Windows（GB18030）。"""
    name = entry.filename
    if (entry.flag_bits & 0x800) or name.isascii():
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for encoding in ("utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return name


def _validate_paths(entries: list[zipfile.ZipInfo]) -> dict[int, str]:
    """预先检测大小写冲突、重复项和文件作为父目录的歧义。"""
    explicit: set[str] = set()
    nodes: dict[str, str] = {}
    node_paths: dict[str, str] = {}
    paths: dict[int, str] = {}
    for entry in entries:
        path = safe_virtual_path(_decode_zip_filename(entry))
        key = _path_key(path)
        if key in explicit:
            raise ValueError("ZIP 包含重复或大小写冲突路径。")
        explicit.add(key)
        parts = path.split("/")
        for index in range(1, len(parts)):
            parent_path = "/".join(parts[:index])
            parent = _path_key(parent_path)
            if nodes.get(parent) == "file":
                raise ValueError("ZIP 同时把同一路径用作文件和目录。")
            if parent in node_paths and node_paths[parent] != parent_path:
                raise ValueError("ZIP 父目录存在大小写或 Unicode 规范化冲突。")
            nodes[parent] = "directory"
            node_paths[parent] = parent_path
        kind = "directory" if entry.is_dir() else "file"
        if key in nodes and not (kind == "directory" and nodes[key] == "directory" and node_paths[key] == path):
            raise ValueError("ZIP 包含文件与目录冲突路径。")
        nodes[key] = kind
        node_paths[key] = path
        paths[id(entry)] = path
    return paths


def _validate_budgets(entries: list[zipfile.ZipInfo]) -> None:
    """在读取任何条目前验证数量、单项、总量和异常压缩比。"""
    if not entries or len(entries) > MAX_ARCHIVE_ENTRIES:
        raise ValueError("ZIP 不能为空且条目不能超过 128 个。")
    total = 0
    for entry in entries:
        _validate_type(entry)
        if entry.is_dir():
            continue
        if entry.file_size < 0 or entry.file_size > MAX_ARCHIVE_FILE_BYTES:
            raise ValueError("ZIP 中单个文件不能超过 16 MB。")
        total += entry.file_size
        if total > MAX_ARCHIVE_TOTAL_BYTES:
            raise ValueError("ZIP 展开后的总大小不能超过 64 MB。")
        if entry.file_size > 1024 * 1024 and entry.file_size > max(1024, entry.compress_size * MAX_COMPRESSION_RATIO):
            raise ValueError("ZIP 压缩比异常，已停止解析。")


def _read_entry(package: zipfile.ZipFile, entry: zipfile.ZipInfo) -> bytes:
    """按已声明大小多读取一个字节，防止长度虚报；CRC 错误转为安全提示。"""
    try:
        with package.open(entry, "r") as stream:
            data = stream.read(entry.file_size + 1)
    except (RuntimeError, NotImplementedError, zipfile.BadZipFile, OSError, EOFError):
        raise ValueError("ZIP 条目无法安全读取，请重新压缩后重试。") from None
    if len(data) != entry.file_size:
        raise ValueError("ZIP 条目实际大小与目录不一致。")
    return data


def _is_os_metadata_entry(path: str) -> bool:
    """识别 macOS/Windows 图形压缩自动附带的系统元数据，避免 AppleDouble 伪装成 HTML/文档触发误报。"""
    parts = path.split("/")
    if any(part == "__MACOSX" for part in parts):
        return True
    name = parts[-1]
    return name.startswith("._") or name.casefold() in {".ds_store", "thumbs.db"}


def read_material_zip(raw: bytes) -> list[ArchiveFile]:
    """在内存中验证并读取全部文件；DOCX 容器除外，不接纳嵌套 ZIP。"""
    try:
        with zipfile.ZipFile(BytesIO(raw)) as package:
            entries = package.infolist()
            _validate_budgets(entries)
            paths = _validate_paths(entries)
            files: list[ArchiveFile] = []
            for entry in entries:
                if entry.is_dir():
                    continue
                path = paths[id(entry)]
                if _is_os_metadata_entry(path):
                    continue
                if PurePosixPath(path).suffix.lower() == ".zip":
                    raise ValueError("不支持嵌套 ZIP，请只保留需要识别的材料。")
                data = _read_entry(package, entry)
                if PurePosixPath(path).suffix.lower() != ".docx" and zipfile.is_zipfile(BytesIO(data)):
                    raise ValueError("不支持改名或嵌套的 ZIP 文件。")
                files.append(ArchiveFile(path, data))
            return files
    except ValueError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError):
        raise ValueError("无法读取 ZIP，请使用标准 ZIP 格式重新压缩。") from None

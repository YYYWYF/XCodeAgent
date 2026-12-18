"""将原始截图安全保存在工作区，并按清单读取原图或生成 UI 无损参考块。"""

from __future__ import annotations

import base64
import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.material_recognition import ImageRecognitionRequest
from app.services.requirement_image_preprocessing import (
    MAX_SOURCE_BYTES, SourceImage, decode_source_image, prepare_image, validate_source_image,
)
from app.services.requirement_materials import (
    MATERIALS_RELATIVE_PATH, MAX_REQUIREMENT_IMAGES, MAX_STORED_REQUIREMENT_IMAGES,
    RequirementImageEvidence, RequirementImageRecord, _MAX_MANIFEST_BYTES, _file_version, _regular_entry,
)

IMAGE_DIRECTORY = Path("inputs") / "screenshots"
_MIME_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


class RequirementImageUpload(RequirementImageEvidence):
    """创建时提交已核对的摘要、完整候选、源文件名和原始图片字节。"""
    model_config = ConfigDict(populate_by_name=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)
    name: str = Field(default="截图", min_length=1, max_length=255)
    image: ImageRecognitionRequest


@dataclass(frozen=True, slots=True)
class PreparedRequirementImage:
    """在创建事务前固定证据、原图身份和受控工作区相对路径。"""
    evidence: RequirementImageEvidence
    pixels: bytes
    raw: bytes
    material_id: str
    source_name: str
    relative_path: str
    media_type: str
    sha256: str
    size: int


class _StoredImage(RequirementImageRecord):
    """在主会话图片记录上补充路径与摘要的确定性一致性约束。"""

    @model_validator(mode="after")
    def validate_identity_and_path(self) -> _StoredImage:
        """路径必须由材料摘要和真实格式重建，不能由清单任意跳转。"""
        expected = PurePosixPath(IMAGE_DIRECTORY.as_posix()) / f"{self.material_id}.{_MIME_EXTENSIONS[self.media_type]}"
        if self.material_id != self.sha256 or PurePosixPath(self.relative_path) != expected:
            raise ValueError("截图清单身份或路径不匹配。")
        return self


class _StoredManifest(BaseModel):
    """图片读取只拥有 images 字段，线程和绑定由材料服务负责校验。"""
    model_config = ConfigDict(extra="ignore")
    images: list[_StoredImage] = Field(min_length=1, max_length=MAX_STORED_REQUIREMENT_IMAGES)


def prepare_requirement_images(images: list[RequirementImageUpload]) -> list[PreparedRequirementImage]:
    """复核真实格式、静态帧、像素预算和摘要，保存原图并另备无损预览。"""
    if len(images) > MAX_REQUIREMENT_IMAGES:
        raise ValueError(f"最多保存{MAX_REQUIREMENT_IMAGES}张需求截图。")
    prepared = []
    for value in images:
        image = RequirementImageUpload.model_validate(value)
        source = decode_source_image(image.image.data)
        pixels = prepare_image(source.raw, image.name, max_side=1536, min_readable_side=0,
            max_upscale_factor=1.0, enable_tiles=False, enable_auto_deskew=False,
            enable_orientation_guide=False, lossless=True)[0].pixels
        evidence = RequirementImageEvidence.model_validate(image.model_dump(
            include={"page_name", "observations", "visual_notes", "recognition"}))
        relative_path = (PurePosixPath(IMAGE_DIRECTORY.as_posix()) / f"{source.sha256}.{source.extension}").as_posix()
        prepared.append(PreparedRequirementImage(evidence=evidence, pixels=pixels, raw=source.raw,
            material_id=source.sha256, source_name=image.name, relative_path=relative_path,
            media_type=source.media_type, sha256=source.sha256, size=source.size))
    return prepared


def write_requirement_image(prepared_metadata: Path, prepared_image: PreparedRequirementImage) -> None:
    """在尚未发布的创建目录写入原图，同内容副本可复用但绝不覆盖不同字节。"""
    if hashlib.sha256(prepared_image.raw).hexdigest() != prepared_image.sha256:
        raise ValueError("截图内容摘要在创建期间发生变化。")
    expected = PurePosixPath(IMAGE_DIRECTORY.as_posix()) / f"{prepared_image.sha256}.{_MIME_EXTENSIONS[prepared_image.media_type]}"
    if PurePosixPath(prepared_image.relative_path) != expected or len(prepared_image.raw) != prepared_image.size:
        raise ValueError("截图创建元数据无效。")
    directory = prepared_metadata / IMAGE_DIRECTORY
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = prepared_metadata / Path(*expected.parts)
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        info = target.lstat()
        if not _regular_entry(info, stat.S_IFREG) or info.st_nlink != 1 or info.st_size != len(prepared_image.raw):
            raise ValueError("截图副本已存在且身份无效。") from None
        with target.open("rb") as stream:
            if stream.read(len(prepared_image.raw) + 1) != prepared_image.raw:
                raise ValueError("截图副本内容不一致，请重新创建。") from None
        return
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(prepared_image.raw)
        stream.flush()
        os.fsync(stream.fileno())


def _directory_identities(directories: tuple[Path, ...]) -> tuple[tuple[int, int], ...]:
    """核对固定父目录身份，拒绝符号链接和 Windows 重解析点。"""
    identities = []
    for directory in directories:
        info = directory.lstat()
        if not _regular_entry(info, stat.S_IFDIR) or not info.st_ino:
            raise OSError("截图目录无效。")
        identities.append((info.st_dev, info.st_ino))
    return tuple(identities)


def _image_directories(root: Path) -> tuple[Path, ...]:
    """返回从工作区到截图目录的固定父目录链。"""
    metadata = root / WORKSPACE_ARTIFACT_DIR
    return root, metadata, metadata / "inputs", metadata / IMAGE_DIRECTORY


def _manifest_directories(root: Path) -> tuple[Path, ...]:
    """返回材料清单的固定父目录链。"""
    metadata = root / WORKSPACE_ARTIFACT_DIR
    return root, metadata, metadata / MATERIALS_RELATIVE_PATH.parent


def _safe_read(target: Path, directories: Callable[[], tuple[Path, ...]], max_bytes: int) -> bytes:
    """有界读取普通文件，并分别比较路径和句柄前后的完整版本。"""
    identities = _directory_identities(directories())
    before = target.lstat()
    if (not _regular_entry(before, stat.S_IFREG) or before.st_nlink != 1 or not before.st_ino
            or not 0 < before.st_size <= max_bytes):
        raise OSError("截图文件无效。")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(target, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (not _regular_entry(opened, stat.S_IFREG) or opened.st_nlink != 1 or not opened.st_ino
                or not os.path.samestat(before, opened) or before.st_size != opened.st_size
                or before.st_mtime_ns != opened.st_mtime_ns):
            raise OSError("截图文件身份已变化。")
        data = stream.read(opened.st_size + 1)
        after = target.lstat()
        if (len(data) != opened.st_size or not _regular_entry(after, stat.S_IFREG)
                or _file_version(before) != _file_version(after)
                or _file_version(opened) != _file_version(os.fstat(stream.fileno()))
                or _directory_identities(directories()) != identities):
            raise OSError("截图文件在读取期间发生变化。")
    return data


def write_runtime_requirement_image(root: Path, prepared: PreparedRequirementImage) -> None:
    """在现有工作区只新增不可变原图，拒绝链接、同名异内容及并发目录替换。"""
    metadata = root / WORKSPACE_ARTIFACT_DIR
    _directory_identities((root, metadata))
    for directory in (metadata / "inputs", metadata / IMAGE_DIRECTORY):
        directory.mkdir(mode=0o700, exist_ok=True)
        _directory_identities((root, metadata, directory))
    identities = _directory_identities(_image_directories(root))
    expected = PurePosixPath(IMAGE_DIRECTORY.as_posix()) / f"{prepared.sha256}.{_MIME_EXTENSIONS[prepared.media_type]}"
    if (prepared.material_id != prepared.sha256 or prepared.relative_path != expected.as_posix()
            or len(prepared.raw) != prepared.size or hashlib.sha256(prepared.raw).hexdigest() != prepared.sha256):
        raise ValueError("新增截图的身份或原字节不一致。")
    target = metadata.joinpath(*expected.parts)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags, 0o600)
    except FileExistsError:
        if _safe_read(target, lambda: _image_directories(root), MAX_SOURCE_BYTES) != prepared.raw:
            raise ValueError("截图副本与当前材料不一致，不能覆盖。") from None
    else:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(prepared.raw)
            stream.flush()
            os.fsync(stream.fileno())
        if _safe_read(target, lambda: _image_directories(root), MAX_SOURCE_BYTES) != prepared.raw:
            raise ValueError("新增截图在保存期间发生变化。")
    if _directory_identities(_image_directories(root)) != identities:
        raise ValueError("截图目录在保存期间发生变化。")


def _load_manifest(root: Path) -> _StoredManifest:
    """从固定清单加载当前图片记录，不接受调用方提供任意文件路径。"""
    target = root / WORKSPACE_ARTIFACT_DIR / MATERIALS_RELATIVE_PATH
    return _StoredManifest.model_validate_json(_safe_read(target, lambda: _manifest_directories(root), _MAX_MANIFEST_BYTES))


def _read_stored_image(root: Path, stored: _StoredImage) -> SourceImage:
    """按已验证清单读取原图，并再次核对大小、真实格式和 SHA256。"""
    target = root / WORKSPACE_ARTIFACT_DIR / Path(*PurePosixPath(stored.relative_path).parts)
    raw = _safe_read(target, lambda: _image_directories(root), MAX_SOURCE_BYTES)
    source = validate_source_image(raw)
    if source.sha256 != stored.sha256 or source.media_type != stored.media_type or source.size != stored.size:
        raise OSError("截图内容与材料清单不一致。")
    return source


def read_requirement_image(root: Path, image_index: int) -> dict[str, str]:
    """按当前清单索引读取原始 PNG/JPEG/WebP，不返回增强或压缩预览。"""
    if not isinstance(image_index, int) or isinstance(image_index, bool) or not 0 <= image_index < MAX_STORED_REQUIREMENT_IMAGES:
        raise ValueError("截图索引无效。")
    try:
        manifest = _load_manifest(root)
        if image_index >= len(manifest.images):
            raise ValueError("该截图没有可读取的本地原图，仍可查看识别摘要。")
        source = _read_stored_image(root, manifest.images[image_index])
        return {"mediaType": source.media_type, "data": base64.b64encode(source.raw).decode("ascii")}
    except FileNotFoundError:
        raise ValueError("该截图没有可读取的本地原图，仍可查看识别摘要。") from None
    except ValueError as error:
        if "没有可读取" in str(error):
            raise
        raise ValueError("无法读取截图原图，请检查工作区后重试。") from None
    except OSError:
        raise ValueError("无法读取截图原图，请检查工作区后重试。") from None


def read_ui_reference_images(root: Path, material_ids: list[str]) -> list[dict[str, Any]]:
    """仅为指定材料生成保色 PNG 块，不增强、不纠偏，长图使用无损切片。"""
    if not material_ids or len(material_ids) > MAX_REQUIREMENT_IMAGES or len(set(material_ids)) != len(material_ids):
        raise ValueError("请选择不重复的有效截图材料。")
    if any(not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value)
           for value in material_ids):
        raise ValueError("截图材料标识无效。")
    try:
        manifest = _load_manifest(root)
        groups: dict[str, list[tuple[str, Any]]] = {"overview": [], "tiles": []}
        for material_id in material_ids:
            stored = next((item for item in manifest.images if item.material_id == material_id), None)
            if stored is None:
                raise ValueError("所选截图材料已不可用，请重新选择。")
            source = _read_stored_image(root, stored)
            views = prepare_image(source.raw, stored.name, max_side=2048, min_readable_side=0,
                max_upscale_factor=1.0, enable_auto_deskew=False, enable_orientation_guide=False, lossless=True)
            for view in views:
                groups["overview" if view.label == "overview" else "tiles"].append((material_id, view))
        blocks, seen = [], set()
        for material_id, view in [*groups["overview"], *groups["tiles"]]:
            # 不同原图即使像素相同也分别保留来源，只在同一材料内去除重复派生视图。
            view_key = (material_id, view.sha256)
            if view_key in seen:
                continue
            seen.add(view_key)
            blocks.append({"type": "image_url", "image_url": {"url": "data:image/png;base64,"
                + base64.b64encode(view.pixels).decode("ascii")}})
        return blocks
    except FileNotFoundError:
        raise ValueError("所选截图没有本地原图，请重新提供材料。") from None
    except ValidationError:
        raise ValueError("截图材料清单无效，请检查工作区后重试。") from None
    except OSError:
        raise ValueError("无法读取 UI 参考截图，请检查工作区后重试。") from None

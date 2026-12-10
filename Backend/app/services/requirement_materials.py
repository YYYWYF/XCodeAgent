"""按创建规划线程保存截图摘要和页面关联，不保存原图。"""

from __future__ import annotations

import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Annotated, Literal, TypedDict
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.branding import WORKSPACE_ARTIFACT_DIR

MAX_REQUIREMENT_IMAGES = 4
MATERIALS_RELATIVE_PATH = Path("runtime") / "requirement-materials.json"
_MAX_MANIFEST_BYTES = 48 * 1024
logger = logging.getLogger(__name__)


class RequirementImageEvidence(BaseModel):
    """仅保存可供产品规划使用的观察与布局摘要，不保存源文件名或图片。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    page_name: str = Field(default="", alias="pageName", max_length=100)
    observations: str = Field(min_length=1, max_length=1000)
    visual_notes: str = Field(default="", alias="visualNotes", max_length=650)


_PageId = Annotated[str, Field(min_length=1, max_length=256)]
_ImageIndex = Annotated[int, Field(ge=0, lt=MAX_REQUIREMENT_IMAGES)]
_BindingMode = Literal["auto", "manual", "ignore"]


class RequirementMaterialBinding(BaseModel):
    """一张截图的显式选择；只有手动指定时才接受页面 ID。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True)
    imageIndex: _ImageIndex
    mode: _BindingMode
    pageId: _PageId | None = None

    @model_validator(mode="after")
    def validate_page_selection(self) -> RequirementMaterialBinding:
        """拒绝缺少手动目标或在自动、停用模式中提交目标的请求。"""
        if (self.mode == "manual") != (self.pageId is not None):
            raise ValueError("只有手动指定时才需要选择页面。")
        return self


class RequirementMaterialReference(TypedDict):
    """向设计稿确认卡说明实际关联，不返回原图或需求观察正文。"""

    imageIndex: int
    pageName: str
    visualNotes: str
    mode: _BindingMode
    pageId: str | None


class _RequirementMaterials(BaseModel):
    """当前创建规划的单线程材料清单；截图顺序在创建后固定。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=256)
    images: list[RequirementImageEvidence] = Field(min_length=1, max_length=MAX_REQUIREMENT_IMAGES)
    # 无键表示自动匹配，null 表示明确停用，其余值为稳定 pageId。
    page_bindings: dict[_ImageIndex, _PageId | None] = Field(default_factory=dict)


def write_requirement_materials(
    prepared_metadata: Path, thread_id: str, images: list[RequirementImageEvidence],
) -> None:
    """只写入创建事务尚未发布的元数据目录，随整个目录一次提交。"""
    if not images:
        return
    manifest = _RequirementMaterials(thread_id=thread_id, images=images)
    target = prepared_metadata / MATERIALS_RELATIVE_PATH
    target.parent.mkdir(mode=0o700, exist_ok=True)
    target.write_bytes(manifest.model_dump_json(by_alias=True).encode("utf-8"))


def _regular_entry(info: os.stat_result, kind: int) -> bool:
    """拒绝符号链接、Windows 重解析点和非预期文件类型。"""
    return stat.S_IFMT(info.st_mode) == kind and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _file_version(info: os.stat_result) -> tuple[int, ...]:
    """仅在前后同源的元数据中比较完整版本，兼容 Windows 的 ctime 语义差异。"""
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink


def _material_directories(root: Path) -> tuple[tuple[int, int], ...]:
    """核对固定父目录实体，拒绝符号链接、重解析点或无法确认的身份。"""
    metadata = root / WORKSPACE_ARTIFACT_DIR
    identities = []
    for directory in (metadata, metadata / MATERIALS_RELATIVE_PATH.parent):
        info = directory.lstat()
        if not _regular_entry(info, stat.S_IFDIR) or not info.st_ino:
            raise OSError("截图摘要目录无效。")
        identities.append((info.st_dev, info.st_ino))
    return tuple(identities)


def _read_material_bytes(root: Path) -> bytes:
    """固定路径、固定读量；核对普通文件身份，且不跨路径和句柄比较 ctime。"""
    directories = _material_directories(root)
    target = root / WORKSPACE_ARTIFACT_DIR / MATERIALS_RELATIVE_PATH
    before = target.lstat()
    if not _regular_entry(before, stat.S_IFREG) or before.st_nlink != 1 or not before.st_ino:
        raise OSError("截图摘要文件无效。")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(target, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not (
            _regular_entry(opened, stat.S_IFREG) and opened.st_nlink == 1
            and opened.st_ino and os.path.samestat(before, opened)
            and before.st_size == opened.st_size <= _MAX_MANIFEST_BYTES
            and before.st_mtime_ns == opened.st_mtime_ns
        ):
            raise OSError("截图摘要文件身份或大小无效。")
        data = stream.read(opened.st_size + 1)
        after = target.lstat()
        if (
            len(data) != opened.st_size
            or not _regular_entry(after, stat.S_IFREG)
            or _file_version(before) != _file_version(after)
            or _file_version(opened) != _file_version(os.fstat(stream.fileno()))
            or _material_directories(root) != directories
        ):
            raise OSError("截图摘要文件在读取期间发生变化。")
    return data


def _read_manifest(
    workspace: str | Path, thread_id: str,
) -> tuple[_RequirementMaterials, bytes] | None:
    """只加载明确归属该规划线程的有效材料；无材料与损坏分别处理。"""
    if not workspace or not thread_id:
        return None
    try:
        data = _read_material_bytes(Path(workspace))
        manifest = _RequirementMaterials.model_validate_json(data)
    except FileNotFoundError:
        return None
    except (OSError, ValidationError):
        raise ValueError("无法读取截图摘要，请检查工作区后重试。") from None
    return (manifest, data) if manifest.thread_id == thread_id else None


def _read_optional_manifest(workspace: str | Path, thread_id: str) -> _RequirementMaterials | None:
    """模型输入可降级为无截图，不把目录或用户摘要写入日志。"""
    try:
        result = _read_manifest(workspace, thread_id)
        return result[0] if result else None
    except ValueError:
        logger.warning("无法读取当前应用的截图摘要，继续以文字需求规划。")
        return None


def read_requirement_materials(workspace: str | Path, thread_id: str) -> list[RequirementImageEvidence]:
    """需求阶段只读取原始观察，不受视觉关联选择影响。"""
    manifest = _read_optional_manifest(workspace, thread_id)
    return manifest.images if manifest else []


def _name_key(name: str) -> str:
    """仅消除大小写、全半角与空白差异，不使用模糊名称猜测页面归属。"""
    return "".join(normalize("NFKC", name).casefold().split())


def _reference_pages(pages: list[dict], deleted_ids: set[str]) -> dict[str, str]:
    """按稳定 ID 保留当前 ProductPlan 中未删除的业务页。"""
    return {
        page_id: str(page.get("name") or "")
        for page in pages
        if (page_id := str(page.get("pageId") or "").strip())
        and page_id not in deleted_ids and page.get("_change_status") != "deleted"
    }


def _project_references(
    manifest: _RequirementMaterials, pages: dict[str, str],
) -> list[RequirementMaterialReference]:
    """手动指定优先于唯一同名；目标消失时不悄悄回退到另一页。"""
    page_ids: dict[str, list[str]] = {}
    for page_id, name in pages.items():
        if key := _name_key(name):
            page_ids.setdefault(key, []).append(page_id)
    result: list[RequirementMaterialReference] = []
    for index, image in enumerate(manifest.images):
        mode: _BindingMode = "auto"
        target = None
        if index in manifest.page_bindings:
            chosen = manifest.page_bindings[index]
            mode = "manual" if chosen else "ignore"
            if image.visual_notes and chosen in pages:
                target = chosen
        elif image.visual_notes:
            matches = page_ids.get(_name_key(image.page_name), [])
            if len(matches) == 1:
                target = matches[0]
        result.append(RequirementMaterialReference(
            imageIndex=index, pageName=image.page_name, visualNotes=image.visual_notes, mode=mode, pageId=target,
        ))
    return result


def visual_notes_by_page(
    workspace: str | Path, thread_id: str, pages: list[dict], deleted_ids: set[str],
) -> dict[str, tuple[str, ...]]:
    """生成任务与 UI 共用同一关联规则，只取布局文字，不改变 ProductPlan。"""
    manifest = _read_optional_manifest(workspace, thread_id)
    if manifest is None:
        return {}
    notes: dict[str, list[str]] = {}
    for reference in _project_references(manifest, _reference_pages(pages, deleted_ids)):
        if page_id := reference["pageId"]:
            notes.setdefault(page_id, []).append(reference["visualNotes"])
    return {page_id: tuple(dict.fromkeys(values)) for page_id, values in notes.items()}


def _replace_manifest(root: Path, original: bytes, manifest: _RequirementMaterials) -> None:
    """同目录原子提交；先关闭句柄再替换，发现源或父目录变化则拒绝覆盖。"""
    target = root / WORKSPACE_ARTIFACT_DIR / MATERIALS_RELATIVE_PATH
    temporary: Path | None = None
    try:
        directories = _material_directories(root)
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".requirement-materials-", suffix=".tmp", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                stream.write(manifest.model_dump_json(by_alias=True).encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            if _read_material_bytes(root) != original or _material_directories(root) != directories:
                raise ValueError("截图摘要已经变化，请重新读取后再保存。")
            os.replace(temporary, target)
            temporary = None
        finally:
            if temporary is not None:
                # 不在意外替换的目录下清理同名文件，也不掩盖原始保存错误。
                try:
                    if _material_directories(root) == directories:
                        temporary.unlink(missing_ok=True)
                except OSError:
                    logger.warning("无法清理截图摘要的临时文件。")
    except OSError:
        raise ValueError("无法保存截图关联，请检查工作区后重试。") from None


def requirement_material_references(
    workspace: str, thread_id: str, pages: list[dict], deleted_ids: set[str],
    *, binding: RequirementMaterialBinding | None = None,
) -> list[RequirementMaterialReference]:
    """读取关联投影或保存一张截图的选择；调用方在规划锁内核对审阅门。"""
    loaded = _read_manifest(workspace, thread_id)
    if loaded is None:
        if binding is not None:
            raise ValueError("当前规划没有可关联的截图。")
        return []
    manifest, original = loaded
    targets = _reference_pages(pages, deleted_ids)
    if binding is not None:
        index = binding.imageIndex
        if index >= len(manifest.images) or not manifest.images[index].visual_notes:
            raise ValueError("这张截图没有可关联的布局摘要。")
        if binding.pageId is not None and binding.pageId not in targets:
            raise ValueError("所选页面已不存在或已删除，请重新选择。")
        previous = dict(manifest.page_bindings)
        if binding.mode == "auto":
            manifest.page_bindings.pop(index, None)
        else:
            manifest.page_bindings[index] = binding.pageId
        if manifest.page_bindings != previous:
            _replace_manifest(Path(workspace), original, manifest)
    return _project_references(manifest, targets)

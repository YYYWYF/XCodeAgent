"""按创建规划线程保存材料清单和逐页截图引用，不保存用户本机路径。"""

from __future__ import annotations

import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.branding import WORKSPACE_ARTIFACT_DIR

MAX_REQUIREMENT_IMAGES = 4
MAX_REQUIREMENT_DOCUMENTS = 64
MATERIALS_RELATIVE_PATH = Path("runtime") / "requirement-materials.json"
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_MaterialId = Annotated[str, Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]
_PageId = Annotated[str, Field(min_length=1, max_length=256)]
logger = logging.getLogger(__name__)


class RequirementImageEvidence(BaseModel):
    """保存需求观察和完整截图候选，候选只作为待核对材料而非确认事实。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    page_name: str = Field(default="", alias="pageName", max_length=100)
    observations: str = Field(min_length=1, max_length=4000)
    visual_notes: str = Field(default="", alias="visualNotes", max_length=4000)
    recognition: dict[str, Any] = Field(default_factory=dict)


class RequirementImageRecord(RequirementImageEvidence):
    """创建工作区后固定保存的图片身份、摘要和受控原图位置。"""

    material_id: _MaterialId = Field(alias="materialId")
    name: str = Field(min_length=1, max_length=255)
    relative_path: str = Field(alias="relativePath", min_length=1, max_length=2048)
    media_type: Literal["image/png", "image/jpeg", "image/webp"] = Field(alias="mediaType")
    sha256: _MaterialId
    size: int = Field(gt=0, le=8 * 1024 * 1024)


class RequirementDocumentRecord(BaseModel):
    """记录文档或原型条目的稳定身份，不把 ZIP 虚拟路径当成本机路径。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    material_id: _MaterialId = Field(alias="materialId")
    name: str = Field(min_length=1, max_length=2048)
    kind: Literal["document", "html"]
    relative_path: str = Field(alias="relativePath", min_length=1, max_length=2048)
    media_type: str = Field(alias="mediaType", min_length=1, max_length=128)
    sha256: _MaterialId
    size: int = Field(gt=0, le=64 * 1024 * 1024)


class RequirementMaterialBinding(BaseModel):
    """一个页面对下次生成的显式图片选择；未出现绑定表示尚未选择。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True)

    pageId: _PageId
    mode: Literal["images", "none"]
    materialIds: list[_MaterialId] = Field(default_factory=list, max_length=MAX_REQUIREMENT_IMAGES)
    primaryMaterialId: _MaterialId | None = None

    @model_validator(mode="after")
    def validate_image_selection(self) -> "RequirementMaterialBinding":
        """引用模式必须有图，主要参考必须属于选择，停用模式不能残留图片。"""
        if len(set(self.materialIds)) != len(self.materialIds):
            raise ValueError("同一页面不能重复选择同一张图片。")
        if self.mode == "none":
            if self.materialIds or self.primaryMaterialId is not None:
                raise ValueError("不使用图片时不能保留图片选择。")
            return self
        if not self.materialIds:
            raise ValueError("引用图片时至少选择一张图片。")
        if self.primaryMaterialId is None:
            self.primaryMaterialId = self.materialIds[0]
        if self.primaryMaterialId not in self.materialIds:
            raise ValueError("主要参考必须来自当前页面已选择的图片。")
        return self


class RequirementMaterialReference(TypedDict):
    """向设计稿确认卡返回材料摘要，原图仍由独立动作按需读取。"""

    imageIndex: int
    materialId: str
    name: str
    pageName: str
    observations: str
    visualNotes: str


class RequirementMaterialReferences(TypedDict):
    """图片列表与逐页选择分开返回，避免把推荐当成已保存绑定。"""

    references: list[RequirementMaterialReference]
    pageBindings: list[dict[str, Any]]


class UiReferenceSelection(TypedDict):
    """单页生成实际使用的有序材料标识和对应布局摘要。"""

    materialIds: tuple[str, ...]
    visualNotes: tuple[str, ...]


class _RequirementMaterials(BaseModel):
    """当前创建规划的单线程材料清单；材料顺序和页面选择均可持久恢复。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=256)
    images: list[RequirementImageRecord] = Field(default_factory=list, max_length=MAX_REQUIREMENT_IMAGES)
    documents: list[RequirementDocumentRecord] = Field(default_factory=list, max_length=MAX_REQUIREMENT_DOCUMENTS)
    page_bindings: list[RequirementMaterialBinding] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def validate_unique_materials(self) -> "_RequirementMaterials":
        """清单内的材料标识与页面绑定必须唯一，避免读取时出现歧义。"""
        image_ids = [image.material_id for image in self.images]
        document_ids = [document.material_id for document in self.documents]
        page_ids = [binding.pageId for binding in self.page_bindings]
        if len(set(image_ids)) != len(image_ids) or len(set(document_ids)) != len(document_ids):
            raise ValueError("材料清单包含重复标识。")
        if len(set(page_ids)) != len(page_ids):
            raise ValueError("材料清单包含重复页面绑定。")
        if not self.images and not self.documents:
            raise ValueError("材料清单不能为空。")
        return self


def write_requirement_materials(
    prepared_metadata: Path, thread_id: str,
    images: list[RequirementImageRecord] | None = None,
    documents: list[RequirementDocumentRecord] | None = None,
) -> None:
    """只写入创建事务尚未发布的元数据目录，随整个目录一次提交。"""
    if not images and not documents:
        return
    manifest = _RequirementMaterials(thread_id=thread_id, images=images or [], documents=documents or [])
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
            raise OSError("材料摘要目录无效。")
        identities.append((info.st_dev, info.st_ino))
    return tuple(identities)


def _read_material_bytes(root: Path) -> bytes:
    """固定路径、固定读量；核对普通文件身份，且不跨路径和句柄比较 ctime。"""
    directories = _material_directories(root)
    target = root / WORKSPACE_ARTIFACT_DIR / MATERIALS_RELATIVE_PATH
    before = target.lstat()
    if not _regular_entry(before, stat.S_IFREG) or before.st_nlink != 1 or not before.st_ino:
        raise OSError("材料摘要文件无效。")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(target, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not (
            _regular_entry(opened, stat.S_IFREG) and opened.st_nlink == 1
            and opened.st_ino and os.path.samestat(before, opened)
            and before.st_size == opened.st_size <= _MAX_MANIFEST_BYTES
            and before.st_mtime_ns == opened.st_mtime_ns
        ):
            raise OSError("材料摘要文件身份或大小无效。")
        data = stream.read(opened.st_size + 1)
        after = target.lstat()
        if (
            len(data) != opened.st_size
            or not _regular_entry(after, stat.S_IFREG)
            or _file_version(before) != _file_version(after)
            or _file_version(opened) != _file_version(os.fstat(stream.fileno()))
            or _material_directories(root) != directories
        ):
            raise OSError("材料摘要文件在读取期间发生变化。")
    return data


def _read_manifest(workspace: str | Path, thread_id: str) -> tuple[_RequirementMaterials, bytes] | None:
    """只加载明确归属该规划线程的有效材料；无材料与损坏分别处理。"""
    if not workspace or not thread_id:
        return None
    try:
        data = _read_material_bytes(Path(workspace))
        manifest = _RequirementMaterials.model_validate_json(data)
    except FileNotFoundError:
        return None
    except (OSError, ValidationError):
        raise ValueError("无法读取材料摘要，请检查工作区后重试。") from None
    return (manifest, data) if manifest.thread_id == thread_id else None


def _read_optional_manifest(workspace: str | Path, thread_id: str) -> _RequirementMaterials | None:
    """需求模型输入可降级为无截图，不把目录或用户摘要写入日志。"""
    try:
        result = _read_manifest(workspace, thread_id)
        return result[0] if result else None
    except ValueError:
        logger.warning("无法读取当前应用的截图摘要，继续以文字需求规划。")
        return None


def read_requirement_materials(workspace: str | Path, thread_id: str) -> list[RequirementImageRecord]:
    """需求阶段读取完整图片候选，不受 UI 视觉关联选择影响。"""
    manifest = _read_optional_manifest(workspace, thread_id)
    return manifest.images if manifest else []


def _reference_pages(pages: list[dict], deleted_ids: set[str]) -> dict[str, str]:
    """按稳定 ID 保留当前 ProductPlan 中未删除的业务页。"""
    return {
        page_id: str(page.get("name") or "")
        for page in pages
        if (page_id := str(page.get("pageId") or "").strip())
        and page_id not in deleted_ids and page.get("_change_status") != "deleted"
    }


def _project_references(manifest: _RequirementMaterials) -> list[RequirementMaterialReference]:
    """按固定图片顺序返回稳定标识和识别摘要，不猜测页面归属。"""
    return [
        RequirementMaterialReference(
            imageIndex=index, materialId=image.material_id, name=image.name,
            pageName=image.page_name, observations=image.observations, visualNotes=image.visual_notes,
        )
        for index, image in enumerate(manifest.images)
    ]


def _project_bindings(manifest: _RequirementMaterials) -> list[dict[str, Any]]:
    """逐页返回已经保存的选择，未选择的页面不产生伪绑定。"""
    return [binding.model_dump() for binding in manifest.page_bindings]


def _ordered_selection(binding: RequirementMaterialBinding) -> list[str]:
    """主要参考排在首位，其余图片保持用户保存的顺序。"""
    if binding.mode != "images":
        return []
    return [binding.primaryMaterialId or binding.materialIds[0]] + [
        material_id for material_id in binding.materialIds if material_id != binding.primaryMaterialId
    ]


def visual_references_by_page(
    workspace: str | Path, thread_id: str, pages: list[dict], deleted_ids: set[str],
) -> dict[str, UiReferenceSelection]:
    """只采用显式逐页绑定；引用失效时明确失败，不降级或替换为其他图片。"""
    loaded = _read_manifest(workspace, thread_id)
    if loaded is None:
        return {}
    manifest, _ = loaded
    targets = _reference_pages(pages, deleted_ids)
    images = {image.material_id: image for image in manifest.images}
    result: dict[str, UiReferenceSelection] = {}
    for binding in manifest.page_bindings:
        if binding.mode != "images" or binding.pageId not in targets:
            continue
        material_ids = _ordered_selection(binding)
        missing = [material_id for material_id in material_ids if material_id not in images]
        if missing:
            raise ValueError("页面引用的图片已不可用，请重新选择后再生成。")
        result[binding.pageId] = UiReferenceSelection(
            materialIds=tuple(material_ids),
            visualNotes=tuple(images[material_id].visual_notes for material_id in material_ids),
        )
    return result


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
                raise ValueError("材料摘要已经变化，请重新读取后再保存。")
            os.replace(temporary, target)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    if _material_directories(root) == directories:
                        temporary.unlink(missing_ok=True)
                except OSError:
                    logger.warning("无法清理材料摘要的临时文件。")
    except OSError:
        raise ValueError("无法保存截图关联，请检查工作区后重试。") from None


def requirement_material_references(
    workspace: str, thread_id: str, pages: list[dict], deleted_ids: set[str],
    *, binding: RequirementMaterialBinding | None = None,
) -> RequirementMaterialReferences:
    """读取图片与逐页绑定，或在规划锁内原子保存一个页面的下次生成选择。"""
    loaded = _read_manifest(workspace, thread_id)
    if loaded is None:
        if binding is not None:
            raise ValueError("当前规划没有可关联的截图。")
        return RequirementMaterialReferences(references=[], pageBindings=[])
    manifest, original = loaded
    targets = _reference_pages(pages, deleted_ids)
    if binding is not None:
        if binding.pageId not in targets:
            raise ValueError("所选页面已不存在或已删除，请重新选择。")
        known = {image.material_id for image in manifest.images}
        if any(material_id not in known for material_id in binding.materialIds):
            raise ValueError("所选图片已不可用，请重新读取材料后再选择。")
        remaining = [item for item in manifest.page_bindings if item.pageId != binding.pageId]
        updated = remaining + [binding]
        if [item.model_dump() for item in updated] != [item.model_dump() for item in manifest.page_bindings]:
            manifest.page_bindings = updated
            _replace_manifest(Path(workspace), original, manifest)
    return RequirementMaterialReferences(
        references=_project_references(manifest), pageBindings=_project_bindings(manifest),
    )

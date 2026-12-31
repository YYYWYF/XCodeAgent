"""按创建规划线程保存材料清单和逐页截图引用，不保存用户本机路径。"""

from __future__ import annotations

import hashlib
import logging
import os
import stat
import tempfile
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.branding import WORKSPACE_ARTIFACT_DIR

MAX_REQUIREMENT_IMAGES = 4
# 单次联合识图最多四张，工作区参考库可以继续追加截图，两种预算分别控制。
MAX_STORED_REQUIREMENT_IMAGES = 64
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
    observations: str = Field(default="", max_length=20_000)
    visual_notes: str = Field(default="", alias="visualNotes", max_length=12_000)
    issues: list[str] = Field(default_factory=list, max_length=100)
    source_locations: list[dict[str, Any]] = Field(default_factory=list, alias="sourceLocations", max_length=200)


class RequirementMaterialBinding(BaseModel):
    """一个页面对下次生成的显式图片或 HTML 选择；未出现绑定表示尚未选择。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True)

    pageId: _PageId
    mode: Literal["images", "materials", "none"]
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
            raise ValueError("引用材料时至少选择一份原型或图片。")
        if self.mode == "materials":
            if len(self.materialIds) != 1 or self.primaryMaterialId is not None:
                raise ValueError("HTML 原型参考只选择一份材料，不携带主要图片。")
            return self
        if self.primaryMaterialId is None:
            self.primaryMaterialId = self.materialIds[0]
        if self.primaryMaterialId not in self.materialIds:
            raise ValueError("主要参考必须来自当前页面已选择的图片。")
        return self


class RequirementMaterialReference(TypedDict):
    """向设计稿确认卡返回已有识别摘要，原图仍由独立动作按需读取。"""

    imageIndex: int | None
    kind: str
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
    """单页生成实际使用的有序材料标识、原图子集和完整识别结果。"""

    materialIds: tuple[str, ...]
    imageMaterialIds: tuple[str, ...]
    visualNotes: tuple[str, ...]
    recognitionResults: tuple[dict[str, Any], ...]


class _RequirementMaterials(BaseModel):
    """当前创建规划的单线程材料清单；材料顺序和页面选择均可持久恢复。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=256)
    images: list[RequirementImageRecord] = Field(default_factory=list, max_length=MAX_STORED_REQUIREMENT_IMAGES)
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
    for directory in (root, metadata, metadata / MATERIALS_RELATIVE_PATH.parent):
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
    try:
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
    except FileNotFoundError:
        # 只有首次路径检查的缺失代表无清单，已开始读取后的消失属于并发变化。
        raise OSError("材料摘要文件在读取期间消失。") from None
    return data


def read_requirement_material_manifest(workspace: str | Path) -> _RequirementMaterials | None:
    """只读取工作区当前真实清单，缺失返回空值，损坏或不安全读取明确失败。"""
    try:
        return _RequirementMaterials.model_validate_json(_read_material_bytes(Path(workspace)))
    except FileNotFoundError:
        return None
    except (OSError, ValidationError):
        raise ValueError("无法读取材料摘要，请检查工作区后重试。") from None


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


def read_requirement_document_materials(workspace: str | Path, thread_id: str) -> list[RequirementDocumentRecord]:
    """需求阶段读取当前线程已成功识别并落盘的文档与 HTML 原型结果。"""
    manifest = _read_optional_manifest(workspace, thread_id)
    return manifest.documents if manifest else []


def _reference_pages(pages: list[dict], deleted_ids: set[str]) -> dict[str, str]:
    """按稳定 ID 保留当前 ProductPlan 中未删除的业务页。"""
    return {
        page_id: str(page.get("name") or "")
        for page in pages
        if (page_id := str(page.get("pageId") or "").strip())
        and page_id not in deleted_ids and page.get("_change_status") != "deleted"
    }


def _project_references(manifest: _RequirementMaterials) -> list[RequirementMaterialReference]:
    """返回截图和 HTML 原型的既有识别结果，文档不作为视觉生成参考。"""
    return [
        RequirementMaterialReference(
            imageIndex=index, kind="image", materialId=image.material_id, name=image.name,
            pageName=image.page_name, observations=image.observations, visualNotes=image.visual_notes,
        )
        for index, image in enumerate(manifest.images)
    ] + [
        RequirementMaterialReference(
            imageIndex=None, kind="html", materialId=document.material_id, name=document.name,
            pageName="", observations=document.observations, visualNotes=document.visual_notes,
        )
        for document in manifest.documents if document.kind == "html"
    ]


def _project_bindings(manifest: _RequirementMaterials) -> list[dict[str, Any]]:
    """逐页返回已经保存的选择，未选择的页面不产生伪绑定。"""
    return [binding.model_dump() for binding in manifest.page_bindings]


def _ordered_selection(binding: RequirementMaterialBinding) -> list[str]:
    """主要参考排在首位，其余图片保持用户保存的顺序。"""
    if binding.mode not in {"images", "materials"}:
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
    documents = {document.material_id: document for document in manifest.documents if document.kind == "html"}
    result: dict[str, UiReferenceSelection] = {}
    for binding in manifest.page_bindings:
        if binding.mode == "none" or binding.pageId not in targets:
            continue
        material_ids = _ordered_selection(binding)
        known = images if binding.mode == "images" else documents
        if any(material_id not in known for material_id in material_ids):
            raise ValueError("页面引用的材料已不可用，请重新选择后再生成。")
        records = [known[material_id] for material_id in material_ids]
        result[binding.pageId] = UiReferenceSelection(
            materialIds=tuple(material_ids),
            imageMaterialIds=tuple(material_ids) if binding.mode == "images" else (),
            visualNotes=tuple(record.visual_notes for record in records),
            recognitionResults=tuple({
                "materialId": record.material_id, "name": record.name,
                "kind": "image" if isinstance(record, RequirementImageRecord) else "html",
                "observations": record.observations, "visualNotes": record.visual_notes,
                **({"recognition": record.recognition} if isinstance(record, RequirementImageRecord) else {
                    "issues": record.issues, "sourceLocations": record.source_locations,
                }),
            } for record in records),
        )
    return result


def _replace_manifest(root: Path, original: bytes | None, manifest: _RequirementMaterials) -> None:
    """同目录原子提交；首次创建不覆盖并发清单，关闭句柄后才替换或清理。"""
    target = root / WORKSPACE_ARTIFACT_DIR / MATERIALS_RELATIVE_PATH
    data = manifest.model_dump_json(by_alias=True).encode("utf-8")
    if len(data) > _MAX_MANIFEST_BYTES:
        raise ValueError("材料识别结果过多，无法保存，请减少参考材料。")
    temporary: Path | None = None
    try:
        directories = _material_directories(root)
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".requirement-materials-", suffix=".tmp", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                current = _read_material_bytes(root)
            except FileNotFoundError:
                current = None
            if current != original or _material_directories(root) != directories:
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


def add_requirement_reference_image(
    workspace: str, thread_id: str, pages: list[dict], deleted_ids: set[str],
    page_id: str, prepared: Any,
) -> RequirementMaterialReferences:
    """在当前规划锁内追加已识别原图与本页绑定，保留所有旧材料和其他页面选择。"""
    from app.services.requirement_material_images import write_runtime_requirement_image

    root = Path(workspace)
    if page_id not in _reference_pages(pages, deleted_ids):
        raise ValueError("所选页面已不存在或已删除，不能添加截图。")
    try:
        original = _read_material_bytes(root)
    except FileNotFoundError:
        original = None
    manifest = _RequirementMaterials.model_validate_json(original) if original is not None else None
    if manifest is not None and manifest.thread_id != thread_id:
        raise ValueError("材料清单不属于当前规划线程，不能追加截图。")
    record = RequirementImageRecord(
        **prepared.evidence.model_dump(by_alias=True), materialId=prepared.material_id,
        name=prepared.source_name, relativePath=prepared.relative_path, mediaType=prepared.media_type,
        sha256=prepared.sha256, size=prepared.size,
    )
    images = list(manifest.images) if manifest else []
    if not any(image.material_id == record.material_id for image in images):
        if len(images) >= MAX_STORED_REQUIREMENT_IMAGES:
            raise ValueError("工作区截图参考已达上限，不能再添加。")
        images.append(record)
    binding = RequirementMaterialBinding(pageId=page_id, mode="images", materialIds=[record.material_id])
    bindings = [item for item in manifest.page_bindings if item.pageId != page_id] if manifest else []
    updated = _RequirementMaterials(
        thread_id=thread_id, images=images, documents=manifest.documents if manifest else [],
        page_bindings=[*bindings, binding],
    )
    if len(updated.model_dump_json(by_alias=True).encode("utf-8")) > _MAX_MANIFEST_BYTES:
        raise ValueError("材料识别结果过多，无法添加截图。")
    write_runtime_requirement_image(root, prepared)
    runtime = root / WORKSPACE_ARTIFACT_DIR / MATERIALS_RELATIVE_PATH.parent
    runtime.mkdir(mode=0o700, exist_ok=True)
    _material_directories(root)
    _replace_manifest(root, original, updated)
    return RequirementMaterialReferences(references=_project_references(updated), pageBindings=_project_bindings(updated))


def _pick_primary_html_entry(entries: list[Any]) -> Any:
    """多页面 HTML ZIP 绑定单页时优先选用路径最短的 index.html，否则取首个 HTML 条目。"""
    index_candidates = [
        entry for entry in entries
        if PurePosixPath(entry.name).name.casefold() == "index.html"
    ]
    if index_candidates:
        return min(index_candidates, key=lambda item: (len(PurePosixPath(item.name).parts), item.name.casefold()))
    return entries[0]


def add_requirement_reference_html(
    workspace: str, thread_id: str, pages: list[dict], deleted_ids: set[str],
    page_id: str, batch: Any,
) -> RequirementMaterialReferences:
    """在当前规划锁内追加已识别 HTML 原型（单文件或工程 ZIP）并绑定本页，保留旧材料与其他页面选择。"""
    from app.services.requirement_material_files import _material_target, _write_material_bytes

    root = Path(workspace)
    if page_id not in _reference_pages(pages, deleted_ids):
        raise ValueError("所选页面已不存在或已删除，不能添加 HTML 原型。")
    if not getattr(batch, "entries", None) or any(entry.kind != "html" for entry in batch.entries):
        raise ValueError("仅支持上传已识别的 HTML 原型或原生 HTML 工程压缩包。")
    try:
        original = _read_material_bytes(root)
    except FileNotFoundError:
        original = None
    manifest = _RequirementMaterials.model_validate_json(original) if original is not None else None
    if manifest is not None and manifest.thread_id != thread_id:
        raise ValueError("材料清单不属于当前规划线程，不能追加 HTML 原型。")

    documents = list(manifest.documents) if manifest else []
    existing_doc_ids = {doc.material_id for doc in documents}
    new_records: list[RequirementDocumentRecord] = []
    for entry in batch.entries:
        result = entry.recognition
        if result is None or (result.material_id, result.name, result.kind) != (
            entry.material_id, entry.name, entry.kind,
        ):
            raise ValueError("HTML 原型缺少匹配的原识别结果，不能保存。")
        if entry.material_id in existing_doc_ids:
            continue
        new_records.append(RequirementDocumentRecord(
            materialId=entry.material_id, name=entry.name, kind=entry.kind,
            relativePath=entry.relative_path, mediaType=entry.media_type,
            sha256=hashlib.sha256(entry.raw).hexdigest(), size=len(entry.raw),
            observations=result.observations, visualNotes=result.visual_notes,
            issues=result.issues, sourceLocations=result.source_locations,
        ))
        existing_doc_ids.add(entry.material_id)
    if len(documents) + len(new_records) > MAX_REQUIREMENT_DOCUMENTS:
        raise ValueError("工作区需求文档与 HTML 原型数量已达上限，不能再添加。")

    primary_entry = _pick_primary_html_entry(list(batch.entries))
    binding = RequirementMaterialBinding(
        pageId=page_id, mode="materials", materialIds=[primary_entry.material_id], primaryMaterialId=None,
    )
    bindings = [item for item in manifest.page_bindings if item.pageId != page_id] if manifest else []
    updated = _RequirementMaterials(
        thread_id=thread_id,
        images=list(manifest.images) if manifest else [],
        documents=[*documents, *new_records],
        page_bindings=[*bindings, binding],
    )
    if len(updated.model_dump_json(by_alias=True).encode("utf-8")) > _MAX_MANIFEST_BYTES:
        raise ValueError("材料识别结果过多，无法添加 HTML 原型。")

    metadata = root / WORKSPACE_ARTIFACT_DIR
    written_paths: set[str] = set()
    for item in [*batch.entries, *batch.resources]:
        if item.relative_path in written_paths:
            raise ValueError("材料条目使用了重复保存路径。")
        written_paths.add(item.relative_path)
        target = _material_target(metadata, item.relative_path)
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file():
                raise ValueError("材料保存路径冲突或不安全，无法保存 HTML 原型。")
            if hashlib.sha256(target.read_bytes()).hexdigest() != hashlib.sha256(item.raw).hexdigest():
                raise ValueError("材料保存路径已存在不同内容的文件，无法覆盖。")
            continue
        _write_material_bytes(metadata, item.relative_path, item.raw)

    runtime = metadata / MATERIALS_RELATIVE_PATH.parent
    runtime.mkdir(mode=0o700, exist_ok=True)
    _material_directories(root)
    _replace_manifest(root, original, updated)
    return RequirementMaterialReferences(references=_project_references(updated), pageBindings=_project_bindings(updated))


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
        known = ({image.material_id for image in manifest.images} if binding.mode == "images" else
                 {document.material_id for document in manifest.documents if document.kind == "html"})
        if any(material_id not in known for material_id in binding.materialIds):
            raise ValueError("所选图片或 HTML 原型已不可用，请重新读取材料后再选择。")
        remaining = [item for item in manifest.page_bindings if item.pageId != binding.pageId]
        updated = remaining + [binding]
        if [item.model_dump() for item in updated] != [item.model_dump() for item in manifest.page_bindings]:
            manifest.page_bindings = updated
            _replace_manifest(Path(workspace), original, manifest)
    return RequirementMaterialReferences(
        references=_project_references(manifest), pageBindings=_project_bindings(manifest),
    )


def list_unbound_reference_matching_inputs(
    workspace: str | Path, thread_id: str, pages: list[dict], deleted_ids: set[str],
) -> tuple[list[dict], list[RequirementImageRecord], list[RequirementDocumentRecord]]:
    """返回当前线程下尚未有绑定的有效页面、已识别截图及 HTML 原型；无候选时返回空集合。"""
    loaded = _read_manifest(workspace, thread_id)
    if loaded is None:
        return [], [], []
    manifest, _ = loaded
    html_documents = [doc for doc in manifest.documents if doc.kind == "html"]
    if not manifest.images and not html_documents:
        return [], [], []
    targets = _reference_pages(pages, deleted_ids)
    bound_ids = {item.pageId for item in manifest.page_bindings}
    unbound = [
        page for page in pages
        if isinstance(page, dict)
        and (page_id := str(page.get("pageId") or page.get("id") or "").strip()) in targets
        and page_id not in bound_ids
    ]
    return unbound, list(manifest.images), html_documents


def save_default_reference_bindings(
    workspace: str | Path, thread_id: str, pages: list[dict], deleted_ids: set[str],
    bindings: list[RequirementMaterialBinding],
) -> list[RequirementMaterialBinding]:
    """仅向尚无任何绑定的有效页面追加默认参考绑定（截图或 HTML 原型），绝不覆盖用户既有选择或显式停用。"""
    if not bindings:
        return []
    loaded = _read_manifest(workspace, thread_id)
    if loaded is None:
        return []
    manifest, original = loaded
    targets = _reference_pages(pages, deleted_ids)
    known_images = {image.material_id for image in manifest.images}
    known_htmls = {doc.material_id for doc in manifest.documents if doc.kind == "html"}
    existing_ids = {item.pageId for item in manifest.page_bindings}
    accepted: list[RequirementMaterialBinding] = []
    seen_pages: set[str] = set()
    for item in bindings:
        if item.pageId not in targets or item.pageId in existing_ids or item.pageId in seen_pages or not item.materialIds:
            continue
        if item.mode == "images":
            if any(material_id not in known_images for material_id in item.materialIds):
                continue
        elif item.mode == "materials":
            if len(item.materialIds) != 1 or item.primaryMaterialId is not None or item.materialIds[0] not in known_htmls:
                continue
        else:
            continue
        seen_pages.add(item.pageId)
        accepted.append(item)
    if not accepted:
        return []
    manifest.page_bindings = [*manifest.page_bindings, *accepted]
    _replace_manifest(Path(workspace), original, manifest)
    return accepted

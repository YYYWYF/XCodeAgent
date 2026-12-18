"""在应用创建事务中复核并保存文档、HTML 原型及其静态资源。"""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath

from app.services.requirement_document_parser import (
    MaterialFileRequest, ParsedMaterialBatch, parse_requirement_file,
)
from app.services.requirement_materials import MAX_REQUIREMENT_DOCUMENTS, RequirementDocumentRecord


def prepare_requirement_files(requests: list[MaterialFileRequest]) -> list[ParsedMaterialBatch]:
    """重新安全解析原文件并匹配原识别结果，在外部注册前拒绝不完整或错误绑定。"""
    batches: list[ParsedMaterialBatch] = []
    for request in requests:
        value = MaterialFileRequest.model_validate(request)
        batch = parse_requirement_file(value)
        if not value.entries:
            raise ValueError("创建应用必须提供完整的材料识别结果，请先识别或移除材料。")
        by_id = {result.material_id: result for result in value.entries}
        if len(by_id) != len(value.entries):
            raise ValueError("材料识别结果包含重复条目，请重新识别。")
        if set(by_id) != {entry.material_id for entry in batch.entries}:
            raise ValueError("材料识别结果存在缺失、多余或与原文件不匹配的条目，请重新识别。")
        for entry in batch.entries:
            result = by_id[entry.material_id]
            # 身份和虚拟名称均来自本次原字节重解析，不能仅凭前端顺序或摘要决定归属。
            if result.name != entry.name or result.kind != entry.kind:
                raise ValueError("材料识别结果的名称或类型与原文件不匹配，请重新识别。")
            entry.recognition = result
        batches.append(batch)
    batch_ids = [batch.batch_id for batch in batches]
    if len(set(batch_ids)) != len(batch_ids):
        raise ValueError("同一材料文件不能重复添加，请移除重复项。")
    entries = [entry for batch in batches for entry in batch.entries]
    material_ids = [entry.material_id for entry in entries]
    if len(set(material_ids)) != len(material_ids):
        raise ValueError("材料条目存在重复身份，请移除重复文件。")
    if len(entries) > MAX_REQUIREMENT_DOCUMENTS:
        raise ValueError("本次创建的可识别文档和 HTML 条目过多，请分批整理需求。")
    return batches


def _material_target(prepared_metadata: Path, relative_path: str) -> Path:
    """把解析器生成的 POSIX 虚拟路径转换为受控工作区路径。"""
    virtual = PurePosixPath(relative_path)
    if (
        virtual.is_absolute() or not virtual.parts
        or virtual.parts[:2] != ("inputs", "materials")
        or any(part in {"", ".", ".."} or "\\" in part or ":" in part for part in virtual.parts)
    ):
        raise ValueError("材料保存路径无效。")
    target = prepared_metadata.joinpath(*virtual.parts)
    try:
        target.resolve().relative_to(prepared_metadata.resolve())
    except (OSError, ValueError):
        raise ValueError("材料保存路径超出工作区。") from None
    return target


def _write_material_bytes(prepared_metadata: Path, relative_path: str, raw: bytes) -> None:
    """只创建不存在的普通文件，绝不覆盖条目或跟随目录外链接。"""
    target = _material_target(prepared_metadata, relative_path)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with target.open("xb") as stream:
            stream.write(raw)
    except (FileExistsError, OSError):
        raise ValueError("材料保存路径冲突或不可写，请重新创建应用。") from None


def write_requirement_files(
    prepared_metadata: Path, batches: list[ParsedMaterialBatch],
) -> list[RequirementDocumentRecord]:
    """先复核已绑定的识别结果，再保存原文件、资源及完整材料记录。"""
    records: list[RequirementDocumentRecord] = []
    for batch in batches:
        for entry in batch.entries:
            result = entry.recognition
            if result is None or (result.material_id, result.name, result.kind) != (
                entry.material_id, entry.name, entry.kind,
            ):
                raise ValueError("材料缺少匹配的原识别结果，不能保存。")
            records.append(RequirementDocumentRecord(
                materialId=entry.material_id, name=entry.name, kind=entry.kind,
                relativePath=entry.relative_path, mediaType=entry.media_type,
                sha256=hashlib.sha256(entry.raw).hexdigest(), size=len(entry.raw),
                observations=result.observations, visualNotes=result.visual_notes,
                issues=result.issues, sourceLocations=result.source_locations,
            ))
    # 在任何原字节落盘前完成所有结果校验，避免缺失结果留下部分材料文件。
    written_paths: set[str] = set()
    for batch in batches:
        for item in [*batch.entries, *batch.resources]:
            if item.relative_path in written_paths:
                raise ValueError("材料条目使用了重复保存路径。")
            _write_material_bytes(prepared_metadata, item.relative_path, item.raw)
            written_paths.add(item.relative_path)
    return records

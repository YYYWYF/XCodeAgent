"""在应用创建事务中复核并保存文档、HTML 原型及其静态资源。"""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath

from app.services.requirement_document_parser import (
    MaterialFileRequest, ParsedMaterialBatch, parse_requirement_file,
)
from app.services.requirement_materials import MAX_REQUIREMENT_DOCUMENTS, RequirementDocumentRecord


def prepare_requirement_files(requests: list[MaterialFileRequest]) -> list[ParsedMaterialBatch]:
    """在注册外部资源前完整解析所有文件，拒绝重复批次和过量条目。"""
    batches = [parse_requirement_file(request) for request in requests]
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
    """保存全部可识别条目和资源，并返回进入当前清单的文档元数据。"""
    records: list[RequirementDocumentRecord] = []
    written_paths: set[str] = set()
    for batch in batches:
        for item in [*batch.entries, *batch.resources]:
            if item.relative_path in written_paths:
                raise ValueError("材料条目使用了重复保存路径。")
            _write_material_bytes(prepared_metadata, item.relative_path, item.raw)
            written_paths.add(item.relative_path)
        for entry in batch.entries:
            records.append(RequirementDocumentRecord(
                materialId=entry.material_id, name=entry.name, kind=entry.kind,
                relativePath=entry.relative_path, mediaType=entry.media_type,
                sha256=hashlib.sha256(entry.raw).hexdigest(), size=len(entry.raw),
            ))
    return records

"""旧版接口映射的文件定位和无损转换。浏览工作台时只读，不改变确认记录。"""

from collections.abc import Mapping
import json
import logging
from pathlib import Path
import re
from typing import Any

from app.domain.api_design import API_DESIGN_SCHEMA_VERSION


def legacy_name(contract: str, endpoint: str) -> str | None:
    """复现旧命名规则。不能把当前版摘要文件当作可清理的旧文件。"""
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", f"{contract}--{endpoint}").strip("-_") or "unknown"
    name = f"endpoint--{stem}.json"
    if len(name) > 255 or re.fullmatch(r"[a-fA-F0-9]{64}", stem):
        return None
    return name


def check_mapping_path(path: Path) -> None:
    """工作区根已经解析，映射目录内部禁止符号链接、失效链接和 Windows 目录联接。"""
    for item in (path, *path.parents[:3]):
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise ValueError("API 映射路径不能是符号链接或目录联接。")
    if path.resolve() != path:
        raise ValueError("API 映射路径无效。")


def mapping_read_path(current: Path, contract: str, endpoint: str) -> Path:
    """仅在规范文件确实不存在时尝试旧路径，读取错误或残缺的新版不能被旧版遮盖。"""
    check_mapping_path(current)
    try:
        current.lstat()
    except FileNotFoundError:
        name = legacy_name(contract, endpoint)
        if name:
            previous = current.with_name(name)
            check_mapping_path(previous)
            if previous.is_file():
                return previous
    return current


def comparable_design(design: Mapping[str, Any]) -> Mapping[str, Any]:
    """旧静态直连字段的缺值报错已由静态数据结构及路径校验保证，保留其他缺值策略供复核。"""
    binding = design.get("sourceBinding")
    mappings = design.get("fieldMappings")
    if (not isinstance(binding, Mapping) or binding.get("sourceType") != "static"
            or not isinstance(mappings, (list, tuple)) or not design.get("staticData")):
        return design
    converted = []
    for item in mappings:
        sources = item.get("sourceFields") if isinstance(item, Mapping) else None
        if (isinstance(sources, (list, tuple)) and len(sources) == 1 and isinstance(sources[0], Mapping)
                and sources[0].get("sourceType") == "static" and item.get("mappingType") == "source_mapping"
                and item.get("processingType") == "direct" and item.get("missingBehavior") == "error"
                and "defaultValue" not in item):
            item = {key: value for key, value in item.items() if key != "missingBehavior"}
        converted.append(item)
    return {**design, "fieldMappings": converted}


def legacy_payload(raw: object, contract: str, endpoint: str) -> Mapping[str, Any]:
    """不能通过旧文件名反推标识，分组、接口、版本及正式确认状态都必须来自文件正文。"""
    if (not isinstance(raw, dict) or raw.get("apiContractId") != contract or raw.get("endpointId") != endpoint
            or raw.get("schemaVersion") != API_DESIGN_SCHEMA_VERSION or raw.get("artifactType") != "endpoint-field-mapping"
            or raw.get("confirmationStatus") != "confirmed" or raw.get("status") != "confirmed"):
        raise ValueError("旧 API 映射身份或确认记录不符。")
    return comparable_design(raw)


def previous_mapping(current: Path, contract: str, endpoint: str) -> tuple[Path, bytes] | None:
    """正式写入前记录同一身份的旧文件原文，避免清理碰撞文件或后来的修改。"""
    name = legacy_name(contract, endpoint)
    if not name:
        return None
    previous = current.with_name(name)
    try:
        check_mapping_path(previous)
        if not previous.is_file():
            return None
        original = previous.read_bytes()
        legacy_payload(json.loads(original), contract, endpoint)
        return previous, original
    except (OSError, ValueError):
        return None


def retire_mapping(previous: tuple[Path, bytes], current: Path, published: bytes) -> None:
    """只有新版回读完全一致且旧文件未被改写时才清理。文件占用时保留旧副本。"""
    path, original = previous
    try:
        check_mapping_path(current)
        check_mapping_path(path)
        if current.read_bytes() == published and path.read_bytes() == original:
            path.unlink()
    except (OSError, ValueError):
        logging.getLogger("uvicorn.error").warning("旧 API 映射暂未清理，保留原文件。", exc_info=True)

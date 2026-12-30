"""Endpoint API 设计正式产物的当前版读写服务。"""

from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.domain.api_design import API_DESIGN_SCHEMA_VERSION, EndpointApiDesign
from app.services.artifact_invalidation import canonical_sha256
from app.services.api_design_mapping_rules import endpoint_change_reason
from app.workspace.legacy_endpoint_designs import (
    check_mapping_path, legacy_payload, mapping_read_path, previous_mapping, retire_mapping,
)


def endpoint_design_stem(api_contract_id: str, endpoint_id: str) -> str:
    """用完整复合身份生成固定长度的安全文件名，避免中文和大小写碰撞。"""

    # 与 Electron 的 JSON.stringify 数组保持相同 UTF-8 字节，保留两个标识的边界。
    identity = json.dumps([api_contract_id, endpoint_id], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"endpoint--{digest}"


def endpoint_design_path(
    workspace_root: str | Path,
    api_contract_id: str,
    endpoint_id: str,
) -> Path:
    """返回当前 Endpoint 设计 JSON 的规范路径。"""

    directory = Path(workspace_root).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR / "plans" / "endpoints"
    stem = endpoint_design_stem(api_contract_id, endpoint_id)
    return directory / f"{stem}.json"


def technical_plan_path(workspace_root: str | Path) -> Path:
    """返回当前工作区 TechnicalPlan JSON 的规范路径。"""

    return Path(workspace_root).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR / "plans" / "technical-plan.json"


def technical_plan_sha256(workspace_root: str | Path) -> str:
    """计算当前 TechnicalPlan 文件哈希，作为 API 设计直接上游指纹。"""

    path = technical_plan_path(workspace_root)
    if not path.is_file():
        raise ValueError("缺少已确认的 technical-plan.json。")
    return canonical_sha256(path)


def endpoint_upstream_content(workspace_root: str | Path, api_contract_id: str, endpoint_id: str) -> dict[str, Any]:
    """取出某个 Endpoint 真正依赖的上游内容，用于内容级失效判断。

    为什么不能只看整份 TechnicalPlan 的哈希：计划阶段每一轮都会让模型整份重新生成，
    即使后端契约一字未变，措辞和字段顺序也会变，文件哈希必然不同。按哈希判断会让
    所有既有字段映射在每一轮迭代里全部作废，用户必须把已确认的映射重新配一遍。

    真正决定映射是否仍然成立的是这个 Endpoint 的**契约语义**：
    - 该 Endpoint 自身的定义（方法、路径、参数、请求 / 响应 schema 引用）；
    - 所属分组的配置（base_path、authentication、entity_ids、分组名）；
    - 分组内被它引用的类型定义（schemas）；
    - 它绑定的实体定义（字段一列一列比对，字段变了映射就必须重配）。
    """

    path = technical_plan_path(workspace_root)
    if not path.is_file():
        raise ValueError("缺少已确认的 technical-plan.json。")
    from app.workspace.plan_documents import load_project_plan_json

    plan = load_project_plan_json(path, hydrate_detail_designs=True)
    contracts = [item for item in plan.get("api_contracts") or [] if isinstance(item, dict)]
    contract = next((item for item in contracts if item.get("id") == api_contract_id), None)
    if contract is None:
        return {}
    endpoint = next(
        (item for item in contract.get("endpoints") or []
         if isinstance(item, dict) and item.get("id") == endpoint_id),
        None,
    )
    if endpoint is None:
        return {}
    schemas = contract.get("schemas") if isinstance(contract.get("schemas"), dict) else {}
    referenced = _referenced_schema_names(endpoint, schemas)
    entities = [
        entity for entity in plan.get("entities") or []
        if isinstance(entity, dict) and str(entity.get("id") or "") in {
            str(item) for item in contract.get("entity_ids") or []
        }
    ]
    return {
        "contract": {
            key: contract.get(key)
            for key in ("id", "name", "base_path", "authentication", "entity_ids")
        },
        "endpoint": endpoint,
        "schemas": {name: schemas.get(name) for name in referenced},
        "entities": entities,
    }


def endpoint_upstream_sha256(workspace_root: str | Path, api_contract_id: str, endpoint_id: str) -> str:
    """计算 Endpoint 依赖内容的规范哈希；读取失败返回空串（视为无法判断）。"""

    try:
        content = endpoint_upstream_content(workspace_root, api_contract_id, endpoint_id)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        return ""
    if not content:
        return ""
    return hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _referenced_schema_names(endpoint: dict[str, Any], schemas: dict[str, Any]) -> list[str]:
    """收集该 Endpoint 通过请求 / 响应引用可达的类型名（含嵌套引用）。"""

    found: list[str] = []
    pending = [
        str(endpoint.get(key) or "").split("/")[-1]
        for key in ("request_schema_ref", "response_schema_ref")
        if endpoint.get(key)
    ]
    while pending:
        name = pending.pop()
        if not name or name in found or name not in schemas:
            continue
        found.append(name)
        for ref in re.findall(r'"\$ref"\s*:\s*"([^"]+)"', json.dumps(schemas[name], ensure_ascii=False)):
            pending.append(ref.split("/")[-1])
    return sorted(found)


def write_endpoint_design(
    workspace_root: str | Path,
    design: EndpointApiDesign,
    *,
    upgrading: bytes | None = None,
) -> dict[str, str]:
    """原子写入当前版 API 设计 JSON，并返回产物路径与哈希。"""

    json_path = endpoint_design_path(
        workspace_root,
        design.api_contract_id,
        design.endpoint_id,
    )
    from app.workspace.technical_plan_documents import LOCK

    payload = design.model_dump(mode="json", by_alias=True, exclude_none=True)
    json_content = f"{json.dumps(payload, ensure_ascii=False, indent=2)}\n"
    with LOCK:
        check_mapping_path(json_path)
        previous = previous_mapping(json_path, design.api_contract_id, design.endpoint_id)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        if upgrading is None:
            _write_text_atomically(json_path, json_content)
        else:
            if not previous or previous[1] != upgrading:
                raise ValueError("原接口映射已变化，暂不升级。")
            # 自动升级不能覆盖另一进程刚保存的新版。Windows 的 rename 不覆盖，POSIX 用独占硬链接发布。
            temporary = _prepare_text_file(json_path, json_content)
            try:
                if os.name == "nt":
                    temporary.rename(json_path)
                else:
                    json_path.hardlink_to(temporary)
            finally:
                temporary.unlink(missing_ok=True)
        if previous:
            retire_mapping(previous, json_path, json_content.encode("utf-8"))
    return {
        "json_path": str(json_path),
        "sha256": hashlib.sha256(json_content.encode("utf-8")).hexdigest(),
    }


def read_endpoint_design(
    workspace_root: str | Path,
    api_contract_id: str,
    endpoint_id: str,
    *,
    require_current: bool = True,
) -> dict[str, Any] | None:
    """读取并严格校验当前版 API 设计 JSON 及字段映射结构。"""

    json_path = endpoint_design_path(
        workspace_root,
        api_contract_id,
        endpoint_id,
    )
    try:
        source = mapping_read_path(json_path, api_contract_id, endpoint_id)
        if not source.is_file():
            return None
        raw = json.loads(source.read_text(encoding="utf-8"))
        if source != json_path:
            raw = legacy_payload(raw, api_contract_id, endpoint_id)
        design = EndpointApiDesign.model_validate(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return None
    if (
        design.api_contract_id != api_contract_id
        or design.endpoint_id != endpoint_id
        or design.schema_version != API_DESIGN_SCHEMA_VERSION
    ):
        return None
    payload = design.model_dump(mode="json", by_alias=True, exclude_none=True)
    if require_current and _upstream_change_reason(workspace_root, payload):
        return None
    return payload


def _upstream_change_reason(workspace_root: str | Path, design: dict[str, Any]) -> str:
    """整体指纹仅用于快速匹配，变化后只复核当前接口和它引用的列。"""
    expected = design["basedOn"][0]["sha256"]
    try:
        if expected == technical_plan_sha256(workspace_root):
            return ""
    except ValueError:
        return "无法读取当前技术规划，请先检查技术规划。"
    current = endpoint_upstream_content(workspace_root, design["apiContractId"], design["endpointId"])
    if not current:
        return "技术规划中已找不到该接口，请检查接口绑定。"
    reason = endpoint_change_reason(design["endpointContract"], current["endpoint"])
    if reason:
        return reason
    # 绑定的数据源快照也要能对上当前实体字段，否则映射指向的列可能已经不存在。
    entities = {str(item.get("id") or ""): item for item in current.get("entities") or []}
    for snapshot in design.get("sourceSnapshots") or []:
        if not isinstance(snapshot, dict) or snapshot.get("sourceType") != "database":
            continue
        details = snapshot.get("details") if isinstance(snapshot.get("details"), dict) else {}
        table = str(details.get("table") or "")
        entity = next(
            (
                item for item in entities.values()
                if str(item.get("table_name") or "") == table or str(item.get("id") or "") == table
            ),
            None,
        )
        if entity is None:
            continue
        expected_fields = {
            str(field.get("name") or "")
            for field in entity.get("fields") or []
            if isinstance(field, dict) and str(field.get("name") or "").strip()
        }
        used_fields = {
            str(column.get("name") or column.get("column_name") or "")
            for column in details.get("columns") or []
            if isinstance(column, dict)
        }
        missing = sorted(used_fields - expected_fields)
        if missing:
            return f"表 {table} 中找不到引用字段 {'、'.join(missing)}，请重新配置映射。"
    return ""


def endpoint_design_status(
    workspace_root: str | Path,
    api_contract_id: str,
    endpoint_id: str,
) -> dict[str, Any]:
    """返回工作台使用的待设计、已设计或需重新设计状态。"""

    json_path = endpoint_design_path(
        workspace_root,
        api_contract_id,
        endpoint_id,
    )
    try:
        source = mapping_read_path(json_path, api_contract_id, endpoint_id)
        if not source.is_file():
            return {"status": "pending", "designed": False, "reason": "缺少当前版 API 设计产物。"}
        raw = json.loads(source.read_text(encoding="utf-8"))
        if raw.get("schemaVersion") != API_DESIGN_SCHEMA_VERSION:
            return {"status": "stale", "designed": False, "reason": "API 设计需重新配置。"}
    except (OSError, ValueError, AttributeError):
        return {"status": "stale", "designed": False, "reason": "API 设计产物无法读取。"}
    design = read_endpoint_design(workspace_root, api_contract_id, endpoint_id, require_current=False)
    reason = _upstream_change_reason(workspace_root, design) if design else "字段映射格式无效，请重新配置。"
    if not reason:
        return {"status": "confirmed", "designed": True, "reason": ""}
    return {
        "status": "stale",
        "designed": False,
        "reason": reason,
    }


def _prepare_text_file(path: Path, content: str) -> Path:
    """在目标目录中写入唯一 UTF-8 临时文件但不发布目标路径。"""

    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(content.encode("utf-8"))
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _publish_temporary_file(temporary: Path, path: Path) -> None:
    """将已准备完成的临时文件原子替换到正式路径。"""

    temporary.replace(path)


def _write_text_atomically(path: Path, content: str) -> None:
    """写入并原子替换单个 UTF-8 文本文件，供独立调用方复用。"""

    temporary = _prepare_text_file(path, content)
    try:
        _publish_temporary_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

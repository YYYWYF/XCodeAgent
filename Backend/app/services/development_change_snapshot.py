"""冻结开发阶段相对本迭代起始基线的变更类型，供入口、禁用与重做判定。

计划审阅标识只描述用户当时看到的比较结果，不能作为开发资格事实。
确认最终 TechnicalPlan 时独立比较跨迭代冻结的基线，忽略 added/modified/unchanged
展示标记；页面同时考虑产品定义和依赖接口的变化。开发完成记录与快照仍分开保存。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.product_plan_carryover import read_product_plan_carryover
from app.services.repository_branch import read_workspace_branch_name
from app.services.technical_plan_carryover import (
    drop_generated_fields, read_technical_plan_carryover,
)
from app.services.development_plan_comparison import (
    endpoint_content, page_dependencies, plan_content, target_digests, apply_completed_plans,
)

logger = logging.getLogger("uvicorn.error")

CHANGE_SNAPSHOT_RELATIVE_PATH = WORKSPACE_ARTIFACT_DIR / "development-change-snapshot.json"

_SCHEMA_VERSION = 1

# 与 `technical_plan_merger` 一致的展示标记字段名。
CHANGE_STATUS_FIELD = "_change_status"


def change_snapshot_path(workspace: str | Path) -> Path:
    """返回工作区本轮变更快照的文件路径。"""

    return Path(workspace).expanduser().resolve() / CHANGE_SNAPSHOT_RELATIVE_PATH


def read_change_snapshot(workspace: str | Path) -> dict[str, Any] | None:
    """读取本轮变更快照；缺失或损坏返回 None（调用方按"无变更信息"处理）。"""

    try:
        payload = json.loads(change_snapshot_path(workspace).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if not isinstance(payload.get("pages"), dict) and not isinstance(payload.get("endpoints"), dict):
        return None
    return payload


def _status(record: Any) -> str:
    """读取单个产物记录上的变更类型，未知一律按未变更处理。"""

    value = str((record or {}).get(CHANGE_STATUS_FIELD) or "").strip() if isinstance(record, dict) else ""
    return value if value in {"added", "modified", "unchanged", "deleted"} else "unchanged"


def _records(value: Any, field: str, key: str) -> dict[str, dict[str, Any]]:
    """校验当前规划目录的稳定身份，拒绝坏数据造成目标静默退出快照。"""

    records = value.get(field, []) if isinstance(value, dict) else []
    if not isinstance(records, list):
        raise ValueError(f"开发变更比较要求 {field} 为数组。")
    result: dict[str, dict[str, Any]] = {}
    for record in records:
        identity = record.get(key) if isinstance(record, dict) else None
        if not isinstance(identity, str) or not identity.strip() or identity in result:
            raise ValueError(f"开发变更比较要求 {field} 具有唯一的 {key}。")
        result[identity] = record
    return result


def _changed(current: dict[str, Any] | None, previous: dict[str, Any] | None) -> str:
    """按最终业务内容计算增删改，只有 deleted 是正式删除事实而非审阅标记。"""

    if current is None or _status(current) == "deleted":
        return "deleted"
    if previous is None or _status(previous) == "deleted":
        return "added"
    return "unchanged" if plan_content(current) == plan_content(previous) else "modified"


def _endpoint_status(
    contract: dict[str, Any], endpoint: dict[str, Any], previous: dict[str, Any] | None,
    old_endpoint: dict[str, Any] | None,
) -> str:
    """按接口外壳、正文和依赖类型比较开发状态，忽略全部非删除审阅标识。"""

    if _status(contract) == "deleted" or _status(endpoint) == "deleted":
        return "deleted"
    if previous is None or old_endpoint is None or _status(old_endpoint) == "deleted":
        return "added"
    return "unchanged" if endpoint_content(contract, endpoint) == endpoint_content(previous, old_endpoint) else "modified"


def _has_development_evidence(
    workspace: str | Path,
    technical_plan: dict[str, Any],
    target_type: str,
    target_id: str,
    contract_id: str | None = None,
) -> bool:
    """首轮删除只有存在真实开发证据时才保留清理，避免重放纯规划增删。"""
    from app.services.application_lifecycle import load_application_lifecycle

    root = Path(workspace).expanduser().resolve()
    try:
        lifecycle = load_application_lifecycle(root)
    except (OSError, ValueError):
        # 证据不可读时保守保留清理入口，不能把可能已存在的代码静默遗弃。
        return True
    if lifecycle is not None:
        artifacts = lifecycle.development_artifacts
        progress = (
            artifacts.entities.get(target_id) if target_type == "entity"
            else artifacts.pages.get(target_id) if target_type == "page"
            else (artifacts.endpoints.get(contract_id or "") or {}).get(target_id)
        )
        if progress is not None and progress.initial_development_status in {"completed", "in_progress"}:
            return True
        if any(
            execution.development_target is not None
            and execution.development_target.type == target_type
            and (
                execution.development_target.page_id == target_id
                or execution.development_target.entity_id == target_id
                or execution.development_target.endpoint_id == target_id
            )
            for execution in lifecycle.active_executions.values()
        ):
            return True
    if target_type == "entity":
        return any(
            isinstance(detail, dict) and detail.get("entity_id") == target_id
            and detail.get("status") == "confirmed"
            for detail in technical_plan.get("entity_detail_plans") or []
        )
    try:
        if target_type == "page":
            from app.services.page_deletion import preview_page_deletion

            preview = preview_page_deletion(root, target_id)
            if preview.directories or preview.route_entries or preview.referenced_by:
                return True
        else:
            from app.services.endpoint_deletion import preview_endpoint_deletion

            preview = preview_endpoint_deletion(root, contract_id or "", target_id)
            if preview.removable:
                return True
        from app.services.page_development_files import page_build_record

        record = page_build_record(root, target_id, contract_id if target_type == "endpoint" else None)
        progress = (record[0].get("progress") or {}) if record else {}
        return bool(progress.get("build_results")) or any(
            task.get("status") in {"running", "completed", "failed", "already_satisfied"}
            for task in progress.get("tasks") or []
        )
    except (OSError, ValueError):
        return True


def build_development_change_snapshot(
    workspace: str | Path, *, technical_plan: dict[str, Any], product_plan: dict[str, Any],
) -> dict[str, Any]:
    """按冻结的上迭代基线独立计算完整开发快照，不消费计划审阅 diff。"""

    baseline = drop_generated_fields(read_technical_plan_carryover(workspace) or {})
    current = drop_generated_fields(technical_plan)
    base_entities = _records(baseline, "entities", "id")
    entities = {}
    for key, record in _records(current, "entities", "id").items():
        previous = base_entities.get(key)
        if (_status(record) == "deleted" and previous is None
                and not _has_development_evidence(workspace, current, "entity", key)):
            continue
        entities[key] = _changed(record, previous)
    for key in base_entities:
        entities.setdefault(key, "deleted")
    endpoints: dict[str, dict[str, str]] = {}
    base_contracts = _records(baseline, "api_contracts", "id")
    for key, contract in _records(current, "api_contracts", "id").items():
        previous = base_contracts.get(key)
        old_endpoints = _records(previous or {}, "endpoints", "id")
        current_endpoints = {}
        for endpoint_id, endpoint in _records(contract, "endpoints", "id").items():
            if ((_status(contract) == "deleted" or _status(endpoint) == "deleted")
                    and (previous is None or endpoint_id not in old_endpoints)
                    and not _has_development_evidence(workspace, current, "endpoint", endpoint_id, key)):
                continue
            current_endpoints[endpoint_id] = _endpoint_status(
                contract, endpoint, previous, old_endpoints.get(endpoint_id),
            )
        if current_endpoints or previous is not None or _status(contract) != "deleted":
            endpoints[key] = current_endpoints
        for endpoint_id in old_endpoints:
            endpoints[key].setdefault(endpoint_id, "deleted")
    for key, contract in base_contracts.items():
        if key not in endpoints:
            endpoints[key] = {endpoint_id: "deleted" for endpoint_id in _records(contract, "endpoints", "id")}
    technical_pages = _records(current, "pages", "pageId")
    base_pages = _records(baseline, "pages", "pageId")
    carried = read_product_plan_carryover(workspace)
    pages: dict[str, str] = {}
    for key, page in _records(product_plan, "pages", "pageId").items():
        old_product = (carried.get(key) or {}).get("development_page")
        previous = base_pages.get(key)
        deleting = _status(page) == "deleted" or _status(technical_pages.get(key)) == "deleted"
        if (deleting and old_product is None and previous is None
                and not _has_development_evidence(workspace, current, "page", key)):
            continue
        status = _changed(page, old_product)
        if _status(technical_pages.get(key)) == "deleted":
            status = "deleted"
        elif status == "unchanged" and _changed(technical_pages.get(key), previous) != "unchanged":
            status = "modified"
        # 产品与技术引用未变，但依赖接口的响应、参数或删除发生变化时页面仍须重做。
        references = (technical_pages.get(key) or previous or {}).get("references") or {}
        dependencies = page_dependencies(references)
        if status == "unchanged" and any(
            endpoint_id in dependencies and change != "unchanged"
            for changes in endpoints.values() for endpoint_id, change in changes.items()
        ):
            status = "modified"
        pages[key] = status
    for key in set(carried) | set(base_pages):
        pages.setdefault(key, "deleted")
    return {"pages": pages, "entities": entities, "endpoints": endpoints}


def write_change_snapshot(
    workspace: str | Path, *, technical_plan: dict[str, Any], product_plan: dict[str, Any],
    change_id: str | None = None,
) -> dict[str, Any]:
    """冻结本次正式确认的开发变更事实，并用 changeId 区分相同内容的新修订。"""

    root = Path(workspace).expanduser().resolve()
    from app.services.application_lifecycle import _application_lifecycle_lock, application_lifecycle_path

    # 读取上次完成记录和发布新快照期间，不能交错登记另一轮开发完成。
    with _application_lifecycle_lock(application_lifecycle_path(root)):
        changes = build_development_change_snapshot(root, technical_plan=technical_plan, product_plan=product_plan)
        digests = target_digests(technical_plan, product_plan, changes)
        return _publish_snapshot(root, changes, digests, change_id, technical_plan, product_plan)


def _publish_snapshot(root: Path, changes: dict, digests: dict[str, str], change_id: str | None,
                      technical_plan: dict, product_plan: dict) -> dict:
    """在生命周期锁内保留未受影响的完成记录，仍按原子替换发布快照。"""
    from app.services.application_lifecycle import load_application_lifecycle, write_application_lifecycle
    from app.services.development_artifacts import _REDEVELOPED_EXTENSION, redeveloped_target_keys

    previous = read_change_snapshot(root) or {}
    state = load_application_lifecycle(root)
    done = redeveloped_target_keys(state) if state else set()
    payload = {
        "schemaVersion": _SCHEMA_VERSION,
        "sourceBranch": read_workspace_branch_name(root),
        "changeId": change_id or None,
        "targetDigests": digests,
        "writtenAt": datetime.now(UTC).isoformat(),
        **changes,
    }
    path = change_snapshot_path(root)
    if previous.get("sourceBranch") != payload["sourceBranch"]:
        previous = {}
    payload["completedPlans"] = apply_completed_plans(payload, previous, state, done)
    if all(payload[field] == previous.get(field) for field in (
        "changeId", "targetDigests", "pages", "entities", "endpoints",
    )):
        return previous
    # 仅补充展示资料，变更判定、已完成基线和幂等判断仍只使用原来的摘要。
    from app.services.development_change_details import review_inputs
    try:
        prior = previous.get("reviewInputs") or {}
        retained_inputs = {item["digest"]: prior[item["digest"]] for item in payload["completedPlans"].values()
                           if item["digest"] in prior}
        payload["reviewInputs"] = {**retained_inputs, **review_inputs(technical_plan, product_plan, digests)}
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
        logger.warning("开发变更明细无法整理，保留原有开发判定。", exc_info=True)
    # 新快照不能复用只按目标名登记的旧凭据。只保留内容确实相同的目标。
    if state and done:
        retained = sorted(key for key in done if key in digests
                          and digests[key] == previous.get("targetDigests", {}).get(key)
                          and key in payload["completedPlans"])
        if set(retained) != done:
            extensions = dict(state.extensions)
            if retained:
                extensions[_REDEVELOPED_EXTENSION] = retained
            else:
                extensions.pop(_REDEVELOPED_EXTENSION)
            updated = state.model_copy(update={
                "extensions": extensions, "revision": state.revision + 1, "updated_at": datetime.now(UTC),
            })
            write_application_lifecycle(root, updated, expected_revision=state.revision)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".development-change-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        Path(temporary).unlink(missing_ok=True)
        logger.exception("development_change_snapshot_persist_failed")
        raise ValueError("开发变更快照写入失败，未发布开发就绪状态。") from exc
    return payload


def clear_change_snapshot(workspace: str | Path) -> None:
    """删除旧快照；新迭代开始或确认失败时调用，避免下一轮沿用上一轮的结论。"""

    try:
        change_snapshot_path(workspace).unlink(missing_ok=True)
    except OSError:
        logger.exception("development_change_snapshot_clear_failed")

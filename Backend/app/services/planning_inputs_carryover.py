"""跨二次修改与跨迭代交接已确认的规划清单、来源及契约基线。

**为什么需要它**：
1. 开发阶段发起二次修改回到设计阶段（`start_design_revision`）会新建设计修订线程，
   导致 `planning_scope_id` 变化；Step 1 确认时 `scoped_inventory` 因作用域不匹配返回空，
   随后 `save_planning_inputs` 清空 `drafts/plans/planning-inputs.json` 及 `contracts/*`。
2. 提交并推送后发起新迭代（`start_iteration`）会清空 `plans/` 与 `drafts/`，
   上一轮已确认的接口清单、外部 API/数据表/编排来源及契约随之消失。

本模块仅在 `plans/technical-plan.json` 正式确认的同一原子事务（及新迭代清理前）
将已确认的规划输入快照写入 `.devagentstudio/planning-inputs-carryover.json`（不纳入
`_CLEARABLE_FILES`）。新一轮或二次修改进入 Step 1 且未变更技术配置时，校验正式
规划基线后还原业务清单、来源、契约与表方案，接入既有 `inventoryReview` 增量核对。
"""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import logging
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR

logger = logging.getLogger("uvicorn.error")

PLANNING_INPUTS_CARRYOVER_RELATIVE_PATH = WORKSPACE_ARTIFACT_DIR / "planning-inputs-carryover.json"
_SCHEMA_VERSION = 1

# 运行时能力由 application.json 实时投影，临时审阅与缓存状态不写入正式交接基线。
_STRIPPED_KEYS = frozenset({
    "builtin",
    "runiu",
    "frontendOnly",
    "loginEnabled",
    "authorizationEnabled",
    "backendSourceId",
    "inventoryReview",
    "pendingUpdates",
    "verifiedResources",
})


def _path_uses_link(path: Path) -> bool:
    """检查路径分量是否为软链接或 Windows 目录联接，阻止跨工作区读写。"""
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def planning_inputs_carryover_path(workspace: str | Path) -> Path:
    """定位并校验工作区内的规划输入交接文件路径。"""
    root = Path(workspace).expanduser().resolve()
    target = root
    for part in PLANNING_INPUTS_CARRYOVER_RELATIVE_PATH.parts:
        target = target / part
        if _path_uses_link(target):
            raise ValueError("规划输入交接路径不能使用链接。")
    if not target.resolve().is_relative_to(root):
        raise ValueError("规划输入交接路径超出当前工作区。")
    return target


def _clean_carryover_inputs(planning_inputs: dict[str, Any]) -> dict[str, Any]:
    """剥离运行时能力开关与临时审阅态，仅保留可复用的已确认业务规划输入。"""
    from app.services.technical_planning_inputs import ApiItem, Resource

    cleaned = {key: deepcopy(value) for key, value in planning_inputs.items() if key not in _STRIPPED_KEYS}
    raw_items = cleaned.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("已确认规划输入缺少有效接口清单。")
    items = [ApiItem.model_validate(row).model_dump() for row in raw_items]
    raw_sources = cleaned.get("sources")
    if raw_sources is None:
        raw_sources = [None] * len(items)
    if not isinstance(raw_sources, list) or len(raw_sources) != len(items):
        raise ValueError("已确认规划输入的来源数量与接口清单不一致。")
    sources = [Resource.model_validate(ref).model_dump() if ref is not None else None for ref in raw_sources]
    contracts = cleaned.get("contracts")
    if not isinstance(contracts, dict):
        contracts = {}
    result: dict[str, Any] = {
        "pages": cleaned.get("pages") if isinstance(cleaned.get("pages"), list) else [],
        "items": items,
        "sources": sources,
        "contracts": contracts,
    }
    if isinstance(cleaned.get("inventoryBasis"), dict):
        result["inventoryBasis"] = cleaned["inventoryBasis"]
    if isinstance(cleaned.get("tablePlans"), list) and cleaned["tablePlans"]:
        result["tablePlans"] = cleaned["tablePlans"]
    if isinstance(cleaned.get("usage"), str) and cleaned["usage"].strip():
        result["usage"] = cleaned["usage"]
    return result


def serialize_planning_inputs_carryover(
    planning_inputs: dict[str, Any],
    *,
    plan_hash: str,
    source_branch: str = "",
) -> bytes:
    """将已确认的规划输入序列化为 UTF-8 JSON 字节，供正式发布事务原子写入。"""
    if not isinstance(plan_hash, str) or not plan_hash.strip():
        raise ValueError("规划输入交接缺少正式技术规划摘要。")
    payload = {
        "schemaVersion": _SCHEMA_VERSION,
        "sourceBranch": str(source_branch or "").strip(),
        "planHash": plan_hash.strip(),
        "inputs": _clean_carryover_inputs(planning_inputs),
    }
    return (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def update_carryover_plan_hash(
    workspace: str | Path,
    *,
    expected_plan_hash: str,
    new_plan_hash: str,
) -> bytes | None:
    """正式规划无接口变更修订时，同步推进交接文件中的 planHash。"""
    try:
        path = planning_inputs_carryover_path(workspace)
        if not path.is_file():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("schemaVersion") != _SCHEMA_VERSION:
        return None
    if payload.get("planHash") != expected_plan_hash:
        return None
    updated = {**payload, "planHash": new_plan_hash}
    return (json.dumps(updated, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def clear_planning_inputs_carryover(workspace: str | Path) -> None:
    """清理过期的规划输入交接文件，避免未确认轮次污染后续迭代。"""
    try:
        path = planning_inputs_carryover_path(workspace)
        path.unlink(missing_ok=True)
    except (OSError, ValueError):
        logger.exception("planning_inputs_carryover_clear_failed")


def write_planning_inputs_carryover(
    workspace: str | Path,
    *,
    planning_inputs: dict[str, Any] | None,
    plan_hash: str = "",
    source_branch: str = "",
) -> None:
    """原子写入或清理规划输入交接文件。"""
    from app.workspace.prd_documents import _replace

    if planning_inputs is None:
        clear_planning_inputs_carryover(workspace)
        return
    try:
        path = planning_inputs_carryover_path(workspace)
        data = serialize_planning_inputs_carryover(
            planning_inputs,
            plan_hash=plan_hash,
            source_branch=source_branch,
        )
        _replace(path, data)
    except (OSError, ValueError):
        logger.exception("planning_inputs_carryover_persist_failed")


def refresh_planning_inputs_carryover_branch(
    workspace: str | Path,
    *,
    expected_plan_hash: str,
    source_branch: str,
) -> bool:
    """交接文件已与当前正式规划一致时，仅更新来源分支并保留原快照。"""
    from app.workspace.prd_documents import _replace

    try:
        path = planning_inputs_carryover_path(workspace)
        if not path.is_file():
            return False
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(payload, dict)
            or payload.get("schemaVersion") != _SCHEMA_VERSION
            or payload.get("planHash") != expected_plan_hash
            or not isinstance(payload.get("inputs"), dict)
        ):
            return False
        updated = {**payload, "sourceBranch": str(source_branch or "").strip()}
        _replace(path, (json.dumps(updated, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"))
        return True
    except (OSError, ValueError):
        logger.exception("planning_inputs_carryover_refresh_failed")
        return False


def planning_inputs_match_plan(planning_inputs: dict[str, Any], plan: dict[str, Any]) -> bool:
    """校验规划输入中的已确认契约与来源是否与指定正式技术规划的接口集合一致。"""
    if not isinstance(planning_inputs, dict) or not isinstance(plan, dict):
        return False
    items = planning_inputs.get("items")
    sources = planning_inputs.get("sources")
    contracts = planning_inputs.get("contracts")
    if not isinstance(items, list) or not isinstance(sources, list) or not isinstance(contracts, dict):
        return False
    if len(items) != len(sources):
        return False
    source_by_name = {
        str(item.get("name") or ""): source
        for item, source in zip(items, sources, strict=True)
        if isinstance(item, dict) and str(item.get("name") or "")
    }
    active_endpoints = []
    for group in plan.get("api_contracts") or []:
        if not isinstance(group, dict) or group.get("_change_status") == "deleted":
            continue
        for ep in group.get("endpoints") or []:
            if not isinstance(ep, dict) or ep.get("_change_status") == "deleted":
                continue
            active_endpoints.append((group, ep))
    if not active_endpoints:
        return len(items) == 0
    for group, ep in active_endpoints:
        name = str(ep.get("name") or "")
        record = contracts.get(name)
        if not isinstance(record, dict) or not isinstance(source_by_name.get(name), dict):
            return False
        rec_group = record.get("group")
        rec_eps = rec_group.get("endpoints") if isinstance(rec_group, dict) else None
        if not isinstance(rec_eps, list) or len(rec_eps) != 1:
            return False
        rec_ep = rec_eps[0]
        if (
            rec_group.get("id") != group.get("id")
            or rec_ep.get("id") != ep.get("id")
            or rec_ep.get("method") != ep.get("method")
            or rec_ep.get("path") != ep.get("path")
        ):
            return False
    return True


def _verify_formal_baseline(workspace: Path, expected_plan_hash: str) -> bool:
    """确认交接基线对应工作区当前已确认的正式规划（或跨迭代正式规划交接）。"""
    from app.services.technical_plan_carryover import read_technical_plan_carryover

    formal_path = workspace
    for part in (*WORKSPACE_ARTIFACT_DIR.parts, "plans", "technical-plan.json"):
        formal_path = formal_path / part
        if _path_uses_link(formal_path):
            return False
    if formal_path.is_file():
        try:
            raw = formal_path.read_bytes()
            formal = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError):
            return False
        return (
            isinstance(formal, dict)
            and formal.get("confirmation_status") == "confirmed"
            and sha256(raw).hexdigest() == expected_plan_hash
        )
    # 发起新迭代后 plans/ 已被清空，此时依赖已登记的正式技术规划跨迭代基线证明合法性。
    return bool(read_technical_plan_carryover(workspace))


def read_planning_inputs_carryover(
    workspace: str | Path,
    *,
    config: dict[str, Any],
) -> dict[str, Any]:
    """校验并还原已确认的规划输入基线，按当前 application.json 实时对齐能力边界。"""
    from app.services.planning_tables import validated_columns
    from app.services.technical_planning_inputs import ApiItem, Resource
    from app.workspace.planning_input_documents import planning_capabilities

    try:
        resolved_root = Path(workspace).expanduser().resolve()
        path = planning_inputs_carryover_path(resolved_root)
        if not path.is_file():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("schemaVersion") != _SCHEMA_VERSION:
        return {}
    plan_hash = str(payload.get("planHash") or "").strip()
    raw_inputs = payload.get("inputs")
    if not plan_hash or not isinstance(raw_inputs, dict):
        return {}
    if not _verify_formal_baseline(resolved_root, plan_hash):
        return {}

    try:
        items = [ApiItem.model_validate(row).model_dump() for row in raw_inputs.get("items") or []]
        raw_sources = raw_inputs.get("sources")
        if not isinstance(raw_sources, list) or len(raw_sources) != len(items):
            return {}
        sources = [Resource.model_validate(ref).model_dump() if ref is not None else None for ref in raw_sources]
        raw_contracts = raw_inputs.get("contracts")
        if not isinstance(raw_contracts, dict):
            return {}
        contracts: dict[str, Any] = {}
        for name, record in raw_contracts.items():
            if not isinstance(name, str) or not isinstance(record, dict):
                return {}
            markdown = record.get("markdown")
            group = record.get("group")
            endpoints = group.get("endpoints") if isinstance(group, dict) else None
            if (
                not isinstance(markdown, str)
                or not markdown.strip()
                or not isinstance(endpoints, list)
                or len(endpoints) != 1
                or endpoints[0].get("name") != name
            ):
                return {}
            contracts[name] = deepcopy(record)
        table_plans = []
        for design in raw_inputs.get("tablePlans") or []:
            if not isinstance(design, dict):
                return {}
            validated_columns(design)
            table_plans.append(deepcopy(design))
    except (ValueError, KeyError, TypeError):
        return {}

    capabilities = planning_capabilities(config)
    # 纯前端模式下仅保留归属当前绑定接口域的外部 API 来源，其余来源安全清空留待重选。
    if capabilities["frontendOnly"]:
        backend_source_id = capabilities["backendSourceId"]
        aligned_sources = []
        for item, source in zip(items, sources, strict=True):
            if source is not None and (
                source.get("kind") != "external"
                or (backend_source_id and source.get("sourceId") != backend_source_id)
            ):
                aligned_sources.append(None)
                contracts.pop(item["name"], None)
            else:
                aligned_sources.append(source)
        sources = aligned_sources
        table_plans = []

    result: dict[str, Any] = {
        "pages": deepcopy(raw_inputs.get("pages")) if isinstance(raw_inputs.get("pages"), list) else [],
        "items": items,
        "sources": sources,
        "contracts": contracts,
        **capabilities,
    }
    basis = raw_inputs.get("inventoryBasis")
    if isinstance(basis, dict) and isinstance(basis.get("pages"), dict) and isinstance(basis.get("contracts"), dict):
        result["inventoryBasis"] = deepcopy(basis)
    if table_plans:
        result["tablePlans"] = table_plans
    if capabilities["runiu"] and isinstance(raw_inputs.get("usage"), str) and raw_inputs["usage"].strip():
        result["usage"] = raw_inputs["usage"]
    return result

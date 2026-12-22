"""只投影与当前验收有关的正式规划、应用能力和已有检查，绝不传递连接参数。"""

import json
from hashlib import sha256
from pathlib import Path

from app.services.application_config import read_application_config
from app.services.development_artifacts import read_confirmed_technical_plan
from app.services.feature_verification_scope import VerificationScope
from app.services.page_development_files import page_build_record
from app.workspace.endpoint_design_documents import endpoint_design_path, read_endpoint_design


def _pick(value: dict, *names: str) -> dict:
    """按白名单投影业务字段，不展开配置、常量和数据源快照。"""
    return {key: value[key] for key in names if key in value}


def _columns(value: object) -> list[dict]:
    """仅提取字段来源及条件结构，不复制 SQL、连接或取值。"""
    if isinstance(value, list):
        return [column for child in value for column in _columns(child)][:40]
    if not isinstance(value, dict):
        return []
    own = [_pick(value, "column", "operator")] if value.get("column") else []
    return (own + [column for child in value.values() for column in _columns(child)])[:40]


def _mapping(root: Path, contract_id: str, endpoint_id: str) -> dict:
    """使用已有当前版设计校验，仅投影确认成功的映射。"""
    path = endpoint_design_path(root, contract_id, endpoint_id)
    design = read_endpoint_design(root, contract_id, endpoint_id) if path.resolve() == path else None
    if not design or design.get("confirmationStatus") != "confirmed":
        return {"status": "无可用的已确认映射"}
    fields = [{
        **_pick(item["endpointField"], "side", "path"),
        "columns": _columns(item.get("right")),
    } for item in design.get("fieldMappings", [])[:40]]
    return {"fields": fields, "query": _columns(design.get("databaseQuery")),
            "writes": _columns(design.get("databaseWrites"))}


def _build_checks(root: Path, pid: str, build_id: str) -> list[dict]:
    """复用同次 Build 的契约检查范围，跳过项和开发总结不能证明功能已实现。"""
    saved = page_build_record(root, pid)
    if not saved or saved[0]["build_run_id"] != build_id:
        raise ValueError("验收关联的 Build 已变化。")
    # 同一任务可能先失败再修复，旧尝试不能混入已收尾的开发事实。
    latest = {t["task_id"]: t for t in saved[0]["progress"].get("build_results", []) if t.get("task_id")}
    return [_pick(check, "kind", "status", "target_paths")
            for task in latest.values() if task.get("status") == "completed"
            for check in task.get("business_acceptance_evidence") or []
            if check.get("status") in {"passed", "failed", "blocked"}][:32]


def verification_context(root: Path, scope: VerificationScope) -> tuple[str, dict[str, str]]:
    """按页生成可复核的业务上下文及摘要，跨页移交后只校验仍在使用的部分。"""
    config = read_application_config(root)
    tech = read_confirmed_technical_plan(root)
    pages = {page["pageId"]: page for page in scope.product.plan["pages"]}
    references = {page["pageId"]: page.get("references", {}) for page in tech.get("pages", [])}
    pids = sorted({pid for builds in scope.assigned.values() for pid in builds})
    blocks, hashes, mappings = [], {}, {}
    for pid in pids:
        refs = references.get(pid, {})
        deps = refs.get("endpoint_dependencies", [])
        required = {d["endpoint_id"] for d in deps}
        endpoints, entities = [], set()
        for contract in tech.get("api_contracts", []):
            for endpoint in contract.get("endpoints", []):
                eid = endpoint["id"]
                if eid not in required:
                    continue
                key = (contract["id"], eid)
                if key not in mappings:
                    mappings[key] = _mapping(root, *key)
                endpoints.append({**_pick(endpoint, "id", "method", "path", "summary"), "mapping": mappings[key]})
                entities.update(contract.get("entity_ids", []))
        data = {
            "page": pid, "auth.enable": config["auth"]["enable"],
            "authorization.enabled": config["authorization"]["enabled"],
            "actions": refs.get("action_implementations", []), "dependencies": deps,
            "endpoints": endpoints,
            "entities": [{"id": e["id"], "fields": [
                _pick(f, "name", "label", "description", "type") for f in e.get("fields", [])[:60]
            ]} for e in tech.get("entities", []) if e["id"] in entities],
            "initialValues": [_pick(i, "label", "description") for i in pages[pid].get("information_items", [])
                              if any(term in i["label"] + i.get("description", "") for term in ("默认", "初始"))],
            "buildChecks": _build_checks(root, pid, scope.builds[pid]),
        }
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        hashes[pid] = sha256(raw.encode("utf-8")).hexdigest()
        blocks.append(raw[:10000] + ("（摘录有截断）" if len(raw) > 10000 else ""))
    return "\n应用能力、技术规划、字段映射和本次 Build 已有检查（仅供定位）\n" + "\n".join(blocks), hashes

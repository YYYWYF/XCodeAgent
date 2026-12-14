"""从原文编译技术规划；索引保留确认状态、上游版本、绑定和删除记录。"""

from copy import deepcopy
import json

SECTIONS = ("architecture", "entities", "api_contracts", "pages")
BINDINGS = ("table_name", "source_binding", "source_binding_status")
METADATA = ("artifact_type", "sourceConfigRevision", "product_plan_sha256", "ui_designs_sha256",
            "confirmation_status", "basedOn")


def business(plan: dict) -> dict:
    """过滤删除记录与平台管理的绑定，只取当前原文负责的四段事实。"""
    from app.services.technical_plan_changeset import revision_document
    result = revision_document({key: plan.get(key, {} if key == "architecture" else []) for key in SECTIONS})
    for entity in result["entities"]:
        for key in BINDINGS:
            entity.pop(key, None)
    return result


def workflow_state(plan: dict) -> dict:
    """从完整规划或索引中提取流程信息、物理表绑定和删除记录。"""
    state = {k: plan[k] for k in METADATA if k in plan}
    bindings = {e["id"]: {k: e[k] for k in BINDINGS if k in e} for e in plan.get("entities", [])
                if any(k in e for k in BINDINGS) and e.get("_change_status") != "deleted"}
    if bindings:
        state["bindings"] = bindings
    deleted = {}
    for key in SECTIONS[1:]:
        items = [v for v in plan.get(key, []) if v.get("_change_status") == "deleted"]
        if items:
            deleted[key] = items
    for group in plan.get("api_contracts", []):
        endpoints = [e for e in group.get("endpoints", []) if e.get("_change_status") == "deleted"]
        if endpoints and group.get("_change_status") != "deleted":
            deleted.setdefault("api_contracts", []).append({"id": group["id"], "endpoints": endpoints})
    if deleted:
        state["deleted"] = deleted
    return state


def assemble(source: dict, state: dict, manifest: dict | None) -> dict:
    """原文解析完毕后追加平台信息；删除记录只供下游清理。"""
    from app.services.technical_plan_merger import preserve_deletion_records
    plan = {**source, **{k: state[k] for k in METADATA if k in state}}
    for entity in plan["entities"]:
        binding = state.get("bindings", {}).get(entity["id"], {})
        entity.update({key: binding[key] for key in BINDINGS if key in binding})
    if manifest is not None:
        plan["authorization_manifest"] = manifest
    if state.get("deleted"):
        plan = preserve_deletion_records(state["deleted"], plan)
    return plan


def index_for(plan: dict, digest: str) -> dict:
    """索引保存执行规则与流程信息，已从原文移除的删除记录需完整保留。"""
    index = deepcopy(plan)
    index.pop("architecture", None)
    for entity in index.get("entities", []):
        if entity.get("_change_status") == "deleted":
            continue
        entity.pop("name", None)
        entity.pop("description", None)
        for field in entity.get("fields", []):
            field.pop("label", None)
            field.pop("description", None)
    for group in index.get("api_contracts", []):
        if group.get("_change_status") == "deleted":
            continue
        group.pop("name", None)
        for ep in group.get("endpoints", []):
            if ep.get("_change_status") == "deleted":
                continue
            ep.pop("name", None)
            ep.pop("summary", None)
            for param in ep.get("parameters", []):
                param["schema"].pop("description", None)
        for definition in group.get("schemas", {}).values():
            definition.pop("description", None)
            for prop in definition.get("properties", {}).values():
                prop.pop("description", None)
    for page in index.get("pages", []):
        if page.get("_change_status") == "deleted":
            continue
        for dep in page.get("references", {}).get("endpoint_dependencies", []):
            dep.pop("usage", None)
            dep.pop("trigger", None)
    index["sourceSha256"] = digest
    return index


def index_bytes(index: dict) -> bytes:
    """固定序列化顺序和换行，确保同一版索引的字节摘要一致。"""
    return (json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")

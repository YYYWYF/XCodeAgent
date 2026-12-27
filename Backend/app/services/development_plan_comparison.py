"""按页面、接口实际使用的正式规划内容比较开发要求。"""

import json
from hashlib import sha256
from typing import Any

from app.services.api_schema_refs import body_type_name, normalize_local_schema_ref


def plan_content(value: Any, field: str = "") -> Any:
    """去掉审阅标记和运行派生内容，并规范集合顺序，只比较正式业务内容。"""

    if isinstance(value, dict):
        return {key: plan_content(child, key) for key, child in sorted(value.items())
                if key not in {"_change_status", "confirmation_status", "detail_design", "entity_detail_plans", "page_implementation_contracts"}}
    if isinstance(value, list):
        children = [plan_content(child) for child in value]
        # 只有明确的集合允许重排，业务步骤、字段展示顺序及未知数组保留原顺序。
        if field in {"fields", "parameters", "required", "enum", "error_codes", "entity_ids",
                     "endpoint_dependencies", "action_implementations", "operationResourceKeys"}:
            children.sort(key=lambda child: json.dumps(child, sort_keys=True, ensure_ascii=False))
        return children
    return value


def _schema_content(value: Any) -> Any:
    """忽略类型的说明文案，保留 properties 中名为 description 的真实业务字段。"""
    if isinstance(value, list):
        return [_schema_content(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, child in value.items():
        if key == "description" and isinstance(child, str):
            continue
        if key in {"properties", "patternProperties", "$defs", "definitions"} and isinstance(child, dict):
            result[key] = {name: _schema_content(schema) for name, schema in child.items()}
        elif key in {"schema", "items", "additionalProperties", "allOf", "oneOf", "anyOf", "not"}:
            result[key] = _schema_content(child)
        else:
            result[key] = child
    return result


def endpoint_content(contract: dict[str, Any], endpoint: dict[str, Any]) -> Any:
    """展开接口实际引用的请求、响应类型，间接及循环引用都参与独立开发比较。"""

    schemas = contract.get("schemas") or {}
    referenced: dict[str, Any] = {}
    contract_id = str(contract.get("id") or "")

    def visit(value: Any) -> None:
        """沿本契约类型引用展开，已访问名称终止循环。"""

        if isinstance(value, dict):
            if value.get("$ref"):
                add(normalize_local_schema_ref(value["$ref"], contract_id=contract_id))
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    def add(name: str) -> None:
        """收集类型定义；悬空引用明确失败而非伪造未变更。"""

        if name in referenced:
            return
        if name not in schemas:
            raise ValueError(f"开发比较遇到缺失类型：{contract_id}.{name}。")
        referenced[name] = _schema_content(schemas[name])
        visit(schemas[name])

    visit(endpoint)
    for key in ("request_schema_ref", "response_schema_ref"):
        if endpoint.get(key):
            add(body_type_name(normalize_local_schema_ref(endpoint[key], contract_id=contract_id)))
    shell = {key: value for key, value in contract.items() if key not in {"endpoints", "schemas", "name"}}
    definition = {k: v for k, v in endpoint.items() if k != "name"}
    definition["parameters"] = _schema_content(endpoint.get("parameters", []))
    return plan_content({"contract": shell, "endpoint": definition, "schemas": referenced})


def page_dependencies(references: dict) -> set[str]:
    """合并页面直接依赖、动作绑定和分步绑定的接口。"""
    dependencies = {item.get("endpoint_id") for item in references.get("endpoint_dependencies", [])
                    if isinstance(item, dict)}
    for binding in references.get("action_implementations", []):
        if isinstance(binding, dict):
            dependencies.add(binding.get("endpointId"))
            dependencies.update(step.get("endpointId") for step in binding.get("stepBindings", [])
                                if isinstance(step, dict))
    return {key for key in dependencies if isinstance(key, str) and key}


def _digest(value: Any) -> str:
    """摘要只覆盖当前目标的规范内容，排除时间、修订编号和其他产物。"""
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def target_digests(inputs: dict, changes: dict) -> dict[str, str]:
    """正式删除目标仍单独绑定删除凭据，其他摘要使用实际开发输入。"""
    targets = {f"page:{pid}": status for pid, status in changes["pages"].items()}
    targets.update({f"endpoint:{cid}:{eid}": status for cid, group in changes["endpoints"].items()
                    for eid, status in group.items()})
    return {key: "deleted" if status == "deleted" else _digest(inputs[key]) for key, status in targets.items()}


def apply_completed_plans(snapshot: dict, previous: dict, state, done: set[str], covers) -> dict:
    """仅在有真实完成记录时，按最后已开发的内容修正迭代标记。"""
    from app.services.development_impact import compare_target

    completed = {}
    if state is None:
        return completed

    def compare(key: str, statuses: dict, old: dict, identity: str, progress) -> None:
        """未重做的连续修订沿用同一基线，恢复到已完成内容时恢复原标记。"""
        if not progress or progress.initial_development_status != "completed":
            return
        baseline = previous.get("completedPlans", {}).get(key)
        prior = previous.get("targetDigests", {}).get(key)
        # 兼容扩充没有发生重新开发，不能把它当作新的完成版本，否则撤回扩充会误报。
        if (prior and key in done and key in previous.get("comparisonInputs", {})
                and (not baseline or baseline["runId"] != progress.last_completed_run_id)):
            baseline = {"digest": prior, "status": old[identity], "runId": progress.last_completed_run_id,
                        "inputs": previous["comparisonInputs"][key]}
        if not baseline:
            return
        snapshot["pendingChecks"].pop(key, None)
        matches = snapshot["targetDigests"][key] == baseline["digest"]
        if statuses[identity] != "deleted":
            if baseline["inputs"]:
                status, reason = compare_target(key, baseline["inputs"], snapshot["comparisonInputs"][key], covers)
                matches = status == "unchanged"
                if reason:
                    snapshot["pendingChecks"][key] = reason
            statuses[identity] = baseline["status"] if matches else "modified"
        completed[key] = {**baseline, "matches": matches}

    artifacts = state.development_artifacts
    for page_id in snapshot["pages"]:
        compare(f"page:{page_id}", snapshot["pages"], previous.get("pages", {}), page_id,
                artifacts.pages.get(page_id))
    for contract_id, statuses in snapshot["endpoints"].items():
        for endpoint_id in statuses:
            compare(f"endpoint:{contract_id}:{endpoint_id}", statuses, previous.get("endpoints", {}).get(contract_id, {}),
                    endpoint_id, artifacts.endpoints.get(contract_id, {}).get(endpoint_id))
    return completed

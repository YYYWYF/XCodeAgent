"""按页面、接口实际使用的正式规划内容比较开发要求。"""

import json
from hashlib import sha256
from typing import Any

from app.services.api_schema_refs import body_type_name, normalize_local_schema_ref


def plan_content(value: Any) -> Any:
    """去掉审阅标记和运行派生内容，并规范集合顺序，只比较正式业务内容。"""

    if isinstance(value, dict):
        return {key: plan_content(child) for key, child in sorted(value.items())
                if key not in {"_change_status", "confirmation_status", "detail_design", "entity_detail_plans", "page_implementation_contracts"}}
    if isinstance(value, list):
        children = [plan_content(child) for child in value]
        # 身份列表及纯值集合重排不改变开发要求。
        return sorted(children, key=lambda child: json.dumps(child, sort_keys=True, ensure_ascii=False))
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
        elif key in {"items", "additionalProperties", "allOf", "oneOf", "anyOf", "not"}:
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
    shell = {key: value for key, value in contract.items() if key not in {"endpoints", "schemas"}}
    return plan_content({"contract": shell, "endpoint": endpoint, "schemas": referenced})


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


def target_digests(technical: dict, product: dict, changes: dict) -> dict[str, str]:
    """按本次已确认内容冻结开发输入，删除单独标识，防止沿用存活时的完成证据。"""
    digests = {}
    contracts = {item["id"]: item for item in technical.get("api_contracts", [])}
    by_endpoint: dict[str, dict[str, str]] = {}
    for contract_id, statuses in changes["endpoints"].items():
        contract = contracts.get(contract_id, {})
        endpoints = {item["id"]: item for item in contract.get("endpoints", [])}
        for endpoint_id, status in statuses.items():
            digest = "deleted" if status == "deleted" else _digest(endpoint_content(contract, endpoints[endpoint_id]))
            digests[f"endpoint:{contract_id}:{endpoint_id}"] = digest
            if status != "deleted":
                by_endpoint.setdefault(endpoint_id, {})[contract_id] = digest

    products = {item["pageId"]: item for item in product.get("pages", [])}
    pages = {item["pageId"]: item for item in technical.get("pages", [])}
    for page_id, status in changes["pages"].items():
        key = f"page:{page_id}"
        if status == "deleted":
            digests[key] = "deleted"
            continue
        page = pages.get(page_id, {})
        dependencies = page_dependencies(page.get("references") or {})
        digests[key] = _digest({
            "product": plan_content(products[page_id]), "technical": plan_content(page),
            "dependencies": {name: by_endpoint.get(name) for name in dependencies},
        })
    return digests


def apply_completed_plans(snapshot: dict, previous: dict, state, done: set[str]) -> dict:
    """仅在有真实完成记录时，按最后已开发的内容修正迭代标记。"""
    completed = {}
    if state is None:
        return completed

    def compare(key: str, statuses: dict, old: dict, identity: str, progress) -> None:
        """未重做的连续修订沿用同一基线，恢复到已完成内容时恢复原标记。"""
        if not progress or progress.initial_development_status != "completed":
            return
        baseline = previous.get("completedPlans", {}).get(key)
        prior = previous.get("targetDigests", {}).get(key)
        if prior and key in done:
            baseline = {"digest": prior, "status": old[identity]}
        if not baseline:
            return
        completed[key] = baseline
        if snapshot["targetDigests"][key] == baseline["digest"]:
            statuses[identity] = baseline["status"]
        elif statuses[identity] != "deleted":
            statuses[identity] = "modified"

    artifacts = state.development_artifacts
    for page_id in snapshot["pages"]:
        compare(f"page:{page_id}", snapshot["pages"], previous.get("pages", {}), page_id,
                artifacts.pages.get(page_id))
    for contract_id, statuses in snapshot["endpoints"].items():
        for endpoint_id in statuses:
            compare(f"endpoint:{contract_id}:{endpoint_id}", statuses, previous.get("endpoints", {}).get(contract_id, {}),
                    endpoint_id, artifacts.endpoints.get(contract_id, {}).get(endpoint_id))
    return completed

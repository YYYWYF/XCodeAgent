"""按页面消费事实裁剪模型视图，保留所有不确定的正式信息。"""

from collections import Counter
import json

from app.agents.frontend.project_plan_context import (
    _endpoint_pairs, _schema_closure, _UncertainScope,
)
from app.services.frontend_design_contracts import design_api_keys

_REFERENCE_FIELDS = {
    "permissions": "permissions",
    "endpoint_dependencies": "endpointDependencies",
    "navigation_targets": "navigationTargets",
    "action_implementations": "actionImplementations",
}
_PAGE_FIELDS = {"id", "pageId", "name", "path", "route", "route_params", "routeParams",
                "module_id", "description", "references"}
_CONTRACT_FIELDS = {"schema_version", "pageId", "uiDesignRef", "requiredEndpointIds", "actionBindings",
                    "responseBindings", "permissionBindings", "navigationBindings", "productAcceptance",
                    "engineeringAcceptance", "technicalReferences"}
_API_FIELDS = {"id", "name", "entity_ids", "base_path", "authentication", "endpoints", "schemas",
               "schema_ref", "request_schema_ref", "response_schema_ref"}
_ENDPOINT_FIELDS = {"id", "name", "method", "path", "summary", "parameters", "request_schema_ref",
                    "response_schema_ref", "error_codes", "authentication"}
_ACTION_FIELDS = {"actionId", "actionName", "bindingType", "type", "endpointId", "stepId",
                  "steps", "stepBindings", "targetPageId", "uiControlRefs"}


def _current_page(implementation: dict, page_id: str) -> dict | None:
    """按正式页面身份定位当前记录，导航目标继续使用原投影。"""
    pages = implementation.get("pages", implementation.get("frontend_pages", []))
    return next((page for page in pages if (page.get("pageId") or page.get("id")) == page_id), None)


def _deduplicate_references(page: dict, contract: dict) -> None:
    """只省略编译器直接复制、且 JSON 值完全相等的技术引用。"""
    references = page.get("references", {})
    technical = contract.get("technicalReferences", {})
    for key, alias in _REFERENCE_FIELDS.items():
        if key in references and alias in technical and (
            json.dumps(references[key], sort_keys=True) == json.dumps(technical[alias], sort_keys=True)
        ):
            del references[key]


def _action_endpoint_ids(items: list[dict]) -> set[str]:
    """遍历当前动作联合类型及嵌套步骤，无法解释的内容停止裁剪。"""
    endpoints = set()
    for item in items:
        if item.keys() - _ACTION_FIELDS or (item.get("type") or item.get("bindingType")) not in {
            None, "endpoint", "local", "navigation", "sequence", "external",
        }:
            raise _UncertainScope
        if "endpointId" in item:
            endpoints.add(item["endpointId"])
        elif (item.get("type") or item.get("bindingType")) == "endpoint":
            raise _UncertainScope
        endpoints.update(_action_endpoint_ids(item.get("steps", [])))
        endpoints.update(_action_endpoint_ids(item.get("stepBindings", [])))
    return endpoints


def _page_endpoint_uses(page: dict, contract: dict) -> set[str]:
    """识别页面用法。当前正式依赖中的时机与用途本身就是保留证据。"""
    refs = page.get("references", {})
    technical = contract.get("technicalReferences", {})
    if (page.keys() - _PAGE_FIELDS or contract.keys() - _CONTRACT_FIELDS
        or refs.keys() - _REFERENCE_FIELDS.keys() or technical.keys() - set(_REFERENCE_FIELDS.values())
        or any(contract.get(key) for key in (
            "responseBindings", "permissionBindings", "navigationBindings", "productAcceptance",
            "engineeringAcceptance",
        )) or any(refs.get(key) or technical.get(alias) for key, alias in _REFERENCE_FIELDS.items()
                  if key in {"permissions", "navigation_targets"})):
        raise _UncertainScope
    return (
        _action_endpoint_ids(contract.get("actionBindings", []))
        | _action_endpoint_ids(refs.get("action_implementations", []))
        | _action_endpoint_ids(technical.get("actionImplementations", []))
        | {item["endpoint_id"] for item in refs.get("endpoint_dependencies", [])}
        | {item["endpoint_id"] for item in technical.get("endpointDependencies", [])}
    )


def _retained_api_contract(api: dict, removable: set[tuple[str, str]]) -> tuple[dict | None, list[tuple[str, str]]]:
    """按原顺序移除已证明的接口，并重新闭合保留的 Schema 和元数据。"""
    retained, removed = [], []
    if api.keys() - _API_FIELDS or api.get("authentication", {}).get("required"):
        return api, removed
    for endpoint in api["endpoints"]:
        key = (api["id"], endpoint["id"])
        if (key in removable and not endpoint.keys() - _ENDPOINT_FIELDS
                and not endpoint.get("error_codes") and not endpoint.get("authentication", {}).get("required")):
            removed.append(key)
        else:
            retained.append(endpoint)
    if not removed:
        return api, removed
    try:
        schemas = _schema_closure(api, retained)
    except (ValueError, KeyError, TypeError):
        return api, []
    if not retained and not schemas and not api.keys() - {"id", "endpoints", "schemas"}:
        return None, removed
    return {**api, "endpoints": retained, "schemas": schemas}, removed


def _prune_delegated_apis(implementation: dict, page: dict, contract: dict, delegated: dict) -> None:
    """同时验证组合身份、直连依赖和页面引用后，才移出间接接口详单。"""
    if not delegated or implementation.get("authorization_manifest") or implementation.get("authorization_actions"):
        return
    apis = implementation["api_contracts"]
    formal = [(api["id"], endpoint["id"]) for api in apis for endpoint in api["endpoints"]]
    try:
        bound = set().union(*(_endpoint_pairs(item["endpoints"]) for item in implementation["api_dependencies"]))
        direct = design_api_keys(implementation["frontend_design"])
        uses = _page_endpoint_uses(page, contract)
        if bound != direct or not direct <= set(formal) or len(set(formal)) != len(formal):
            return
    except (ValueError, KeyError, TypeError, AttributeError):
        return

    # 正式覆盖范围只有 Endpoint ID。有同名时保留完整关联，避免把覆盖责任归给错误模块。
    counts = Counter(endpoint for _, endpoint in formal)
    removable = {key for key in formal if key in delegated and key not in direct
                 and counts[key[1]] == 1 and key[1] not in uses}
    remaining, routed = [], []
    for api in apis:
        replacement, removed = _retained_api_contract(api, removable)
        if replacement is not None:
            remaining.append(replacement)
        routed.extend({"api_contract_id": key[0], "endpoint_id": key[1], "module_ids": delegated[key]}
                      for key in removed)
    if routed:
        implementation["api_contracts"] = remaining
        implementation["delegated_api_dependencies"] = routed


def project_model_page(implementation: dict, delegated: dict) -> None:
    """收拢当前页已重复的定义，并在充分证据下裁剪间接 API。"""
    contracts = implementation.get("page_implementation_contracts", [])
    if len(contracts) != 1:
        return
    contract = contracts[0]
    page = _current_page(implementation, contract["pageId"])
    if page is not None:
        _prune_delegated_apis(implementation, page, contract, delegated)
        _deduplicate_references(page, contract)

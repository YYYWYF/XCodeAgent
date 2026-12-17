"""按页面或后端数据单元定向加载 Build DAG 编译上下文。"""

from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.services.api_design import (
    api_design_business_descriptions,
    api_design_mapping_flows,
    api_design_source_types,
    load_confirmed_endpoint_designs,
)
from app.services.authorization_resource_catalog import authorization_resource_consumer_page_ids
from app.services.frontend_page_tree import find_frontend_page, project_plan_page_records
from app.services.page_identity import page_id_to_page_key
from app.services.page_implementation_contract import materialize_technical_plan_runtime
from app.services.project_plan import TECHNICAL_PLAN_ARTIFACT_TYPE
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.services.unit_task_manifest import backend_module_unit_id
from app.workspace.endpoint_design_documents import technical_plan_path
from app.workspace.plan_documents import load_project_plan_json
from app.workspace.spec_documents import load_ui_designs_json


def resolve_confirmation_context(
    workspace: str | Path,
    build_execution_scope: Mapping[str, Any],
    *,
    project_plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从当前正式产物或实时计划重建确认卡所需的只读上下文。"""

    if not str(workspace or "").strip():
        raise ValueError("恢复确认卡缺少 workspace。")
    if not isinstance(build_execution_scope, Mapping):
        raise ValueError("恢复确认卡缺少合法的 build_execution_scope。")

    target_type = str(build_execution_scope.get("type") or "").strip()
    target_id = str(
        build_execution_scope.get("targetId")
        or build_execution_scope.get("target_id")
        or ""
    ).strip()
    if target_type not in {"page", "endpoint"} or not target_id:
        raise ValueError(f"不支持恢复确认详情的 Build Scope：{target_type or 'unknown'}。")

    workspace_root = Path(workspace).expanduser().resolve()
    plan_path = technical_plan_path(workspace_root)
    if project_plan is None:
        project_plan = _load_current_confirmation_plan(
            workspace_root,
            target_type=target_type,
            plan_path=plan_path,
        )
    elif not isinstance(project_plan, dict):
        raise ValueError("实时确认上下文的 ProjectPlan 不是 JSON object。")

    build_context = resolve_target_build_context(
        project_plan,
        target_type=target_type,
        target_id=target_id,
        api_contract_id=str(
            build_execution_scope.get("apiContractId")
            or build_execution_scope.get("api_contract_id")
            or ""
        ).strip()
        or None,
        project_plan_path=plan_path,
    )
    return {
        "project_plan": project_plan,
        "build_context": build_context,
    }


def _load_current_confirmation_plan(
    workspace_root: Path,
    *,
    target_type: str,
    plan_path: Path,
) -> dict[str, Any]:
    """读取当前正式 TechnicalPlan，并按页面目标重建运行时派生契约。"""

    try:
        technical_plan = load_project_plan_json(
            plan_path,
            hydrate_detail_designs=True,
        )
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"当前正式 TechnicalPlan 无法读取：{plan_path}。") from exc
    if not isinstance(technical_plan, dict):
        raise ValueError("当前正式 TechnicalPlan 的根结构不是 JSON object。")
    if technical_plan.get("artifact_type") != TECHNICAL_PLAN_ARTIFACT_TYPE:
        raise ValueError("当前正式 TechnicalPlan 类型不正确。")
    if technical_plan.get("confirmation_status") != "confirmed":
        raise ValueError("当前正式 TechnicalPlan 未确认。")
    if target_type != "page":
        return technical_plan
    return _materialize_page_confirmation_plan(workspace_root, technical_plan)


def _materialize_page_confirmation_plan(
    workspace_root: Path,
    technical_plan: dict[str, Any],
) -> dict[str, Any]:
    """按当前正式上游物化 PageImplementationContract，不读取 Pending 副本。"""

    from app.workspace.prd_documents import read_prd
    root = workspace_root / WORKSPACE_ARTIFACT_DIR
    ui_path = root / 'specs/ui-designs.json'
    try:
        bundle = read_prd(root)
        requirement_spec, product_plan = bundle.spec, bundle.plan
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError("当前正式 RequirementSpec 或 ProductPlan 无法读取。") from exc
    if not all(
        isinstance(artifact, dict) and artifact
        for artifact in (requirement_spec, product_plan)
    ):
        raise ValueError("当前正式 RequirementSpec 或 ProductPlan 不完整。")
    if requirement_spec.get("confirmation_status") != "confirmed":
        raise ValueError("当前正式 RequirementSpec 未确认。")
    if product_plan.get("confirmation_status") != "confirmed":
        raise ValueError("当前正式 ProductPlan 未确认。")
    # 设计稿只作为视觉参考，缺失、损坏和未确认都不影响页面开发。
    ui_designs = load_ui_designs_json(ui_path)
    return materialize_technical_plan_runtime(
        technical_plan,
        requirement_spec,
        product_plan,
        ui_designs,
    )


def _endpoint_contract(
    project_plan: dict[str, Any],
    endpoint: dict[str, Any],
) -> dict[str, Any]:
    """读取 endpoint 所属的 API 契约，缺失时返回空对象。"""

    contract_id = str(endpoint.get("api_contract_id") or "")
    return next(
        (
            item
            for item in _dict_items(project_plan.get("api_contracts"))
            if str(item.get("id") or "") == contract_id
        ),
        {},
    )


def _workspace_root(project_plan_path: str | Path | None) -> Path:
    """从 TechnicalPlan JSON 路径解析工作区根目录。"""

    if project_plan_path is None:
        raise ValueError("Build 上下文缺少 technical-plan.json 路径。")
    path = Path(project_plan_path).expanduser().resolve()
    if path.name != "technical-plan.json" or path.parent.name != "plans":
        raise ValueError("Build 上下文必须使用规范的 technical-plan.json 路径。")
    return path.parent.parent.parent


def resolve_target_build_context(
    project_plan: dict[str, Any],
    *,
    target_type: str,
    target_id: str,
    api_contract_id: str | None = None,
    project_plan_path: str | Path | None = None,
) -> dict[str, Any]:
    """解析目标详情、直接 endpoint/API 依赖与编译所需的 Unit 标识。"""

    if target_type == "page":
        context = _page_context(project_plan, target_id, project_plan_path)
    elif target_type == "endpoint":
        context = _endpoint_context(project_plan, target_id, api_contract_id, project_plan_path)
    else:
        raise ValueError(f"Unsupported build target type: {target_type}.")
    return context


def _page_context(
    project_plan: dict[str, Any],
    page_id: str,
    project_plan_path: str | Path | None,
) -> dict[str, Any]:
    """解析页面实现契约、TechnicalPlan Endpoint 与已确认 API 设计。"""

    page = find_frontend_page(project_plan_page_records(project_plan), page_id)
    if page is None:
        raise ValueError(f"ProjectPlan does not contain page {page_id}.")
    page_contract = _page_implementation_contract(
        project_plan,
        page_id,
        project_plan_path,
    )
    endpoint_index = _endpoint_index(project_plan.get("api_contracts"))
    endpoint_ids = _contract_endpoint_ids(page_contract)
    workspace_root = _workspace_root(project_plan_path)
    module_unit_ids: list[str] = []
    for endpoint_id in endpoint_ids:
        endpoint = endpoint_index.get(endpoint_id)
        if endpoint is None:
            raise ValueError(f"Page {page_id} references unknown endpoint {endpoint_id}.")
        contract_id = str(endpoint.get("api_contract_id") or "")
        if contract_id:
            module_unit_ids.append(backend_module_unit_id(contract_id))

    endpoint_contracts = [endpoint_index[endpoint_id] for endpoint_id in endpoint_ids]
    frontend_only = is_frontend_only_workspace(workspace_root)
    required_unit_ids = ["frontend:shell"]
    if endpoint_ids:
        required_unit_ids.append("frontend:api-client")
    if page_id in authorization_resource_consumer_page_ids(project_plan):
        required_unit_ids.append("frontend:auth-guard")
    if frontend_only:
        # 纯前端模式直接消费 TechnicalPlan 的外部 API 契约，不加载后端字段映射与后端 Unit。
        endpoint_designs: list[dict[str, Any]] = []
        entity_ids: list[str] = []
        source_types: list[str] = []
        mapping_flows: list[dict[str, Any]] = []
        business_descriptions: list[dict[str, Any]] = []
        completed: list[tuple[str, str]] = []
    else:
        endpoint_designs = load_confirmed_endpoint_designs(
            workspace_root,
            project_plan,
            endpoint_ids,
        )
        entity_ids = _technical_plan_entity_ids(project_plan, endpoint_ids)
        source_types = api_design_source_types(endpoint_designs)
        mapping_flows = api_design_mapping_flows(endpoint_designs)
        business_descriptions = api_design_business_descriptions(endpoint_designs)
        if endpoint_ids:
            required_unit_ids.extend(
                ["backend:bootstrap", *list(dict.fromkeys(module_unit_ids))]
            )
        from app.services.task_generation_policy import completed_page_backend_endpoints

        completed = completed_page_backend_endpoints(
            workspace_root, [(item["apiContractId"], item["endpointId"]) for item in endpoint_designs],
        )
    return {
        **({"frontend_only": True} if frontend_only else {}),
        "completed_backend_endpoints": completed,
        "target": {
            "type": "page",
            "id": page_id,
            "page_key": page_id_to_page_key(page_id),
        },
        "page_implementation_contract": page_contract,
        "endpoint_contract": None,
        "direct_endpoint_contracts": endpoint_contracts,
        "endpoint_ids": endpoint_ids,
        "required_endpoint_ids": endpoint_ids,
        "entity_ids": entity_ids,
        "endpoint_designs": endpoint_designs,
        "mapping_flows": mapping_flows,
        "business_descriptions": business_descriptions,
        "source_types": source_types,
        "required_unit_ids": [*required_unit_ids, f"page:{page_id}"],
        "source_refs": {
            "page_implementation_contract": {
                "id": page_id,
                "ui_design_path": (
                    page_contract.get("uiDesignRef", {}).get("path")
                    if isinstance(page_contract.get("uiDesignRef"), dict)
                    else None
                ),
                "ui_design_sha256": (
                    page_contract.get("uiDesignRef", {}).get("sha256")
                    if isinstance(page_contract.get("uiDesignRef"), dict)
                    else None
                ),
            },
            "technical_plan_endpoints": [
                {
                    "id": endpoint_id,
                    "api_contract_id": endpoint_index[endpoint_id].get("api_contract_id"),
                }
                for endpoint_id in endpoint_ids
            ],
            "endpoint_designs": endpoint_designs,
            "mapping_flows": mapping_flows,
            "business_descriptions": business_descriptions,
        },
    }


def _endpoint_context(
    project_plan: dict[str, Any],
    endpoint_id: str,
    api_contract_id: str | None,
    project_plan_path: str | Path | None,
) -> dict[str, Any]:
    """解析单个 TechnicalPlan Endpoint，只暴露其局部 API 设计与必要 Unit。"""

    workspace_root = _workspace_root(project_plan_path)
    if is_frontend_only_workspace(workspace_root):
        raise ValueError("纯前端模式不支持开发后端接口，请直接开发关联页面。")
    endpoint_index = _endpoint_index(project_plan.get("api_contracts"))
    contract_id = str(api_contract_id or "").strip()
    endpoint = (
        endpoint_index.get(f"{contract_id}\0{endpoint_id}")
        if contract_id
        else endpoint_index.get(endpoint_id)
    )
    if endpoint is None:
        target_label = f"{contract_id}/{endpoint_id}" if contract_id else endpoint_id
        raise ValueError(f"ProjectPlan does not contain endpoint {target_label}.")
    contract_id = str(endpoint.get("api_contract_id") or "")
    if not contract_id:
        raise ValueError(f"Endpoint {endpoint_id} does not declare an API contract.")
    endpoint_designs = load_confirmed_endpoint_designs(
        workspace_root,
        project_plan,
        [endpoint_id],
        api_contract_id=contract_id,
    )
    source_types = api_design_source_types(endpoint_designs)
    entity_ids = _technical_plan_entity_ids(
        project_plan,
        [endpoint_id],
        api_contract_ids=[contract_id],
    )
    mapping_flows = api_design_mapping_flows(endpoint_designs)
    business_descriptions = api_design_business_descriptions(endpoint_designs)
    required_unit_ids = ["backend:bootstrap", backend_module_unit_id(contract_id)]
    return {
        "target": {
            "type": "endpoint",
            "id": endpoint_id,
            "api_contract_id": contract_id,
        },
        "endpoint_contract": endpoint,
        "direct_endpoint_contracts": [endpoint],
        "endpoint_ids": [endpoint_id],
        "required_endpoint_ids": [endpoint_id],
        "entity_ids": entity_ids,
        "endpoint_designs": endpoint_designs,
        "mapping_flows": mapping_flows,
        "business_descriptions": business_descriptions,
        "source_types": source_types,
        "required_unit_ids": required_unit_ids,
        "source_refs": {
            "technical_plan_endpoint": {
                "id": endpoint_id,
                "api_contract_id": contract_id,
            },
            "technical_plan_endpoints": [
                {"id": endpoint_id, "api_contract_id": contract_id}
            ],
            "endpoint_designs": endpoint_designs,
            "mapping_flows": mapping_flows,
            "business_descriptions": business_descriptions,
        },
    }


def _required_item(value: Any, key: str, target_id: str, label: str) -> dict[str, Any]:
    """读取目标业务对象，缺失时返回可定位的构建前置错误。"""

    item = next(
        (
            candidate
            for candidate in _dict_items(value)
            if str(candidate.get(key) or "") == target_id
        ),
        None,
    )
    if item is None:
        raise ValueError(f"ProjectPlan does not contain {label} {target_id}.")
    return item














def _page_implementation_contract(
    project_plan: dict[str, Any],
    page_id: str,
    project_plan_path: str | Path | None,
) -> dict[str, Any]:
    """读取当前页面的正式 PageImplementationContract。"""

    for contract in _dict_items(project_plan.get("page_implementation_contracts")):
        if str(contract.get("pageId") or "") == page_id:
            return contract
    raise ValueError(f"TechnicalPlan does not contain PageImplementationContract {page_id}.")


def _contract_endpoint_ids(contract: dict[str, Any]) -> list[str]:
    """从 PageImplementationContract 提取去重 endpoint 标识。"""

    result = []
    for endpoint_id in contract.get("requiredEndpointIds") or []:
        normalized = str(endpoint_id or "").strip()
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def _endpoint_index(value: Any) -> dict[str, dict[str, Any]]:
    """建立 endpoint 到 TechnicalPlan 完整接口契约的只读反向索引。"""

    index: dict[str, dict[str, Any]] = {}
    for contract in _dict_items(value):
        contract_id = str(contract.get("id") or "")
        for endpoint_index, endpoint in enumerate(_dict_items(contract.get("endpoints"))):
            endpoint_id = str(endpoint.get("id") or endpoint_index + 1)
            indexed_endpoint = {**endpoint, "api_contract_id": contract_id}
            index.setdefault(endpoint_id, indexed_endpoint)
            if contract_id:
                index[f"{contract_id}\0{endpoint_id}"] = indexed_endpoint
    return index


def _technical_plan_entity_ids(
    project_plan: dict[str, Any],
    endpoint_ids: list[str],
    *,
    api_contract_ids: list[str] | None = None,
) -> list[str]:
    """从 TechnicalPlan Contract 独立读取业务 Entity ID，不依赖物理来源映射。"""

    target_endpoint_ids = {str(item).strip() for item in endpoint_ids if str(item).strip()}
    target_contract_ids = {
        str(item).strip() for item in (api_contract_ids or []) if str(item).strip()
    }
    if not target_endpoint_ids:
        return []
    result: list[str] = []
    for contract in _dict_items(project_plan.get("api_contracts")):
        contract_id = str(contract.get("id") or "")
        contract_endpoints = {
            str(endpoint.get("id") or "")
            for endpoint in _dict_items(contract.get("endpoints"))
        }
        if target_contract_ids and contract_id not in target_contract_ids:
            continue
        if not (contract_endpoints & target_endpoint_ids):
            continue
        for entity_id in contract.get("entity_ids") or []:
            normalized = str(entity_id).strip()
            if normalized and normalized not in result:
                result.append(normalized)
    return result




def _dict_items(value: Any) -> list[dict[str, Any]]:
    """只保留列表中的字典项，统一处理不可信外部结构。"""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

"""Endpoint API 设计正式产物的详情、准备与保存服务。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from app.services.binding_workspace import BINDING_STATE_LOCK, BindingTarget, read_binding_draft, clear_binding_draft, validate_binding_selection

from app.workspace.endpoint_design_documents import (
    endpoint_design_status,
    read_endpoint_design,
    technical_plan_path,
    technical_plan_sha256,
)
from app.services.api_design import (
    ApiDesignError,
    confirm_api_design,
    initial_api_design_payload,
    _runiu_design_status,
)


class EndpointDesignDetailRequest(BaseModel):
    """校验 Endpoint 设计查询与编辑动作的目标输入。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    workspace_root: str = Field(alias="workspaceRoot", min_length=1, max_length=4096)
    api_contract_id: str = Field(alias="apiContractId", min_length=1, max_length=256)
    endpoint_id: str = Field(alias="endpointId", min_length=1, max_length=256)


class EndpointDesignPrepareRequest(EndpointDesignDetailRequest):
    """校验独立字段映射编辑器的准备请求。"""


class EndpointDesignSaveRequest(EndpointDesignDetailRequest):
    """校验独立字段映射保存请求及其乐观并发版本。"""

    draft: dict[str, Any] = Field(default_factory=dict)
    binding_selection: BindingTarget | None = Field(default=None, alias="bindingSelection")
    technical_plan_hash: str | None = Field(default=None, alias="technicalPlanHash", pattern=r"^[0-9a-f]{64}$")
    base_revision: str | None = Field(
        default=None,
        alias="baseRevision",
        pattern=r"^[0-9a-f]{32}$",
    )


def read_endpoint_design_detail(request: EndpointDesignDetailRequest) -> dict[str, Any]:
    """读取当前 Endpoint 的状态和正式 JSON 设计。"""

    workspace = Path(request.workspace_root).expanduser().resolve()
    status = endpoint_design_status(workspace, request.api_contract_id, request.endpoint_id)
    # stale 结果仍允许只读查看，便于用户判断上游变更造成的失效原因。
    design = read_endpoint_design(
        workspace,
        request.api_contract_id,
        request.endpoint_id,
        require_current=False,
    )
    status = _runiu_design_status(workspace, status, design)
    return {
        "apiContractId": request.api_contract_id,
        "endpointId": request.endpoint_id,
        "status": status.get("status", "stale"),
        "designed": bool(status.get("designed")),
        "reason": str(status.get("reason") or ""),
        "design": design,
    }


def _initialize_planned_source(workspace: Path, payload: dict, source: dict) -> None:
    """预填首次编辑的来源，字段、连接条件和最终确认仍由用户决定。"""
    from app.services.data_sources import public_catalog

    draft = payload["draft"]
    if source["kind"] == "compose":
        payload["plannedComposition"] = {
            "tables": source.get("tables", []), "operations": source.get("operations", []),
        }
        draft["implementationDescription"] = source.get("rules", "")
        return
    if source["kind"] == "external":
        draft["sourceBinding"] = {
            "sourceType": "external_api",
            **{key: source[key] for key in ("sourceId", "directoryId", "operationId")},
        }
        return
    tables = source.get("tables", [])
    if not tables or len({table["sourceId"] for table in tables}) != 1:
        return
    main, *related = tables
    database = next((item for item in public_catalog(workspace).sources
                     if item.type == "database" and item.id == main["sourceId"]), None)
    if not database:
        return
    # 列表索引不含外置库的 Schema，只按当前来源 ID 读取详情。
    if database.mode != "builtin":
        database = next(item for item in public_catalog(workspace, source_id=database.id).sources
                        if item.id == main["sourceId"])
    draft["sourceBinding"] = {
        "sourceType": "database", **main,
        "schema": "" if database.mode == "builtin" else database.schema_name or "",
    }
    if related:
        # 规划只记录表集合，不推测连接方式或字段。
        draft["databaseOperation"] = "select"
        draft["databaseJoins"] = [
            {"table": item["table"], "kind": None,
             "keys": [{"mainColumn": "", "right": {"kind": "column", "column": ""}}]}
            for item in related
        ]


def mapping_usage_rules(preparation: dict, selection: dict, tables: tuple[str, ...] = ()) -> str:
    """只沿用正式规划中同一接口、同一组资源的说明，切换来源后不复用原映射依据。"""
    source = preparation.get("plannedSource") or {}
    rules = source.get("usageRules", "")
    if not rules:
        return ""
    if source["kind"] == "external" and selection["sourceType"] == "external_api":
        keys = ("sourceId", "directoryId", "operationId")
        return rules if all(source[key] == selection[key] for key in keys) else ""
    if source["kind"] == "table" and selection["sourceType"] == "database":
        planned = {(row["sourceId"], row["table"]) for row in source["tables"]}
        if planned == {(selection["sourceId"], table) for table in tables}:
            return rules
    return ""


def prepare_endpoint_design(request: EndpointDesignPrepareRequest, *, include_planned_source: bool = False) -> dict[str, Any]:
    """读取 TechnicalPlan 并构造独立 API 映射编辑器的完整输入。"""

    workspace = Path(request.workspace_root).expanduser().resolve()
    project_plan = _read_current_technical_plan(workspace)
    payload = initial_api_design_payload(
        workspace,
        project_plan,
        request.api_contract_id,
        request.endpoint_id,
    )
    existing = read_endpoint_design(
        workspace,
        request.api_contract_id,
        request.endpoint_id,
        require_current=False,
    )
    saved = read_binding_draft(workspace, request.api_contract_id, request.endpoint_id)
    source = None
    if payload.get("endpoint"):
        from app.services.application_tables import read_registry, registry_path
        data = read_registry(workspace) if registry_path(workspace).exists() else {}
        row = data.get("sources", {}).get(request.api_contract_id, {}).get(request.endpoint_id)
        source = row["source"] if row else None
        if source and source["kind"] == "compose":
            payload["tableDesignMode"] = "builtin" if data["binding"] else "external"
        if not existing and not saved and source:
            _initialize_planned_source(workspace, payload, source)
            if source.get("usageRules") and payload["draft"].get("sourceBinding"):
                payload["draft"]["implementationDescription"] = source["usageRules"]
    return {
        # 仅后端映射助手需要对照原绑定，不向编辑器暴露额外的来源记录。
        **({"plannedSource": source} if include_planned_source else {}),
        "apiContractId": request.api_contract_id,
        "endpointId": request.endpoint_id,
        "payload": payload,
        "artifactRevision": str(existing.get("artifactRevision") or "") if existing else None,
        "technicalPlanHash": technical_plan_sha256(workspace),
        "bindingDraft": saved,
    }


def save_endpoint_design(request: EndpointDesignSaveRequest) -> dict[str, Any]:
    """校验独立编辑器草稿、检查修订冲突并保存当前 Endpoint 映射。"""

    with BINDING_STATE_LOCK:
        result = _save_endpoint_design_locked(request)
    # 映射可在技术规划确认后独立变更；释放绑定锁再按正式文档重算，不创建新修订。
    from app.services.development_change_snapshot import refresh_mapping_impact
    refresh_mapping_impact(Path(request.workspace_root).expanduser().resolve())
    return result


def _save_endpoint_design_locked(request: EndpointDesignSaveRequest) -> dict[str, Any]:
    """将版本检查、正式写入和草稿清理放在同一临界区内。"""

    workspace = Path(request.workspace_root).expanduser().resolve()
    project_plan = _read_current_technical_plan(workspace)
    if request.technical_plan_hash is not None and request.technical_plan_hash != technical_plan_sha256(workspace):
        raise ApiDesignError("TechnicalPlan 已变化，请重新加载后再确认。")
    if request.binding_selection is not None:
        if request.technical_plan_hash is None:
            raise ApiDesignError("简化绑定确认必须提供 TechnicalPlan 指纹。")
        validate_binding_selection(workspace, request.binding_selection, request.draft)
    existing = read_endpoint_design(
        workspace,
        request.api_contract_id,
        request.endpoint_id,
        require_current=False,
    )
    current_revision = str(existing.get("artifactRevision") or "") if existing else ""
    requested_revision = str(request.base_revision or "")
    if requested_revision != current_revision:
        raise ApiDesignError("Endpoint 映射已被其他操作修改，请重新加载后再保存。")
    result = confirm_api_design(
        workspace,
        project_plan,
        {
            "action": "confirm",
            "apiContractId": request.api_contract_id,
            "endpointId": request.endpoint_id,
            "draft": {**request.draft, **({"sourceBinding": request.binding_selection.model_dump(by_alias=True, exclude_none=True)} if request.binding_selection is not None else {})},
        },
    )
    clear_binding_draft(workspace, request.api_contract_id, request.endpoint_id)
    return {
        "status": "saved",
        "apiContractId": request.api_contract_id,
        "endpointId": request.endpoint_id,
        "artifactRevision": str(result.get("design", {}).get("artifactRevision") or ""),
        "design": result.get("design"),
        "artifacts": result.get("artifacts"),
        "detail": read_endpoint_design_detail(request),
    }


def _read_current_technical_plan(workspace: Path) -> dict[str, Any]:
    """读取当前确认的 TechnicalPlan，拒绝缺失或非对象内容。"""

    path = technical_plan_path(workspace)
    if not path.is_file():
        raise ApiDesignError("缺少已确认的 technical-plan.json，无法配置 API 映射。")
    try:
        from app.workspace.technical_plan_documents import read_technical
        value = read_technical(path).plan
    except (OSError, ValueError) as exc:
        raise ApiDesignError("当前 technical-plan.json 无法读取。") from exc
    if not isinstance(value, dict):
        raise ApiDesignError("当前 technical-plan.json 格式无效。")
    return value

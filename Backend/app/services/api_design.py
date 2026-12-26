"""Endpoint 字段来源映射的确定性候选、校验与就绪规则。"""

from __future__ import annotations

from app.services.api_schema_refs import resolve_body_schema
import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import TypeAdapter

from app.services.endpoint_composition import composition_source_types
from app.domain.api_design import (
    API_DESIGN_SCHEMA_VERSION,
    ApiDesignAction,
    ApiDesignGateAction,
    BusinessDescriptionFieldMapping,
    CompositionResources,
    BusinessQueryRight,
    ValueFieldMapping,
    SourceBinding,
    DatabaseBinding,
    DatabaseWriteMapping,
    DatabaseQuery,
    DatabaseQueryCondition,
    DatabaseQuerySubgroup,
    EndpointQueryRight,
    FixedQueryRight,
    DatabaseSourceField,
    ConfirmedFieldMapping,
    DraftFieldMapping,
    EndpointFieldNode,
    EndpointFieldMappingDesign,
    ExternalApiBinding,
    ExternalSourceField,
    SourceMapping,
    UnconfiguredFieldMapping,
)
from app.services.api_schema_refs import normalize_local_schema_ref
from app.domain.api_design_database import DatabaseJoin, parse_database_joins
from app.domain.api_design_static import StaticBinding, StaticSourceField, validate_static_design
from app.services.api_design_values import validate_value_references, value_rule_summary
from app.services.api_design_mapping_rules import (
    endpoint_change_reason,
    mapping_business_description,
    mapping_field_changes,
    mapping_processing_type,
    mapping_sources,
    validate_unique_sources,
)
from app.services.api_design_schema import resolve_mapping_schema
from app.services.data_sources import (
    DataSourceError,
    public_catalog,
    resolve_database_config,
)
from app.services.runiu_endpoint import runiu_snapshot
from app.services.frontend_page_tree import project_plan_page_records
from app.tools.mysql_info import mysql_table_info
from app.workspace.endpoint_design_documents import (
    endpoint_design_status,
    read_endpoint_design,
    technical_plan_sha256,
    write_endpoint_design,
)


_DRAFT_FIELD_MAPPING_ADAPTER = TypeAdapter(DraftFieldMapping)
_CONFIRMED_FIELD_MAPPING_ADAPTER = TypeAdapter(ConfirmedFieldMapping)
_DATABASE_QUERY_ADAPTER = TypeAdapter(DatabaseQuery)
_DATABASE_WRITES_ADAPTER = TypeAdapter(list[DatabaseWriteMapping])
_EXTERNAL_API_BINDINGS_ADAPTER = TypeAdapter(list[ExternalApiBinding])


class ApiDesignError(ValueError):
    """表示 API 动态映射目标、来源或关系不符合当前契约。"""


def normalize_api_design_action(value: Any) -> dict[str, Any] | None:
    """把不可信的结构化交互输入校验为当前 API 设计动作。"""

    if not isinstance(value, dict):
        return None
    try:
        return ApiDesignAction.model_validate(value).model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
        )
    except ValueError as exc:
        raise ApiDesignError(str(exc)) from exc


def normalize_api_design_gate_action(value: Any) -> dict[str, Any] | None:
    """把开发门禁提交的重新检测动作归一化为当前合同。"""

    if not isinstance(value, dict):
        return None
    try:
        return ApiDesignGateAction.model_validate(value).model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
        )
    except ValueError as exc:
        raise ApiDesignError(str(exc)) from exc


def find_endpoint(
    project_plan: dict[str, Any],
    api_contract_id: str,
    endpoint_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """按复合标识唯一定位 TechnicalPlan 中的 API Contract 和 Endpoint。"""

    contract = next(
        (
            item
            for item in _dict_items(project_plan.get("api_contracts"))
            if str(item.get("id") or "") == api_contract_id
        ),
        None,
    )
    if contract is None:
        raise ApiDesignError(f"TechnicalPlan 不包含 API Contract：{api_contract_id}。")
    endpoint = next(
        (
            item
            for item in _dict_items(contract.get("endpoints"))
            if str(item.get("id") or "") == endpoint_id
        ),
        None,
    )
    if endpoint is None:
        raise ApiDesignError(f"TechnicalPlan 不包含 Endpoint：{api_contract_id}/{endpoint_id}。")
    return contract, endpoint


def endpoint_api_fields(
    contract: dict[str, Any],
    endpoint: dict[str, Any],
) -> list[dict[str, Any]]:
    """枚举 Path、Query、Header、请求体和响应体中真正可映射的叶子字段。"""

    fields: list[EndpointFieldNode] = []
    for parameter in _dict_items(endpoint.get("parameters")):
        location = str(parameter.get("in") or "query")
        if location not in {"path", "query", "header"}:
            continue
        path = str(parameter.get("name") or "parameter")
        fields.append(
            EndpointFieldNode(
                id=_endpoint_node_id("request", location, path),
                side="request",
                location=location,
                path=path,
                type=_schema_type(parameter.get("schema")),
                required=location == "path" or bool(parameter.get("required")),
                description=str(parameter.get("description") or ""),
            )
        )
    schemas = contract.get("schemas") if isinstance(contract.get("schemas"), dict) else {}
    contract_id = str(contract.get("id") or "")
    request_ref = str(endpoint.get("request_schema_ref") or "").strip()
    response_ref = str(endpoint.get("response_schema_ref") or "").strip()
    if request_ref:
        fields.extend(
            _schema_leaf_fields(
                resolve_body_schema(schemas, normalize_local_schema_ref(request_ref, contract_id=contract_id)),
                schemas,
                side="request",
                location="request_body",
                required=True,
            )
        )
    if response_ref:
        fields.extend(
            _schema_leaf_fields(
                resolve_body_schema(schemas, normalize_local_schema_ref(response_ref, contract_id=contract_id)),
                schemas,
                side="response",
                location="response_body",
                required=True,
            )
        )
    return [item.model_dump(mode="json", by_alias=True) for item in _unique_endpoint_fields(fields)]


def endpoint_field_nodes(contract: dict[str, Any], endpoint: dict[str, Any]) -> list[dict[str, Any]]:
    """返回与 Endpoint 映射草稿一致的规范 Endpoint Field 节点。"""

    return endpoint_api_fields(contract, endpoint)


def initial_api_design_payload(
    workspace_root: str | Path,
    project_plan: dict[str, Any],
    api_contract_id: str,
    endpoint_id: str,
) -> dict[str, Any]:
    """构造字段来源映射工作台所需的契约和有界草稿。

    数据源目录及实时元数据由独立数据源接口读取，不能通过工作流 run
    快照返回，避免把连接目录和元数据混入工作流状态。
    """

    contract, endpoint = find_endpoint(project_plan, api_contract_id, endpoint_id)
    endpoint_nodes = endpoint_field_nodes(contract, endpoint)
    existing = read_endpoint_design(workspace_root, api_contract_id, endpoint_id, require_current=False)
    if isinstance(existing, dict) and existing.get("schemaVersion") == API_DESIGN_SCHEMA_VERSION and isinstance(existing.get("fieldMappings"), list):
        draft = {
            "apiContractId": api_contract_id,
            "endpointId": endpoint_id,
            "implementationDescription": str(existing.get("implementationDescription") or ""),
            "databaseOperation": existing.get("databaseOperation"),
            "databaseWrites": existing.get("databaseWrites", []),
            "sourceBinding": existing.get("sourceBinding"),
            "staticData": existing.get("staticData"),
            "externalApiBindings": existing.get("externalApiBindings", []),
            **({"databaseJoins": existing["databaseJoins"]} if "databaseJoins" in existing else {}),
            "databaseQuery": existing.get("databaseQuery"),
            "fieldMappings": existing.get("fieldMappings", []),
        }
    else:
        draft = {
            "apiContractId": api_contract_id,
            "endpointId": endpoint_id,
            "implementationDescription": "",
            # 尚未选择数据库来源时不写入 CRUD；选择数据库表后由工作台按 HTTP 方法初始化。
            "databaseOperation": None,
            "databaseWrites": [],
            "externalApiBindings": [],
            "databaseQuery": None,
            "fieldMappings": [
                {
                    "endpointField": _endpoint_field_snapshot(field),
                    "mappingType": "unconfigured",
                }
                for field in endpoint_nodes
            ],
        }
    status = endpoint_design_status(workspace_root, api_contract_id, endpoint_id)
    # 引用名不变时，响应类型内部仍可能增删字段。此时编辑器必须允许直接修改已有映射。
    if existing and status["designed"]:
        try:
            _validate_persisted_design(project_plan, contract, endpoint, existing)
        except ValueError as exc:
            status = {"status": "stale", "designed": False, "reason": str(exc)}
    return {
        "endpoint": {**endpoint, "apiContractId": api_contract_id},
        **({"plannedComposition": existing["composition"]} if existing and existing.get("composition") else {}),
        "endpointFields": endpoint_nodes,
        "draft": draft,
        "existingStatus": _runiu_design_status(workspace_root, status, existing),
    }


def load_database_tables(workspace_root: str | Path, source_id: str) -> dict[str, Any]:
    """按当前来源模式读取内置 SaaS 或外部 MySQL 表清单，不返回凭据。"""

    from app.services.data_sources import database_source_mode
    from app.services.managed_database_metadata import read_managed_tables

    if database_source_mode(workspace_root, source_id) == "builtin":
        return read_managed_tables(workspace_root, source_id)

    payload = _mysql_metadata(workspace_root, source_id)
    schemas = payload.get("schemas") if isinstance(payload.get("schemas"), dict) else {}
    return {
        "sourceId": source_id,
        "schema": str(payload.get("database") or ""),
        "tables": [
            {
                "name": str(item.get("table_name") or ""),
                "description": str(item.get("comment") or ""),
                # 表清单复用只读元数据中的字段结构，供添加弹窗展示字段数量。
                "columnCount": len(_dict_items(schemas.get(str(item.get("table_name") or "")))),
            }
            for item in _dict_items(payload.get("tables"))
            if str(item.get("table_name") or "").strip()
        ],
    }


def load_database_columns(workspace_root: str | Path, source_id: str, table: str) -> dict[str, Any]:
    """按当前来源模式读取真实列，内置来源由 SaaS 校验精确表归属。"""

    from app.services.data_sources import database_source_mode
    from app.services.managed_database_metadata import read_managed_columns

    if database_source_mode(workspace_root, source_id) == "builtin":
        return read_managed_columns(workspace_root, source_id, table)

    payload = _mysql_metadata(workspace_root, source_id, table=table)
    schemas = payload.get("schemas") if isinstance(payload.get("schemas"), dict) else {}
    columns = schemas.get(table, [])
    return {
        "sourceId": source_id,
        "schema": str(payload.get("database") or ""),
        # 列查询也回传完整表清单，保证 AG-UI 的下一帧不会让前端级联选择器丢失上一级选项。
        "tables": [
            {"name": str(item.get("table_name") or ""), "description": str(item.get("comment") or "")}
            for item in _dict_items(payload.get("tables"))
            if str(item.get("table_name") or "").strip()
        ],
        "table": table,
        "columns": [
            {
                "name": str(item.get("column_name") or ""),
                "type": str(item.get("column_type") or "unknown"),
                "required": str(item.get("is_nullable") or "YES") == "NO",
                "description": str(item.get("comment") or ""),
                # 仅投射数据库实际返回的约束；缺失属性保持未知，不用本地设计补写。
                **({"nullable": item["is_nullable"] == "YES"} if item.get("is_nullable") in {"YES", "NO"} else {}),
                **({"primaryKey": item["column_key"] == "PRI"} if "column_key" in item else {}),
                **({"autoIncrement": "auto_increment" in str(item["extra"]).lower()} if "extra" in item else {}),
                **({"defaultValue": item["column_default"]} if "column_default" in item else {}),
            }
            for item in _dict_items(columns)
            if str(item.get("column_name") or "").strip()
        ],
    }


def load_external_operation(
    workspace_root: str | Path,
    source_id: str,
    directory_id: str,
    operation_id: str,
) -> dict[str, Any]:
    """读取外部 API 目录中的最新 Operation Schema，不发起真实网络请求。"""

    catalog = public_catalog(workspace_root, source_id=source_id, operation_id=operation_id)
    source = next(
        (
            item.model_dump(mode="json", by_alias=True, exclude_none=True)
            for item in catalog.sources
            if item.id == source_id
        ),
        None,
    )
    if source is None or source.get("type") != "external_api":
        raise ApiDesignError("目标外部 API 数据源不存在。")
    directory = next(
        (item for item in _dict_items(source.get("directories")) if str(item.get("id") or "") == directory_id),
        None,
    )
    if directory is None:
        raise ApiDesignError("目标外部 API 目录不存在。")
    operation = next(
        (item for item in _dict_items(directory.get("operations")) if str(item.get("id") or "") == operation_id),
        None,
    )
    if operation is None:
        raise ApiDesignError("目标外部 API Operation 不存在。")
    safe_operation = _safe_external_operation(operation)
    related_key = source.get("runiuRelatedKey")
    if related_key:
        from app.services.data_sources import require_runiu_enabled
        require_runiu_enabled(workspace_root)
        fields = _runiu_operation_fields(safe_operation)
    else:
        fields = _external_operation_fields(safe_operation)
    return {
        **({"runiuRelatedKey": related_key} if related_key else {}),
        "sourceId": source_id,
        "sourceName": str(source.get("name") or source_id),
        "connection": {
            "baseUrl": source.get("baseUrl"),
            "baseUrlConfigKey": source.get("baseUrlConfigKey"),
            "timeoutMs": source.get("timeoutMs"),
            "headers": [{"name": item.get("name")} for item in _dict_items(source.get("headers"))],
        },
        "directoryId": directory_id,
        "directoryName": str(directory.get("name") or directory_id),
        "operation": safe_operation,
        "fields": fields,
    }


def _runiu_operation_fields(operation: dict[str, Any]) -> list[dict[str, Any]]:
    """只投影已登记的孺牛入参，统一 HTTP 响应不参与字段映射。"""

    request_properties = (operation.get("requestStructure") or {}).get("properties") or {}
    if not request_properties:
        raise ApiDesignError("孺牛接口至少需要一个请求字段，请先补齐接口配置。")
    operation.pop("responseStructure", None)
    # 流程字段 Key 是字面值，点号等字符也属于 Key，而非 Schema 路径分隔符。
    fields = [
        {"section": "request_body", "path": key, "type": "unknown", "required": True,
         "description": schema.get("description", "")}
        for key, schema in request_properties.items()
    ]
    return fields


def validate_runiu_design_source(workspace_root: str | Path, design: dict[str, Any]) -> None:
    """校验正式映射是否仍对应已启用的孺牛流程及当前字段契约。"""

    snapshot = runiu_snapshot(design)
    if snapshot is None:
        return
    binding = design["sourceBinding"]
    current = load_external_operation(workspace_root, binding["sourceId"], binding["directoryId"], binding["operationId"])
    previous = snapshot["details"]
    if current.get("runiuRelatedKey") != previous.get("runiuRelatedKey"):
        raise ApiDesignError("孺牛接口的关联 Key 已变化，请重新确认字段映射。")

    def signature(metadata: dict[str, Any]) -> set[tuple]:
        """比较字段身份、类型和必填性，名称和描述编辑无需重新映射。"""
        return {(field["section"], field["path"], field["type"], bool(field.get("required")))
                for field in metadata.get("fields", [])}

    if signature(previous) != signature(current):
        raise ApiDesignError("孺牛接口的请求或返回字段已变化，请重新确认字段映射。")


def _runiu_design_status(workspace_root: str | Path, status: dict[str, Any], design: dict[str, Any] | None) -> dict[str, Any]:
    """在映射详情和草稿入口展示当前孺牛配置导致的失效原因。"""
    if status["designed"] and design:
        try:
            validate_runiu_design_source(workspace_root, design)
        except ValueError as exc:
            return {"status": "stale", "designed": False, "reason": str(exc)}
    return status


def confirm_api_design(
    workspace_root: str | Path,
    project_plan: dict[str, Any],
    action: dict[str, Any],
) -> dict[str, Any]:
    """按当前 TechnicalPlan 和来源重新校验动态映射草稿并写入双文件产物。"""

    parsed = ApiDesignAction.model_validate(action)
    if parsed.action != "confirm":
        raise ApiDesignError("当前动作不是 API 设计确认。")
    contract, endpoint = find_endpoint(project_plan, parsed.api_contract_id, parsed.endpoint_id)
    draft = parsed.draft
    if not isinstance(draft, dict):
        raise ApiDesignError("API 设计草稿必须是对象。")
    if str(draft.get("apiContractId") or parsed.api_contract_id) != parsed.api_contract_id:
        raise ApiDesignError("API 设计草稿的 API Contract 标识与确认目标不一致。")
    if str(draft.get("endpointId") or parsed.endpoint_id) != parsed.endpoint_id:
        raise ApiDesignError("API 设计草稿的 Endpoint 标识与确认目标不一致。")
    endpoint_nodes = endpoint_field_nodes(contract, endpoint)
    normalized = _validate_design(
        workspace_root,
        project_plan,
        contract,
        endpoint,
        endpoint_nodes,
        draft,
    )
    design = EndpointFieldMappingDesign.model_validate(
        {
            "apiContractId": parsed.api_contract_id,
            "endpointId": parsed.endpoint_id,
            "endpointContract": endpoint,
            **normalized,
            "basedOn": [{"artifactKey": "technical-plan", "sha256": technical_plan_sha256(workspace_root)}],
            "artifactRevision": uuid4().hex,
            "confirmedAt": datetime.now(UTC),
        }
    )
    paths = write_endpoint_design(workspace_root, design)
    return {
        "status": "confirmed",
        "apiContractId": parsed.api_contract_id,
        "endpointId": parsed.endpoint_id,
        "design": design.model_dump(mode="json", by_alias=True, exclude_none=True),
        "artifacts": paths,
    }


def api_design_readiness(
    workspace_root: str | Path,
    project_plan: dict[str, Any],
    *,
    target_type: str,
    target_id: str,
    api_contract_id: str | None = None,
) -> dict[str, Any]:
    """检查页面或 Endpoint 直接依赖的当前版动态映射是否全部有效。"""

    targets = _target_endpoints(
        project_plan,
        target_type=target_type,
        target_id=target_id,
        api_contract_id=api_contract_id,
    )
    designs: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for contract, endpoint in targets:
        contract_id = str(contract.get("id") or "")
        endpoint_id = str(endpoint.get("id") or "")
        status = endpoint_design_status(workspace_root, contract_id, endpoint_id)
        if status["designed"]:
            try:
                design = read_endpoint_design(workspace_root, contract_id, endpoint_id)
                if design is None:
                    raise ApiDesignError("API 设计正式产物无法读取。")
                _validate_persisted_design(project_plan, contract, endpoint, design)
                from app.services.managed_database_metadata import validate_managed_snapshots

                # 只有已确认的校验错误会标为过期，资源繁忙异常继续交给业务节点。
                validate_managed_snapshots(workspace_root, design)
                validate_runiu_design_source(workspace_root, design)
            except (ApiDesignError, ValueError) as exc:
                status = {
                    "status": "stale",
                    "designed": False,
                    "reason": str(exc),
                }
        item = {
            "api_contract_id": contract_id,
            "endpoint_id": endpoint_id,
            "method": str(endpoint.get("method") or "API"),
            "path": str(endpoint.get("path") or endpoint_id),
            "status": status["status"],
            "designed": bool(status["designed"]),
            "reason": status["reason"],
        }
        designs.append(item)
        if not status["designed"]:
            missing.append(item)
    return {
        "ready": not missing,
        "target_type": target_type,
        "target_id": target_id,
        "api_contract_id": api_contract_id,
        "endpoint_ids": [str(endpoint.get("id") or "") for _, endpoint in targets],
        "api_designs": designs,
        "missing_api_designs": missing,
    }


def load_confirmed_endpoint_designs(
    workspace_root: str | Path,
    project_plan: dict[str, Any],
    endpoint_ids: list[str],
    *,
    api_contract_id: str | None = None,
) -> list[dict[str, Any]]:
    """为 Build 上下文加载指定 Endpoint 的已确认动态映射。"""

    result: list[dict[str, Any]] = []
    target_ids = set(endpoint_ids)
    for contract in _dict_items(project_plan.get("api_contracts")):
        contract_id = str(contract.get("id") or "")
        if api_contract_id and contract_id != api_contract_id:
            continue
        for endpoint in _dict_items(contract.get("endpoints")):
            endpoint_id = str(endpoint.get("id") or "")
            if endpoint_id not in target_ids:
                continue
            design = read_endpoint_design(workspace_root, contract_id, endpoint_id)
            if design is None:
                raise ApiDesignError(f"Endpoint {contract_id}/{endpoint_id} 缺少当前版已确认动态映射。")
            _validate_persisted_design(project_plan, contract, endpoint, design)
            from app.services.managed_database_metadata import validate_managed_snapshots

            validate_managed_snapshots(workspace_root, design)
            validate_runiu_design_source(workspace_root, design)
            result.append(design)
    found = {str(item.get("endpointId") or "") for item in result}
    missing = [endpoint_id for endpoint_id in endpoint_ids if endpoint_id not in found]
    if missing:
        raise ApiDesignError(f"TechnicalPlan 不包含 Endpoint：{', '.join(missing)}。")
    return result


def api_design_source_types(designs: list[dict[str, Any]]) -> list[str]:
    """从编排资源、字段映射、写入、外部 API 配置和查询条件中提取有序来源类型。"""

    result: list[str] = []
    for design in designs:
        for kind in composition_source_types(design):
            if kind not in result:
                result.append(kind)
        binding = design.get("sourceBinding") or {}
        if binding.get("sourceType") and binding["sourceType"] not in result:
            result.append(binding["sourceType"])
        for mapping in _dict_items(design.get("fieldMappings")):
            for source in mapping_sources(mapping):
                source_type = str(source.get("sourceType") or "")
                if source_type and source_type not in result:
                    result.append(source_type)
        # 查询树独立于字段映射，也必须参与来源类型投影。
        for condition in database_query_leaves(design.get("databaseQuery")):
            if condition.get("sourceType") == "database" and "database" not in result:
                result.append("database")
        if _dict_items(design.get("databaseWrites")) and "database" not in result:
            result.append("database")
        if _dict_items(design.get("externalApiBindings")) and "external_api" not in result:
            result.append("external_api")
    return result


def api_design_mapping_flows(designs: list[dict[str, Any]]) -> list[str]:
    """把字段、数据库写入、外部 API 配置和查询配置转成数据流表达式。"""

    flows: list[str] = []
    for design in designs:
        if design.get("composition") is not None:
            flows.append(f"编排规则：{design['implementationDescription']}")
            continue
        operation = str(design.get("databaseOperation") or "")
        if operation:
            flows.append(f"数据库操作：{operation}")
        for join in design.get("databaseJoins") or []:
            main = design["sourceBinding"]["table"]
            mode = "保留主表记录" if join["kind"] == "left" else "仅返回匹配记录"
            expressions = []
            for pair in join["keys"]:
                right = pair["right"]
                label = f"{join['table']}.{right['column']}"
                expressions.append(f"{main}.{pair['mainColumn']} = {label}")
            match = " AND ".join(expressions)
            flows.append(f"联查：{match}（{mode}）")
        query = design.get("databaseQuery")
        if isinstance(query, dict) and query.get("items"):
            flows.append(f"查询条件：{_database_query_flow(query)}")
        for write in _dict_items(design.get("databaseWrites")):
            right = write.get("right") if isinstance(write.get("right"), dict) else {}
            if right.get("kind") == "endpoint":
                value = f"接口参数 {_endpoint_field_label(right.get('endpointField'))}"
            elif right.get("kind") == "fixed":
                value = f"固定值 {right.get('value')!r}"
            else:
                value = value_rule_summary(right)
            target = f"{write.get('sourceId')}.{write.get('schema')}.{write.get('table')}.{write.get('column')}"
            if value:
                flows.append(f"{value} → {target}")
        for item in _dict_items(design.get("externalApiBindings")):
            target = _source_field_label(item.get("externalField"))
            if target:
                flows.append(f"{value_rule_summary(item.get('right'))} → {target}")
        for mapping in _dict_items(design.get("fieldMappings")):
            endpoint = _endpoint_field_label(mapping.get("endpointField"))
            mapping_type = str(mapping.get("mappingType") or "")
            if mapping_type == "value_mapping":
                flows.append(f"{value_rule_summary(mapping.get('right'))} → {endpoint}")
                continue
            if mapping_type == "business_description":
                description = mapping_business_description(mapping)
                if endpoint and description:
                    flows.append(f"{endpoint} ⇒ 业务说明：{description}")
                continue
            if mapping_type == "unconfigured" or not endpoint:
                continue
            source = " + ".join(_source_field_label(item) for item in mapping_sources(mapping))
            middle = [label for label in (source,) if label]
            endpoint_field = (
                mapping.get("endpointField")
                if isinstance(mapping.get("endpointField"), dict)
                else {}
            )
            labels = (
                [endpoint, *middle]
                if endpoint_field.get("side") == "request"
                else [*reversed(middle), endpoint]
            )
            if len(labels) > 1:
                description = mapping_business_description(mapping)
                flows.append(" → ".join(labels) + ("；业务说明：" + description if description else ""))
    return list(dict.fromkeys(flows))


def database_query_leaves(query: Any) -> list[Mapping[str, Any]]:
    """按树顺序读取查询条件叶子，不丢失重复列或参数。"""

    if not isinstance(query, Mapping):
        return []
    leaves: list[Mapping[str, Any]] = []
    for item in query.get("items", ()) if isinstance(query.get("items"), (list, tuple)) else ():
        if not isinstance(item, Mapping):
            continue
        if item.get("kind") == "condition":
            leaves.append(item)
        elif item.get("kind") == "group":
            children = item.get("items")
            if isinstance(children, (list, tuple)):
                leaves.extend(child for child in children if isinstance(child, Mapping))
    return leaves


def _database_query_flow(query: dict[str, Any]) -> str:
    """把查询树转换为保留括号的生成和验收说明。"""

    parts: list[str] = []
    for item in _dict_items(query.get("items")):
        if item.get("kind") == "group":
            parts.append(f"({_database_query_flow(item)})")
            continue
        right = item.get("right") if isinstance(item.get("right"), dict) else {}
        if right.get("kind") == "endpoint":
            endpoint = right.get("endpointField") if isinstance(right.get("endpointField"), dict) else {}
            value = f"接口参数 {endpoint.get('location')}.{endpoint.get('path')}"
        elif right.get("kind") == "fixed":
            value = f"固定值 {right.get('value')!r}"
        else:
            value = value_rule_summary(right) if right else ""
        parts.append(f"{item.get('table')}.{item.get('column')} {item.get('operator')}{' ' + value if value else ''}")
    return f" {str(query.get('join') or 'and').upper()} ".join(parts)


def api_design_business_descriptions(designs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """提取 Request/Response 字段的多行业务说明，供构建、任务规划和验收使用。"""

    descriptions: list[dict[str, Any]] = []
    for design in designs:
        for mapping in _dict_items(design.get("fieldMappings")):
            description = mapping_business_description(mapping)
            if not description:
                continue
            endpoint = mapping.get("endpointField") if isinstance(mapping.get("endpointField"), dict) else {}
            descriptions.append(
                {
                    "api_contract_id": str(design.get("apiContractId") or ""),
                    "endpoint_id": str(design.get("endpointId") or ""),
                    "path": str(endpoint.get("path") or ""),
                    "side": str(endpoint.get("side") or ""),
                    "location": str(endpoint.get("location") or ""),
                    "type": str(endpoint.get("type") or "unknown"),
                    "required": bool(endpoint.get("required")),
                    "description": description,
                    "processing_type": mapping_processing_type(mapping),
                    "source_fields": mapping_sources(mapping),
                }
            )
    return descriptions


def _validate_design(
    workspace_root: str | Path,
    project_plan: dict[str, Any],
    contract: dict[str, Any],
    endpoint: dict[str, Any],
    endpoint_nodes: list[dict[str, Any]],
    draft: dict[str, Any],
) -> dict[str, Any]:
    """校验自包含字段映射、来源真实性和必填 Endpoint 字段覆盖。"""

    if set(draft) - {"apiContractId", "endpointId", "implementationDescription", "databaseOperation", "databaseWrites", "externalApiBindings", "sourceBinding", "composition", "staticData", "databaseJoins", "databaseQuery", "fieldMappings"}:
        raise ApiDesignError("API 设计草稿必须使用当前 fieldMappings 结构。")
    if draft.get("composition") is not None:
        resources = CompositionResources.model_validate(draft["composition"])
        rules = _normalize_implementation_description(draft.get("implementationDescription"))
        if not rules:
            raise ApiDesignError("请填写编排规则。")
        if any(draft.get(key) for key in ("sourceBinding", "databaseQuery", "databaseOperation", "databaseWrites",
                                          "databaseJoins", "externalApiBindings", "staticData", "fieldMappings")):
            raise ApiDesignError("业务编排不能同时提交字段映射。")
        return {"composition": resources.model_dump(by_alias=True), "implementationDescription": rules,
                "fieldMappings": [], "sourceSnapshots": _validated_source_snapshots(workspace_root, [], composition=resources)}
    joins = parse_database_joins(draft, complete=True)
    validate_static_design(draft)
    field_mappings = _parse_field_mappings(draft.get("fieldMappings"))
    database_writes = _parse_database_writes(draft.get("databaseWrites", []))
    external_api_bindings = _parse_external_api_bindings(draft.get("externalApiBindings", []))
    query = _parse_database_query(draft.get("databaseQuery"))
    binding = TypeAdapter(SourceBinding).validate_python(draft["sourceBinding"]) if draft.get("sourceBinding") else None
    if binding is not None:
        from app.services.binding_workspace import BindingTarget, validate_binding_selection
        validate_binding_selection(workspace_root, BindingTarget.model_validate(binding.model_dump(by_alias=True)), draft)
    operation = _validate_database_contract(endpoint, field_mappings, query, database_writes, draft.get("databaseOperation"), binding)
    has_external_api_reference = bool(external_api_bindings) or (binding is not None and not isinstance(binding, DatabaseBinding)) or any(
        isinstance(mapping, SourceMapping)
        and any(isinstance(source, ExternalSourceField) for source in mapping.source_fields)
        for mapping in field_mappings
    )
    _validate_field_mappings(field_mappings, endpoint_nodes, operation, allow_unconfigured_request=has_external_api_reference)
    _validate_query_references(query, endpoint_nodes)
    _validate_database_writes(database_writes, endpoint_nodes)
    _validate_external_api_bindings(external_api_bindings, endpoint_nodes)
    implementation_description = _normalize_implementation_description(
        draft.get("implementationDescription")
    )
    snapshots = _validated_source_snapshots(workspace_root, field_mappings, _query_conditions(query), database_writes, external_api_bindings, binding, joins)
    normalized = {
        "fieldMappings": [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in field_mappings if not isinstance(item, UnconfiguredFieldMapping)],
        "databaseWrites": [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in database_writes],
        "externalApiBindings": [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in external_api_bindings],
        "sourceSnapshots": snapshots,
    }
    if joins:
        normalized["databaseJoins"] = [join.model_dump(by_alias=True) for join in joins]
    if binding is not None:
        normalized["sourceBinding"] = binding.model_dump(by_alias=True)
    if isinstance(binding, StaticBinding):
        normalized["staticData"] = draft["staticData"]
    if query is not None:
        normalized["databaseQuery"] = query.model_dump(mode="json", by_alias=True, exclude_none=True)
    if operation is not None:
        normalized["databaseOperation"] = operation
    if implementation_description is not None:
        normalized["implementationDescription"] = implementation_description
    return normalized


def _normalize_implementation_description(value: Any) -> str | None:
    """规范化 Endpoint 级实现描述；空白内容表示未填写。"""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiDesignError("API 实现描述必须是文本。")
    normalized = value.strip()
    if len(normalized) > 4000:
        raise ApiDesignError("API 实现描述不能超过 4000 个字符。")
    return normalized or None


def _parse_field_mappings(value: Any) -> list[Any]:
    """解析每个 Endpoint 字段的一条当前版自包含映射记录。"""

    if not isinstance(value, list):
        raise ApiDesignError("草稿缺少 fieldMappings 列表。")
    try:
        return [_DRAFT_FIELD_MAPPING_ADAPTER.validate_python(item) for item in value]
    except ValueError as exc:
        raise ApiDesignError(f"字段映射结构无效：{exc}") from exc


def _parse_database_query(value: Any) -> DatabaseQuery | None:
    """解析仅含一层子组的当前版查询树。"""

    if value is None:
        return None
    try:
        query = _DATABASE_QUERY_ADAPTER.validate_python(value)
    except ValueError as exc:
        raise ApiDesignError(f"数据库查询条件结构无效：{exc}") from exc
    for condition in _query_conditions(query):
        _validate_database_condition(condition)
    return query


def _parse_database_writes(value: Any) -> list[DatabaseWriteMapping]:
    """解析新增或修改操作的当前数据库写入字段列表。"""

    if not isinstance(value, list):
        raise ApiDesignError("databaseWrites 必须是列表。")
    try:
        return _DATABASE_WRITES_ADAPTER.validate_python(value)
    except ValueError as exc:
        raise ApiDesignError(f"数据库写入字段结构无效：{exc}") from exc


def _parse_external_api_bindings(value: Any) -> list[ExternalApiBinding]:
    """解析外部 API 请求目标的统一取值配置。"""

    if not isinstance(value, list):
        raise ApiDesignError("externalApiBindings 必须是列表。")
    try:
        return _EXTERNAL_API_BINDINGS_ADAPTER.validate_python(value)
    except ValueError as exc:
        raise ApiDesignError(f"外部 API 取值规则结构无效：{exc}") from exc


def _query_conditions(query: DatabaseQuery | None) -> list[DatabaseQueryCondition]:
    """按顺序展开顶层和一层子组的查询条件。"""

    if query is None:
        return []
    return [condition for item in query.items for condition in (item.items if isinstance(item, DatabaseQuerySubgroup) else [item])]


def _validate_query_references(query: DatabaseQuery | None, endpoint_nodes: list[dict[str, Any]]) -> None:
    """要求每个接口参数右值精确引用当前请求字段快照。"""

    for condition in _query_conditions(query):
        # 取值规则统一核对请求参数身份、类型和必填要求，说明文案不参与匹配。
        _validate_value_rule(condition.right, endpoint_nodes, condition.type, condition.operator)
        if not isinstance(condition.right, EndpointQueryRight):
            continue
        if condition.operator not in _allowed_filter_operators(condition.right.endpoint_field.type, condition.type):
            raise ApiDesignError(f"查询运算符与接口参数或数据库列类型不兼容：{condition.column}。")
        source = DatabaseSourceField(sourceId=condition.source_id, schema=condition.schema_name, table=condition.table, column=condition.column, type=condition.type, usage="read")
        if not _source_types_compatible(condition.right.endpoint_field.type, source, condition.operator):
            raise ApiDesignError(f"查询接口参数与数据库列类型不兼容：{condition.column}。")


def _validate_database_writes(writes: list[DatabaseWriteMapping], endpoint_nodes: list[dict[str, Any]]) -> None:
    """校验目标列唯一性、接口参数身份及写入值类型。"""

    target_columns: set[tuple[str, str, str, str]] = set()
    table_identities: set[tuple[str, str, str]] = set()
    for write in writes:
        table_identity = (write.source_id, write.schema_name, write.table)
        table_identities.add(table_identity)
        target = (*table_identity, write.column)
        if target in target_columns:
            raise ApiDesignError(f"数据库写入目标列重复：{write.table}.{write.column}。")
        target_columns.add(target)
        _validate_value_rule(write.right, endpoint_nodes, write.type)
        if isinstance(write.right, EndpointQueryRight):
            parameter = write.right.endpoint_field
            target_column = DatabaseSourceField(
                sourceId=write.source_id,
                schema=write.schema_name,
                table=write.table,
                column=write.column,
                type=write.type,
                usage="write",
            )
            if not _mapping_types_compatible(parameter.type, target_column):
                raise ApiDesignError(f"接口参数与数据库写入列类型不兼容：{write.table}.{write.column}。")
        elif isinstance(write.right, FixedQueryRight):
            if not _fixed_scalar_valid(write.right.value, write.type):
                raise ApiDesignError(f"固定写入值与数据库字段类型不兼容：{write.table}.{write.column}。")
    if len(table_identities) > 1:
        raise ApiDesignError("同一数据库操作的写入字段必须来自同一张数据表。")


def _validate_external_api_bindings(
    bindings: list[ExternalApiBinding],
    endpoint_nodes: list[dict[str, Any]],
) -> None:
    """校验外部请求目标唯一性、依赖快照和值类型。"""

    seen = set()
    for item in bindings:
        field = item.external_field
        identity = (field.source_id, field.directory_id, field.operation_id, field.section, field.path)
        if identity in seen:
            raise ApiDesignError(f"外部 API 请求字段重复配置：{field.section}.{field.path}。")
        seen.add(identity)
        _validate_value_rule(item.right, endpoint_nodes, field.type)
        if isinstance(item.right, EndpointQueryRight) and not _types_compatible(item.right.endpoint_field.type, field.type):
            raise ApiDesignError(f"接口参数与外部 API 参数类型不兼容：{field.path}。")


def _validate_value_rule(right: Any, endpoint_nodes: list[dict[str, Any]], target_type: str, operator: str | None = None) -> None:
    """校验所有赋值位置的依赖和固定值，转换输出由已确认规则约束。"""
    try:
        validate_value_references(right, endpoint_nodes)
    except ValueError as exc:
        raise ApiDesignError(str(exc)) from exc
    if isinstance(right, FixedQueryRight):
        value = right.value
        values = value if operator in {"in", "not_in", "between", "not_between"} and isinstance(value, list) else [value]
        if operator in {"in", "not_in", "between", "not_between"} and (not isinstance(value, list) or not value or operator in {"between", "not_between"} and len(value) != 2):
            raise ApiDesignError("查询固定值必须符合集合或区间形态。")
        if not all(_fixed_scalar_valid(item, target_type) for item in values):
            raise ApiDesignError("固定值与目标字段类型不兼容。")
        if operator in {"between", "not_between"} and values[0] > values[1]:
            raise ApiDesignError("查询固定区间上下界倒置。")


def _fixed_scalar_valid(value: Any, column_type: str) -> bool:
    """判断固定写入值是否符合数据库列的基础类型。"""

    family = _type_family(column_type)
    if family == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if family == "boolean":
        return isinstance(value, bool)
    if family in {"string", "temporal"}:
        return isinstance(value, str) and bool(value.strip())
    if family == "array":
        element_type = _array_element_family(column_type)
        return isinstance(value, list) and (element_type == "unknown" or all(_fixed_scalar_valid(item, element_type) for item in value))
    if family == "object":
        return isinstance(value, dict)
    return value is not None and not isinstance(value, (list, dict))


def _validate_database_condition(condition: DatabaseQueryCondition) -> None:
    """校验条件的列类型、运算符和固定右值。"""

    family = _type_family(condition.type)
    allowed = {"eq", "ne", "is_null", "is_not_null"}
    if family in {"number", "temporal"}:
        allowed.update({"gt", "gte", "lt", "lte", "between", "not_between", "in", "not_in"})
    if family == "string":
        allowed.update({"contains", "not_contains", "starts_with", "ends_with", "in", "not_in"})
    if condition.operator not in allowed:
        raise ApiDesignError(f"数据库字段 {condition.table}.{condition.column} 不支持查询运算符 {condition.operator}。")
    if condition.operator in {"is_null", "is_not_null"}:
        return
    if isinstance(condition.right, (EndpointQueryRight, BusinessQueryRight)):
        return
    if not isinstance(condition.right, FixedQueryRight):
        raise ApiDesignError("查询条件缺少右值。")

    def scalar_valid(item: Any) -> bool:
        """判断一个固定值是否属于列类型族。"""

        if family == "number":
            return isinstance(item, (int, float)) and not isinstance(item, bool)
        if family == "boolean":
            return isinstance(item, bool)
        if family in {"string", "temporal"}:
            return isinstance(item, str) and bool(item.strip())
        return item is not None and not isinstance(item, (list, dict))

    value = condition.right.value
    values = value if isinstance(value, list) else [value]
    if not all(scalar_valid(item) for item in values):
        raise ApiDesignError(f"固定条件值与数据库字段类型不兼容：{condition.table}.{condition.column}。")
    if condition.operator in {"between", "not_between"}:
        lower, upper = values
        if lower > upper:
            raise ApiDesignError(f"固定条件区间上下界倒置：{condition.table}.{condition.column}。")


def _default_database_operation(method: Any) -> str | None:
    """按 HTTP 方法生成数据库操作初值，未知方法交给用户选择。"""

    value = str(method or "").upper()
    return {"POST": "insert", "GET": "select", "HEAD": "select", "PUT": "update", "PATCH": "update", "DELETE": "delete"}.get(value)


def _validate_database_contract(
    endpoint: dict[str, Any],
    mappings: list[Any],
    query: DatabaseQuery | None,
    database_writes: list[DatabaseWriteMapping],
    requested: Any,
    binding: Any = None,
) -> str | None:
    """校验单一 CRUD 操作、字段分区和危险的空条件写操作。"""

    database_sources = [
        source
        for mapping in mappings
        if isinstance(mapping, SourceMapping)
        for source in mapping.source_fields
        if isinstance(source, DatabaseSourceField)
    ]
    has_database = bool(database_sources or query or database_writes or isinstance(binding, DatabaseBinding))
    operation = str(requested or "")
    if not has_database:
        if operation:
            raise ApiDesignError("没有数据库映射时不能指定 databaseOperation。")
        return None
    if operation not in {"insert", "select", "update", "delete"}:
        raise ApiDesignError("数据库映射必须指定 insert/select/update/delete 操作。")
    if operation == "insert" and query:
        raise ApiDesignError("新增操作不能包含查询条件。")
    if operation in {"select", "delete"} and database_writes:
        raise ApiDesignError(f"{operation} 操作不能包含 databaseWrites。")
    if operation in {"insert", "update"} and any(source.usage == "write" for source in database_sources):
        raise ApiDesignError("数据库写入字段必须使用 databaseWrites 配置。")
    filters = len(_query_conditions(query))
    writes = len(database_writes)
    if operation == "insert" and writes == 0:
        raise ApiDesignError("新增操作至少需要一个写入字段。")
    if operation == "update" and (filters == 0 or writes == 0):
        raise ApiDesignError("修改操作至少需要查询条件和写入字段。")
    if operation == "delete" and filters == 0:
        raise ApiDesignError("删除操作至少需要一个查询条件。")
    if operation == "update" and database_writes:
        targets = {(write.source_id, write.schema_name, write.table) for write in database_writes}
        query_targets = {(condition.source_id, condition.schema_name, condition.table) for condition in _query_conditions(query)}
        if query_targets and targets != query_targets:
            raise ApiDesignError("修改操作的查询条件和写入字段必须来自同一张数据表。")
    return operation


def _validate_persisted_design(
    project_plan: dict[str, Any],
    contract: dict[str, Any],
    endpoint: dict[str, Any],
    design: dict[str, Any],
) -> None:
    """重新校验已确认产物的当前字段映射，防止手工残缺产物进入 Build。"""

    validate_static_design(design)
    reason = endpoint_change_reason(design["endpointContract"], endpoint)
    if reason:
        raise ApiDesignError(reason)
    if design.get("composition") is not None:
        # 编排规则覆盖整个接口，契约变更仍由上方检查阻断。
        if not str(design.get("implementationDescription") or "").strip():
            raise ApiDesignError("请填写编排规则。")
        return
    field_mappings = _parse_confirmed_field_mappings(design.get("fieldMappings"))
    database_writes = _parse_database_writes(design.get("databaseWrites"))
    external_api_bindings = _parse_external_api_bindings(design.get("externalApiBindings", []))
    query = _parse_database_query(design.get("databaseQuery"))
    binding = TypeAdapter(SourceBinding).validate_python(design["sourceBinding"]) if design.get("sourceBinding") else None
    operation = _validate_database_contract(endpoint, field_mappings, query, database_writes, design.get("databaseOperation"), binding)
    current_endpoint_nodes = endpoint_field_nodes(contract, endpoint)
    has_external_api_reference = bool(external_api_bindings) or (binding is not None and not isinstance(binding, DatabaseBinding)) or any(
        isinstance(mapping, SourceMapping)
        and any(isinstance(source, ExternalSourceField) for source in mapping.source_fields)
        for mapping in field_mappings
    )
    _validate_field_mappings(field_mappings, current_endpoint_nodes, operation, allow_unconfigured_request=has_external_api_reference)
    _validate_query_references(query, current_endpoint_nodes)
    _validate_database_writes(database_writes, current_endpoint_nodes)
    _validate_external_api_bindings(external_api_bindings, current_endpoint_nodes)


def _validate_field_mappings(
    mappings: list[Any],
    endpoint_nodes: list[dict[str, Any]],
    operation: str | None = None,
    *,
    allow_unconfigured_request: bool = False,
) -> None:
    """校验字段唯一性、Endpoint 快照、来源方向和类型兼容性。"""

    expected = {
        _endpoint_field_key(item): _endpoint_field_snapshot(item)
        for item in endpoint_nodes
    }
    actual = {}
    for mapping in mappings:
        endpoint_payload = mapping.endpoint_field.model_dump(mode="json", by_alias=True)
        key = _endpoint_field_key(endpoint_payload)
        if key in actual:
            raise ApiDesignError(f"字段 {key[2]} 重复配置了映射。")
        actual[key] = endpoint_payload
    reason = mapping_field_changes(expected, actual, allow_unmapped_requests=operation is not None or allow_unconfigured_request)
    if reason:
        raise ApiDesignError(reason)
    for mapping in mappings:
        endpoint = mapping.endpoint_field
        if isinstance(mapping, UnconfiguredFieldMapping):
            if (operation is not None or allow_unconfigured_request) and endpoint.side == "request":
                continue
            raise ApiDesignError(f"Endpoint 字段尚未配置映射：{endpoint.path}。")
        if isinstance(mapping, BusinessDescriptionFieldMapping):
            continue
        if isinstance(mapping, ValueFieldMapping):
            _validate_value_rule(mapping.right, endpoint_nodes, endpoint.type)
            if isinstance(mapping.right, EndpointQueryRight) and not _types_compatible(mapping.right.endpoint_field.type, endpoint.type):
                raise ApiDesignError("直接取值与目标字段类型不兼容。")
            continue
        if isinstance(mapping, SourceMapping):
            if endpoint.side == "request":
                raise ApiDesignError("请求目标应使用 databaseWrites 或 externalApiBindings 配置。")
            if mapping.processing_type != "direct":
                _validate_value_rule(BusinessQueryRight(origin="business", endpointFields=mapping.endpoint_fields, builtinFields=mapping.builtin_fields,
                    businessDescription=mapping.business_description), endpoint_nodes, endpoint.type)
            try:
                validate_unique_sources([item.model_dump(by_alias=True) for item in mapping.source_fields])
            except ValueError as exc:
                raise ApiDesignError(str(exc)) from exc
            for source_field in mapping.source_fields:
                if mapping.processing_type == "direct" and not _source_types_compatible(endpoint.type, source_field):
                    raise ApiDesignError(f"Endpoint 与数据源字段类型不兼容：{endpoint.path}。")
                _validate_source_for_endpoint(endpoint, source_field, operation)


def _parse_confirmed_field_mappings(value: Any) -> list[ConfirmedFieldMapping]:
    """解析正式产物中的映射并拒绝草稿状态或旧中转结构。"""

    if not isinstance(value, list):
        raise ApiDesignError("正式 API 设计缺少 fieldMappings 列表。")
    try:
        return [_CONFIRMED_FIELD_MAPPING_ADAPTER.validate_python(item) for item in value]
    except ValueError as exc:
        raise ApiDesignError(f"正式字段映射结构无效：{exc}") from exc


def _validate_source_for_endpoint(endpoint: Any, source_field: Any, operation: str | None = None) -> None:
    """按 Endpoint 方向校验外部字段区段和数据库字段用途。"""

    if isinstance(source_field, ExternalSourceField):
        if endpoint.side == "request" and source_field.section == "response_body":
            raise ApiDesignError("Request Endpoint 字段不能映射到外部 API 响应字段。")
        if endpoint.side == "response" and source_field.section != "response_body":
            raise ApiDesignError("Response Endpoint 字段只能映射外部 API 响应字段。")
        return
    if not isinstance(source_field, DatabaseSourceField):
        return
    if endpoint.side == "request":
        raise ApiDesignError("请求参数写入数据库时必须通过 databaseWrites 选择目标列和值来源。")
    if endpoint.side == "response" and source_field.usage != "read":
        raise ApiDesignError(
            f"响应映射中的数据库字段 {source_field.table}.{source_field.column} 必须使用 read。"
        )


def _allowed_filter_operators(endpoint_type: str, source_type: str) -> set[str]:
    """根据 Endpoint 和数据库列类型计算后端允许的查询运算符。"""

    endpoint_family = _type_family(endpoint_type)
    source_family = _type_family(source_type)
    value_family = _array_element_family(endpoint_type) if endpoint_family == "array" else endpoint_family
    if value_family == "unknown":
        value_family = source_family
    if value_family == "string" and source_family == "temporal":
        # JSON 日期时间字段以字符串传输，比较运算仍按数据库时间列处理。
        value_family = "temporal"
    allowed = {"eq", "ne"}
    if value_family in {"number", "temporal"}:
        allowed.update({"gt", "gte", "lt", "lte"})
    if value_family == "string":
        allowed.update({"contains", "not_contains", "starts_with", "ends_with"})
    if endpoint_family == "array" and source_family != "array":
        allowed.update({"in", "not_in"})
        if value_family in {"number", "temporal"}:
            allowed.update({"between", "not_between"})
    return allowed


def _array_element_family(value: str) -> str:
    """从常见数组类型表示中提取元素类型族。"""

    normalized = str(value or "").strip().lower()
    for prefix in ("array<", "list<"):
        if normalized.startswith(prefix) and normalized.endswith(">"):
            return _type_family(normalized[len(prefix):-1])
    if normalized.endswith("[]"):
        return _type_family(normalized[:-2])
    return "unknown"


def _source_types_compatible(endpoint_type: str, source_field: Any, operator: str | None = None) -> bool:
    """兼容普通直接映射与数组查询条件的元素类型校验。"""

    if isinstance(source_field, DatabaseSourceField) and operator in {
        "in", "not_in", "between", "not_between"
    }:
        if _type_family(endpoint_type) != "array":
            return False
        return _mapping_types_compatible(_array_element_family(endpoint_type), source_field)
    return _mapping_types_compatible(endpoint_type, source_field)


def _mapping_types_compatible(endpoint_type: str, source_field: Any) -> bool:
    """只在数据库映射边界允许 JSON 字符串承载 SQL 日期时间值。"""

    if _types_compatible(endpoint_type, source_field.type):
        return True
    return (
        isinstance(source_field, DatabaseSourceField)
        and _type_family(endpoint_type) == "string"
        and _type_family(source_field.type) == "temporal"
    )


def _validated_source_snapshots(
    workspace_root: str | Path,
    mappings: list[Any],
    conditions: list[DatabaseQueryCondition] | None = None,
    database_writes: list[DatabaseWriteMapping] | None = None,
    external_api_bindings: list[ExternalApiBinding] | None = None,
    binding: Any = None,
    joins: list[DatabaseJoin] | None = None,
    composition: CompositionResources | None = None,
) -> list[dict[str, Any]]:
    """重新读取字段、写入、外部 API 固定值和查询引用并形成无凭据快照。"""

    source_fields = [
        source_field
        for mapping in mappings
        if isinstance(mapping, SourceMapping)
        for source_field in mapping.source_fields
    ]
    database_refs: defaultdict[tuple[str, str], list[DatabaseSourceField | DatabaseQueryCondition]] = defaultdict(list)
    external_refs: defaultdict[tuple[str, str, str], list[ExternalSourceField]] = defaultdict(list)
    if composition is not None:
        for resource in composition.tables:
            database_refs[(resource.source_id, resource.table)] = []
        for operation_ref in composition.operations:
            external_refs[(operation_ref.source_id, operation_ref.directory_id, operation_ref.operation_id)] = []
    if isinstance(binding, DatabaseBinding):
        database_refs[(binding.source_id, binding.table)] = []
        for join in joins or []:
            database_refs[(binding.source_id, join.table)] = []
    elif binding is not None and not isinstance(binding, StaticBinding):
        external_refs[(binding.source_id, binding.directory_id, binding.operation_id)] = []
    for source_field in source_fields:
        if isinstance(source_field, DatabaseSourceField):
            database_refs[(source_field.source_id, source_field.table)].append(source_field)
        elif isinstance(source_field, ExternalSourceField):
            external_refs[
                (source_field.source_id, source_field.directory_id, source_field.operation_id)
            ].append(source_field)
    for item in external_api_bindings or []:
        field = item.external_field
        external_refs[(field.source_id, field.directory_id, field.operation_id)].append(field)
    for condition in conditions or []:
        database_refs[(condition.source_id, condition.table)].append(condition)
    for write in database_writes or []:
        database_refs[(write.source_id, write.table)].append(
            DatabaseSourceField(
                sourceId=write.source_id,
                schema=write.schema_name,
                table=write.table,
                column=write.column,
                type=write.type,
                usage="write",
                description=write.description,
            )
        )
    snapshots: list[dict[str, Any]] = []
    join_types: dict[tuple[str, str], str] = {}
    for (source_id, table), refs in sorted(database_refs.items()):
        metadata = load_database_columns(workspace_root, source_id, table)
        actual_schema = str(metadata.get("schema") or metadata.get("database") or "")
        if isinstance(binding, DatabaseBinding) and binding.source_id == source_id and binding.table == table and binding.schema_name != actual_schema:
            raise ApiDesignError("数据库表绑定与当前来源的 Schema 不一致，请重新选择。")
        columns = {str(item.get("name") or ""): item for item in _dict_items(metadata.get("columns"))}
        if composition is not None and not columns:
            raise ApiDesignError(f"编排引用的数据表 {table} 不存在或未返回字段。")
        for join in joins or []:
            if table not in (binding.table, join.table):
                continue
            for pair in join.keys:
                key = pair.main_column if table == binding.table else pair.right.column
                if actual_schema != binding.schema_name or key not in columns:
                    raise ApiDesignError(f"关联字段已失效：{table}.{key}。")
                join_types[(table, key)] = columns[key]["type"]
                refs.append(DatabaseSourceField(sourceId=source_id, schema=actual_schema, table=table,
                                                column=key, type=join_types[(table, key)]))
        for ref in refs:
            if (actual_schema or metadata.get("managedDatasourceKey")) and ref.schema_name != actual_schema:
                raise ApiDesignError(f"数据库字段 Schema 与实时元数据不一致：{ref.schema_name}.{ref.table}。")
            actual = columns.get(ref.column)
            if actual is None:
                raise ApiDesignError(f"数据库表 {table} 不包含确认字段：{ref.column}。")
            if not _types_compatible(ref.type, str(actual.get("type") or "unknown")):
                raise ApiDesignError(f"数据库字段类型与草稿不一致：{table}.{ref.column}。")
        snapshots.append(
            {
                "sourceType": "database",
                "sourceId": source_id,
                "name": _database_source_display_name(workspace_root, source_id),
                "details": _project_database_snapshot(metadata, refs, selected_table=table if composition else None),
            }
        )
    for join in joins or []:
        for pair in join.keys:
            left_type = join_types[(binding.table, pair.main_column)]
            if not _types_compatible(left_type, join_types[(join.table, pair.right.column)]):
                raise ApiDesignError(f"主表与 {join.table} 的关联字段类型不兼容。")
    for (source_id, directory_id, operation_id), refs in sorted(external_refs.items()):
        operation = load_external_operation(workspace_root, source_id, directory_id, operation_id)
        available = {
            (str(item.get("section") or ""), str(item.get("path") or "")): item
            for item in _dict_items(operation.get("fields"))
        }
        configured = {(item.external_field.section, item.external_field.path): item for item in external_api_bindings or [] if (item.external_field.source_id, item.external_field.directory_id, item.external_field.operation_id) == (source_id, directory_id, operation_id)}
        if operation.get("runiuRelatedKey"):
            # 正式确认和重新校验均禁止重复使用入参或以固定值替代。
            used = set()
            for item in configured.values():
                if item.right.kind != "endpoint":
                    raise ApiDesignError("孺牛请求字段必须绑定接口请求参数。")
                field = item.right.endpoint_field
                identity = (field.location, field.path)
                if identity in used:
                    raise ApiDesignError("孺牛请求字段必须与接口请求参数一一对应。")
                used.add(identity)
        for identity, actual in available.items():
            if composition is None and actual.get("required") and identity[0] != "response_body":
                item = configured.get(identity)
                if item is None:
                    raise ApiDesignError(f"外部接口必填字段尚未映射：{identity[0]}.{identity[1]}。")
        for ref in refs:
            actual = available.get((ref.section, ref.path))
            if actual is None:
                raise ApiDesignError(f"外部 Operation 不包含确认字段：{ref.section}.{ref.path}。")
            if not _types_compatible(ref.type, str(actual.get("type") or "unknown")):
                raise ApiDesignError(f"外部 Operation 字段类型与草稿不一致：{ref.section}.{ref.path}。")
        connection = operation.get("connection") if isinstance(operation.get("connection"), dict) else {}
        safe_connection = {
            "baseUrl": connection.get("baseUrl"),
            "baseUrlConfigKey": connection.get("baseUrlConfigKey"),
            "timeoutMs": connection.get("timeoutMs"),
            "headers": [
                {"name": item.get("name")}
                for item in _dict_items(connection.get("headers"))
                if str(item.get("name") or "").strip()
            ],
        }
        snapshots.append(
            {
                "sourceType": "external_api",
                "sourceId": source_id,
                "name": str(operation.get("sourceName") or source_id),
                "details": _project_external_snapshot(operation, safe_connection),
            }
        )
    return snapshots


def _database_source_display_name(workspace_root: str | Path, source_id: str) -> str:
    """读取数据库数据源的业务名称，避免正式快照暴露内部标识。"""

    try:
        catalog = public_catalog(workspace_root, source_id=source_id)
    except DataSourceError:
        # 元数据校验已经完成时，目录读取失败不应把内部 ID 写入用户可读快照。
        return "数据库"
    source = next((item for item in catalog.sources if item.id == source_id), None)
    name = str(source.name or "").strip() if source is not None else ""
    return name if name and name != source_id else "数据库"


def _project_database_snapshot(
    metadata: dict[str, Any],
    refs: list[DatabaseSourceField | DatabaseQueryCondition],
    *, selected_table: str | None = None,
) -> dict[str, Any]:
    """普通映射只保存引用列，业务编排保存所选表的完整列结构。"""

    selected_columns = {ref.column for ref in refs}
    selected_tables = {selected_table} if selected_table else {ref.table for ref in refs}
    projected = dict(metadata)
    if isinstance(metadata.get("columns"), list):
        projected["columns"] = [
            item
            for item in _dict_items(metadata.get("columns"))
            if selected_table or str(item.get("name") or item.get("column_name") or "") in selected_columns
        ]
    schemas = metadata.get("schemas")
    if isinstance(schemas, dict):
        projected["schemas"] = {
            table: [
                item
                for item in _dict_items(columns)
                if selected_table or str(item.get("name") or item.get("column_name") or "") in selected_columns
            ]
            for table, columns in schemas.items()
            if isinstance(columns, list)
            and table in selected_tables
        }
    tables = metadata.get("tables")
    if isinstance(tables, list):
        projected["tables"] = [
            item
            for item in _dict_items(tables)
            if str(item.get("table_name") or item.get("name") or "") in selected_tables
        ]
    return projected


def _project_external_snapshot(
    operation: dict[str, Any],
    safe_connection: dict[str, Any],
) -> dict[str, Any]:
    """保留当前 Operation 的完整结构，映射仅决定调用时的取值。"""

    raw_operation = operation.get("operation")
    if not isinstance(raw_operation, dict):
        raise ApiDesignError("外部 API 缺少完整 Operation 定义。")
    return {
        "connection": deepcopy(safe_connection),
        **{
            key: deepcopy(value)
            for key, value in operation.items()
            if key not in {"fields", "connection", "operation"}
        },
        "fields": deepcopy(_dict_items(operation.get("fields"))),
        "operation": _safe_external_operation(raw_operation),
    }


def _safe_external_operation(operation: dict[str, Any]) -> dict[str, Any]:
    """保留完整结构及 Header 元数据，排除样例和取值信息。"""

    safe = {
        key: deepcopy(value)
        for key, value in operation.items()
        if key not in {"requestSample", "responseSample", "headers"}
    }
    safe["headers"] = [
        {
            "name": item.get("name"),
            "type": item.get("type"),
            "required": bool(item.get("required")),
            "description": str(item.get("description") or ""),
        }
        for item in _dict_items(operation.get("headers"))
        if str(item.get("name") or "").strip()
    ]
    return safe


def _mysql_metadata(workspace_root: str | Path, source_id: str, *, table: str | None = None) -> dict[str, Any]:
    """解析内部凭据并调用既有只读 MySQL 元数据工具。"""

    try:
        config = resolve_database_config(workspace_root, source_id)
        raw = mysql_table_info(
            host=config["host"],
            port=config["port"],
            user=config["user"],
            password=config["password"],
            database=config["database"],
            table_name=table,
        )
        payload = json.loads(raw)
    except (DataSourceError, json.JSONDecodeError) as exc:
        raise ApiDesignError(str(exc)) from exc
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise ApiDesignError(str(payload.get("error") or "数据库元数据读取失败。"))
    if payload.get("database_exists") is False:
        raise ApiDesignError("MySQL 的目标 Schema 不存在。")
    return payload


def _external_operation_fields(operation: dict[str, Any]) -> list[dict[str, Any]]:
    """枚举外部 Operation 的 Path、Query、Header 与请求响应叶子字段。"""

    result: list[dict[str, Any]] = []
    for source_key, section in (("pathParameters", "path"), ("queryParameters", "query")):
        for parameter in _dict_items(operation.get(source_key)):
            result.append(
                {
                    "section": section,
                    "path": str(parameter.get("name") or ""),
                    "type": str(parameter.get("type") or "unknown"),
                    "required": bool(parameter.get("required")),
                    "description": str(parameter.get("description") or ""),
                }
            )
    for header in _dict_items(operation.get("headers")):
        result.append(
            {
                "section": "header",
                "path": str(header.get("name") or ""),
                "type": str(header.get("type") or "unknown"),
                "required": bool(header.get("required")),
                "description": str(header.get("description") or ""),
            }
        )
    for source_key, section in (("requestStructure", "request_body"), ("responseStructure", "response_body")):
        result.extend(_json_structure_leaf_fields(operation.get(source_key), section=section))
    return [item for item in result if item["path"]]


def _schema_leaf_fields(
    schema: Any,
    schemas: dict[str, Any],
    *,
    side: str,
    location: str,
    prefix: str = "",
    required: bool = True,
    visited_refs: frozenset[str] = frozenset(),
) -> list[EndpointFieldNode]:
    """递归展开本地 Schema，只返回叶子字段并正确传播 required。"""

    if not isinstance(schema, dict):
        return []
    schema = resolve_mapping_schema(schema, schemas, visited_refs)
    if not schema:
        return []
    alternatives = schema.get("oneOf") or schema.get("anyOf")
    if isinstance(alternatives, list) and alternatives:
        # 同一路径只显示一次。分支独有的字段不能作为整个请求的必填项。
        grouped: dict[str, list[EndpointFieldNode]] = {}
        nullable = sum(branch.get("type") == "null" for branch in alternatives)
        for branch in alternatives:
            if branch.get("type") == "null":
                continue
            for field in _schema_leaf_fields(branch, schemas, side=side, location=location, prefix=prefix,
                    required=required, visited_refs=visited_refs):
                grouped.setdefault(field.path, []).append(field)
        result = []
        for path, fields in grouped.items():
            # 必填且可空的标量仍需传键，父对象为 null 时其子字段可不出现。
            matches = len(fields) + (nullable if path == prefix else 0)
            result.append(fields[0].model_copy(update={
                "type": "|".join(dict.fromkeys(item.type for item in fields)),
                "required": matches == len(alternatives) and all(item.required for item in fields)
                and (path == prefix or not schema.get("nullable")),
                "description": fields[0].description or (str(schema.get("description") or "") if path == prefix else ""),
            }))
        return result
    # 可空容器可以整体为 null，子字段无需总是提交，标量本身仍按父对象的必填声明处理。
    children_required = required and not schema.get("nullable")
    types = schema.get("type") if isinstance(schema.get("type"), list) else [schema.get("type")]
    if "array" in types:
        return _schema_leaf_fields(
            schema.get("items"),
            schemas,
            side=side,
            location=location,
            prefix=f"{prefix}[]",
            required=children_required,
            visited_refs=visited_refs,
        )
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    if properties:
        required_names = {str(item) for item in schema.get("required") or [] if str(item).strip()}
        result: list[EndpointFieldNode] = []
        for name, child in properties.items():
            child_path = f"{prefix}.{name}" if prefix else str(name)
            result.extend(
                _schema_leaf_fields(
                    child,
                    schemas,
                    side=side,
                    location=location,
                    prefix=child_path,
                    required=children_required and str(name) in required_names,
                    visited_refs=visited_refs,
                )
            )
        return result
    if not prefix:
        return []
    return [
        EndpointFieldNode(
            id=_endpoint_node_id(side, location, prefix),
            side=side,
            location=location,
            path=prefix,
            type=_schema_type(schema),
            required=required,
            description=str(schema.get("description") or ""),
        )
    ]


def _json_structure_leaf_fields(schema: Any, *, section: str, prefix: str = "") -> list[dict[str, Any]]:
    """递归展开外部 API 标准化 JSON 结构，只返回叶子字段。"""

    if not isinstance(schema, dict):
        return []
    types = schema.get("type") if isinstance(schema.get("type"), list) else [schema.get("type")]
    if "array" in types:
        return _json_structure_leaf_fields(schema.get("items"), section=section, prefix=f"{prefix}[]")
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    if properties:
        result: list[dict[str, Any]] = []
        for name, child in properties.items():
            child_path = f"{prefix}.{name}" if prefix else str(name)
            result.extend(_json_structure_leaf_fields(child, section=section, prefix=child_path))
        return result
    if not prefix:
        return []
    return [
        {
            "section": section,
            "path": prefix,
            "type": _schema_type(schema),
            "required": False,
            "description": str(schema.get("description") or ""),
        }
    ]


def _target_endpoints(
    project_plan: dict[str, Any],
    *,
    target_type: str,
    target_id: str,
    api_contract_id: str | None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """解析应用、页面或单 Endpoint 对应的当前 TechnicalPlan 接口集合。"""

    if target_type == "application":
        return [
            (contract, endpoint)
            for contract in _dict_items(project_plan.get("api_contracts"))
            for endpoint in _dict_items(contract.get("endpoints"))
        ]
    if target_type == "endpoint":
        return [find_endpoint(project_plan, str(api_contract_id or ""), target_id)]
    if target_type != "page":
        raise ApiDesignError(f"不支持的开发目标类型：{target_type}。")
    page = next(
        (
            item
            for item in project_plan_page_records(project_plan)
            if str(item.get("pageId") or item.get("id") or "") == target_id
        ),
        None,
    )
    if page is None:
        raise ApiDesignError(f"TechnicalPlan 不包含页面：{target_id}。")
    implementation = next(
        (
            item
            for item in _dict_items(project_plan.get("page_implementation_contracts"))
            if str(item.get("pageId") or "") == target_id
        ),
        None,
    )
    if implementation is not None:
        endpoint_ids = {str(item).strip() for item in implementation.get("requiredEndpointIds") or [] if str(item).strip()}
    else:
        references = page.get("references") if isinstance(page.get("references"), dict) else {}
        endpoint_ids = {
            str(item.get("endpoint_id") or "")
            for item in _dict_items(references.get("endpoint_dependencies"))
            if str(item.get("endpoint_id") or "").strip()
        }
    matches = [
        (contract, endpoint)
        for contract in _dict_items(project_plan.get("api_contracts"))
        for endpoint in _dict_items(contract.get("endpoints"))
        if str(endpoint.get("id") or "") in endpoint_ids
    ]
    found = {str(endpoint.get("id") or "") for _, endpoint in matches}
    missing = sorted(endpoint_ids - found)
    if missing:
        raise ApiDesignError(f"页面引用了不存在的 Endpoint：{', '.join(missing)}。")
    return matches


def _endpoint_node_id(side: str, location: str, path: str) -> str:
    """为契约字段生成稳定、不可篡改的节点 ID。"""

    return f"endpoint:{side}:{location}:{path}"


def _endpoint_field_key(value: dict[str, Any]) -> tuple[str, str, str]:
    """生成 Endpoint 字段的语义唯一键。"""

    return (str(value.get("side") or ""), str(value.get("location") or ""), str(value.get("path") or ""))


def _unique_endpoint_fields(fields: list[EndpointFieldNode]) -> list[EndpointFieldNode]:
    """按字段身份保留首次出现项，消除 Schema 展开重复叶子。"""

    result: list[EndpointFieldNode] = []
    seen: set[tuple[str, str, str]] = set()
    for field in fields:
        key = (field.side, field.location, field.path)
        if key not in seen:
            seen.add(key)
            result.append(field)
    return result


def _schema_type(schema: Any) -> str:
    """读取 JSON Schema 类型，并把联合类型转换为稳定文本。"""

    if not isinstance(schema, dict):
        return "unknown"
    alternatives = schema.get("oneOf") or schema.get("anyOf")
    if isinstance(alternatives, list) and alternatives:
        kinds = [_schema_type(item) for item in alternatives]
        return "|".join(dict.fromkeys(kind for kind in kinds if kind != "null")) or "null"
    value = schema.get("type")
    if isinstance(value, list):
        return "|".join(str(item) for item in value)
    return str(value or "unknown")


def _endpoint_field_snapshot(value: dict[str, Any]) -> dict[str, Any]:
    """移除工作台节点身份，仅保留正式映射需要的 Endpoint 字段事实。"""

    return {
        "side": str(value.get("side") or ""),
        "location": str(value.get("location") or ""),
        "path": str(value.get("path") or ""),
        "type": str(value.get("type") or "unknown"),
        "required": bool(value.get("required")),
        "description": str(value.get("description") or ""),
    }


def _endpoint_field_label(value: Any) -> str:
    """把内嵌 Endpoint 字段转换为可读标签。"""

    if hasattr(value, "side"):
        return f"{value.side}.{value.location}.{value.path}"
    if isinstance(value, dict):
        return f"{value.get('side')}.{value.get('location')}.{value.get('path')}"
    return ""


def _source_field_label(value: Any) -> str:
    """把内嵌数据源字段转换为可读标签。"""

    if isinstance(value, StaticSourceField):
        return f"静态数据.{value.path}"
    if isinstance(value, dict) and value.get("sourceType") == "static":
        return f"静态数据.{value.get('path')}"
    if isinstance(value, DatabaseSourceField):
        return f"{value.source_id}.{value.table}.{value.column}"
    if isinstance(value, ExternalSourceField):
        return f"{value.source_id}.{value.operation_id}.{value.section}.{value.path}"
    if isinstance(value, dict) and value.get("sourceType") == "database":
        return f"{value.get('sourceId')}.{value.get('table')}.{value.get('column')}"
    if isinstance(value, dict) and value.get("sourceType") == "external_api":
        return f"{value.get('sourceId')}.{value.get('operationId')}.{value.get('section')}.{value.get('path')}"
    return ""


def _types_compatible(left: str, right: str) -> bool:
    """按 API、SQL 和外部 Schema 的常用类型族判断兼容性。"""

    left_family = _type_family(left)
    right_family = _type_family(right)
    return "unknown" in {left_family, right_family} or left_family == right_family


def _type_family(value: str) -> str:
    """把 TypeScript、JSON Schema 和 MySQL 类型归并到基础类型族。"""

    normalized = str(value or "").strip().lower().split("(", 1)[0]
    if any(token in normalized for token in ("array", "list", "[]")):
        return "array"
    if any(token in normalized for token in ("int", "decimal", "numeric", "float", "double", "number")):
        return "number"
    if any(token in normalized for token in ("bool", "bit")):
        return "boolean"
    if any(token in normalized for token in ("timestamp", "datetime", "date", "time")):
        return "temporal"
    if any(token in normalized for token in ("object", "map", "record", "json")):
        return "object"
    if any(token in normalized for token in ("char", "text", "string", "uuid", "enum")):
        return "string"
    return normalized or "unknown"


def _dict_items(value: Any) -> list[dict[str, Any]]:
    """过滤列表中的非对象输入。"""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

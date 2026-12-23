"""独立数据源目录的 AG-UI 协议适配。"""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.services.api_design import (
    load_database_columns,
    load_database_tables,
    load_external_operation,
)
from app.services.data_sources import (
    change_selected_tables,
    mutate_catalog,
    public_catalog,
    selected_tables,
    validate_saved_source,
    validate_source,
)
from app.services.binding_workspace import source_references
from app.services.external_api_import import ExternalImport, import_operations


DATA_SOURCES_EVENT_NAME = "data-sources"
DataSourceActionName = Literal[
    "list",
    "create",
    "update",
    "delete",
    "validate",
    "detail",
    "database_tables",
    "database_columns",
    "database_rows", "database_operations",
    "external_operation", "import_external_operations",
    "selected_tables", "add_tables", "remove_tables", "references",
]


class DataSourceRequest(BaseModel):
    """校验单个数据源 AG-UI 路由的边界输入。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    workspace_root: str = Field(alias="workspaceRoot", min_length=1, max_length=4096)
    source_id: str | None = Field(default=None, alias="sourceId", max_length=128)
    operation_id: str | None = Field(default=None, alias="operationId", max_length=128)
    table: str | None = Field(default=None, max_length=256)
    directory_id: str | None = Field(default=None, alias="directoryId", max_length=128)
    source: dict[str, Any] | None = None
    tables: list[str] = Field(default_factory=list, max_length=2000)
    page_number: int = Field(default=1, alias="pageNumber", ge=1, le=100001, strict=True)
    page_size: int = Field(default=20, alias="pageSize", ge=1, le=100, strict=True)


def data_sources_capabilities() -> dict[str, Any]:
    """发布独立数据源 AG-UI 动作能力与状态契约。"""

    return {
        "name": "data-sources",
        "basePath": "/data-sources",
        "transport": "ag-ui-sse",
        "actions": [
            "list", "create", "update", "delete", "validate", "detail",
            "database_tables", "database_columns", "external_operation", "import_external_operations",
            "database_rows", "database_operations",
            "selected_tables", "add_tables", "remove_tables", "references",
        ],
        "endpoints": {
            "list": "/data-sources/list",
            "create": "/data-sources/create",
            "update": "/data-sources/update",
            "delete": "/data-sources/delete",
            "validate": "/data-sources/validate",
            "detail": "/data-sources/detail",
            "database_tables": "/data-sources/database-tables",
            "database_columns": "/data-sources/database-columns",
            "database_rows": "/data-sources/database-rows",
            "database_operations": "/data-sources/database-operations",
            "external_operation": "/data-sources/external-operation",
            "import_external_operations": "/data-sources/import-external-operations",
            "selected_tables": "/data-sources/selected-tables",
            "add_tables": "/data-sources/add-tables",
            "remove_tables": "/data-sources/remove-tables",
            "references": "/data-sources/references",
        },
        "customEventName": DATA_SOURCES_EVENT_NAME,
        "stateSnapshotKey": "dataSources",
        "stateDirectory": ".devagentstudio/datasource",
        "workflowIndependent": True,
        "databaseLimit": 1,
        "externalApiAuthentication": "disabled",
    }


def build_data_sources_ag_ui_stream(
    *,
    action: DataSourceActionName,
    payload: dict[str, Any],
    accept: str | None = None,
) -> AsyncIterator[str]:
    """把固定动作的数据源路由包装成完整 AG-UI 生命周期。"""

    action_input = _data_sources_input(payload)

    async def operation() -> AgUiActionResult:
        """执行一次严格校验后的固定数据源动作。"""

        if action == "import_external_operations":
            batch = ExternalImport.model_validate(action_input)
            catalog = await asyncio.to_thread(import_operations, batch)
            return AgUiActionResult(
                data={"action": action, "catalog": catalog.model_dump(by_alias=True)},
                message=f"已导入 {len(batch.operations)} 条外部 API。",
            )
        request = DataSourceRequest.model_validate(action_input)
        _validate_action_input(request, action)
        if action in {"database_rows", "database_operations"}:
            from app.services.managed_database_table_data import read_table_page, read_table_operations

            if action == "database_rows":
                page = await asyncio.to_thread(read_table_page, request.workspace_root, str(request.source_id),
                                               str(request.table), request.page_number, request.page_size)
                return AgUiActionResult(data={"action": action, "dataPage": page}, message="已读取当前表数据。")
            history = await asyncio.to_thread(read_table_operations, request.workspace_root, str(request.source_id), str(request.table))
            return AgUiActionResult(data={"action": action, **history}, message="已读取当前表最近操作。")
        if action == "selected_tables":
            tables = await asyncio.to_thread(selected_tables, request.workspace_root)
            return AgUiActionResult(data={"action": action, "tables": tables}, message="已读取应用可用的数据表。")
        if action in {"add_tables", "remove_tables"}:
            tables = change_selected_tables(request.workspace_root, str(request.source_id), request.tables, action == "remove_tables")
            return AgUiActionResult(data={"action": action, "tables": tables}, message="已更新应用数据表清单，数据库未被修改。")
        if action == "references":
            references = source_references(request.workspace_root, str(request.source_id), request.table, request.directory_id, request.operation_id)
            return AgUiActionResult(data={"action": action, "references": references}, message="已读取映射引用。")
        if action == "list":
            catalog = public_catalog(request.workspace_root)
            return AgUiActionResult(
                data={"action": action, "catalog": catalog.model_dump(by_alias=True)},
                message=f"已读取 {len(catalog.sources)} 个数据源。",
            )
        if action == "detail":
            catalog = public_catalog(
                request.workspace_root,
                source_id=request.source_id,
                operation_id=request.operation_id,
            )
            return AgUiActionResult(
                data={"action": action, "catalog": catalog.model_dump(by_alias=True)},
                message="已读取接口详情。",
            )
        if action == "database_tables":
            metadata = await asyncio.to_thread(load_database_tables, request.workspace_root, str(request.source_id or ""))
            return AgUiActionResult(
                data={"action": action, "metadata": metadata},
                message="已读取数据库表清单。",
            )
        if action == "database_columns":
            metadata = await asyncio.to_thread(
                load_database_columns,
                request.workspace_root,
                str(request.source_id or ""),
                str(request.table or ""),
            )
            return AgUiActionResult(
                data={"action": action, "metadata": metadata},
                message="已读取数据库表字段。",
            )
        if action == "external_operation":
            metadata = load_external_operation(
                request.workspace_root,
                str(request.source_id or ""),
                str(request.directory_id or ""),
                str(request.operation_id or ""),
            )
            return AgUiActionResult(
                data={"action": action, "metadata": metadata},
                message="已读取外部 Operation Schema。",
            )
        if action == "validate":
            if request.source is not None:
                result = validate_source(request.source, request.workspace_root)
            elif request.source_id:
                result = validate_saved_source(request.workspace_root, request.source_id)
            else:
                raise ValueError("校验数据源必须提供 source 或 sourceId。")
            return AgUiActionResult(
                data={"action": action, "validation": result},
                message="数据源校验通过。",
            )
        catalog = mutate_catalog(
            request.workspace_root,
            action=action,
            source=request.source,
            source_id=request.source_id,
        )
        labels = {"create": "创建", "update": "更新", "delete": "删除"}
        return AgUiActionResult(
            data={"action": action, "catalog": catalog.model_dump(by_alias=True)},
            message=f"已{labels[action]}数据源。",
        )

    return build_ag_ui_action_stream(
        payload=payload,
        event_name=DATA_SOURCES_EVENT_NAME,
        state_key="dataSources",
        run_id_prefix="data-sources",
        operation=operation,
        error_message_prefix="数据源操作失败",
        error_data=lambda exc: {"action": action},
        accept=accept,
    )


def _validate_action_input(
    request: DataSourceRequest,
    action: DataSourceActionName,
) -> None:
    """校验固定动作所需字段，避免不同路由之间混用请求参数。"""

    if action != "database_rows" and {"page_number", "page_size"} & request.model_fields_set:
        raise ValueError("分页参数仅用于表数据查询。")

    if action in {"add_tables", "remove_tables", "references"}:
        if not request.source_id or request.source is not None:
            raise ValueError("清单和引用操作必须提供 sourceId。")
        if action != "references" and (not request.tables or any(not name or len(name) > 256 for name in request.tables)):
            raise ValueError("请选择有效的数据表。")
        return
    if action in {"list", "selected_tables"}:
        if request.source is not None or request.operation_id is not None:
            raise ValueError("读取数据源列表只需要 workspaceRoot，接口详情请使用 detail 端点。")
        if request.source_id is not None:
            raise ValueError("读取数据源列表只需要 workspaceRoot。")
        return
    if action == "database_tables":
        if request.source is not None or not request.source_id:
            raise ValueError("读取数据库表必须提供 sourceId。")
        return
    if action in {"database_columns", "database_rows", "database_operations"}:
        if request.source is not None or not request.source_id or not request.table:
            raise ValueError("读取数据库字段必须提供 sourceId 和 table。")
        return
    if action == "external_operation":
        if (
            request.source is not None
            or not request.source_id
            or not request.directory_id
            or not request.operation_id
        ):
            raise ValueError("读取外部 Operation 必须提供 sourceId、directoryId 和 operationId。")
        return
    if action == "detail":
        if request.source is not None or not request.source_id:
            raise ValueError("读取数据源详情必须提供 sourceId。")
        return
    if action in {"create", "update"} and request.source is None:
        raise ValueError(f"{action} 数据源必须提供 source。")
    if action == "delete" and not request.source_id:
        raise ValueError("删除数据源必须提供 sourceId。")
    if action == "validate" and ((request.source is None) == (request.source_id is None)):
        raise ValueError("校验数据源必须且只能提供 source 或 sourceId。")


def _data_sources_input(payload: dict[str, Any]) -> dict[str, Any]:
    """从 forwardedProps 提取数据源动作输入。"""

    forwarded_props = payload.get("forwardedProps")
    if not isinstance(forwarded_props, dict):
        return {}
    value = forwarded_props.get("dataSources")
    return value if isinstance(value, dict) else {}

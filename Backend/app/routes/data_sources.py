"""独立数据源目录的 AG-UI HTTP 路由。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, Header
from fastapi.responses import StreamingResponse

from app.protocols.data_sources import (
    DataSourceActionName,
    build_data_sources_ag_ui_stream,
)


data_sources_router = APIRouter(prefix="/data-sources", tags=["data-sources"])


@data_sources_router.post("/database-rows")
async def database_rows(input_data: dict[str, Any] = Body(...), accept: Optional[str] = Header(default="text/event-stream")) -> StreamingResponse:
    """分页读取内置表数据，不进入主工作流或执行写入。"""

    return _data_source_response(action="database_rows", input_data=input_data, accept=accept)


@data_sources_router.post("/database-operations")
async def database_operations(input_data: dict[str, Any] = Body(...), accept: Optional[str] = Header(default="text/event-stream")) -> StreamingResponse:
    """读取当前内置表的最近操作，不触发操作重放。"""

    return _data_source_response(action="database_operations", input_data=input_data, accept=accept)


@data_sources_router.post("/selected-tables")
async def selected_tables(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """读取已添加表，不进入主工作流。"""
    return _data_source_response(action="selected_tables", input_data=input_data, accept=accept)


@data_sources_router.post("/add-tables")
async def add_tables(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """添加应用数据表，不进入主工作流。"""
    return _data_source_response(action="add_tables", input_data=input_data, accept=accept)


@data_sources_router.post("/remove-tables")
async def remove_tables(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """移除应用数据表，不进入主工作流。"""
    return _data_source_response(action="remove_tables", input_data=input_data, accept=accept)


@data_sources_router.post("/references")
async def references(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """读取映射引用，不进入主工作流。"""
    return _data_source_response(action="references", input_data=input_data, accept=accept)


def _data_source_response(
    *,
    action: DataSourceActionName,
    input_data: dict[str, Any],
    accept: Optional[str],
) -> StreamingResponse:
    """创建指定数据源动作的 AG-UI SSE 响应。"""

    return StreamingResponse(
        build_data_sources_ag_ui_stream(
            action=action,
            payload=input_data,
            accept=accept,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@data_sources_router.post("/list")
async def list_data_sources(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """读取独立数据源目录。"""

    return _data_source_response(action="list", input_data=input_data, accept=accept)


@data_sources_router.post("/create")
async def create_data_source(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """创建独立数据源。"""

    return _data_source_response(action="create", input_data=input_data, accept=accept)


@data_sources_router.post("/update")
async def update_data_source(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """更新独立数据源。"""

    return _data_source_response(action="update", input_data=input_data, accept=accept)


@data_sources_router.post("/delete")
async def delete_data_source(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """删除独立数据源。"""

    return _data_source_response(action="delete", input_data=input_data, accept=accept)


@data_sources_router.post("/validate")
async def validate_data_source(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """校验尚未保存或已保存的数据源。"""

    return _data_source_response(action="validate", input_data=input_data, accept=accept)


@data_sources_router.post("/detail")
async def detail_data_source(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """读取指定外部 API 接口的完整配置详情。"""

    return _data_source_response(action="detail", input_data=input_data, accept=accept)


@data_sources_router.post("/database-tables")
async def database_tables_metadata(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """为 API 设计面板独立读取直属 MySQL 表清单。"""

    return _data_source_response(action="database_tables", input_data=input_data, accept=accept)


@data_sources_router.post("/database-columns")
async def database_columns_metadata(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """为 API 设计面板独立读取直属 MySQL 表字段。"""

    return _data_source_response(action="database_columns", input_data=input_data, accept=accept)


@data_sources_router.post("/import-external-operations")
async def import_external_operations(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """通过独立 AG-UI 动作提交已确认的接口。"""
    return _data_source_response(action="import_external_operations", input_data=input_data, accept=accept)


@data_sources_router.post("/external-operation")
async def external_operation_metadata(
    input_data: dict[str, Any] = Body(...),
    accept: Optional[str] = Header(default="text/event-stream"),
) -> StreamingResponse:
    """为 API 设计面板独立读取外部 Operation Schema。"""

    return _data_source_response(action="external_operation", input_data=input_data, accept=accept)

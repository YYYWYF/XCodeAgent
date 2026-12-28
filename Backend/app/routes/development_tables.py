"""开发编排表设计独立 AG-UI 路由。"""

from typing import Any

from fastapi import APIRouter, Body, Header
from fastapi.responses import StreamingResponse

from app.protocols.development_tables import build_development_tables_stream


development_tables_router = APIRouter(prefix="/development-tables", tags=["development-tables"])


@development_tables_router.post("/run")
async def run_development_tables(input_data: dict[str, Any] = Body(...), accept: str | None = Header(default="text/event-stream")) -> StreamingResponse:
    """通过标准事件流提供开发编排表设计动作，不开放任意 SQL 接口。"""

    return StreamingResponse(build_development_tables_stream(payload=input_data, accept=accept),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

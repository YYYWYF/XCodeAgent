"""实体建表的独立 AG-UI 产品协议。"""

import asyncio
from typing import Any, AsyncIterator

from app.domain.entity_tables import EntityTableRequest
from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.services.entity_ddl import EntityDdlRequiredError
from app.services.entity_tables import run_entity_table_action
from app.services.managed_table_client import ManagedTableError


def _entity_table_error_data(error: Exception) -> dict[str, Any]:
    """仅投射安全的产品提示，使前端不靠错误文案或 HTTP 状态猜测后续动作。"""

    if isinstance(error, EntityDdlRequiredError):
        return {"issue": {"code": "DDL_CONFIRMATION_REQUIRED", "title": "建表 DDL 待确认",
                          "message": str(error), "action": "review_ddl"}}
    return {"issue": error.issue} if isinstance(error, ManagedTableError) else {}


def entity_tables_capabilities() -> dict[str, Any]:
    """发布实体 DDL 审阅、保存和受控建表动作合同。"""

    return {"name": "entity-tables", "endpoint": "/entity-tables/run", "transport": "ag-ui-sse",
            "actions": ["read_ddl", "generate_ddl", "generate_ddl_from_current", "import_ddl_from_database",
                        "revise_ddl", "confirm_ddl",
                        "prepare", "execute", "rebuild", "refresh", "preview_upgrade", "execute_upgrade"],
            "customEventName": "entity-tables",
            "stateSnapshotKey": "entityTables", "workflowIndependent": True}


def build_entity_tables_stream(*, payload: dict[str, Any], accept: str | None = None) -> AsyncIterator[str]:
    """校验请求后通过标准 AG-UI 生命周期返回成功或业务失败。"""

    forwarded = payload.get("forwardedProps")
    arguments = forwarded.get("entityTables") if isinstance(forwarded, dict) else None
    action = arguments.get("action") if isinstance(arguments, dict) else None

    async def operation() -> AgUiActionResult:
        """只调用本次动作，不进入旧实体绑定工作流。"""

        request = EntityTableRequest.model_validate(arguments if arguments is not None else {})
        result = await asyncio.to_thread(run_entity_table_action, request)
        # 实际表查询可成功，同时明确报告目标语句阻止操作的原因。
        if ddl_issue := result.get("preview", {}).get("ddlIssue"):
            return AgUiActionResult(data=result, message=ddl_issue)
        return AgUiActionResult(data=result, message={
            "read_ddl": "已读取实体当前 DDL 和可用的已保存版本。",
            "generate_ddl": "已生成当前实体的 DDL 草稿，请审阅并确认保存。",
            "generate_ddl_from_current": "已基于当前建表语句生成草稿，请审阅并确认保存。",
            "import_ddl_from_database": "已从模拟数据表导入建表语句，请审阅并确认保存。",
            "revise_ddl": "已按修改意见重新生成 DDL 草稿，请审阅并确认保存。",
            "confirm_ddl": "已确认并保存本版目标建表语句。",
            "prepare": "已加载正式建表 DDL，请确认后执行。",
            "execute": "SaaS 已受理，请刷新查看执行结果。",
            "rebuild": "SaaS 已受理重建请求，请等待原操作完成；期间请勿启动应用。",
            "refresh": "已读取当前数据表状态和最近操作。",
            "preview_upgrade": "已生成 ALTER 语句，请审阅并确认。",
            "execute_upgrade": "数据库服务已受理保留数据升级，请刷新查看执行结果。",
        }[request.action])

    return build_ag_ui_action_stream(
        payload=payload, event_name="entity-tables", state_key="entityTables",
        run_id_prefix="entity-tables", operation=operation,
        error_message_prefix="实体建表操作失败", accept=accept,
        error_data=_entity_table_error_data,
        # DDL 生成和修订只更新内存草稿，确认及原模拟数据表动作沿用工作区登记。
        register_workspace_run=action in ("confirm_ddl", "prepare", "execute", "rebuild", "refresh", "execute_upgrade"),
    )

"""开发阶段编排表设计的独立 AG-UI 协议。"""

import asyncio
from typing import get_args

from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.services.managed_table_client import ManagedTableError
from app.services.development_tables import DevelopmentTableAction, run_development_tables


def development_tables_capabilities():
    """发布开发编排可用的表动作和状态键。"""
    return {"name": "development-tables", "endpoint": "/development-tables/run", "transport": "ag-ui-sse",
            "actions": list(get_args(DevelopmentTableAction.model_fields["action"].annotation)),
            "customEventName": "development-tables", "stateSnapshotKey": "developmentTables",
            "workflowIndependent": True}


def build_development_tables_stream(*, payload, accept=None):
    """与规划步骤独立，不生成伪造的规划确认门。"""
    async def operation():
        """只执行一次已验证的动作，成功和异常均使用标准事件生命周期。"""
        request = DevelopmentTableAction.model_validate((payload.get("forwardedProps") or {}).get("developmentTables"))
        result = await asyncio.to_thread(run_development_tables, request)
        return AgUiActionResult(data=result, message={
            "designTables": "已处理业务编排表设计。", "generateTableSql": "已处理 SQL 预览。",
            "executeTable": "已处理表变更，请核验实际结构。", "verifyTables": "已读取实际表结构。",
            "readPending": "已读取待核验记录。",
        }[request.action])

    return build_ag_ui_action_stream(
        payload=payload, event_name="development-tables", state_key="developmentTables",
        run_id_prefix="development-tables", operation=operation,
        error_data=lambda exc: {"issue": exc.issue} if isinstance(exc, ManagedTableError) else {},
        error_message_prefix="业务编排表设计失败", accept=accept, register_workspace_run=True,
    )

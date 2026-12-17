"""在应用规划端点读取、保存和准备当前技术配置，提交密钥不会进入 Graph checkpoint。"""

import asyncio
import inspect
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.protocols.application_planning_run_lock import application_planning_run_lock
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_config_orchestrator import application_config_lock
from app.services.technical_planning_configuration import (
    TechnicalConfiguration, check_planning_configuration, save_technical_configuration,
    technical_configuration_view,
)


class TechnicalPlanningConfigurationAction(BaseModel):
    """限制技术配置动作只能引用当前工作区和服务端签发的步骤门。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["read", "save", "prepare", "inventory", "contract", "composeRules", "designTables", "inspectTables", "executeTable", "verifyTables"]
    workspaceRoot: str = Field(min_length=1, max_length=4096)
    applicationId: str = Field(min_length=1, max_length=256)
    gateId: str = Field(min_length=1, max_length=256)
    configRevision: int | None = Field(default=None, ge=1)
    values: TechnicalConfiguration | None = None
    items: list[dict[str, str]] = Field(default_factory=list, max_length=160)
    target: str = Field(default="", max_length=128)
    source: dict = Field(default_factory=dict)
    confirmed: bool = False
    table: str = Field(default="", max_length=64)
    proposal: dict | None = None
    previous: dict | None = None
    feedback: str = Field(default="", max_length=4000)


def technical_planning_configuration_stream(*, graph: Any, payload: dict, raw: Any, accept: str | None):
    """通过 AG-UI 返回脱敏后的配置或确定性准备结果。"""

    async def operation() -> AgUiActionResult:
        """在当前线程步骤门和应用配置锁内完成读取或提交。"""
        try:
            request = TechnicalPlanningConfigurationAction.model_validate(raw)
        except ValidationError:
            raise ValueError("技术配置请求字段无效。") from None
        root = Path(request.workspaceRoot).expanduser().resolve()
        thread = str(payload.get("threadId") or "")
        active = graph(workspace=str(root), project_id=request.applicationId) if callable(graph) else graph
        if inspect.isawaitable(active):
            active = await active
        async with application_planning_run_lock(thread), application_config_lock(root):
            snapshot = await active.aget_state({"configurable": {"thread_id": thread}})
            state = snapshot.values or {}
            gate = application_planning_interrupt_from_snapshot(snapshot) or {}
            step = (gate.get("clarification") or {}).get("technicalPlanningStep")
            allowed_steps = {"prepare": {4}, "executeTable": {3}, "verifyTables": {3}, "inventory": {2}, "contract": {3},
                             "composeRules": {3}, "designTables": {3}, "inspectTables": {3, 4}}
            if (not state.get("workspace") or Path(state["workspace"]).resolve() != root
                    or (state.get("project_id") and state["project_id"] != request.applicationId)
                    or gate.get("gateId") != request.gateId or gate.get("phase") != "planning_stage_entry"
                    or step not in allowed_steps.get(request.action, {1})):
                raise ValueError("请在当前技术规划步骤操作，过期的配置请求无法提交。")
            config = ApplicationConfigRepository(root).load()
            if request.action in {"designTables", "inspectTables", "executeTable", "verifyTables"}:
                from app.services.planning_table_actions import table_action

                result = await asyncio.to_thread(table_action, state, request, config)
                return AgUiActionResult(data={**result, "configRevision": config["configRevision"]},
                                        message="请核对表结构和变更范围。")
            if request.action == "composeRules":
                from app.services.planning_composition import suggest_rules

                result = await asyncio.to_thread(suggest_rules, state, request, config)
                return AgUiActionResult(data={**result, "configRevision": config["configRevision"]},
                                        message="请补充编排信息。" if result.get("question") else "请核对编排规则。")
            if request.action == "contract":
                from app.services.planning_contracts import preview

                result = await asyncio.to_thread(preview, state, request, config)
                return AgUiActionResult(data={**result, "configRevision": config["configRevision"]},
                                        message="请处理来源问题。" if result.get("question") else "请审阅并确认接口契约。")
            if request.action == "inventory":
                from app.agents.main.planning_sources import suggest_inventory

                items = await asyncio.to_thread(suggest_inventory, state, request.items, request.feedback)
                return AgUiActionResult(data={"items": items, "configRevision": config["configRevision"]},
                                        message="清单建议已生成，请核对后确认。")
            if request.action == "save":
                if request.values is None or request.configRevision != config["configRevision"]:
                    raise ValueError("应用配置已更新，请重新读取后提交。")
                config = await asyncio.to_thread(save_technical_configuration, root, config, request.values, state)
            elif request.action == "prepare":
                check_planning_configuration(config, state, 4)
                return AgUiActionResult(data={"configRevision": config["configRevision"]}, message="技术配置准备完成。")
            return AgUiActionResult(data=technical_configuration_view(root, config, state=state), message="技术配置已同步。")

    return build_ag_ui_action_stream(
        payload=payload, event_name="technical-planning-configuration", state_key="technicalPlanningConfiguration",
        run_id_prefix="technical-planning-configuration", operation=operation, accept=accept,
        error_message_prefix="技术配置操作失败", register_workspace_run=False,
    )

"""单页设计稿操作共用独立 AG-UI 入口，停止成功仅表示真实任务已退出。"""

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from pathlib import Path

from app.protocols.ag_ui_action_stream import AgUiActionProgress, AgUiActionResult, build_ag_ui_action_stream
from app.services.ui_design_generation_pool import get_ui_design_generation_pool
from app.services.ui_design_generation_control import inspect_page, stop_page, watch_page


class UiDesignGenerationInput(BaseModel):
    """单页操作绑定当前工作区和页面，停止额外绑定服务端生成代次。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["get", "watch", "cancel", "regenerate", "select_template", "adjust_pages"]
    workspaceRoot: str = Field(min_length=1, max_length=4096)
    pageId: str = Field(min_length=1, max_length=256)
    stopToken: str | None = Field(default=None, min_length=64, max_length=64)
    templateId: str = Field(default="", max_length=256)
    instruction: str = Field(default="", max_length=20000)


def ui_design_generation_capabilities() -> dict[str, Any]:
    """发布单页动作、实时观察及停止时的真实退出回执约定。"""
    return {"endpoint": "/ui-design-generation/run", "transport": "ag-ui-sse",
        "actionField": "forwardedProps.uiDesignGeneration",
        "actions": ["get", "watch", "cancel", "regenerate", "select_template", "adjust_pages"],
        "customEventName": "ui-design-generation", "stateSnapshotKey": "uiDesignGeneration",
        "cancelRequires": "stopToken", "successMeansWorkerExited": True, "getIsReadOnly": True,
        "watchIsReadOnly": True, "liveProgressField": "liveProgress",
        "generationSuccessMeans": "queued_or_product_transfer", "productTransferField": "transferToProduct",
        "feedbackGenerationStage": "generating", "productTransferStageField": "transferTargetLabel"}


def build_ui_design_generation_stream(*, payload: dict[str, Any], accept: str | None = None):
    """沿标准生命周期报告单页操作，不进入主规划 Graph。"""
    raw_forwarded = payload.get("forwardedProps") if isinstance(payload, dict) else None
    raw_input = raw_forwarded.get("uiDesignGeneration") if isinstance(raw_forwarded, dict) else None
    watching = isinstance(raw_input, dict) and raw_input.get("action") == "watch"

    async def operation(report):
        """生成复用原池；观察只读推送实时进度；停止校验代次并等待 writer 退出。"""
        forwarded = payload.get("forwardedProps") or {}
        request = UiDesignGenerationInput.model_validate(forwarded.get("uiDesignGeneration"))
        workspace = str(Path(request.workspaceRoot).expanduser().resolve())
        pool = get_ui_design_generation_pool()
        if request.action in {"regenerate", "select_template", "adjust_pages"}:
            from app.services.ui_design_page_action import submit_page_design
            async def report_ui_ready():
                """只有确认是纯 UI 修改才通知预览区进入原生成 loading。"""
                await report(AgUiActionProgress(stage="generating", message="正在修改设计稿…", percent=0,
                    data={"pageId": request.pageId}))
            result = await submit_page_design(workspace, request.pageId, request.action,
                template_id=request.templateId, instruction=request.instruction, on_ui_ready=report_ui_ready,
                thread_id=payload.get("threadId"))
            return AgUiActionResult(data=result, message="该请求需要转交产品修改流程。" if result.get("transferToProduct")
                else "本页设计稿操作已提交，正在后台处理。")
        if request.action == "get":
            return AgUiActionResult(data=await inspect_page(pool, workspace, request.pageId), message="生成任务状态已同步。")
        if request.action == "watch":
            return AgUiActionResult(
                data=await watch_page(pool, workspace, request.pageId, report),
                message="设计稿生成实时状态已同步。",
            )
        if not request.stopToken:
            raise ValueError("停止生成必须提供后台签发的 stopToken。")
        await report(AgUiActionProgress(stage="stopping", message="正在等待设计稿生成退出…", percent=0,
            data={"pageId": request.pageId, "stopToken": request.stopToken}))
        result = await stop_page(pool, workspace, request.pageId, request.stopToken)
        return AgUiActionResult(data=result, message="设计稿生成任务已收口。")

    return build_ag_ui_action_stream(payload=payload, event_name="ui-design-generation",
        state_key="uiDesignGeneration", run_id_prefix="ui-design-watch" if watching else "ui-design-stop",
        progress_operation=operation, error_message_prefix="设计稿操作失败", accept=accept,
        emit_progress_text=not watching, register_workspace_run=False)

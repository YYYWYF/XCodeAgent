"""开发概览、任务计划对话与前置映射检测等产物动作的独立 AG-UI 入口。"""

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Header
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.services.page_artifact_overview import page_artifact_overview
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.services.development_outline import development_outline
from app.services.page_development_request import ArtifactDevelopmentTarget

page_artifacts_router = APIRouter(prefix="/page-artifacts", tags=["page-artifacts"])


class PageArtifactRead(ArtifactDevelopmentTarget):
    """仅接受工作区和完整产物身份，不允许客户端传入状态或任意文件路径。"""
    action: Literal["get", "abandon", "check_prerequisites"]
    workspaceRoot: str = Field(min_length=1, max_length=4096)
    planningRunId: str | None = None
    draftDigest: str | None = None


class OutlineRead(BaseModel):
    """目录读取只接受工作区，不能由选中项限定范围或传入状态。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["outline"]
    workspaceRoot: str = Field(min_length=1, max_length=4096)


class PlanTurn(BaseModel):
    """仅接收近期完成的对话，不接受客户端任务正文或执行动作。"""
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    user: str = Field(min_length=1, max_length=3000)
    assistant: str = Field(min_length=1, max_length=4000)


class PlanMessage(ArtifactDevelopmentTarget):
    """只读任务意图请求绑定当前产物及用户眼前的草稿版本。"""
    action: Literal["plan_message"]
    workspaceRoot: str = Field(min_length=1, max_length=4096)
    planningRunId: str = Field(min_length=1, max_length=256)
    draftDigest: str = Field(pattern=r"^[a-f0-9]{64}$")
    message: str = Field(min_length=1, max_length=3000, pattern=r"\S")
    history: list[PlanTurn] = Field(default_factory=list, max_length=6)


_read = TypeAdapter(Annotated[PageArtifactRead | OutlineRead | PlanMessage, Field(discriminator="action")])


def page_artifacts_capabilities() -> dict[str, Any]:
    """公布页面/API 概览、只读意图识别及现有产物动作的当前合同。"""
    return {"endpoint": "/page-artifacts/run", "transport": "ag-ui-sse",
            "actions": ["get", "outline", "abandon", "check_prerequisites", "plan_message"],
            "planMessage": {"readOnly": True, "result": "planDecision", "maxHistoryTurns": 6,
                            "intents": ["reply", "clarify", "unsupported", "revise"]},
            "outlineItemFields": ["target", "flow"],
            "deletionField": "overview.deletion", "deletionStage": "deletion",
            "deletionFields": ["files", "directories", "referencedBy", "alsoDeletes", "digest", "snapshot"],
            "customEventName": "page-artifact", "stateSnapshotKey": "pageArtifact",
            "targets": ["page", "endpoint"], "pageAcceptanceCriteriaFields": ["id", "title"],
            "endpointContractSummaryField": "overview.endpoint.contractSummary",
            "endpointContractSummaryFields": ["authentication", "requestFieldCount", "responseFieldCount", "errorCodeCount"],
            "changeDetailsField": "overview.flow.changes", "changeDetailFields": ["label", "before", "after"],
            "pageAcceptanceCriteriaOptionalFields": ["waitingFor", "verificationPage", "result"],
            "taskRetryAdviceAvailableField": "overview.tasks[].retryAdviceAvailable"}


@page_artifacts_router.post("/run")
async def run_page_artifact(payload: dict[str, Any] = Body(...), accept: str | None = Header(default=None)) -> StreamingResponse:
    """执行明确的产物动作并读取概览，业务失败仍发送完整 AG-UI 生命周期。"""
    forwarded = payload.get("forwardedProps")
    raw = forwarded.get("pageArtifact") if isinstance(forwarded, dict) else None
    conversation = isinstance(raw, dict) and raw.get("action") == "plan_message"

    async def operation() -> AgUiActionResult:
        """在线程池读取当前事实，避免磁盘查询阻塞其他工作流。"""
        request = _read.validate_python(raw)
        if isinstance(request, OutlineRead):
            items = await asyncio.to_thread(development_outline, request.workspaceRoot)
            return AgUiActionResult(data={"items": items}, message="已读取开发目录进度。")
        if request.action == "abandon":
            from app.services.page_development_request import page_development_inputs
            await asyncio.to_thread(page_development_inputs, request.workspaceRoot,
                {**request.model_dump(exclude={"workspaceRoot", "action"}, exclude_none=True), "action": "abandon",
                 "planningRunId": request.planningRunId, "draftDigest": request.draftDigest})
        elif request.action == "check_prerequisites":
            from app.services.development_prerequisite_overview import check_artifact_prerequisites
            await asyncio.to_thread(check_artifact_prerequisites, request.workspaceRoot,
                                   request.pageId or request.endpointId, request.apiContractId)
        overview = (await asyncio.to_thread(page_artifact_overview, request.workspaceRoot, request.pageId)
                    if request.pageId else await asyncio.to_thread(endpoint_artifact_overview,
                        request.workspaceRoot, request.apiContractId, request.endpointId))
        if isinstance(request, PlanMessage):
            from app.agents.task_plan_conversation import task_plan_conversation

            # 只用服务端完整目标重读的草稿，不进入后续生命周期同步或正式工作流。
            flow = overview.get("flow") or {}
            confirmation = flow.get("confirmation") or {}
            identity = {"planningRunId": request.planningRunId, "draftDigest": request.draftDigest}
            if (flow.get("stage") != "planning" or flow.get("status") != "awaiting_confirmation"
                    or flow.get("action") != "confirm" or confirmation.get("draftIdentity") != identity):
                raise ValueError("当前任务计划已变化，请重新读取后再发送。")
            decision = await task_plan_conversation(
                request.message.strip(), [turn.model_dump() for turn in request.history], confirmation,
            )
            return AgUiActionResult(data={"planDecision": decision, "draftIdentity": identity},
                                    message=decision.get("message") or "已识别修改要求，等待校验和修订。")
        from app.services.application_lifecycle import load_application_lifecycle, application_lifecycle_payload
        lifecycle = await asyncio.to_thread(load_application_lifecycle, request.workspaceRoot)
        if lifecycle and overview.get("deletion") is not None:
            from app.services.development_artifacts import reconcile_development_artifacts
            lifecycle = await asyncio.to_thread(reconcile_development_artifacts, request.workspaceRoot, lifecycle)
        return AgUiActionResult(data={"overview": overview,
            "lifecycle": application_lifecycle_payload(lifecycle) if lifecycle else None}, message="已读取开发概览。")

    return StreamingResponse(build_ag_ui_action_stream(
        payload=payload, event_name="page-artifact", state_key="pageArtifact", run_id_prefix="page-artifact",
        operation=operation, error_message_prefix="任务对话失败" if conversation else "页面概览读取失败", accept=accept,
        model_workspace=raw.get("workspaceRoot") if conversation and isinstance(raw.get("workspaceRoot"), str) else None,
        register_workspace_run=False,
    ), media_type="text/event-stream")

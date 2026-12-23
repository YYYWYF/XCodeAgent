"""技术规划的只读 AG-UI 动作，修改意见沿当前正式审阅流程提交。"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.workspace.technical_plan_documents import read_technical


class ReadTechnicalPlan(BaseModel):
    """文件位置由后端固定，调用方只能指定工作区和是否读取正式版本。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["read"]
    workspaceRoot: str = Field(min_length=1)
    confirmed: bool = False


def technical_document_stream(payload, raw, accept):
    """返回当前版本的结构化技术规划和版本摘要。"""

    async def read() -> AgUiActionResult:
        """当前草稿优先，草稿损坏时保留真实错误。"""
        import asyncio
        request = ReadTechnicalPlan.model_validate(raw)
        root = Path(request.workspaceRoot).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR
        path = root / "plans" / "technical-plan.json"
        draft = root / "drafts" / "plans" / path.name
        if not request.confirmed and (draft.exists() or draft.with_suffix(".md").exists()):
            path = draft
        document = await asyncio.to_thread(read_technical, path)
        if request.confirmed and document.plan.get("confirmation_status") != "confirmed":
            raise ValueError("技术规划尚未确认。")
        return AgUiActionResult(data={"action": "read", "technicalPlan": document.plan,
            "sourceSha256": document.digest}, message="已读取技术规划。")

    return build_ag_ui_action_stream(
        payload=payload, event_name="technical-plan-document", state_key="technicalPlanDocument",
        run_id_prefix="technical-plan-document", operation=read, accept=accept,
        error_message_prefix="技术规划读取失败", error_data=lambda _exc: {"action": "read"},
    )

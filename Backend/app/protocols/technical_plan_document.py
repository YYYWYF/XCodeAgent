"""技术规划的只读 AG-UI 动作，编辑沿当前审阅中断返回同一个确认门。"""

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
    """返回同一版本的原稿和已还原的结构化展示数据。"""

    async def read() -> AgUiActionResult:
        """草稿任一文件存在即校验整对，禁止混读正式原文或掩盖损坏。"""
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
        from app.workspace.plan_documents import render_project_plan_markdown
        return AgUiActionResult(data={"action": "read", "technicalPlan": document.plan,
            "markdown": document.text or render_project_plan_markdown(document.plan), "sourceSha256": document.digest}, message="已读取技术规划。")

    return build_ag_ui_action_stream(
        payload=payload, event_name="technical-plan-document", state_key="technicalPlanDocument",
        run_id_prefix="technical-plan-document", operation=read, accept=accept,
        error_message_prefix="技术规划读取失败", error_data=lambda _exc: {"action": "read"},
    )

"""普通对话对单页设计稿的修改只进入设计稿生成池。"""

from pathlib import Path
from typing import Any

from app.graph.state import ProjectState


def is_page_design_target(target: object) -> bool:
    """从已校验的页面上下文判断修改对象，不从自然语言推断写入目标。"""
    return isinstance(target, dict) and target.get("type") == "page" and target.get("artifact") == "ui-design"


def page_design_context(state: ProjectState) -> dict[str, Any]:
    """页名和路径只供模型理解，确认和写入始终使用会话原始 pageId。"""
    from app.services.ui_design_page_action import read_design_page

    target = state["change_target"]
    _, page = read_design_page(Path(state["workspace"]), target["pageId"])
    return {**target, "pageName": page.get("name"), "path": page.get("path")}


async def adjust_page_design(state: ProjectState) -> dict[str, Any]:
    """将普通对话确认的原文交给当前页面，入队成功仅表示已提交。"""
    from app.services.ui_design_page_action import submit_page_design

    target = state.get("change_target") or {}
    if not is_page_design_target(target) or state.get("conversation_intent") != "implementation_fix":
        raise ValueError("当前对话没有可修改的页面设计稿。")
    if state.get("direct_modification_confirm_scope") and state.get("direct_modification_handoff_decision") != "approved":
        raise ValueError("请先确认本页设计稿修改。")
    result = await submit_page_design(
        state["workspace"], target["pageId"], "adjust_pages", instruction=state["request"],
        thread_id=state["active_thread_id"], classified_by_conversation=True,
    )
    accepted = result["accepted"]
    return {
        "phase": "adjust_page_design",
        "status": "completed" if accepted else "failed",
        "message": ("已提交本页设计稿修改，生成完成后请查看设计稿预览。" if accepted
                    else "本页已有设计稿任务在运行，本次修改未提交，请稍后重试。"),
        "timeline": ["adjust_page_design"],
    }

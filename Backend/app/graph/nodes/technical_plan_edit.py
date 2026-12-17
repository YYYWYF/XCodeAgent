"""读取用户当前审阅的技术规划草稿版本。"""

from app.services.technical_plan_merger import strip_change_status
from app.workspace.plan_documents import technical_plan_draft_json_path
from app.workspace.technical_plan_documents import TechnicalDocument, read_technical


def current_technical_draft(state: dict) -> TechnicalDocument:
    """确认和修订都要核对审阅时的 JSON 版本。"""
    previous = read_technical(technical_plan_draft_json_path(state))
    if previous.digest != state.get("technical_plan_source_sha256") or (
        previous.plan != strip_change_status(state["technical_plan"])
    ):
        raise ValueError("技术规划草稿已更新，请重新读取后再修改。")
    if previous.plan.get("confirmation_status") != "pending_user_confirmation":
        raise ValueError("只能确认待审阅的技术规划。")
    return previous

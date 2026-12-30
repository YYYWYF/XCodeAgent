"""从开发会话的正式修订目标恢复技术规划中的单接口编辑。"""

from app.domain.application_revision import RevisionTarget
from app.services.stage_artifacts import load_stage_artifacts
from app.workspace.planning_input_documents import read_planning_inputs


def contract_revision_entry(state: dict) -> dict:
    """核对当前清单中的分组和接口标识，复用已保存的配置、来源和契约。"""
    target = RevisionTarget.model_validate(state["change_target"])
    inputs = read_planning_inputs(state["workspace"])
    names = [
        name for name, record in inputs["contracts"].items()
        if record["group"]["id"] == target.api_contract_id
        and record["group"]["endpoints"][0]["id"] == target.endpoint_id
    ]
    item = next((row for row in inputs["items"] if row["name"] in names), None)
    if len(names) != 1 or not item or inputs.get("inventoryReview"):
        raise ValueError("当前 API 契约清单已变化，请核对目标接口后再发起修改。")
    artifacts = load_stage_artifacts(state, "technical_planning_begin")
    return {
        **artifacts,
        "planning_scope_id": inputs["inventoryBasis"]["scope"],
        "technical_planning_inputs": inputs,
        "technical_planning_step": 4,
        "technical_planning_reached_step": 4,
        "technical_planning_setup_id": state["change_id"],
        "technical_contract_revision": {"name": item["name"], "pageId": item["pageId"],
                                        "feedback": state["formal_revision"]["request"]},
    }

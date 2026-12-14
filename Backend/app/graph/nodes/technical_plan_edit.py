"""在当前技术规划审阅门内确定性编译用户编辑，保存后仍然等待显式确认。"""

from pathlib import Path

from app.agents.main.technical_plan_whole import validate_source
from app.services.application_config import read_application_config
from app.services.authorization_manifest import compile_authorization_manifest
from app.services.technical_plan_changeset import revision_document
from app.services.technical_plan_content_changes import technical_plan_revision_binding_errors
from app.services.technical_plan_carryover import read_technical_plan_carryover
from app.services.technical_plan_merger import (
    preserve_deletion_records, prune_unbased_deletions, strip_change_status, technical_plan_revision_diff,
)
from app.workspace.plan_documents import technical_plan_draft_json_path, technical_plan_json_path
from app.workspace.technical_plan_documents import TechnicalDocument, persist_technical, read_technical
from app.workspace.technical_plan_source import parse_source
from app.workspace.technical_plan_projection import assemble, business, workflow_state


def _validate_edit(state: dict, previous: dict, edited: dict) -> dict:
    """复用生成时的字段、页面和候选校验，只允许修改当前技术范围内的事实。"""
    from app.graph.nodes.planning import _attach_technical_plan_contracts, _project_plan_validation_errors

    config = read_application_config(Path(state["workspace"]))
    if config["configRevision"] != previous["sourceConfigRevision"]:
        raise ValueError("应用配置已更新，请重新生成技术规划。")
    if edited.get("authorization_manifest") != previous.get("authorization_manifest"):
        raise ValueError("权限说明来自需求阶段，请通过需求修改调整。")
    product = state["product_plan"]
    live = business(edited)
    before = revision_document(previous)
    # 用户可增删表格行。按稳定标识验证全篇，不再假设对象数量和排列与旧稿相同。
    validate_source(live, product, config["auth"]["enable"])
    errors = technical_plan_revision_binding_errors(before, live, product)
    if errors:
        raise ValueError("；".join(errors[:3]))
    edited["authorization_manifest"] = compile_authorization_manifest(
        state["requirement_spec"], product, live["api_contracts"], live["pages"], application_config=config,
    )
    candidate = _attach_technical_plan_contracts(state, edited)
    errors = _project_plan_validation_errors(candidate, state)
    if errors:
        raise ValueError("；".join(errors[:4]))
    # 删除记录仅由正式版本与当前原文的差异产生，撤回草稿中的新增不应触发开发清理。
    formal = technical_plan_json_path(state)
    baseline = (read_technical(formal).plan if formal.is_file() or formal.with_suffix(".md").is_file()
                else read_technical_plan_carryover(state["workspace"]))
    return prune_unbased_deletions(preserve_deletion_records(previous, candidate), baseline)


def current_technical_draft(state: dict) -> TechnicalDocument:
    """保存和确认都要核对审阅时的原文和结构化规划。"""
    previous = read_technical(technical_plan_draft_json_path(state))
    if previous.digest != state.get("technical_plan_source_sha256") or (
        previous.plan != strip_change_status(state["technical_plan"])
    ):
        raise ValueError("技术规划草稿已更新，请重新读取后再修改。")
    if previous.plan.get("confirmation_status") != "pending_user_confirmation":
        raise ValueError("只可编辑待确认的技术规划。")
    return previous


def save_technical_edit(state: dict, markdown: str, digest: str) -> dict:
    """拒绝跨版本写入，失败不落盘也不消费原确认资格，成功刷新审阅数据。"""
    from app.graph.nodes.planning import _planning_confirmation_payload

    path = technical_plan_draft_json_path(state)
    previous = current_technical_draft(state)
    if previous.digest != digest:
        raise ValueError("技术规划草稿已更新，请重新读取后再修改。")
    metadata = workflow_state(previous.plan)
    metadata.pop("deleted", None)
    edited = assemble(parse_source(markdown), metadata, previous.plan.get("authorization_manifest"))
    candidate = _validate_edit(state, previous.plan, edited)
    display = technical_plan_revision_diff(state.get("technical_plan_baseline"), candidate)
    clarification = _planning_confirmation_payload(state, candidate)
    saved = persist_technical(path, candidate, text=markdown, expected_source=digest, expected_plan=previous.plan)
    return {
        "phase": "technical_planning", "status": "requires_user_input",
        "technical_plan": display, "technical_plan_diff": display, "project_plan": candidate,
        "technical_plan_source_sha256": saved.digest, "technical_plan_edit_error": "",
        "clarification": clarification, "document_review": {},
        "application_planning_interaction": {}, "resume_from": "",
    }

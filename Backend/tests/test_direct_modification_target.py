from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.direct_modification import DirectModificationDecision, _direct_modification_classifier_prompt
from app.branding import WORKSPACE_ARTIFACT_DIR
from app.graph.direct_modification_workflow import _route_classification
from app.graph.nodes.direct_modification import (
    _workspace_snapshot_for_classification,
    classify_direct_modification,
    respond_to_workspace_question,
)
from app.workspace.technical_plan_documents import persist_technical
from app.workspace.technical_plan_source import parse_source, render_source
from app.services.application_lifecycle import create_application_lifecycle, load_application_lifecycle, write_application_lifecycle
from app.services.application_revision_lifecycle import submit_revision_impact
from app.protocols.direct_modification import (
    DirectModificationInput,
    _direct_confirmation_continuation,
    _persist_revision_impact,
    conversation_capabilities,
    resolve_direct_element_context,
)
from app.protocols.direct_modification_projection import direct_summary, public_direct_state


def test_direct_modification_input_accepts_endpoint_target() -> None:
    """接口自由协作请求应保留当前 API 和 endpoint 标识。"""

    request = DirectModificationInput.model_validate(
        {
            "workspaceRoot": "/tmp/demo",
            "target": {
                "type": "endpoint",
                "apiContractId": "orders",
                "endpointId": "orders.list",
            },
            "changeId": "chg_01",
        }
    )

    assert request.change_id == "chg_01"
    assert request.target is not None
    assert request.target.model_dump(by_alias=True, exclude_none=True) == {
        "type": "endpoint",
        "apiContractId": "orders",
        "endpointId": "orders.list",
    }


def test_page_design_route_is_bound_to_original_artifact() -> None:
    """同一分类按修改对象分流，确认不能换页、换产物或将接口标成设计稿。"""
    page = {"type": "page", "pageId": "orders"}
    design = {**page, "artifact": "ui-design"}
    running = {"conversation_intent": "implementation_fix", "status": "in_progress"}
    assert _route_classification({**running, "change_target": page}) == "execute_coding"
    assert _route_classification({**running, "change_target": design}) == "adjust_page_design"
    pending = {**running, "status": "requires_user_input", "request": "修改背景",
               "change_target": design, "clarification": {"mode": "implementation_fix_confirmation"}}
    request = {"workspaceRoot": "/workspace", "handoffDecision": "approved"}
    assert _route_classification(pending) == "finalize"
    for wrong_target in [page, {**design, "pageId": "other"}]:
        with pytest.raises(ValueError, match="目标不匹配"):
            _direct_confirmation_continuation(thread_id="thread", checkpoint_values=pending,
                request=DirectModificationInput.model_validate({**request, "target": wrong_target}))
    cancelled = _direct_confirmation_continuation(thread_id="thread", checkpoint_values=pending,
        request=DirectModificationInput.model_validate({**request, "target": design, "handoffDecision": "rejected"}))
    assert cancelled["direct_modification_resume_node"] == "finalize_direct_modification"
    with pytest.raises(ValidationError, match="设计稿只能绑定单个页面"):
        DirectModificationInput.model_validate({**request, "target": {
            "type": "endpoint", "apiContractId": "orders", "endpointId": "orders.list", "artifact": "ui-design"}})


def test_api_contract_context_and_revision_gate(tmp_path, monkeypatch) -> None:
    """正式契约的问答和修改使用当前分组，模型误判也不能写代码。"""
    target = {"type": "endpoint", "apiContractId": "orders", "endpointId": "list", "artifact": "api-contract"}
    payload = {"workspaceRoot": str(tmp_path), "target": target}
    request = DirectModificationInput.model_validate(payload)
    assert request.target.model_dump(by_alias=True, exclude_none=True) == target
    assert conversation_capabilities()["target"]["endpointArtifacts"] == ["api-contract"]
    for invalid in ({"type": "page", "pageId": "orders", "artifact": "api-contract"},
                    {**target, "pageId": "orders"}, {**target, "endpointId": ""}):
        with pytest.raises(ValidationError):
            DirectModificationInput.model_validate({**payload, "target": invalid})
    with pytest.raises(ValidationError):
        DirectModificationInput.model_validate({**payload, "approvedPaths": ["backend/orders.py"]})
    path = tmp_path / WORKSPACE_ARTIFACT_DIR / "plans/technical-plan.json"
    path.parent.mkdir(parents=True)
    plan = {
        "artifact_type": "technical-plan", "confirmation_status": "confirmed", "architecture": {},
        "entities": [], "pages": [], "api_contracts": [
            {"id": "other", "endpoints": [{"id": "other.list", "name": "其他", "method": "GET", "path": "/other"}]},
            {"id": "orders", "endpoints": [{"id": "list", "name": "查询订单", "method": "GET",
                "path": "/api/orders", "parameters": [{"in": "query", "name": "pageNo", "schema": {"type": "integer"}}]}]},
        ],
    }
    plan.update(parse_source(render_source(plan)))
    persist_technical(path, plan)
    state = {"workspace": str(tmp_path), "change_target": target, "request": "增加状态查询参数"}
    context = _workspace_snapshot_for_classification(state)
    assert context["currentTarget"]["name"] == "查询订单"
    assert context["currentTarget"]["fields"][0]["path"] == "pageNo"
    prompt = _direct_modification_classifier_prompt(user_request=state["request"], conversation_summary="",
                                                   workspace_snapshot=context)
    assert "已确认 API 契约" in prompt and "/api/orders" in prompt and "/other" not in prompt
    monkeypatch.setattr("app.graph.nodes.direct_modification.answer_workspace_question",
                        lambda **kwargs: kwargs["user_request"])
    question = respond_to_workspace_question({**state, "request": "有什么查询参数？"})["conversation_response"]
    assert "有什么查询参数？" in question and "pageNo" in question and "/other" not in question
    decision = DirectModificationDecision(intent="formal_revision", scope="formal_revision", confidence=1,
        reason="调整订单查询契约", clarification_question="", formal_branch="workbench_plan_revision",
        earliest_artifact="technical-plan", revision_type="technical_contract_change")
    monkeypatch.setattr("app.graph.nodes.direct_modification.classify_direct_modification_intent", lambda **_: decision)
    result = classify_direct_modification(state)
    assert result["clarification"]["mode"] == "revision_impact_confirmation"
    assert result["revision_impact"]["formalBranch"] == "workbench_plan_revision"
    assert result["revision_impact"]["affectedResources"] == ["endpoint:list"]
    assert _route_classification({**state, **result}) == "finalize"
    # 用独立工作区执行真实的确认登记和交接，批准只开启技术规划草稿，保留原接口身份。
    original = path.read_bytes()
    write_application_lifecycle(tmp_path, create_application_lifecycle(application_id="orders", application_name="订单"))
    _persist_revision_impact(workspace_root=str(tmp_path), source_thread_id="thread", source_run_id="run",
                             request=state["request"], state={**state, **result})
    pending = load_application_lifecycle(tmp_path)
    assert pending.active_formal_revision is None
    assert pending.pending_revision_impact.target.model_dump(by_alias=True, exclude_none=True) == target
    active = submit_revision_impact(tmp_path, interaction_id=result["revision_impact"]["interactionId"], decision="approved")
    assert active.status == "drafting" and active.current_artifact == "technical-plan"
    assert active.target.model_dump(by_alias=True, exclude_none=True) == target
    assert path.read_bytes() == original
    decision = DirectModificationDecision(intent="implementation_fix", scope="direct", confidence=1,
        reason="改实现", clarification_question="", target_paths=("backend/orders.py",))
    result = classify_direct_modification(state)
    assert result["clarification"]["mode"] == "direct_modification_clarification"
    assert not result["direct_modification_target_paths"]
    assert _route_classification({**state, "status": "in_progress", "conversation_intent": "workspace_question"}) == "answer_workspace"
    assert _route_classification({**state, "status": "in_progress", "conversation_intent": "implementation_fix"}) == "finalize"
    with pytest.raises(ValueError, match="不能确认代码修改"):
        _direct_confirmation_continuation(thread_id="thread", checkpoint_values={
            **state, "status": "requires_user_input", "conversation_intent": "implementation_fix",
            "clarification": {"mode": "implementation_fix_confirmation"}},
            request=DirectModificationInput.model_validate({**payload, "handoffDecision": "approved"}))


def test_direct_modification_input_rejects_incomplete_target() -> None:
    """接口目标缺少稳定标识时应在协议边界拒绝请求。"""

    with pytest.raises(ValidationError, match="apiContractId 和 endpointId"):
        DirectModificationInput.model_validate(
            {
                "workspaceRoot": "/tmp/demo",
                "target": {"type": "endpoint", "apiContractId": "orders"},
            }
        )


def test_direct_modification_input_accepts_element_context() -> None:
    """自由协作请求应保留结构化 DOM 标签和源码行列。"""

    request = DirectModificationInput.model_validate(
        {
            "workspaceRoot": "/tmp/demo",
            "elementContext": {
                "tagName": "BUTTON",
                "sourcePath": "/src/pages/PageAgeEntry/index.tsx",
                "line": 24,
                "column": 7,
            },
        }
    )

    assert request.element_context is not None
    assert request.element_context.model_dump(by_alias=True) == {
        "tagName": "button",
        "sourcePath": "/src/pages/PageAgeEntry/index.tsx",
        "line": 24,
        "column": 7,
    }


@pytest.mark.parametrize(
    "element_context",
    [
        {
            "tagName": "div onclick=bad",
            "sourcePath": "/src/page.tsx",
            "line": 1,
            "column": 1,
        },
        {
            "tagName": "div",
            "sourcePath": "/src/../secret.tsx",
            "line": 1,
            "column": 1,
        },
        {
            "tagName": "div",
            "sourcePath": "/src/page.tsx",
            "line": 0,
            "column": 1,
        },
    ],
)
def test_direct_modification_input_rejects_invalid_element_context(
    element_context: dict[str, object],
) -> None:
    """协议边界应拒绝非法标签、越界路径和非正行列。"""

    with pytest.raises(ValidationError):
        DirectModificationInput.model_validate(
            {"workspaceRoot": "/tmp/demo", "elementContext": element_context}
        )


def test_resolve_direct_element_context_maps_preview_path(tmp_path) -> None:
    """预览 /src/ 路径应解析到当前工作区实际前端文件。"""

    source_file = tmp_path / "frontend" / "src" / "pages" / "PageAgeEntry" / "index.tsx"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("export default null\n", encoding="utf-8")
    request = DirectModificationInput.model_validate(
        {
            "workspaceRoot": str(tmp_path),
            "elementContext": {
                "tagName": "button",
                "sourcePath": "/src/pages/PageAgeEntry/index.tsx",
                "line": 24,
                "column": 7,
            },
        }
    )

    resolved = resolve_direct_element_context(
        request.element_context,
        workspace_root=str(tmp_path),
    )

    assert resolved["workspacePath"] == "frontend/src/pages/PageAgeEntry/index.tsx"
    assert resolved["tagName"] == "button"


def test_resolve_direct_element_context_rejects_missing_file(tmp_path) -> None:
    """预览源码文件不存在时应要求重新选择，而不是静默降级定位。"""

    request = DirectModificationInput.model_validate(
        {
            "workspaceRoot": str(tmp_path),
            "elementContext": {
                "tagName": "div",
                "sourcePath": "/src/missing.tsx",
                "line": 1,
                "column": 1,
            },
        }
    )

    with pytest.raises(ValueError, match="重新选择元素"):
        resolve_direct_element_context(request.element_context, workspace_root=str(tmp_path))


def test_direct_classification_context_and_projection_include_target() -> None:
    """分类上下文和公开投影都应携带当前目标，避免指代丢失。"""

    state = {
        "request": "把这个接口的错误提示改清楚",
        "phase": "conversation",
        "status": "in_progress",
        "change_id": "chg_01",
        "change_target": {
            "type": "endpoint",
            "apiContractId": "orders",
            "endpointId": "orders.list",
        },
        "workspace_snapshot_summary": {"revision": "abc"},
        "element_context": {
            "tagName": "button",
            "sourcePath": "/src/pages/Orders.tsx",
            "line": 12,
            "column": 5,
            "workspacePath": "frontend/src/pages/Orders.tsx",
        },
    }

    context = _workspace_snapshot_for_classification(state)
    summary = direct_summary(state, status="in_progress")
    public_state = public_direct_state(state)

    assert context["currentTarget"] == state["change_target"]
    assert context["currentElement"] == state["element_context"]
    assert summary["changeId"] == "chg_01"
    assert summary["target"] == state["change_target"]
    assert public_state["change_target"] == state["change_target"]


def test_conversation_capabilities_publish_optional_target_contract() -> None:
    """健康能力元数据应公开 target 和 changeId 的兼容边界。"""

    capabilities = conversation_capabilities()

    assert capabilities["targetRequired"] is False
    assert capabilities["target"]["types"]["page"] == ["pageId"]
    assert capabilities["target"]["types"]["endpoint"] == [
        "apiContractId",
        "endpointId",
    ]
    assert capabilities["changeIdSupported"] is True
    assert capabilities["elementContext"]["fields"] == [
        "tagName",
        "sourcePath",
        "line",
        "column",
    ]

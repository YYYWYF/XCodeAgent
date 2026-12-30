from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.application_revision import (
    FormalRevisionBranch,
    StartRevisionRequest,
)
from app.domain.execution_recovery import DurableExecutionRecord
from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.protocols.application_planning_recovery_projection import (
    ApplicationPlanningRecoveryProjection,
)
from app.protocols.application_lifecycle import application_lifecycle_input
from app.protocols.workflow import build_workflow_ag_ui_stream
from app.services.execution_recovery_lineage import (
    RecoveryLineageResolution,
)
from app.services.ui_design_generator import load_page_code
from app.services.ui_design_project_setup import ui_design_project_dir
from app.workspace.spec_documents import (
    workspace_root,
)
from app.services.requirement_spec import (
    SaveRequirementSpecDraftRequest,
    save_requirement_spec_draft,
)


REQUIREMENT_SPEC_DRAFT_EVENT_NAME = "requirement-spec-draft"
logger = logging.getLogger("uvicorn.error")


class ApplicationPlanningRecoveryRequest(BaseModel):
    """校验规划读取或继续所需的工作区和应用定位字段。"""

    model_config = ConfigDict(extra="forbid")

    action: Literal["resolve_thread", "get", "continue", "enter_development", "development_entry", "edit_step"]
    workspaceRoot: str = Field(min_length=1)
    applicationId: str | None = None
    candidateThreadIds: list[str] = Field(default_factory=list)
    step: int | None = Field(default=None, strict=True, ge=1, le=5)
    sourceRunId: str | None = Field(default=None, min_length=1, max_length=256)
    gateId: str | None = Field(default=None, min_length=1, max_length=256)


class StartPlanningRevisionRequest(StartRevisionRequest):
    """正式修改携带来源 Thread，用其 checkpoint 取原确认卡的完整事实。"""
    sourceThreadId: str = Field(min_length=1)
    sourceRunId: str = Field(min_length=1)


async def _build_application_planning_recovery_projection(
    *, workspace: str, thread_id: str, graph: Any, snapshot: Any,
    source: DurableExecutionRecord | None,
    lineage_resolution: RecoveryLineageResolution | None = None,
) -> ApplicationPlanningRecoveryProjection:
    """所有规划读取共用节点事实，不从 lifecycle 或恢复 lineage 判断是否可以继续。"""
    from app.services.planning_recovery_facts import read_planning_facts, planning_continue_projection
    facts = await read_planning_facts(workspace, thread_id, graph, snapshot=snapshot)
    if facts.source is None:
        facts.source = source
    return await planning_continue_projection(facts, thread_id, graph)

def application_page_planning_capabilities() -> dict[str, Any]:
    """发布设计阶段、计划阶段及其显式入口门禁的 AG-UI 能力。"""

    return {
        "name": "application-page-planning",
        "endpoint": "/application-page-planning/run",
        "transport": "ag-ui-sse",
        "eventProtocol": "devagentstudio.workflow.event.v1",
        "stateSnapshotKey": "workflow",
        "technicalPlanComparison": {
            "baselineField": "technical_plan_baseline",
            "documentReferenceField": "state.artifactRefs.technical_plan_baseline",
            "baselineSource": "current-operation-input",
            "artifactReadEndpoint": "/workflow-artifacts/run",
            "readOnly": True,
        },
        "customEventName": "workflow-run",
        "recoveryActionField": "forwardedProps.applicationPlanningRecovery",
        "recoveryActions": ["resolve_thread", "get", "continue", "enter_development", "development_entry", "edit_step"],
        "threadResolution": {"customEventName": "planning-thread-resolved", "stateSnapshotKey": "planningThread", "readOnly": True},
        "recoveryAuthority": ["runtime", "thread-checkpoint", "documents"],
        "stageHandoff": {
            "requestField": "forwardedProps.planningStageHandoff", "customEventName": "planning-stage-handoff",
            "stateSnapshotKey": "planningStageHandoff", "distinctThreadRequired": True,
            "currentThreadField": "threadId", "currentThreadSource": "runtime-or-history-checkpoint",
            "sourceVersionRequired": True, "preservesConfirmationGates": True,
        },
        "requirementAuthorization": {
            "requestField": "forwardedProps.requirementAuthorization",
            "action": "preview", "customEventName": "requirement-authorization",
            "stateSnapshotKey": "requirementAuthorization", "readOnly": True,
        },
        "technicalPlanningConfiguration": {
            "requestField": "forwardedProps.technicalPlanningConfiguration",
            "actions": ["read", "save", "prepare", "inventory", "contract", "designTables", "generateTableSql", "inspectTables", "executeTable", "verifyTables",
                        "recommendSource", "reviseSource", "confirmSources", "readBatch", "startBatch", "processBatchItem", "retryBatchItem", "saveAnswers", "discardRevision", "cancelQuestion"],
            "contractReview": {
                "saveFields": ["target", "reviewId", "decisions"],
                "decisionFields": ["mode", "answers", "note"],
                "modes": ["supplement", "infer", "adjust", "keep", "revise", "explain"],
                "conflictKinds": ["source", "request", "revision_source"],
                "discardFields": ["target", "reviewId", "draftId"],
                "cancelFields": ["target", "mode", "questionId"],
                "problemKinds": ["unmatched", "gap", "clarify", "conflict"],
                "revisionAdditionField": "requirementAddition",
            },
            "inputProjection": "clarification.planningInputs",
            "contractRevisionEntry": {"step": 4, "field": "clarification.contractRevision",
                                      "fields": ["pageId", "name", "feedback"]},
            "inventoryRevision": {"action": "inventory", "flag": "incremental",
                                  "reviewField": "inventoryReview", "pendingField": "pendingUpdates",
                                  "coverageField": "coveredContracts", "resultField": "inventoryChanges"},
            "optionalStepFields": {"2": ["reuseContracts"], "3": ["targets", "tableDesigns"]},
            "externalTableDesign": {
                "actions": ["designTables", "generateTableSql"], "sourceIdRequiredForCreate": False,
                "previewOnly": True, "binding": "importedTables",
            },
            "stepFields": {"1": ["configurationChanged"], "2": ["items"], "3": ["sources", "usage"], "4": []},
            "sourceUsageRules": {"field": "usageRules", "maxLength": 2000, "requiredFor": []},
            "composeSource": {"kind": "compose", "rulesRequiredForContract": False,
                              "optionalResources": ["tables", "operations"]},
            "singleContractFields": ["sources", "usage", "target", "contract"],
            "batchContractFields": ["selections", "usage"],
            "sourceBatch": {
                "revisionAction": "reviseSource", "revisionFields": ["target", "matchId", "source", "feedback"],
                "confirmationAction": "confirmSources", "approvalFields": ["target", "matchId", "source"],
                "entryConfirmationFields": ["matchId", "sourceConfirmed"],
                "step": 3, "modes": ["match"], "startFields": ["mode", "targets"],
                "readFields": ["mode"], "processFields": ["mode", "batchId", "target"],
                "retryFields": ["mode", "target", "source", "feedback"], "resultField": "batch",
            },
            "contractBatch": {
                "step": 4, "modes": ["generate"], "selectionFields": ["target", "draftId"],
                "startFields": ["mode", "targets"], "targetFields": ["target", "source"],
                "readFields": ["mode"], "processFields": ["mode", "batchId", "target"],
                "retryFields": ["mode", "target", "source", "feedback"],
                "resultField": "batch", "itemDeltaAction": "processBatchItem",
                "draftFlag": "saveDraft", "draftRevisionField": "draftId",
                "itemStates": ["queued", "running", "interrupted", "matched", "ready", "question", "failed"],
            },
            "stepConfirmationAction": "confirm_planning_step",
            "customEventName": "technical-planning-configuration",
            "stateSnapshotKey": "technicalPlanningConfiguration",
        },
        "workflowActions": ["retry_template_reconcile"],
        "phases": [
            "requirements",
            "product_planning",
            "ui_confirmation",
            "planning_stage_entry",
            "technical_planning",
            "template_reconcile",
        ],
        "designChange": {
            "requestField": "forwardedProps.applicationPlanningInteraction",
            "conversationTargetField": "conversationTarget",
            "conversationTargets": ["requirements", "ui_confirmation"],
            "targetStartsExecution": True,
            "intentNode": "design_intent_analysis",
            "intents": [
                "chat",
                "read_only",
                "requirement_change",
                "ui_change",
                "clarification",
                "out_of_scope",
            ],
            "changeLevels": ["requirement", "product_behavior", "ui", "none"],
            "targets": ["requirements", "product_planning", "ui_confirmation"],
            "nonMutatingIntents": [
                "chat",
                "read_only",
                "clarification",
                "out_of_scope",
            ],
            "suggestedPhases": ["planning", "development", "test", "none"],
            "stageThreads": "independent",
            "incrementalArtifacts": True,
            "existingArtifactsStateField": "design_change_existing_artifacts",
            "conversationResultStateField": "productConversationResult",
            "nonMutatingArtifactPresentation": "preserve",
            "resumePrimitive": "langgraph-interrupt-command",
            "formalRevisionAction": "start_design_revision",
            "historicalStagesReadOnly": True,
            "completedApplicationChangeEntry": "development",
            "technicalRevisionAction": "start_technical_revision",
            "clientNodeSelectionAllowed": False,
        },
        "confirmationArtifacts": [
            "requirement_spec",
            "product_plan",
            "ui_designs",
            "technical_plan",
        ],
        "clarificationModes": {
            "planningStageEntry": "planning_stage_entry_confirmation",
            "technicalPlanConfirmation": "technical_plan_confirmation",
            "technicalPlanGenerationError": "technical_plan_generation_error",
            "technicalPlanRevisionClarification": "technical_plan_revision_clarification",
        },
        "technicalPlanningOutput": {
            "customEventName": "technical-planning.output", "kinds": ["text", "activity", "retry"],
            "steps": ["generate", "validate", "repair"], "validationDetailField": "detail",
            "identityFields": ["runId", "threadId"], "reasoningIncluded": False,
        },
        "artifactSchemas": {
            "product_plan": "product-plan",
            "ui_designs": "ui-manifest.v3",
            "technical_plan": "technical-plan",
        },
        "uiDesignActions": ["select_template", "regenerate", "adjust_pages", "skip"],
        "editableArtifacts": {
            "requirement_spec": {
                "requestField": "forwardedProps.editedRequirementSpec",
                "saveActionField": "forwardedProps.requirementSpecDraft",
                "actions": ["read", "save"],
                "saveFields": ["spec.markdown", "spec.sourceSha256"],
                "writes": [
                    "drafts/specs/product.md",
                    "drafts/specs/product.json",
                ],
                "promotesTo": [
                    "specs/product.md",
                    "specs/product.json",
                ],
            }
        },
        "draftArtifacts": {
            "technical_plan": {
                "readField": "forwardedProps.technicalPlanDocument",
                "readEvent": "technical-plan-document",
                "writes": ["drafts/plans/technical-plan.md", "drafts/plans/technical-plan.json"],
                "promotesTo": ["plans/technical-plan.md", "plans/technical-plan.json"],
            },
            "product_plan": {
                "writes": [
                    "drafts/specs/product.md",
                    "drafts/specs/product.json",
                ],
                "promotesTo": [
                    "specs/product.md",
                    "specs/product.json",
                ],
            }
        },
        "writesApplicationJsonAfterConfirmation": False,
        "artifactDirectories": [
            ".devagentstudio/drafts/specs",
            ".devagentstudio/drafts/plans",
            ".devagentstudio/specs",
            ".devagentstudio/plans",
        ],
        "workspaceGate": "planning-artifacts",
        "mainWorkflowIndependent": True,
        "technicalPlanningConversation": {
            "requestField": "forwardedProps.technicalPlanningConversation",
            "actions": ["classify", "prepare_revision", "revise", "revise_design"],
            "conversationTargetField": "conversationTarget",
            "conversationTargets": ["technical_planning", "requirements", "ui_confirmation"],
            "targetStartsExecution": True,
            "conversationPhases": ["product", "planning"],
            "modelThreadSource": "threadId",
            "upstreamRevisionRequiresStageHandoff": True,
            "readOnlyClassification": True,
            "revisionRequiresExistingPlan": True,
            "explicitTechnicalTargetAllowsInitialGeneration": True,
            "revisionRequiresCurrentSourceRunAndCheckpoint": True,
            "generationNode": "technical_planning_generate",
        },
    }


def build_application_page_planning_ag_ui_stream(
    *,
    graph: Callable[..., Any],
    payload: dict[str, Any],
    accept: str | None = None,
) -> AsyncIterator[str]:
    """使用主 Workflow 的稳定 AG-UI 投射运行独立两节点 Graph。"""

    # 专用端点的范围由服务端固定，确保重启或恢复时仍从创建规划节点续跑。
    normalized_payload = {
        **payload,
        "workflowScope": "application_planning",
    }
    stage_handoff = (payload.get("forwardedProps") or {}).get("planningStageHandoff")
    if stage_handoff is not None:
        from app.protocols.planning_stage_handoff import build_planning_stage_handoff_stream

        return build_planning_stage_handoff_stream(graph=graph, payload=normalized_payload, raw=stage_handoff, accept=accept)
    authorization_preview = (payload.get("forwardedProps") or {}).get("requirementAuthorization")
    if authorization_preview is not None:
        from app.protocols.requirement_authorization import build_requirement_authorization_stream

        return build_requirement_authorization_stream(payload=normalized_payload, raw=authorization_preview, accept=accept)
    technical_document = (payload.get("forwardedProps") or {}).get("technicalPlanDocument")
    configuration = (payload.get("forwardedProps") or {}).get("technicalPlanningConfiguration")
    if configuration is not None:
        from app.protocols.technical_planning_configuration import technical_planning_configuration_stream

        return technical_planning_configuration_stream(graph=graph, payload=normalized_payload, raw=configuration, accept=accept)
    if technical_document is not None:
        from app.protocols.technical_plan_document import technical_document_stream
        return technical_document_stream(normalized_payload, technical_document, accept)
    technical_message = (payload.get("forwardedProps") or {}).get("technicalPlanningConversation")
    if technical_message is not None:
        from app.protocols.technical_planning_conversation import build_technical_planning_conversation_stream

        return build_technical_planning_conversation_stream(
            graph=graph, payload=normalized_payload, raw=technical_message, accept=accept,
        )
    forwarded = normalized_payload.get("forwardedProps") or {}
    if forwarded.get("workflowAction") == "product_stage_conversation":
        async def reject_historical_conversation() -> AgUiActionResult:
            """历史需求阶段仅可查看，正式修改必须由开发会话的影响确认进入。"""

            raise ValueError("需求阶段仅供查看历史会话。如需新增或调整需求，请在开发阶段提出。")

        return build_ag_ui_action_stream(payload=normalized_payload, event_name="workflow-run", state_key="workflow",
            run_id_prefix="historical-planning", operation=reject_historical_conversation, accept=accept,
            error_message_prefix="历史阶段不可发起对话", register_workspace_run=False)
    start_design_revision = _start_design_revision_input(normalized_payload)
    if start_design_revision is not None:
        async def revision_stream():
            """先读来源确认事实，再把足够上下文交给原规划执行器。"""
            try:
                prepared, state = await _prepare_start_design_revision_payload(normalized_payload, start_design_revision)
                stream = build_workflow_ag_ui_stream(graph=graph, payload=prepared, accept=accept, _server_resume_state=state)
            except Exception as exc:
                stream = _build_start_design_revision_error_stream(payload=normalized_payload, error=exc,
                    action=str(forwarded.get("workflowAction") or "start_design_revision"), accept=accept)
            async for frame in stream:
                yield frame
        return revision_stream()
    try:
        retry_template_reconcile = _retry_template_reconcile_input(normalized_payload)
    except Exception as exc:
        return _build_start_design_revision_error_stream(
            payload=normalized_payload,
            error=exc,
            action="retry_template_reconcile",
            accept=accept,
        )
    if retry_template_reconcile:
        try:
            normalized_payload = _prepare_retry_template_reconcile_payload(
                normalized_payload,
            )
        except Exception as exc:
            return _build_start_design_revision_error_stream(
                payload=normalized_payload,
                error=exc,
                action="retry_template_reconcile",
                accept=accept,
            )
    draft_input = _requirement_spec_draft_input(normalized_payload)
    if draft_input is not None:
        return _build_requirement_spec_draft_ag_ui_stream(
            payload=normalized_payload,
            draft_input=draft_input,
            accept=accept,
        )
    recovery_input = _application_planning_recovery_input(normalized_payload)
    if recovery_input is not None:
        return _build_application_planning_recovery_ag_ui_stream(graph=graph, payload=normalized_payload,
            recovery_input=recovery_input, accept=accept)
    if application_lifecycle_input(normalized_payload) is not None:
        return _build_unsupported_lifecycle_ag_ui_stream(
            payload=normalized_payload,
            accept=accept,
        )
    return build_workflow_ag_ui_stream(
        graph=graph,
        payload=normalized_payload,
        accept=accept,
    )




def _build_application_planning_recovery_ag_ui_stream(*, graph, payload, recovery_input, accept):
    """统一原有读取入口，创建规划继续只由本机现场和文档决定。"""
    from app.protocols.planning_recovery import build_planning_recovery_stream
    try:
        request = ApplicationPlanningRecoveryRequest.model_validate(recovery_input)
    except ValueError as error:
        async def rejected(reason=error):
            """动作输入错误仍通过统一 AG-UI 生命周期返回。"""
            raise reason
        return build_ag_ui_action_stream(payload=payload, event_name="workflow-run", state_key="workflow", operation=rejected,
            accept=accept, run_id_prefix="application-planning-recovery", error_message_prefix="恢复应用规划失败",
            register_workspace_run=False)
    return build_planning_recovery_stream(graph=graph, payload=payload, request=request, accept=accept)


def _with_page_code(manifest: dict[str, Any], state_values: dict[str, Any]) -> dict[str, Any]:
    """给正式 manifest 的每页补回 `code`，供确认界面渲染预览。

    `persisted_ui_manifest` 落盘时刻意剥离了 `code`（源码是运行时数据，不入库），
    但确认界面要靠它渲染预览、「查看设计稿」按钮也按它判可用性。重新打开工作区时
    只读 checkpoint + 磁盘 manifest，不回填的话每一页都点不开 —— 本轮新生成的
    和从上一轮继承来的一视同仁。

    读不到某个页面的源码就原样留空：按钮禁用总好过报错。
    """

    pages = manifest.get("pages")
    if not isinstance(pages, list):
        return manifest
    project_dir = str(ui_design_project_dir(workspace_root(state_values)))
    enriched: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict) or page.get("code"):
            enriched.append(page)
            continue
        page_key = str(page.get("page_key") or "").strip()
        code = load_page_code(project_dir, page_key) if page_key else None
        enriched.append({**page, "code": code} if code else page)
    return {**manifest, "pages": enriched}


def _build_requirement_spec_draft_ag_ui_stream(
    *,
    payload: dict[str, Any],
    draft_input: dict[str, Any],
    accept: str | None,
) -> AsyncIterator[str]:
    """把需求草稿保存投射为不续跑 Graph 的完整 AG-UI 生命周期。"""

    async def operation() -> AgUiActionResult:
        """校验草稿、同步正式文档并返回新的前端展示状态。"""

        request = SaveRequirementSpecDraftRequest.model_validate(draft_input)
        result = save_requirement_spec_draft(request)
        return AgUiActionResult(
            data={"action": request.action, **result},
            message="需求文档修改已保存。" if request.action == "save" else "已读取需求文档。",
        )

    return build_ag_ui_action_stream(
        payload=payload,
        event_name=REQUIREMENT_SPEC_DRAFT_EVENT_NAME,
        state_key="requirementSpecDraft",
        run_id_prefix="requirement-spec-draft",
        operation=operation,
        error_message_prefix="需求文档处理失败",
        error_data=lambda _exc: {"action": draft_input.get("action")},
        accept=accept,
    )


def _build_unsupported_lifecycle_ag_ui_stream(
    *,
    payload: dict[str, Any],
    accept: str | None,
) -> AsyncIterator[str]:
    """用完整 AG-UI 失败生命周期拒绝旧端点上的 lifecycle 动作。"""

    async def operation() -> AgUiActionResult:
        """阻止 lifecycle 载荷误触发应用规划 Graph。"""

        raise ValueError(
            "applicationLifecycle 动作仅支持 /application-lifecycle/run。"
        )

    return build_ag_ui_action_stream(
        payload=payload,
        event_name="workflow-run",
        state_key="workflow",
        run_id_prefix="application-page-planning",
        operation=operation,
        error_message_prefix="应用规划请求失败",
        error_data=lambda _exc: {"action": "unsupported_application_lifecycle"},
        accept=accept,
    )


def _requirement_spec_draft_input(payload: dict[str, Any]) -> dict[str, Any] | None:
    """从 AG-UI forwardedProps 读取可选的需求草稿保存请求。"""

    forwarded_props = payload.get("forwardedProps")
    if not isinstance(forwarded_props, dict):
        return None
    value = forwarded_props.get("requirementSpecDraft")
    return value if isinstance(value, dict) else None


def _application_planning_recovery_input(
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    """从 AG-UI forwardedProps 读取规划事实或继续生成动作。"""

    forwarded_props = payload.get("forwardedProps")
    if not isinstance(forwarded_props, dict):
        return None
    value = forwarded_props.get("applicationPlanningRecovery")
    return value if isinstance(value, dict) else None


def _start_design_revision_input(payload: dict[str, Any]) -> dict[str, Any] | None:
    """读取设计或技术规划回退 action 的 revisionRequest，不接受客户端节点字段。"""

    forwarded_props = payload.get("forwardedProps")
    if not isinstance(forwarded_props, dict):
        return None
    action = str(forwarded_props.get("workflowAction") or "").strip()
    if action not in {"start_design_revision", "start_technical_revision"}:
        return None
    for key in ("resumeFrom", "resume_from", "node"):
        if key in forwarded_props or key in payload:
            raise ValueError("revision action 不接受客户端节点或 resume_from。")
    value = forwarded_props.get("revisionRequest")
    if not isinstance(value, dict):
        raise ValueError("revision action 必须提供 revisionRequest。")
    return value


def _retry_template_reconcile_input(payload: dict[str, Any]) -> bool:
    """识别模板更新重试意图，并拒绝客户端选择 Graph 节点。"""

    forwarded_props = payload.get("forwardedProps")
    if not isinstance(forwarded_props, dict):
        return False
    if str(forwarded_props.get("workflowAction") or "").strip() != "retry_template_reconcile":
        return False
    for key in ("resumeFrom", "resume_from", "node"):
        if key in forwarded_props or key in payload:
            raise ValueError("retry_template_reconcile 不接受客户端节点或 resume_from。")
    return True


def _prepare_retry_template_reconcile_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """模板卡的重试沿相同 Thread 进入事实恢复，不读取 lifecycle 或旧 Attempt 决定资格。"""
    forwarded = dict(payload.get("forwardedProps") or {})
    application = forwarded.get("application") or {}
    workspace = str(forwarded.get("workspaceRoot") or application.get("workspaceRoot") or "").strip()
    return {**payload, "forwardedProps": {**forwarded, "applicationPlanningRecovery": {
        "action": "continue", "workspaceRoot": workspace, "applicationId": application.get("id"),
    }}}


async def _prepare_start_design_revision_payload(payload: dict[str, Any], raw_request: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """原影响确认只从来源 Thread checkpoint 取事实，交给目标 Runtime 持久化执行。"""
    from uuid import uuid4
    from app.persistence.checkpoints import workflow_checkpointer
    from app.services.technical_planning_retry import prepare_technical_planning_retry

    request = StartPlanningRevisionRequest.model_validate(raw_request)
    forwarded = dict(payload.get("forwardedProps") or {})
    workspace = str(forwarded.get("workspaceRoot") or (forwarded.get("application") or {}).get("workspaceRoot") or "")
    saver = await workflow_checkpointer(workspace=workspace)
    saved = await saver.aget_tuple({"configurable": {"thread_id": request.sourceThreadId, "checkpoint_ns": ""}})
    values = dict(saved.checkpoint.get("channel_values") or {}) if saved else {}
    impact = dict(values.get("revision_impact") or {})
    if impact.get("interactionId") != request.confirmed_impact.interaction_id:
        raise ValueError("请使用来源会话当前的正式修改确认卡。")
    change_id = "chg_" + uuid4().hex
    original = str(values.get("request") or request.request)
    target = values.get("change_target") or request.target.model_dump(mode="python", by_alias=False)
    revision = {"changeId": change_id, "formalBranch": impact["formalBranch"],
        "sourceThreadId": request.sourceThreadId, "sourceRunId": request.sourceRunId,
        "impactInteractionId": impact["interactionId"], "request": original, "target": target,
        "earliestArtifact": impact["earliestArtifact"]}
    state = {"workspace": workspace, "workflow_scope": "application_planning", "request": original,
        "change_id": change_id, "change_target": target, "formal_revision": revision,
        "revision_source_handoff_complete": False,
        # 每份产物首次输入只读正式版；本轮生成后再沿用本轮草稿，不清理磁盘旧稿。
        "formal_revision_pending_artifacts": ["requirement_spec", "product_plan", "ui_designs", "technical_plan"]}
    design = impact["formalBranch"] == FormalRevisionBranch.DESIGN_STAGE_REVISION.value
    entry = "design_intent_analysis" if design else "technical_planning_begin"
    if design:
        state["design_revision_intent"] = {"changeId": change_id, "interactionId": impact["interactionId"]}
        state["product_stage_conversation"] = False
    elif (impact.get("revisionType") == "technical_contract_change"
          and (values.get("change_target") or {}).get("type") == "endpoint"):
        # 只消费来源会话已确认的目标，沿用契约确认门（界面第三步），不提前生成整份规划。
        from app.services.planning_contract_revision_entry import contract_revision_entry

        state.update(contract_revision_entry(state))
        # 入口节点也用于设计阶段结束；显式记录目标阶段，使刷新后仍恢复到技术规划。
        state["planning_stage_handoff"] = {
            "workspaceRoot": workspace, "applicationId": forwarded.get("applicationId") or (forwarded.get("application") or {}).get("id"),
            "sourceThreadId": request.sourceThreadId, "sourceRunId": request.sourceRunId, "targetPhase": "planning",
        }
        entry = "planning_stage_entry"
    else:
        # 从开发阶段新发起的技术修订只读取正式计划；旧草稿留在原处，生成后直接覆盖。
        state.update(prepare_technical_planning_retry(state, new_request=original, allow_initial_generation=True))
    return ({**payload, "request": original, "resumeFrom": entry,
        "forwardedProps": {**forwarded, "workflowAction": None, "revisionRequest": None}}, state)


def _build_start_design_revision_error_stream(
    *,
    payload: dict[str, Any],
    error: Exception,
    action: str,
    accept: str | None,
) -> AsyncIterator[str]:
    """把可预期的 design handoff 拒绝包装为完整 AG-UI 失败生命周期。"""

    async def operation() -> AgUiActionResult:
        """在标准 action stream 内重新抛出已校验的业务错误。"""

        raise error

    return build_ag_ui_action_stream(
        payload=payload,
        event_name="workflow-run",
        state_key="workflow",
        run_id_prefix="start-design-revision",
        operation=operation,
        error_message_prefix=(
            "返回技术计划阶段失败"
            if action == "start_technical_revision"
            else "返回设计阶段失败"
        ),
        # 此端点由 Workflow 客户端消费，入场失败同样提供可识别的终态投影。
        error_data=lambda exc: {
            "action": action,
            "summary": {
                "status": "failed",
                "phase": "design_intent_analysis" if action == "start_design_revision" else "technical_planning",
                "message": f"{type(exc).__name__}: {exc}",
            },
            "events": [],
            "state": {"workflow_scope": "application_planning"},
        },
        accept=accept,
    )

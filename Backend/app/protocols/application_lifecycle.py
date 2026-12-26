"""应用生命周期独立 AG-UI 动作协议。"""

from __future__ import annotations
import asyncio
import logging
from datetime import datetime, timezone

from typing import Any, AsyncIterator, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.execution_recovery import ExecutionRecoveryProjection
from app.services.recovery_read_diagnostic import recovery_read_error
from app.services.stage_restart import skip_stage_session_snapshot
from app.services.requirement_materials import MAX_REQUIREMENT_IMAGES
from app.services.requirement_material_images import RequirementImageUpload
from app.services.requirement_document_parser import MaterialFileRequest
from app.protocols.ag_ui_action_stream import (
    AgUiActionResult,
    build_ag_ui_action_stream,
)
from app.services.application_lifecycle import (
    ApplicationLifecycleMissingError,
    application_lifecycle_payload,
    application_lifecycle_snapshot_payload,
    completed_development_artifacts,
    cleanup_session_failed_executions,
    best_effort_delete_planning_recovery,
    end_workbench_execution,
    ensure_application_lifecycle,
    load_application_lifecycle,
)
from app.persistence.checkpoints import delete_workflow_checkpoints_for_threads
from app.persistence.execution_recovery import delete_session_execution_records, session_execution_threads
from app.protocols.workflow.run_control import workflow_run_registry
from app.services.build_task_plan_lifecycle import (
    release_session_owned_pending_build_task_plan,
)
from app.services.planning_refresh_recovery import resolve_planning_refresh_state
from app.services.workbench_progress_projection import project_workbench_progress
from app.services.workbench_result_projection import project_workbench_result
from app.services.session_workflow_projection import project_session_workflow
from app.services.execution_recovery_scanner import reconcile_workspace_recovery
from app.services.execution_recovery_projection import resolve_execution_recovery_projection
from app.services.workspace_bootstrap.coordinator import template_mutation_coordinator
from app.services.workspace_bootstrap.service import WorkspaceBootstrapService

APPLICATION_LIFECYCLE_EVENT_NAME = "application-lifecycle"
logger = logging.getLogger("uvicorn.error")


class ApplicationLifecycleApplication(BaseModel):
    """校验创建 lifecycle 所需的最小应用身份。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str = Field(min_length=1, max_length=256)
    app_name: str = Field(alias="appName", min_length=1, max_length=512)


class ApplicationLifecycleAction(BaseModel):
    """校验生命周期创建、读取、模板生成和 Session 收口动作。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", hide_input_in_errors=True)

    action: Literal[
        "create",
        "initialize_application",
        "get",
        "bootstrap_template_generation",
        "retry_bootstrap_template_generation",
        "workspace_attach",
        "prepare_document_review",
        "release_session_pending",
        "cleanup_session_failed_executions",
        "prepare_session_deletion",
        "clear_development_session",
        "skip_entity_development",
        "register_managed_database",
        "end_planning_execution",
    ]
    workspace_root: str = Field(alias="workspaceRoot", min_length=1, max_length=4096)
    application: ApplicationLifecycleApplication | None = None
    configuration: dict[str, Any] | None = None
    requirement_images: list[RequirementImageUpload] = Field(
        default_factory=list, alias="requirementImages", max_length=MAX_REQUIREMENT_IMAGES,
    )
    requirement_files: list[MaterialFileRequest] = Field(
        default_factory=list, alias="requirementFiles", max_length=64,
    )
    session_id: str | None = Field(default=None, alias="sessionId", max_length=256)
    session_thread_id: str | None = Field(default=None, alias="sessionThreadId", max_length=256)
    planning_thread_id: str | None = Field(default=None, alias="planningThreadId", min_length=1, max_length=256)
    include_recovery: bool = Field(default=True, alias="includeRecovery")
    reconcile_workspace: bool = Field(default=True, alias="reconcileWorkspace")
    entity_id: str | None = Field(default=None, alias="entityId", min_length=1, max_length=256)
    reason: str | None = Field(default=None, min_length=1, max_length=1000)
    # 发起新迭代时由调用方带入上一版本的产物进度，服务端只继承其中的 completed 事实。
    inherited_development_artifacts: dict[str, Any] | None = Field(
        default=None, alias="inheritedDevelopmentArtifacts"
    )

    @model_validator(mode="after")
    def validate_release_session_id(self) -> "ApplicationLifecycleAction":
        """要求 Session Pending 收口动作携带合法的非空 sessionId。"""

        if (self.requirement_images or self.requirement_files) and self.action != "initialize_application":
            raise ValueError("需求材料只支持随新建应用提交。")
        if self.action == "initialize_application":
            from app.services.application_config.schema import validate_application_configuration
            from app.services.application_config.initial_administrators import validate_new_admins

            if self.application is None or self.configuration is None:
                raise ValueError("初始化应用必须提供应用身份和完整配置。")
            validate_application_configuration(self.configuration)
            self.configuration["authorization"]["initialAdministratorSubjects"] = validate_new_admins(self.configuration["authorization"]["initialAdministratorSubjects"])
        session_cleanup = self.action in {"prepare_session_deletion", "clear_development_session"}
        if (self.action in {"prepare_session_deletion", "release_session_pending", "cleanup_session_failed_executions"}
                or (self.action == "clear_development_session" and self.session_id is not None)):
            if not str(self.session_id or "").strip():
                raise ValueError(f"{self.action} 必须提供合法非空的 sessionId。")
        if session_cleanup and not str(self.session_thread_id or "").strip():
            raise ValueError(f"{self.action} 必须提供 sessionThreadId。")
        if self.action in {"get", "workspace_attach", "prepare_document_review"} and (self.session_id is not None or self.session_thread_id is not None):
            if not str(self.session_id or "").strip() or not str(self.session_thread_id or "").strip():
                raise ValueError("会话结果读取必须同时提供 sessionId 和 sessionThreadId。")
            if self.planning_thread_id:
                raise ValueError("规划和会话恢复必须使用各自的读取身份。")
        if self.action == "prepare_document_review" and not (self.planning_thread_id or (self.session_id and self.session_thread_id)):
            raise ValueError("重新建立文档审阅需要当前规划线程或完整会话身份。")
        if not self.include_recovery and (self.action != "get" or self.session_id or self.planning_thread_id):
            raise ValueError("轻量生命周期读取仅用于无会话作用域的 Get。")
        if not self.reconcile_workspace and (self.action != "workspace_attach" or not self.session_id):
            raise ValueError("仅会话校准必须提供完整会话身份并使用 workspace_attach。")
        if self.action == "skip_entity_development" and (
            not str(self.entity_id or "").strip() or not str(self.reason or "").strip()
        ):
            raise ValueError("skip_entity_development 必须提供 entityId 和明确的跳过理由。")
        if self.action == "register_managed_database" and self.application is None:
            raise ValueError("注册模拟数据库必须提供当前应用身份。")
        return self


def application_lifecycle_capabilities() -> dict[str, Any]:
    """发布独立应用生命周期 AG-UI 动作能力。"""

    return {
        "name": "application-lifecycle",
        "endpoint": "/application-lifecycle/run",
        "transport": "ag-ui-sse",
        "stateFile": ".devagentstudio/application-lifecycle.json",
        "actionField": "forwardedProps.applicationLifecycle",
        "initializeApplication": {
            "optionalField": "requirementImages", "maxImages": MAX_REQUIREMENT_IMAGES,
            "fileField": "requirementFiles", "imageField": "image",
            "originalStorage": "workspace-local-inputs",
        },
        "actions": [
            "create",
            "initialize_application",
            "get",
            "bootstrap_template_generation",
            "retry_bootstrap_template_generation",
            "workspace_attach",
            "prepare_document_review",
            "release_session_pending",
            "cleanup_session_failed_executions",
            "prepare_session_deletion",
            "clear_development_session",
            "skip_entity_development",
            "register_managed_database",
            "end_planning_execution",
        ],
        "customEventName": APPLICATION_LIFECYCLE_EVENT_NAME,
        "stateSnapshotKey": "applicationLifecycle",
        "summaryRead": {"action": "get", "field": "includeRecovery", "value": False, "readOnly": True,
            "fields": ["application", "revision", "updatedAt", "activeExecutions", "resourceLocks", "activeFormalRevision", "pendingRevisionImpact", "extensions", "error"]},
        "workspaceAttach": {"returnsRecovery": True, "sessionOnlyField": "reconcileWorkspace"},
        "executionRecovery": {"field": "extensions.executionRecovery", "ownerFilter": "sessionId"},
        "documentReview": {"field": "extensions.documentReview", "prepareAction": "prepare_document_review",
            "callsModel": False, "requiresExplicitConfirmation": True},
        "workbenchProgress": {
            "field": "extensions.workbenchProgress",
            "action": "get",
            "readOnly": True,
            "identity": ["runId", "threadId", "ownerSessionId"],
            "dagGenerationSchema": "dag-generation.v1",
        },
        "workbenchResult": {
            "field": "extensions.workbenchResult", "action": "get", "readOnly": True,
            "requestFields": ["sessionId", "sessionThreadId"],
            "identity": ["runId", "threadId", "ownerSessionId"],
            "mode": "development_target_selection", "source": "current-checkpoint",
        },
        "workflowIndependent": True,
        "developmentArtifacts": {
            "targets": ["page", "endpoint"],
            "statuses": ["pending", "in_progress", "completed"],
            "changeStatusField": "changeStatus",
            "changeStatuses": ["unchanged", "changed", "unavailable"],
            "revisionReturnAnalysis": "completed-targets-only",
            "completionBoundary": "test_phase_confirmation",
            "gateField": "testEntryGate",
            "secondaryModificationResetsCompletion": False,
            "entitySkipAction": "skip_entity_development",
            "entitySkipStatus": "skipped",
            "entitySkipScope": "current-workspace-entity",
        },
    }


def application_lifecycle_input(payload: dict[str, Any]) -> dict[str, Any] | None:
    """从 forwardedProps 读取可选的生命周期 AG-UI 动作。"""

    forwarded_props = payload.get("forwardedProps")
    if not isinstance(forwarded_props, dict):
        return None
    value = forwarded_props.get("applicationLifecycle")
    return value if isinstance(value, dict) else None


async def _current_planning_refresh(workspace: str) -> dict[str, Any]:
    """读取旧任务候选后，由当前 checkpoint 确认门决定其展示优先级。"""
    return resolve_planning_refresh_state(workspace)


async def _prepare_session_deletion(request: ApplicationLifecycleAction) -> Any:
    """停掉目标会话运行，收口其生命周期，再删除独占的 Graph checkpoint。"""

    workspace = request.workspace_root
    session_id = request.session_id or ""
    state = load_application_lifecycle(workspace)
    if state is None:
        raise ApplicationLifecycleMissingError("application-lifecycle.json 不存在。")
    # 产物概览的独立线程没有会话，只能收口指定线程的页面或 API 执行。
    owned = {
        run_id: execution
        for run_id, execution in state.active_executions.items()
        if (execution.owner_session_id == session_id if session_id else
            execution.owner_session_id is None and execution.thread_id == request.session_thread_id
            and execution.scope in {"page", "endpoint"})
    }
    thread_ids = {request.session_thread_id or ""} | {
        execution.thread_id for execution in owned.values()
    }
    # 只有开发阶段退出清理才追踪已结束的独立线程，手动删除仍按原会话范围处理。
    development_cleanup = request.action == "clear_development_session"
    recorded_runs: dict[str, str] = {}
    if development_cleanup:
        recorded_runs = await session_execution_threads(workspace, session_id, thread_ids)
        thread_ids.update(recorded_runs.values())
    for run_id, execution in state.active_executions.items():
        if run_id not in owned and execution.thread_id in thread_ids:
            raise RuntimeError("该 Graph 线程仍由其它会话使用，不能删除 checkpoint。")
    for thread_id in thread_ids:
        workflow_run_registry.begin_thread_deletion(workspace, thread_id)
    try:
        for thread_id in thread_ids:
            result = await workflow_run_registry.cancel_thread(
                workspace, thread_id,
                run_ids=tuple(run_id for run_id, execution in owned.items()
                              if execution.thread_id == thread_id),
            )
            if result["remainingRunIds"] or result["remainingProcessIds"]:
                raise RuntimeError(f"会话运行或子进程仍未退出：{result}")
        # 退出只丢弃会话现场。草稿及其详细设计由产物确认入口继续读取，不写放弃标记。
        if not development_cleanup:
            await asyncio.to_thread(
                release_session_owned_pending_build_task_plan,
                {"workspace": workspace},
                owner_session_id=session_id,
            )
        for run_id in owned.keys() | recorded_runs.keys():
            if run_id in owned:
                await asyncio.to_thread(
                    end_workbench_execution, workspace, run_id=run_id, missing_ok=True,
                    preserve_formal_revision=development_cleanup,
                )
            await asyncio.to_thread(best_effort_delete_planning_recovery, workspace, run_id)
        # 线程已退出并释放占用，此后不再允许其 checkpoint 被写回。
        await delete_workflow_checkpoints_for_threads(
            workspace=workspace, thread_ids=thread_ids
        )
        if development_cleanup:
            await delete_session_execution_records(workspace, session_id, thread_ids)
        refreshed = load_application_lifecycle(workspace)
        if refreshed is None:
            raise ApplicationLifecycleMissingError("会话删除后缺少 lifecycle。")
        return refreshed
    except BaseException:
        for thread_id in thread_ids:
            workflow_run_registry.end_thread_deletion(workspace, thread_id)
        raise


def build_application_lifecycle_ag_ui_stream(
    *,
    payload: dict[str, Any],
    lifecycle_input: dict[str, Any] | None = None,
    accept: str | None = None,
    bootstrap_service: WorkspaceBootstrapService | None = None,
) -> AsyncIterator[str]:
    """执行独立生命周期动作并投射完整 AG-UI 生命周期。"""

    resolved_input = lifecycle_input or application_lifecycle_input(payload)
    if resolved_input is None:
        raise ValueError("缺少 forwardedProps.applicationLifecycle。")

    async def operation() -> AgUiActionResult:
        """校验动作并返回唯一权威 lifecycle 快照。"""

        request = ApplicationLifecycleAction.model_validate(resolved_input)
        attached_recovery: ExecutionRecoveryProjection | None = None
        skip_stage_snapshot = False
        if request.action == "initialize_application":
            from pathlib import Path
            from app.services.application_creation import initialize_application

            state, configuration = await asyncio.to_thread(
                initialize_application, request.workspace_root,
                application_id=request.application.id,
                application_name=request.application.app_name,
                configuration=request.configuration,
                thread_id=str(payload.get("threadId") or ""),
                requirement_images=request.requirement_images,
                requirement_files=request.requirement_files,
            )
            return AgUiActionResult(data={
                "action": request.action,
                "lifecycle": application_lifecycle_payload(state),
                "configuration": configuration,
                "workspaceRoot": str(Path(request.workspace_root).expanduser().resolve()),
            }, message="应用已创建，可以开始规划。")
        elif request.action == "create":
            application = request.application
            if application is None:
                raise ValueError(
                    "create 必须提供有效的 application.id 和 application.appName。"
                )
            existing = load_application_lifecycle(request.workspace_root)
            if existing is not None and existing.application.id != application.id:
                raise ValueError(
                    "当前工作区已属于另一个应用，请为新应用选择独立的项目目录。"
                )
            state = ensure_application_lifecycle(
                request.workspace_root,
                application_id=application.id,
                application_name=application.app_name,
                inherited_artifacts=completed_development_artifacts(
                    request.inherited_development_artifacts
                ),
            )
            message = "应用生命周期已创建。"
            from app.services.planning_initial_request import save_initial_request_state
            await save_initial_request_state(request.workspace_root, str(payload.get("threadId") or ""), application.id)
        elif request.action == "register_managed_database":
            from app.protocols.managed_database_registration import register_managed_database_action

            return await register_managed_database_action(
                request.workspace_root, request.application.id,
            )
        elif request.action == "end_planning_execution":
            from app.services.planning_execution_end import end_planning_execution

            if bootstrap_service is not None:
                await bootstrap_service.stop(request.workspace_root)
            await end_planning_execution(request.workspace_root, str(payload.get("threadId") or ""))
            return AgUiActionResult(data={"action": request.action, "threadId": payload.get("threadId")},
                                   message="生成已停止，已有文件已保留。")
        elif request.action == "prepare_document_review":
            from app.services.document_review_rebuild import prepare_document_review
            state = load_application_lifecycle(request.workspace_root)
            if state is None:
                raise ApplicationLifecycleMissingError("应用生命周期尚未创建。")
            await prepare_document_review(request.workspace_root, application_id=state.application.id,
                thread_id=request.planning_thread_id or request.session_thread_id or "",
                session_id=request.session_id, planning=bool(request.planning_thread_id))
            state = load_application_lifecycle(request.workspace_root)
            message = "已使用现有文档建立审阅，等待明确确认。"
        elif request.action == "get":
            from app.services.development_artifacts import refresh_development_artifacts

            # 首页摘要仍沿用已有的轻量读取，不随执行链路撤销而恢复全量扫描。
            if request.include_recovery:
                await reconcile_workspace_recovery(request.workspace_root)
                state = refresh_development_artifacts(request.workspace_root)
            else:
                state = load_application_lifecycle(request.workspace_root)
                if state is None:
                    raise ApplicationLifecycleMissingError("应用生命周期尚未创建。")
            message = "已读取应用生命周期。"
        elif request.action in {
            "bootstrap_template_generation",
            "retry_bootstrap_template_generation",
        }:
            if bootstrap_service is None:
                raise RuntimeError("Workspace Bootstrap 服务尚未初始化。")
            task = await bootstrap_service.trigger(request.workspace_root, thread_id=str(payload.get("threadId") or ""))
            result = await asyncio.shield(task)
            message = "Workspace Bootstrap 已完成，可以进入工作台。"
            data = {
                "action": request.action,
                **result,
            }
            return AgUiActionResult(data=data, message=message)
        elif request.action == "workspace_attach":
            from app.services.execution_recovery_projection import reconcile_recovery_ownership
            from app.services.development_artifacts import refresh_development_artifacts
            from app.services.workspace_bootstrap.coordinator import WorkspaceAttachResult
            attached = WorkspaceAttachResult("session", False, False)
            workspace_reconciled = False
            session_deferred = False
            if request.reconcile_workspace:
                from app.services.deletion_transaction import recover_deletion
                await asyncio.to_thread(recover_deletion, request.workspace_root)
                await reconcile_workspace_recovery(request.workspace_root)
                try:
                    attached_recovery = await reconcile_recovery_ownership(request.workspace_root)
                    workspace_reconciled = attached_recovery.error is None
                except Exception:
                    # 恢复设施错误不能阻断资产工作区；保留占用，由恢复投影呈现读取故障。
                    logger.warning("Workspace 恢复校准失败，保留原执行状态。", exc_info=True)
            if request.session_id and request.session_thread_id:
                skip_stage_snapshot = await skip_stage_session_snapshot(
                    request.workspace_root, request.session_id, request.session_thread_id)
            if request.session_id and request.session_thread_id and not skip_stage_snapshot:
                from app.services.session_checkpoint_reconciliation import reconcile_session_checkpoint
                session_deferred = await reconcile_session_checkpoint(request.workspace_root,
                    session_id=request.session_id, thread_id=request.session_thread_id) is None
            if request.reconcile_workspace:
                attached = await asyncio.to_thread(template_mutation_coordinator.attach_workspace, request.workspace_root)
                state = refresh_development_artifacts(request.workspace_root)
                from app.services.builtin_authorization_orchestrator import resume_builtin_authorization_task
                await asyncio.to_thread(resume_builtin_authorization_task, request.workspace_root)
            else:
                state = load_application_lifecycle(request.workspace_root)
            if state is None:
                raise ApplicationLifecycleMissingError("application-lifecycle.json 不存在。")
            message = "Workspace Attach 已完成。"
        elif request.action == "release_session_pending":
            released = await asyncio.to_thread(
                release_session_owned_pending_build_task_plan,
                {"workspace": request.workspace_root},
                owner_session_id=request.session_id or "",
            )
            state = load_application_lifecycle(request.workspace_root)
            if state is None:
                raise ApplicationLifecycleMissingError("application-lifecycle.json 不存在。")
            message = "已收口当前 Session 拥有的 Pending Build DAG。"
        elif request.action == "cleanup_session_failed_executions":
            state = await asyncio.to_thread(
                cleanup_session_failed_executions,
                request.workspace_root,
                request.session_id or "",
            )
            message = "已收口当前 Session 已删除后遗留的失败 Workflow execution。"
        elif request.action in {"prepare_session_deletion", "clear_development_session"}:
            state = await _prepare_session_deletion(request)
            message = ("开发会话已清理，保留开发进度和待确认计划。"
                       if request.action == "clear_development_session"
                       else "会话运行和 checkpoint 已清理，可以删除本地记录。")
        elif request.action == "skip_entity_development":
            from app.services.entity_development_skip import skip_entity_development

            state = await asyncio.to_thread(
                skip_entity_development, request.workspace_root,
                entity_id=request.entity_id or "", reason=request.reason or "",
            )
            message = "已按用户决定跳过当前实体开发，保留实体定义。"
        data = {
            "action": request.action,
            # 只读当前元数据，不扫描规划进度或签发恢复资格。
            "lifecycle": application_lifecycle_payload(state) if request.include_recovery else application_lifecycle_snapshot_payload(state),
        }
        if request.action == "workspace_attach":
            data["workspaceAttach"] = {
                "action": attached.action,
                "cleaned": attached.cleaned,
                "lifecycleChanged": attached.lifecycle_changed,
                "workspaceReconciled": workspace_reconciled and attached.action != "cleanup_failed",
                "sessionDeferred": session_deferred,
            }
        if request.action in {
            "get",
            "workspace_attach",
            "prepare_document_review",
            "release_session_pending",
            "cleanup_session_failed_executions",
            "prepare_session_deletion",
        } and request.include_recovery:
            # 恢复或收口后的投影仅附加到当前响应，不能伪装成可跨重启持久化的生命周期事实。
            data["lifecycle"]["extensions"] = {
                **dict(data["lifecycle"].get("extensions") or {}),
                "planningRefresh": await _current_planning_refresh(request.workspace_root),
            }
        if request.action in {"get", "workspace_attach", "prepare_document_review"} and request.include_recovery:
            if request.action == "get" and request.session_id and request.session_thread_id:
                skip_stage_snapshot = await skip_stage_session_snapshot(
                    request.workspace_root, request.session_id, request.session_thread_id)
            if skip_stage_snapshot:
                # 中断的测试和审查只返回重跑入口，不恢复上一轮进度和确认。
                data["lifecycle"]["extensions"].update(sessionWorkflow=None, workbenchResult=None)
            elif request.session_id and request.session_thread_id:
                data["lifecycle"]["extensions"]["sessionWorkflow"] = await project_session_workflow(
                    request.workspace_root, session_id=request.session_id, thread_id=request.session_thread_id)
                data["lifecycle"]["extensions"]["workbenchResult"] = await project_workbench_result(
                    request.workspace_root, state,
                    session_id=request.session_id, thread_id=request.session_thread_id,
                )
            review_thread = request.planning_thread_id or request.session_thread_id
            if review_thread and (request.planning_thread_id or not skip_stage_snapshot):
                from app.services.document_review_assets import project_document_review_availability
                data["lifecycle"]["extensions"]["documentReview"] = await project_document_review_availability(
                    request.workspace_root, thread_id=review_thread, planning=bool(request.planning_thread_id))
            # 复用已落盘的进度供 Renderer 重入恢复，仅附加到 AG-UI 读取结果。
            data["lifecycle"]["extensions"]["workbenchProgress"] = await asyncio.to_thread(
                project_workbench_progress, request.workspace_root, state
            )
            # Recovery 仅在读取时投射到响应；扫描后的异常执行不写回 lifecycle 文件。
            try:
                if attached_recovery is not None and not request.session_id:
                    # 初次校准已解析过现场。剔除校准期间释放的执行，下一次请求仍重新读盘。
                    recovery_projection = attached_recovery.model_copy(update={"candidates": [
                        item for item in attached_recovery.candidates
                        if item.execution_kind != "workbench" or item.source_run_id in state.active_executions
                    ]})
                else:
                    # 会话校准可能变更归属，只返回该会话此刻可用的恢复入口。
                    recovery_projection = await resolve_execution_recovery_projection(
                        request.workspace_root,
                        active_workbench_run_ids=set(state.active_executions),
                        owner_session_id=request.session_id,
                    )
            except Exception as exc:
                # 投影读取失败保留基础 GET，但必须明确标记失败，不能冒充成功空候选。
                recovery_error = recovery_read_error(exc, operation="读取应用恢复状态")
                logger.warning(
                    "recovery.projection.failed workspace=%s diagnosticId=%s error=%s",
                    request.workspace_root, recovery_error.diagnostic.diagnostic_id,
                    exc,
                    exc_info=True,
                )
                recovery_projection = ExecutionRecoveryProjection(
                    generated_at=datetime.now(timezone.utc), error=recovery_error,
                )
            # 无重试节点的执行已在退出后释放；同一 GET 必须立即返回新的 owner/资源状态。
            refreshed = load_application_lifecycle(request.workspace_root)
            if refreshed is not None and refreshed.revision > state.revision:
                extensions = data["lifecycle"]["extensions"]
                data["lifecycle"] = application_lifecycle_payload(refreshed)
                data["lifecycle"]["extensions"] = {
                    **extensions,
                    "planningRefresh": await _current_planning_refresh(request.workspace_root),
                }
            data["lifecycle"]["extensions"]["executionRecovery"] = recovery_projection.model_dump(
                mode="json", by_alias=True,
            )
        if request.action == "release_session_pending":
            data["sessionPendingReleased"] = released
        return AgUiActionResult(data=data, message=message)

    action = str(resolved_input.get("action") or "")
    # 会话清理必须能停止目标会话的预览维护运行，不能先被维护互斥挡住。
    register_run = action not in {
        "get", "workspace_attach", "prepare_document_review", "prepare_session_deletion",
        "clear_development_session", "end_planning_execution",
    }
    guarded_workspace = (str(resolved_input.get("workspaceRoot") or "") or None) if register_run else None
    return build_ag_ui_action_stream(
        payload=payload,
        event_name=APPLICATION_LIFECYCLE_EVENT_NAME,
        state_key="applicationLifecycle",
        run_id_prefix="application-lifecycle",
        operation=operation,
        error_message_prefix="应用生命周期操作失败",
        error_data=lambda _exc: {"action": resolved_input.get("action")},
        accept=accept,
        workspace_root=guarded_workspace,
        register_workspace_run=register_run,
    )

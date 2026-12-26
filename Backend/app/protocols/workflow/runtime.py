"""执行 LangGraph 主工作流并协调其对外 AG-UI 生命周期。"""

from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

import asyncio
import inspect
from typing import Any, AsyncIterator
from urllib.parse import urlencode
from uuid import uuid4

from ag_ui.core import (
    CustomEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from fastapi.encoders import jsonable_encoder
from langgraph.types import Command

from app.protocols.application_planning_interrupt import (
    application_planning_interrupt_from_snapshot,
    project_application_planning_interrupt,
)
from app.protocols.application_planning_run_lock import application_planning_run_lock
from app.protocols.workflow.projection import (
    _public_workflow_state,
    _workflow_artifacts,
    _workflow_code_review_repair,
    _workflow_code_review_scan,
    _workflow_event,
    _workflow_event_state,
    _workflow_next_nodes,
    _workflow_node_detail,
    _workflow_node_label,
    _workflow_start_node,
    _workflow_summary,
    _workflow_visual_payload,
)
from app.protocols.workflow.request import workflow_run_inputs
from app.error_reporting import planning as planning_errors
from app.error_reporting import workbench as workbench_errors
from app.protocols.workflow.resume_source import resume_reference, read_resume_source
from app.services.technical_planning_retry import (
    TechnicalPlanningMessageRevision, prepare_technical_planning_retry,
)
from app.protocols.workflow.lifecycle import (
    begin_workflow_lifecycle,
    fail_workflow_lifecycle,
    project_workflow_lifecycle_boundary,
    stop_workflow_lifecycle,
)
from app.protocols.workflow.run_control import (
    build_workflow_plan_control_ag_ui_stream,
    build_workflow_cancellation_ag_ui_stream,
    WorkflowRunAlreadyActiveError,
    workflow_run_registry,
)
from app.protocols.workflow.stream_events import (
    integration_test_check_summary,
    integration_test_checks,
    _message_process_frames,
    _pending_tool_frames,
    _process_frame,
    _text_delta_frames,
    _tool_result_frames,
    _workflow_ag_ui_frames,
)
from app.protocols.workflow.development_process import PROCESS_NODES, development_process_frame
from app.config import Settings
from app.domain.execution_recovery import (
    DurableExecutionRunConflictError,
)
from app.services.dag_planning_orchestrator import DagPlanningError
from app.services.execution_failure_classifier import classify_execution_failure, public_failure_diagnostic
from app.services.unit_model_failure import failure_evidence_from_issue
from app.domain.application_planning_interaction import ApplicationPlanningInteraction
from app.domain.application_lifecycle import PendingInteractionType
from app.graph.application_planning_interrupts import (
    validate_application_planning_review_action,
)
from app.graph.application_planning_revision import cleared_design_change_context
from app.persistence.execution_recovery import get_execution
from app.services.application_lifecycle import (
    application_lifecycle_payload,
    load_application_lifecycle,
)
from app.services.planning_refresh_recovery import resolve_planning_refresh_state
from app.services.execution_recovery import (
    assert_run_id_available,
    best_effort_recovery_observation,
    durable_execution_status,
    observe_execution_cancelled,
    observe_execution_failed,
    observe_execution_finished,
    observe_execution_started,
    observe_node_started,
)
from app.services.execution_failure_classifier import sanitize_failure_diagnostic
from app.services.execution_recovery_executor import NativeRecoveryRuntimeContext, WorkflowReentryExecutor
from app.services.build_task_retry_queue import bind_build_task_retry_advice
from app.services.retry_guidance import bind_retry_guidance
from app.services.node_recovery_context import bind_recovery_runtime
from app.services.run_workers import bind_run_workers
from app.services.technical_planning_output import OUTPUT_EVENT, TechnicalPlanningOutput
from app.services.failed_run_cleanup import (
    drain_failed_run, observe_drained_failure, release_failed_execution_resources, shield_run_cleanup, wait_failed_run,
)
from app.services.execution_lease_heartbeat import maintain_execution_heartbeat, stop_execution_heartbeat
from app.services.execution_recovery_scanner import reconcile_workspace_recovery
from app.services.backend_instance import current_backend_instance
from app.services.workspace_process_registry import workspace_process_registry
from app.services.template_reconcile.template_preparation import (
    template_preparation_projection_v2,
)
from app.services.user_skill_runtime import validate_selected_user_skills
from app.services.workflow_business_request import control_business_request
from app.services.workflow_reentry import (
    RevisionTargetResolver,
    SYNTHETIC_WORKFLOW_ENTRY_NODE,
    resolve_current_node_entry_boundary,
)
from app.workspace.run_lease import WorkspaceRunLease, workspace_run_leases


async def _source_development_review_files(
    graph: Any, workspace: str, source_run_id: str
) -> list[str]:
    """从阶段交接前一执行的服务端 checkpoint 读取开发文件清单。"""

    if not source_run_id or not hasattr(graph, "aget_state"):
        return []
    lifecycle = load_application_lifecycle(workspace)
    execution = (
        lifecycle.active_executions.get(source_run_id)
        if lifecycle is not None else None
    )
    if execution is None:
        return []
    snapshot = await graph.aget_state(
        {"configurable": {"thread_id": execution.thread_id}}
    )
    files = snapshot.values.get("development_review_files") if snapshot else None
    return files if isinstance(files, list) else []


async def _source_entity_test_entry(
    graph: Any, workspace: str, source_run_id: str
) -> str:
    """只从待测试确认的实体执行 checkpoint 继承实体入口凭据。"""

    if not source_run_id or not hasattr(graph, "aget_state"):
        return ""
    lifecycle = load_application_lifecycle(workspace)
    execution = lifecycle.active_executions.get(source_run_id) if lifecycle else None
    if (
        execution is None
        or execution.scope != "data_source"
        or execution.pending_interaction is None
        or execution.pending_interaction.type != PendingInteractionType.TEST_PHASE_CONFIRMATION
    ):
        return ""
    snapshot = await graph.aget_state(
        {"configurable": {"thread_id": execution.thread_id}}
    )
    values = snapshot.values if snapshot else {}
    entity_id = str(values.get("entity_test_entry_id") or "").strip()
    return entity_id if entity_id and entity_id == execution.target_id else ""


def _graph_stream_supports_subgraphs(graph: Any) -> bool:
    """判断 Graph 流是否支持子图命名空间参数，并兼容测试中的轻量假 Graph。"""

    try:
        parameters = inspect.signature(graph.astream).parameters.values()
    except (TypeError, ValueError, AttributeError):
        return False
    return any(
        parameter.name == "subgraphs"
        or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def _is_formal_revision_reentry(state: dict[str, Any]) -> bool:
    """识别已经由 Backend Coordinator 建立身份与语义上下文的正式修订运行。"""

    return bool(
        str(state.get("change_id") or "").strip()
        and any(
            state.get(key) is not None
            for key in (
                "revision_impact",
                "revision_draft",
                "revision_continuation",
                "design_change_request",
                "change_target",
            )
        )
    )


def _workflow_stream_chunk(item: Any) -> tuple[tuple[str, ...], str, Any]:
    """统一解析普通 Graph 与开启子图命名空间后的流式记录。"""

    if isinstance(item, tuple) and len(item) == 3:
        namespace, stream_mode, chunk = item
        normalized_namespace = (
            tuple(str(part) for part in namespace)
            if isinstance(namespace, tuple)
            else tuple()
        )
        return normalized_namespace, str(stream_mode), chunk
    if isinstance(item, tuple) and len(item) == 2:
        stream_mode, chunk = item
        return tuple(), str(stream_mode), chunk
    return tuple(), "", item


async def _lifecycle_payload_with_planning_refresh(
    workspace: str | None,
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """从当前磁盘事实生成带 planningRefresh 的最新生命周期帧。"""

    if not workspace:
        return fallback
    try:
        lifecycle = load_application_lifecycle(workspace)
        if lifecycle is None:
            return fallback
        payload = application_lifecycle_payload(lifecycle)
        payload["extensions"] = {
            **dict(payload.get("extensions") or {}),
            "planningRefresh": resolve_planning_refresh_state(workspace),
        }
        return payload
    except (OSError, TypeError, ValueError):
        # 生命周期或 Pending 损坏时仍保留原有错误收口，不能在异常投影内再次打断 AG-UI。
        return fallback


def _validate_application_planning_resume(
    snapshot: Any,
    interaction: dict[str, Any],
    *,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """在产生任何恢复投影前校验提交是否仍匹配 checkpoint 的当前中断。"""

    pending = application_planning_interrupt_from_snapshot(snapshot)
    if pending is None:
        raise ValueError("当前创建规划线程没有可恢复的审阅中断。")

    submitted_gate_id = str(
        interaction.get("gate_id") or interaction.get("gateId") or ""
    )
    submitted_artifact = str(interaction.get("artifact") or "")
    submitted_revision = str(
        interaction.get("artifact_revision")
        or interaction.get("artifactRevision")
        or ""
    )
    if submitted_gate_id != str(pending.get("gateId") or ""):
        raise ValueError("提交的创建规划确认卡已经过期，请刷新后重试。")
    if submitted_artifact != str(pending.get("artifact") or ""):
        raise ValueError("创建规划交互与当前待确认产物不匹配。")
    if submitted_revision != str(pending.get("artifactRevision") or ""):
        raise ValueError("待确认产物已经更新，请基于最新版本重新提交。")
    # 动作组合必须在 Command(resume=...) 前完成校验。LangGraph 会缓存已送入
    # interrupt 的 resume 值；如果节点恢复后才抛错，下一次重试仍会复用旧动作。
    submission = ApplicationPlanningInteraction.model_validate(interaction)
    node_name = str(pending.get("phase") or "")
    validation_state = dict(snapshot.values)
    # 工作区草稿按实际恢复的规划线程隔离，预检与正式提交必须使用同一个线程。
    if thread_id:
        validation_state["active_thread_id"] = thread_id
    from app.services.document_review_assets import require_current_document_review
    require_current_document_review(validation_state)
    pending_clarification = pending.get("clarification")
    if isinstance(pending_clarification, dict):
        validation_state["clarification"] = pending_clarification
    validate_application_planning_review_action(
        validation_state,
        node_name,
        submission,
    )
    return pending


def _next_node_attempt(node_attempts: dict[str, int], node_name: str) -> int:
    """登记节点新一轮执行并返回从一开始的 attempt。"""

    attempt = node_attempts.get(node_name, 0) + 1
    node_attempts[node_name] = attempt
    return attempt


def _current_node_attempt(node_attempts: dict[str, int], node_name: str) -> int:
    """读取节点当前轮次，兼容缺失 started 事件的更新流。"""

    return node_attempts.get(node_name) or _next_node_attempt(node_attempts, node_name)


def _process_step_id(node_name: str, attempt: int) -> str:
    """首次执行沿用旧步骤 ID，后续轮次添加唯一 attempt 后缀。"""

    return f"workflow:{node_name}" if attempt == 1 else f"workflow:{node_name}:{attempt}"


def _iteration_kind(node_name: str, attempt: int) -> str:
    """为构建和测试轮次生成稳定的语义标签。"""

    if node_name == "build":
        return "initial_build" if attempt == 1 else "repair_build"
    if node_name == "integration_test":
        return "initial_test" if attempt == 1 else "retest"
    if node_name == "unit_test":
        return "initial_unit_test" if attempt == 1 else "unit_retest"
    if node_name == "unit_test_repair":
        return "initial_unit_repair" if attempt == 1 else "unit_repair_retest"
    return "initial"


def _terminal_process_status(node_name: str, update: dict[str, Any]) -> str:
    """按节点真实业务结果计算步骤终态，避免把门禁失败显示为完成。"""

    if update.get("status") == "requires_user_input":
        return "requires_user_input"
    if update.get("status") == "failed" or node_name == "handle_failure":
        return "failed"
    if node_name == "build":
        summary = update.get("build_summary")
        summary_status = summary.get("status") if isinstance(summary, dict) else None
        if summary_status == "requires_confirmation":
            return "requires_user_input"
        if summary_status != "completed":
            return "failed"
    if node_name == "integration_test" and update.get("quality_gate_passed") is not True:
        return "failed"
    if (
        node_name == "unit_test"
        and update.get("unit_test_next_action") == "unit_test_repair"
    ):
        return "failed"
    return "completed"


def _terminal_process_title(node_name: str, status: str) -> str:
    """按步骤终态生成一致的中文标题。"""

    prefix = {
        "completed": "已完成",
        "failed": "执行失败",
        "requires_user_input": "等待确认",
    }.get(status, "已完成")
    return f"{prefix} {_workflow_node_label(node_name)}"


def _runtime_node_label(node_name: str, state: dict[str, Any]) -> str:
    """按本次运行目标动态生成节点展示名称，保持内部节点 id 稳定。"""

    detail_target_type = str(state.get("detail_target_type") or "")
    if node_name == "entity_source_binding":
        return "实体数据源绑定"
    return _workflow_node_label(node_name)


def _application_planning_resume_node(interaction: Any) -> str:
    """按显式中断交互选择本轮首个展示节点，禁止从旧快照猜测。"""

    if not isinstance(interaction, dict):
        return ""
    if interaction.get("action") == "design_change":
        return "design_intent_analysis"
    if interaction.get("action") in {"enter_planning", "confirm_planning_step", "back_to_technical_configuration"}:
        return "planning_stage_entry"
    # UI 单页动作（选模板/换一换/调整）由 ui_confirmation 节点处理：Command(resume=...)
    # 恢复同一 thread 的原生中断，LangGraph 从 ui_confirmation interrupt 点继续执行。
    # 必须返回 ui_confirmation 作为展示 phase，否则 fallback 到 _workflow_start_node("")
    # 得到 "requirements"，started 帧 phase=requirements 与实际节点不符，前端
    # isUiDesignConfirmationCard 失配导致 UI 确认卡片闪烁。
    if interaction.get("action") == "ui_action":
        return "ui_confirmation"
    return {
        "requirement_spec": "requirements",
        "product_plan": "product_planning",
        "ui_designs": "ui_confirmation",
        "technical_plan": "technical_planning",
    }.get(str(interaction.get("artifact") or ""), "")


def _mark_started_artifact_revision(
    state: dict[str, Any],
    interaction: dict[str, Any],
) -> None:
    """在审阅门恢复首帧标记真实修订，且只按 checkpoint 中既有产物判定文案。"""

    node_name = _application_planning_resume_node(interaction)
    if not node_name:
        return
    state["design_change_submission"] = True
    state["design_change_target"] = node_name
    state["design_change_reason"] = str(interaction.get("request") or "").strip()
    state["design_change_existing_artifacts"] = {
        "requirements": bool(
            state.get("requirement_spec") or state.get("requirement_spec_path")
        ),
        "product_planning": bool(
            state.get("product_plan") or state.get("product_plan_path")
        ),
        "ui_confirmation": bool(state.get("ui_designs")),
        "technical_planning": bool(
            state.get("technical_plan") or state.get("technical_plan_json_path")
        ),
    }
    if node_name == "requirements":
        # 修订运行的 started 快照也必须立即撤销旧需求确认，避免生成流尚未进入节点时仍展示旧文档。
        state["requirements_confirmed"] = False
        state["requirement_spec_path"] = ""
        state["requirement_spec_json_path"] = ""


def _runtime_terminal_process_title(
    node_name: str,
    status: str,
    state: dict[str, Any],
) -> str:
    """按步骤终态和动态节点名生成流程标题。"""
    from app.services.build_task_waiting import awaiting_build_task_retry

    if node_name == "build" and awaiting_build_task_retry(state):
        return "等待处理 构建执行"

    if node_name in {"authorization_bootstrap", "builtin_authorization_bootstrap"}:
        result = state.get("authorization_bootstrap_result")
        if isinstance(result, dict) and result.get("executor") == "builtin_saas":
            if result.get("schema_ready"):
                if result.get("seed_ready"):
                    return "权限表和权限数据已就绪"
                if result.get("seed_operation_status") == "RUNNING" and result.get("next_action") == "refresh_seed":
                    return "权限表已就绪，权限数据写入中"
                if result.get("next_action") == "continue":
                    return "权限表已就绪，权限数据待初始化"
                return "权限表已就绪，权限数据待核对"
            return ("权限表初始化执行中" if result.get("operation_status") == "RUNNING"
                    else "权限表初始化未完成／待核对")
        if isinstance(result, dict) and result.get("failure_category") != "build_plan_invalid":
            title = {
                "executed": "权限数据库初始化成功",
                "reused": "权限数据库初始化成功（复用已有结果）",
                "manual_required": "权限数据库待手动初始化",
                "failed": "权限数据库初始化未完成",
                "skipped": "权限数据库初始化已跳过",
            }.get(result.get("status"))
            if title:
                return title
    prefix = {
        "completed": "已完成",
        "failed": "执行失败",
        "requires_user_input": "等待确认",
    }.get(status, "已完成")
    return f"{prefix} {_runtime_node_label(node_name, state)}"


def build_workflow_ag_ui_stream(
    *,
    graph: Any,
    payload: dict[str, Any],
    accept: str | None = None,
    native_recovery_context: NativeRecoveryRuntimeContext | None = None,
    technical_planning_revision: TechnicalPlanningMessageRevision | None = None,
    _server_resume_state: dict[str, Any] | None = None,
    _source_error: Exception | None = None,
) -> AsyncIterator[str]:
    """以 AG-UI SSE 事件流运行或取消一次主工作流请求。"""

    encoder = EventEncoder(accept or "text/event-stream")
    if ((payload.get("forwardedProps") or {}).get("workflowAction") == "continue_revision_build"
            and _server_resume_state is None and _source_error is None):
        from app.services.revision_continuation_handoff import build_revision_handoff_stream
        return build_revision_handoff_stream(graph=graph, payload=payload, accept=accept)
    reference = None
    if native_recovery_context is None and _source_error is None:
        try:
            reference = resume_reference(payload)
        except ValueError as exc:
            _source_error = exc
    if reference is not None and _server_resume_state is None and _source_error is None:
        async def sourced_stream() -> AsyncIterator[str]:
            """在业务解析前取得权威输入；读取失败也经原 AG-UI 完整失败生命周期返回。"""
            try:
                source_graph, server_state = await read_resume_source(graph, payload, reference)
            except Exception as exc:
                delegate = build_workflow_ag_ui_stream(graph=graph, payload=payload, accept=accept, _source_error=exc)
            else:
                delegate = build_workflow_ag_ui_stream(graph=source_graph, payload=payload, accept=accept,
                    technical_planning_revision=technical_planning_revision, _server_resume_state=server_state)
            async for frame in delegate:
                yield frame
        return sourced_stream()
    input_error: Exception | None = _source_error
    try:
        workflow_inputs = (
            {"thread_id": payload.get("threadId"), "run_id": payload.get("runId"), "cancel_run_id": ""}
            if _source_error is not None else native_recovery_context.workflow_inputs()
            if native_recovery_context is not None
            else workflow_run_inputs(payload, server_state=_server_resume_state)
        )
    except ValueError as exc:
        # 确认门等输入校验错误也在 AG-UI 生命周期内收口，不能误报 Backend 不可用。
        input_error = exc
        workflow_inputs = {
            "thread_id": payload.get("threadId"),
            "run_id": payload.get("runId"),
            "cancel_run_id": "",
        }
    thread_id = workflow_inputs["thread_id"] or str(uuid4())
    run_id = workflow_inputs["run_id"] or f"workflow-{uuid4().hex[:12]}"
    resume_values = workflow_inputs.get("resume_values")
    resume_values = resume_values if isinstance(resume_values, dict) else {}
    owner_session_id = str(resume_values.get("owner_session_id") or "").strip() or None
    plan_control_action = workflow_inputs.get("plan_control_action") or ""
    if plan_control_action:
        return build_workflow_plan_control_ag_ui_stream(
            action=plan_control_action,
            workspace=workflow_inputs["workspace"] or "",
            target_run_id=workflow_inputs.get("plan_control_run_id") or "",
            planning_run_id=workflow_inputs.get("plan_control_planning_run_id") or "",
            draft_digest=workflow_inputs.get("plan_control_draft_digest") or "",
            thread_id=thread_id,
            run_id=run_id,
            owner_session_id=owner_session_id,
            accept=accept,
        )
    cancel_run_id = workflow_inputs["cancel_run_id"]
    if cancel_run_id:
        # 取消请求复用同一接口，但不会因此启动第二个 Graph 运行。
        return build_workflow_cancellation_ag_ui_stream(
            thread_id=thread_id,
            run_id=run_id,
            target_run_id=cancel_run_id,
            workspace=workflow_inputs.get("workspace") or "",
            accept=accept,
        )
    message_id = str(uuid4())

    async def stream() -> AsyncIterator[str]:
        """运行当前请求的完整生命周期，并将唯一展示状态与后端执行状态分离。"""
        events: list[dict[str, Any]] = []
        result: dict[str, Any] = {}
        failed_run = False
        failure_drained = True
        failure_error: Exception | None = None
        graph_stream: AsyncIterator[Any] | None = None
        workspace_lease: WorkspaceRunLease | None = (
            native_recovery_context.workspace_lease
            if native_recovery_context is not None
            else None
        )
        workspace: str | None = (
            native_recovery_context.workspace
            if native_recovery_context is not None
            else None
        )
        lifecycle_payload: dict[str, Any] | None = (
            native_recovery_context.lifecycle_payload
            if native_recovery_context is not None
            else None
        )
        workflow_scope = workflow_inputs.get("workflow_scope") or None
        # 参数解析或建图失败时尚无运行态，保留本次请求中已有的身份信息。
        report_state = None
        initial_plan_report_run = None
        pending_error_update = None
        current_phase = "api_design_readiness_gate"
        node_attempts: dict[str, int] = {}
        application_planning_run_lock_instance: asyncio.Lock | None = None
        application_planning_run_lock_acquired = False
        planning_refresh_generation_projection_sent = False
        active_graph: Any | None = (
            native_recovery_context.graph if native_recovery_context is not None else None
        )
        config: dict[str, Any] | None = (
            native_recovery_context.fork_config if native_recovery_context is not None else None
        )
        recovery_observation_config: dict[str, Any] | None = (
            native_recovery_context.observation_config
            if native_recovery_context is not None
            else None
        )
        heartbeat_task: asyncio.Task[None] | None = (
            native_recovery_context.heartbeat_task if native_recovery_context is not None else None
        )
        backend_identity = current_backend_instance()
        durable_execution_started = native_recovery_context is not None
        workflow_lifecycle_owned = bool(
            native_recovery_context is not None
            and native_recovery_context.child_execution.execution_kind == "workbench"
            and native_recovery_context.lifecycle_payload is not None
        )
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("Workflow stream must run inside an asyncio task.")
        yield encoder.encode(RunStartedEvent(threadId=thread_id, runId=run_id))
        if native_recovery_context is not None:
            yield encoder.encode(
                CustomEvent(
                    name="execution-recovery",
                    value={
                        "status": "running",
                        "sourceRunId": native_recovery_context.source_execution.run_id,
                        "runId": native_recovery_context.new_run_id,
                        "threadId": native_recovery_context.thread_id,
                    },
                )
            )
        yield encoder.encode(
            TextMessageStartEvent(messageId=message_id, role="assistant")
        )

        try:
            if native_recovery_context is not None:
                native_recovery_context.runtime_started = True
            if input_error is not None:
                raise input_error
            request = workflow_inputs["request"]
            if not request:
                raise ValueError(
                    "Workflow request is required. Provide request/message or a user message in messages."
                )
            selected_skills_error = workflow_inputs.get("selected_skills_error")
            if selected_skills_error:
                raise selected_skills_error
            selected_skill_names = tuple(workflow_inputs["selected_skill_names"])
            selected_skill_validation = validate_selected_user_skills(
                selected_skill_names
            )

            project_id = workflow_inputs["project_id"] or None
            workspace = workflow_inputs["workspace"] or None
            editor_mode = workflow_inputs["editor_mode"] or None
            settings = Settings.from_env()
            if workspace and native_recovery_context is None and not workflow_inputs.get("page_development"):
                # 新 Workflow 进入持久化 Execution 前，先按已知 workspace 清理旧孤儿。
                await reconcile_workspace_recovery(
                    workspace,
                    current_backend_instance_id=backend_identity.instance_id,
                    lease_ttl_seconds=settings.execution_recovery_lease_ttl_seconds,
                )
            observability = _workflow_observability(
                settings=settings,
                run_id=run_id,
                thread_id=thread_id,
                project_id=project_id,
                workspace=workspace,
            )
            application_planning_interaction = workflow_inputs.get(
                "application_planning_interaction"
            )
            if native_recovery_context is None:
                from app.services.automatic_artifact_regeneration import prepare_automatic_regeneration
                await prepare_automatic_regeneration(workflow_inputs, run_id=run_id, thread_id=thread_id)
                workflow_scope = workflow_inputs.get("workflow_scope") or None
                refreshed_values = dict(workflow_inputs.get("resume_values") or {})
                resume_values.clear()
                resume_values.update(refreshed_values)
            if native_recovery_context is None:
                active_graph = (
                    await graph(workspace=workspace, project_id=project_id)
                    if callable(graph)
                    else graph
                )
            if workflow_scope == "application_planning":
                # 同一 planning thread 的所有 Graph 写运行必须串行。无 interaction 的
                # 显式重试同样会修改 checkpoint，不能与确认恢复并发；snapshot-only
                # 请求持锁时间很短，只保证读取到前一写运行完成后的稳定快照。
                application_planning_run_lock_instance = application_planning_run_lock(
                    thread_id
                )
                await application_planning_run_lock_instance.acquire()
                application_planning_run_lock_acquired = True
            if native_recovery_context is None:
                from app.services.execution_cleanup import best_effort_checkpoint_housekeeping
                await best_effort_checkpoint_housekeeping(workspace, project_id)
            resume_from = workflow_inputs.get("resume_from") or None
            phase_review_files: list[str] | None = (
                [] if resume_from in {"test_phase_confirmation", "review_phase_confirmation"} else None
            )
            entity_test_entry_id = ""
            if phase_review_files is not None and workspace:
                source_run_id = str(
                    (workflow_inputs.get("resume_values") or {}).get("resume_execution_run_id") or ""
                )
                phase_review_files = await _source_development_review_files(
                    active_graph, workspace, source_run_id
                )
                if resume_from == "test_phase_confirmation":
                    entity_test_entry_id = await _source_entity_test_entry(
                        active_graph, workspace, source_run_id
                    )
            checkpoint_values: dict[str, Any] = {}
            execution_checkpoint_state: dict[str, Any] = {}
            checkpoint_snapshot: Any | None = None
            planning_resume_gate: dict[str, Any] | None = None
            if native_recovery_context is not None:
                checkpoint_snapshot = native_recovery_context.fork_snapshot
                values = getattr(checkpoint_snapshot, "values", {})
                checkpoint_values = dict(values) if isinstance(values, dict) else {}
            elif (
                not workflow_scope
                and not workflow_inputs.get("page_development")
                and resume_from in {"unit_test", "unit_test_repair", "test_phase_confirmation"}
                and hasattr(active_graph, "aget_state")
            ):
                execution_snapshot = await active_graph.aget_state(
                    {"configurable": {"thread_id": thread_id}}
                )
                # 只供生命周期读取执行目标，不把 reducer 管理的整个 checkpoint 再次写入 Graph。
                execution_checkpoint_state = dict(execution_snapshot.values)
            if (
                native_recovery_context is None
                and workflow_scope == "application_planning"
                and hasattr(active_graph, "aget_state")
            ):
                # 轮询（无 interaction 的 no-op resume）也必须读 checkpoint，
                # 否则 initial_state 缺少 phase/clarification，started 帧的
                # summary.phase 为 None，前端误判不是 UI 确认卡片导致闪烁。
                checkpoint_snapshot = await active_graph.aget_state(
                    {"configurable": {"thread_id": thread_id}}
                )
                if isinstance(application_planning_interaction, dict):
                    planning_resume_gate = _validate_application_planning_resume(
                        checkpoint_snapshot,
                        application_planning_interaction,
                        thread_id=thread_id,
                    )
                checkpoint_values = dict(checkpoint_snapshot.values)
            snapshot_only = (
                native_recovery_context is None
                and workflow_scope == "application_planning"
                and bool(checkpoint_values)
                and not isinstance(application_planning_interaction, dict)
                and not resume_from
            )
            if snapshot_only:
                # 已有 checkpoint 的无动作请求只负责返回当前确认门；把 dict 再交给
                # astream 会从 START 重跑，并可能让旧 resume_from 把流程带回 requirements。
                result = project_application_planning_interrupt(
                    checkpoint_values,
                    checkpoint_snapshot,
                )
                result.pop("lifecycle", None)
                if workspace:
                    result["template_preparation"] = template_preparation_projection_v2(workspace)
                _workflow_event(
                    events,
                    "workflow.run.started",
                    run_id=run_id,
                    thread_id=thread_id,
                    status="running",
                    message="读取当前 application planning checkpoint。",
                    data={"request": request, "snapshotOnly": True},
                )
                summary = _workflow_summary(result, events)
                finished_event = _workflow_event(
                    events,
                    "workflow.run.finished",
                    run_id=run_id,
                    thread_id=thread_id,
                    status=str(summary.get("status") or "completed"),
                    message=str(summary.get("message") or "Workflow run finished."),
                    data={"summary": summary, "snapshotOnly": True},
                )
                final_payload = _workflow_visual_payload(
                    run_id=run_id,
                    thread_id=thread_id,
                    summary=summary,
                    events=events,
                    result=result,
                    workspace=workspace,
                )
                for frame in _workflow_ag_ui_frames(
                    encoder,
                    run_id=run_id,
                    thread_id=thread_id,
                    events=events,
                    result=result,
                    visual_payload=final_payload,
                    workspace=workspace,
                ):
                    yield frame
                for frame in _text_delta_frames(
                    encoder,
                    message_id,
                    f"{summary.get('message') or finished_event['message']}\n",
                ):
                    yield frame
                yield encoder.encode(TextMessageEndEvent(messageId=message_id))
                yield encoder.encode(
                    RunFinishedEvent(
                        threadId=thread_id,
                        runId=run_id,
                        result=jsonable_encoder(
                            {
                                "messageId": message_id,
                                "agentMode": "workflow",
                                "workflow": final_payload,
                                "summary": summary,
                                "events": events,
                                "result": _public_workflow_state(result),
                            }
                        ),
                    )
                )
                return
            # runId 冲突必须发生在 lifecycle 和工作区资源租约之前；普通存储故障仍由
            # best-effort helper 降级，明确身份冲突则继续向 AG-UI 错误路径传播。
            if native_recovery_context is None:
                await best_effort_recovery_observation(
                    operation="execution.start.preflight",
                    workspace=workspace,
                    run_id=run_id,
                    thread_id=thread_id,
                    workflow_scope=workflow_scope,
                    callback=lambda: assert_run_id_available(workspace, run_id),
                )
            # Durable preflight 通过后再原子抢占进程内 owner，避免重复请求提前清理旧运行的取消状态。
            workflow_run_registry.register(
                run_id,
                task,
                workspace=workspace,
                thread_id=thread_id,
            )
            if (
                workflow_scope != "application_planning"
                and native_recovery_context is None
            ):
                # 创建规划只维护自己的 AG-UI/Graph 生命周期；在 TechnicalPlan
                # 确认前不应登记工作台写租约，更不能让普通规划占住应用资源。
                workspace_lease = workspace_run_leases.acquire(
                    workspace_root=workspace,
                    project_id=project_id,
                    execution_scope=workflow_inputs.get("resume_values", {}).get(
                        "build_execution_scope"
                    ),
                    resource_claims=workflow_inputs.get("resume_values", {}).get(
                        "execution_resource_claims"
                    ),
                    thread_id=thread_id,
                    run_id=run_id,
                )
            # AGENTS.md 拼接只对「新迭代 / 首次创建」类从零开始的需求收集有意义 ——
            # 那时 LLM 没有当前 spec/plan 作为参考，需要 AGENTS.md 的"上一轮摘要"做种子。
            # 但**二次修改跳转设计阶段**（formal_revision 重入）不应拼接：
            #   - 用户输入已是明确的修改请求（"新增 XX 页面"），不是"开始新迭代"；
            #   - state 里已经被 load_stage_artifacts 装入了当前磁盘上**最新**的
            #     requirement_spec / product_plan / ui_designs（它们才是事实来源）；
            #   - 拼接 AGENTS.md 会把"上一迭代做了什么"当成背景堆进 prompt，
            #     LLM 可能误以为用户在推翻重写，倾向保留所有旧页面而不是按需求修改；
            #   - AGENTS.md 跨分支共享时还可能把其他分支的迭代摘要污染进来。
            # 因此 formal_revision 重入跳过这层拼接，让 LLM 直接基于当前事实工作。
            is_formal_revision_reentry = _is_formal_revision_reentry({**checkpoint_values, **resume_values})
            initial_state: dict[str, Any] = {
                **checkpoint_values,
                "request": (
                    request
                    if is_formal_revision_reentry
                    else _augment_request_with_iteration_context(request, workspace)
                ),
                "workflow_action": workflow_inputs.get("workflow_action") or "",
                "selected_skill_names": list(selected_skill_names),
                "timeline": [],
                "observability": observability,
                "active_thread_id": thread_id,
                "active_run_id": run_id,
            }
            initial_state.update(resume_values)
            if (workflow_inputs.get("page_development")
                    and (initial_state.get("build_task_plan_confirmation") or {}).get("action") == "confirm"):
                from app.services.page_development_request import confirm_page_development_plan
                initial_state.update(await asyncio.to_thread(confirm_page_development_plan,
                                                             {**initial_state, "workspace": workspace}))
            if workflow_scope == "application_planning":
                initial_state.pop("lifecycle", None)
                initial_state["awaiting_initial_request"] = False
            business_request = (None if workflow_inputs.get("page_development") else
                                await control_business_request(active_graph, workspace or "", thread_id, resume_values))
            if business_request:
                # 任务计划/阶段确认和按钮文案不能覆盖下次失败重试使用的原提问。
                request = business_request
                initial_state["request"] = business_request
            if (
                native_recovery_context is None
                and workflow_scope == "application_planning"
                and resume_from == "technical_planning"
                and not isinstance(application_planning_interaction, dict)
            ):
                # 显式阶段重试沿用服务端上一轮要求，不能把“继续执行”提示覆盖为业务输入。
                from app.services.stage_artifacts import load_stage_artifacts
                initial_state["workspace"] = workspace
                current_artifacts = load_stage_artifacts(initial_state, "technical_planning_begin")
                initial_state.update(current_artifacts)
                initial_state.update(prepare_technical_planning_retry(
                    {**initial_state,
                     "request": checkpoint_values.get("request") or initial_state["request"],
                     # 仅从服务端原门禁读取补充语义，并由 prepare 统一合并一次。
                     "clarification": checkpoint_values.get("clarification"),
                     "active_run_id": checkpoint_values.get("active_run_id") or ""},
                    new_request=technical_planning_revision.request if technical_planning_revision else None,
                    allow_initial_generation=bool(technical_planning_revision and
                        technical_planning_revision.conversation_target == "technical_planning"),
                ))
            if entity_test_entry_id:
                initial_state["entity_test_entry_id"] = entity_test_entry_id
                initial_state["selected_entity_id"] = entity_test_entry_id
                initial_state["build_execution_scope"] = {
                    "type": "data_source", "targetId": entity_test_entry_id,
                    "targetLabel": entity_test_entry_id,
                }
            # Recovery source 只属于本次显式请求；不能让 checkpoint 中的旧 ID
            # 在后续未携带 resumeExecutionRunId 的 Retry 中继续生效。
            initial_state["resume_execution_run_id"] = str(
                resume_values.get("resume_execution_run_id") or ""
            ).strip()
            if phase_review_files is not None:
                # 阶段交接只接受上一会话服务端 checkpoint 的开发文件清单。
                initial_state["development_review_files"] = phase_review_files
            if (
                isinstance(application_planning_interaction, dict)
                and application_planning_interaction.get("action") == "revise"
            ):
                _mark_started_artifact_revision(
                    initial_state,
                    application_planning_interaction,
                )
            # 非设计变更链路的规划轮次显式清空变更上下文：快照回传只覆盖公开字段，
            # 已终结或被放弃的旧变更指令仍可能残留在 checkpoint 里，必须在这里覆写，
            # 防止其随 checkpoint 合并复活并劫持后续自然回复轮次。
            if (
                workflow_scope == "application_planning"
                and not application_planning_interaction
            ):
                initial_state.update(cleared_design_change_context())
                if technical_planning_revision is not None:
                    # 新的技术修改替代旧生成要求；后续失败重试继续沿用这次明确输入。
                    technical_request = (
                        str(initial_state["request"])
                        if technical_planning_revision.target_node == "technical_planning"
                        else technical_planning_revision.request
                    )
                    initial_state["design_change_request"] = technical_request
                    initial_state["design_change_generation_request"] = technical_request
                    initial_state["design_conversation_target"] = technical_planning_revision.conversation_target
            first_node_name = _application_planning_resume_node(
                application_planning_interaction
            ) or _workflow_start_node(resume_from, workflow_scope)
            current_phase = first_node_name
            if not workflow_scope and native_recovery_context is None:
                if workflow_inputs.get("page_development"):
                    from app.services.page_development_request import release_page_execution
                    release_page_execution(workspace,
                        str(initial_state.get("selectedPageId") or initial_state.get("selected_endpoint_id") or ""),
                        initial_state.get("selected_api_contract_id") or None)
                # 独立创建规划 Graph 只维护创建阶段生命周期，不能登记为工作台开发执行。
                lifecycle_payload = begin_workflow_lifecycle(
                    workflow_inputs,
                    thread_id=thread_id,
                    run_id=run_id,
                    phase=first_node_name,
                    checkpoint_state=execution_checkpoint_state,
                )
                workflow_lifecycle_owned = lifecycle_payload is not None
                if lifecycle_payload is not None:
                    execution = lifecycle_payload.get("activeExecutions", {}).get(run_id, {})
                    development_target = execution.get("developmentTarget") or {}
                    if development_target.get("type") in {"page", "endpoint"}:
                        # 生命周期与 Graph 使用同一已登记目标，避免完成计数和确认卡再次分离。
                        initial_state["build_execution_scope"] = {
                            "type": execution["scope"], "targetId": execution["targetId"],
                            **({"apiContractId": development_target["apiContractId"]}
                               if development_target.get("type") == "endpoint" else {}),
                        }
                        initial_state["selectedPageId"] = execution["targetId"] if execution["scope"] == "page" else ""
                    initial_state["lifecycle"] = lifecycle_payload
                    result["lifecycle"] = lifecycle_payload
                    # 生命周期写入成功后立即投影，不能等待首个 Graph 节点结束。
                    yield encoder.encode(
                        CustomEvent(
                            name="application-lifecycle",
                            value=lifecycle_payload,
                        )
                    )

            if workflow_inputs.get("workflow_action") == "continue_revision_build":
                from app.services.revision_continuation_handoff import persist_revision_build_entry
                await persist_revision_build_entry(active_graph, inputs=workflow_inputs, state=initial_state,
                    thread_id=thread_id, run_id=run_id)
            if native_recovery_context is not None:
                # Native Recovery 只把 fork snapshot 用作投影；真正传给 Graph 的 input
                # 仍然在下方固定为 None，避免 reducer 重新注入完整业务 state。
                initial_state = dict(checkpoint_values)
                observability = native_recovery_context.observability
                first_node_name = native_recovery_context.recovery_plan.target_node
                current_phase = first_node_name
            elif workflow_inputs.get("workflow_action") != "continue_revision_build" and _is_formal_revision_reentry(initial_state):
                # ChangeImpactAnalyzer 与 Revision Coordinator 已经决定 target/context；
                # 此处只通过共享 Reentry Executor 固化语义 authority 并覆盖本轮身份。
                current_lifecycle = load_application_lifecycle(workspace) if workspace and workflow_scope != "application_planning" else None
                revision_plan = RevisionTargetResolver().resolve(
                    execution_kind=(
                        "application_planning"
                        if workflow_scope == "application_planning"
                        else "workbench"
                    ),
                    target_node=first_node_name,
                    thread_id=thread_id,
                    run_id=run_id,
                    semantic_state=initial_state,
                    lifecycle_revision=(
                        current_lifecycle.revision if current_lifecycle is not None else None
                    ),
                )
                initial_state = WorkflowReentryExecutor().materialize_revision_context(
                    plan=revision_plan,
                    semantic_state=initial_state,
                    child_run_id=run_id,
                )

            # resume_from 只属于本次 START 调度，必须覆盖 checkpoint 中的旧值；
            # 首个真实节点还会将其清空，避免再次持久化为业务状态。
            initial_state["resume_from"] = resume_from or ""

            if project_id:
                initial_state["project_id"] = project_id

            if workflow_inputs.get("application_name"):
                initial_state["application_name"] = workflow_inputs["application_name"]

            if workspace:
                initial_state["workspace"] = workspace

            if editor_mode:
                initial_state["editor_mode"] = editor_mode

            if workflow_scope:
                initial_state["workflow_scope"] = workflow_scope

            # 维护当前运行的增量状态；custom 进度帧不能回退到本轮恢复前的快照，
            # 否则修复完成后的构建检查会被旧的 awaiting_user 状态覆盖。
            stream_state: dict[str, Any] = dict(initial_state)
            report_state = stream_state
            initial_plan_report_run = planning_errors.begin_initial_plan(
                stream_state, application_planning_interaction, run_id,
            )
            # 生命周期签发的控制结果不属于 Graph checkpoint；统一保留到终帧，
            # 避免 aget_state 把门禁合同或一次性续接 token 覆盖掉。
            boundary_state: dict[str, Any] = {}

            config = {
                "configurable": {"thread_id": thread_id},
                "run_name": "devagentstudio-main-workflow",
                "tags": [
                    "devagentstudio",
                    "workflow",
                    *(["langsmith"] if observability["langsmith"]["enabled"] else []),
                ],
                "metadata": {
                    "run_id": run_id,
                    "thread_id": thread_id,
                    "project_id": project_id,
                    "workspace": workspace,
                    "selected_skill_names": list(selected_skill_names),
                    "selected_skills_revision": selected_skill_validation.revision,
                    "editor_mode": editor_mode,
                    "workflow_scope": workflow_scope,
                    "workflow": "devagentstudio-main",
                    "langsmith_enabled": observability["langsmith"]["enabled"],
                },
            }

            if native_recovery_context is not None and native_recovery_context.restart_node:
                # 新执行必须保留空分支身份，不能被默认 thread 配置重新合并旧 State。
                config["configurable"] = dict(native_recovery_context.fork_config["configurable"])

            if planning_resume_gate and planning_resume_gate["phase"] == "planning_stage_entry":
                # 只传服务端已核验的挂起门身份，避免节点重跑时用新投影重新签发旧门。
                config["metadata"]["planning_resume_gate"] = {
                    key: planning_resume_gate[key] for key in ("phase", "gateId", "artifact", "artifactRevision")
                }

            # Recovery 记录是独立旁路：只在确认即将进入真实 Graph 后登记，且任何写入
            # 失败都由服务层降级为 warning，不得改变现有 Workflow 控制流。
            started_record = (
                native_recovery_context.child_execution
                if native_recovery_context is not None
                else await best_effort_recovery_observation(
                    operation="execution.started",
                    workspace=workspace,
                    run_id=run_id,
                    thread_id=thread_id,
                    workflow_scope=workflow_scope,
                    callback=lambda: observe_execution_started(
                        workspace=workspace,
                        project_id=project_id,
                        thread_id=thread_id,
                        run_id=run_id,
                        workflow_scope=workflow_scope,
                        first_node=first_node_name,
                        owner_session_id=owner_session_id,
                        backend_instance_id=backend_identity.instance_id,
                        backend_pid=backend_identity.pid,
                        lease_ttl=settings.execution_recovery_lease_ttl_seconds,
                    ),
                )
            )
            durable_execution_started = started_record is not None
            if durable_execution_started and workspace and heartbeat_task is None:
                heartbeat_task = asyncio.create_task(
                    maintain_execution_heartbeat(
                        workspace=workspace,
                        run_id=run_id,
                        backend_instance_id=backend_identity.instance_id,
                        interval_seconds=settings.execution_recovery_heartbeat_seconds,
                        lease_ttl_seconds=settings.execution_recovery_lease_ttl_seconds,
                    )
                )
            started_event = _workflow_event(
                events,
                "workflow.run.started",
                run_id=run_id,
                thread_id=thread_id,
                status="running",
                message="Workflow run started.",
                data={
                    "request": request,
                    "projectId": project_id,
                    "resumeFrom": resume_from,
                    "selectedSkillNames": list(selected_skill_names),
                    "selectedSkillsRevision": selected_skill_validation.revision,
                    "observability": observability,
                },
            )
            for frame in _workflow_ag_ui_frames(
                encoder,
                run_id=run_id,
                thread_id=thread_id,
                events=events,
                # 开发前运行首帧携带已确定的实际起点，不能用空结果抹掉恢复节点。
                result=({**result, "phase": first_node_name,
                         **{key: initial_state[key] for key in ("planning_development_entered", "formal_revision") if key in initial_state}}
                        if workflow_scope == "application_planning" else result),
                workspace=workspace,
            ):
                yield frame
            first_node_attempt = _next_node_attempt(node_attempts, first_node_name)
            first_node_iteration_kind = _iteration_kind(first_node_name, first_node_attempt)
            repair_resume = (
                first_node_name == "code_review"
                and isinstance(
                    initial_state.get("code_review_repair_confirmation"), dict
                )
                and initial_state["code_review_repair_confirmation"].get("action")
                == "repair_all"
            )
            first_node_event_message = (
                "正在修复审查的问题"
                if repair_resume
                else f"正在执行：{_runtime_node_label(first_node_name, initial_state)}"
            )
            first_node_event = _workflow_event(
                events,
                "workflow.node.started",
                run_id=run_id,
                thread_id=thread_id,
                node_name=first_node_name,
                status="running",
                message=first_node_event_message,
                node_label=(
                    "修复审查的问题"
                    if repair_resume
                    else _runtime_node_label(first_node_name, initial_state)
                ),
                attempt=first_node_attempt,
                iteration_kind=first_node_iteration_kind,
            )
            await best_effort_recovery_observation(
                operation="node.started",
                workspace=workspace,
                run_id=run_id,
                thread_id=thread_id,
                workflow_scope=workflow_scope,
                callback=lambda: observe_node_started(
                    workspace=workspace,
                    run_id=run_id,
                    thread_id=thread_id,
                    workflow_scope=workflow_scope,
                    node_name=first_node_name,
                ),
            )
            # node.started 帧在 UI 确认阶段（resume_from=ui_confirmation）复用 checkpoint
            # 的 clarification/ui_designs，避免换一换等单页动作 run 起始帧把 clarification
            # 投影为空导致前端短暂白屏（前端缓存可兜底，但直接带上更稳）。
            # 仅限 UI 确认阶段：需求阶段提交后必须让 clarification 为空，使前端
            # awaitingUserInput=false → showingProgress=true 切到进度页，否则会卡在
            # 按钮禁用的确认面板不动。不修改共享 result，避免影响后续 updates 聚合。
            started_result = (
                dict(initial_state)
                if native_recovery_context is not None
                else dict(result)
            )
            if first_node_name == "code_review":
                # 修复恢复请求的首帧也要携带原始审查快照，避免前端把修复轮次误显示为首次扫描。
                for key in (
                    "code_review_result",
                    "code_review_report_path",
                    "code_review_repair_result",
                    "code_review_repair_status",
                    "code_review_build_results",
                    "code_review_repair_iteration",
                    "code_review_max_repair_iterations",
                ):
                    if initial_state.get(key) is not None:
                        started_result[key] = initial_state[key]
                started_result["phase"] = "code_review"
                started_result["status"] = "running"
                repair_submission = initial_state.get("code_review_repair_confirmation")
                if (
                    isinstance(repair_submission, dict)
                    and repair_submission.get("action") == "repair_all"
                ):
                    repair_snapshot = dict(
                        initial_state.get("code_review_repair_result") or {}
                    )
                    repair_snapshot.update(
                        {
                            "status": "repairing",
                            "summary": "正在修复审查的问题，请稍候…",
                        }
                    )
                    started_result["code_review_repair_result"] = repair_snapshot
                    started_result["code_review_repair_status"] = "repairing"
            if workflow_scope == "application_planning":
                # 规划修订恢复运行时持续投影变更上下文，让前端从 started 帧起展示真实生成阶段。
                for key in (
                    "design_change_request",
                    "design_change_target",
                    "design_change_reason",
                    "design_change_existing_artifacts",
                ):
                    if initial_state.get(key) is not None:
                        started_result[key] = initial_state[key]
                started_result["design_change_submission"] = bool(
                    initial_state.get("design_change_submission")
                    or (
                        initial_state.get("design_change_request")
                        and not initial_state.get("ui_design_action")
                    )
                )
            if first_node_name == "ui_confirmation":
                # UI 确认阶段 started 帧复用 checkpoint 的 phase/clarification/ui_designs：
                # 轮询 no-op resume 的 result 为空 dict 没有 phase，选模板/换一换 run 的
                # resume_from 为空（Command(resume=interaction) 恢复原生中断，不走 resume_from），
                # 两者 started_result 都缺 phase/clarification，前端收到 phase=None 或
                # clarification 丢失会误判不是 UI 确认卡片导致卡片消失闪烁。
                if "phase" not in started_result and initial_state.get("phase") is not None:
                    started_result["phase"] = initial_state.get("phase")
                if "clarification" not in started_result and initial_state.get("clarification") is not None:
                    started_result["clarification"] = initial_state.get("clarification")
                if "ui_designs" not in started_result and initial_state.get("ui_designs") is not None:
                    started_result["ui_designs"] = initial_state.get("ui_designs")
            elif workflow_scope == "application_planning":
                # 需求、产品和技术阶段的 node.started 只表示本轮开始，不能把上一轮
                # 的待确认载荷带进 running 快照，否则前端会继续显示旧确认面板。
                started_result.pop("clarification", None)
            for frame in _workflow_ag_ui_frames(
                encoder,
                run_id=run_id,
                thread_id=thread_id,
                events=events,
                result=started_result,
                workspace=workspace,
            ):
                yield frame
            process_sequence = 1
            repair_preparation_attempt: int | None = None
            yield _process_frame(
                encoder,
                id=_process_step_id(first_node_name, first_node_attempt),
                kind="workflow",
                status="running",
                title=(
                    "正在修复审查的问题"
                    if repair_resume
                    else f"正在执行 {_runtime_node_label(first_node_name, initial_state)}"
                ),
                detail=str(first_node_event["message"]),
                sequence=process_sequence,
                node_name=first_node_name,
                attempt=first_node_attempt,
                iteration_kind=first_node_iteration_kind,
            )
            reasoning_steps: dict[str, str] = {}
            tool_steps: dict[str, dict[str, str]] = {}
            tool_indexes: dict[int, str] = {}

            graph_input: dict[str, Any] | Command[Any] | None = (
                None if native_recovery_context is not None and not native_recovery_context.restart_node else initial_state
            )
            if (
                native_recovery_context is None
                and workflow_scope == "application_planning"
                and isinstance(
                    application_planning_interaction,
                    dict,
                )
            ):
                # 技术规划确认已通过原生门校验，先落盘产物再交给 LangGraph。
                # 恢复命令只携带流程推进标记，checkpoint 不会留下请求正文。
                resume_interaction = application_planning_interaction
                if (planning_resume_gate and planning_resume_gate["phase"] == "planning_stage_entry"
                        and application_planning_interaction.get("action") == "confirm_planning_step"):
                    from app.services.technical_planning_inputs import commit_planning_confirmation

                    receipt = commit_planning_confirmation(
                        {**checkpoint_values, "active_thread_id": thread_id},
                        application_planning_interaction["answers"]["technicalPlanningStep"],
                    )
                    resume_interaction = {**application_planning_interaction, "answers": {"technicalPlanningStep": receipt}}
                graph_input = Command(resume=resume_interaction)
            stream_kwargs: dict[str, Any] = {
                "config": config,
                "stream_mode": ["updates", "messages", "custom"],
            }
            if _graph_stream_supports_subgraphs(active_graph):
                # 仅开启命名空间后，作为主图节点挂载的验收子图 custom 事件才会
                # 在启动过程中即时穿透；子图 update 仍由父节点最终增量统一投影。
                stream_kwargs["subgraphs"] = True

            async def buffered_graph_stream() -> AsyncIterator[Any]:
                """让 Graph producer 独立推进，确保旁路读取能看到运行中的真实 checkpoint。"""

                queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

                async def produce() -> None:
                    """后台消费 Graph stream，避免 Runtime 的 AG-UI 投影暂停 Graph。"""

                    try:
                        # ContextVar 只进入本次 producer；节点 wrapper 再限定首次目标调用。
                        with (
                            bind_run_workers(run_id, str(workflow_inputs["workspace"] or "")),
                            bind_recovery_runtime(native_recovery_context.node_recovery_context()
                                                  if native_recovery_context is not None else None),
                            bind_build_task_retry_advice(workflow_inputs.get("build_task_retry_advice")),
                            bind_retry_guidance(workflow_inputs.get("retry_guidance")),
                        ):
                            async for item in active_graph.astream(graph_input, **stream_kwargs):
                                await queue.put(("item", item))
                    except BaseException as exc:
                        await queue.put(("error", exc))
                    finally:
                        await queue.put(("done", None))

                producer = asyncio.create_task(produce())
                try:
                    while True:
                        kind, item = await queue.get()
                        if kind == "item":
                            yield item
                            continue
                        if kind == "error":
                            raise item
                        return
                finally:
                    if not producer.done():
                        producer.cancel()
                    try:
                        await producer
                    except BaseException:
                        # 外层 Runtime 负责统一处理 Graph 异常或取消；这里仅回收 producer。
                        pass

            graph_stream = buffered_graph_stream()
            async for stream_item in graph_stream:
                namespace, stream_mode, chunk = _workflow_stream_chunk(stream_item)
                if namespace and stream_mode != "custom":
                    continue
                if stream_mode == "custom":
                    progress = chunk if isinstance(chunk, dict) else {}
                    event_type = progress.get("type")
                    if event_type in {"entity_source_binding.progress", "requirements.repair.progress", "development_deletion.progress"}:
                        # 局部修复沿用需求节点和原有进度帧，不创建第二个工作流节点或确认门。
                        repairing_prd = event_type == "requirements.repair.progress"
                        progress_node = "requirements" if repairing_prd else str(progress.get("node_name") or "entity_source_binding")
                        progress_attempt = _current_node_attempt(node_attempts, progress_node)
                        progress_detail = (
                            progress.get("detail")
                            if isinstance(progress.get("detail"), dict)
                            else {}
                        )
                        progress_state = {
                            **stream_state,
                            **(
                                {"detail_target_type": progress_detail.get("target_type")}
                                if progress_detail.get("target_type")
                                else {}
                            ),
                        }
                        progress_message = str(progress.get("message") or (
                            "正在自动修复需求文档格式。" if repairing_prd else "细节设计进度已更新。"
                        ))
                        _workflow_event(
                            events,
                            "workflow.node.progress",
                            run_id=run_id,
                            thread_id=thread_id,
                            node_name=progress_node,
                            status="running",
                            message=progress_message,
                            data={
                                "phase": progress_node,
                                "detail": progress_detail,
                            },
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                            node_label=_runtime_node_label(progress_node, progress_state),
                        )
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=progress_state,
                            workspace=workspace,
                        ):
                            yield frame
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_runtime_node_label(progress_node, progress_state)}",
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                        )
                        continue
                    if event_type == "workspace_inspection.progress":
                        progress_node = str(
                            progress.get("node_name") or "inspect_workspace"
                        )
                        progress_attempt = _current_node_attempt(
                            node_attempts, progress_node
                        )
                        progress_detail = (
                            progress.get("detail")
                            if isinstance(progress.get("detail"), dict)
                            else {}
                        )
                        progress_message = str(
                            progress.get("message") or "正在扫描用户工作区代码…"
                        )
                        progress_state = {
                            **stream_state,
                            "phase": progress_node,
                            "status": "in_progress",
                            "workspace_scan_progress": progress_detail,
                        }
                        _workflow_event(
                            events,
                            "workflow.node.progress",
                            run_id=run_id,
                            thread_id=thread_id,
                            node_name=progress_node,
                            status="running",
                            message=progress_message,
                            data={
                                "phase": progress_node,
                                "workspaceInspectionProgress": progress_detail,
                                "stateDelta": _workflow_event_state(progress_state),
                            },
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                            node_label=_runtime_node_label(progress_node, progress_state),
                        )
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=progress_state,
                            workspace=workspace,
                        ):
                            yield frame
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_runtime_node_label(progress_node, progress_state)}",
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                            workspace_inspection_progress=progress_detail,
                        )
                        continue
                    if event_type == "launch_project.progress":
                        progress_node = str(progress.get("node_name") or "launch_project")
                        progress_attempt = _current_node_attempt(
                            node_attempts, progress_node
                        )
                        progress_detail = (
                            progress.get("detail")
                            if isinstance(progress.get("detail"), dict)
                            else {}
                        )
                        progress_message = str(
                            progress.get("message") or "正在启动项目预览…"
                        )
                        launch_progress = {
                            **progress_detail,
                            "message": progress_message,
                        }
                        progress_state = {
                            **stream_state,
                            "phase": progress_node,
                            "status": "in_progress",
                            "launch_progress": launch_progress,
                        }
                        _workflow_event(
                            events,
                            "workflow.node.progress",
                            run_id=run_id,
                            thread_id=thread_id,
                            node_name=progress_node,
                            status="running",
                            message=progress_message,
                            data={
                                "phase": progress_node,
                                "launchProgress": launch_progress,
                                "stateDelta": _workflow_event_state(progress_state),
                            },
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                            node_label=_runtime_node_label(progress_node, progress_state),
                        )
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=progress_state,
                            workspace=workspace,
                        ):
                            yield frame
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_runtime_node_label(progress_node, progress_state)}",
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                        )
                        continue
                    if event_type == "ui_confirmation.progress":
                        progress_node = str(progress.get("node_name") or "ui_confirmation")
                        progress_attempt = _current_node_attempt(
                            node_attempts, progress_node
                        )
                        progress_detail = (
                            progress.get("detail")
                            if isinstance(progress.get("detail"), dict)
                            else {}
                        )
                        ready_pages = progress_detail.get("pages")
                        ready_pages = (
                            ready_pages
                            if isinstance(ready_pages, list)
                            else []
                        )
                        progress_message = str(
                            progress.get("message") or "UI设计稿生成进度已更新。"
                        )
                        # 把当前已生成的页面快照写进 ui_designs，前端在 loading 态
                        # 即可从 workflow state 边收边渲染已就绪的设计稿。
                        # 保留 checkpoint 的 clarification（mode=ui_design_confirmation），
                        # 仅把 pages 更新为当前已就绪快照、status 置 running，避免
                        # 前端 ApplicationPlanningQuestionPanel 因 clarification 为空而
                        # 走默认空表单分支白屏（换一换/多页调整 run 期间持续几十秒）。
                        checkpoint_clarification = initial_state.get("clarification")
                        if isinstance(checkpoint_clarification, dict):
                            checkpoint_pages = checkpoint_clarification.get("pages")
                            checkpoint_pages = (
                                checkpoint_pages
                                if isinstance(checkpoint_pages, list)
                                else []
                            )
                            presentation_by_id = {
                                str(page.get("pageId") or ""): page
                                for page in checkpoint_pages
                                if isinstance(page, dict)
                            }
                            presented_pages = [
                                {
                                    **presentation_by_id.get(
                                        str(page.get("pageId") or ""), {}
                                    ),
                                    **page,
                                }
                                for page in ready_pages
                                if isinstance(page, dict)
                            ]
                            progress_clarification = {
                                **checkpoint_clarification,
                                "status": "running",
                                "pages": presented_pages,
                            }
                        else:
                            progress_clarification = {}
                        progress_state = {
                            **stream_state,
                            "phase": progress_node,
                            "status": "running",
                            "ui_designs": {
                                "confirmation_status": "generating",
                                "pages": ready_pages,
                            },
                            "clarification": progress_clarification,
                        }
                        _workflow_event(
                            events,
                            "workflow.node.progress",
                            run_id=run_id,
                            thread_id=thread_id,
                            node_name=progress_node,
                            status="running",
                            message=progress_message,
                            data={
                                "phase": progress_node,
                                "detail": {
                                    "ready": progress_detail.get("ready", len(ready_pages)),
                                    "total": progress_detail.get("total", 0),
                                    # 单页动作写 pageId；多页 adjust 逐页处理时节点写的是
                                    # adjust_current。两者都是"当前正在生成的那一页"，
                                    # 统一按 pageId 透出：前端据此点亮该页的「生成中」。
                                    # 用户没 @ 指定页面时前端无从预知目标页，这条进度是
                                    # 它唯一能知道"正在改哪一页"的来源。
                                    "pageId": progress_detail.get("pageId")
                                    or progress_detail.get("adjust_current"),
                                    # 进入 UI 阶段分析上传截图与页面默认绑定时置 true，供前端锁定操作并展示提示。
                                    "matchingScreenshots": bool(
                                        progress_detail.get("matching_screenshots")
                                    ),
                                },
                            },
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                            node_label=_runtime_node_label(progress_node, progress_state),
                        )
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=progress_state,
                            workspace=workspace,
                        ):
                            yield frame
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_runtime_node_label(progress_node, progress_state)}",
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                        )
                        continue
                    if event_type == "frontend_implementation_design.progress":
                        yield development_process_frame(
                            encoder, run_id=run_id, node_name="prepare_build_tasks",
                            attempt=_current_node_attempt(node_attempts, "prepare_build_tasks"),
                            state=stream_state, progress=progress,
                        )
                        continue
                    if event_type == "prepare_build_tasks.progress":
                        progress_status = str(progress.get("status") or "running")
                        if not planning_refresh_generation_projection_sent:
                            # 首个 PlanningRun progress 只会在 Regenerate 已消费 A、或首轮
                            # generation 尚无 Pending 后出现；此时显式广播 none/idle，
                            # 让前端清掉旧 projection，而不是继续展示 Confirmation A。
                            refreshed_lifecycle = await _lifecycle_payload_with_planning_refresh(
                                workspace,
                                lifecycle_payload,
                            )
                            if refreshed_lifecycle is not None:
                                lifecycle_payload = refreshed_lifecycle
                                planning_refresh_generation_projection_sent = True
                                yield encoder.encode(
                                    CustomEvent(
                                        name="application-lifecycle",
                                        value=refreshed_lifecycle,
                                    )
                                )
                        process_sequence += 1
                        task_attempt = _current_node_attempt(
                            node_attempts, "prepare_build_tasks"
                        )
                        yield development_process_frame(
                            encoder,
                            run_id=run_id,
                            node_name="prepare_build_tasks",
                            attempt=task_attempt,
                            state=stream_state,
                            progress=progress if progress_status == "running" else None,
                        )
                        continue
                    if event_type == "template_reconcile.progress":
                        # Template Reconcile 是二次修改 TechnicalPlan 确认后的独立工作；
                        # 将其 custom progress 写成完整 Workflow 快照，确保前端不会
                        # 回退到最后一个 technical_planning started 事件。
                        progress_node = "template_reconcile"
                        progress_attempt = _current_node_attempt(node_attempts, progress_node)
                        progress_message = str(
                            progress.get("message") or "正在更新应用模板。"
                        )
                        template_preparation = progress.get("template_preparation")
                        progress_state = {
                            **stream_state,
                            "phase": progress_node,
                            "status": "running",
                            **(
                                {"template_preparation": template_preparation}
                                if isinstance(template_preparation, dict)
                                else {}
                            ),
                        }
                        _workflow_event(
                            events,
                            "workflow.node.progress",
                            run_id=run_id,
                            thread_id=thread_id,
                            node_name=progress_node,
                            status="running",
                            message=progress_message,
                            data={
                                "phase": progress_node,
                                "templatePreparation": template_preparation,
                            },
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                            node_label=_runtime_node_label(progress_node, progress_state),
                        )
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=progress_state,
                            workspace=workspace,
                        ):
                            yield frame
                        process_sequence += 1
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title="正在更新应用模板",
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                        )
                        continue
                    if event_type == "feature-verification.progress":
                        yield development_process_frame(
                            encoder, run_id=run_id, node_name="feature_verification",
                            attempt=_current_node_attempt(node_attempts, "feature_verification"),
                            state={"build_execution_scope": progress["scope"]}, progress=progress,
                        )
                        continue
                    if event_type == "workflow.build.progress":
                        progress_state = (
                            progress.get("state")
                            if isinstance(progress.get("state"), dict)
                            else {}
                        )
                        progress_node = str(progress.get("node_name") or "build")
                        progress_attempt = _current_node_attempt(node_attempts, progress_node)
                        progress_iteration_kind = _iteration_kind(
                            progress_node, progress_attempt
                        )
                        progress_message = str(
                            progress.get("message") or "构建任务进度已更新。"
                        )
                        yield development_process_frame(
                            encoder, run_id=run_id, node_name=progress_node,
                            attempt=progress_attempt, state=progress_state, progress=progress,
                        )
                        # 工具活动只进入临时现场，任务状态仍沿原 Workflow 快照保存。
                        if progress.get("ephemeral") is not True:
                            _workflow_event(
                                events,
                                "workflow.node.progress",
                                run_id=run_id,
                                thread_id=thread_id,
                                node_name=progress_node,
                                status=str(progress.get("status") or "running"),
                                message=progress_message,
                                data={
                                    "phase": progress_state.get("phase", progress_node),
                                    "stateDelta": _workflow_event_state(progress_state),
                                    "detail": {
                                        "buildSummary": progress_state.get("build_summary", {}),
                                        "buildExecutionSlice": progress_state.get(
                                            "build_execution_slice"
                                        ),
                                        "buildEvents": progress_state.get("build_events", []),
                                    },
                                },
                                attempt=progress_attempt,
                                iteration_kind=progress_iteration_kind,
                            )
                            for frame in _workflow_ag_ui_frames(
                                encoder,
                                run_id=run_id,
                                thread_id=thread_id,
                                events=events,
                                result=progress_state,
                                workspace=workspace,
                            ):
                                yield frame
                        # 工具活动已走独立临时事件，不能复制到可保存的 ProcessStep。
                        if progress.get("ephemeral") is True:
                            continue
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_workflow_node_label(progress_node)}",
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=progress_iteration_kind,
                            build_execution_slice=progress_state.get(
                                "build_execution_slice"
                            ),
                        )
                        continue
                    if event_type in {"integration_test.checks", "unit_test.checks"}:
                        checks = integration_test_checks(progress)
                        if not checks:
                            continue
                        process_sequence += 1
                        check_node = (
                            "unit_test" if event_type == "unit_test.checks" else "integration_test"
                        )
                        test_attempt = _current_node_attempt(node_attempts, check_node)
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(check_node, test_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_workflow_node_label(check_node)}",
                            detail=integration_test_check_summary(checks),
                            sequence=process_sequence,
                            checks=checks,
                            node_name=check_node,
                            attempt=test_attempt,
                            iteration_kind=_iteration_kind(
                                check_node, test_attempt
                            ),
                        )
                        continue
                    if event_type == "code_review.scan":
                        public_scan = _workflow_code_review_scan(progress)
                        current_file = public_scan.get("currentFile")
                        if not current_file:
                            continue
                        process_sequence += 1
                        progress_node = "code_review"
                        progress_attempt = _current_node_attempt(node_attempts, progress_node)
                        scan_state = {
                            "status": "running",
                            "current_file": current_file,
                        }
                        # 当前文件只存在于本次 AG-UI 运行态，不进入 LangGraph checkpoint。
                        stream_state["code_review_scan"] = scan_state
                        progress_state = {
                            **stream_state,
                            "phase": "code_review",
                            "status": "in_progress",
                        }
                        progress_message = f"正在审查文件：{current_file}"
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=progress_state,
                            workspace=workspace,
                        ):
                            yield frame
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title="正在执行代码审查",
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                        )
                        continue
                    if event_type in {"code_review.repair", "code_review.build_checks"}:
                        process_sequence += 1
                        progress_node = "code_review"
                        progress_attempt = _current_node_attempt(node_attempts, progress_node)
                        current_repair = dict(
                            stream_state.get("code_review_repair_result") or {}
                        )
                        if event_type == "code_review.repair":
                            current_repair.update(
                                {
                                    "status": "repairing",
                                    "iteration": progress.get("attempt", current_repair.get("iteration", 0)),
                                    "summary": str(
                                        progress.get("message") or "正在修复代码审查问题。"
                                    )[:2_000],
                                }
                            )
                        else:
                            checks = progress.get("checks")
                            checks = checks if isinstance(checks, list) else []
                            # 构建器按检查项逐条发送进度；按 id 合并而不是覆盖，
                            # 这样前端能在三项检查尚未全部结束时看到已完成的行。
                            existing_checks = current_repair.get("build_checks")
                            existing_checks = (
                                existing_checks
                                if isinstance(existing_checks, list)
                                else []
                            )
                            checks_by_id = {
                                str(item.get("id") or ""): item
                                for item in existing_checks
                                if isinstance(item, dict) and str(item.get("id") or "")
                            }
                            for check in checks:
                                if isinstance(check, dict):
                                    check_id = str(check.get("id") or "")
                                    if check_id:
                                        checks_by_id[check_id] = check
                            current_repair.update(
                                {
                                    "status": "building",
                                    "build_checks": list(checks_by_id.values())[:10],
                                    "summary": "正在执行审查修复后的前后端构建检查。",
                                }
                            )
                        # custom 事件本身不写入 LangGraph checkpoint，但必须更新本轮
                        # 运行态，避免下一个进度帧或启动进度帧回到旧的确认状态。
                        stream_state["code_review_repair_result"] = current_repair
                        stream_state["code_review_repair_status"] = current_repair.get(
                            "status", "repairing"
                        )
                        progress_state = {
                            **stream_state,
                            "phase": "code_review",
                            "status": "in_progress",
                            "code_review_repair_result": current_repair,
                        }
                        public_repair = _workflow_code_review_repair(
                            current_repair, "code_review"
                        )
                        progress_message = str(
                            progress.get("message")
                            or (
                                "正在修复代码审查问题。"
                                if event_type == "code_review.repair"
                                else "正在执行审查修复后的前后端构建检查。"
                            )
                        )
                        _workflow_event(
                            events,
                            "workflow.node.progress",
                            run_id=run_id,
                            thread_id=thread_id,
                            node_name=progress_node,
                            status="running",
                            message=progress_message,
                            data={
                                "phase": "code_review",
                                "codeReviewRepair": public_repair,
                            },
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                            node_label=_runtime_node_label(progress_node, progress_state),
                        )
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=progress_state,
                            workspace=workspace,
                        ):
                            yield frame
                        yield _process_frame(
                            encoder,
                            # 审查节点开始、修复和构建检查共用同一稳定步骤 ID，
                            # 前端据此原位更新，避免时间线重复显示同一审查动作。
                            id=_process_step_id(progress_node, progress_attempt),
                            kind="workflow",
                            status="running",
                            title=(
                                "正在修复审查的问题"
                                if event_type == "code_review.repair"
                                else "正在执行前后端构建检查"
                            ),
                            detail=progress_message,
                            sequence=process_sequence,
                            node_name=progress_node,
                            attempt=progress_attempt,
                            iteration_kind=_iteration_kind(progress_node, progress_attempt),
                        )
                        continue
                    if event_type == "integration_test.repair.started":
                        process_sequence += 1
                        repair_attempt = node_attempts.get("small_task_repair", 0) + 1
                        repair_preparation_attempt = repair_attempt
                        yield _process_frame(
                            encoder,
                            id=_process_step_id("small_task_repair", repair_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_workflow_node_label('small_task_repair')}",
                            detail=str(
                                progress.get("message")
                                or "正在分析失败原因并准备局部修复。"
                            ),
                            sequence=process_sequence,
                            node_name="small_task_repair",
                            attempt=repair_attempt,
                            iteration_kind=_iteration_kind(
                                "small_task_repair", repair_attempt
                            ),
                        )
                        continue
                    if event_type == "small_task.tool_activity":
                        activity = (
                            progress.get("activity")
                            if isinstance(progress.get("activity"), dict)
                            else {}
                        )
                        activity_status = str(activity.get("status") or "running")
                        if activity_status not in {"running", "completed", "failed"}:
                            activity_status = "running"
                        process_sequence += 1
                        task_id = str(activity.get("taskId") or "")
                        tool_node = str(progress.get("node_name") or "small_task_repair")
                        tool_attempt = _current_node_attempt(node_attempts, tool_node)
                        call_id = str(activity.get("callId") or process_sequence)
                        yield _process_frame(
                            encoder,
                            # 每次工具调用独立归档；同一次调用的开始、完成和失败原位更新。
                            id=f"small-task-tool:{tool_node}:{tool_attempt}:{task_id}:{call_id}",
                            kind="command" if activity.get("category") == "execute" else "tool",
                            status=activity_status,
                            title=str(activity.get("tool") or "SmallTask 工作区工具"),
                            detail=str(
                                activity.get("message")
                                or activity.get("path")
                                or "SmallTask Agent 正在执行局部任务。"
                            ),
                            sequence=process_sequence,
                            node_name=tool_node,
                            attempt=tool_attempt,
                        )
                        continue
                    if event_type == OUTPUT_EVENT:
                        output = TechnicalPlanningOutput.model_validate({key: value for key, value in progress.items() if key != "type"})
                        yield encoder.encode(CustomEvent(name=OUTPUT_EVENT, value={
                            "runId": run_id, "threadId": thread_id,
                            **output.model_dump(exclude_none=True),
                        }))
                        continue
                    if event_type == "requirements.output":
                        kind = str(progress.get("kind") or "thinking")
                        if kind not in {"thinking", "output"}:
                            continue
                        text = progress.get("text")
                        done = bool(progress.get("done"))
                        if (isinstance(text, str) and text) or done:
                            yield encoder.encode(
                                CustomEvent(
                                    name="requirements.output",
                                    value={
                                        "runId": run_id,
                                        "threadId": thread_id,
                                        "kind": kind,
                                        **({"text": text} if isinstance(text, str) and text else {}),
                                        **({"done": True} if done else {}),
                                    },
                                )
                            )
                        continue
                    if event_type == "llm.token":
                        if str(current_phase).startswith("technical_planning"):
                            token = progress.get("token")
                            if isinstance(token, str) and token:
                                output = TechnicalPlanningOutput(kind="text", text=token)
                                yield encoder.encode(CustomEvent(name=OUTPUT_EVENT, value={
                                    "runId": run_id, "threadId": thread_id,
                                    **output.model_dump(exclude_none=True),
                                }))
                            continue
                        yield encoder.encode(
                            CustomEvent(
                                name="llm.token",
                                value={
                                    "token": progress.get("token", ""),
                                    "node": progress.get("node", ""),
                                },
                            )
                        )
                        continue
                    # 其它未知 custom 事件:静默跳过,保持向后兼容。
                    continue

                if stream_mode == "messages":
                    message_chunk, metadata = chunk
                    node_name = ""
                    if isinstance(metadata, dict):
                        node_name = str(metadata.get("langgraph_node") or "")
                    if node_name == "prepare_build_tasks":
                        # 生成现场统一走临时事件，模型片段及工具细节不能进入可保存的消息过程。
                        continue
                    expose_tool_activity = node_name != "prepare_build_tasks"
                    process_frames, process_sequence = _message_process_frames(
                        encoder,
                        message_chunk=message_chunk,
                        metadata=metadata,
                        reasoning_steps=reasoning_steps,
                        tool_steps=tool_steps,
                        tool_indexes=tool_indexes,
                        sequence=process_sequence,
                        expose_tool_activity=expose_tool_activity,
                    )
                    for frame in process_frames:
                        yield frame
                    continue

                for node_name, update in chunk.items():
                    if node_name == "__interrupt__":
                        continue
                    if not isinstance(update, dict):
                        continue
                    if node_name in PROCESS_NODES:
                        # 以真实节点返回为清理边界，等待确认同样不再保留生成现场。
                        yield development_process_frame(
                            encoder, run_id=run_id, node_name=node_name,
                            attempt=_current_node_attempt(node_attempts, node_name),
                            state=stream_state,
                        )
                    if node_name == "code_review":
                        # 扫描完成、失败或进入修复后立即清除瞬态文件，防止终帧残留。
                        stream_state.pop("code_review_scan", None)
                    if initial_plan_report_run and (node_name == "technical_planning_commit"
                                                    or update.get("technical_plan_baseline")):
                        planning_errors.end_initial_plan(initial_plan_report_run)
                        initial_plan_report_run = None
                    pending_error_update = workbench_errors.pending_update(
                        pending_error_update, stream_state, node_name, update,
                    )
                    # 节点更新是 LangGraph 的增量结果；先合并进运行态，供后续
                    # launch_project.progress 和 code_review.build_checks 帧继续投影。
                    stream_state.update(update)
                    result = dict(stream_state)
                    if (
                        workflow_scope == "application_planning"
                        and node_name.endswith("_review")
                    ):
                        # review 节点只完成 interrupt 恢复交接；对外继续展示真实产物节点，
                        # 同时立即投影服务端创建的修订事务，避免生成期间文案闪回首次生成。
                        current_phase = first_node_name
                        resumed_state = {
                            **update,
                            "phase": first_node_name,
                            "status": "running",
                        }
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=resumed_state,
                            workspace=workspace,
                        ):
                            yield frame
                        review_next_nodes = _workflow_next_nodes(node_name, update)
                        if len(review_next_nodes) == 1:
                            # 这里只更新展示 mirror；异常收口会从 committed history
                            # 重新解析真实 Node Entry Boundary，并覆盖任何陈旧 mirror。
                            next_node = review_next_nodes[0]
                            await best_effort_recovery_observation(
                                operation="node.started",
                                workspace=workspace,
                                run_id=run_id,
                                thread_id=thread_id,
                                workflow_scope=workflow_scope,
                                callback=lambda: observe_node_started(
                                    workspace=workspace,
                                    run_id=run_id,
                                    thread_id=thread_id,
                                    workflow_scope=workflow_scope,
                                    node_name=next_node,
                                ),
                            )
                        continue
                    current_phase = node_name
                    if not workflow_scope:
                        # 创建规划节点沿用自身的确认状态，不投射工作台执行边界。
                        lifecycle_update = dict(stream_state)
                        lifecycle_payload = project_workflow_lifecycle_boundary(
                            workspace,
                            run_id=run_id,
                            node_name=node_name,
                            update=lifecycle_update,
                        )
                        completion = lifecycle_update.get(
                            "application_revision_completion"
                        )
                        if isinstance(completion, dict):
                            update["application_revision_completion"] = completion
                            _workflow_event(
                                events,
                                "application-revision",
                                run_id=run_id,
                                thread_id=thread_id,
                                status="completed",
                                message="应用二次修改已通过最终验收。",
                                data={"changeId": completion.get("changeId")},
                            )
                        if lifecycle_payload is not None:
                            update["lifecycle"] = lifecycle_payload
                            # 先广播最新 revision，再继续发送节点投影。
                            yield encoder.encode(
                                CustomEvent(
                                    name="application-lifecycle",
                                    value=lifecycle_payload,
                                )
                            )

                    stream_state.update(update)
                    result = dict(stream_state)

                    for frame in _pending_tool_frames(
                        encoder,
                        update=update,
                        tool_steps=tool_steps,
                        sequence=process_sequence,
                    ):
                        yield frame

                    detail = _workflow_node_detail(node_name, update)
                    node_attempt = _current_node_attempt(node_attempts, node_name)
                    node_iteration_kind = _iteration_kind(node_name, node_attempt)
                    terminal_status = _terminal_process_status(node_name, update)
                    node_payload = {
                        "phase": update.get("phase", node_name),
                        "stateDelta": _workflow_event_state(update),
                        "detail": detail.get("data", {}),
                        "artifacts": _workflow_artifacts(update),
                    }
                    completed_event = _workflow_event(
                        events,
                        "workflow.node.completed",
                        run_id=run_id,
                        thread_id=thread_id,
                        node_name=node_name,
                        status=terminal_status,
                        message=detail.get("message")
                        or f"完成：{_runtime_node_label(node_name, update)}",
                        node_label=_runtime_node_label(node_name, update),
                        data=node_payload,
                        attempt=node_attempt,
                        iteration_kind=node_iteration_kind,
                    )
                    for frame in _workflow_ag_ui_frames(
                        encoder,
                        run_id=run_id,
                        thread_id=thread_id,
                        events=events,
                        result=update,
                        workspace=workspace,
                    ):
                        yield frame
                    process_sequence += 1
                    checks = (
                        integration_test_checks(
                            update.get(
                                "unit_test_results"
                                if node_name == "unit_test"
                                else "test_results",
                                [],
                            )
                        )
                        if node_name in {"integration_test", "unit_test"}
                        else None
                    )
                    process_detail = (
                        integration_test_check_summary(checks)
                        if checks
                        else str(completed_event["message"])
                    )
                    yield _process_frame(
                        encoder,
                        id=_process_step_id(node_name, node_attempt),
                        kind="workflow",
                        status=terminal_status,
                        title=_runtime_terminal_process_title(
                            node_name,
                            terminal_status,
                            update,
                        ),
                        detail=process_detail,
                        sequence=process_sequence,
                        authorization_bootstrap=(
                            detail.get("data", {}).get("authorizationBootstrap")
                            if node_name in {"authorization_bootstrap", "builtin_authorization_bootstrap"} else None
                        ),
                        checks=checks,
                        node_name=node_name,
                        attempt=node_attempt,
                        iteration_kind=node_iteration_kind,
                        build_execution_slice=(
                            update.get("build_execution_slice")
                            if node_name == "build"
                            else None
                        ),
                        workspace_inspection=(
                            detail.get("data", {}).get("workspaceInspection")
                            if node_name == "inspect_workspace"
                            else None
                        ),
                    )
                    for frame in _tool_result_frames(
                        encoder,
                        update=update,
                        tool_steps=tool_steps,
                        sequence=process_sequence,
                    ):
                        yield frame

                    # DAG 分流需要已确认的规划，Build 分流需要页面范围与重规划信号。
                    # 其他节点保留既有增量投影，避免继承无关的上游控制字段。
                    next_nodes = _workflow_next_nodes(
                        node_name,
                        stream_state if node_name in {"prepare_build_tasks", "build"} else update,
                    )
                    if (
                        node_name == "integration_test"
                        and repair_preparation_attempt is not None
                    ):
                        if "small_task_repair" not in next_nodes:
                            process_sequence += 1
                            requires_input = (
                                update.get("integration_next_action")
                                == "await_user_input"
                            )
                            repair_plan = update.get("repair_task_plan")
                            repair_reason = (
                                str(repair_plan.get("reason") or "")
                                if isinstance(repair_plan, dict)
                                else ""
                            )
                            repair_detail = repair_reason or (
                                "自动修复需要额外确认。"
                                if requires_input
                                else "当前失败无法自动修复。"
                            )
                            yield _process_frame(
                                encoder,
                                id=_process_step_id(
                                    "small_task_repair", repair_preparation_attempt
                                ),
                                kind="workflow",
                                status=(
                                    "requires_user_input"
                                    if requires_input
                                    else "failed"
                                ),
                                title=(
                                    "局部修复范围需要确认"
                                    if requires_input
                                    else "未能启动局部修复"
                                ),
                                detail=repair_detail,
                                sequence=process_sequence,
                                node_name="small_task_repair",
                                attempt=repair_preparation_attempt,
                                iteration_kind=_iteration_kind(
                                    "small_task_repair", repair_preparation_attempt
                                ),
                            )
                        repair_preparation_attempt = None

                    for next_node in next_nodes:
                        if len(next_nodes) == 1:
                            # 顺序 Workflow 已确定唯一下一节点；即使该节点在首个 update 前异常，
                            # fail_workflow_lifecycle 也必须记录已经投影 started 的真实 phase。
                            current_phase = next_node
                        next_attempt = _next_node_attempt(node_attempts, next_node)
                        next_iteration_kind = _iteration_kind(next_node, next_attempt)
                        next_started_result = dict(stream_state)
                        if workflow_scope == "application_planning" and next_node != "ui_confirmation":
                            # 下一阶段开始帧不能复用上一阶段的待确认载荷，避免旧面板遮住新阶段进度。
                            next_started_result.pop("clarification", None)
                        next_event = _workflow_event(
                            events,
                            "workflow.node.started",
                            run_id=run_id,
                            thread_id=thread_id,
                            node_name=next_node,
                            status="running",
                            message=f"正在执行：{_runtime_node_label(next_node, update)}",
                            node_label=_runtime_node_label(next_node, update),
                            attempt=next_attempt,
                            iteration_kind=next_iteration_kind,
                        )
                        if not (next_node == "handle_failure" and update.get("status") == "failed"):
                            # handle_failure 是收尾节点，不得覆盖原业务失败的 durable current_node。
                            await best_effort_recovery_observation(
                                operation="node.started",
                                workspace=workspace,
                                run_id=run_id,
                                thread_id=thread_id,
                                workflow_scope=workflow_scope,
                                callback=lambda: observe_node_started(
                                    workspace=workspace,
                                    run_id=run_id,
                                    thread_id=thread_id,
                                    workflow_scope=workflow_scope,
                                    node_name=next_node,
                                ),
                            )
                        for frame in _workflow_ag_ui_frames(
                            encoder,
                            run_id=run_id,
                            thread_id=thread_id,
                            events=events,
                            result=next_started_result,
                            workspace=workspace,
                        ):
                            yield frame
                        process_sequence += 1
                        yield _process_frame(
                            encoder,
                            id=_process_step_id(next_node, next_attempt),
                            kind="workflow",
                            status="running",
                            title=f"正在执行 {_runtime_node_label(next_node, update)}",
                            detail=str(next_event["message"]),
                            sequence=process_sequence,
                            node_name=next_node,
                            attempt=next_attempt,
                            iteration_kind=next_iteration_kind,
                        )

            # 真实 LangGraph 提供 aget_state；测试或兼容 Graph 可能只通过流更新返回状态。
            if hasattr(active_graph, "aget_state"):
                snapshot = await active_graph.aget_state(
                    recovery_observation_config or config
                )
                result = dict(snapshot.values)
                if workflow_scope == "application_planning":
                    result = project_application_planning_interrupt(result, snapshot)
            result.update(boundary_state)
            # 规划恢复的 admission lifecycle 是入场快照；终帧必须保留节点提交的
            # 最新修订状态，否则会把 continuation_ready 覆盖回 template_reconcile_failed。
            if lifecycle_payload is not None and workflow_scope != "application_planning":
                result["lifecycle"] = lifecycle_payload
            summary = _workflow_summary(result, events)
            execution_status = durable_execution_status(result=result, summary=summary)
            if pending_error_update and execution_status.value in ("failed", "awaiting_user"):
                # 只处理本次增量；最终成功、取消、自动重试成功或异常退出均不补报中间结果。
                reporter = planning_errors if workflow_scope == "application_planning" else workbench_errors
                reporter.report_update(*pending_error_update, thread_id=thread_id, run_id=run_id)
            if execution_status.value == "failed":
                failed_run = True
                # 正常返回的业务失败也必须等待残留线程和命令退出，才发布可重试终态。
                failure_drained = await wait_failed_run(run_id)
                released = release_failed_execution_resources(workspace, run_id) if failure_drained and workflow_lifecycle_owned else None
                if released is not None and workflow_lifecycle_owned:
                    lifecycle_payload = application_lifecycle_payload(released)
                    result["lifecycle"] = lifecycle_payload
                    yield encoder.encode(CustomEvent(name="application-lifecycle", value=lifecycle_payload))
            if durable_execution_started:
                await best_effort_recovery_observation(
                    operation="execution.finished",
                    workspace=workspace,
                    run_id=run_id,
                    thread_id=thread_id,
                    workflow_scope=workflow_scope,
                    callback=lambda: observe_execution_finished(
                        workspace=workspace,
                        run_id=run_id,
                        thread_id=thread_id,
                        workflow_scope=workflow_scope,
                        status=durable_execution_status(result=result, summary=summary),
                    ),
                )
            finished_event = _workflow_event(
                events,
                "workflow.run.finished",
                run_id=run_id,
                thread_id=thread_id,
                status=str(summary.get("status") or "completed"),
                message=str(summary.get("message") or "Workflow run finished."),
                data={"summary": summary},
            )
            final_payload = _workflow_visual_payload(
                run_id=run_id,
                thread_id=thread_id,
                summary=summary,
                events=events,
                result=result,
                workspace=workspace,
            )
            for frame in _workflow_ag_ui_frames(
                encoder,
                run_id=run_id,
                thread_id=thread_id,
                events=events,
                result=result,
                visual_payload=final_payload,
                workspace=workspace,
            ):
                yield frame
            for frame in _text_delta_frames(
                encoder,
                message_id,
                f"{summary.get('message') or finished_event['message']}\n",
            ):
                yield frame
            yield encoder.encode(TextMessageEndEvent(messageId=message_id))
            yield encoder.encode(
                RunFinishedEvent(
                    threadId=thread_id,
                    runId=run_id,
                    result=jsonable_encoder(
                        {
                            "messageId": message_id,
                            "agentMode": "workflow",
                            "workflow": final_payload,
                            "summary": summary,
                            "events": events,
                            "result": _public_workflow_state(result),
                        }
                    ),
                )
            )
        except asyncio.CancelledError:
            if durable_execution_started and active_graph is not None and config is not None:
                await best_effort_recovery_observation(
                    operation="execution.cancelled",
                    workspace=workspace,
                    run_id=run_id,
                    thread_id=thread_id,
                    workflow_scope=workflow_scope,
                    callback=lambda: observe_execution_cancelled(
                        workspace=workspace,
                        run_id=run_id,
                        thread_id=thread_id,
                        workflow_scope=workflow_scope,
                        explicitly_cancelled=workspace_process_registry.is_run_cancelled(
                            run_id
                        ) and not (
                            # 技术规划的停止生成表示暂停，保留 checkpoint 供现有恢复入口继续。
                            workflow_scope == "application_planning"
                            and current_phase in {
                                "technical_planning", "technical_planning_begin",
                                "technical_planning_generate", "technical_planning_commit",
                            }
                        ),
                        backend_instance_id=backend_identity.instance_id,
                    ),
                )
            if workflow_lifecycle_owned:
                lifecycle_payload = stop_workflow_lifecycle(
                    workspace,
                    run_id=run_id,
                    phase=current_phase,
                )
            raise
        except Exception as exc:
            from app.services.development_artifacts import DevelopmentArtifactsIncompleteError

            # 只读取同一 Workflow Run 的结构化失败；模型主失败和规划逐轮原因各自归因。
            failure_evidence = classify_execution_failure(exc, operation=current_phase)
            # 已提供中文说明的失败共用原诊断合同；其他异常继续沿原处理路径。
            structured_failure = failure_evidence if failure_evidence.user_message else None
            stale_planning_failure = (
                isinstance(exc, DagPlanningError)
                and exc.snapshot is not None
                and exc.snapshot.workflow_run_id != run_id
            )
            if (
                isinstance(exc, DagPlanningError)
                and exc.snapshot is not None
                and exc.snapshot.workflow_run_id == run_id
                and len(exc.issues) == 1
                and exc.snapshot.failure == exc.issues[0]
            ):
                structured_failure = failure_evidence_from_issue(exc.snapshot.failure)
            if (
                structured_failure is None and isinstance(exc, DagPlanningError)
                and exc.snapshot is not None and not stale_planning_failure
            ):
                from app.services.planning_failure_diagnostic import planning_failure_evidence

                structured_failure = planning_failure_evidence(
                    exc.snapshot, source_run_id=run_id, source_thread_id=thread_id,
                )
            # AG-UI 失败帧可能先于权威对账到达，先脱敏再向任何 UI 文本/事件暴露。
            if stale_planning_failure:
                safe_error_message = "执行计划生成失败，未能确认本次错误。"
            elif structured_failure is not None:
                safe_error_message = (structured_failure.user_message or structured_failure.diagnostic_message
                                      or "模型调用失败，未能确定具体原因。")
            else:
                safe_error_message = sanitize_failure_diagnostic(exc) or type(exc).__name__
            authoritative_node = None
            gate_blocked = isinstance(exc, DevelopmentArtifactsIncompleteError)
            run_id_conflict = isinstance(
                exc,
                (DurableExecutionRunConflictError, WorkflowRunAlreadyActiveError),
            )
            if not gate_blocked and not run_id_conflict and (durable_execution_started or workflow_lifecycle_owned):
                failed_run = True
                failure_error = exc
                yield encoder.encode(CustomEvent(name="workflow.cleanup", value={
                    "runId": run_id, "status": "running", "message": "执行失败，正在停止后台工作并释放占用。",
                }))
                # 先取消进程再关闭 producer；前台有界等待，后台保留实际退出与释放责任。
                failure_drained = await wait_failed_run(
                    run_id, graph_stream.aclose() if graph_stream is not None else None,
                )
                if not failure_drained:
                    safe_error_message += " 后台工作仍在退出；可点击重试等待清理完成，持续无法退出时请重启 Backend 后重试。"
            blocked_scope: dict[str, Any] = {}
            blocked_target: dict[str, str] = {}
            if gate_blocked:
                try:
                    current_lifecycle = load_application_lifecycle(workspace) if workspace else None
                except (OSError, ValueError):
                    # 状态文件损坏时仍收口 AG-UI 错误，不能在异常处理内再次中断流。
                    current_lifecycle = None
                if current_lifecycle and run_id in current_lifecycle.active_executions:
                    from app.domain.application_lifecycle import PendingInteractionType, WorkbenchExecutionStatus
                    from app.services.application_lifecycle import update_workbench_execution

                    execution = current_lifecycle.active_executions[run_id]
                    blocked_scope = {"type": execution.scope, "targetId": execution.target_id}
                    if execution.development_target and execution.development_target.api_contract_id:
                        blocked_scope["apiContractId"] = execution.development_target.api_contract_id
                    blocked_target = {"type": execution.scope, "id": execution.target_id, "label": execution.target_id}
                    current_lifecycle = update_workbench_execution(
                        workspace, run_id=run_id, phase="test_phase_confirmation",
                        status=WorkbenchExecutionStatus.AWAITING_USER,
                        pending_type=PendingInteractionType.TEST_PHASE_CONFIRMATION,
                        pending_payload={"testTarget": blocked_target, "testEntryGate": exc.gate.model_dump(mode="json", by_alias=True)},
                    )
                lifecycle_payload = application_lifecycle_payload(current_lifecycle) if current_lifecycle else None
                if lifecycle_payload:
                    yield encoder.encode(CustomEvent(name="application-lifecycle", value=lifecycle_payload))
            if workflow_lifecycle_owned and not gate_blocked and not run_id_conflict:
                lifecycle_payload = fail_workflow_lifecycle(
                    workspace,
                    run_id=run_id,
                    phase=current_phase,
                    error=exc,
                )
                # Regenerate 的旧 Pending 已在服务端提交点消费；失败终帧必须再次按磁盘
                # 计算 refresh，禁止前端沿用 A 或从失败 execution 合成伪 Pending。
                lifecycle_payload = await _lifecycle_payload_with_planning_refresh(
                    workspace,
                    lifecycle_payload,
                )
                released = release_failed_execution_resources(workspace, run_id) if failure_drained and workflow_lifecycle_owned else None
                if released is not None:
                    lifecycle_payload = await _lifecycle_payload_with_planning_refresh(
                        workspace, application_lifecycle_payload(released),
                    )
            error_code = (
                None if stale_planning_failure
                else structured_failure.code if structured_failure is not None
                else getattr(exc, "code", None)
            )
            result = {
                "status": "requires_user_input" if gate_blocked else "failed",
                # 规划失败保留实际节点归属，不能让通用 failed 标签把计划界面推到开发阶段。
                "phase": "test_phase_confirmation" if gate_blocked else current_phase if workflow_scope == "application_planning" else "failed",
                **({"planning_node": current_phase} if workflow_scope == "application_planning" else {}),
                "error": safe_error_message,
                **({"lifecycle": lifecycle_payload} if lifecycle_payload else {}),
                **({"error_code": error_code} if error_code else {}),
                **({"test_entry_gate": exc.gate.model_dump(mode="json", by_alias=True)} if gate_blocked else {}),
                **({
                    "build_execution_scope": blocked_scope,
                    "test_target": blocked_target,
                    "clarification": {
                        "mode": "test_phase_confirmation", "status": "requires_user_input",
                        "message": safe_error_message, "testTarget": blocked_target,
                        "testEntryGate": exc.gate.model_dump(mode="json", by_alias=True),
                        "questions": [],
                    },
                } if gate_blocked else {}),
            }
            summary = _workflow_summary(result, events)
            summary["message"] = (
                safe_error_message
                if gate_blocked or structured_failure is not None
                else f"Workflow failed：{type(exc).__name__}: {safe_error_message}"
            )
            if error_code:
                summary["errorCode"] = error_code
            if structured_failure is not None:
                summary["failureDiagnostic"] = public_failure_diagnostic(
                    structured_failure, source_run_id=run_id,
                )
            if durable_execution_started and active_graph is not None and config is not None:
                async def resolve_failure_node_entry() -> str | None:
                    """直接从 committed history 解析失败 Node 的精确 Entry Boundary。"""

                    source = await get_execution(workspace, run_id) if workspace else None
                    if source is None:
                        return None
                    boundary = await resolve_current_node_entry_boundary(
                        workspace=workspace,
                        source=source,
                        graph=active_graph,
                    )
                    return boundary.target_node

                # LangGraph checkpoint 是唯一 State authority；旁路表只缓存刚解析出的
                # identity，observer 是否及时消费 update 不再决定 FAILED 可恢复性。
                authoritative_node = await best_effort_recovery_observation(
                    operation="node_entry.resolved",
                    workspace=workspace,
                    run_id=run_id,
                    thread_id=thread_id,
                    workflow_scope=workflow_scope,
                    callback=resolve_failure_node_entry,
                )
                if gate_blocked:
                    await best_effort_recovery_observation(
                        operation="execution.finished",
                        workspace=workspace,
                        run_id=run_id,
                        thread_id=thread_id,
                        workflow_scope=workflow_scope,
                        callback=lambda: observe_execution_finished(
                            workspace=workspace,
                            run_id=run_id,
                            thread_id=thread_id,
                            workflow_scope=workflow_scope,
                            status=durable_execution_status(
                                result=result,
                                summary=summary,
                            ),
                        ),
                    )
                else:
                    await best_effort_recovery_observation(
                        operation="execution.failed",
                        workspace=workspace,
                        run_id=run_id,
                        thread_id=thread_id,
                        workflow_scope=workflow_scope,
                        callback=lambda: observe_execution_failed(
                            workspace=workspace,
                            run_id=run_id,
                            thread_id=thread_id,
                            workflow_scope=workflow_scope,
                            exception=exc,
                            failure=structured_failure,
                            authoritative_node=authoritative_node,
                        ),
                    )
            workbench_errors.report_failure(
                report_state or workflow_inputs, payload, authoritative_node or (current_phase if report_state is not None else None),
                thread_id=thread_id, run_id=run_id, exc=exc, message=safe_error_message,
                code=error_code, evidence=structured_failure or failure_evidence, gate_blocked=gate_blocked,
            )
            failed_event = _workflow_event(
                events,
                "workflow.test_entry.blocked" if gate_blocked else "workflow.run.failed",
                run_id=run_id,
                thread_id=thread_id,
                status="blocked" if gate_blocked else "failed",
                message=summary["message"],
                data={
                    "error": {
                        "type": type(exc).__name__,
                        "message": safe_error_message,
                        **({"code": error_code} if error_code else {}),
                        **({"testEntryGate": exc.gate.model_dump(mode="json", by_alias=True)} if gate_blocked else {}),
                    }
                },
            )
            failed_payload = _workflow_visual_payload(
                run_id=run_id,
                thread_id=thread_id,
                summary=summary,
                events=events,
                result=result,
                workspace=workspace,
            )
            for frame in _workflow_ag_ui_frames(
                encoder,
                run_id=run_id,
                thread_id=thread_id,
                events=events,
                result=result,
                visual_payload=failed_payload,
                workspace=workspace,
            ):
                yield frame
            if gate_blocked or input_error is not None:
                yield encoder.encode(
                    TextMessageContentEvent(messageId=message_id, delta=safe_error_message)
                )
            yield encoder.encode(TextMessageEndEvent(messageId=message_id))
            if gate_blocked or input_error is not None:
                yield encoder.encode(RunFinishedEvent(
                    threadId=thread_id, runId=run_id,
                    result=jsonable_encoder({"workflow": failed_payload, "result": result}),
                ))
                return
            yield encoder.encode(
                RunErrorEvent(
                    message=summary["message"],
                    code=str(error_code or "WORKFLOW_RUN_FAILED"),
                )
            )
        finally:
            planning_errors.end_initial_plan(initial_plan_report_run)

            async def persist_failed_cleanup() -> None:
                """原失败落盘与最终释放分开，失败补写不占住已退出的运行登记。"""
                if workflow_lifecycle_owned and failure_error is not None:
                    current = load_application_lifecycle(workspace) if workspace else None
                    execution = current.active_executions.get(run_id) if current else None
                    if execution is not None and execution.status.value != "failed":
                        fail_workflow_lifecycle(workspace, run_id=run_id, phase=current_phase, error=failure_error)
                if workflow_lifecycle_owned:
                    release_failed_execution_resources(workspace, run_id)
                if failure_error is not None and durable_execution_started and workspace:
                    await observe_drained_failure(workspace=workspace, run_id=run_id, thread_id=thread_id,
                        workflow_scope=workflow_scope, graph=active_graph, error=failure_error)
                elif durable_execution_started:
                    await observe_execution_finished(workspace=workspace, run_id=run_id, thread_id=thread_id,
                        workflow_scope=workflow_scope,
                        status=durable_execution_status(result={"status": "failed"}, summary={}))

            async def release_run_ownership() -> None:
                """先等真实工作退出，再独立补写终态及释放每层进程内持有。"""
                from app.services.execution_cleanup import retry_cleanup_persistence, finalize_runtime_ownership
                if failed_run:
                    await drain_failed_run(run_id)
                try:
                    if failed_run:
                        await retry_cleanup_persistence(persist_failed_cleanup)
                finally:
                    await finalize_runtime_ownership(heartbeat=heartbeat_task,
                        unregister=lambda: workflow_run_registry.unregister(run_id, task),
                        lease=workspace_lease,
                        planning_lock=application_planning_run_lock_instance if application_planning_run_lock_acquired else None)

            await shield_run_cleanup(release_run_ownership())

    return stream()


def _workflow_observability(
    *,
    settings: Settings,
    run_id: str,
    thread_id: str,
    project_id: str | None,
    workspace: str | None,
) -> dict[str, Any]:
    project = settings.langsmith_project or "default"
    trace_search_url = (
        "https://smith.langchain.com/"
        f"?{urlencode({'project': project, 'q': run_id})}"
    )
    return {
        "langsmith": {
            "enabled": settings.langsmith_tracing_enabled,
            "project": settings.langsmith_project,
            "endpoint": settings.langsmith_endpoint,
            "runId": run_id,
            "threadId": thread_id,
            "projectId": project_id,
            "workspace": workspace,
            "traceSearchUrl": trace_search_url
            if settings.langsmith_tracing_enabled
            else "",
        }
    }


def _augment_request_with_iteration_context(request: str, workspace: str | None) -> str:
    """新迭代时把 .devagentstudio/AGENTS.md 的内容拼到用户需求前面，让大模型了解应用现状。"""

    if not workspace:
        return request
    from pathlib import Path

    agents_md = Path(workspace).expanduser() / WORKSPACE_ARTIFACT_DIR / "AGENTS.md"
    if not agents_md.is_file():
        return request
    try:
        context = agents_md.read_text(encoding="utf-8").strip()
    except OSError:
        return request
    if not context:
        return request
    return (
        f"以下是上一迭代的应用现状总结（来自 AGENTS.md），请基于此理解当前应用状态：\n\n"
        f"{context}\n\n"
        f"---\n\n"
        f"本次迭代的新需求：\n{request}"
    )

from __future__ import annotations

from app.agents.model_operations import build_task_operation, model_operation
from app.branding import WORKSPACE_ARTIFACT_DIR

import contextvars
import logging
from copy import deepcopy
from uuid import uuid4

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from typing import Any, Callable

from langgraph.config import get_stream_writer

from app.config import dag_business_self_check_enabled
from app.agents.database.generator import generate_database_with_deep_agent
from app.agents.data_source.generator import generate_data_sources_with_deep_agent
from app.agents.frontend.generator import generate_frontend_with_deep_agent
from app.agents.frontend.task_packet import API, SERVICE as FRONTEND_TEMPLATE_SERVICE, task_kind
from app.services.frontend_api_preservation import ApiBaselineError, verification_task
from app.domain.models import (
    BuildTaskExecutionContractError,
    resolve_build_task_execution_contract,
)
from app.agents.repair_planner import (
    plan_build_failure_repair_with_repair_planner_agent,
)
from app.graph.nodes.common import (
    capture_agent_file_changes,
    refresh_code_graph_after_changes,
    workspace_from_state,
)
from app.graph.state import ProjectState
from app.agents.frontend.invocation_observation import record_invocation_file_facts
from app.observability.backend_log_redaction import LogRedactor
from app.observability.build_instrumentation import (
    bind_build_run, bind_build_tasks, observe_build, observe_repair, observe_task, observe_validation,
    record_ready_tasks,
)
from app.domain.execution_recovery import RecoveryExecutionError, WorkflowReentryReason
from app.services.build_restart import fresh_build_tasks, refresh_build_workspace, restart_build_state
from app.services.node_recovery_context import current_node_recovery_context
from app.agents.auto_dedup_backend import repair_create_only_scope
from app.services.build_repair_addition import validate_repair_addition
from app.services.frontend_repair_scope import page_scope_description
from app.services.frontend_repair_execution import run_approved_page_repair
from app.services.build_failure_diagnosis import diagnosis_only
from app.services.build_repair_planner import (
    approve_repair_scope_confirmation,
    append_repair_tasks_to_build_plan,
    close_repaired_parent_tasks,
    create_build_failure_repair_plan,
)
from app.graph.nodes.confirmation import extract_confirmation_answer, user_confirmed_text
from app.services.build_result_coordinator import apply_agent_results_with_scheduler
from app.services.build_task_confirmation import build_task_confirmation_read_model
from app.services.authorization_platform_projection import (
    PlatformProjectionBoundaryError,
    PlatformProjectionError,
    apply_platform_projections,
)
from app.services.authorization_edd import verify_authorization_edd
from app.services.business_acceptance_verifier import verify_business_acceptance
from app.services.business_acceptance_verifiers.route_contract import ROUTE_CHECKS, required_route_checks
from app.services.engineering_acceptance_verifier import apply_batch_scope_violation, unauthorized_batch_paths
from app.services.build_task_planner import (
    replace_build_task_plan_tasks,
    tasks_from_build_task_plan,
)
from app.services.template_state import assert_template_context_matches, load_template_state
from app.services.template_route_projector import (
    TemplateRouteProjectorError,
    apply_template_route_projection,
    build_route_projector_input,
)
from app.services.build_dispatch import BuildDispatch
from app.services.run_workers import is_run_cancelled_error
from app.services.build_task_retry_queue import (
    BuildTaskRetryAdvice, bind_build_task_retry_advice, current_build_task_retry_advice,
    register_build_scheduler, publish_build_retry_state, consume_build_task_retries, validate_task_retry,
)
from app.services.build_tool_activity import (
    path_matches_task_scope,
    task_ids_for_tool_activity,
)
from app.services.build_scheduler import (
    classify_task_result,
    current_failed_results,
    mark_tasks_running,
    normalize_task_results,
    ready_repair_task_ids,
    reset_failed_tasks_for_retry,
    retryable_failed_task_ids,
    build_scope_has_route_impact,
    resolve_execution_slice,
    select_ready_build_batch,
    summarize_build_runtime,
    hydrate_missing_failed_results,
    verify_task_file_changes,
)
from app.services.platform_task_executors import (
    PlatformTaskExecutorRegistryError,
    resolve_platform_task_executor,
)
from app.workspace.code_changes import (
    build_code_change_set,
    capture_workspace_changes,
    code_change_state_update,
    merge_code_change_sets,
)
from app.workspace.spec_documents import workspace_root
from app.workspace.task_documents import (
    _TASK_RUNTIME_FIELDS,
    build_run_task_plan_json_path,
    load_build_execution_record,
    build_task_plan_sha256,
    build_task_plan_json_path,
    load_build_task_plan_json,
    write_build_run_task_plan_json,
    write_build_execution_record,
    write_build_task_plan_execution_state,
)
from app.workspace.task_documents import write_repair_task_plan_json
from app.workspace.workspace_snapshot_documents import load_workspace_snapshot_json


Runner = Callable[..., list[dict[str, Any]]]
ProgressWriter = Callable[[dict[str, Any]], None]
BatchToolActivityCallback = Callable[
    [list[dict[str, Any]], dict[str, Any] | None],
    None,
]
MAX_PARALLEL_BUILD_TASKS = 3
logger = logging.getLogger("uvicorn.error")


def _runner_for_owner(owner: str) -> tuple[str, Runner] | None:
    """根据 v3 任务 owner 选择当前可用的代码执行器。"""

    if owner == "database":
        return "database.deep_agent", generate_database_with_deep_agent
    if owner == "backend":
        return "backend.deep_agent", generate_data_sources_with_deep_agent
    if owner == "frontend":
        return "frontend.deep_agent", generate_frontend_with_deep_agent
    return None


def _approved_database_change_plan(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """从审批暂停恢复的任务上读取已批准并待执行的数据库计划。"""

    for task in tasks:
        plan = task.get("approved_database_change_plan")
        if isinstance(plan, dict) and plan:
            return plan
    return None


def _workspace_snapshot_from_state(state: ProjectState) -> dict[str, Any]:
    """为 backend owner 读取检查阶段生成的完整 WorkspaceSnapshot。"""

    snapshot = state.get("workspace_snapshot")
    if isinstance(snapshot, dict) and snapshot:
        return snapshot
    snapshot_path = state.get("workspace_snapshot_path")
    if snapshot_path:
        return load_workspace_snapshot_json(snapshot_path)
    return {}


def _runner_exception_results(
    *,
    owner: str,
    owner_tasks: list[dict[str, Any]],
    exc: Exception,
) -> list[dict[str, Any]]:
    """把专业 Agent 执行异常转换为每个任务可展示的失败结果。"""

    reason = f"{type(exc).__name__}: {exc}"
    display_reason = f"任务执行器异常退出：{reason}"
    return [
        {
            "task_id": task["id"],
            "owner": owner or task.get("owner"),
            "status": "failed",
            "failure_category": "runner_crash",
            "failure_reason": display_reason,
            "agent_note": display_reason,
            "changed_files": [],
            "commands": [],
            "change_request": None,
        }
        for task in owner_tasks
    ]


def _database_approval_result(results: list[dict[str, Any]]) -> dict[str, Any] | None:
    """从数据库 Agent 结果中找出需要用户审批的高危操作。"""

    return next(
        (
            result
            for result in results
            if result.get("failure_category") == "database_approval_required"
            and isinstance(result.get("database_approval"), dict)
        ),
        None,
    )


def _reset_running_tasks_to_pending(
    tasks: list[dict[str, Any]],
    ready_task_ids: list[str],
) -> list[dict[str, Any]]:
    """数据库审批暂停时撤销本轮 running 标记，方便用户批准后继续调度。"""

    ready = set(ready_task_ids)
    return [
        (
            {
                **task,
                "status": "pending",
                "scheduler": {
                    **(
                        task.get("scheduler")
                        if isinstance(task.get("scheduler"), dict)
                        else {}
                    ),
                    "paused_for": "database_approval",
                },
            }
            if task.get("id") in ready and task.get("status") == "running"
            else task
        )
        for task in tasks
    ]


def _database_approval_payload(result: dict[str, Any]) -> dict[str, Any]:
    """把数据库高危审批结果转换为 Workflow clarification。"""

    approval = result.get("database_approval") if isinstance(result.get("database_approval"), dict) else {}
    risk = result.get("database_risk") if isinstance(result.get("database_risk"), dict) else {}
    plan = result.get("database_change_plan") if isinstance(result.get("database_change_plan"), dict) else {}
    statements = plan.get("statements") if isinstance(plan.get("statements"), list) else []
    return {
        "mode": "agent_approval",
        "status": "requires_user_input",
        "message": "数据库高危操作需要审批后才能执行。",
        "approval": approval,
        "tool": approval.get("tool") or "database.execute",
        "risk": risk,
        "database_change_plan": plan,
        "questions": [
            {
                "id": "database_approval",
                "header": "数据库审批",
                "question": str(
                    approval.get("description")
                    or "是否批准执行该高危数据库变更计划？"
                ),
                "type": "text",
                "placeholder": "在审批卡片中批准或拒绝；批准后继续当前工作流。",
            }
        ],
        "context": {
            "taskId": result.get("task_id"),
            "subject": approval.get("subject"),
            "details": approval.get("details"),
            "statementCount": len(statements),
        },
    }


def _database_approval_rejected_result(
    *,
    state: ProjectState,
    tasks: list[dict[str, Any]],
    paused_tasks: list[dict[str, Any]],
    build_task_plan: dict[str, Any],
) -> dict[str, Any]:
    """用户拒绝高危数据库审批后，把待审批数据库任务标记失败并结束本轮构建。"""

    paused_ids = {str(task.get("id") or "") for task in paused_tasks}
    rejected_results = [
        {
            "task_id": task["id"],
            "owner": str(task.get("owner") or "database"),
            "status": "failed",
            "failure_category": "database_approval_rejected",
            "failure_reason": "用户拒绝了高危数据库审批，数据库变更未执行。",
            "agent_note": "用户拒绝了高危数据库审批，数据库变更未执行。",
            "changed_files": [],
            "commands": [],
            "change_request": None,
        }
        for task in paused_tasks
    ]
    next_tasks = [
        (
            {
                **task,
                "status": "failed",
                "scheduler": {
                    **(
                        task.get("scheduler")
                        if isinstance(task.get("scheduler"), dict)
                        else {}
                    ),
                    "paused_for": "database_approval_rejected",
                },
            }
            if str(task.get("id") or "") in paused_ids
            else task
        )
        for task in tasks
    ]
    build_results = [
        *(
            state.get("build_results")
            if isinstance(state.get("build_results"), list)
            else []
        ),
        *rejected_results,
    ]
    execution_slice = resolve_execution_slice(
        build_task_plan=build_task_plan,
        tasks=next_tasks,
        build_execution_scope=state.get("build_execution_scope"),
    )
    build_summary = {
        **summarize_build_runtime(
            execution_slice["tasks"],
            _results_for_tasks(build_results, execution_slice["tasks"]),
        ),
        "status": "failed",
    }
    return {
        "phase": "build",
        "status": "failed",
        "tasks": next_tasks,
        "build_task_plan": replace_build_task_plan_tasks(
            build_task_plan,
            next_tasks,
        ),
        "build_results": build_results,
        "build_summary": build_summary,
        "build_execution_scope": state.get("build_execution_scope"),
        "build_execution_slice": execution_slice,
        "clarification": {},
        "database_approval_requests": [],
        "database_change_plan": {},
        "build_events": ["scheduler:database_approval_rejected"],
        "timeline": ["build"],
    }


def _execute_ready_tasks(
    state: ProjectState,
    ready_tasks: list[dict[str, Any]],
    *,
    on_batch_tool_activity: BatchToolActivityCallback | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把同一批就绪任务按独立 execution strategy 并发分发。"""

    all_results: list[dict[str, Any]] = []
    code_change_sets: list[dict[str, Any]] = []
    if len(ready_tasks) == 1:
        all_results, change_set = _execute_task(
            state, ready_tasks[0], on_batch_tool_activity=on_batch_tool_activity,
        )
        if change_set:
            code_change_sets.append(change_set)
    else:
        with ThreadPoolExecutor(
            max_workers=max(1, min(len(ready_tasks), MAX_PARALLEL_BUILD_TASKS)),
            thread_name_prefix="build-task",
        ) as executor:
            # 把节点线程的 LangGraph 运行上下文复制进每个任务工作线程；
            # 否则 custom 模式 stream writer 在回调中调用 get_config() 时缺少上下文，会抛 RuntimeError。
            futures = [
                executor.submit(
                    contextvars.copy_context().run,
                    _execute_task,
                    state,
                    task,
                    on_batch_tool_activity=on_batch_tool_activity,
                )
                for task in ready_tasks
            ]
            # 按提交顺序归并结果，保持任务结果和事件展示稳定。
            for future in futures:
                owner_results, owner_change_set = future.result()
                all_results.extend(owner_results)
                if owner_change_set:
                    code_change_sets.append(owner_change_set)
    workspace = workspace_from_state(state)
    if workspace and any("implementation_notes" in result for result in all_results):
        from app.services.backend_notes_sync import sync_backend_notes

        all_results, notes_changes = sync_backend_notes(str(workspace), ready_tasks, all_results)
        if notes_changes:
            code_change_sets.append(notes_changes)
    # Build Agent 可能执行编译或生成代码，target、generated-sources 等工程产物
    # 会自然出现在批次快照中；这些差异不再作为任务失败条件。
    return all_results, code_change_sets


@observe_task
def _execute_task(
    state: ProjectState,
    task: dict[str, Any],
    *,
    on_batch_tool_activity: BatchToolActivityCallback | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """先按执行策略分流单个 Task，未知 deterministic executor 绝不回退给 Agent。"""

    try:
        contract = resolve_build_task_execution_contract(task)
    except BuildTaskExecutionContractError as exc:
        return (
            normalize_task_results(
                dispatched_tasks=[task],
                raw_results=[
                    {
                        "task_id": task.get("id"),
                        "owner": task.get("owner"),
                        "status": "failed",
                        "failure_category": "execution_contract_error",
                        "failure_reason": str(exc),
                        "agent_note": str(exc),
                    }
                ],
            ),
            None,
        )
    if contract.execution_strategy == "deterministic":
        return _execute_deterministic_task(
            state,
            task,
            str(contract.platform_executor or ""),
        )
    approved_add = task.get("approved_add_path")
    if approved_add:
        root = workspace_root(state).resolve()
        try:
            validate_repair_addition(approved_add, root, state["tasks"], repair_id=task["id"])
        except ValueError as exc:
            return normalize_task_results(dispatched_tasks=[task], raw_results=[
                {"task_id": task["id"], "status": "failed", "failure_category": "repair_scope_stale",
                 "failure_reason": str(exc)},
            ]), None
        scope = frozenset(root / change["path"] for change in task["change_scope"])
        with repair_create_only_scope(root / approved_add, scope) as creation:
            results, change_set = _execute_owner_tasks(
                state, "backend", [task], on_batch_tool_activity=on_batch_tool_activity,
            )
        if not creation.written:
            for result in results:
                if result.get("status") in {"completed", "already_satisfied"}:
                    result.update(status="failed", failure_category="repair_addition_missing",
                                  failure_reason=f"本轮修复未实际新增 {approved_add}。")
                    result["scheduler_decision"] = classify_task_result(result)
        return results, change_set
    return _execute_owner_tasks(
        state,
        str(task.get("owner") or ""),
        [task],
        on_batch_tool_activity=on_batch_tool_activity,
    )


def _execute_deterministic_task(
    state: ProjectState,
    task: dict[str, Any],
    platform_executor: str,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """调用注册的平台执行器，并把结果接入普通 Task 的结果归一化与变更归属。"""

    try:
        executor = resolve_platform_task_executor(platform_executor)
    except PlatformTaskExecutorRegistryError as exc:
        raw_result = _deterministic_dispatch_failure(
            task,
            category="execution_contract_error",
            reason=str(exc),
            platform_executor=platform_executor,
        )
        return normalize_task_results(
            dispatched_tasks=[task],
            raw_results=[raw_result],
        ), None

    workspace = workspace_from_state(state)
    context = {
        "workspace": workspace or "",
        "formal_plan": state.get("project_plan"),
        "product_plan": state.get("product_plan"),
        "build_run_id": state.get("build_run_id"),
    }
    source_tool = platform_executor
    try:
        if workspace:
            captured = capture_agent_file_changes(
                workspace=workspace,
                source_tool=source_tool,
                action=lambda: executor(task, context),
                capture_exceptions=True,
            )
            if captured.error:
                if is_run_cancelled_error(captured.error):
                    return [], _filter_change_set_for_tasks(
                        captured.code_change_set, [task], source_tool=source_tool)
                raise captured.error
            raw_result = captured.value
            change_set = _filter_change_set_for_tasks(
                captured.code_change_set, [task], source_tool=source_tool
            )
        else:
            raw_result = executor(task, context)
            change_set = None
    except Exception as exc:
        if is_run_cancelled_error(exc):
            return [], None
        reason = f"{type(exc).__name__}: {exc}"
        raw_result = _deterministic_dispatch_failure(
            task,
            category="runner_crash",
            reason=f"平台确定性执行器异常退出：{reason}",
            platform_executor=platform_executor,
        )
        change_set = None

    return normalize_task_results(
        dispatched_tasks=[task],
        raw_results=[raw_result] if isinstance(raw_result, dict) else [],
    ), change_set


def _deterministic_dispatch_failure(
    task: dict[str, Any],
    *,
    category: str,
    reason: str,
    platform_executor: str,
) -> dict[str, Any]:
    """构造 deterministic dispatch 自身失败时的标准 Task 结果。"""

    return {
        "task_id": task.get("id"),
        "owner": task.get("owner"),
        "execution_strategy": "deterministic",
        "platform_executor": platform_executor,
        "status": "failed",
        "failure_category": category,
        "failure_reason": reason,
        "agent_note": reason,
        "changed_files": [],
        "commands": [],
        "change_request": None,
        "executed_by": {
            "agent": "platform",
            "mode": "deterministic",
            "source": platform_executor,
        },
    }


def _execute_owner_tasks(
    state: ProjectState,
    owner: str,
    owner_tasks: list[dict[str, Any]],
    *,
    on_batch_tool_activity: BatchToolActivityCallback | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """在 agent 策略内按代码领域 owner 选择专业 Agent，并归属真实写入。"""

    runner_entry = _runner_for_owner(owner)
    if runner_entry is None:
        return (
            normalize_task_results(
                dispatched_tasks=owner_tasks,
                raw_results=[
                    {
                        "task_id": task["id"],
                        "owner": owner,
                        "status": "failed",
                        "failure_category": "runner_protocol_error",
                        "agent_note": f"No CodeRunner is registered for owner: {owner}.",
                    }
                    for task in owner_tasks
                ],
            ),
            None,
        )

    workspace = workspace_from_state(state)
    source_tool, runner = runner_entry
    mutation_paths: set[str] = set()

    def record_tool_activity(activity: dict[str, Any]) -> None:
        """记录当前任务 Agent 的文件写入意图，并继续投射实时工具活动。"""

        if str(activity.get("category") or "") in {"write", "delete"}:
            normalized_path = _normalize_tool_activity_path(activity.get("path"))
            if normalized_path:
                mutation_paths.add(normalized_path)
        if on_batch_tool_activity is not None:
            on_batch_tool_activity(owner_tasks, activity)

    try:
        with model_operation(build_task_operation(owner, owner_tasks), business_stage="build"):
            before_files: set[str] = (
                {
                    _normalize_tool_activity_path(path)
                    for task in owner_tasks
                    for path in task.get("target_files", [])
                    if (Path(workspace).expanduser() / str(path).lstrip("/")).is_file()
                }
                if workspace and owner == "frontend"
                else set()
            )
            # 在调用 Agent 之前固定已有导出，只给独立验收使用，不污染正式计划及模型上下文。
            api_recovery: dict[str, str] = {}
            verification_tasks = [
                verification_task(task, workspace, FRONTEND_TEMPLATE_SERVICE[1:],
                                  state.get("build_results", []), api_recovery)
                if owner == "frontend" and workspace and task_kind(task) == API else task
                for task in owner_tasks
            ]
            def invoke_runner():
                """在同一份变更快照内运行已授权的文件操作和页面实施。"""
                return runner(
                    project_plan=state["project_plan"],
                    build_task_plan=state["build_task_plan"],
                    tasks=owner_tasks,
                    **({"api_recovery": api_recovery} if api_recovery else {}),
                    workspace=workspace,
                    selected_skill_names=state.get("selected_skill_names"),
                    **(
                        {"workspace_snapshot": _workspace_snapshot_from_state(state)}
                        if owner == "backend"
                        else {}
                    ),
                    **({
                        "page_template": state.get("page_template"),
                        "template_page_id": state.get("selectedPageId"),
                        "ui_designs": state.get("ui_designs"),
                    } if owner == "frontend" else {}),
                    **(
                        {"database_change_plan": _approved_database_change_plan(owner_tasks)}
                        if owner == "database"
                        else {}
                    ),
                    # 即使前端没有订阅工具进度也必须记录写入，文件归属不能依赖 UI 回调。
                    on_tool_activity=record_tool_activity,
                )

            page_repair = owner_tasks[0] if owner == "frontend" and owner_tasks[0].get("approved_page_files") else None
            captured = capture_agent_file_changes(
                workspace=workspace, source_tool=source_tool, capture_exceptions=True,
                action=(lambda: run_approved_page_repair(state, page_repair, mutation_paths, invoke_runner))
                if page_repair else invoke_runner,
            )
            if captured.error:
                if is_run_cancelled_error(captured.error):
                    # 取消没有任务终态，但停止前的真实文件差异仍需保留并归属。
                    return [], _filter_change_set_for_tasks(
                        captured.code_change_set, owner_tasks, source_tool=source_tool,
                        mutation_paths=mutation_paths)
                raise captured.error
    except ApiBaselineError as exc:
        return normalize_task_results(dispatched_tasks=owner_tasks, raw_results=[
            {"task_id": task["id"], "status": "failed", "failure_category": "business_acceptance_blocked",
             "failure_reason": str(exc), "acceptance_status": {"business": "blocked"}}
            for task in owner_tasks
        ]), None
    except Exception as exc:
        if is_run_cancelled_error(exc):
            return [], None
        return (
            normalize_task_results(
                dispatched_tasks=owner_tasks,
                raw_results=_runner_exception_results(
                    owner=owner,
                    owner_tasks=owner_tasks,
                    exc=exc,
                ),
            ),
            None,
        )
    finally:
        if on_batch_tool_activity is not None:
            on_batch_tool_activity(owner_tasks, None)

    owner_change_set = _filter_change_set_for_tasks(
        captured.code_change_set,
        owner_tasks,
        source_tool=source_tool,
        mutation_paths=mutation_paths,
    )
    normalized_results = normalize_task_results(
        dispatched_tasks=owner_tasks,
        raw_results=captured.value,
    )
    for result in normalized_results:
        detail = result.get("failure_detail")
        execution = detail.get("execution") if isinstance(detail, dict) else None
        if isinstance(execution, dict):
            # 只有完整的前后快照能证明“没有修改”，不能依赖协调器的空列表默认值。
            execution["code_changes_verified"] = captured.snapshots_verified
    # Agent 自报的验收证据不能替代平台独立验收。
    sanitized_results = [
        {
            key: value
            for key, value in result.items()
            if key not in {
                "acceptance_evidence",
                "authorization_warnings",
                "business_acceptance_evidence",
                "business_acceptance_summary",
            }
        }
        for result in normalized_results
    ]
    if owner != "database":
        sanitized_results = observe_validation(
            verify_task_file_changes,
            results=sanitized_results,
            code_change_set=owner_change_set,
            tasks=owner_tasks,
            workspace_root=str(workspace) if workspace else None,
            authorization_checks_as_warning=True,
            authorization_checks_only=True,
            **({"frontend_build_task_plan": state["build_task_plan"]} if owner == "frontend" else {}),
        )
    sanitized_results = [
        _require_api_creation_diff(
            result,
            task,
            owner_change_set,
            batch_tasks=owner_tasks,
            preexisting_targets=before_files,
        )
        if task_kind(task) == API and task.get("change_scope")
        and all(change["operation"] == "add" for change in task["change_scope"]) else result
        for task, result in zip(owner_tasks, sanitized_results, strict=True)
    ]
    sanitized_results = observe_validation(
        _verify_business_results,
        state,
        verification_tasks,
        sanitized_results,
        workspace_root=str(workspace) if workspace else None,
    )
    record_invocation_file_facts(sanitized_results)
    return sanitized_results, owner_change_set


def _require_api_creation_diff(
    result: dict,
    task: dict,
    change_set: dict | None,
    *,
    batch_tasks: list[dict],
    preexisting_targets: set[str] | None = None,
) -> dict:
    """核对新建 API 的候选确实新增了唯一授权文件；若派发前已存在（重试或跨迭代增量），允许修改。"""
    if result["status"] != "completed":
        return result
    targets = task["target_files"]
    outside = unauthorized_batch_paths(change_set, [
        {**candidate, "allowed_paths": candidate["target_files"]}
        if task_kind(candidate) == API else candidate for candidate in batch_tasks
    ])
    if outside:
        return apply_batch_scope_violation([result], outside)[0]
    expected = {_normalize_tool_activity_path(path) for path in targets}
    preexisting = preexisting_targets or set()
    changes_by_path = {
        _normalize_tool_activity_path(item["path"]): item.get("changeType")
        for item in (change_set or {}).get("files", [])
        if item.get("path")
    }
    if all(
        changes_by_path.get(path) in ({"added", "modified"} if path in preexisting else {"added"})
        for path in expected
    ):
        return result
    failed = {
        **result, "status": "failed", "failure_category": "acceptance_verification_failed",
        "failure_reason": "工作区差异未包含正式 API 模块的新增操作。",
        "acceptance_status": {**result.get("acceptance_status", {}), "engineering": "failed"},
    }
    failed["scheduler_decision"] = classify_task_result(failed)
    return failed


def _verify_business_results(
    state: ProjectState,
    owner_tasks: list[dict[str, Any]],
    results: list[dict[str, Any]],
    *,
    workspace_root: str | None,
) -> list[dict[str, Any]]:
    """独立执行业务验收，并在全部检查完成后统一汇总任务状态。"""

    tasks_by_id = {
        str(task.get("id") or ""): task
        for task in owner_tasks
        if task.get("id")
    }
    business_enabled = dag_business_self_check_enabled()
    formal = state.get("project_plan")
    formal = formal if isinstance(formal, dict) else None
    context = state.get("build_context")
    # Controller 的正式 API 设计随 BuildContext 传入，技术规划只保存接口契约。
    if formal and isinstance(context, dict) and "endpoint_designs" in context:
        formal = {**formal, "endpoint_designs": context["endpoint_designs"]}
    dependency_evidence = _completed_dependency_business_evidence(
        state.get("build_results"),
        owner_tasks,
    )
    verified: list[dict[str, Any]] = []
    for result in results:
        task = tasks_by_id.get(str(result.get("task_id") or ""), {})
        # 两端分别核对同一份正式契约，无需等待另一端的任务完成。
        route_checks = required_route_checks(task)
        api_module = "frontend.api_contract" in route_checks
        if not business_enabled and not route_checks:
            verified.append(_skip_business_acceptance(result, task))
            continue
        if result.get("status") not in {"completed", "already_satisfied"}:
            verified.append(result)
            continue
        business = verify_business_acceptance(
            task,
            workspace_root,
            formal_artifacts=formal,
            dependency_evidence=dependency_evidence.get(str(task.get("id") or ""), []),
            routes_only=not business_enabled,
            **({"frontend_build_task_plan": state.get("build_task_plan")} if task.get("frontend_design") else {}),
            **({"frontend_api_service_path": FRONTEND_TEMPLATE_SERVICE.lstrip("/")} if api_module else {}),
        )
        # API 路由必须有明确的通过证据，类型推断和页面 AST 发现继续按告警处理。
        unsuccessful = [item for item in business["business_acceptance_evidence"]
                        if item.get("status") in {"failed", "blocked"}]
        blocking = [item for item in unsuccessful
                    if item.get("verification_source") != "typescript_ast"
                    or (item.get("kind") == "frontend.api_contract"
                        and item.get("facts", {}).get("routes_verified") is not True)]
        business_status = (
            "failed" if any(item["status"] == "failed" for item in blocking)
            else "blocked" if blocking else "warning" if unsuccessful else "passed"
        )
        next_result = {
            **result,
            "business_acceptance_evidence": business["business_acceptance_evidence"],
            "business_acceptance_summary": business["business_acceptance_summary"],
            "acceptance_status": {
                **(
                    result.get("acceptance_status")
                    if isinstance(result.get("acceptance_status"), dict)
                    else {}
                ),
                "business": business_status,
            },
        }
        if business_status == "failed":
            _merge_business_acceptance_failure(next_result, "business_acceptance_failed")
        elif business_status == "blocked":
            _merge_business_acceptance_failure(next_result, "business_acceptance_blocked")
        elif next_result.get("status") in {"completed", "already_satisfied"}:
            next_result["failure_category"] = None
            next_result["failure_reason"] = None
            next_result["scheduler_decision"] = classify_task_result(next_result)
        verified.append(next_result)
    return verified


def _skip_business_acceptance(
    result: dict[str, Any],
    task: dict[str, Any],
) -> dict[str, Any]:
    """关闭业务自检时记录明确的跳过证据，并保留任务执行结果。"""

    checks = [
        check
        for check in task.get("business_acceptance_checks") or []
        if isinstance(check, dict)
    ]
    evidence = [
        {
            "check_id": str(check.get("id") or ""),
            "kind": str(check.get("kind") or ""),
            "status": "skipped",
            "evidence": "DAG 业务自检已通过环境变量关闭，本次自动跳过。",
        }
        for check in checks
    ]
    next_result = {
        **result,
        "business_acceptance_evidence": evidence,
        "business_acceptance_summary": {
            "total": len(evidence),
            "passed": 0,
            "failed": 0,
            "blocked": 0,
            "skipped": len(evidence),
            "duration_ms_total": 0,
            "duration_ms_avg": 0,
            "by_kind": {},
        },
        "acceptance_status": {
            **(
                result.get("acceptance_status")
                if isinstance(result.get("acceptance_status"), dict)
                else {}
            ),
            "business": "skipped",
        },
    }
    if next_result.get("status") in {"completed", "already_satisfied"}:
        next_result["failure_category"] = None
        next_result["failure_reason"] = None
        next_result["scheduler_decision"] = classify_task_result(next_result)
    return next_result


def _completed_dependency_business_evidence(
    build_results: Any,
    tasks: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """按任务依赖隔离已完成业务验收证据，避免并发任务互相消费结果。"""

    latest_by_task: dict[str, dict[str, Any]] = {}
    for result in build_results if isinstance(build_results, list) else []:
        if not isinstance(result, dict) or not result.get("task_id"):
            continue
        latest_by_task[str(result["task_id"])] = result
    evidence_by_task: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        task_id = str(task.get("id") or "")
        dependency_evidence: list[dict[str, Any]] = []
        for dependency_id in task.get("dependencies") or []:
            result = latest_by_task.get(str(dependency_id))
            if not result or result.get("status") not in {"completed", "already_satisfied"}:
                continue
            dependency_evidence.extend(
                item
                for item in result.get("business_acceptance_evidence") or []
                if isinstance(item, dict)
            )
        evidence_by_task[task_id] = dependency_evidence
    return evidence_by_task


def _mark_business_acceptance_failure(result: dict[str, Any], category: str) -> None:
    """把业务检查失败或证据不足转换为可进入 Repair 的调度失败。"""

    summary = result.get("business_acceptance_summary")
    summary_text = (
        f"通过 {summary.get('passed', 0)}，失败 {summary.get('failed', 0)}，"
        f"阻断 {summary.get('blocked', 0)}"
        if isinstance(summary, dict)
        else "结果摘要不可用"
    )
    result["status"] = "failed"
    result["failure_category"] = category
    result["failure_reason"] = f"业务验收未通过（{summary_text}）。"
    for item in result.get("business_acceptance_evidence") or []:
        if item.get("kind") in ROUTE_CHECKS.values() and item.get("status") in {"failed", "blocked"}:
            result["failure_reason"] += str(item.get("evidence") or "")[:1000]
            break
    original_note = str(result.get("agent_note") or "")
    message = f"BUSINESS VERIFICATION FAILED: {result['failure_reason']}"
    result["agent_note"] = f"{original_note}\n\n{message}" if original_note else message
    result["scheduler_decision"] = classify_task_result(result)


def _merge_business_acceptance_failure(result: dict[str, Any], category: str) -> None:
    """合并业务失败与既有工程失败，避免一种验收覆盖另一种验收状态。"""

    existing_failure = (
        str(result.get("failure_reason") or "").strip()
        if result.get("status") == "failed"
        else ""
    )
    _mark_business_acceptance_failure(result, category)
    if existing_failure:
        business_failure = str(result.get("failure_reason") or "").strip()
        result["failure_category"] = "acceptance_verification_failed"
        result["failure_reason"] = "；".join(
            dict.fromkeys(
                value for value in (existing_failure, business_failure) if value
            )
        )
        result["scheduler_decision"] = classify_task_result(result)


def _filter_change_set_for_tasks(
    change_set: dict[str, Any] | None,
    tasks: list[dict[str, Any]],
    *,
    source_tool: str,
    mutation_paths: set[str] | None = None,
) -> dict[str, Any] | None:
    """保留任务授权差异和当前 Agent 实际调用写工具产生的越界差异。"""

    if not isinstance(change_set, dict):
        return None
    owned_paths = {
        normalized
        for path in mutation_paths or set()
        if (normalized := _normalize_tool_activity_path(path))
    }
    files = [
        file_item
        for file_item in change_set.get("files", [])
        if isinstance(file_item, dict)
        and file_item.get("path")
        and (
            _normalize_tool_activity_path(file_item["path"]) in owned_paths
            or any(
                path_matches_task_scope(str(file_item["path"]), task)
                for task in tasks
            )
        )
    ]
    workspace_root = str(change_set.get("workspaceRoot") or "")
    if not files or not workspace_root:
        return None
    return build_code_change_set(
        workspace_root=workspace_root,
        files=files,
        source_tool=source_tool,
    )


def _normalize_tool_activity_path(value: Any) -> str:
    """把工具活动中的虚拟绝对路径转换为工作区相对路径。"""

    normalized = str(value or "").strip().replace("\\", "/")
    return normalized.lstrip("/").lstrip("./")


def _plan_build_repair_with_repair_planner(
    state: ProjectState,
    repair_input: dict[str, Any],
) -> dict[str, Any]:
    """让修复规划 Agent 继承当前工作流的技能集合。"""

    return plan_build_failure_repair_with_repair_planner_agent(
        repair_input=repair_input,
        workspace=workspace_from_state(state),
        selected_skill_names=state.get("selected_skill_names"),
    )


def _apply_scheduler_results(
    state: ProjectState,
    *,
    tasks: list[dict[str, Any]],
    results: list[dict[str, Any]],
    stage: str,
) -> dict[str, Any]:
    updated = apply_agent_results_with_scheduler(
        project_plan=state["project_plan"],
        build_task_plan=replace_build_task_plan_tasks(state["build_task_plan"], tasks),
        tasks=tasks,
        existing_results=state.get("build_results", []),
        new_results=results,
        stage=stage,
    )
    repaired_tasks = close_repaired_parent_tasks(
        tasks=updated["tasks"],
        results=updated.get("build_results", []),
    )
    if repaired_tasks != updated["tasks"]:
        updated["tasks"] = repaired_tasks
        updated["build_task_plan"] = replace_build_task_plan_tasks(
            updated["build_task_plan"],
            repaired_tasks,
        )
        updated["build_summary"] = summarize_build_runtime(
            repaired_tasks,
            updated.get("build_results", []),
        )
    # Build Run 副本保持只读；运行状态回写工作区权威 DAG，供后续范围复用。
    # 写入函数只合并既有任务的运行字段，修复任务等 Run 内增量不会改变规划合同。
    # 先保存本次调用的完整调度状态，再更新 Formal 的运行字段；异常夹在两次
    # 原子写入之间时，恢复仍能从原 Workflow execution 找回已完成结果。
    if state.get("active_run_id") and state.get("active_thread_id"):
        binding = {key: str(state.get(key) or "") for key in (
            "build_run_id", "build_run_plan_path", "build_run_plan_sha256",
        )}
        progress = _build_runtime_progress({**state, **binding, **updated})
        write_build_execution_record(state, _build_execution_record(
            state, binding, progress, progress_source_run_id=str(state["active_run_id"]),
            execution_stage="batch_committed",
        ))
    write_build_task_plan_execution_state(state, updated["build_task_plan"])
    return updated


def _results_for_tasks(
    results: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """只保留当前执行切片内任务对应的构建结果。"""

    task_ids = {str(task.get("id") or "") for task in tasks}
    return [result for result in results if str(result.get("task_id") or "") in task_ids]


def _build_progress_writer() -> ProgressWriter | None:
    """在 LangGraph 节点上下文中获取实时进度写入器，直接单测时返回空。"""

    try:
        return get_stream_writer()
    except (KeyError, RuntimeError):
        return None


def _emit_build_progress(
    progress_writer: ProgressWriter | None,
    *,
    current_state: ProjectState,
    build_execution_scope: dict[str, Any] | None,
    build_events: list[str],
    message: str,
    active_tool_activities: dict[str, dict[str, Any]] | None = None,
    ephemeral: bool = False,
) -> None:
    """向 AG-UI 自定义流发送当前构建切片，供前端实时刷新任务进度。"""

    if progress_writer is None:
        return
    execution_slice = resolve_execution_slice(
        build_task_plan=current_state["build_task_plan"],
        tasks=current_state["tasks"],
        build_execution_scope=build_execution_scope,
    )
    build_summary = summarize_build_runtime(
        execution_slice["tasks"],
        _results_for_tasks(
            current_state.get("build_results", []),
            execution_slice["tasks"],
        ),
        repair_task_plan=current_state.get("repair_task_plan"),
    )
    activities = active_tool_activities or {}
    execution_slice["tasks"] = [
        {
            **task,
            **(
                {"activeToolActivity": activities[str(task.get("id") or "")]}
                if task.get("status") == "running"
                and str(task.get("id") or "") in activities
                else {}
            ),
        }
        for task in execution_slice["tasks"]
    ]
    progress_writer(
        {
            "type": "workflow.build.progress",
            "node_name": "build",
            "phase": "build",
            "status": "running",
            "message": message,
            "ephemeral": ephemeral,
            "state": {
                "phase": "build",
                "status": "running",
                "tasks": current_state["tasks"],
                "build_results": current_state.get("build_results", []),
                "build_summary": build_summary,
                "build_execution_scope": build_execution_scope,
                "build_execution_slice": execution_slice,
                "build_events": list(build_events),
                "timeline": ["build"],
            },
        }
    )


def _repair_scope_confirmation_payload(repair_task_plan: dict[str, Any]) -> dict[str, Any]:
    """把修复范围扩大请求映射为稳定的 AG-UI 人工确认载荷。"""

    plan_id = str(repair_task_plan.get("planId") or "")
    requested_paths = [
        str(path) for path in repair_task_plan.get("requestedPaths", []) if str(path).strip()
    ]
    requested_resources = [
        dict(item)
        for item in repair_task_plan.get("requestedResources", [])
        if isinstance(item, dict)
    ]
    reasons = [
        str(item.get("reason") or "")
        for item in repair_task_plan.get("requires_user_confirmation", [])
        if isinstance(item, dict) and item.get("reason")
    ]
    additions = [item["addition"]["path"] for item in repair_task_plan.get("requires_user_confirmation", [])
                 if isinstance(item, dict) and isinstance(item.get("addition"), dict)]
    page_files = [file for item in repair_task_plan.get("requires_user_confirmation", [])
                  for file in item.get("page_files", [])]
    path_text = "、".join(requested_paths) or "未提供额外路径"
    reason_text = "；".join(reasons) or "修复需要用户批准范围。"
    if additions:
        scope_text = f"请求新增文件：{'、'.join(additions)}"
        other_paths = [path for path in requested_paths if path not in additions]
        if other_paths:
            scope_text += f"。其他修复范围：{'、'.join(other_paths)}"
    else:
        scope_text = f"请求修改：{path_text}"
    if page_files:
        scope_text = "本次页面修复申请" + page_scope_description(page_files)
        other_paths = [path for path in requested_paths if path not in {file["path"] for file in page_files}]
        if other_paths:
            scope_text += "。其他修复范围：" + "、".join(other_paths)
        reason_text = f"{reason_text}。批准后自动继续执行"
    return {
        "mode": "repair_scope_confirmation",
        "status": "requires_user_input",
        "message": f"修复计划{scope_text}。" if additions else "修复计划请求扩大或确认代码修改范围。",
        "planId": plan_id,
        "requestedPaths": requested_paths,
        "requestedResources": requested_resources,
        "reason": f"{scope_text}。{reason_text}" if additions or page_files else reason_text,
        "questions": [
            {
                "id": "repair_scope_confirmation",
                "header": "修复范围",
                "question": f"计划 {plan_id} {scope_text}。原因：{reason_text}。是否批准？",
                "type": "text",
                "placeholder": "回复“批准修复范围”或“拒绝修复范围”。",
            }
        ],
    }


def _latest_build_task_plan_for_build(
    state: ProjectState,
) -> tuple[dict[str, Any], list[str]]:
    """读取工作区最新 DAG 并执行 Build 入口的最小确认门禁。"""

    workspace = workspace_from_state(state)
    path = (
        Path(workspace).expanduser() / WORKSPACE_ARTIFACT_DIR / "plans" / "build-task-plan.json"
        if workspace
        else build_task_plan_json_path(state)
    )
    if not path.is_file():
        return {}, ["工作区中不存在最新 build-task-plan.json，Build 已被阻止。"]
    try:
        build_task_plan = load_build_task_plan_json(path)
    except (OSError, ValueError, TypeError):
        return {}, ["最新 build-task-plan.json 无法读取或不是有效 JSON。"]
    if not isinstance(build_task_plan, dict):
        return {}, ["最新 build-task-plan.json 根结构必须是对象。"]
    errors: list[str] = []
    if build_task_plan.get("schema_version") != "build-dag.v4":
        errors.append("最新 Build DAG schema_version 不是 build-dag.v4。")
    if "route_projection" in build_task_plan:
        errors.append("最新 Build DAG 不得包含已删除的 route_projection 页面正文。")
    if "template_variant" in build_task_plan:
        errors.append("最新 Build DAG 不得包含已删除的 template_variant。")
    if workspace:
        try:
            template_state = load_template_state(workspace)
            assert_template_context_matches(
                template_state,
                build_task_plan.get("template_context"),
            )
        except ValueError as exc:
            errors.append(f"Build DAG TemplateState 绑定失效：{exc}")
    if build_task_plan.get("status") != "ready":
        errors.append(
            f"最新 Build DAG status={build_task_plan.get('status') or 'unknown'}，不能进入 Build。"
        )
    confirmation_status = build_task_plan.get("confirmation_status")
    if confirmation_status != "confirmed":
        errors.append(
            "Build DAG 尚未确认。"
            if confirmation_status == "pending"
            else "Build DAG 缺少有效 confirmation_status。"
        )
    graph = build_task_plan.get("task_graph")
    validation = graph.get("validation") if isinstance(graph, dict) else None
    if not isinstance(validation, dict) or validation.get("is_valid") is not True:
        graph_errors = validation.get("errors") if isinstance(validation, dict) else []
        errors.extend(str(error) for error in graph_errors if str(error).strip())
        if not graph_errors:
            errors.append("Build DAG task_graph.validation 未通过。")
    current_scope = state.get("build_execution_scope")
    current_scope = current_scope if isinstance(current_scope, dict) else {}
    planned_scope = build_task_plan.get("build_execution_scope")
    planned_scope = planned_scope if isinstance(planned_scope, dict) else {}
    if planned_scope and current_scope and planned_scope != current_scope:
        errors.append(
            "Build DAG scope 与当前 Build scope 不一致："
            f"planned={planned_scope} current={current_scope}。"
        )
    return build_task_plan, _dedupe_build_gate_errors(errors)


def _bound_build_task_plan_for_build(
    state: ProjectState,
    *, validate_current_plan: bool = True,
) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """执行时核验当前正式计划；只读展示仅核验本 Run 的绑定及计划副本。"""

    bound_run_id = str(state.get("build_run_id") or "").strip()
    bound_path = str(state.get("build_run_plan_path") or "").strip()
    bound_sha256 = str(state.get("build_run_plan_sha256") or "").strip()
    # 冷进入展示旧 Run 不读取或校验最新计划；实际派发及重试仍使用默认严格校验。
    latest_plan, latest_errors = _latest_build_task_plan_for_build(state) if validate_current_plan else ({}, [])
    if bound_run_id or bound_path or bound_sha256:
        if not (bound_run_id and bound_path and bound_sha256):
            return {}, {}, ["当前 Build Run 的任务计划绑定不完整。"]
        try:
            expected_snapshot_path = build_run_task_plan_json_path(state, bound_run_id)
        except ValueError as exc:
            return {}, {}, [str(exc)]
        if Path(bound_path).expanduser().resolve() != expected_snapshot_path.resolve():
            return {}, {}, ["Build Run 的任务计划副本路径与运行标识不一致。"]
        if latest_errors:
            return {}, {}, ["当前规划任务计划已失效，不能继续已绑定 Build Run。", *latest_errors]
        try:
            snapshot = load_build_task_plan_json(expected_snapshot_path)
        except (OSError, ValueError, TypeError):
            return {}, {}, ["Build Run 的只读任务计划副本无法读取。"]
        if not isinstance(snapshot, dict) or build_task_plan_sha256(snapshot) != bound_sha256:
            return {}, {}, ["Build Run 的只读任务计划副本摘要不匹配。"]
        from app.services.build_plan_content import same_build_plan
        if validate_current_plan and not same_build_plan(snapshot, latest_plan):
            return {}, {}, ["已绑定 Build Run 的任务计划已变化；请以新的已确认计划重新启动 Build。"]
        return snapshot, {
            "build_run_id": bound_run_id,
            "build_run_plan_path": str(expected_snapshot_path),
            "build_run_plan_sha256": bound_sha256,
        }, []

    if not validate_current_plan:
        return {}, {}, ["当前 Build Run 的任务计划绑定不完整。"]
    if latest_errors:
        return latest_plan, {}, latest_errors
    build_run_id = f"build-{uuid4().hex}"
    try:
        snapshot_path = write_build_run_task_plan_json(
            state,
            build_run_id=build_run_id,
            build_task_plan=latest_plan,
        )
    except (OSError, ValueError, TypeError) as exc:
        return latest_plan, {}, [f"无法创建 Build Run 的只读任务计划副本：{exc}"]
    return latest_plan, {
        "build_run_id": build_run_id,
        "build_run_plan_path": snapshot_path,
        "build_run_plan_sha256": build_task_plan_sha256(latest_plan),
    }, []


def _build_run_plan_drift_errors(state: ProjectState) -> list[str]:
    """在每次叶子任务派发前确认规划权威文件仍等于当前 Build Run 绑定。"""

    bound_sha256 = str(state.get("build_run_plan_sha256") or "").strip()
    if not bound_sha256:
        return ["当前 Build Run 缺少任务计划摘要绑定。"]
    latest_plan, latest_errors = _latest_build_task_plan_for_build(state)
    if latest_errors:
        return ["当前规划任务计划已失效，不能继续已绑定 Build Run。", *latest_errors]
    if build_task_plan_sha256(latest_plan) != bound_sha256:
        from app.services.build_plan_content import same_build_plan
        path = build_run_task_plan_json_path(state, str(state.get("build_run_id") or ""))
        try:
            bound = load_build_task_plan_json(path)
            if build_task_plan_sha256(bound) != bound_sha256 or not same_build_plan(bound, latest_plan):
                return ["已绑定 Build Run 的任务计划已变化；请以新的已确认计划重新启动 Build。"]
        except (OSError, ValueError, TypeError):
            return ["Build Run 的只读任务计划副本无法读取。"]
    return []


def _build_run_plan_drift_result(
    current_state: ProjectState,
    *,
    errors: list[str],
    build_events: list[str],
    build_execution_scope: dict[str, Any] | None,
) -> dict[str, Any]:
    """保留已执行结果并终止发生计划漂移的当前 Build Run。"""

    tasks = list(current_state.get("tasks") or [])
    return {
        "phase": "build",
        "status": "failed",
        "build_task_plan": current_state.get("build_task_plan", {}),
        "build_task_plan_path": current_state.get("build_run_plan_path"),
        "tasks": tasks,
        "build_results": list(current_state.get("build_results") or []),
        "build_summary": {
            "status": "failed",
            "total": len(tasks),
            "completed": sum(1 for task in tasks if task.get("status") == "completed"),
            "failed": sum(1 for task in tasks if task.get("status") == "failed"),
            "pending": sum(1 for task in tasks if task.get("status") == "pending"),
            "gate_errors": errors,
        },
        "build_execution_scope": build_execution_scope or {},
        "error": "；".join(errors),
        "clarification": {
            "mode": "build_task_plan_generation_error",
            "status": "failed",
            "message": "已绑定 Build Run 的任务计划发生变化，必须重新确认后启动新 Build。",
            "errors": errors,
        },
        "build_events": [*build_events, "scheduler:build_run_plan_changed"],
        "platform_projection_evidence": current_state.get(
            "platform_projection_evidence", {}
        ),
        "build_run_id": current_state.get("build_run_id"),
        "build_run_plan_path": current_state.get("build_run_plan_path"),
        "build_run_plan_sha256": current_state.get("build_run_plan_sha256"),
        "timeline": ["build"],
    }


def _build_gate_result(
    state: ProjectState,
    build_task_plan: dict[str, Any],
    errors: list[str],
) -> dict[str, Any]:
    """把待确认或平台门禁失败映射为 Build 节点可投影的结构。"""

    confirmation_status = build_task_plan.get("confirmation_status")
    pending = confirmation_status == "pending" and all(
        error == "Build DAG 尚未确认。" for error in errors
    )
    if pending:
        build_execution_scope = (
            build_task_plan.get("build_execution_scope")
            or state.get("build_execution_scope")
            or {}
        )
        # 直接恢复到 Build 时也必须重建同一份只读确认投影，禁止回退到完整累计计划。
        read_model = build_task_confirmation_read_model(
            build_task_plan,
            build_execution_scope,
            project_plan=state.get("project_plan"),
            build_context=state.get("build_context"),
        )
        projection_errors = list(read_model.get("classificationErrors") or [])
        projection_errors.extend(errors)
        action_values = ["confirm", "abandon", "regenerate"]
        if read_model.get("classificationBlocked"):
            action_values = ["regenerate", "abandon"]
        clarification = {
            "mode": "build_task_plan_confirmation",
            "status": "requires_user_input",
            "message": "Build DAG 已生成，请先确认最新任务规划。",
            "actionValues": action_values,
            "errors": projection_errors,
            "buildExecutionScope": build_execution_scope,
            "taskPlan": {
                "version": build_task_plan.get("version"),
                "schemaVersion": build_task_plan.get("schema_version"),
                "status": build_task_plan.get("status"),
                "confirmationStatus": confirmation_status,
                "summary": build_task_plan.get("summary") or {},
                "reviewTasks": read_model["reviewTasks"],
                "retainedTaskSummary": read_model["retainedTaskSummary"],
            },
            "targetReview": read_model["targetReview"],
        }
        workflow_status = "requires_user_input"
        summary_status = "requires_confirmation"
    else:
        clarification = {
            "mode": "build_task_plan_generation_error",
            "status": "failed",
            "message": "最新 Build DAG 未通过平台执行门禁，请查看错误；明确归因到单任务的问题可在任务卡中修复。",
            "errors": errors,
        }
        workflow_status = "failed"
        summary_status = "failed"
    tasks = tasks_from_build_task_plan(build_task_plan)
    # 已确认计划的明确任务校验错误可走单任务修复，仍不允许手写修改整个 DAG。
    repair_slice = resolve_execution_slice(build_task_plan=build_task_plan, tasks=tasks,
        build_execution_scope=state.get("build_execution_scope") or build_task_plan.get("build_execution_scope")) if tasks else {}
    for task in repair_slice.get("tasks", []):
        task["taskRepairEligible"] = bool(not pending and confirmation_status == "confirmed"
            and task.get("owner") in {"backend", "frontend"}
            and any(str(task["id"]) in str(error) for error in errors))
    if repair_slice:
        repair_slice["summary"]["status"] = summary_status
    return {
        "phase": "build",
        "status": workflow_status,
        "build_task_plan": build_task_plan,
        "tasks": tasks,
        "build_results": list(state.get("build_results", [])),
        "build_execution_slice": repair_slice,
        "build_summary": {
            "status": summary_status,
            "total": len(tasks),
            "completed": 0,
            "failed": 0,
            "pending": len(tasks),
            "gate_errors": errors,
        },
        "build_execution_scope": state.get("build_execution_scope") or build_task_plan.get("build_execution_scope"),
        "error": "；".join(errors),
        "clarification": clarification,
        "build_events": ["scheduler:build_gate_blocked"],
        "timeline": ["build"],
    }


def _dedupe_build_gate_errors(errors: list[str]) -> list[str]:
    """按顺序去重 Build 门禁错误，保持任务或字段定位信息完整。"""

    result: list[str] = []
    for error in errors:
        text = str(error or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _finalize_build(
    *,
    state: ProjectState,
    confirmed_build_task_plan: dict[str, Any],
    build_run_binding: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, list[str], str | None]:
    """收尾时保持路由和安全边界强校验，将权限共享投影与 EDD 问题留作告警。"""

    workspace = workspace_from_state(state)
    product_plan = state.get("product_plan")
    project_plan = state.get("project_plan")
    if not workspace or not isinstance(product_plan, dict) or not isinstance(project_plan, dict):
        logger.warning(
            "build_finalization_blocked run_id=%s workspace=%s product_plan=%s project_plan=%s",
            build_run_binding.get("build_run_id"),
            bool(workspace),
            isinstance(product_plan, dict),
            isinstance(project_plan, dict),
        )
        return {}, {}, None, [], "Post-DAG Finalization 缺少冻结的 workspace、ProductPlan 或 TechnicalPlan。"
    route_impact = build_scope_has_route_impact(
        confirmed_build_task_plan.get("build_execution_scope")
    )
    logger.info(
        "build_finalization_started run_id=%s page_count=%s route_impact=%s",
        build_run_binding.get("build_run_id"),
        len(product_plan.get("pages") or []),
        route_impact,
    )
    route_evidence: dict[str, Any] = {}
    route_change_set: dict[str, Any] | None = None
    finalization_events: list[str] = []
    if route_impact:
        try:
            route_input = build_route_projector_input(
                product_plan, project_plan.get("authorization_manifest")
            )
            logger.info(
                "build_finalization_route_projection_started run_id=%s requested_page_count=%s",
                build_run_binding.get("build_run_id"),
                len(route_input["pages"]),
            )
            captured = capture_workspace_changes(
                workspace=workspace,
                source_tool="template.route_projection",
                action=lambda: apply_template_route_projection(
                    workspace, route_input, run_id=str(build_run_binding.get("build_run_id") or "")
                ),
            )
            route_change_set = captured.code_change_set
            route_result = captured.value
            route_evidence = {
                **route_result,
                "changedFiles": [
                    str(item.get("path"))
                    for item in (route_change_set or {}).get("files", [])
                    if isinstance(item, dict) and item.get("path")
                ],
            }
            finalization_events.append("scheduler:route_projection_applied")
            logger.info(
                "build_finalization_route_projection_completed run_id=%s applied=%s skipped=%s changed_files=%s",
                build_run_binding.get("build_run_id"),
                len(route_result["appliedPageIds"]),
                len(route_result["skippedPageIds"]),
                len(route_evidence["changedFiles"]),
            )
        except (TemplateRouteProjectorError, OSError, ValueError) as exc:
            logger.warning(
                "build_finalization_route_projection_failed run_id=%s error=%s",
                build_run_binding.get("build_run_id"),
                exc,
            )
            return {}, {}, None, [], f"Route Projection Finalization 失败：{exc}"
    else:
        finalization_events.append("scheduler:route_projection_skipped_no_route_impact")
        logger.info(
            "build_finalization_route_projection_skipped run_id=%s scope=%s",
            build_run_binding.get("build_run_id"),
            confirmed_build_task_plan.get("build_execution_scope"),
        )
    try:
        logger.info(
            "build_finalization_authorization_projection_started run_id=%s",
            build_run_binding.get("build_run_id"),
        )
        platform_evidence = apply_platform_projections(
            workspace,
            confirmed_build_task_plan,
            build_run_id=build_run_binding.get("build_run_id"),
            plan_sha256=build_run_binding.get("build_run_plan_sha256"),
        )
        finalization_events.append("scheduler:platform_projection_applied")
        logger.info(
            "build_finalization_authorization_projection_completed run_id=%s changed_files=%s",
            build_run_binding.get("build_run_id"),
            len(platform_evidence.get("files") or []),
        )
    except PlatformProjectionBoundaryError as exc:
        logger.warning(
            "build_finalization_projection_boundary_failed run_id=%s error=%s",
            build_run_binding.get("build_run_id"),
            exc,
        )
        return route_evidence, {}, route_change_set, finalization_events, f"Authorization Platform Projection 失败：{exc}"
    except PlatformProjectionError as exc:
        detail = LogRedactor().redact(str(exc))
        logger.warning(
            "build_finalization_authorization_projection_warning run_id=%s category=%s detail=%s",
            build_run_binding.get("build_run_id"),
            type(exc.__cause__ or exc).__name__,
            " ".join(detail.splitlines()),
        )
        platform_evidence = {
            "status": "warning",
            "warnings": [f"权限共享投影结果未获确认，部分文件可能已写入。{detail}"],
            "files": [],
        }
        finalization_events.append("scheduler:authorization_projection_warning")
    logger.info(
        "build_finalization_edd_started run_id=%s",
        build_run_binding.get("build_run_id"),
    )
    edd_errors = verify_authorization_edd(workspace, confirmed_build_task_plan)
    if edd_errors:
        logger.warning(
            "build_finalization_edd_failed run_id=%s error_count=%s",
            build_run_binding.get("build_run_id"),
            len(edd_errors),
        )
        redactor = LogRedactor()
        platform_evidence["warnings"] = [
            *platform_evidence.get("warnings", []),
            *(f"Authorization EDD：{redactor.redact(error)}" for error in edd_errors),
        ]
        finalization_events.append("scheduler:authorization_edd_warning")
    else:
        finalization_events.append("scheduler:authorization_edd_passed")
    logger.info(
        "build_finalization_completed run_id=%s",
        build_run_binding.get("build_run_id"),
    )
    return route_evidence, platform_evidence, route_change_set, finalization_events, None


def _restore_build_runtime(
    state: ProjectState, source_run_id: str, source: dict[str, Any], *, retry_failed_tasks: bool,
    validate_current_plan: bool = True,
) -> ProjectState:
    """核对来源 Run 的正式计划身份后，按恢复原因还原 Build 运行态。"""

    if str(source.get("active_run_id") or "") != source_run_id:
        raise RecoveryExecutionError("BUILD_RETRY_SOURCE_DRIFT", "Build 失败来源的 Run 身份不一致。")
    if source.get("build_execution_scope") != state.get("build_execution_scope"):
        raise RecoveryExecutionError("BUILD_RETRY_SCOPE_DRIFT", "Build 恢复范围已偏离原失败执行。")
    binding_keys = ("build_run_id", "build_run_plan_path", "build_run_plan_sha256")
    source_binding = tuple(str(source.get(key) or "") for key in binding_keys)
    if source_binding[0]:
        source_binding = (source_binding[0], str(build_run_task_plan_json_path(state, source_binding[0])), source_binding[2])
    entry_binding = tuple(str(state.get(key) or "") for key in binding_keys)
    if source.get("build_results") and not all(source_binding):
        raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "Build 失败结果缺少原 Run 的完整计划绑定。")
    if any(source_binding) and (not all(source_binding) or (any(entry_binding) and entry_binding != source_binding)):
        raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "Build Run 绑定与节点入口不一致。")
    plan_state = {**state, **dict(zip(binding_keys, source_binding))}
    plan, _, errors = _bound_build_task_plan_for_build(plan_state, validate_current_plan=validate_current_plan)
    if errors:
        raise RecoveryExecutionError("BUILD_RETRY_PLAN_DRIFT", "；".join(errors))
    formal_tasks = tasks_from_build_task_plan(plan)
    source_tasks = source.get("tasks")
    if not isinstance(source.get("build_results", []), list):
        raise RecoveryExecutionError("BUILD_RETRY_RESULT_DRIFT", "Build 失败结果格式无效。")
    if not isinstance(source_tasks, list):
        if source.get("build_results"):
            raise RecoveryExecutionError("BUILD_RETRY_TASK_DRIFT", "Build 失败结果缺少任务运行状态。")
        return state
    formal_by_id = {str(task["id"]): task for task in formal_tasks}
    source_by_id = {str(task.get("id")): task for task in source_tasks if isinstance(task, dict) and task.get("id")}
    if len(source_by_id) != len(source_tasks) or not set(formal_by_id) <= set(source_by_id):
        raise RecoveryExecutionError("BUILD_RETRY_TASK_DRIFT", "Build 失败任务身份与正式计划不一致。")
    runtime_keys = _TASK_RUNTIME_FIELDS | {
        "retry_count", "completed_by_repair", "repair_closed_at",
        "approved_database_change_plan",
    }
    def immutable(task: dict[str, Any]) -> dict[str, Any]:
        """剔除调度器运行字段，只比较已批准的任务合同。"""

        return {key: value for key, value in task.items() if key not in runtime_keys}

    for task_id, formal in formal_by_id.items():
        actual = source_by_id[task_id]
        actual_contract, formal_contract = immutable(actual), immutable(formal)
        if actual_contract != formal_contract:
            # 仅公开字段名，便于区分真实合同变更与运行字段误归类，不输出合同正文。
            changed_fields = sorted(
                key for key in actual_contract.keys() | formal_contract.keys()
                if key not in actual_contract or key not in formal_contract
                or actual_contract[key] != formal_contract[key]
            )
            raise RecoveryExecutionError("BUILD_RETRY_TASK_DRIFT",
                f"Build 任务 {task_id} 的正式合同已变化（字段：{'、'.join(changed_fields)}）。")
    repair_plan = source.get("repair_task_plan")
    repair_ids = {
        str(task.get("id")) for task in (repair_plan.get("tasks") or [])
        if isinstance(task, dict) and task.get("id")
    } if isinstance(repair_plan, dict) and repair_plan.get("source") in {"build_scheduler", "integration_test"} else set()
    if set(source_by_id) - set(formal_by_id) - repair_ids:
        raise RecoveryExecutionError("BUILD_RETRY_TASK_DRIFT", "Build 来源包含未授权的修复任务。")
    repair_by_id = {
        str(task["id"]): task for task in (repair_plan.get("tasks") or [])
        if isinstance(task, dict) and task.get("id")
    } if repair_ids else {}
    for task_id in set(source_by_id) - set(formal_by_id):
        if immutable(source_by_id[task_id]) != immutable(repair_by_id[task_id]):
            raise RecoveryExecutionError("BUILD_RETRY_TASK_DRIFT", f"Build 修复任务 {task_id} 的合同已变化。")
    # source 中的 scheduler、failure_detail 和修复深度属于运行态；正式计划仍由上方绑定校验。
    restored_tasks = deepcopy(source_tasks)
    latest_results = {
        str(result.get("task_id")): result for result in source.get("build_results", [])
        if isinstance(result, dict) and result.get("task_id")
    }
    for task in restored_tasks:
        # 逐任务提交可同时记录其他在途任务，恢复后重新领取未提交结果的任务。
        if task.get("status") == "running":
            task["status"] = "pending"
        result = latest_results.get(str(task["id"]))
        if task.get("status") == "pending" and isinstance(result, dict) and not task.get("retry_count"):
            if result.get("status") in {"completed", "already_satisfied", "failed"}:
                task["status"] = result["status"]
    restored = {**state, **dict(zip(binding_keys, source_binding)), "tasks": restored_tasks,
                "retry_failed_tasks": retry_failed_tasks, "request": str(state.get("request") or "")}
    for key in ("build_results", "build_summary", "repair_task_plan", "repair_task_plan_path", "repair_tasks", "database_change_plan", "database_approval_requests", "build_task_repair_id"):
        if key in source:
            restored[key] = deepcopy(source[key])
    return restored


def _build_execution_record(
    state: ProjectState, binding: dict[str, str], progress: dict[str, Any] | None = None,
    *, progress_source_run_id: str | None = None, execution_stage: str = "bound",
) -> dict[str, Any]:
    """将 Workflow 调用、正式计划和范围固定在同一 Build Run 记录。"""

    return {
        "execution_run_id": str(state.get("active_run_id") or ""),
        "thread_id": str(state.get("active_thread_id") or ""),
        "build_execution_scope": deepcopy(state.get("build_execution_scope")),
        **binding,
        "progress": progress,
        "progress_source_run_id": progress_source_run_id if progress is not None else None,
        "execution_stage": execution_stage,
    }


def _build_runtime_progress(state: ProjectState) -> dict[str, Any]:
    """把已提交的 Build 任务状态与原结果保存在同一内部恢复快照。"""

    return {
        **{key: str(state.get(key) or "") for key in (
            "build_run_id", "build_run_plan_path", "build_run_plan_sha256",
        )},
        "active_run_id": str(state.get("active_run_id") or ""),
        "build_execution_scope": deepcopy(state.get("build_execution_scope")),
        "tasks": deepcopy(state.get("tasks", [])),
        "build_results": deepcopy(state.get("build_results", [])),
        "build_summary": deepcopy(state.get("build_summary", {})),
        "repair_task_plan": deepcopy(state.get("repair_task_plan", {})),
        "repair_task_plan_path": state.get("repair_task_plan_path"),
        "repair_tasks": deepcopy(state.get("repair_tasks", [])),
        "database_change_plan": deepcopy(state.get("database_change_plan", {})),
        "database_approval_requests": deepcopy(state.get("database_approval_requests", [])),
        "build_task_repair_id": str(state.get("build_task_repair_id") or ""),
    }


def _source_build_record(state: ProjectState, recovery: Any) -> tuple[dict[str, Any], str] | None:
    """仅沿已验证的 RecoveryAttempt 父链寻找同一 Build 调用的最近进度。"""

    entry = recovery.entry_state
    lineage = recovery.source_lineage_run_ids or (recovery.source_run_id,)
    if lineage[0] != recovery.source_run_id or len(set(lineage)) != len(lineage):
        raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "Build 恢复父链身份无效。")
    expected_binding: dict[str, str] | None = None
    progress_record: tuple[dict[str, Any], str] | None = None
    for run_id in lineage:
        try:
            record = load_build_execution_record(state, run_id)
        except (OSError, ValueError, TypeError) as exc:
            raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "原 Build Run 绑定记录不可读取。") from exc
        if record is None:
            continue
        if (record.get("execution_run_id") != run_id
                or record.get("thread_id") != recovery.thread_id
                or record.get("build_execution_scope") != entry.get("build_execution_scope")):
            raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "原 Build Run 绑定记录与可信来源不一致。")
        binding = {key: str(record.get(key) or "") for key in (
            "build_run_id", "build_run_plan_path", "build_run_plan_sha256",
        )}
        if not all(binding.values()) or (expected_binding is not None and binding != expected_binding):
            raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "恢复父链的 Build Run 绑定不一致。")
        expected_binding = binding
        entry_binding = {key: str(entry.get(key) or "") for key in binding}
        if any(entry_binding.values()) and entry_binding != binding:
            raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "原 Build Run 绑定与节点入口不一致。")
        _, _, errors = _bound_build_task_plan_for_build({**state, **binding})
        if errors:
            raise RecoveryExecutionError("BUILD_RETRY_PLAN_DRIFT", "；".join(errors))
        progress = record.get("progress")
        stage = record.get("execution_stage")
        if stage not in {"bound", "inherited", "prepared", "batch_committed"}:
            raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "Build 内部执行阶段无效。")
        if (stage == "bound" and progress is not None) or (stage != "bound" and progress is None):
            raise RecoveryExecutionError("BUILD_RETRY_RESULT_DRIFT", "Build 内部执行阶段与进度不一致。")
        if progress is not None:
            if not isinstance(progress, dict):
                raise RecoveryExecutionError("BUILD_RETRY_RESULT_DRIFT", "原 Build Run 进度格式无效。")
            owner = str(record.get("progress_source_run_id") or run_id)
            if owner not in lineage or any(progress.get(key) != value for key, value in binding.items()):
                raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "继承的 Build 进度来源或绑定不一致。")
            if str(progress.get("active_run_id") or "") != owner:
                raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "继承的 Build 进度执行身份不一致。")
            if stage in {"prepared", "batch_committed"} and owner != run_id:
                raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "已提交执行阶段必须拥有当前调用进度。")
            if progress_record is None:
                progress_record = (record, owner)
        if progress_record is not None and run_id == progress_record[1]:
            break
    if progress_record is not None and progress_record[1] != run_id:
        raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "继承的 Build 进度来源记录不存在。")
    return progress_record or (({**expected_binding, "progress": None}, recovery.source_run_id) if expected_binding else None)


@observe_build
def run_build_scheduler(
    state: ProjectState,
    *,
    progress_writer: ProgressWriter | None = None,
) -> dict[str, Any]:
    """为当前 Build 登记唯一调度器，单任务重试始终交由该线程提交。"""
    with register_build_scheduler(state):
        retry_advice = current_build_task_retry_advice()
        # 只有本次单任务派发可见；自动修复规划、后续步骤与其他任务不继承建议。
        with bind_build_task_retry_advice(None):
            result = _run_build_scheduler(state, progress_writer=progress_writer, retry_advice=retry_advice)
        # 任务级重试来源只供本次 Build 恢复进度，不能让下游阶段据此重新扫描工作区。
        if state.get("build_retry_task_ids") or state.get("build_task_repair_id"):
            result["retry_source_run_id"] = ""
        return {**result, "build_retry_task_ids": [], "build_task_repair_id": ""}


def _run_build_scheduler(
    state: ProjectState,
    *,
    progress_writer: ProgressWriter | None = None,
    retry_advice: BuildTaskRetryAdvice | None = None,
) -> dict[str, Any]:
    """按 build_execution_scope 裁剪任务图，并持续调度到当前切片完成或阻塞。"""

    recovery = current_node_recovery_context()
    source_record = None
    inherited_progress = None
    progress_source_run_id = None
    disk_retry_source = str(state.get("retry_source_run_id") or "")
    selected_retries = set(state.get("build_retry_task_ids") or [])
    if retry_advice and selected_retries != {retry_advice.task_id}:
        retry_advice = None
    repaired_task = bool(state.get("build_task_repair_id"))
    # 中断和显式从 Build 开始走整轮重启；FAILED 走既有局部失败重试。
    restarting = ((recovery is not None and recovery.reentry_reason is WorkflowReentryReason.INTERRUPTED_CONTINUE)
                  or (recovery is None and not disk_retry_source and state.get("resume_from") == "build"))
    scan_fields: dict[str, Any] = {}
    if restarting:
        state, scan_fields = restart_build_state(state)
    elif disk_retry_source:
        # 进度只从业务执行文件读取；损坏或过期的优化记录不能占住主流程。
        try:
            record = load_build_execution_record(state, disk_retry_source)
            progress = record.get("progress") if record else None
            if (selected_retries or repaired_task) and not progress:
                raise ValueError("任务重试的原 Build 进度已不存在。")
            if progress:
                state = _restore_build_runtime(state, disk_retry_source, progress,
                    retry_failed_tasks=bool(selected_retries) or not repaired_task)
                inherited_progress = progress
                progress_source_run_id = disk_retry_source
        except (OSError, ValueError, RecoveryExecutionError):
            if selected_retries or repaired_task:
                raise
            state, scan_fields = restart_build_state(state)
        # 原任务重试沿用已有上下文；文件入口的新 Run 没有原 Graph 的目录资料，
        # 必须先扫描当前工作区，不能只恢复任务进度就把空快照交给后端 Agent。
        if (not selected_retries and not repaired_task) or (
            selected_retries and not (state.get("workspace_snapshot") or state.get("workspace_snapshot_path"))
        ):
            state, scan_fields = refresh_build_workspace(state)
    elif recovery is not None:
        if recovery.entry_state.get("build_execution_scope") != state.get("build_execution_scope"):
            raise RecoveryExecutionError("BUILD_RETRY_SCOPE_DRIFT", "Build 恢复范围已偏离原节点入口。")
        source_match = _source_build_record(state, recovery)
        source_record = source_match[0] if source_match is not None else None
        progress_source_run_id = source_match[1] if source_match is not None else None
        retry_failed_tasks = recovery.reentry_reason in {
            WorkflowReentryReason.BUSINESS_RETRY, WorkflowReentryReason.FAILURE_RETRY,
        }
        if recovery.internal_progress is not None:
            if source_record is not None and any(
                recovery.internal_progress.get(key) != source_record.get(key)
                for key in ("build_run_id", "build_run_plan_path", "build_run_plan_sha256")
            ):
                raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "checkpoint 进度与原 Build Run 绑定不一致。")
            inherited_progress = recovery.internal_progress
            progress_source_run_id = recovery.source_run_id
            state = _restore_build_runtime(state, progress_source_run_id, inherited_progress,
                                           retry_failed_tasks=retry_failed_tasks)
        elif source_record is not None:
            source_progress = source_record.get("progress")
            state = {**state, **{key: source_record[key] for key in (
                "build_run_id", "build_run_plan_path", "build_run_plan_sha256",
            )}}
            if source_progress is not None:
                inherited_progress = source_progress
                state = _restore_build_runtime(state, progress_source_run_id, source_progress,
                                               retry_failed_tasks=retry_failed_tasks)

    if not restarting and not selected_retries and not repaired_task and (recovery is not None or state.get("retry_failed_tasks")):
        state, scan_fields = refresh_build_workspace(state)

    build_task_plan, build_run_binding, gate_errors = _bound_build_task_plan_for_build(state)
    if gate_errors:
        return _build_gate_result(state, build_task_plan, gate_errors)
    bind_build_run(build_run_binding, build_task_plan)
    # 绑定先于任何任务派发落盘；恢复时沿用原 Run，避免入口旧 pending 覆盖完成事实。
    if state.get("active_run_id") and state.get("active_thread_id"):
        existing = load_build_execution_record(state, str(state["active_run_id"]))
        if existing is not None and any(existing.get(key) != build_run_binding.get(key) for key in build_run_binding):
            raise RecoveryExecutionError("BUILD_RETRY_BINDING_DRIFT", "当前 Workflow 调用已有不同 Build Run 绑定。")
        if existing is None:
            write_build_execution_record(state, _build_execution_record(
                state, build_run_binding, inherited_progress,
                progress_source_run_id=progress_source_run_id,
                execution_stage="inherited" if inherited_progress is not None else "bound",
            ))
    # 后续调度会把任务运行态写回派生计划；平台投影必须始终读取不可变的确认快照。
    confirmed_build_task_plan = deepcopy(build_task_plan)
    # 当前契约直接使用最新计划，不对历史 DAG 做运行时迁移或字段回填。
    canonical_tasks = (fresh_build_tasks(tasks_from_build_task_plan(build_task_plan))
                       if restarting else list(state.get("tasks") or tasks_from_build_task_plan(build_task_plan)))
    candidate_repair_plan = state.get("repair_task_plan")
    if isinstance(candidate_repair_plan, dict) and candidate_repair_plan.get("source") == "integration_test":
        # 清除旧运行中误追加进 Build DAG 的测试修复节点，保证失败后重试可恢复。
        integration_task_ids = {
            str(task.get("id"))
            for task in candidate_repair_plan.get("tasks", [])
            if isinstance(task, dict) and task.get("id")
        }
        canonical_tasks = [
            task for task in canonical_tasks if str(task.get("id")) not in integration_task_ids
        ]
    build_task_plan = replace_build_task_plan_tasks(build_task_plan, canonical_tasks)
    state = {
        **state,
        **build_run_binding,
        "build_task_plan_path": build_run_binding.get("build_run_plan_path"),
        "platform_projection_evidence": state.get("platform_projection_evidence", {}),
        "build_results": hydrate_missing_failed_results(
            canonical_tasks,
            list(state.get("build_results", [])),
        ),
    }
    # 测试阶段也使用 repair_task_plan；Build 只能恢复自身调度器生成的计划。
    incoming_repair_task_plan = (
        candidate_repair_plan
        if isinstance(candidate_repair_plan, dict)
        and candidate_repair_plan.get("source") == "build_scheduler"
        else {}
    )
    request = str(state.get("request") or "")
    database_paused_tasks = [
        task
        for task in canonical_tasks
        if isinstance(task, dict)
        and task.get("status") == "pending"
        and isinstance(task.get("scheduler"), dict)
        and task.get("scheduler", {}).get("paused_for") == "database_approval"
    ]
    database_approval_rejected = bool(database_paused_tasks) and any(
        signal in extract_confirmation_answer(request).replace(" ", "")
        for signal in ("拒绝", "不同意", "不批准")
    )
    if database_approval_rejected:
        return _database_approval_rejected_result(
            state=state,
            tasks=canonical_tasks,
            paused_tasks=database_paused_tasks,
            build_task_plan=build_task_plan,
        )
    retry_requested = bool(state.get("retry_failed_tasks")) or bool(selected_retries)
    scope_confirmation_pending = (
        isinstance(incoming_repair_task_plan, dict)
        and incoming_repair_task_plan.get("decision") == "requires_user_confirmation"
    )
    scope_confirmation_rejected = scope_confirmation_pending and any(
        signal in extract_confirmation_answer(request).replace(" ", "")
        for signal in ("拒绝", "不同意", "不批准")
    )
    has_requested_add = any(isinstance(item, dict) and (item.get("addition") or item.get("page_files"))
                            for item in incoming_repair_task_plan.get("requires_user_confirmation", []))
    approved_scope = scope_confirmation_pending and (
        extract_confirmation_answer(request).replace(" ", "").strip() == "批准修复范围"
        if has_requested_add else user_confirmed_text(
            request,
            positive_signals=("批准", "同意", "确认"),
            negative_signals=("拒绝", "不同意", "不批准"),
        )
    )
    if approved_scope:
        incoming_repair_task_plan = approve_repair_scope_confirmation(
            incoming_repair_task_plan, workspace=workspace_root(state), current_tasks=canonical_tasks,
        )
        scope_confirmation_rejected = scope_confirmation_pending = incoming_repair_task_plan["decision"] != "repair"
        retry_requested = False
        state = {**state, "repair_task_plan": incoming_repair_task_plan,
                 "repair_task_plan_path": write_repair_task_plan_json(state, incoming_repair_task_plan)}
    if scope_confirmation_pending:
        tasks = tasks_from_build_task_plan(build_task_plan)
        execution_slice = resolve_execution_slice(
            build_task_plan=build_task_plan,
            tasks=tasks,
            build_execution_scope=state.get("build_execution_scope"),
        )
        build_summary = {
            **summarize_build_runtime(
                execution_slice["tasks"],
                _results_for_tasks(
                    state.get("build_results", []), execution_slice["tasks"]
                ),
            ),
            "status": "failed" if scope_confirmation_rejected else "requires_confirmation",
        }
        return {
            "phase": "build",
            "status": "failed" if scope_confirmation_rejected else "requires_user_input",
            "tasks": tasks,
            "build_task_plan": build_task_plan,
            "build_results": list(state.get("build_results", [])),
            "build_summary": build_summary,
            "build_execution_scope": state.get("build_execution_scope"),
            "build_execution_slice": execution_slice,
            "repair_task_plan": (
                {**incoming_repair_task_plan, "decision": "terminal_failure", "status": "terminal_failure"}
                if scope_confirmation_rejected
                else incoming_repair_task_plan
            ),
            "repair_tasks": [],
            **({"error": incoming_repair_task_plan.get("reason")} if approved_scope else {}),
            "clarification": (
                {}
                if scope_confirmation_rejected
                else _repair_scope_confirmation_payload(incoming_repair_task_plan)
            ),
            "build_events": [
                "scheduler:repair_scope_rejected"
                if scope_confirmation_rejected
                else "scheduler:repair_requires_confirmation"
            ],
            "timeline": ["build"],
        }
    retry_task_ids: set[str] = set()
    recovery_mode = ""
    recovery_task_ids: set[str] = set()
    if retry_requested:
        # 先在未追加修复任务的原始 DAG 上寻找瞬时失败；只有没有瞬时候选时，
        # 才把已有的 ready RepairPlanner 计划作为本次恢复入口，避免重跑旧修复任务。
        tasks = tasks_from_build_task_plan(build_task_plan)
        retry_slice = resolve_execution_slice(
            build_task_plan=build_task_plan,
            tasks=tasks,
            build_execution_scope=state.get("build_execution_scope"),
        )
        retry_task_ids = retryable_failed_task_ids(
            retry_slice["tasks"],
            list(state.get("build_results", [])),
        )
        if selected_retries:
            for task_id in selected_retries:
                validate_task_retry({**state, "tasks": tasks, "build_task_plan": build_task_plan}, task_id)
            retry_task_ids = selected_retries
        if retry_task_ids:
            tasks = reset_failed_tasks_for_retry(tasks, retry_task_ids)
            build_task_plan = replace_build_task_plan_tasks(build_task_plan, tasks)
            recovery_mode = "retry"
        else:
            recovery_task_ids = ready_repair_task_ids(incoming_repair_task_plan)
            if recovery_task_ids:
                build_task_plan = append_repair_tasks_to_build_plan(
                    build_task_plan=build_task_plan,
                    repair_task_plan=incoming_repair_task_plan,
                    reset_existing_repair_tasks=True,
                )
                recovery_mode = "repair"
            elif (
                (bool(disk_retry_source) or recovery is not None)
                and not selected_retries
            ):
                # 阶段级恢复没有瞬时重试或待运行修复任务时，重置当前非确认类的失败任务重新执行，保留已完成进度。
                latest_results = {
                    str(item.get("task_id")): item
                    for item in state.get("build_results", [])
                    if isinstance(item, dict) and item.get("task_id")
                }
                stage_retry_ids = {
                    str(task["id"])
                    for task in retry_slice["tasks"]
                    if task.get("status") == "failed"
                    and task.get("kind") != "repair"
                    and classify_task_result(
                        latest_results.get(str(task["id"])) or task
                    ).get("action") == "repair"
                }
                if stage_retry_ids:
                    tasks = [task for task in tasks if task.get("kind") != "repair"]
                    tasks = reset_failed_tasks_for_retry(tasks, stage_retry_ids)
                    build_task_plan = replace_build_task_plan_tasks(build_task_plan, tasks)
                    retry_task_ids = stage_retry_ids
                    recovery_mode = "retry"
                    incoming_repair_task_plan = {}
    elif ready_repair_task_ids(incoming_repair_task_plan):
        build_task_plan = append_repair_tasks_to_build_plan(
            build_task_plan=build_task_plan,
            repair_task_plan=incoming_repair_task_plan,
            # 已执行的原范围修复若提出了文件申请，批准后恢复原节点，不创建嵌套修复任务。
            reset_existing_repair_tasks=approved_scope and any(
                task.get("approved_page_files") for task in incoming_repair_task_plan["tasks"]
            ),
        )

    tasks = tasks_from_build_task_plan(build_task_plan)

    current_state: ProjectState = {
        **state,
        "tasks": tasks,
        "build_task_plan": replace_build_task_plan_tasks(build_task_plan, tasks),
        "build_results": list(state.get("build_results", [])),
    }
    if (approved_scope or retry_requested and (retry_task_ids or recovery_task_ids)) and current_state.get("active_run_id"):
        # 重试选择与 pending/retry_count 必须先于 Runner 原子落盘；继续执行直接领取
        # 准备后的任务状态，不重新计数或把旧 failed 结果覆盖回 pending 任务。
        prepared_progress = _build_runtime_progress(current_state)
        write_build_execution_record(current_state, _build_execution_record(
            current_state, build_run_binding, prepared_progress,
            progress_source_run_id=str(current_state["active_run_id"]),
            execution_stage="prepared",
        ))
    build_execution_scope = state.get("build_execution_scope")
    execution_slice = resolve_execution_slice(
        build_task_plan=current_state["build_task_plan"],
        tasks=current_state["tasks"],
        build_execution_scope=build_execution_scope,
    )
    bind_build_tasks(current_state["tasks"], execution_slice["task_ids"])
    build_events: list[str] = []
    if retry_requested:
        if retry_task_ids:
            build_events.append(f"scheduler:retry:{','.join(sorted(retry_task_ids))}")
        elif recovery_task_ids:
            build_events.append(
                f"scheduler:retry:repair:{','.join(sorted(recovery_task_ids))}"
            )
        else:
            build_events.append("scheduler:retry:no_candidates")
    all_code_change_sets: list[dict[str, Any]] = []
    repair_task_plan: dict[str, Any] = (
        incoming_repair_task_plan
        if isinstance(incoming_repair_task_plan, dict)
        else state.get("repair_task_plan", {})
    )
    repair_task_plan_path = state.get("repair_task_plan_path")
    repair_dispatched = False
    max_iterations = max(len(tasks) * 2, 1)
    progress_writer = progress_writer if progress_writer is not None else _build_progress_writer()

    active_tool_activities: dict[str, dict[str, Any]] = {}
    tool_activity_lock = Lock()
    pause_dispatch = False

    def commit_task_retry(updated: dict[str, Any]) -> None:
        """先提交重试次数及 pending 状态，再向独立动作确认已接收。"""
        errors = _build_run_plan_drift_errors(updated)
        if errors:
            raise ValueError("；".join(errors))
        write_build_execution_record(updated, _build_execution_record(
            updated, build_run_binding, _build_runtime_progress(updated),
            progress_source_run_id=str(updated.get("active_run_id") or ""), execution_stage="prepared"))

    with BuildDispatch(_execute_ready_tasks, MAX_PARALLEL_BUILD_TASKS) as dispatch:
        iteration = 0
        publish_build_retry_state(current_state)
        while iteration < max_iterations or dispatch.pending:
            with tool_activity_lock:
                if not pause_dispatch and not dispatch.cancelled():
                    retried = consume_build_task_retries(current_state, commit_task_retry)
                    max_iterations += retried * 2
                else:
                    retried = 0
            budget_exhausted = iteration >= max_iterations
            execution_slice = resolve_execution_slice(
                build_task_plan=current_state["build_task_plan"],
                tasks=current_state["tasks"],
                build_execution_scope=build_execution_scope,
            )
            slice_tasks = execution_slice["tasks"]
            if not slice_tasks:
                build_events.append("scheduler:no_tasks_in_scope")
                break

            selection = select_ready_build_batch(slice_tasks, on_dependencies_ready=record_ready_tasks)
            if selection["errors"] and not dispatch.pending:
                build_events.append("scheduler:invalid_dag")
                break
            if selection["is_complete"]:
                build_events.append("scheduler:completed")
                break
            ready_tasks = selection["ready_tasks"][:MAX_PARALLEL_BUILD_TASKS - len(dispatch.pending)]
            # 数据库审批沿现有单计划确认载荷执行，避免同时产生多个审批。
            if ready_tasks and ready_tasks[0].get("owner") == "database":
                ready_tasks = ready_tasks[:1] if not dispatch.pending else []
            pause_dispatch = pause_dispatch or dispatch.cancelled() or bool(selection["errors"])
            if pause_dispatch or budget_exhausted:
                ready_tasks = []
            repair_dispatched = repair_dispatched or any(
                task.get("kind") == "repair" for task in ready_tasks
            )
            if not ready_tasks and not dispatch.pending:
                build_events.append("scheduler:blocked")
                break

            drift_errors = _build_run_plan_drift_errors(current_state)
            if drift_errors and not dispatch.pending:
                return _build_run_plan_drift_result(
                    current_state,
                    errors=drift_errors,
                    build_events=build_events,
                    build_execution_scope=build_execution_scope,
                )

            if drift_errors:
                ready_tasks = []
            ready_ids = [task["id"] for task in ready_tasks]
            if ready_ids:
                build_events.append(f"scheduler:dispatch:{','.join(ready_ids)}")
            running_tasks = mark_tasks_running(current_state["tasks"], ready_ids)
            current_state = {**current_state, "tasks": running_tasks}
            running_message = "正在执行构建任务"
            if ready_ids or retried:
                with tool_activity_lock:
                    publish_build_retry_state(current_state)
                    _emit_build_progress(
                        progress_writer,
                        current_state=current_state,
                        build_execution_scope=build_execution_scope,
                        build_events=build_events,
                        message=running_message,
                    )

            def update_batch_tool_activity(
                owner_tasks: list[dict[str, Any]],
                activity: dict[str, Any] | None,
            ) -> None:
                """按任务更新工具活动，并从最新已提交状态投射临时切片。"""

                with tool_activity_lock:
                    owner_task_ids = [str(task.get("id") or "") for task in owner_tasks]
                    if activity is None:
                        for task_id in owner_task_ids:
                            active_tool_activities.pop(task_id, None)
                    else:
                        for task_id in task_ids_for_tool_activity(activity, owner_tasks):
                            active_tool_activities[task_id] = activity
                    _emit_build_progress(
                        progress_writer,
                        current_state=current_state,
                        build_execution_scope=build_execution_scope,
                        build_events=build_events,
                        message=running_message,
                        active_tool_activities=active_tool_activities,
                        ephemeral=True,
                    )

            dispatch.submit(current_state, ready_tasks, update_batch_tool_activity, retry_advice=retry_advice)
            if retry_advice and retry_advice.task_id in ready_ids:
                # 同一 Run 后续若再次入队，仍是普通重试，不继承这次提交的建议。
                retry_advice = None
            completion = dispatch.completed()
            if completion is None:
                continue
            iteration += 1
            completed_task, (results, code_change_sets) = completion
            ready_ids = [completed_task["id"]]
            if not results and dispatch.cancelled():
                # 主动中止未产生任务结果，恢复成待执行；真实成功或失败的回执照常提交。
                running_tasks = [
                    {**task, "status": "pending"}
                    if task.get("id") == completed_task["id"] and task.get("status") == "running"
                    else task for task in running_tasks
                ]
            # 单任务结果完成后刷新代码图，再提交状态并释放依赖。
            refresh_code_graph_after_changes(
                workspace_from_state(current_state),
                code_change_sets,
            )
            database_approval = _database_approval_result(results)
            if database_approval is not None:
                paused_tasks = _reset_running_tasks_to_pending(running_tasks, ready_ids)
                approved_plan = database_approval.get("database_change_plan") or {}
                paused_tasks = [
                    (
                        {**task, "approved_database_change_plan": approved_plan}
                        if task.get("id") in ready_ids
                        else task
                    )
                    for task in paused_tasks
                ]
                current_state = {
                    **current_state,
                    "tasks": paused_tasks,
                    "build_task_plan": replace_build_task_plan_tasks(
                        current_state["build_task_plan"],
                        paused_tasks,
                    ),
                    "database_change_plan": database_approval.get("database_change_plan") or {},
                    "database_approval_requests": [
                        *(
                            current_state.get("database_approval_requests")
                            if isinstance(current_state.get("database_approval_requests"), list)
                            else []
                        ),
                        database_approval.get("database_approval") or {},
                    ],
                }
                build_events.append("scheduler:database_requires_approval")
                execution_slice = resolve_execution_slice(
                    build_task_plan=current_state["build_task_plan"],
                    tasks=current_state["tasks"],
                    build_execution_scope=build_execution_scope,
                )
                build_summary = {
                    **summarize_build_runtime(
                        execution_slice["tasks"],
                        _results_for_tasks(current_state.get("build_results", []), execution_slice["tasks"]),
                    ),
                    "status": "requires_confirmation",
                }
                return {
                    **current_state,
                    "phase": "build",
                    "status": "requires_user_input",
                    "build_summary": build_summary,
                    "build_execution_scope": build_execution_scope,
                    "build_execution_slice": execution_slice,
                    "clarification": _database_approval_payload(database_approval),
                    "build_events": build_events,
                    "timeline": ["build"],
                }
            all_code_change_sets.extend(code_change_sets)
            updated = _apply_scheduler_results(
                {**current_state, "tasks": running_tasks},
                tasks=running_tasks,
                results=results,
                stage=f"build_scheduler_iteration_{iteration}",
            )
            # 与工具回调串行发布，防止迟到的旧 running 快照覆盖完成事件。
            with tool_activity_lock:
                current_state = {**current_state, **updated}
                publish_build_retry_state(current_state)
                build_events.append(f"scheduler:results:{len(results)}")
                _emit_build_progress(
                    progress_writer,
                    current_state=current_state,
                    build_execution_scope=build_execution_scope,
                    build_events=build_events,
                    message=f"构建任务结果已更新：{len(results)} 个任务返回结果。",
                )

            slice_tasks = resolve_execution_slice(
                build_task_plan=current_state["build_task_plan"],
                tasks=current_state["tasks"],
                build_execution_scope=build_execution_scope,
            )["tasks"]
            slice_results = _results_for_tasks(current_state.get("build_results", []), slice_tasks)
            summary = summarize_build_runtime(slice_tasks, slice_results)
            pause_dispatch = pause_dispatch or summary["status"] == "requires_confirmation"
            if dispatch.pending:
                continue
            if dispatch.cancelled() or budget_exhausted:
                build_events.append("scheduler:cancelled" if dispatch.cancelled() else "scheduler:iteration_budget_exhausted")
                break
            # 等独立任务都完成后再诊断。瞬时故障、审批和普通成功路径都不调用模型。
            scoped = (build_execution_scope or {}).get("type") in {"page", "endpoint"}
            failures = current_failed_results(slice_tasks, slice_results)
            examine = summary["status"] == "needs_repair" or (
                scoped and summary["status"] == "failed" and any(map(diagnosis_only, failures))
            )
            if examine and select_ready_build_batch(slice_tasks)["ready_tasks"]:
                continue
            if examine:
                repair_task_plan = observe_repair(
                    create_build_failure_repair_plan,
                    failed_results=failures,
                    diagnosis_scope=build_execution_scope if scoped else None,
                    project_plan=current_state["project_plan"],
                    tasks=current_state["tasks"],
                    existing_repair_tasks=[
                        task for task in current_state["tasks"] if task.get("kind") == "repair"
                    ],
                    workspace_snapshot=_workspace_snapshot_from_state(current_state) if scoped else current_state.get("workspace_snapshot"),
                    workspace=workspace_root(current_state),
                    repair_planner=lambda repair_input: _plan_build_repair_with_repair_planner(
                        current_state,
                        repair_input,
                    ),
                )
                repair_task_plan_path = write_repair_task_plan_json(
                    current_state,
                    repair_task_plan,
                )
                if repair_task_plan.get("decision") == "requires_user_confirmation":
                    current_state = {
                        **current_state,
                        "repair_task_plan": repair_task_plan,
                        "repair_task_plan_path": repair_task_plan_path,
                    }
                    build_events.append("scheduler:repair_requires_confirmation")
                    break
                if repair_task_plan.get("decision") == "terminal_failure":
                    current_state = {
                        **current_state,
                        "repair_task_plan": repair_task_plan,
                        "repair_task_plan_path": repair_task_plan_path,
                    }
                    build_events.append("scheduler:repair_terminal_failure")
                    break
                if not repair_task_plan.get("tasks"):
                    build_events.append("scheduler:repair_unavailable")
                    break
                next_build_task_plan = append_repair_tasks_to_build_plan(
                    build_task_plan=current_state["build_task_plan"],
                    repair_task_plan=repair_task_plan,
                )
                current_state = {
                    **current_state,
                    "build_task_plan": next_build_task_plan,
                    "tasks": tasks_from_build_task_plan(next_build_task_plan),
                    "repair_task_plan": repair_task_plan,
                    "repair_task_plan_path": repair_task_plan_path,
                    "repair_tasks": repair_task_plan["tasks"],
                }
                build_events.append(f"scheduler:repair_planned:{len(repair_task_plan['tasks'])}")
                _emit_build_progress(
                    progress_writer,
                    current_state=current_state,
                    build_execution_scope=build_execution_scope,
                    build_events=build_events,
                    message=f"已生成修复任务：{len(repair_task_plan['tasks'])} 个。",
                )
                continue

            if summary["status"] == "requires_confirmation":
                build_events.append(f"scheduler:{summary['status']}")
                break
            # 失败只阻塞依赖它的任务，独立任务继续补位，真正无就绪工作时退出。
        else:
            build_events.append("scheduler:iteration_budget_exhausted")

    build_results = current_state.get("build_results", [])
    execution_slice = resolve_execution_slice(
        build_task_plan=current_state["build_task_plan"],
        tasks=current_state["tasks"],
        build_execution_scope=build_execution_scope,
    )
    build_summary = summarize_build_runtime(
        execution_slice["tasks"],
        _results_for_tasks(build_results, execution_slice["tasks"]),
        repair_task_plan=repair_task_plan,
    )
    # 空 DAG 没有任何可运行 Task，却代表当前执行切片已自然成功；必须进入收尾。
    if not execution_slice["tasks"]:
        build_summary = {**build_summary, "status": "completed"}
    # 本轮新生成的 RepairPlanner 确认计划尚未进入下一次恢复请求，摘要必须立即
    # 投影为 requires_confirmation；否则会同时返回确认载荷和 failed 状态，生命周期
    # 无法登记 repair_scope_confirmation，前端只能退化成没有动作的通用暂停态。
    if (
        isinstance(repair_task_plan, dict)
        and repair_task_plan.get("decision") == "requires_user_confirmation"
    ):
        build_summary = {**build_summary, "status": "requires_confirmation"}
    from app.services.build_task_waiting import task_retry_wait_summary

    build_summary = task_retry_wait_summary(
        build_summary, execution_slice["tasks"], build_results, build_events,
    )
    if retry_requested:
        build_summary.update(
            {
                "retry_requested": True,
                "retry_task_ids": sorted(retry_task_ids),
                "recovery_mode": recovery_mode or None,
                "recovery_task_ids": sorted(
                    recovery_task_ids or ready_repair_task_ids(repair_task_plan)
                ),
                **(
                    {
                        "retry_message": (
                            "当前没有可重试的构建任务，请调整计划或使用修复方案。"
                        )
                    }
                    if not retry_task_ids and not recovery_task_ids
                    else {}
                ),
            }
        )
    merged_code_changes = merge_code_change_sets(all_code_change_sets)
    workflow_status = (
        "completed"
        if build_summary.get("status") == "completed"
        else "requires_user_input"
        if build_summary.get("status") in {"requires_confirmation", "awaiting_task_retry"}
        else "failed"
    )
    route_projection_evidence: dict[str, Any] = {}
    if dispatch.cancelled():
        workflow_status = "requires_user_input"
        build_summary = {**build_summary, "status": "paused"}
    if workflow_status == "completed":
        workspace = workspace_from_state(current_state)
        if workspace:
            from app.services.backend_notes_sync import retry_backend_documents

            documents, notes_changes = retry_backend_documents(str(workspace), execution_slice["tasks"])
            if documents:
                build_summary["implementationDocuments"] = documents
            if notes_changes:
                all_code_change_sets.append(notes_changes)
                merged_code_changes = merge_code_change_sets(all_code_change_sets)
        route_projection_evidence, platform_projection_evidence, route_change_set, finalization_events, finalization_error = _finalize_build(
            state=current_state,
            confirmed_build_task_plan=confirmed_build_task_plan,
            build_run_binding=build_run_binding,
        )
        build_events.extend(finalization_events)
        if platform_warnings := platform_projection_evidence.get("warnings"):
            build_summary["authorization_warnings"] = [
                *build_summary.get("authorization_warnings", []), *platform_warnings,
            ]
        if route_change_set:
            merged_code_changes = merge_code_change_sets([*all_code_change_sets, route_change_set])
        if route_projection_evidence:
            # Build Summary 只记录模板的业务投影结果；真实文件差异仍来自 Change Capture。
            build_summary = {
                **build_summary,
                "routeProjection": route_projection_evidence,
            }
        if finalization_error:
            workflow_status = "failed"
            build_summary = {**build_summary, "status": "failed", "finalization_error": finalization_error}
            build_events.append("scheduler:finalization_failed")
    else:
        platform_projection_evidence = state.get("platform_projection_evidence", {})
    # 阶段收尾可能失败，展示状态必须使用最终结果而非收尾前的任务汇总。
    execution_slice["summary"]["status"] = build_summary["status"]
    clarification = (
        _repair_scope_confirmation_payload(repair_task_plan)
        if isinstance(repair_task_plan, dict)
        and repair_task_plan.get("decision") == "requires_user_confirmation"
        else {}
    )

    result = {
        **scan_fields,
        "retry_failed_tasks": False,
        "phase": "build",
        "project_plan": current_state.get("project_plan", state.get("project_plan", {})),
        "build_task_plan": current_state.get(
            "build_task_plan", state.get("build_task_plan", {})
        ),
        "build_task_plan_path": current_state.get(
            "build_run_plan_path", state.get("build_run_plan_path")
        ),
        **build_run_binding,
        "tasks": current_state["tasks"],
        "ready_tasks": [],
        "build_results": build_results,
        "build_summary": build_summary,
        "status": workflow_status,
        "clarification": clarification,
        "build_execution_scope": build_execution_scope,
        "build_execution_slice": execution_slice,
        "repair_task_plan": repair_task_plan,
        "repair_task_plan_path": repair_task_plan_path,
        "repair_tasks": repair_task_plan.get("tasks", []) if isinstance(repair_task_plan, dict) else [],
        "build_events": build_events,
        "repair_iteration": int(state.get("repair_iteration", 0) or 0)
        + (1 if repair_dispatched else 0),
        "platform_projection_evidence": platform_projection_evidence,
        "route_projection_evidence": route_projection_evidence,
        **code_change_state_update(merged_code_changes),
        "timeline": ["build"],
    }
    # 在节点边界显式覆盖共享摘要，防止后续收尾或恢复卡借用权限初始化等上游提示。
    from app.services.workflow_failure_message import workflow_failure_message

    result["error"] = workflow_failure_message(result) if workflow_status == "failed" else ""
    completion_message = (
        "Build 已完成，部分权限事项待检查。"
        if build_summary.get("authorization_warnings") else "Build 已完成。"
    )
    result["message"] = result["error"] or (
        completion_message if workflow_status == "completed"
        else "开发已停止，可以继续开发。" if build_summary.get("status") == "paused"
        else f"Build 等待处理：{build_summary.get('failed', 0)} 个任务失败，可重试失败任务。"
        if build_summary.get("status") == "awaiting_task_retry"
        else "Build 等待确认。" if workflow_status == "requires_user_input"
        else "代码构建失败，请查看构建任务详情后重试。"
    )
    # 任务批次完成不等于 Build 完成；模板路由/授权等收尾结果也必须先落盘。
    if state.get("active_run_id") and state.get("active_thread_id"):
        progress = _build_runtime_progress({**current_state, **result})
        write_build_execution_record(current_state, _build_execution_record(
            current_state, build_run_binding, progress,
            progress_source_run_id=str(current_state["active_run_id"]), execution_stage="finalized",
        ))
    return result


def build(state: ProjectState) -> dict:
    """运行构建调度节点，并在 LangGraph 流中报告逐任务进度。"""

    return run_build_scheduler(state)

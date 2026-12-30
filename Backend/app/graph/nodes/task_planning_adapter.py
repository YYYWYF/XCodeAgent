"""T11.6.4 production Workflow Planning/Confirm authority adapter。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from app.config import Settings
from app.observability.dag_instrumentation import observe_dag_planning, planning_action
from app.domain.execution_recovery import WorkflowReentryReason
from app.graph.nodes.common import workspace_from_state
from app.graph.nodes.task_planning_inputs import mainline_formal_contract_inputs
from app.services.page_task_freshness import without_ui_references
from app.graph.nodes.tasks import (
    _api_contract_inconsistency_payload,
    _build_context_error_payload,
    _build_execution_scope_from_state,
    _build_prerequisite_blocked_result,
    _build_prerequisite_errors,
    _build_task_plan_confirmation_payload,
    _confirmed_baseline_blocked_result,
    _confirmed_build_task_plan_result,
    _existing_build_task_plan,
    _formal_artifact_state_update,
    _latest_project_plan,
    _load_formal_artifacts,
    _resolve_build_context,
    _scoped_contract_errors,
    _workspace_snapshot_from_state,
    clear_planning_projection,
)
from app.graph.state import ProjectState
from app.services.authorization_overlay import compile_authorization_overlay
from app.services.backend_authorization_resources import backend_resource_planning_context
from app.services.application_config import read_application_config
from app.services.build_task_plan_lifecycle import (
    ConfirmPromotionResult,
    RegeneratePendingResult,
    confirm_pending_build_task_plan,
)
from app.services.build_task_planner import tasks_from_build_task_plan
from app.services.build_restart import confirmed_plan_build_handoff
from app.services.build_task_planning_service import (
    MainlinePlanningResult,
    run_mainline_planning,
)
from app.services.build_task_progress import create_planning_run_progress_publisher
from app.services.build_task_reuse import resolve_reuse_facts
from app.services.build_unit_skeleton import ensure_build_unit_skeleton
from app.services.dag_planning_inputs import assemble_mainline_planning_inputs
from app.services.frontend_implementation_design import prepare_frontend_design, read_pending_frontend_design
from app.services.dag_planning_regeneration import regenerate_pending_build_task_plan
from app.services.planning_frozen import plain_json
from app.services.planning_run_contracts import PlanningRun
from app.services.node_recovery_context import current_node_recovery_context
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.services.template_state import load_template_state, template_context
from app.services.task_plan_confirmation import require_pending_task_plan
from app.services.unit_generation_contracts import (
    UnitGenerationAttemptResult,
    UnitGenerationPolicy,
)


from app.workspace.task_documents import (
    build_task_plan_json_path,
    build_task_plan_pending_json_path,
    load_pending_build_task_plan,
)


MainlinePlanningService = Callable[..., Awaitable[MainlinePlanningResult]]
UnitGenerationCallable = Callable[..., Awaitable[UnitGenerationAttemptResult]]
ConfirmService = Callable[..., ConfirmPromotionResult]
RegenerateService = Callable[..., Awaitable[RegeneratePendingResult]]


def production_unit_generation_policy(
    *, settings: Settings | None = None,
) -> UnitGenerationPolicy:
    """返回 production Workflow 使用的 Unit 生成策略。

    Local=3、SDK max_retries=2，token budget 从 DAG 专属 Settings 读取；未提供
    Settings 时保留 4096 的直接调用默认值。这里的超时、turn 与 Frozen Contract
    读取预算也是 cutover 的显式生产取值，不再依赖测试常量。
    Production DAG Unit generation enables SDK max_retries=2. This relies on the
    model SDK's supported retry behavior for transient request/infrastructure failures.
    It does not provide stream resume or custom reconnect semantics after a streaming
    response has already begun.
    """

    model_max_tokens = settings.dag_unit_max_tokens if settings is not None else 4096
    return UnitGenerationPolicy(
        model_max_retries=2,
        model_max_tokens=model_max_tokens,
        request_timeout=120.0,
        unit_session_timeout=600.0,
        model_turn_limit=8,
        frozen_contract_read_limits={
            "max_reads": 24,
            "max_total_bytes": 2_000_000,
            "max_bytes_per_read": 200_000,
        },
    )


def create_async_workflow_planning_adapter(
    *,
    policy: UnitGenerationPolicy | None = None,
    settings: Settings | None = None,
    generate_once: UnitGenerationCallable | None = None,
    planning_service: MainlinePlanningService = run_mainline_planning,
    confirm_service: ConfirmService = confirm_pending_build_task_plan,
    regenerate_service: RegenerateService = regenerate_pending_build_task_plan,
) -> Callable[[ProjectState], Awaitable[dict[str, Any]]]:
    """创建 production Graph 节点：生成、确认和重新生成各走唯一业务 authority。"""

    active_settings = settings
    if policy is None:
        # 默认 production policy 必须绑定当前环境配置，避免 DAG token budget
        # 只停留在 Settings 而没有进入实际 UnitAttemptJob。
        active_settings = active_settings or Settings.from_env()
        frozen_policy = UnitGenerationPolicy.model_validate(
            production_unit_generation_policy(settings=active_settings)
        )
    else:
        frozen_policy = UnitGenerationPolicy.model_validate(policy)

    async def async_workflow_planning_adapter(state: ProjectState) -> dict[str, Any]:
        """解析 Workflow state，按本轮动作分派 generation、Confirm 或 Regenerate。"""

        return await _run_async_workflow_planning_adapter(
            state,
            policy=frozen_policy,
            settings=active_settings,
            generate_once=generate_once,
            planning_service=planning_service,
            confirm_service=confirm_service,
            regenerate_service=regenerate_service,
        )

    return async_workflow_planning_adapter


@dataclass(frozen=True)
class _PlanningContext:
    """一次 generation 或 Confirm 共享的服务端权威规划上下文。"""

    workspace: str
    formal_state: dict[str, dict[str, Any]]
    project_plan: dict[str, Any]
    scope: dict[str, str]
    confirmed_plan: dict[str, Any] | None
    skeleton: dict[str, Any]
    build_context: dict[str, Any]
    workspace_snapshot: dict[str, Any]
    inputs: Any
    formal_plan_path: str


@observe_dag_planning
async def _run_async_workflow_planning_adapter(
    state: ProjectState,
    *,
    policy: UnitGenerationPolicy,
    settings: Settings | None,
    generate_once: UnitGenerationCallable | None,
    planning_service: MainlinePlanningService,
    confirm_service: ConfirmService,
    regenerate_service: RegenerateService,
) -> dict[str, Any]:
    """执行 generation、Confirm 或 Regenerate，并只信任服务端正式输入。"""

    # 调试或恢复直接进入规划时也不能绕过具体开发目标选择。
    if _build_execution_scope_from_state(state).get("type") == "application":
        from app.graph.nodes.api_design import api_design_readiness_gate

        return api_design_readiness_gate({
            **state,
            "selectedPageId": "",
            "selected_endpoint_id": "",
            "selected_api_contract_id": "",
            "api_design_gate_action": {},
        })

    action_payload = state.get("build_task_plan_confirmation")
    if isinstance(action_payload, dict) and action_payload.get("action"):
        action = action_payload.get("action")
        if action == "revise":
            from app.services.dag_planning_revision import revise_pending_plan

            planning_action("revise")
            pending, context = await revise_pending_plan(
                state, action_payload, settings, policy, generate_once=generate_once,
            )
            identity = pending["draft_identity"]
            return _project_pending_result(
                pending_plan=pending, pending_plan_path=str(build_task_plan_pending_json_path(state)),
                planning_run_id=identity["planning_run_id"], draft_digest=identity["draft_digest"],
                context=context,
            )
        if action == "confirm":
            planning_action("confirm")
            return await _run_confirm_branch(
                state,
                action_payload,
                confirm_service=confirm_service,
                policy=policy, settings=settings, generate_once=generate_once,
                regenerate_service=regenerate_service,
            )
        if action == "regenerate":
            return await _run_regenerate_branch(
                state,
                action_payload,
                policy=policy,
                settings=settings,
                generate_once=generate_once,
                regenerate_service=regenerate_service,
            )
        # Abandon 仍由 plan-control 收口；其它异常值一律 fail closed。
        return _reject_unsupported_planning_action(state, action_payload)

    planning_action("generate")
    planning_kwargs: dict[str, Any] = {}
    if state.get("retry_source_run_id"):
        planning_kwargs["recovery_source_workflow_run_id"] = state["retry_source_run_id"]
    recovery_context = current_node_recovery_context()
    if state.get("retry_source_run_id") and recovery_context is None:
        # 页面文件入口已由服务端定位当前候选；新本机会话无需继承旧线程身份。
        planning_kwargs.update(recovery_interrupted=True, workspace_resume=True)
    if (
        recovery_context is not None
        and recovery_context.reentry_reason
        in {WorkflowReentryReason.FAILURE_RETRY, WorkflowReentryReason.BUSINESS_RETRY,
            WorkflowReentryReason.INTERRUPTED_CONTINUE}
    ):
        # 来源由 Native Recovery 的首次目标节点调用绑定，不读取客户端旧动作。
        planning_kwargs["recovery_source_workflow_run_id"] = (
            recovery_context.source_run_id
        )
        if recovery_context.reentry_reason is WorkflowReentryReason.INTERRUPTED_CONTINUE:
            planning_kwargs["recovery_interrupted"] = True
    context = await _prepare_planning_context(state, settings, policy, **planning_kwargs)
    if isinstance(context, dict):
        return context
    result = await planning_service(
        context.inputs,
        workspace_state=state,
        policy=policy,
        settings=settings,
        generate_once=generate_once,
        publish=create_planning_run_progress_publisher(),
        **planning_kwargs,
    )
    _clear_design_recovery(context, planning_kwargs.get("recovery_source_workflow_run_id"))
    return _project_planning_result(result, context=context)


async def _run_confirm_branch(
    state: ProjectState,
    action_payload: dict[str, Any],
    *,
    confirm_service: ConfirmService,
    policy: UnitGenerationPolicy,
    settings: Settings | None,
    generate_once: UnitGenerationCallable | None,
    regenerate_service: RegenerateService,
) -> dict[str, Any]:
    """只接受精确 DraftIdentity，并交给 lifecycle Confirm authority 提升 Formal。"""

    context = _assemble_planning_context(state, use_pending_design=True)
    if isinstance(context, dict):
        return context
    result = confirm_service(
        state,
        planning_run_id=str(action_payload.get("planning_run_id") or ""),
        draft_digest=str(action_payload.get("draft_digest") or ""),
        current_inputs=context.inputs.sequential_inputs(),
    )
    if result.status in {"stale_inputs", "stale_base"} and not context.build_context.get("frontend_design_binding"):
        # 输入在审阅期间变化时，旧确认只授权重生成；新 Pending 仍必须再次确认。
        return await _run_regenerate_branch(state, {**action_payload, "action": "regenerate"},
            policy=policy, settings=settings, generate_once=generate_once,
            regenerate_service=regenerate_service, automatic=True)
    return _project_confirm_result(result, state=state, context=context)


async def _run_regenerate_branch(
    state: ProjectState,
    action_payload: dict[str, Any],
    *,
    policy: UnitGenerationPolicy,
    settings: Settings | None,
    generate_once: UnitGenerationCallable | None,
    regenerate_service: RegenerateService,
    automatic: bool = False,
) -> dict[str, Any]:
    """消费旧 Pending 后重建正式输入，并把新 PlanningRun 投影回确认门。"""

    workflow_run_id, thread_id = _workflow_identity(state)
    refreshed_context: list[_PlanningContext] = []
    recovery = None if automatic else current_node_recovery_context()
    recovery_source: str | None = None
    reuse_recovery_candidate = not automatic
    if recovery is not None:
        source_action = recovery.entry_state.get("build_task_plan_confirmation")
        if not isinstance(source_action, dict) or any(
            source_action.get(key) != action_payload.get(key)
            for key in ("action", "planning_run_id", "draft_digest")
        ):
            return _reject_unsupported_planning_action(state, {"action": "stale_regenerate"})
        if recovery.entry_state.get("build_execution_scope") != state.get("build_execution_scope"):
            return _reject_unsupported_planning_action(state, {"action": "stale_regenerate"})
        recovery_source = recovery.source_run_id
        reuse_recovery_candidate = recovery.reentry_reason in {
            WorkflowReentryReason.FAILURE_RETRY, WorkflowReentryReason.BUSINESS_RETRY,
            WorkflowReentryReason.INTERRUPTED_CONTINUE,
        }

    async def current_inputs_factory(
        fresh_formal: dict[str, Any] | None,
    ) -> Any:
        """在旧 Pending 删除后重新读取全部正式输入，拒绝复用旧 checkpoint 上下文。"""

        context = await _prepare_planning_context(
            state, settings, policy, recovery_source_workflow_run_id=recovery_source if reuse_recovery_candidate else None,
            recovery_interrupted=(recovery is not None and recovery.reentry_reason is WorkflowReentryReason.INTERRUPTED_CONTINUE),
        )
        if isinstance(context, dict):
            clarification = context.get("clarification")
            message = (
                str(clarification.get("message") or "")
                if isinstance(clarification, dict)
                else ""
            )
            raise ValueError(context.get("error") or message or "Regenerate 无法从当前正式产物重建 Planning 输入。")
        if plain_json(context.confirmed_plan) != fresh_formal:
            raise ValueError("Regenerate 重建输入期间 ConfirmedPlan 已变化。")
        refreshed_context.append(context)
        return context.inputs.sequential_inputs()

    planning_action("regenerate")
    result = await regenerate_service(
        state,
        planning_run_id=str(action_payload.get("planning_run_id") or ""),
        draft_digest=str(action_payload.get("draft_digest") or ""),
        workflow_run_id=workflow_run_id,
        thread_id=thread_id,
        current_inputs_factory=current_inputs_factory,
        policy=policy,
        settings=settings,
        generate_once=generate_once,
        publish=create_planning_run_progress_publisher(),
        recovery_source_workflow_run_id=recovery_source,
        reuse_recovery_candidate=reuse_recovery_candidate,
        recovery_interrupted=(
            recovery is not None
            and recovery.reentry_reason is WorkflowReentryReason.INTERRUPTED_CONTINUE
        ),
        recovery_lineage_run_ids=(
            recovery.source_lineage_run_ids if recovery is not None else ()
        ),
    )
    if result.status != "regenerated":
        context = _assemble_planning_context(state)
        if isinstance(context, dict):
            return context
        return _stale_confirm_result(
            ConfirmPromotionResult(
                status="stale_draft",
                errors=result.errors,
            ),
            state=state,
            context=context,
        )
    if not refreshed_context:
        context = _assemble_planning_context(state, use_pending_design=True)
        if isinstance(context, dict):
            return context
        refreshed_context.append(context)
    if result.planning_run is None or result.draft_identity is None:
        raise RuntimeError("Regenerate 成功结果缺少新 PlanningRun 或 DraftIdentity。")
    pending = load_pending_build_task_plan(state)
    if pending is None:
        raise RuntimeError("Regenerate 成功后没有可投影的 PendingPlan。")
    _clear_design_recovery(refreshed_context[-1], recovery_source)
    return _project_pending_result(
        pending_plan=pending,
        pending_plan_path=str(build_task_plan_pending_json_path(state)),
        planning_run_id=result.planning_run.planning_run_id,
        draft_digest=result.draft_identity.draft_digest,
        context=refreshed_context[-1],
    )


def _reject_unsupported_planning_action(
    state: ProjectState, action_payload: dict[str, Any]
) -> dict[str, Any]:
    """Abandon 或未知 DAG 动作必须 fail closed：不调 Confirm、不写 Formal。

    复用 stale 投影语义保留当前 Pending 与 DraftIdentity，让用户能重新确认；
    任何异常动作值都不会被当作 Confirm 处理。
    """

    context = _assemble_planning_context(state)
    if isinstance(context, dict):
        return context
    action = str(action_payload.get("action") or "")
    return _stale_confirm_result(
        ConfirmPromotionResult(
            status="stale_draft",
            errors=(
                f"build_task_plan_confirmation.action 只支持 confirm/regenerate，收到 {action!r}。",
            ),
        ),
        state=state,
        context=context,
    )


def _collect_planning_context(state: ProjectState) -> _PlanningContext | dict[str, Any]:
    """从正式产物及工作区收集门禁事实，暂不创建冻结职责或 Unit Catalog。"""

    workspace = workspace_from_state(state)
    from app.services.stage_prerequisites import endpoint_development
    formal_artifacts = _load_formal_artifacts(workspace, include_ui_designs=not endpoint_development(state))
    formal_state = _formal_artifact_state_update(formal_artifacts)
    project_plan = without_ui_references(_latest_project_plan(state, formal_artifacts=formal_artifacts))
    scope = _build_execution_scope_from_state(state)
    prerequisite_errors = _build_prerequisite_errors(
        state,
        project_plan,
        workspace=workspace,
        build_execution_scope=scope,
        formal_artifacts=formal_artifacts,
    )
    if prerequisite_errors:
        return {
            **_build_prerequisite_blocked_result(
                project_plan, scope, prerequisite_errors
            ),
            **formal_state,
        }
    try:
        confirmed_plan = _existing_build_task_plan(state) or None
    except (OSError, ValueError) as exc:
        return {
            **_confirmed_baseline_blocked_result(
                project_plan,
                scope,
                [f"正式 build-task-plan.json 无法作为 ConfirmedPlan：{exc}"],
            ),
            **formal_state,
        }

    workspace_snapshot = _workspace_snapshot_from_state(state)
    frontend_only = is_frontend_only_workspace(workspace)
    skeleton = ensure_build_unit_skeleton(
        project_plan, workspace_snapshot, confirmed_plan, frontend_only=frontend_only
    )
    try:
        application_config = read_application_config(workspace)
        build_context = without_ui_references(compile_authorization_overlay(
            project_plan,
            _resolve_build_context(state, project_plan, scope, skeleton),
            application_config=application_config,
        ))
        build_context = backend_resource_planning_context(
            project_plan, build_context, application_config=application_config, workspace=workspace,
        )
        from app.services.runiu_endpoint import require_runiu_response_template, runiu_snapshot

        if any(runiu_snapshot(design) for design in build_context.get("endpoint_designs", [])):
            require_runiu_response_template(workspace)
    except ValueError as exc:
        return _context_blocked_result(
            project_plan=project_plan,
            skeleton=skeleton,
            scope=scope,
            formal_state=formal_state,
            clarification=_build_context_error_payload(str(exc), scope),
        )
    contract_errors = _scoped_contract_errors(project_plan, scope, build_context)
    if contract_errors:
        return _context_blocked_result(
            project_plan=project_plan,
            skeleton=skeleton,
            scope=scope,
            formal_state=formal_state,
            clarification=_api_contract_inconsistency_payload(
                contract_errors, scope
            ),
        )

    # Build 只能绑定 Engine-owned V2 State，不能回退到已删除的模板生成 manifest。
    current_template_context = template_context(load_template_state(workspace))
    build_context = {
        **build_context,
        **({"frontend_only": True} if frontend_only else {}),
        "scope": scope,
        "template_context": current_template_context,
    }
    return _PlanningContext(
        workspace=workspace,
        formal_state=formal_state,
        project_plan=project_plan,
        scope=scope,
        confirmed_plan=confirmed_plan,
        skeleton=skeleton,
        build_context=build_context,
        workspace_snapshot=workspace_snapshot,
        inputs=None,
        formal_plan_path=str(build_task_plan_json_path(state)),
    )


def _design_failure_result(context, error):
    """只有正式接口输入冲突需要回到技术规划，设计失败沿当前任务的重试入口返回。"""
    from app.services.execution_failure_classifier import sanitize_failure_diagnostic
    from app.services.unit_generation_requirements_contracts import GenerationRequirementsError

    message = sanitize_failure_diagnostic(error) or "前端详细设计失败，请重试。"
    if isinstance(error, TimeoutError):
        message = "前端详细设计超时，请稍后重试。"
    clarification = {}
    if isinstance(error, GenerationRequirementsError) and any(
        issue.code in {"FORMAL_GENERATION_INPUT_INVALID", "FORMAL_GENERATION_TARGET_MISSING",
                       "FORMAL_GENERATION_ENDPOINT_AMBIGUOUS"} for issue in error.issues
    ):
        clarification = {**_api_contract_inconsistency_payload([message], context.scope), "message": message}
    result = _context_blocked_result(
        project_plan=context.project_plan, skeleton=context.skeleton, scope=context.scope,
        formal_state=context.formal_state, clarification=clarification,
    )
    if not clarification:
        result.update(status="failed", error=message, message=message)
    return result


def _assemble_planning_context(
    state: ProjectState, *, use_pending_design: bool = False,
) -> _PlanningContext | dict[str, Any]:
    """只读取正式事实与可选草稿，用于现有确认、修订和旧合同入口。"""
    context = _collect_planning_context(state)
    if isinstance(context, dict):
        return context
    if use_pending_design:
        pending = load_pending_build_task_plan(state)
        binding = (pending or {}).get("frontend_design_binding")
        if binding:
            try:
                if pending.get("template_context") != context.build_context["template_context"]:
                    raise ValueError("Pending DAG 的 template_context 与当前 Planning Inputs 不一致。")
                return _freeze_planning_context(state, context, read_pending_frontend_design(context, binding))
            except (OSError, ValueError) as error:
                return _design_failure_result(context, error)
    return _freeze_planning_context(state, context)


async def _prepare_planning_context(state, settings, policy, *, recovery_source_workflow_run_id=None,
                                    recovery_interrupted=False, workspace_resume=False):
    """完成前置门禁后生成本轮设计，再冻结最终规划输入。"""
    from app.services.frontend_design_progress import frontend_design_progress

    async with frontend_design_progress(_build_execution_scope_from_state(state).get("type") == "page") as progress:
        context = _collect_planning_context(state)
        if isinstance(context, dict):
            if progress:
                clarification = context.get("clarification") or {}
                progress.failed(ValueError(clarification.get("message") or "详细设计上下文未通过前置检查"))
            return context
        # 已通过检查的目标可能直接从工作区扫描进入规划，复用本轮实际加载的接口范围。
        if context.scope.get("type") in {"page", "endpoint"}:
            from app.services.endpoint_design_upgrade import upgrade_endpoint_designs
            upgrade_endpoint_designs(context.workspace, context.project_plan,
                ((item["apiContractId"], item["endpointId"]) for item in context.build_context.get("endpoint_designs", [])))
        recovered = _recover_design_context(
            state, context, recovery_source_workflow_run_id, recovery_interrupted, workspace_resume,
        )
        if recovered is None:
            try:
                design = await prepare_frontend_design(context, settings, policy)
            except (OSError, ValueError) as error:
                if progress:
                    progress.failed(error)
                return _design_failure_result(context, error)
            context = _freeze_planning_context(state, context, design)
            if design is None:
                return context
        else:
            context = recovered
        from app.workspace.frontend_design_documents import write_recovery_design

        if progress:
            if recovered is not None:
                progress.stage(1, "复用已核验的恢复设计")
                progress.stage(2, "恢复身份与输入指纹已核验")
            progress.stage(3, "正在保存设计草稿")
        try:
            write_recovery_design(context.workspace, context.inputs.workflow_run_id, context.inputs.frontend_design_markdown)
        except (OSError, ValueError) as error:
            if progress:
                progress.failed(error)
        else:
            if progress:
                progress.finish()
        return context


def _recover_design_context(state, context, source, interrupted, workspace_resume):
    """仅从既有规划恢复身份读取原设计，冻结指纹不一致则继续正常准备。"""
    if not source or not any(unit.startswith("page:") for unit in context.build_context["required_unit_ids"]):
        return None
    from app.observability.dag_instrumentation import observe_frontend_design
    from app.services.build_task_planning_service import _load_recovery_for_retry
    from app.services.frontend_implementation_design import read_recovery_frontend_design

    snapshot = _load_recovery_for_retry(state, source, interrupted=interrupted, workspace_resume=workspace_resume)
    if snapshot is None:
        return None
    try:
        design = read_recovery_frontend_design(context, source)
        if design is not None:
            frozen = _freeze_planning_context(state, context, design)
            if snapshot.input_fingerprint == frozen.inputs.sequential_inputs().input_fingerprint():
                with observe_frontend_design() as observation:
                    observation["frontend_design_action"] = "reuse"
                return frozen
    except (OSError, ValueError):
        pass  # 与现有规划候选恢复一致，损坏或过期现场可以重新生成。
    return None


def _clear_design_recovery(context, source):
    """成功发布后清理本轮和已消费来源的临时 Markdown。"""
    if not context.inputs.frontend_design_markdown:
        return
    from app.workspace.frontend_design_documents import write_recovery_design

    for run_id in {context.inputs.workflow_run_id, source} - {None}:
        try:
            write_recovery_design(context.workspace, run_id, None)
        except (OSError, ValueError):
            pass  # 正式 Pending 已落盘，临时文件清理不改变已发布结果。


def _freeze_planning_context(state, context, design=None):
    """仅在业务事实与设计确定后编译最终骨架、复用证据和冻结合同。"""
    from app.services.frontend_design_compilation import SHARED_UNIT_PREFIX, add_design_units

    skeleton = context.skeleton
    build_context = context.build_context
    if design is not None:
        skeleton = add_design_units(skeleton, design.slices)
        required = [*build_context["required_unit_ids"], *(key for key in design.slices if key.startswith(SHARED_UNIT_PREFIX))]
        build_context = {**build_context, "frontend_design_binding": design.binding,
                         "frontend_design_slices": design.slices, "required_unit_ids": required}
    reuse_facts = resolve_reuse_facts(
        confirmed_plan=context.confirmed_plan, unit_skeleton=skeleton, build_context=build_context,
        workspace_snapshot=context.workspace_snapshot, formal_plan=context.project_plan,
        template_state_context=build_context["template_context"],
    )
    workflow_run_id, thread_id = _workflow_identity(state)
    # 文件入口保留真实 Run、Thread 和 Scope，允许没有聊天 owner。
    owner_session_id = str(state.get("owner_session_id") or "").strip() or None
    inputs = assemble_mainline_planning_inputs(
        project_plan=context.project_plan, base_confirmed_plan=context.confirmed_plan,
        skeleton_plan=skeleton, build_context=build_context, build_execution_scope=context.scope,
        workspace_snapshot=context.workspace_snapshot, reuse_facts=reuse_facts,
        formal_contract_inputs=mainline_formal_contract_inputs(context.formal_state, context.project_plan, build_context),
        owner_session_id=owner_session_id, workflow_run_id=workflow_run_id, thread_id=thread_id,
        frontend_design_markdown=design.markdown if design else None,
    )
    return replace(context, skeleton=skeleton, build_context=build_context, inputs=inputs)


def _context_blocked_result(
    *,
    project_plan: dict[str, Any],
    skeleton: dict[str, Any],
    scope: dict[str, str],
    formal_state: dict[str, dict[str, Any]],
    clarification: dict[str, Any],
) -> dict[str, Any]:
    """保持旧节点的可恢复上下文字段，同时明确本轮没有写 Pending。"""

    return {
        **clear_planning_projection(),
        "phase": "prepare_build_tasks",
        "status": "requires_user_input",
        "project_plan": project_plan,
        "build_task_plan": skeleton,
        "build_execution_scope": scope,
        "clarification": clarification,
        "timeline": ["prepare_build_tasks"],
        **formal_state,
    }


def _workflow_identity(state: ProjectState) -> tuple[str, str]:
    """从 runtime 已写入的 Graph state 读取 Workflow Run 与 Thread 身份。"""

    workflow_run_id = str(state.get("active_run_id") or "").strip()
    thread_id = str(state.get("active_thread_id") or "").strip()
    if not workflow_run_id or not thread_id:
        raise ValueError("Async planning adapter 需要 active_run_id 和 active_thread_id。")
    return workflow_run_id, thread_id


def _project_planning_result(
    result: MainlinePlanningResult,
    *,
    context: _PlanningContext,
) -> dict[str, Any]:
    """把首次 Planning 结果交给统一 Pending 投影，不触碰 Formal authority。"""

    return _project_pending_result(
        pending_plan=plain_json(result.pending_plan),
        pending_plan_path=result.pending_plan_path,
        planning_run_id=result.planning_run_id,
        draft_digest=result.draft_identity.draft_digest,
        context=context,
    )


def _project_pending_result(
    *,
    pending_plan: dict[str, Any],
    pending_plan_path: str,
    planning_run_id: str,
    draft_digest: str,
    context: _PlanningContext,
) -> dict[str, Any]:
    """统一投影首次生成或 Regenerate 产生的新 PendingPlan。

    ``build_task_plan_path`` 始终指向 Formal authority（build-task-plan.json），
    ``pending_build_task_plan_path`` 指向本轮 Pending authority；
    ``build_task_plan_persisted`` 只表示当前 scope 的 Formal 是否已存在，
    Pending 落盘由 ``pending_build_task_plan_persisted`` 单独表达。
    """

    confirmation = _build_task_plan_confirmation_payload(
        pending_plan,
        context.scope,
        project_plan=context.project_plan,
        build_context=context.build_context,
    )
    previous_scope = (
        context.confirmed_plan.get("build_execution_scope")
        if isinstance(context.confirmed_plan, dict)
        and isinstance(context.confirmed_plan.get("build_execution_scope"), dict)
        else None
    )
    return {
        "phase": "prepare_build_tasks",
        "status": "requires_user_input",
        "project_plan": context.project_plan,
        "build_task_plan": pending_plan,
        "build_task_plan_path": context.formal_plan_path,
        # Formal persisted 只按当前 scope 判断；本轮 Pending 另由
        # pending_build_task_plan_persisted 表达，两者不能互相代替。
        "build_task_plan_persisted": (
            isinstance(context.confirmed_plan, dict)
            and context.confirmed_plan.get("build_execution_scope") == context.scope
        ),
        "pending_build_task_plan_path": pending_plan_path,
        "pending_build_task_plan_persisted": True,
        "planning_run_id": planning_run_id,
        "draft_digest": draft_digest,
        "build_execution_scope": context.scope,
        "last_persisted_build_execution_scope": previous_scope,
        "build_context": context.build_context,
        "build_units": pending_plan.get("build_units", {}),
        "unit_graph": pending_plan.get("unit_graph", {}),
        "task_registry": pending_plan.get("task_registry", {}),
        "task_graph": pending_plan.get("task_graph", {}),
        "tasks": tasks_from_build_task_plan(pending_plan),
        "build_task_plan_confirmation": confirmation,
        "clarification": confirmation,
        "timeline": ["prepare_build_tasks"],
        **context.formal_state,
    }


def _project_confirm_result(
    result: ConfirmPromotionResult,
    *,
    state: ProjectState,
    context: _PlanningContext,
) -> dict[str, Any]:
    """把 Confirm 结果投影到 Graph：成功放行 Build，失败保留可重试 Pending。"""

    if result.status in {"confirmed", "already_confirmed"} and result.confirmed_plan is not None:
        confirmed_plan = plain_json(result.confirmed_plan)
        return {
            **clear_planning_projection(),
            **_confirmed_build_task_plan_result(
                state,
                context.project_plan,
                confirmed_plan,
                context.scope,
                path=context.formal_plan_path,
            ),
            "build_context": context.build_context,
            "build_units": confirmed_plan.get("build_units", {}),
            "unit_graph": confirmed_plan.get("unit_graph", {}),
            "last_persisted_build_execution_scope": context.scope,
            **context.formal_state,
            **confirmed_plan_build_handoff(state, confirmed_plan, already_confirmed=result.status == "already_confirmed"),
        }
    return _stale_confirm_result(result, state=state, context=context)


def _stale_confirm_result(
    result: ConfirmPromotionResult,
    *,
    state: ProjectState,
    context: _PlanningContext,
) -> dict[str, Any]:
    """拒绝过期、已放弃或校验失败的 Confirm，并保留当前 Pending 供重新确认。"""

    # 只保留仍有真实草稿的确认门；已消费的旧动作不能制造空确认并占住主流程。
    pending = require_pending_task_plan(state)
    errors = list(result.errors) or [
        "待确认任务规划已过期或被替换，请重新生成后再确认。"
    ]
    confirmation = _build_task_plan_confirmation_payload(
        pending,
        context.scope,
        project_plan=context.project_plan,
        build_context=context.build_context,
        errors=errors,
    )
    identity = (
        pending.get("draft_identity") if isinstance(pending, dict) else None
    )
    identity = identity if isinstance(identity, dict) else {}
    pending_path = build_task_plan_pending_json_path(state) if pending else None
    return {
        "phase": "prepare_build_tasks",
        "status": "requires_user_input",
        "project_plan": context.project_plan,
        "build_task_plan": pending,
        "build_task_plan_path": context.formal_plan_path,
        "build_task_plan_persisted": (
            isinstance(context.confirmed_plan, dict)
            and context.confirmed_plan.get("build_execution_scope") == context.scope
        ),
        "pending_build_task_plan_path": str(pending_path) if pending_path else "",
        "pending_build_task_plan_persisted": bool(pending),
        "planning_run_id": str(identity.get("planning_run_id") or ""),
        "draft_digest": str(identity.get("draft_digest") or ""),
        "build_execution_scope": context.scope,
        "build_context": context.build_context,
        "build_units": pending.get("build_units", {}),
        "unit_graph": pending.get("unit_graph", {}),
        "task_registry": pending.get("task_registry", {}),
        "task_graph": pending.get("task_graph", {}),
        "tasks": tasks_from_build_task_plan(pending),
        "build_task_plan_confirmation": confirmation,
        "clarification": confirmation,
        "timeline": ["prepare_build_tasks"],
        **context.formal_state,
    }

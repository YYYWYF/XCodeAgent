"""T6.4/T9.2 Requirements → 并发 Unit Queue → Barrier → Assembly/Global → Repair。"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone
import logging
from typing import Any

from pydantic import model_validator

from app.config import Settings
from app.observability.dag_instrumentation import observe_orchestration
from app.services.authorization_resource_catalog import compile_frontend_resource_catalog, resource_catalog_fingerprint
from app.services.build_task_progress import create_planning_run_progress_publisher
from app.services.dag_planning_inputs import SequentialPlanningInputs
from app.services.deterministic_unit_candidates import build_auth_guard_candidate, build_shared_module_candidate
from app.services.backend_auth_resource_candidate import build_backend_auth_resource_candidate
from app.services.backend_module_batches import BatchPrefixes
from app.services.backend_module_paths import PlanningPaths
from app.services.task_execution_preflight import execution_issues
from app.services.backend_authorization_resources import BACKEND_AUTH_UNIT
from app.services.frozen_contract_store import FrozenContractStore
from app.services.global_issue_attribution import GlobalRepairDecision, attribute_global_issues
from app.services.global_planning_validation import CandidateOwnership, TaskProvenance
from app.services.global_repair_orchestrator import run_global_repair_loop
from app.services.planning_frozen import FrozenPlanningModel, plain_json
from app.services.planning_issues import ValidationIssue
from app.services.planning_recovery_contracts import PlanningRecoverySnapshot
from app.workspace.planning_interruption_documents import PlanningInterruptionSnapshot
from app.workspace.spec_documents import workspace_root
from app.services.planning_run_contracts import PlanningRun, UnitRunState
from app.services.planning_run_controller import PlanningRunController, SnapshotPublisher
from app.services.planning_run_events import (
    AssemblyStarted, CandidateReady, GenerationStarted, GlobalValidationStarted,
    PendingPersistenceStarted, RecoveredCandidateAccepted, RunFailed,
    UnitAttemptStarted, UnitValidationStarted,
)
from app.services.scope_assembly import ScopeAssemblyError, ScopeAssemblyResult, assemble_scope_build_task_plan
from app.services.unit_generation import (
    UnitGenerationInfrastructureError,
    UnitGenerationPlatformError,
    generate_unit_candidate_once,
)
from app.services.unit_generation_contracts import AttemptIdentity, CandidateAttempt, UnitGenerationAttemptResult, UnitGenerationPolicy
from app.services.unit_candidate_validator import validate_unit_candidate
from app.services.unit_generation_orchestrator import UnitGenerationFatalError
from app.services.unit_generation_requirements_contracts import GenerationRequirementsError, UnitGenerationRequirements
from app.services.unit_generation_scheduler import UnitGenerationScheduler


_LOGGER = logging.getLogger(__name__)


class DagPlanningError(RuntimeError):
    """规划未通过时携带完整问题与已提交 Run；不得把失败草稿交给后续阶段。"""

    def __init__(self, issues: Sequence[ValidationIssue], snapshot: PlanningRun | None = None) -> None:
        """保存结构化证据；前置输入失败尚未创建 Run，snapshot 为 None。"""

        self.issues = tuple(ValidationIssue.model_validate(issue) for issue in issues)
        self.snapshot = snapshot
        self.code = self.issues[0].code if len(self.issues) == 1 else None
        super().__init__("；".join(issue.message for issue in self.issues))


class ValidatedAssembledPlan(FrozenPlanningModel):
    """已通过全局检查、等待调用方写 Pending 的内存累计 DAG，没有 Pending/Confirmed 身份。"""

    assembly: ScopeAssemblyResult
    planning_run: PlanningRun
    generation_requirements: UnitGenerationRequirements

    @model_validator(mode="after")
    def validate_success(self) -> "ValidatedAssembledPlan":
        """拒绝失败 Run、不齐全 Candidate、无效图及混入正式确认身份的结果。"""

        run = self.planning_run
        plan = self.assembly.assembled_plan
        if run.status != "active" or run.phase != "persisting_pending":
            raise ValueError("ValidatedAssembledPlan 必须来自 active/persisting_pending Run。")
        if any(run.unit_states[key].generation_status != "candidate_ready" for key in run.planning_unit_ids):
            raise ValueError("ValidatedAssembledPlan 必须拥有全部当前 Candidate。")
        if self.generation_requirements.planning_unit_ids != run.planning_unit_ids:
            raise ValueError("ValidatedAssembledPlan 的 Requirements 必须属于当前 Run。")
        current_task_ids = {task["id"] for key in run.planning_unit_ids
                            for task in run.candidates[run.unit_states[key].latest_candidate_id].tasks}
        if set(self.assembly.candidate_task_ids) != current_task_ids:
            raise ValueError("ValidatedAssembledPlan 不能引用旧轮次或缺失的 Candidate Tasks。")
        if plain_json(plan.get("build_execution_scope")) != plain_json(run.build_execution_scope):
            raise ValueError("ValidatedAssembledPlan 的 root Build scope 必须属于当前 PlanningRun。")
        if _compiled_issues(self.assembly) or any(
            field in plan
            for field in (
                "confirmation_status",
                "confirmed_at",
                "confirmed_from",
                "draft_identity",
                "last_update",
            )
        ):
            raise ValueError("ValidatedAssembledPlan 必须是通过编译检查且无确认身份的内存草稿。")
        return self


def _now() -> str:
    """为 Controller 事件生成 UTC 时间，测试可以注入固定值。"""

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _compiled_issues(assembly: ScopeAssemblyResult) -> tuple[ValidationIssue, ...]:
    """消费真实累计编译结论；旧字符串只作诊断，绝不据此猜测修复 Unit。"""

    plan = assembly.assembled_plan
    validation = plan.get("task_graph", {}).get("validation", {})
    blocked = plan.get("execution", {}).get("blocked_batches", ())
    if plan.get("status") == "ready" and validation.get("is_valid") is True and not validation.get("errors") and not blocked:
        return ()
    return (ValidationIssue(
        code="GLOBAL_COMPILED_PLAN_INVALID", level="global", category="platform", retryable=False,
        message="累计 DAG 未通过完整编译检查，缺少结构化责任证据的错误不能自动重试。",
        details={"validation": validation, "blocked_batches": blocked},
    ),)


def _attribute(
    snapshot: PlanningRun, inputs: SequentialPlanningInputs, issues: Sequence[ValidationIssue],
    assembly: ScopeAssemblyResult | None = None,
) -> GlobalRepairDecision:
    """让来源记录与同阶段的保留事实使用同一集合，组装失败仍保留完整冲突证据。"""

    owners = [CandidateOwnership.from_candidate(snapshot.candidates[snapshot.unit_states[key].latest_candidate_id])
              for key in snapshot.planning_unit_ids]
    retained = inputs.base_confirmed_plan["task_registry"] if inputs.base_confirmed_plan is not None else {}
    provenance = [
        TaskProvenance(
            task_id=key,
            unit_id=task["unit_id"],
            source="retained",
        )
        for key, task in retained.items()
        if assembly is None or key in assembly.retained_task_ids
    ]
    provenance.extend(TaskProvenance(task_id=key, unit_id=owner.unit_id, source="candidate", candidate_id=owner.candidate_id)
                      for owner in owners for key in owner.task_ids)
    return attribute_global_issues(
        issues, task_provenance=provenance,
        reuse_facts=(inputs.reuse_facts.retained_subset(assembly.retained_task_ids)
                     if assembly is not None else inputs.reuse_facts),
        candidate_ownership=owners, planning_unit_ids=snapshot.planning_unit_ids,
    )


@observe_orchestration
async def plan_dag_sequential(
    inputs: SequentialPlanningInputs,
    *,
    workspace_state: Mapping[str, Any],
    planning_run_id: str,
    workflow_run_id: str,
    thread_id: str,
    policy: UnitGenerationPolicy,
    generation_requirements: UnitGenerationRequirements | None = None,
    settings: Settings | None = None,
    generate_once: Callable[..., Awaitable[UnitGenerationAttemptResult]] | None = None,
    publish: SnapshotPublisher | None = None,
    recovery_snapshot: PlanningRecoverySnapshot | PlanningInterruptionSnapshot | None = None,
    reusable_candidates: Mapping[str, CandidateAttempt] | None = None,
    persist_run: bool = True,
    now: Callable[[], str] = _now,
) -> ValidatedAssembledPlan:
    """执行有限并发规划，保存轻量投影及独立的中断候选证据。

    上游提供正式输入、Scope、骨架及受信 ReuseFacts；若提供已计算 requirements，必须
    与本次 T2.3 结果精确相同。所有 Context 在首个模型调用前冻结；每个模型 Unit 独立
    完成最多三次 Local，Global=2 只重开归因目标。deterministic 不消耗模型预算。
    仅成功返回 ValidatedAssembledPlan；内容/基础设施失败抛 DagPlanningError。持久化、
    发布或任务取消保持 Controller 原有异常语义。成功返回前提交 PendingPersistenceStarted，
    让 Run 停在 active/persisting_pending，等待调用方写 Pending；本函数不写 Pending/Formal。
    """

    from app.services.task_generation_policy import generation_reuse_facts

    frozen = SequentialPlanningInputs.model_validate(inputs)
    frozen = frozen.model_copy(update={"reuse_facts": generation_reuse_facts(frozen.reuse_facts)})
    policy = UnitGenerationPolicy.model_validate(policy)
    try:
        requirements = frozen.requirements()
        if generation_requirements is not None and UnitGenerationRequirements.model_validate(generation_requirements) != requirements:
            raise GenerationRequirementsError((ValidationIssue(
                code="PLANNING_REQUIREMENTS_MISMATCH", level="pre_generation", category="input",
                retryable=False, message="提供的 generation requirements 与当前冻结输入计算结果不一致。",
            ),))
        initial = frozen.create_run(requirements, planning_run_id=planning_run_id,
                                    workflow_run_id=workflow_run_id, thread_id=thread_id, at=now())
        try:
            contract_store = FrozenContractStore.create(
                planning_run_id=initial.planning_run_id,
                formal_inputs=frozen.formal_contract_inputs,
            )
        except ValueError as exc:
            raise GenerationRequirementsError((ValidationIssue(
                code="FROZEN_CONTRACT_STORE_INVALID",
                level="pre_generation",
                category="input",
                retryable=False,
                message=f"当前正式合同无法冻结：{exc}",
            ),)) from exc
        contexts = {key: frozen.unit_context(
            initial,
            requirements,
            key,
            frozen_contract_store=contract_store,
        ) for key in initial.planning_unit_ids
                    if initial.unit_states[key].generation_strategy == "model"}
    except GenerationRequirementsError as exc:
        raise DagPlanningError(exc.issues) from exc
    if publish is None and persist_run:
        publish = create_planning_run_progress_publisher()
    controller = PlanningRunController(initial, workspace_state, publish=publish, persist=persist_run)
    scheduler = UnitGenerationScheduler(
        concurrency=(settings.dag_unit_generation_concurrency if settings else 3),
    )
    assembled: ScopeAssemblyResult | None = None
    root = workspace_root(dict(workspace_state))
    paths = PlanningPaths(frozen.workspace_snapshot, root)

    def validate_candidate(context, tasks, reuse_facts):
        """新生成与中断恢复的任务共用结构检查和磁盘校验，错误回到当前单元重试。"""
        return validate_unit_candidate(context, tasks, reuse_facts) or paths.issues(tasks) or execution_issues(tasks)

    if generate_once is None:
        batch_prefixes: BatchPrefixes = {}

        async def active_generate_once(job, **kwargs) -> UnitGenerationAttemptResult:
            """为默认 Worker 显式绑定当前 PlanningRun 的内存 Frozen Store。"""

            return await generate_unit_candidate_once(
                job,
                frozen_contract_store=contract_store,
                formal_source_refs=frozen.formal_source_refs,
                batch_prefixes=batch_prefixes,
                workspace=root,
                **kwargs,
            )
    else:
        active_generate_once = generate_once

    async def regenerate_deterministic(current: UnitRunState) -> None:
        """在 model worker pool 外生成并提交当前 deterministic Candidate。"""

        if current.generation_strategy != "deterministic":
            raise ValueError("确定性生成回调只能接收 deterministic Unit。")
        identity = AttemptIdentity.allocate(planning_run_id=initial.planning_run_id, unit_id=current.unit_id,
                                            generation_round=current.generation_round, attempt_in_round=1)
        await controller.apply(UnitAttemptStarted(identity=identity, at=now()))
        if current.unit_id == BACKEND_AUTH_UNIT:
            payload = build_backend_auth_resource_candidate(requirements)
        elif current.unit_id.startswith("frontend:shared:"):
            payload = build_shared_module_candidate(
                current.unit_id, frozen.build_context["frontend_design_slices"][current.unit_id], requirements,
            )
        else:
            catalog = compile_frontend_resource_catalog(plain_json(frozen.project_plan.get("authorization_manifest", {})))
            payload = build_auth_guard_candidate(
                unit_id=current.unit_id, resource_catalog=catalog, fingerprint=resource_catalog_fingerprint(catalog),
                generation_requirements=requirements,
            )
        if payload is None:
            raise GenerationRequirementsError((ValidationIssue(
                code="PLANNING_DETERMINISTIC_CANDIDATE_MISSING", level="system", category="platform",
                retryable=False, unit_ids=(current.unit_id,), message="确定性生成 Unit 没有返回所需 Candidate。",
            ),))
        await controller.apply(UnitValidationStarted(identity=identity, at=now()))
        await controller.apply(CandidateReady(candidate=CandidateAttempt.from_generated_attempt(
            attempt=identity, input_fingerprint=initial.input_fingerprint, status="valid", tasks=payload["tasks"],
        ), at=now()))

    async def regenerate_round(units: tuple[UnitRunState, ...]) -> None:
        """把完整 pending 目标批次交给 FIFO Scheduler，并透传各 Unit Global feedback。"""

        pending = {
            unit_id
            for unit_id in controller.snapshot.planning_unit_ids
            if controller.snapshot.unit_states[unit_id].generation_status == "pending"
        }
        supplied = {unit.unit_id for unit in units}
        if supplied != pending:
            raise ValueError("Generation round 目标必须精确覆盖当前全部 pending Unit。")
        await scheduler.run_round(
            controller,
            contexts,
            policy,
            global_feedback_by_unit={
                unit.unit_id: unit.current_issues
                for unit in units
                if unit.generation_strategy == "model"
            },
            reuse_facts=frozen.reuse_facts,
            settings=settings,
            generate_once=active_generate_once,
            validate_candidate=validate_candidate,
            run_deterministic=regenerate_deterministic,
            now=now,
        )

    def recovery_candidates() -> Mapping[str, CandidateAttempt]:
        """运行恢复沿用原始指纹门禁，修订调用方已按新旧 Unit 合同筛选。"""

        if recovery_snapshot is None:
            return reusable_candidates or {}
        try:
            recovery = (
                PlanningInterruptionSnapshot.model_validate(recovery_snapshot)
                if isinstance(recovery_snapshot, PlanningInterruptionSnapshot)
                else PlanningRecoverySnapshot.model_validate(recovery_snapshot)
            )
        except Exception:
            # Service loader 已经做过一次校验；纯领域调用传入损坏 Snapshot 时也只
            # 放弃优化，不让 Recovery 数据把正常 Planning 变成失败。
            _LOGGER.warning("Ignoring invalid in-memory Planning Recovery Snapshot", exc_info=True)
            return {}
        current = controller.snapshot
        if (
            recovery.input_fingerprint != current.input_fingerprint
            or recovery.base_confirmed_plan_digest != current.base_confirmed_plan_digest
            or plain_json(recovery.build_execution_scope)
            != plain_json(current.build_execution_scope)
        ):
            _LOGGER.info(
                "Planning Recovery Snapshot is stale for planning_run_id=%s; using fresh generation",
                current.planning_run_id,
            )
            return {}
        return recovery.candidates_by_unit

    async def accept_recovered_candidates() -> None:
        """在首轮调度前按当前 Run/Context/Local Validator 接纳可复用 Candidate。"""

        current = controller.snapshot
        for unit_id, source_candidate in recovery_candidates().items():
            unit = current.unit_states.get(unit_id)
            if (
                unit is None
                or unit_id not in current.planning_unit_ids
                or unit.generation_strategy not in {"model", "deterministic"}
                or unit.generation_status != "pending"
            ):
                continue
            context = contexts.get(unit_id)
            if context is None:
                # deterministic 正常路径不需要 Context；Recovery 只有在能安全重建
                # 当前切片时才尝试，失败后交还既有 deterministic generation。
                try:
                    context = frozen.unit_context(
                        current,
                        requirements,
                        unit_id,
                        frozen_contract_store=contract_store,
                    )
                except Exception:
                    _LOGGER.warning(
                        "Skipping deterministic Recovery Candidate for unit_id=%s",
                        unit_id,
                        exc_info=True,
                    )
                    continue
            try:
                local_issues = validate_candidate(
                    context,
                    source_candidate.tasks,
                    frozen.reuse_facts,
                )
                if local_issues:
                    continue
                candidate = CandidateAttempt.from_recovered_candidate(
                    source_candidate=source_candidate,
                    planning_run_id=current.planning_run_id,
                    unit_id=unit_id,
                    generation_round=unit.generation_round,
                    input_fingerprint=current.input_fingerprint,
                )
            except Exception:
                # Recovery Context/Validator/DTO 异常只淘汰这个 source Candidate；
                # Controller.apply 在 try 外，持久化失败不会被误吞。
                _LOGGER.warning(
                    "Skipping invalid Recovery Candidate for unit_id=%s",
                    unit_id,
                    exc_info=True,
                )
                continue
            await controller.apply(
                RecoveredCandidateAccepted(candidate=candidate, at=now())
            )

    async def assemble_and_validate(snapshot: PlanningRun) -> GlobalRepairDecision:
        """在齐全 Barrier 后执行真实 append-only Assembly，并归因本 cycle 的完整失败。"""

        nonlocal assembled
        assembled = None
        await controller.apply(AssemblyStarted(at=now()))
        try:
            assembled = assemble_scope_build_task_plan(
                base_confirmed_plan=frozen.base_confirmed_plan, skeleton_plan=frozen.skeleton_plan,
                project_plan=frozen.project_plan,
                product_plan=frozen.formal_contract_inputs.product_plan.content,
                build_context=frozen.build_context,
                build_execution_scope=frozen.build_execution_scope,
                reuse_facts=frozen.reuse_facts, generation_requirements_by_unit=requirements.generation_requirements_by_unit,
                candidates_by_unit={key: snapshot.candidates[snapshot.unit_states[key].latest_candidate_id]
                                    for key in snapshot.planning_unit_ids},
            )
        except ScopeAssemblyError as exc:
            return _attribute(snapshot, frozen, exc.issues)
        await controller.apply(GlobalValidationStarted(at=now()))
        review = [assembled.assembled_plan["task_registry"][key] for key in assembled.review_task_ids]
        issues = (_compiled_issues(assembled) or paths.issues(review, assembled=True)
                  or execution_issues(review, project=frozen.project_plan))
        return _attribute(snapshot, frozen, issues, assembled)

    try:
        await controller.apply(GenerationStarted(at=now()))
        await accept_recovered_candidates()
        await regenerate_round(tuple(
            controller.snapshot.unit_states[key]
            for key in initial.planning_unit_ids
            if controller.snapshot.unit_states[key].generation_status == "pending"
        ))
        decision = await run_global_repair_loop(
            controller, validate_global=assemble_and_validate,
            regenerate_round=regenerate_round, now=now,
        )
    except asyncio.CancelledError:
        # Scheduler 已收口生成期取消；此处幂等覆盖 Assembly/Global 等其他 await 边界。
        await controller.cancel(at=now())
        raise
    except (
        UnitGenerationInfrastructureError,
        UnitGenerationPlatformError,
        UnitGenerationFatalError,
    ) as exc:
        raise DagPlanningError((controller.snapshot.failure,), controller.snapshot) from exc
    except GenerationRequirementsError as exc:
        await controller.apply(RunFailed(issue=exc.issues[0], at=now()))
        raise DagPlanningError(exc.issues, controller.snapshot) from exc
    if decision.issues or controller.snapshot.status != "active":
        raise DagPlanningError(decision.issues, controller.snapshot)
    if assembled is None:
        raise RuntimeError("Global success 未产生完整 Assembly 结果。")
    # 全局校验成功即离开 validating，进入写 Pending 的唯一阶段标记；
    # Pending 文件由调用方在同一 Run 上落盘，Run 不会自行写文件。
    await controller.apply(PendingPersistenceStarted(at=now()))
    return ValidatedAssembledPlan(assembly=assembled, planning_run=controller.snapshot, generation_requirements=requirements)

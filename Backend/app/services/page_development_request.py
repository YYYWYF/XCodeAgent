"""页面操作从项目文件创建新的执行输入，不使用原会话或 checkpoint 续接。"""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.build_task_repair import MAX_BUILD_TASK_ADVICE_LENGTH
from app.services.application_lifecycle import load_application_lifecycle
from app.services.build_context_resolver import resolve_confirmation_context
from app.services.legacy_page_restart import start_legacy_page_round
from app.services.page_development_files import (
    page_build_record, page_development_flow, page_generation_candidates, page_pending_plan, page_scope,
)
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.workspace.task_documents import load_confirmed_build_task_plan


def release_page_execution(workspace: str, page_id: str, api_contract_id: str | None = None) -> None:
    """只释放已真实退出的同页旧占用；项目文件中的成果和草稿继续保留。"""
    from app.protocols.workflow.run_control import workflow_run_registry
    from app.services.application_lifecycle import end_workbench_execution
    lifecycle = load_application_lifecycle(workspace)
    live = set(workflow_run_registry.workspace_active_runs(workspace))
    for run_id, execution in list(lifecycle.active_executions.items()) if lifecycle else []:
        if (execution.scope == ("endpoint" if api_contract_id else "page")
                and execution.target_id == page_id
                and (not api_contract_id or (execution.development_target
                     and execution.development_target.api_contract_id == api_contract_id))
                and run_id not in live):
            end_workbench_execution(workspace, run_id=run_id, missing_ok=True)


class ArtifactDevelopmentTarget(BaseModel):
    """页面与接口使用互斥的完整身份，禁止半个接口身份或跨类型混用。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    pageId: str | None = Field(default=None, min_length=1, max_length=256)
    apiContractId: str | None = Field(default=None, min_length=1, max_length=256)
    endpointId: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def validate_target(self):
        """请求必须指向一个页面，或同时指定接口分组和接口 ID。"""
        if not ((self.pageId and not self.apiContractId and not self.endpointId)
                or (not self.pageId and self.apiContractId and self.endpointId)):
            raise ValueError("请指定唯一页面，或完整的 API Contract 与接口 ID。")
        return self


class PageDevelopmentRequest(ArtifactDevelopmentTarget):
    """只接受动作和明确产物身份；确认和放弃绑定用户实际看到的草稿。"""
    action: Literal["delete", "restart", "generate", "continue_generation", "continue_build", "retry_task", "retry_failed_tasks", "verify", "unit_test", "confirm", "regenerate", "revise", "abandon", "redevelop"]
    deletionDigest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    confirmRelatedDeletion: bool = Field(default=False, strict=True)
    revisionInstruction: str | None = Field(default=None, max_length=3000)
    planningRunId: str | None = None
    draftDigest: str | None = None
    taskId: str | None = Field(default=None, min_length=1)
    sourceRunId: str | None = Field(default=None, min_length=1)
    retryAdvice: str | None = Field(default=None, max_length=MAX_BUILD_TASK_ADVICE_LENGTH)
    reviewVerificationId: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    verificationDecision: Literal["run", "skip"] | None = None
    unitTestDecision: Literal["run", "skip"] | None = None

    @model_validator(mode="after")
    def validate_revision(self):
        """修改必须绑定用户眼前的版本，其他操作不接收修改要求。"""
        if (self.action == "delete") != bool(self.deletionDigest) or (self.confirmRelatedDeletion and self.action != "delete"):
            raise ValueError("删除必须单独提交当前预览的确认信息。")
        if self.action == "revise":
            if not self.planningRunId or not self.draftDigest or not (self.revisionInstruction or "").strip():
                raise ValueError("请提供当前任务计划身份及修改要求。")
        elif self.revisionInstruction is not None:
            raise ValueError("只有修改任务计划时可提交修改要求。")
        return self

    @model_validator(mode="after")
    def validate_retry(self):
        """单项重试和功能重验绑定眼前执行，建议不得用于批量、跳过或人工核对。"""
        allowed_advice = self.action == "retry_task" or (
            self.action == "verify" and self.verificationDecision == "run" and not self.reviewVerificationId
        )
        if self.retryAdvice is not None and not allowed_advice:
            raise ValueError("只有单任务重试或重新执行功能验收可以提交建议。")
        if self.action == "retry_task":
            if not self.taskId or not self.sourceRunId:
                raise ValueError("任务重试需要任务 ID 和来源执行 ID。")
        elif self.action == "retry_failed_tasks":
            if not self.sourceRunId or self.taskId is not None:
                raise ValueError("批量重试需要来源执行 ID，且不能指定单个任务。")
        elif self.action == "redevelop" and self.taskId is None:
            # 仅失败诊断引导的重新规划绑定来源执行，后面按当前概览再次校验。
            return self
        elif self.taskId is not None or self.sourceRunId is not None:
            raise ValueError("当前动作不接受任务重试字段。")
        return self

    @model_validator(mode="after")
    def validate_decisions(self):
        """验收选择、核对已有报告和单测选择是独立动作，不能互相代替。"""
        if self.action == "verify":
            if not self.pageId:
                raise ValueError("功能验收仅适用于页面。")
            if bool(self.reviewVerificationId) == bool(self.verificationDecision):
                raise ValueError("请选择是否执行功能验收，或单独核对已有报告。")
        elif self.reviewVerificationId or self.verificationDecision:
            raise ValueError("功能验收选择和报告标识只能用于功能验收。")
        if self.unitTestDecision is not None and self.action != "unit_test":
            raise ValueError("单元测试选择只能用于单元测试操作。")
        return self


def _verification_retry_guidance(request: PageDevelopmentRequest, flow: dict, execution: dict):
    """只为失败重验或已有报告的重新验收准备建议，首次运行和人工核对保持原流程。"""
    if not (request.retryAdvice or "").strip():
        return None
    has_report = flow.get("status") == "blocked" and isinstance(flow.get("verification"), dict)
    if flow.get("status") != "failed" and not has_report:
        raise ValueError("只有功能验收失败或已有报告的重新验收可以提交建议。")
    from app.services.retry_guidance import prepare_retry_guidance
    return prepare_retry_guidance(
        "feature_verification", request.retryAdvice,
        flow.get("failureReason") or (execution.get("progress") or {}).get("error"),
    )


def page_development_inputs(workspace: str, raw: dict) -> tuple[str, dict]:
    """重新读取当前成果后选择入口，并准备仅本次运行可用的单任务建议。"""
    request = PageDevelopmentRequest.model_validate(raw)
    root = Path(workspace).expanduser().resolve()
    from app.protocols.workflow.run_control import workflow_run_registry
    if workflow_run_registry.workspace_active_runs(str(root)):
        raise ValueError("当前应用正在执行任务，请等待停止或完成后再开发其他页面或 API。")
    from app.branding import WORKSPACE_ARTIFACT_DIR
    frontend_only = is_frontend_only_workspace(root)
    if frontend_only and (request.endpointId or request.apiContractId):
        raise ValueError("纯前端模式仅支持开发页面，不支持开发后端接口。")
    target_id = request.pageId or request.endpointId
    contract_id = request.apiContractId
    from app.services.development_change_snapshot import read_change_snapshot
    from app.services.development_deletion import is_deletion
    scope = page_scope(target_id, contract_id)
    fields = {"selectedPageId": request.pageId or "", "selected_endpoint_id": request.endpointId or "",
              "selected_api_contract_id": contract_id or "", "build_execution_scope": scope}
    deleting = is_deletion(read_change_snapshot(root) or {}, target_id, contract_id)
    if deleting != (request.action == "delete"):
        raise ValueError("当前产物的操作与本轮删除范围不符，请刷新应用产物。")
    if deleting:
        # 指定删除节点，禁止先进入映射、生成任务或重置单测。节点在工作区锁内复核预览。
        return ("delete_development_endpoint" if contract_id else "delete_development_page"), {
            **fields, "deletion_digest": request.deletionDigest,
            "confirm_related_deletion": request.confirmRelatedDeletion}
    if request.pageId:
        from app.workspace.plan_documents import load_project_plan_json
        product = load_project_plan_json(root / WORKSPACE_ARTIFACT_DIR / "specs/product.json")
        if sum(page.get("pageId") == target_id for page in product.get("pages", []) if isinstance(page, dict)) != 1:
            raise ValueError("当前产品规划中没有唯一对应的页面。")
    else:
        from app.services.endpoint_artifact_overview import current_endpoint
        current_endpoint(root, contract_id, target_id)
    lifecycle = load_application_lifecycle(root)
    progress = (lifecycle.development_artifacts.endpoints.get(contract_id, {}).get(target_id)
                if contract_id else lifecycle.development_artifacts.pages.get(target_id)) if lifecycle else None
    state = {"workspace": str(root), "build_execution_scope": scope}
    if request.action == "restart":
        from app.services.build_restart import restart_build_state_fields
        from app.graph.nodes.tasks import clear_planning_projection
        from app.services.build_task_plan_lifecycle import abandon_pending_build_task_plan
        from app.services.development_stage_status import update_development_stage_status
        from app.domain.development_artifacts import DevelopmentArtifactTarget
        from app.workspace.legacy_planning import legacy_product
        from app.workspace.task_documents import load_pending_build_task_plan, validate_pending_self_digest
        # 常驻入口明确从头开始；通过原写入器放弃当前草稿，不把旧确认或中断候选带入新流程。
        pending = load_pending_build_task_plan(state)
        if pending is not None:
            identity = validate_pending_self_digest(pending)
            if dict(identity.build_execution_scope) != scope and legacy_product(root / WORKSPACE_ARTIFACT_DIR):
                raise ValueError("其他开发目标还有待确认的任务，请先确认或放弃该计划。")
            abandoned = abandon_pending_build_task_plan(state,
                planning_run_id=identity.planning_run_id, draft_digest=identity.draft_digest)
            if abandoned.status not in {"abandoned", "already_abandoned"} or abandoned.errors:
                raise ValueError("；".join(abandoned.errors) or "当前任务计划未能放弃。")
        start_legacy_page_round(root, target_id, contract_id)
        update_development_stage_status(root, (DevelopmentArtifactTarget(type="endpoint", apiContractId=contract_id, endpointId=target_id)
             if contract_id else DevelopmentArtifactTarget(type="page", pageId=target_id)),
            prerequisite_status="passed" if frontend_only else "pending", unit_test_status="pending")
        restart_entry = "inspect_workspace" if frontend_only else "api_design_readiness_gate"
        return restart_entry, {**restart_build_state_fields(), **clear_planning_projection(), **fields}
    flow = page_development_flow(root, target_id,
        progress.model_dump(by_alias=True) if progress else None, lifecycle, contract_id)
    # 只按节点已保存的真实检查结论选择生成入口；纯前端模式无需后端字段映射，直接进入工作区扫描。
    generation_entry = (
        "inspect_workspace"
        if frontend_only or (progress and progress.prerequisite_status == "passed")
        else "api_design_readiness_gate"
    )
    from app.services.development_stage_status import reset_development_unit_test
    if request.action in {"confirm", "regenerate", "abandon", "revise"}:
        pending = page_pending_plan(root, target_id, contract_id)
        if not pending:
            raise ValueError("该产物已无待确认计划，请刷新页面。")
        _, identity = pending
        if request.planningRunId != identity.planning_run_id or request.draftDigest != identity.draft_digest:
            raise ValueError("待确认计划已变化，请重新查看后操作。")
        if request.action == "revise":
            if flow.get("status") != "awaiting_confirmation" or flow["confirmation"].get("errors"):
                raise ValueError("当前计划已不适用，请刷新后重新生成任务。")
            return "inspect_workspace", {**fields, "build_task_plan_confirmation": {
                "mode": "build_task_plan_confirmation", "action": "revise",
                "planning_run_id": identity.planning_run_id, "draft_digest": identity.draft_digest,
                "instruction": request.revisionInstruction.strip()}}
        if request.action in {"regenerate", "abandon"}:
            from app.services.build_task_plan_lifecycle import abandon_pending_build_task_plan
            result = abandon_pending_build_task_plan(state,
                planning_run_id=identity.planning_run_id, draft_digest=identity.draft_digest)
            if result.status not in {"abandoned", "already_abandoned"} or result.errors:
                raise ValueError("；".join(result.errors) or "当前任务计划未能放弃。")
            if request.action == "regenerate":
                start_legacy_page_round(root, target_id, contract_id)
                reset_development_unit_test(root, scope)
            return ("" if request.action == "abandon" else generation_entry), fields
        return "build", {**fields, "build_task_plan_confirmation": {
            "mode": "build_task_plan_confirmation", "action": "confirm",
            "planning_run_id": identity.planning_run_id, "draft_digest": identity.draft_digest}}
    if request.action == "continue_generation":
        if flow.get("action") != "continue_generation":
            raise ValueError("没有可复用的生成成果，请刷新页面后重新生成。")
        saved = page_generation_candidates(root, target_id, contract_id)
        return "inspect_workspace", {**fields, "retry_source_run_id": saved.source_workflow_run_id}
    if request.action in {"continue_build", "retry_task", "retry_failed_tasks", "verify", "unit_test"}:
        task_retry = request.action in {"retry_task", "retry_failed_tasks"}
        expected_action = "continue_build" if task_retry else request.action
        if flow.get("action") != expected_action:
            raise ValueError("当前计划已失效或开发状态已变化，请刷新页面后操作。")
        if request.action in {"continue_build", "retry_task", "retry_failed_tasks"}:
            # 文件入口创建新 Run，必须重建当前正式设计，任务进度不携带规划上下文。
            fields.update(resolve_confirmation_context(root, scope))
        record = page_build_record(root, target_id, contract_id, current_only=True)
        if record:
            execution, bound = record
            if task_retry:
                from app.services.build_task_retry_queue import prepare_build_task_retry_advice, resolve_task_retry_ids
                if execution["execution_run_id"] != request.sourceRunId:
                    raise ValueError("任务已有新的执行结果，请刷新后重试。")
                # 批量不传 taskId，复用原批量重试的资格、范围裁剪与确认门。
                retry_state = {**fields, **(execution.get("progress") or {}), "build_task_plan": bound}
                selected = resolve_task_retry_ids(retry_state, request.taskId)
                text = (request.retryAdvice or "").strip()
                advice = prepare_build_task_retry_advice(retry_state, request.taskId, text) if request.taskId and text else None
                return "build", {**fields, "build_task_plan": load_confirmed_build_task_plan(root),
                    "retry_source_run_id": request.sourceRunId, "build_retry_task_ids": sorted(selected),
                    **({"build_task_retry_advice": advice} if advice else {})}
            if request.action in {"verify", "unit_test"}:
                # 重验和人工核对也会直接进入单测，必须恢复本页 Build 使用的原计划与结果。
                restored = {key: value for key, value in (execution.get("progress") or {}).items()
                            if key != "active_run_id"}
                completed = {**restored, **fields, "build_task_plan": bound,
                             "retry_source_run_id": execution["execution_run_id"]}
                if request.action == "verify":
                    if request.verificationDecision == "skip" and flow.get("status") not in {"pending", "failed"}:
                        raise ValueError("已有验收结论，请核对当前报告后再继续。")
                    if request.reviewVerificationId and (flow.get("status") != "blocked"
                            or flow["verification"]["id"] != request.reviewVerificationId):
                        raise ValueError("验收结果已变化，请刷新后重新核对。")
                    guidance = _verification_retry_guidance(request, flow, execution)
                    return "feature_verification", {**completed,
                        "verification_decision": request.verificationDecision or "",
                        "review_verification_id": request.reviewVerificationId or "",
                        "unit_test_decision": "", "unit_test_gate_passed": False,
                        **({"retry_guidance": guidance} if guidance else {})}
                unit_status = progress.unit_test_status if progress else "pending"
                passed = unit_status in {"completed", "skipped"}
                if passed and request.unitTestDecision is not None:
                    raise ValueError("当前产物已完成单测选择，请刷新后完成开发。")
                return "test_phase_confirmation" if passed else "unit_test", {**completed,
                    "unit_test_gate_passed": passed,
                    "unit_test_decision": ("skip" if unit_status == "skipped" else "run") if passed
                    else request.unitTestDecision or ""}
            return "build", {**fields, "build_task_plan": load_confirmed_build_task_plan(root),
                "retry_source_run_id": execution["execution_run_id"]}
        if task_retry or request.action == "verify":
            raise ValueError("任务执行结果不存在，请刷新后操作。")
        return "build", {**fields, "build_task_plan": load_confirmed_build_task_plan(root)}
    if request.action == "generate" and (flow.get("failureOrigin") or flow.get("action") not in {"generate", None}):
        raise ValueError("该产物已有任务成果，请使用当前产物提供的操作。")
    if request.action == "redevelop" and flow.get("action") != "redevelop":
        raise ValueError("开发状态已变化，请刷新后使用当前可用操作。")
    if request.action == "redevelop" and (flow.get("failureOrigin") or request.sourceRunId):
        from app.services.build_failure_diagnosis import replanning_guidance
        from app.services.build_scheduler import resolve_execution_slice
        record = page_build_record(root, target_id, contract_id, current_only=True)
        if (flow.get("failureOrigin") != "task_plan" or not record
                or not request.sourceRunId or request.sourceRunId != record[0]["execution_run_id"]):
            raise ValueError("任务已有新的执行结果，请刷新后重新生成。")
        # 新规划不复用失败候选，不改变已写入的业务源码，补充要求仅传给本轮模型。
        execution, bound = record
        selected = resolve_execution_slice(build_task_plan=bound, tasks=execution["progress"]["tasks"],
                                           build_execution_scope=scope)["tasks"]
        fields["retry_guidance"] = replanning_guidance(selected, flow["failureReason"])
    start_legacy_page_round(root, target_id, contract_id)
    reset_development_unit_test(root, scope)
    return generation_entry, fields


def confirm_page_development_plan(state: dict) -> dict:
    """在页面动作边界确认眼前草稿，成功后直接交给 Build，不执行任何生成节点。"""
    from app.graph.nodes.task_planning_adapter import _assemble_planning_context, _project_confirm_result
    from app.services.build_restart import refresh_build_workspace
    from app.services.build_task_plan_lifecycle import confirm_pending_build_task_plan
    from app.services.stage_artifacts import load_stage_artifacts

    action = state["build_task_plan_confirmation"]
    # 只复用确定性资料读取，不把源码资料准备作为 Graph 前置步骤，也不调用规划模型。
    current = {**state, **load_stage_artifacts(state, "prepare_build_tasks")}
    current, _ = refresh_build_workspace(current)
    context = _assemble_planning_context(current, use_pending_design=True)
    if isinstance(context, dict):
        clarification = context.get("clarification") or {}
        raise ValueError(clarification.get("message") or context.get("message") or "当前任务计划无法确认，请刷新页面。")
    result = confirm_pending_build_task_plan(current,
        planning_run_id=action["planning_run_id"], draft_digest=action["draft_digest"],
        current_inputs=context.inputs.sequential_inputs(), page_artifact_confirmation=True)
    if result.status not in {"confirmed", "already_confirmed"} or result.confirmed_plan is None:
        # 确认不授权替用户重新生成；原草稿保留，让页面提供明确的重新生成入口。
        raise ValueError("；".join(result.errors) or "任务计划已不再适用，请刷新页面并重新生成任务。")
    return {**current, **_project_confirm_result(result, state=current, context=context),
            "phase": "build", "status": "running", "timeline": []}

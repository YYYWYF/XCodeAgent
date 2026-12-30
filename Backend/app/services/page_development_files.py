"""只读页面与 API 开发的现有项目文件；不读取聊天、checkpoint 或恢复数据库。"""

from collections.abc import Iterator
from functools import cached_property
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.build_failure_diagnosis import recovery_flow
from app.services.build_plan_content import same_build_plan
from app.services.build_context_resolver import resolve_confirmation_context
from app.services.build_scheduler import resolve_execution_slice
from app.services.legacy_page_restart import page_restart
from app.services.task_input_freshness import task_covers_current_input
from app.services.stage_execution_artifacts import _result_candidates, _read_result_object, _file_digest
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.workspace.planning_run_documents import load_planning_run
from app.workspace.planning_interruption_documents import PlanningInterruptionSnapshot, planning_interruption_path
from app.workspace.task_documents import (
    build_run_task_plan_json_path, build_task_plan_sha256,
    load_build_task_plan_json, load_confirmed_build_task_plan,
    load_pending_build_task_plan, validate_pending_self_digest,
)


def page_scope(page_id: str, api_contract_id: str | None = None) -> dict[str, str]:
    """用页面或接口的完整稳定身份构造开发范围，不借用当前浏览会话。"""
    return ({"type": "endpoint", "targetId": page_id, "apiContractId": api_contract_id}
            if api_contract_id else {"type": "page", "targetId": page_id})


def page_unit_report(workspace: Path, page_id: str, plan: dict, api_contract_id: str | None = None) -> dict | None:
    """只读取绑定当前页面或接口的原 Build 计划与当前源码的单测报告。"""
    report = _read_result_object(workspace / WORKSPACE_ARTIFACT_DIR / "reports/unit-test-report.json")
    context = (report or {}).get("artifact_context") or {}
    files = context.get("files")
    if (not report or context.get("build_execution_scope") != page_scope(page_id, api_contract_id)
            or context.get("plan_sha256") != build_task_plan_sha256(plan)
            or not isinstance(files, dict)
            or not all(value and _file_digest(workspace, path) == value for path, value in files.items())):
        return None
    return report


TargetKey = tuple[str | None, str]


def _latest_build_records(workspace: Path, targets: set[TargetKey], *,
                          current_only: bool = True) -> Iterator[tuple[TargetKey, dict]]:
    """一次扫描各目标的最新执行，遇到未完成记录也不能继续借用更早的成功结果。"""
    pending = set(targets)
    excluded: dict[TargetKey, frozenset[str]] = {}
    for path in _result_candidates(workspace / WORKSPACE_ARTIFACT_DIR / "plans/build-runs"):
        record = _read_result_object(path)
        if not record:
            continue
        scope = record.get("build_execution_scope")
        page_id = scope.get("targetId") if isinstance(scope, dict) else None
        contract = scope.get("apiContractId") if isinstance(scope, dict) else None
        if not isinstance(page_id, str) or (contract is not None and not isinstance(contract, str)):
            continue
        key = (contract, page_id)
        if key not in pending or scope != page_scope(page_id, contract):
            continue
        if current_only:
            if key not in excluded:
                try:
                    restart = page_restart(workspace, page_id, contract)
                except (OSError, ValueError):
                    # 单项记录不可读时不借用旧执行，也不能让其他页面丢失进度。
                    pending.remove(key)
                    continue
                excluded[key] = restart.build_run_ids if restart else frozenset()
            if record.get("build_run_id") in excluded[key]:
                continue
        pending.remove(key)
        yield key, record
        if not pending:
            break


def _bound_build_plan(workspace: Path, record: dict) -> dict:
    """读取与本次执行绑定的不可变计划，不相信旧绝对路径。"""
    try:
        path = build_run_task_plan_json_path({"workspace": str(workspace)}, record.get("build_run_id"))
        plan = load_build_task_plan_json(path)
        if build_task_plan_sha256(plan) != record.get("build_run_plan_sha256"):
            raise ValueError("计划摘要不匹配。")
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError("页面 Build 使用的计划副本无法读取。") from exc
    return plan


class OutlineFiles:
    """仅在一次目录读取内共享项目文件，避免为每个页面和接口重新扫描执行记录。"""

    def __init__(self, workspace: Path, targets: set[TargetKey], *, current_only: bool = True):
        """目录只看当前轮次，固定随页完成的接口凭据时才允许查找上轮原始记录。"""
        self.workspace = workspace
        self.targets = targets
        self.current_only = current_only

    @cached_property
    def records(self) -> dict[TargetKey, dict]:
        """按完整身份分别保留最新执行，页面和不同分组的同名接口互不覆盖。"""
        return dict(_latest_build_records(self.workspace, self.targets, current_only=self.current_only))

    @cached_property
    def formal(self) -> dict | None:
        """本次读取共用同一份正式计划。"""
        return load_confirmed_build_task_plan(self.workspace)

    @cached_property
    def pending(self) -> tuple[dict, Any] | None:
        """只校验一次草稿摘要，再按草稿范围匹配产物。"""
        plan = load_pending_build_task_plan({"workspace": str(self.workspace)})
        return (plan, validate_pending_self_digest(plan)) if plan is not None else None

    @cached_property
    def planning(self) -> dict | None:
        """只读取一次当前生成任务的中间进度。"""
        return load_planning_run({"workspace": str(self.workspace)})

    @cached_property
    def legacy_targets(self) -> set[TargetKey]:
        """仅对已确认的旧 JSON 规划中的页面和接口展示历史步骤，整批目录只解析一次。"""
        from app.workspace.legacy_planning import legacy_product
        from app.workspace.prd_documents import read_prd
        from app.workspace.technical_plan_documents import read_technical

        root = self.workspace / WORKSPACE_ARTIFACT_DIR
        if not legacy_product(root):
            return set()
        technical = read_technical(root / "plans/technical-plan.json")
        if not technical.legacy_digest or technical.plan.get("confirmation_status") != "confirmed":
            return set()
        product = read_prd(root, max_file_bytes=16 * 1024 * 1024)
        pages = {p["pageId"] for p in product.plan["pages"]} & {p["pageId"] for p in technical.plan["pages"]}
        targets: set[TargetKey] = {(None, page_id) for page_id in pages}
        targets.update((group["id"], endpoint["id"]) for group in technical.plan["api_contracts"]
                       for endpoint in group["endpoints"])
        return targets


def page_build_record(workspace: Path, page_id: str, api_contract_id: str | None = None,
                      *, outline: OutlineFiles | None = None, current_only: bool = False) -> tuple[dict, dict] | None:
    """当前开发只读本轮执行，接口历史归属和变更比较仍可取原始完成证据。"""
    key = (api_contract_id, page_id)
    records = outline.records if outline else dict(_latest_build_records(workspace, {key}, current_only=current_only))
    record = records.get(key)
    return (record, _bound_build_plan(workspace, record)) if record else None


def completed_page_builds(workspace: Path, page_ids: set[str]) -> dict[str, str]:
    """按执行记录从新到旧返回有效的页面 Build ID，单测与整页完成状态不参与判断。"""
    completed = {}
    for (_, page_id), record in _latest_build_records(workspace, {(None, key) for key in page_ids}):
        if (record.get("execution_stage") != "finalized" or not record.get("build_run_id")
                or ((record.get("progress") or {}).get("build_summary") or {}).get("status") != "completed"):
            continue
        try:
            bound = _bound_build_plan(workspace, record)
            if not page_plan_covers_current_input(workspace, page_id, bound):
                continue
        except (OSError, ValueError):
            # 关联页面缺少有效的当前成果时，暂缓依赖它的功能，不回溯旧的成功记录。
            continue
        completed[page_id] = record["build_run_id"]
    return completed


def page_generation_candidates(workspace: Path, page_id: str, api_contract_id: str | None = None,
                               *, outline: OutlineFiles | None = None) -> PlanningInterruptionSnapshot | None:
    """只有当前规划真正保存的有效候选才提供继续生成，文件里的 active 不表示仍运行。"""
    state = {"workspace": str(workspace)}
    projection = outline.planning if outline else load_planning_run(state)
    if not projection or projection.get("build_execution_scope") != page_scope(page_id, api_contract_id):
        return None
    restart = page_restart(workspace, page_id, api_contract_id)
    if restart and projection["planning_run_id"] == restart.planning_run_id:
        return None
    path = planning_interruption_path(state, projection["workflow_run_id"])
    if not path.is_file():
        return None
    saved = PlanningInterruptionSnapshot.model_validate_json(path.read_text(encoding="utf-8"))
    if (saved.source_planning_run_id != projection["planning_run_id"]
            or saved.source_revision != projection["revision"]
            or saved.build_execution_scope != page_scope(page_id, api_contract_id)
            or not saved.candidates_by_unit
            or projection.get("status") not in {"active", "validated"}):
        return None
    return saved


def page_pending_plan(workspace: Path, page_id: str, api_contract_id: str | None = None,
                      *, outline: OutlineFiles | None = None) -> tuple[dict, Any] | None:
    """从唯一真实草稿读取目标产物计划，不要求原会话或本机执行索引存在。"""
    pending = (outline or OutlineFiles(workspace, {(api_contract_id, page_id)})).pending
    return pending if pending and dict(pending[1].build_execution_scope) == page_scope(page_id, api_contract_id) else None


def page_plan_covers_current_input(workspace: Path, page_id: str, plan: dict, api_contract_id: str | None = None) -> bool:
    """复用原任务覆盖规则判断本页计划是否仍适用，不用旧变更提示代替当前任务结论。"""
    context = resolve_confirmation_context(workspace, page_scope(page_id, api_contract_id))
    tasks = resolve_execution_slice(
        build_task_plan=plan, tasks=list(plan["task_registry"].values()),
        build_execution_scope=page_scope(page_id, api_contract_id),
    )["tasks"]
    # 只看本页实际会执行的任务，其他页面和 JSON 排版、运行进度不影响结果。
    return bool(tasks) and all(task_covers_current_input(
        task, context["project_plan"], context["build_context"],
    ) for task in tasks)


def page_development_flow(workspace: Path, page_id: str, progress: dict | None, lifecycle: Any,
                          api_contract_id: str | None = None, *, outline: OutlineFiles | None = None) -> dict:
    """按已保存成果返回只读步骤和操作；运行中状态只能由本次内存流覆盖。"""
    scope = page_scope(page_id, api_contract_id)
    prerequisite = (progress or {}).get("prerequisiteStatus", "pending")
    if prerequisite in {"blocked", "failed"}:
        # 本轮前置受阻必须保留处理入口，旧任务和首次完成事实不能遮住当前缺项。
        return {"stage": "prerequisites", "status": prerequisite, "action": "generate"}
    # 首次完成事实保留；用户从头开发重置单测后，本轮不能继续冒充已经结束。
    complete = bool(progress and progress.get("initialDevelopmentStatus") == "completed"
                    and progress.get("unitTestStatus") in {"completed", "skipped"})
    if complete and progress.get("changeStatus") not in {"changed", "unavailable"}:
        # 完整流程已结束时只展示完成事实，不再读取或比较后来替换的计划。
        result = {"stage": "completed", "status": "completed", "action": None}
        if not api_contract_id and not outline:
            from app.services.feature_verification import SkippedVerification, current_verification
            report = current_verification(workspace, page_id)
            if isinstance(report, SkippedVerification):
                result["verificationSkipped"] = True
            elif report and report.ready():
                from app.services.feature_unit_evidence import with_unit_evidence
                result["verification"] = with_unit_evidence(workspace, report)
        return result
    pending = page_pending_plan(workspace, page_id, api_contract_id, outline=outline)
    if pending:
        from app.services.planning_refresh_recovery import _pending_confirmation
        plan, identity = pending
        current = page_plan_covers_current_input(workspace, page_id, plan, api_contract_id)
        step = {"stage": "planning", "status": "awaiting_confirmation" if current else "needs_regeneration",
                "action": "confirm" if current else "regenerate"}
        if outline:
            return step
        confirmation = _pending_confirmation(str(workspace), plan, identity)
        binding = plan.get("frontend_design_binding") or {}
        if binding.get("storage") == "content_addressed":
            confirmation["frontendDesignDigest"] = binding["digest"]
        if plan.get("revision"):
            confirmation["taskPlan"]["revision"] = plan["revision"]["summary"]
        # 页面动作只消费草稿身份，不把原会话归属作为请求字段传回。
        confirmation["draftIdentity"] = {"planningRunId": identity.planning_run_id,
                                         "draftDigest": identity.draft_digest}
        return {**step, "confirmation": confirmation}
    marker = lifecycle.extensions.get("planningResultLifecycle", {}) if lifecycle else {}
    restart = page_restart(workspace, page_id, api_contract_id)
    record = page_build_record(workspace, page_id, api_contract_id, outline=outline, current_only=True) if not complete else None
    build_complete = bool(record and record[0].get("execution_stage") == "finalized"
                          and ((record[0].get("progress") or {}).get("build_summary") or {}).get("status") == "completed")
    try:
        formal = outline.formal if outline else load_confirmed_build_task_plan(workspace)
    except (OSError, ValueError):
        if not complete and not build_complete:
            raise
        formal = None
    candidates = page_generation_candidates(workspace, page_id, api_contract_id, outline=outline)
    confirmed_from = (formal or {}).get("confirmed_from") or {}
    if (candidates and candidates.source_planning_run_id != confirmed_from.get("planning_run_id")
            and candidates.source_planning_run_id != marker.get("planningRunId")):
        return {"stage": "planning", "status": "partial", "action": "continue_generation",
                "completedUnits": len(candidates.candidates_by_unit)}
    abandoned = (marker.get("status") == "abandoned" and marker.get("buildExecutionScope") == scope
                 and marker.get("baseConfirmedPlanDigest") == (build_task_plan_sha256(formal) if formal else None))
    if abandoned and not (restart and prerequisite == "pending"):
        return {"stage": "planning", "status": "pending", "action": "generate"}
    # 旧正式计划继续用于草稿基线核对，但不能变成新一轮已经确认的待执行任务。
    if restart and formal and restart.replaces(formal):
        formal = None
    if complete and progress.get("changeStatus") == "unavailable":
        return {"stage": "prerequisites", "status": "pending", "action": "redevelop"}
    # 页面验收和接口单测都从原执行继续。核对它实际使用的计划，不能拿后来别的目标的计划代替。
    plan = formal if formal and formal.get("build_execution_scope") == scope else None
    if record:
        plan = record[1]
    if plan and not page_plan_covers_current_input(workspace, page_id, plan, api_contract_id):
        return {"stage": "planning", "status": "needs_regeneration", "action": "redevelop"}
    if complete:
        return {"stage": "completed", "status": "completed",
                "action": "redevelop" if progress.get("changeStatus") == "changed" else None}
    if record:
        execution, bound = record
        saved = execution.get("progress") or {}
        summary = saved.get("build_summary") or {}
        if build_complete:
            unit_status = (progress or {}).get("unitTestStatus", "pending")
            if not api_contract_id:
                from app.services.feature_verification import verification_flow
                return verification_flow(workspace, page_id, execution["build_run_id"], unit_status)
            return {"stage": "unit_test", "status": "passed" if unit_status == "completed"
                    else unit_status, "action": "unit_test"}
        if not formal or not same_build_plan(bound, formal):
            return {"stage": "planning", "status": "invalid_plan", "action": "redevelop"}
        selected = resolve_execution_slice(build_task_plan=bound, tasks=saved.get("tasks", []),
                                           build_execution_scope=scope)["tasks"]
        failed = [task for task in selected if task.get("status") == "failed"]
        if recovery := recovery_flow(saved, failed):
            return recovery
        finalization_error = summary.get("finalization_error")
        # 任务错误保留在各自任务行；收尾失败单独归属代码步骤，不把已完成任务改成失败。
        reason = (f"{len(failed)} 个任务失败：" + "、".join(str(task.get("title") or task["id"]) for task in failed)
                  + "。请在下方任务列表查看原因并处理。") if failed else (
                      f"代码任务已完成，开发收尾失败：{finalization_error}" if finalization_error else "")
        return {"stage": "build", "status": "failed" if failed or finalization_error else "paused",
                "action": "continue_build", "failureReason": reason}
    if formal and formal.get("build_execution_scope") == scope:
        return {"stage": "build", "status": "ready", "action": "continue_build"}
    # 纯前端页面无需后端字段映射前置门禁，默认直接进入任务规划生成步骤。
    if prerequisite == "passed" or (is_frontend_only_workspace(workspace) and not api_contract_id):
        return {"stage": "planning", "status": "pending", "action": "generate"}
    return {"stage": "prerequisites", "status": prerequisite, "action": "generate"}


def completed_page_build(state: dict, node: str) -> tuple[dict, dict] | None:
    """单测只消费该产物已完成 Build 的文件结果，不受其他产物替换正式计划影响。"""
    if node not in {"unit_test", "unit_test_repair", "test_phase_confirmation"}:
        return None
    scope = state.get("build_execution_scope") or {}
    if scope.get("type") not in {"page", "endpoint"} or not state.get("workspace"):
        return None
    saved = page_build_record(Path(state["workspace"]).resolve(), scope.get("targetId"), scope.get("apiContractId"),
                              current_only=True)
    if saved:
        record, plan = saved
        progress = record.get("progress") or {}
        if record.get("execution_stage") == "finalized" and (progress.get("build_summary") or {}).get("status") == "completed":
            from app.services.build_scheduler import resolve_execution_slice
            # 执行切片是可重算的内存投影；复用原调度器从已保存任务恢复，不增加落盘状态。
            return plan, {**{key: value for key, value in progress.items() if key != "active_run_id"},
                # 完成确认和实际 Build 可以属于不同的运行，登记时必须使用落盘的执行身份。
                "completed_build_execution_id": record.get("execution_run_id"),
                "build_run_id": record["build_run_id"], "build_run_plan_sha256": record["build_run_plan_sha256"],
                "build_execution_slice": resolve_execution_slice(build_task_plan=plan,
                    tasks=progress.get("tasks") or [], build_execution_scope=scope)}
    return None

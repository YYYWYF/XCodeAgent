"""旧版纯 JSON 页面或接口的只读进度。历史结果不参与开发请求、确认或重试校验。"""

from datetime import datetime
from typing import Literal

from app.domain.development_artifacts import DevelopmentArtifactProgress
from app.services.build_plan_content import same_build_plan
from app.services.build_scheduler import resolve_execution_slice
from app.services.development_completion_evidence import completed_endpoint_tasks
from app.services.legacy_page_restart import page_restart
from app.services.page_development_files import (
    OutlineFiles, page_build_record, page_pending_plan, page_scope, page_unit_report,
)


def _unit_result(files: OutlineFiles, page_id: str, plan: dict, completed_at: datetime,
                 api_contract_id: str | None) -> Literal["completed", "skipped", "unconfirmed"] | None:
    """按原计划、目标、源码及时间核对报告，全部跳过的报告不能显示成单测通过。"""
    report = page_unit_report(files.workspace, page_id, plan, api_contract_id)
    if not report:
        return None
    generated_at = datetime.fromisoformat(report["generated_at"])
    if report.get("passed") is not True or generated_at > completed_at:
        # 同一份计划还有失败或更晚的测试时，不能让原完成记录覆盖本轮进度。
        return "unconfirmed"
    checks = report.get("checks")
    if (not report["artifact_context"]["files"] or not isinstance(checks, list) or not checks
            or generated_at < datetime.fromisoformat(plan["confirmed_at"])
            or not all(isinstance(item, dict) and item.get("passed") is True
                       and isinstance(item.get("skipped"), bool) for item in checks)):
        return None
    return "skipped" if all(item["skipped"] for item in checks) else "completed"


def _previous_result(files: OutlineFiles, page_id: str, progress: DevelopmentArtifactProgress | None,
                     api_contract_id: str | None) -> dict | None:
    """只看当前目标最新草稿或执行，后来的开发不能借用之前的完成登记。"""
    if page_pending_plan(files.workspace, page_id, api_contract_id, outline=files):
        return {"stage": "planning", "status": "awaiting_confirmation"}
    saved = page_build_record(files.workspace, page_id, api_contract_id, outline=files)
    scope = page_scope(page_id, api_contract_id)
    formal = files.formal
    if formal and formal.get("build_execution_scope") == scope and (not saved or not same_build_plan(saved[1], formal)):
        return {"stage": "build", "status": "ready"}
    if not saved:
        return None
    record, plan = saved
    run = record.get("progress") or {}
    if (plan.get("confirmation_status") != "confirmed" or plan.get("build_execution_scope") != scope
            or run.get("build_execution_scope") != scope or run.get("build_run_id") != record.get("build_run_id")
            or run.get("build_run_plan_sha256") != record.get("build_run_plan_sha256")):
        return None
    summary = run.get("build_summary") or {}
    runtime = run.get("tasks") or []
    selected = resolve_execution_slice(build_task_plan=plan, tasks=runtime, build_execution_scope=scope)
    tasks = selected["tasks"]
    if not tasks:
        return None
    failed = (summary.get("status") == "failed" or summary.get("finalization_error")
              or any(task.get("status") == "failed" for task in tasks))
    if failed or record.get("execution_stage") != "finalized" or summary.get("status") != "completed":
        return {"stage": "build", "status": "failed" if failed else "paused"}
    # 独立接口也要核对原计划要求的每项交付，不能仅凭整次执行的成功摘要显示已完成。
    if api_contract_id and (api_contract_id, page_id) not in completed_endpoint_tasks(plan, runtime, selected["task_ids"]):
        return None
    built = {"stage": "build", "status": "completed"}
    if (not progress or progress.initial_development_status != "completed" or progress.last_completed_build
            or not progress.completed_at or progress.unit_test_status != "pending"
            or progress.prerequisite_status != "pending"
            or record.get("thread_id") != (progress.last_completed_thread_id or progress.completed_thread_id)
            or datetime.fromisoformat(plan["confirmed_at"]) > progress.completed_at):
        return built
    result = _unit_result(files, page_id, plan, progress.completed_at, api_contract_id)
    # 新版重存旧生命周期时会补齐 pending。已有明确字段时，必须另有同轮报告才能认定旧版完成。
    if result == "unconfirmed" or (result is None and "unit_test_status" in progress.model_fields_set):
        return built
    return {"stage": "completed", "status": "completed", **({"unitTestStatus": result} if result else {})}


def legacy_page_flow(files: OutlineFiles, page_id: str, progress: DevelopmentArtifactProgress | None,
                     flow: dict, api_contract_id: str | None = None) -> dict:
    """保留新待办及检查结果。仅缺少新版步骤的旧页面或接口可显示历史完成。"""
    blocked = flow["stage"] == "prerequisites" and flow["status"] == "blocked"
    outdated = flow["status"] in {"needs_regeneration", "invalid_plan"} and not flow.get("failureOrigin")
    waiting = (progress and progress.initial_development_status == "completed"
               and flow["stage"] in {"feature_verification", "unit_test"} and flow["status"] == "pending"
               and not flow.get("verification") and not flow.get("verificationSkipped"))
    if not (blocked or outdated or waiting):
        return flow
    try:
        if (api_contract_id, page_id) not in files.legacy_targets or page_restart(files.workspace, page_id, api_contract_id):
            return flow
        previous = _previous_result(files, page_id, progress, api_contract_id)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # 旧报告不完整时保留当前诊断与操作，不把历史推测当成新的开发依据。
        return flow
    if not previous:
        return flow
    if (previous["stage"] == "completed" and not outdated and progress and progress.change_status == "unchanged"):
        return {"stage": "completed", "status": "completed", "action": None, "legacyProgress": previous}
    if blocked or outdated:
        return {**flow, "legacyProgress": previous}
    return flow

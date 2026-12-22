"""工作流异常与开发、测试、审查、验收节点本次返回的失败事实。"""

import logging

from app.error_reporting import sender
from app.error_reporting.actions import request_state
from app.error_reporting.design import capture_identity, report
from app.error_reporting.diagnostics import merge_error_details, preview_errors, validation_errors
from app.services.build_task_waiting import awaiting_build_task_retry
from app.services.workflow_failure_message import workflow_failure_message

logger = logging.getLogger("uvicorn.error")


def _mapping(value) -> dict:
    """只展开节点约定的字典字段。"""
    return value if isinstance(value, dict) else {}


def _page_id(state: dict):
    """只将当前页面开发目标作为页面身份，接口和实体 ID 不混入 pageId。"""
    scope = _mapping(state.get("build_execution_scope"))
    return scope.get("targetId") if scope.get("type") == "page" else None


def report_authorization_failure(root, task, message: str | None) -> None:
    """仅从后台权限任务新写入的失败状态采集，不读取查询或恢复快照。"""
    if not sender.enabled():
        return
    context = capture_identity({"workspace": str(root)}, None)
    report(context, "builtin-authorization", action=task.stage, code=task.failureCategory,
           generation_id=task.generation, message=message or task.failureCategory)


def report_failure(state: dict, payload: dict, node: str | None, *, thread_id: str, run_id: str,
                   exc: Exception, message: str, code, evidence, gate_blocked: bool) -> None:
    """沿用运行时的异常分类和失败节点，入参失败时从请求补齐身份。"""
    if not sender.enabled():
        return
    identity = request_state(payload, {})
    identity.update({key: state[key] for key in identity if state.get(key)})
    identity["lifecycle"] = state.get("lifecycle")
    if identity.get("workflow_scope") == "application_planning" and node == "api_design_readiness_gate":
        node = None
    context = capture_identity(identity, "test_phase_confirmation" if gate_blocked else node,
                               thread_id=thread_id, run_id=run_id)
    report(context, "workflow.test_entry.blocked" if gate_blocked else "workflow.run.failed",
           exc=exc, message=message, code=code, evidence=evidence, action=state.get("workflow_action"),
           page_id=_page_id(state))


def _failed_tasks(update: dict) -> list[dict]:
    """优先取本轮执行切片，旧任务列表只在节点未提供切片时使用。"""
    tasks = _mapping(update.get("build_execution_slice")).get("tasks")
    if not isinstance(tasks, list):
        tasks = update.get("tasks")
    if not isinstance(tasks, list):
        return []
    return [task for task in tasks if isinstance(task, dict) and task.get("status") == "failed"]


def _build_errors(state: dict, update: dict, summary: dict) -> list[str]:
    """部分任务重试时保留再次失败的任务，跳过未执行且原因未变化的旧失败。"""
    retried = [*(summary.get("retry_task_ids") or []), *(summary.get("recovery_task_ids") or [])]
    previous = {task.get("id"): task for task in _failed_tasks(state)} if summary.get("retry_requested") else {}
    # 构建结果按任务累计。只补充当前切片失败任务对应的最新结果，避免带入别的页面。
    results = {item["task_id"]: item for item in update.get("build_results") or []
               if isinstance(item, dict) and isinstance(item.get("task_id"), str)}
    details = []
    for task in _failed_tasks(update):
        key = task.get("id")
        old = previous.get(key)
        if old and key not in retried and all(old.get(k) == task.get(k) for k in ("failure_category", "failure_reason")):
            continue
        result = results.get(key, {})
        if result.get("status") != "failed":
            result = {}
        category = task.get("failure_category") or result.get("failure_category")
        reasons = merge_error_details([task.get("failure_reason"), result.get("failure_reason"),
                                       result.get("error_message"), result.get("message"), result.get("summary")])
        fields = [key, category, *(reasons or [task["status"]])]
        details.append(" | ".join(str(v) for v in fields if v))
    return details


def _check_errors(checks) -> list[str]:
    """仅提取未通过检查的定位信息，保留实际证据。"""
    details = []
    for item in checks if isinstance(checks, list) else []:
        if not isinstance(item, dict) or item.get("skipped"):
            continue
        if item.get("passed") is not False and item.get("status") != "failed":
            continue
        fields = (item.get("id") or item.get("task_id") or item.get("taskId"), item.get("name"),
                  item.get("failure_category") or item.get("failureCategory"),
                  item.get("failure_reason") or item.get("failureReason") or item.get("message") or item.get("summary"),
                  item.get("evidence"))
        detail = " | ".join(v for v in fields if isinstance(v, str) and v)
        if detail:
            details.append(detail)
    return details


def pending_update(previous: tuple[dict, str, dict] | None, state: dict, node: str,
                   update: dict) -> tuple[dict, str, dict] | None:
    """保留本轮最后的失败或等待，后续自动修复进入执行或完成时清除。"""
    if not sender.enabled():
        return None
    if "status" not in update:
        # 仅刷新进度或其他字段时，工作流仍处于原状态。
        return previous
    if node == "handle_failure" and previous and previous[2].get("status") == "failed":
        # 汇总沿用最初的失败节点和任务细节，原节点缺少说明时保留汇总给出的原因。
        before, failed_node, failure = previous
        if not failure.get("error") and not failure.get("message"):
            failure = {**failure, "message": update.get("error") or update.get("message")}
        return before, failed_node, failure
    if update.get("status") not in ("failed", "requires_user_input"):
        return None
    # 后续 stream_state.update 会覆盖本轮之前的任务列表，保留浅拷贝用于判断哪些任务实际重试。
    return state.copy(), node, update


def report_update(state: dict, node: str, update: dict, *, thread_id: str, run_id: str) -> None:
    """按终态节点的增量和合并前的状态提取本轮失败，排除允许继续执行的降级结果。"""
    if not sender.enabled() or node == "workflow_entry":
        return
    try:
        status = update.get("status")
        summary = _mapping(update.get("build_summary")) if node == "build" else {}
        retry = node == "build" and awaiting_build_task_retry(update)
        bootstrap = _mapping(update.get(node + "_result")) if node in (
            "authorization_bootstrap", "builtin_authorization_bootstrap"
        ) else {}
        page_id = _page_id(update) if update.get("build_execution_scope") else _page_id(state)
        clarification = _mapping(update.get("clarification"))
        if status == "requires_user_input" and not retry:
            # 正常确认、暂停及用户决策不含错误。DAG 前置校验会带具体错误列表。
            if node != "prepare_build_tasks" or not clarification.get("errors"):
                return
            details = merge_error_details((str(item) for item in clarification["errors"] if item),
                                          validation_errors(clarification.get("issues")))
            report(capture_identity(state, node, thread_id=thread_id, run_id=run_id),
                   "clarification.errors", errors=details,
                   message=clarification.get("message"), code=clarification.get("code"), page_id=page_id)
            return
        # 权限初始化子结果失败但节点仍为 completed 时，Studio 会继续 Build。
        if status != "failed" and not retry:
            return

        message = update.get("error") or update.get("message")
        source = "workflow.run.failed"
        details = []
        code = None
        if node == "build":
            if retry:
                source = "build_summary"
            details = _build_errors(state, update, summary)
            message = summary.get("finalization_error") or summary.get("retry_message") or message
            if not message and not details:
                message = workflow_failure_message(update)
        elif node in ("integration_test", "unit_test"):
            unit = node == "unit_test"
            details = _check_errors(update.get("unit_test_results" if unit else "test_results"))
            plan = _mapping(update.get("unit_test_repair_task_plan" if unit else "repair_task_plan"))
            message = message or plan.get("reason")
            if plan.get("reason") and plan["reason"] != message:
                details.append(plan["reason"])
        elif node in ("unit_test_repair", "small_task_repair"):
            # 局部修复返回累计列表，只取本轮追加的结果。
            results = update.get("small_task_results") or []
            previous = state.get("small_task_results") or []
            if previous and results[:len(previous)] == previous:
                results = results[len(previous):]
            details = _check_errors(results)
        elif node == "code_review":
            details = _check_errors(update.get("code_review_build_results"))
            repair_failure = _mapping(update.get("code_review_repair_result")).get("failure")
            message = update.get("error") or repair_failure or message
            if repair_failure and repair_failure != message:
                details.append(repair_failure)
        elif bootstrap:
            source = node + "_result"
            code = bootstrap.get("failure_category")
            message = bootstrap.get("message") or message or code
        elif node in ("acceptance", "launch_project"):
            node = update.get("phase") or node
            launch = _mapping(update.get("launch_result"))
            message = message or launch.get("message")
            if launch.get("status") == "failed":
                details = preview_errors(launch)
        elif node == "handle_failure":
            node = state.get("phase") or node
        if not message and not details:
            return
        report(capture_identity(state, node, thread_id=thread_id, run_id=run_id), source,
               message=message, errors=details, code=code, action=state.get("workflow_action"), page_id=page_id)
    except Exception as exc:
        logger.warning("studio_error_update_failed node=%s errorType=%s", node, type(exc).__name__)

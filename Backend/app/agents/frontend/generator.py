from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any
from langgraph.errors import NodeCancelledError

from app.agents.frontend.execution_scope import (
    FrontendTaskExecutionScope,
)
from app.agents.frontend.model_context import INITIAL_TASKS_ID
from app.agents.frontend.scoped_prompt import scoped_generation_parts
from app.agents.frontend.project_plan_context import FrontendTaskProjectionError
from app.agents.frontend.retry_guard import FrontendTaskRetryExhausted
from app.agents.frontend.task_packet import PAGE, SHARED, STATIC, frontend_task_packet, task_kind
from app.agents.frontend.static_prompt import _frontend_generation_prompt
from app.agents.frontend.trace import frontend_agent_trace
from app.agents.frontend.invocation_observation import record_frontend_invocation
from app.agents.invocation_result import AgentInvocationResult
from app.agents.tool_activity_stream import (
    ToolActivityCallback,
    invoke_agent_with_tool_activity,
)
from app.observability.build_instrumentation import bind_agent_tasks, record_prompt
from app.config import Settings
from app.services.build_invocation_failure import classify_invocation_failure, invocation_failure_report
from app.services.run_workers import is_run_cancelled_error
from app.services.build_result_coordinator import create_agent_task_results
from app.services.build_task_retry_queue import build_task_retry_advice_prompt


def _scoped_generation_prompt(packets: list[dict]) -> str:
    """在原拼装边界登记初始注入，执行指引和正式事实分别复用。"""
    instructions, tasks = scoped_generation_parts(packets)
    prompt = instructions + "前端任务包\n" + tasks
    record_prompt(prompt, task_context=tasks)
    return prompt


def _task_failure(task: dict, reason: str, category: str) -> dict:
    """使用现有任务结果字段报告平台准备或步骤协议失败。"""
    return {"task_id": task["id"], "owner": task.get("owner"), "status": "failed",
            "failure_category": category, "failure_reason": reason, "agent_note": reason}


def _invoke_live_frontend_agent(
    *,
    project_plan: dict[str, Any],
    build_task_plan: dict[str, Any],
    tasks: list[dict[str, Any]],
    workspace: str | None,
    selected_skill_names: list[str] | None,
    page_template: dict[str, Any] | None = None,
    ui_designs: dict[str, Any] | None = None,
    on_tool_activity: ToolActivityCallback | None = None,
    scope: FrontendTaskExecutionScope | None = None,
) -> str | AgentInvocationResult:
    """使用本次工作流的技能白名单调用前端 Deep Agent。"""

    # 延迟创建可确保 Agent 的工作区和技能权限只属于本次运行。
    from app.agents import create_agent_bundle

    bundle = create_agent_bundle(workspace, selected_skill_names)
    agent = bundle.frontend_build_factory(scope) if scope else bundle.frontend
    if scope:
        # 在可信构造边界绑定逐任务建议，恢复时不切割批次自由文本。
        scope.model_retry_advice = {task["id"]: build_task_retry_advice_prompt([task]) for task in tasks}
    payload = {
        "messages": [
            {
                "role": "user",
                **({"id": INITIAL_TASKS_ID} if scope else {}),
                "content": (_scoped_generation_prompt(scope.packets) if scope else _frontend_generation_prompt(
                    project_plan=project_plan,
                    build_task_plan=build_task_plan,
                    tasks=tasks,
                    page_template=page_template,
                    ui_designs=ui_designs,
                )) + build_task_retry_advice_prompt(tasks),
            }
        ]
    }
    with bind_agent_tasks(tasks), frontend_agent_trace(workspace=workspace, tasks=tasks) as trace:
        if scope and trace:
            scope.trace = trace.frontend_event
        result = invoke_agent_with_tool_activity(
            agent, payload,
            workspace=workspace,
            on_tool_activity=on_tool_activity,
            config={"callbacks": [trace]} if trace is not None else None,
            return_result=scope is not None,
        )
        if isinstance(result, AgentInvocationResult):
            result.current_step = (scope.step or None) if not scope.task_level else None
            result.current_task_id = scope.current["id"] if scope.current else None
            record_frontend_invocation(result, scope, trace, tasks)
        return result


def generate_frontend_with_deep_agent(
    *,
    project_plan: dict[str, Any],
    build_task_plan: dict[str, Any],
    tasks: list[dict[str, Any]],
    workspace: str | None = None,
    selected_skill_names: list[str] | None = None,
    page_template: dict[str, Any] | None = None,
    ui_designs: dict[str, Any] | None = None,
    template_page_id: str | None = None,
    api_recovery: dict[str, str] | None = None,
    on_tool_activity: ToolActivityCallback | None = None,
) -> list[dict[str, Any]]:
    """通过带技能白名单的 Frontend Deep Agent 执行已批准任务。"""

    if not tasks:
        return []

    settings = Settings.from_env()
    results = {}
    static_tasks, scoped_tasks, packets = [], [], []
    for task in tasks:
        kind = task_kind(task)
        if kind == STATIC:
            static_tasks.append(task)
            continue
        try:
            if not workspace:
                raise FrontendTaskProjectionError(task.get("id"), "workspace", "missing_workspace")
            packet = frontend_task_packet(
                project_plan, build_task_plan, task, ui_designs=ui_designs,
                page_template=page_template, template_page_id=template_page_id,
                workspace=workspace,
            )
        except FrontendTaskProjectionError as exc:
            results[task["id"]] = _task_failure(task, str(exc), "runner_protocol_error")
            continue
        scoped_tasks.append(task)
        packets.append(packet)

    # 静态模块与受控任务分开调用，避免静态工作区授权进入受控 Agent。
    # 轻量模块独占一次调用，确保步骤工具不可见且授权不会混入后续任务。
    groups = []
    for task, packet in zip(scoped_tasks, packets, strict=True):
        # 连续页面沿用原批次，公共模块和 API 各自隔离工具集合。
        if packet["kind"] == PAGE and groups and task_kind(groups[-1][0][-1]) == PAGE:
            groups[-1][0].append(task)
            groups[-1][1].packets.append(packet)
        else:
            groups.append(([task], FrontendTaskExecutionScope(workspace, [packet])))
    groups.append((static_tasks, None))
    for group, group_scope in groups:
        if not group:
            continue
        page_scope = group_scope if group_scope and not group_scope.task_level else None
        if group_scope and api_recovery:
            group_scope.api_recovery_digest = api_recovery.get(group[0]["id"])
        interrupted = False
        try:
            with group_scope.task_context() if group_scope else nullcontext():
                agent_note = _invoke_live_frontend_agent(
                    project_plan=project_plan, build_task_plan=build_task_plan, tasks=group,
                    workspace=workspace, selected_skill_names=selected_skill_names,
                    page_template=page_template, ui_designs=ui_designs,
                    on_tool_activity=on_tool_activity, scope=group_scope,
                )
        except FrontendTaskRetryExhausted:
            if group_scope is None or not group_scope.retry.termination:
                raise
            agent_note = ""
        except Exception as exc:
            if (not page_scope or not page_scope.completed_reports or isinstance(exc, NodeCancelledError)
                    or is_run_cancelled_error(exc)):
                raise
            # 单页异常仍交由外层处理；批次中已有的正式回执继续参加外层验收。
            interrupted = True
            agent_note = ""
        invocation_result = agent_note if isinstance(agent_note, AgentInvocationResult) else None
        if invocation_result:
            agent_note = invocation_result.text
        if page_scope:
            agent_note = _page_task_reports(group, page_scope, invocation_result, interrupted=interrupted)
        elif group_scope and group_scope.retry.termination:
            agent_note = _terminated_task_reports(group, group_scope)
        reports = create_agent_task_results(
            group, agent_note,
            executed_by={
                "agent": "frontend-generation-agent", "mode": "live", "model": settings.model_name,
                "source": "frontend_deep_agent", "requiredSkillsLoaded": list(selected_skill_names or []),
            },
            require_structured=True,
            strict_schema=group_scope is not None,
            invocation_result=None if page_scope else invocation_result,
        )
        for task, report in zip(group, reports, strict=True):
            # 创建归属仅来自平台排他写入，不能采用模型自报的文件摘要。
            report.pop("api_creation", None)
            if group_scope and group_scope.api_creation:
                report["api_creation"] = group_scope.api_creation
            if invocation_result and report["status"] == "failed":
                report["failure_detail"] = {"execution": {
                    "current_step": invocation_result.current_step
                    if task["id"] == invocation_result.current_task_id else None,
                    "code_changes_verified": False,
                }}
            results[task["id"]] = report
    return [results[task["id"]] for task in tasks]


def _page_task_reports(tasks, scope, invocation_result, *, interrupted=False) -> str:
    """按派发顺序使用正式回执，其余任务只根据可信终止信息生成失败。"""
    if scope.retry.termination:
        return _terminated_task_reports(tasks, scope)
    failure = classify_invocation_failure(invocation_result)
    reports = []
    for task in tasks:
        report = scope.completed_reports.get(task["id"])
        if report is None:
            if failure:
                report = invocation_failure_report(task, invocation_result, failure)
            elif interrupted:
                report = _failed_report(task, "runner_crash", "前端批次意外终止，本任务未取得正式回执。")
            else:
                report = _failed_report(task, "runner_protocol_error", "页面任务未提交有效的第四步正式回执。")
        reports.append(report)
    return json.dumps({"task_results": reports}, ensure_ascii=False)


def _failed_report(task, category, reason):
    """构造可通过现有严格 Schema 的平台失败报告。"""
    return {"task_id": task["id"], "status": "failed", "summary": reason,
            "failure_category": category, "failure_reason": reason}


def _terminated_task_reports(tasks: list[dict], scope: FrontendTaskExecutionScope) -> str:
    """保留正式回执，未完成任务按当前任务及后续任务分别报告。"""
    termination = scope.retry.termination
    reports = []
    for task in tasks:
        report = scope.completed_reports.get(task["id"])
        if report is None:
            if task["id"] == termination["task_id"]:
                report = _failed_report(task, "tool_error", termination["reason"])
            else:
                report = _failed_report(task, "runner_crash", "前端调用已终止，本任务未取得正式回执，等待显式重试。")
        reports.append(report)
    return json.dumps({"task_results": reports}, ensure_ascii=False)

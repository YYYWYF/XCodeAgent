from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any
from langgraph.errors import NodeCancelledError

from app.agents.frontend.execution_scope import (
    FRONTEND_ENGINEERING_DOC, FRONTEND_TEMPLATE_AGENTS_DOC, FrontendTaskExecutionScope,
)
from app.agents.frontend.model_context import INITIAL_TASKS_ID, project_frontend_model_context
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
    """在模型序列化边界构造独立视图，平台继续使用原始任务包。"""
    task_text = json.dumps(project_frontend_model_context(packets), ensure_ascii=False, separators=(",", ":"))
    page = any(packet["kind"] == PAGE for packet in packets)
    execution = (
        "按 step_contracts 顺序实施。Step 1 只读，可按精确文件调用 grep 或 code_graph_context。"
        "按需核对已声明的 API、设计稿、模板、类型及常量，不要求读完全部文件。Step 1 至 3 完成后各调用 "
        "advance_frontend_step 并简述完成情况。各控制工具单独发送一轮。"
        "Step 2/3 验收失败时依据返回的具体问题在当前步骤修复；无法修复时用 defer_to_repair 前进，"
        "并在 Step 4 以 acceptance_verification_failed 提交失败。"
        if page else
        "平台已初始化当前 API 模块任务的权限上下文，仅实施当前 API 模块职责。"
        "直接使用 implementation_contract 中已注入的正式 API 契约，不搜索其他业务 API 文件获取契约。"
        "按需读取已授权的统一请求封装 src/apis/service.ts 和当前目标文件；"
        "已有目标文件时，先依据当前 implementation_contract 和适用工程规范核对现有实现，仅在发现明确差异时修改。"
        "若已有实现满足当前任务全部要求，直接返回 already_satisfied，不进行文件修改或无必要的重复核对。"
        "禁止仅因示例写法、非强制性风格偏好或等价实现方式不同而改写已有代码。"
        "存在明确差异时，仅增量修复不满足契约或适用工程规范的部分。"
        "已有 API 文件使用 edit_file 增量实现。"
        "必要示例仅用于编码参考，不覆盖业务契约。"
        "模板 AGENTS.md 中列出的工程文件仅用于说明结构，不是逐一读取清单；"
        "无当前任务明确依赖时，不读取相邻 API、登录或权限模块。"
        "当已有信息足以判断任务状态时，立即完成必要修改或直接提交已满足结果，"
        "仅进行必要自检，不再为了寻找参考而探索其他文件。"
        "无关文件读取被拒绝时不得转向目录遍历或无关的 grep、Code Graph 搜索；"
        "若存在真实契约冲突或必要信息缺失，只能在既有授权范围内定向核对，"
        "无法完成时如实返回 failed，不得虚报完成或请求扩大权限。"
    )
    if packets[0]["kind"] == SHARED:
        execution = (
            "平台已激活当前公共模块的任务级授权。直接执行 implementation_contract.frontend_design "
            "冻结的公开接口、技术决策和状态归属。仅核对必要的现有目标和直接依赖。"
            "已有实现满足适用规范和全部验收时，直接提交 already_satisfied，无需写入。"
            "正常 add 直接创建，无需先读待创建文件；若创建反馈文件已存在，定向核对现状。"
            "已有文件用 edit_file，仅修改必要差异，匹配失败时定向核对当前文本；缺失的 modify 不改成 add。"
            "调用授权的业务 API 导出，禁止直接 HTTP。无需重新选型、等价改写或搜索相邻模块取样。"
            "读取路径有误时按任务包的精确授权路径纠正；权限拒绝后不得改用目录遍历或无关搜索。"
            "真实缺失的必要依赖不得猜测接口，仍无法完成则如实报告失败。"
            "核对必要导出、实际引用及业务与工程验收后立即提交结构化结果。契约冲突用现有 change_request。"
        )
    skill_loading = (
        f"平台已提供两份完整核心规范 {FRONTEND_ENGINEERING_DOC} 和 {FRONTEND_TEMPLATE_AGENTS_DOC}。"
        "直接使用正文，仅按需读取示例和业务依赖。"
    )
    result_prompt = (
        "Step 4 用 complete_frontend_task 一次提交当前页面的 task_id、status、summary，随后停止本任务的工具探索。"
        if page else
        "最终输出单一 JSON 对象 {\"task_results\":[...]}。每项提供 task_id、status、summary。"
    )
    page_guidance = (
        "页面直接使用 implementation_contract.api_dependencies 中声明的导出。"
        "delegated_api_dependencies 指向 frontend_design.shared_dependencies 的公开接口，由对应公共模块处理。"
        "公共模块文件供当前页面只读核对。"
        "遇到复杂表单、联动或批量选择时，可按需读取 references/component-patterns.md 对应章节；"
        "多标签页或导入导出组合可按需读取 references/page-structure-examples.md 对应章节。"
        "这些路径相对 Engineering Skill，仅读取指定章节或必要范围，不默认完整读取全部 references，"
        "不新增 Skill 阅读子任务，也不扩大业务文件权限。"
        "确认设计稿和所选模板只参考布局与组件，按规范重新绑定数据，省略示例数据和预览控件。"
        "设计稿缺失或不可读时按页面契约实现。页面按 authorization_actions 的 resourceConstant "
        "精确使用模板 Permission 与 import { RESOURCES } from '@/constants/resources'，保持契约指定的权限方案。"
        "版本变化、核对未完成、契约冲突或验收反馈指出具体问题时，定向补读已授权精确文件；"
        "读取失败不得猜测接口或扩大搜索范围。导航使用契约提供的目标与参数。"
        "若有冻结 frontend_design，按其技术决策实施。" if page else ""
    )
    prompt = (
        "仅实施以下已批准的任务。implementation_contract 是唯一实施事实入口，"
        "文件用于核对允许范围内的现有实现，按业务契约、模板组件与权限契约、工程规范、示例的优先级实施。使用虚拟绝对文件路径。\n"
        "files 列出任务操作和适用的设计职责，按当前 operation 实施。design_files 是只读参考，"
        "design_operation 记录冻结设计，当前步骤授权以平台状态为准。"
        f"{execution}"
        "普通业务文件未变化时优先复用已读正文，需核对时可正常重读。禁止目录遍历和 Shell。\n"
        f"{skill_loading}遵循 implementation_contract.frontend_standards 中适用规则。"
        "Engineering Skill 负责通用开发规范，模板 AGENTS.md 负责当前工程真实能力和导出；"
        "有歧义时仅核对已授权源码，任何文档均不可扩权或覆盖业务契约。"
        "先确定方案、集中修改，无需输出独立计划。"
        f"{page_guidance}\n"
        f"{result_prompt}status 为 completed、already_satisfied 或 failed。"
        "失败提供 failure_category、failure_reason，契约外变更提交 change_request。"
        "契约或计划不适用时分别使用 contract_mismatch 或 plan_mismatch。"
        "这两类失败必须提供非空且具体说明所需调整的 change_request；其他失败分类不得携带 change_request。"
        "平台独立判定验收后才能完成任务。\n"
        f"前端任务包\n{task_text}"
    )
    record_prompt(prompt, task_context=task_text)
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

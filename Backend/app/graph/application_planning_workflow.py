from __future__ import annotations

from app.agents.model_business_context import observe_model_node

from app.branding import WORKSPACE_ARTIFACT_DIR

import asyncio
import logging
from pathlib import Path
from typing import Any

from langgraph.graph import END, START
from app.services.stage_artifacts import ArtifactStateGraph as StateGraph
from langgraph.config import get_stream_writer

from app.graph import nodes
from app.graph.application_planning_revision import (
    DESIGN_CHANGE_TARGET_NODES,
    analyze_design_intent,
    cleared_design_change_context,
    design_artifact_node_state,
    design_chat_response,
    design_node_update,
    is_design_change,
    prepare_ui_revision_state,
    route_design_chat_response,
    route_design_intent,
)
from app.graph.application_planning_interrupts import (
    planning_stage_entry,
    requirement_document_review,
    requirements_review,
    route_requirements_review,
    route_planning_stage_entry,
    route_technical_planning_review,
    technical_planning_review,
    ui_confirmation_review,
)
from app.graph.state import ProjectState
from app.persistence.checkpoints import workflow_checkpoint_db_path, workflow_checkpointer
from app.services.application_lifecycle import (
    ApplicationLifecycleConflictError,
)
from app.config import Settings
from app.services.template_reconcile.service import (
    TemplateReconcileService,
)
from app.services.template_reconcile.template_preparation import (
    template_preparation_projection_v2,
)
from app.services.application_planning_persistence import confirm_application_planning_artifacts
from app.services.development_change_snapshot import write_change_snapshot
from app.services.template_state import template_state_path

logger = logging.getLogger("uvicorn.error")
from app.services.workflow_reentry import workflow_entry
from app.graph.nodes.application_technical_planning import (
    technical_planning_begin,
    technical_planning_generate,
    technical_planning_commit,
    technical_planning_confirm,
)

def _route_start(state: ProjectState) -> str:
    """根据原创建规划 thread 的恢复点选择正常阶段或设计意图入口。"""

    resume_from = str(state.get("resume_from") or "").strip()
    if resume_from == "design_intent_analysis":
        return "design_intent_analysis"
    if resume_from == "template_reconcile":
        return "template_reconcile"
    resume_nodes = {
        "design_chat_response",
        "requirements", "requirements_review", "product_planning", "requirement_document_review",
        "ui_confirmation", "ui_confirmation_review", "planning_stage_entry",
        "technical_planning", "technical_planning_begin", "technical_planning_generate",
        "technical_planning_commit", "technical_planning_confirm", "technical_planning_review",
    }
    if resume_from == "product_planning" and not (state.get("application_planning_interaction") or {}).get("action"):
        # 产品索引由同一份正文派生，缺失或重试都从合并入口开始。
        return "requirements"
    if resume_from in resume_nodes:
        # 明确的业务节点直接重执行，不以 Lifecycle 阶段判断是否允许重试。
        return "technical_planning_begin" if resume_from == "technical_planning" else resume_from
    if resume_from:
        raise ApplicationLifecycleConflictError(
            f"application_planning 不支持恢复入口：{resume_from}"
        )
    # 没有恢复节点的是普通新输入；元数据里的旧进度不能拒绝本次请求。
    return "requirements"


def _route_requirements(state: ProjectState) -> str:
    """把所有未完成的需求输入挂起，需求草稿完成后才进入联合产品规划门。"""

    clarification = state.get("clarification")
    clarification = clarification if isinstance(clarification, dict) else {}
    requirement_spec = state.get("requirement_spec")
    confirmation_status = (
        str(requirement_spec.get("confirmation_status") or "")
        if isinstance(requirement_spec, dict)
        else ""
    )
    # 权限初始化等确定性问题也属于 RequirementSpec 的待回答状态。只按
    # ask_user_question 判断会让 Graph 越过 interrupt 直接运行 ProductPlan，
    # 从而同时破坏生命周期转换和前端可恢复确认卡。
    if (
        clarification.get("status") == "requires_user_input"
        and confirmation_status == "pending_user_input"
    ):
        return "requirements_review"
    return "product_planning"


def _route_product_planning(state: ProjectState) -> str:
    """联合需求文档未确认时进入原生审阅中断，否则进入 UI 设计。"""

    clarification = state.get("clarification")
    return "requirement_document_review" if isinstance(clarification, dict) and clarification.get("status") == "requires_user_input" else "ui_confirmation"


def _route_ui_confirmation(state: ProjectState) -> str:
    """UI设计稿未全部确认时继续审阅，否则停在独立计划阶段入口。"""

    clarification = state.get("clarification")
    return "ui_confirmation_review" if isinstance(clarification, dict) and clarification.get("status") == "requires_user_input" else "planning_stage_entry"


def _route_technical_planning(state: ProjectState) -> str:
    """TechnicalPlan 未确认时进入原生审阅中断，确认后转入独立收口阶段。"""

    clarification = state.get("clarification")
    if isinstance(clarification, dict) and clarification.get("status") == "requires_user_input":
        return "technical_planning_review"
    return "completed"


def _route_technical_planning_generate(state: ProjectState) -> str:
    """候选已生成时提交产物，否则回到 TechnicalPlan 原生审阅门。"""

    candidate = state.get("technical_plan_candidate")
    return "technical_planning_commit" if isinstance(candidate, dict) and candidate else "technical_planning_review"


def _route_technical_planning_confirm(state: ProjectState) -> str:
    """确认失败停在错误审阅，成功才进入模板收口或结束规划。"""

    clarification = state.get("clarification")
    if (
        state.get("status") == "requires_user_input"
        and isinstance(clarification, dict)
        and clarification.get("status") == "requires_user_input"
    ):
        return "technical_planning_review"
    return "completed"


def _route_technical_planning_commit(state: ProjectState) -> str:
    """提交失败重试返回原生成入口，正常提交仍进入正式确认门。"""

    return (
        "technical_planning_begin"
        if state.get("phase") == "technical_planning_begin"
        else "technical_planning_review"
    )


def _requirements(state: ProjectState) -> dict:
    """需求节点的进度和原生澄清只进入 Graph State，不更新生命周期。"""
    node_state = design_artifact_node_state(state, "requirements")
    return design_node_update(state, "requirements", nodes.requirements(node_state))


async def _ui_confirmation(state: ProjectState) -> dict:
    """沿用原 UI 生成和确认交互，由节点结果直接驱动显示。"""
    node_state = design_artifact_node_state(state, "ui_confirmation")
    if (
        is_design_change(state)
        and state.get("design_change_generation_target") == "ui_confirmation"
        and state.get("design_change_target") == "ui_confirmation"
        and not node_state.get("application_planning_interaction")
    ):
        # 只有直接修订 UI 才构造调整动作；下游交接的游标不授权重放上游原文。
        node_state = prepare_ui_revision_state(node_state)
    return design_node_update(state, "ui_confirmation", await nodes.ui_confirmation(node_state))


def _product_planning(state: ProjectState) -> dict:
    """生成联合需求文档，保留原生确认结果而不投影回生命周期。"""
    node_state = design_artifact_node_state(state, "product_planning")
    return design_node_update(state, "product_planning", nodes.product_planning(node_state))


def _technical_planning(state: ProjectState) -> dict:
    """技术规划的生成和确认直接返回节点事实，确认后沿原模板入口收口。"""
    node_state = design_artifact_node_state(state, "technical_planning")
    update = nodes.project_planning(node_state)
    if update.get("status") != "completed":
        return design_node_update(state, "technical_planning", update)
    merged = {**node_state, **update}
    confirmation = confirm_application_planning_artifacts(merged)
    write_change_snapshot(_workspace(state), technical_plan=merged.get("technical_plan") or {},
        product_plan=merged.get("product_plan") or {}, change_id=state.get("change_id") or None)
    return {**design_node_update(state, "technical_planning", {
        **update, "application_planning_confirmation": confirmation,
        "template_reconcile_pending": template_state_path(_workspace(state)).is_file(),
        "template_start_pending": True,
        "application_planning_interaction": {}, "revision_continuation": {},
    }), **cleared_design_change_context()}


def _reconcile_confirmed_revision(state: ProjectState) -> dict:
    """根据已确认文档更新模板，执行结果保留在本 Thread 而不更新生命周期。"""
    workspace = _workspace(state)
    _template_reconcile_progress(workspace, "正在根据已确认的技术规划更新模板能力。")
    _reconcile_revision_template_capabilities(workspace)
    continuation = {}
    revision = dict(state.get("formal_revision") or {})
    if revision:
        from app.services.revision_continuation_handoff import revision_continuation
        continuation = revision_continuation(state)
    return {**design_node_update(state, "template_reconcile", {
        "phase": "template_reconcile", "status": "completed", "template_reconcile_pending": False,
        "template_start_pending": False,
        "template_preparation": template_preparation_projection_v2(workspace),
        "application_planning_interaction": {},
        "revision_continuation": continuation,
        "application_planning_confirmation": state.get("application_planning_confirmation") or confirm_application_planning_artifacts(state),
    }), **cleared_design_change_context()}


def _template_reconcile_progress(workspace: str, message: str) -> None:
    """向 AG-UI 发布模板更新进度，避免二次修改期间沿用技术规划运行帧。"""

    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer(
        {
            "type": "template_reconcile.progress",
            "node_name": "template_reconcile",
            "message": message,
            "template_preparation": template_preparation_projection_v2(workspace),
        }
    )










def _clarification_mode(update: dict) -> str:
    """安全提取节点的待交互模式。"""

    clarification = update.get("clarification")
    return str(clarification.get("mode") or "") if isinstance(clarification, dict) else ""


def _workspace(state: ProjectState) -> str:
    """校验并返回创建规划工作区。"""

    workspace = str(state.get("workspace") or "").strip()
    if not workspace:
        raise ValueError("创建应用规划必须提供 workspaceRoot。")
    return workspace


def _reconcile_revision_template_capabilities(workspace: str) -> None:
    """模板更新只读取应用配置与模板状态，继续时不比较旧生命周期或修订状态。"""
    asyncio.run(TemplateReconcileService(Settings.from_env()).reconcile_capabilities(workspace))




def build_application_planning_graph(*, checkpointer):
    """构建设计、规划分段且含显式入口门禁的创建规划 Graph。"""

    builder = StateGraph(ProjectState)
    async def planning_entry(state):
        """目标输入已落盘才收口来源确认；失败后的继续沿当前 Thread 入口重做收口。"""
        if state.get("formal_revision") and not state.get("revision_source_handoff_complete"):
            from app.services.planning_source_handoff import settle_planning_source
            await settle_planning_source(state, checkpointer)
            return {"revision_source_handoff_complete": True}
        return workflow_entry(state)

    builder.add_node("workflow_entry", observe_model_node('workflow_entry', planning_entry))
    builder.add_node("design_intent_analysis", observe_model_node('design_intent_analysis', analyze_design_intent))
    builder.add_node("design_chat_response", observe_model_node('design_chat_response', design_chat_response))
    builder.add_node("requirements", observe_model_node('requirements', _requirements))
    builder.add_node("requirements_review", observe_model_node('requirements_review', requirements_review))
    builder.add_node("product_planning", observe_model_node('product_planning', _product_planning))
    builder.add_node("requirement_document_review", observe_model_node('requirement_document_review', requirement_document_review))
    builder.add_node("ui_confirmation", observe_model_node('ui_confirmation', _ui_confirmation))
    builder.add_node("ui_confirmation_review", observe_model_node('ui_confirmation_review', ui_confirmation_review))
    builder.add_node("planning_stage_entry", observe_model_node('planning_stage_entry', planning_stage_entry))
    builder.add_node("technical_planning_begin", observe_model_node('technical_planning_begin', technical_planning_begin))
    builder.add_node("technical_planning_generate", observe_model_node('technical_planning_generate', technical_planning_generate))
    builder.add_node("technical_planning_commit", observe_model_node('technical_planning_commit', technical_planning_commit))
    builder.add_node("technical_planning_confirm", observe_model_node('technical_planning_confirm', technical_planning_confirm))
    builder.add_node("technical_planning_review", observe_model_node('technical_planning_review', technical_planning_review))
    builder.add_node("template_reconcile", observe_model_node('template_reconcile', _reconcile_confirmed_revision))
    builder.add_edge(START, "workflow_entry")
    builder.add_conditional_edges("workflow_entry", _route_start, {
        "design_intent_analysis": "design_intent_analysis",
        "design_chat_response": "design_chat_response",
        "requirements": "requirements",
        "requirements_review": "requirements_review",
        "product_planning": "product_planning",
        "requirement_document_review": "requirement_document_review",
        "ui_confirmation": "ui_confirmation",
        "ui_confirmation_review": "ui_confirmation_review",
        "planning_stage_entry": "planning_stage_entry",
        "technical_planning_begin": "technical_planning_begin",
        "technical_planning_generate": "technical_planning_generate",
        "technical_planning_commit": "technical_planning_commit",
        "technical_planning_confirm": "technical_planning_confirm",
        "technical_planning_review": "technical_planning_review",
        "template_reconcile": "template_reconcile",
    })
    builder.add_conditional_edges("design_intent_analysis", route_design_intent, {
        "requirements": "requirements",
        "product_planning": "product_planning",
        "ui_confirmation": "ui_confirmation",
        "design_chat_response": "design_chat_response",
    })
    builder.add_conditional_edges("requirements", _route_requirements, {
        "product_planning": "product_planning",
        "requirements_review": "requirements_review",
    })
    builder.add_conditional_edges(
        "requirements_review",
        route_requirements_review,
        {
            "requirements": "requirements",
            "product_planning": "product_planning",
            "design_intent_analysis": "design_intent_analysis",
        },
    )
    builder.add_conditional_edges("product_planning", _route_product_planning, {
        "ui_confirmation": "ui_confirmation",
        "requirement_document_review": "requirement_document_review",
    })
    builder.add_conditional_edges("ui_confirmation", _route_ui_confirmation, {
        "planning_stage_entry": "planning_stage_entry",
        "ui_confirmation_review": "ui_confirmation_review",
    })
    builder.add_conditional_edges("planning_stage_entry", route_planning_stage_entry, {
        "planning_stage_entry": "planning_stage_entry",
        "technical_planning_begin": "technical_planning_begin",
        "ui_confirmation": "ui_confirmation",
        "design_intent_analysis": "design_intent_analysis",
    })
    builder.add_edge("technical_planning_begin", "technical_planning_generate")
    builder.add_conditional_edges(
        "technical_planning_generate",
        _route_technical_planning_generate,
        {
            "technical_planning_commit": "technical_planning_commit",
            "technical_planning_review": "technical_planning_review",
        },
    )
    builder.add_conditional_edges("technical_planning_commit", _route_technical_planning_commit, {
        "technical_planning_begin": "technical_planning_begin",
        "technical_planning_review": "technical_planning_review",
    })
    builder.add_conditional_edges(
        "technical_planning_review",
        route_technical_planning_review,
        {
            "technical_planning_review": "technical_planning_review",
            "technical_planning_begin": "technical_planning_begin",
            "technical_planning_confirm": "technical_planning_confirm",
            "planning_stage_entry": "planning_stage_entry",
            "design_intent_analysis": "design_intent_analysis",
        },
    )
    builder.add_conditional_edges(
        "technical_planning_confirm",
        _route_technical_planning_confirm,
        {
            "technical_planning_review": "technical_planning_review",
            "template_reconcile": "template_reconcile",
            "completed": END,
        },
    )
    builder.add_conditional_edges("design_chat_response", route_design_chat_response, {
        "completed": END,
        "requirements_review": "requirements_review",
        "requirement_document_review": "requirement_document_review",
        "ui_confirmation_review": "ui_confirmation_review",
        "planning_stage_entry": "planning_stage_entry",
        "technical_planning_review": "technical_planning_review",
    })
    builder.add_edge("template_reconcile", END)
    return builder.compile(checkpointer=checkpointer)


_APPLICATION_PLANNING_GRAPHS: dict[str, tuple[object, object]] = {}


async def application_planning_graph_for_request(*, workspace: str | None = None, project_id: str | None = None):
    """按工作区复用独立创建规划 Graph 与 SQLite checkpointer。"""

    db_path = workflow_checkpoint_db_path(workspace=workspace, project_id=project_id)
    cache_key = str(db_path)
    checkpointer = await workflow_checkpointer(workspace=workspace, project_id=project_id)
    cached = _APPLICATION_PLANNING_GRAPHS.get(cache_key)
    if cached is None or cached[0] is not checkpointer:
        cached = (
            checkpointer,
            build_application_planning_graph(checkpointer=checkpointer),
        )
        _APPLICATION_PLANNING_GRAPHS[cache_key] = cached
    return cached[1]


def clear_application_planning_graph_cache(*, cache_key: str | None = None) -> None:
    """清理全部或单个 checkpoint 数据库对应的创建规划 Graph 缓存。"""

    if cache_key is None:
        _APPLICATION_PLANNING_GRAPHS.clear()
    else:
        _APPLICATION_PLANNING_GRAPHS.pop(cache_key, None)

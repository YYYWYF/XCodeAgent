from __future__ import annotations

from app.agents.model_business_context import observe_model_node

from typing import Any, Literal

from langgraph.graph import END, START
from app.services.stage_artifacts import ArtifactStateGraph as WorkerStateGraph

from app.graph.nodes.direct_modification import (
    classify_direct_modification,
    execute_coding,
    finalize_direct_modification,
    respond_to_casual_conversation,
    respond_to_workspace_question,
    validate_direct_fix,
    scan_change_impact_code,
)
from app.graph.nodes.workspace_inspection import scan_workspace_code
from app.graph.nodes.direct_repair import direct_modification_repair
from app.graph.nodes.page_design_modification import adjust_page_design, is_page_design_target
from app.graph.nodes.api_contract_modification import is_api_contract_target
from app.graph.state import ProjectState
from app.persistence.checkpoints import workflow_checkpoint_db_path, workflow_checkpointer
from app.services.workflow_reentry import SYNTHETIC_WORKFLOW_ENTRY_NODE, workflow_entry


_DIRECT_ENTRY_NODES = {
    "classify_intent", "respond_conversation", "answer_workspace", "validate_direct_fix", "direct_modification_repair",
    "scan_workspace_code",
    "scan_change_impact_code",
    "execute_coding",
    "adjust_page_design",
    "finalize_direct_modification",
}


def _route_direct_entry(state: ProjectState) -> str:
    """按服务端确认续跑标记选择快速修改 Graph 的首个业务节点。"""

    requested = str(state.get("direct_modification_resume_node") or "").strip()
    if requested in _DIRECT_ENTRY_NODES:
        return requested
    return "scan_workspace_code"


def _route_classification(
    state: ProjectState,
) -> Literal[
    "respond_conversation",
    "answer_workspace",
    "execute_coding",
    "adjust_page_design",
    "scan_change_impact_code",
    "finalize",
]:
    """按契约分析后的消息意图选择回答、代码证据扫描、局部修改或终止。"""

    if state.get("status") != "in_progress":
        return "finalize"
    intent = state.get("conversation_intent")
    if intent == "casual_chat":
        return "respond_conversation"
    if intent == "workspace_question":
        return "answer_workspace"
    if is_api_contract_target(state.get("change_target")):
        # 契约会话没有直接写代码的分支，正式修订沿现有确认门交接。
        return "finalize"
    if intent == "implementation_fix" and is_page_design_target(state.get("change_target")):
        return "adjust_page_design"
    if (
        intent == "implementation_fix"
        and state.get("change_impact_enabled") is True
        and state.get("change_impact_code_scan_required") is True
    ):
        return "scan_change_impact_code"
    return "execute_coding" if intent == "implementation_fix" else "finalize"


def _route_scan_workspace(
    state: ProjectState,
) -> Literal["classify_intent", "finalize"]:
    """扫描完成后进入有工作区证据的消息分类阶段。"""

    return "classify_intent" if state.get("status") == "completed" else "finalize"


def _route_findings(state: ProjectState) -> str:
    """取得必要的代码证据后进入统一执行节点。"""
    if state.get("status") == "in_progress" and _has_change_impact_code_findings(state):
        return "execute_coding"
    return "finalize"


def _route_coding(
    state: ProjectState,
) -> Literal["validate_direct_fix", "finalize"]:
    """代码修改失败立即结束，成功后只验证本轮真实修改范围。"""

    return "finalize" if state.get("status") != "in_progress" else "validate_direct_fix"


def _route_direct_validation(
    state: ProjectState,
) -> Literal["direct_modification_repair", "finalize"]:
    """范围验证通过后直接收口，失败且有证据时进入自由对话修复节点。"""

    if state.get("quality_gate_passed") is True:
        return "finalize"
    if state.get("integration_next_action") == "direct_modification_repair":
        return "direct_modification_repair"
    return "finalize"


def _route_direct_repair(
    state: ProjectState,
) -> Literal["validate_direct_fix", "finalize"]:
    """修复节点成功后重新验收，失败或需要确认时结束本次自由运行。"""

    if (
        state.get("status") == "in_progress"
        and state.get("integration_next_action") == "validate_direct_fix"
    ):
        return "validate_direct_fix"
    return "finalize"


def direct_next_node_name(node_name: str, state: ProjectState) -> str | None:
    """按快速修改 Graph 的真实路由返回下一节点，供进度投影提前展示运行态。"""

    if node_name == "scan_workspace_code":
        route = _route_scan_workspace(state)
        return "finalize_direct_modification" if route == "finalize" else route
    if node_name == "classify_intent":
        route = _route_classification(state)
        return "finalize_direct_modification" if route == "finalize" else route
    if node_name == "scan_change_impact_code":
        return "execute_coding" if _route_findings(state) == "execute_coding" else "finalize_direct_modification"
    if node_name in {"respond_conversation", "answer_workspace", "adjust_page_design"}:
        return "finalize_direct_modification"
    if node_name == "execute_coding":
        route = _route_coding(state)
        return "finalize_direct_modification" if route == "finalize" else route
    if node_name == "validate_direct_fix":
        route = _route_direct_validation(state)
        return "finalize_direct_modification" if route == "finalize" else route
    if node_name == "direct_modification_repair":
        route = _route_direct_repair(state)
        return "finalize_direct_modification" if route == "finalize" else route
    return None


def build_direct_modification_graph(*, checkpointer: Any) -> Any:
    """构建不依赖正式规划产物的快速修改 LangGraph。"""

    builder = WorkerStateGraph(ProjectState)
    builder.add_node(SYNTHETIC_WORKFLOW_ENTRY_NODE, workflow_entry)
    builder.add_node("classify_intent", observe_model_node('classify_intent', classify_direct_modification))
    builder.add_node("scan_workspace_code", observe_model_node('scan_workspace_code', scan_workspace_code))
    builder.add_node("scan_change_impact_code", observe_model_node('scan_change_impact_code', scan_change_impact_code))
    builder.add_node("respond_conversation", observe_model_node('respond_conversation', respond_to_casual_conversation))
    builder.add_node("answer_workspace", observe_model_node('answer_workspace', respond_to_workspace_question))
    builder.add_node("execute_coding", observe_model_node("execute_coding", execute_coding))
    builder.add_node("adjust_page_design", observe_model_node("adjust_page_design", adjust_page_design))
    builder.add_edge("adjust_page_design", "finalize_direct_modification")
    builder.add_node("validate_direct_fix", observe_model_node('validate_direct_fix', validate_direct_fix))
    builder.add_node("direct_modification_repair", observe_model_node('direct_modification_repair', direct_modification_repair))
    builder.add_node("finalize_direct_modification", observe_model_node('finalize_direct_modification', finalize_direct_modification))

    # 新请求先建立有界的工作区上下文，再由分类节点读取当前 JSON 契约。
    # 确认续跑由协议层从同一 thread 的服务端 checkpoint 写入首节点标记，
    # 因此可以跳过重复的导航扫描和意图分类，但仍经过必要的 code.scan 闸门。
    builder.add_conditional_edges(
        SYNTHETIC_WORKFLOW_ENTRY_NODE,
        _route_direct_entry,
        {
            "classify_intent": "classify_intent",
            "respond_conversation": "respond_conversation",
            "answer_workspace": "answer_workspace",
            "validate_direct_fix": "validate_direct_fix",
            "direct_modification_repair": "direct_modification_repair",
            "scan_workspace_code": "scan_workspace_code",
            "scan_change_impact_code": "scan_change_impact_code",
            "execute_coding": "execute_coding",
            "adjust_page_design": "adjust_page_design",
            "finalize_direct_modification": "finalize_direct_modification",
        },
    )
    # 与主 Workflow 相同，先提交无副作用入口，首个业务节点也具备精确重入 checkpoint。
    builder.add_edge(START, SYNTHETIC_WORKFLOW_ENTRY_NODE)
    builder.add_conditional_edges(
        "scan_workspace_code",
        _route_scan_workspace,
        {
            "classify_intent": "classify_intent",
            "finalize": "finalize_direct_modification",
        },
    )
    builder.add_conditional_edges(
        "classify_intent",
        _route_classification,
        {
            "respond_conversation": "respond_conversation",
            "answer_workspace": "answer_workspace",
            "execute_coding": "execute_coding",
            "adjust_page_design": "adjust_page_design",
            "scan_change_impact_code": "scan_change_impact_code",
            "finalize": "finalize_direct_modification",
        },
    )
    builder.add_conditional_edges(
        "scan_change_impact_code",
        _route_findings,
        {"execute_coding": "execute_coding", "finalize": "finalize_direct_modification"},
    )
    builder.add_conditional_edges(
        "execute_coding",
        _route_coding,
        {
            "validate_direct_fix": "validate_direct_fix",
            "finalize": "finalize_direct_modification",
        },
    )
    builder.add_conditional_edges(
        "validate_direct_fix",
        _route_direct_validation,
        {
            "direct_modification_repair": "direct_modification_repair",
            "finalize": "finalize_direct_modification",
        },
    )
    builder.add_conditional_edges(
        "direct_modification_repair",
        _route_direct_repair,
        {
            "validate_direct_fix": "validate_direct_fix",
            "finalize": "finalize_direct_modification",
        },
    )
    builder.add_edge("finalize_direct_modification", END)
    return builder.compile(checkpointer=checkpointer)


def _has_change_impact_code_findings(state: ProjectState) -> bool:
    """判断 code.scan 是否真的返回了可交给写 Agent 的源码定位。"""

    scan = state.get("change_impact_code_scan")
    if not isinstance(scan, dict) or scan.get("performed") is not True:
        return False
    findings = scan.get("findings")
    return isinstance(findings, list) and any(isinstance(item, dict) for item in findings)


_DIRECT_MODIFICATION_GRAPHS: dict[str, tuple[object, object]] = {}


async def direct_modification_graph_for_request(
    *,
    workspace: str | None = None,
    project_id: str | None = None,
) -> Any:
    """按工作区 SQLite checkpoint 创建或复用快速修改 Graph。"""

    db_path = workflow_checkpoint_db_path(workspace=workspace, project_id=project_id)
    cache_key = str(db_path)
    checkpointer = await workflow_checkpointer(workspace=workspace, project_id=project_id)
    cached = _DIRECT_MODIFICATION_GRAPHS.get(cache_key)
    if cached is None or cached[0] is not checkpointer:
        cached = (
            checkpointer,
            build_direct_modification_graph(checkpointer=checkpointer),
        )
        _DIRECT_MODIFICATION_GRAPHS[cache_key] = cached
    return cached[1]


def clear_direct_modification_graph_cache(*, cache_key: str | None = None) -> None:
    """清理全部或单个 checkpoint 数据库对应的快速修改 Graph 缓存。"""

    if cache_key is None:
        _DIRECT_MODIFICATION_GRAPHS.clear()
    else:
        _DIRECT_MODIFICATION_GRAPHS.pop(cache_key, None)

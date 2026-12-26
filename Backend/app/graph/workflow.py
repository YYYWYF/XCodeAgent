from collections.abc import Awaitable, Callable
from inspect import isawaitable
from typing import Any
from app.agents.model_business_context import observe_model_node

from langchain_core.runnables import RunnableConfig

from langgraph.graph import END, START
from app.services.stage_artifacts import ArtifactStateGraph as StateGraph

from app.graph import nodes
from app.graph.nodes.feature_verification import feature_verification, route_feature_verification
from app.graph.nodes.task_planning_adapter import (
    create_async_workflow_planning_adapter,
)
from app.graph.subgraphs import acceptance_subgraph
from app.graph.state import ProjectState
from app.services.authorization_bootstrap import authorization_bootstrap_enabled
from app.services.application_config import read_application_config
from pathlib import Path
from app.services.builtin_authorization_state import seed_ready, uses_builtin_database
from app.persistence.checkpoints import (
    workflow_checkpoint_db_path,
    workflow_checkpointer,
)
from app.services.workflow_reentry import workflow_entry
from app.services.node_recovery_context import bind_node_recovery


def _route_prepare_build_tasks_resume(state: ProjectState) -> str:
    """恢复点落在 Build DAG 生成时，确保先补齐工作区快照身份。

    DAG 生成的模板能力证据需要 `workspace_revision`，而全图只有 `inspect_workspace`
    会产出它。直接跳回 `prepare_build_tasks` 会让该字段为空，随后在
    `_external_capabilities` 里报
    `GenerationRequirementsError: 模板能力证据缺少 workspace snapshot revision。`

    所以缺这个字段时先绕到 `inspect_workspace`，再由既有的
    `inspect_workspace → prepare_build_tasks` 边继续；已有身份时保持原样，
    不为了恢复多做一次全量代码扫描。
    """

    if str(state.get("workspace_revision") or "").strip():
        return "prepare_build_tasks"
    return "inspect_workspace"


def route_workflow_start(state: ProjectState) -> str:
    """让主 Workflow 从 API 门禁、开发检查、旧实体入口或指定节点开始。"""

    if state.get("resume_from") in {"delete_development_page", "delete_development_endpoint"}:
        return state["resume_from"]
    if state.get("resume_from") == "api_design_readiness_gate":
        return "api_design_readiness_gate"
    if state.get("resume_from") == "entity_source_binding":
        return "entity_source_binding"
    if state.get("resume_from") == "development_readiness_gate":
        return "development_readiness_gate"
    if state.get("resume_from") == "application_revision":
        return "application_revision"
    if state.get("resume_from") == "technical_planning":
        return "technical_planning"
    if state.get("resume_from") == "project_planning":
        return "project_planning"
    if state.get("resume_from") == "inspect_workspace":
        return "inspect_workspace"
    if state.get("resume_from") == "inspect_database_context":
        return _route_prepare_build_tasks_resume(state)
    if state.get("resume_from") == "prepare_build_tasks":
        return _route_prepare_build_tasks_resume(state)
    if state.get("resume_from") == "build":
        return select_authorization_bootstrap_node(state)
    if state.get("resume_from") == "authorization_bootstrap":
        application = read_application_config(str(state.get("workspace") or ""))
        return select_authorization_bootstrap_node(state) if uses_builtin_database(application) else "authorization_bootstrap"
    if state.get("resume_from") == "builtin_authorization_bootstrap":
        return select_authorization_bootstrap_node(state)
    if state.get("resume_from") == "feature_verification":
        return "feature_verification"
    if state.get("resume_from") == "unit_test":
        return "unit_test"
    if state.get("resume_from") == "unit_test_repair":
        return "unit_test_repair"
    if state.get("resume_from") == "test_phase_confirmation":
        return "test_phase_confirmation"
    if state.get("resume_from") == "review_phase_confirmation":
        return "review_phase_confirmation"
    if state.get("resume_from") == "code_review":
        return "code_review"
    if state.get("resume_from") == "acceptance_phase_confirmation":
        return "acceptance_phase_confirmation"
    if state.get("resume_from") == "launch_project":
        return "acceptance"
    if state.get("resume_from") == "integration_test":
        return "integration_test"
    if state.get("resume_from") == "small_task_repair":
        return "small_task_repair"
    if state.get("resume_from") == "acceptance":
        return "acceptance"
    if state.get("resume_from") == "finalize_project":
        return "finalize_project"
    if str(state.get("selected_entity_id") or "").strip():
        return "entity_source_binding"
    # 本轮已删除的页面 / 接口不走常规开发（它们不在产物目录里），直接进入删除节点。
    if nodes.delete_development_page_if_deleted(state):
        return "delete_development_page"
    if nodes.delete_development_endpoint_if_deleted(state):
        return "delete_development_endpoint"
    return "api_design_readiness_gate"


def route_application_revision(state: ProjectState) -> str:
    """正式产物收口完成后先检查关联 API 设计，再进入工作区检查。"""

    return (
        "api_design_readiness_gate"
        if state.get("status") == "revision_artifacts_confirmed"
        else "await_user_input"
    )


def route_test_validation(state: ProjectState) -> str:
    """根据质量门禁和小任务结果选择后续节点，修复不再回到 build。"""

    next_action = state.get("integration_next_action")
    # 用户确认门必须优先于上一轮遗留的质量门结果，否则重试测试时会越过确认直接启动预览。
    if state.get("status") == "requires_user_input" or next_action == "await_user_input":
        return "await_user_input"
    if state.get("quality_gate_passed"):
        return "review_phase_confirmation"
    if next_action == "small_task_repair":
        return "small_task_repair"
    return "handle_failure"


def route_unit_test_result(state: ProjectState) -> str:
    """根据开发阶段单元测试门禁结果选择确认、修复或失败路径。"""

    if state.get("status") == "requires_user_input":
        return "await_user_input"
    next_action = str(state.get("unit_test_next_action") or "")
    if next_action == "unit_test_repair":
        return "unit_test_repair"
    if next_action == "test_phase_confirmation" and state.get("unit_test_gate_passed") is True:
        return "test_phase_confirmation"
    return "handle_failure"


def route_small_task_result(state: ProjectState) -> str:
    """根据 SmallTask Agent 的完成、升级或失败结果选择主图路由。"""

    if state.get("status") == "requires_user_input":
        return "await_user_input"
    if state.get("status") == "failed":
        return "handle_failure"
    target = str(state.get("small_task_route") or "integration_test")
    if target == "inspect_database_context":
        return "prepare_build_tasks"
    if target in {
        "integration_test",
        "entity_source_binding",
        "unit_test",
        "project_planning",
        "inspect_workspace",
        "prepare_build_tasks",
        "build",
    }:
        return target
    return "integration_test"


def route_build_result(state: ProjectState) -> str:
    """仅完整构建可以继续。页面先验收功能，其他范围沿用单测入口。"""

    from app.services.artifact_regeneration_handoff import needs_task_regeneration
    if needs_task_regeneration(state):
        return "api_design_readiness_gate"
    build_summary = state.get("build_summary")
    summary_status = (
        str(build_summary.get("status") or "")
        if isinstance(build_summary, dict)
        else ""
    )
    if state.get("status") == "failed":
        return "handle_failure"
    if summary_status == "completed":
        if (state.get("build_execution_scope") or {}).get("type") == "page":
            return "feature_verification"
        return "unit_test"
    if summary_status == "requires_confirmation" or state.get("status") == "requires_user_input":
        return "await_user_input"
    return "handle_failure"


def route_test_phase_confirmation(state: ProjectState) -> str:
    """根据测试阶段确认结果选择暂停或继续集成测试。"""

    if state.get("status") == "completed" and state.get("integration_next_action") == "end":
        return "completed"
    if state.get("status") == "in_progress" and state.get("integration_next_action") in {"build", "unit_test"}:
        return str(state["integration_next_action"])
    if state.get("status") == "requires_user_input":
        return "await_user_input"
    from app.services.development_artifacts import completed_deletion_target
    if (
        state.get("status") == "completed"
        and state.get("integration_next_action") == "integration_test"
        and completed_deletion_target(state) is not None
    ):
        return "integration_test"
    build_summary = state.get("build_summary")
    build_completed = (
        isinstance(build_summary, dict)
        and build_summary.get("status") == "completed"
    )
    if (
        state.get("status") == "completed"
        and state.get("entity_test_entry_id")
        and state.get("integration_next_action") == "integration_test"
    ):
        return "integration_test"
    if (
        state.get("status") == "completed"
        and build_completed
        and state.get("unit_test_gate_passed") is True
    ):
        return "integration_test"
    return "handle_failure"


def route_review_phase_confirmation(state: ProjectState) -> str:
    """根据审查阶段确认结果选择暂停或开始代码审查。"""

    if state.get("status") == "in_progress" and state.get("code_review_next_action") == "integration_test":
        return "integration_test"
    if state.get("status") == "requires_user_input":
        return "await_user_input"
    if state.get("status") == "completed" and state.get("quality_gate_passed") is True:
        return "code_review"
    return "handle_failure"


def route_code_review(state: ProjectState) -> str:
    """审查子图暂停时等待用户，完成后进入验收阶段确认，异常进入失败处理。"""

    if state.get("status") == "requires_user_input":
        return "await_user_input"
    if state.get("status") == "completed":
        return "acceptance_phase_confirmation"
    return "handle_failure"


def route_acceptance_phase_confirmation(state: ProjectState) -> str:
    """根据用户确认结果选择进入验收子图或暂停等待。"""

    if state.get("status") == "in_progress" and state.get("acceptance_next_action") == "code_review":
        return "code_review"
    if state.get("status") == "requires_user_input":
        return "await_user_input"
    if state.get("status") == "completed":
        return "acceptance"
    return "handle_failure"


def route_entity_source_binding(state: ProjectState) -> str:
    """实体数据源绑定始终作为独立交互结束，不自动进入页面/API开发。"""

    return "await_user_input"


def route_api_design_readiness(state: ProjectState) -> str:
    """具体目标就绪后继续开发，无具体目标则结束交接并等待选择。"""

    if (state.get("clarification") or {}).get("mode") == "development_target_selection":
        return "await_user_input"
    return "await_user_input" if state.get("status") == "requires_user_input" else "inspect_workspace"


def route_development_readiness(state: ProjectState) -> str:
    """开发就绪时进入工作区检查，否则停下等待用户手动完成实体绑定。"""

    return "await_user_input" if state.get("status") == "requires_user_input" else "inspect_workspace"


def route_project_planning(state: ProjectState) -> str:
    """技术计划调整确认后重新检查 API 设计，失败则统一处理。"""

    if state.get("status") == "requires_user_input":
        return "await_user_input"
    if state.get("status") == "failed":
        return "handle_failure"
    return "api_design_readiness_gate"


def route_prepare_build_tasks(state: ProjectState) -> str:
    """任务 DAG 生成失败进入统一失败处理，成功才进入 Build 调度。"""

    if (state.get("clarification") or {}).get("mode") == "development_target_selection":
        return "await_user_input"
    if state.get("status") == "requires_user_input":
        return "await_user_input"
    if state.get("status") == "failed":
        return "handle_failure"
    return select_authorization_bootstrap_node(state)


def select_authorization_bootstrap_node(state: ProjectState) -> str:
    """仅按权威应用模式和本地 Schema 和 Seed 成功事实互斥分流，无任何副作用。"""

    workspace = str(state.get("workspace") or "").strip()
    if not _authorization_bootstrap_required(state):
        return "build"
    application = read_application_config(workspace)
    if not uses_builtin_database(application):
        return "authorization_bootstrap"
    return ("build" if seed_ready(Path(workspace).expanduser().resolve(), application, state.get("technical_plan") or {})
            else "builtin_authorization_bootstrap")


def _authorization_bootstrap_required(state: ProjectState) -> bool:
    """从当前工作区 application.json 判断本次 Build 是否需要权限初始化。"""

    workspace = str(state.get("workspace") or "").strip()
    return bool(workspace) and authorization_bootstrap_enabled(
        state.get("technical_plan"),
        application_config=read_application_config(workspace),
    )


def route_authorization_bootstrap(state: ProjectState) -> str:
    """权限 Bootstrap 成功后才允许继续 Build。"""

    return "build" if state.get("status") == "completed" else "handle_failure"


def route_acceptance(state: ProjectState) -> str:
    """只有结构化验收通过动作才能进入最终完成节点。"""

    return "finalize_project" if state.get("accepted") is True else "await_user_input"


def build_graph(
    *,
    checkpointer,
    prepare_build_tasks_node: Callable[
        [ProjectState], dict[str, Any] | Awaitable[dict[str, Any]]
    ]
    | None = None,
):
    """构建主应用开发图；production 默认绑定 async Planning/Confirm adapter。

    显式注入仅用于测试或注入当前 async adapter；默认 production graph 永远使用
    ``task_planning_adapter``，不再保留旧的 Scope Planner 分支。
    """

    if prepare_build_tasks_node is None:
        prepare_build_tasks_node = create_async_workflow_planning_adapter()

    builder = StateGraph(ProjectState)
    builder.add_node("workflow_entry", observe_model_node("workflow_entry", workflow_entry))

    builder.add_node("development_readiness_gate", observe_model_node("development_readiness_gate", nodes.development_readiness_gate))
    builder.add_node("delete_development_page", observe_model_node("delete_development_page", nodes.delete_development_page))
    builder.add_node("delete_development_endpoint", observe_model_node("delete_development_endpoint", nodes.delete_development_endpoint))
    def api_gate_with_regeneration(state: ProjectState) -> dict[str, Any]:
        """来源变化后撤销旧执行合同，再通过原映射门禁重新生成任务计划。"""
        from app.services.artifact_regeneration_handoff import needs_task_regeneration
        from app.services.build_restart import restart_build_state_fields
        from app.graph.nodes.tasks import clear_planning_projection
        fields = {**restart_build_state_fields(), **clear_planning_projection()} if needs_task_regeneration(state) else {}
        return {**fields, **nodes.api_design_readiness_gate({**state, **fields})}

    builder.add_node("api_design_readiness_gate", observe_model_node("api_design_readiness_gate", api_gate_with_regeneration))
    builder.add_node("application_revision", observe_model_node("application_revision", nodes.start_application_revision))
    # TechnicalPlan 二次修改使用同一实现节点，但以真实 technical_planning
    # 入口暴露给运行时，避免把用户确认后的规划请求显示成未知的 revision 流程。
    builder.add_node("technical_planning", observe_model_node("technical_planning", nodes.start_application_revision))
    builder.add_node("entity_source_binding", observe_model_node("entity_source_binding", nodes.entity_source_binding))
    builder.add_node("project_planning", observe_model_node("project_planning", nodes.project_planning))
    builder.add_node("inspect_workspace", observe_model_node("inspect_workspace", nodes.inspect_workspace))
    async def prepare_build_tasks_with_recovery(state: ProjectState) -> dict[str, Any]:
        """只在本次 Prepare 节点调用中绑定经验证的内部恢复来源。"""

        from app.services.node_recovery_context import current_node_recovery_context

        with bind_node_recovery(state, "prepare_build_tasks"):
            fields = {}
            if state.get("workspace"):
                # 规划恢复基于当前磁盘重新冻结输入，旧缓存只由规划自身判断是否可复用。
                scanned = nodes.inspect_workspace(state, progress_node="prepare_build_tasks")
                fields = {key: value for key, value in scanned.items() if key.startswith("workspace_")}
                state = {**state, "workspace_snapshot": {}, **fields}
            result = prepare_build_tasks_node(state)
            result = await result if isawaitable(result) else result
            return {**result, **fields}

    def build_with_recovery(state: ProjectState) -> dict[str, Any]:
        """绑定经验证的 Build 重入身份，节点内部按当前磁盘重新开始。"""

        with bind_node_recovery(state, "build"):
            return nodes.build(state)

    builder.add_node("prepare_build_tasks", observe_model_node("prepare_build_tasks", prepare_build_tasks_with_recovery))
    builder.add_node("authorization_bootstrap", observe_model_node("authorization_bootstrap", nodes.authorization_bootstrap))
    builder.add_node("builtin_authorization_bootstrap", observe_model_node("builtin_authorization_bootstrap", nodes.builtin_authorization_bootstrap))
    builder.add_node("build", observe_model_node("build", build_with_recovery))
    builder.add_node("feature_verification", observe_model_node("feature_verification", feature_verification))

    def unit_test_with_recovery(state: ProjectState) -> dict[str, Any]:
        """从单测入口重进，交给测试映射缓存和复测机制处理当前文件。"""

        from app.services.unit_test_reentry import prepare_unit_test_reentry
        from app.observability.build_instrumentation import integration_repair_trace

        with bind_node_recovery(state, "unit_test"), integration_repair_trace(
            "unit_test", state=state, business_stage="unit_test",
            repair_round=int(state.get("unit_test_repair_iteration") or 0),
        ) as trace:
            prepared, fields = prepare_unit_test_reentry(state, "unit_test")
            result = nodes.unit_test(prepared)
            trace.status = {"requires_user_input": "awaiting_user", "failed": "failed"}.get(
                result.get("status"), "completed",
            )
            if result.get("status") in {"completed", "failed", "in_progress"}:
                trace.quality_gate_passed = result.get("unit_test_quality_gate_passed")
            return {**result, **fields}

    def unit_test_repair_with_recovery(state: ProjectState) -> dict[str, Any]:
        """从修复入口重进，保留已提交的完成任务和修复额度。"""

        from app.services.unit_test_reentry import prepare_unit_test_reentry
        from app.observability.build_instrumentation import integration_repair_trace

        with bind_node_recovery(state, "unit_test_repair"), integration_repair_trace(
            "unit_test_repair", state=state, business_stage="unit_test",
            repair_round=int(state.get("unit_test_repair_iteration") or 0) + 1,
        ) as trace:
            prepared, fields = prepare_unit_test_reentry(state, "unit_test_repair")
            result = nodes.unit_test_repair(prepared)
            trace.status = {"requires_user_input": "awaiting_user", "failed": "failed"}.get(
                result.get("status"), "completed",
            )
            return {**result, **fields}

    builder.add_node("unit_test", observe_model_node("unit_test", unit_test_with_recovery))
    builder.add_node("unit_test_repair", observe_model_node("unit_test_repair", unit_test_repair_with_recovery))
    builder.add_node("test_phase_confirmation", observe_model_node("test_phase_confirmation", nodes.test_phase_confirmation))
    builder.add_node("review_phase_confirmation", observe_model_node("review_phase_confirmation", nodes.review_phase_confirmation))
    def code_review_with_recovery(state: ProjectState, config: RunnableConfig) -> dict[str, Any]:
        """恢复已验证的审查上下文，由审查子图直接读取当前源码。"""

        from app.services.code_review_reentry import prepare_code_review_reentry

        with bind_node_recovery(state, "code_review"):
            return nodes.code_review(prepare_code_review_reentry(state), config)

    builder.add_node("code_review", observe_model_node("code_review", code_review_with_recovery))
    builder.add_node("acceptance_phase_confirmation", observe_model_node("acceptance_phase_confirmation", nodes.acceptance_phase_confirmation))
    def integration_test_with_recovery(state: ProjectState) -> dict[str, Any]:
        """刷新测试重入现场，再由原测试子图执行检查和内部修复。"""

        from app.services.integration_test_reentry import prepare_integration_test_reentry
        from app.observability.build_instrumentation import integration_repair_trace

        with bind_node_recovery(state, "integration_test"):
            prepared, fields = prepare_integration_test_reentry(state, "integration_test")
            # 先合并重启清理，再让本轮真实结果覆盖，不能用入口重置覆盖新报告或新任务。
            with integration_repair_trace("integration_test", state=prepared) as trace:
                result = nodes.integration_test(prepared)
                trace.status = {
                    "requires_user_input": "awaiting_user", "failed": "failed",
                }.get(result.get("status"), "completed")
                trace.quality_gate_passed = result.get("quality_gate_passed")
                return {**fields, **result}

    def small_task_repair_with_recovery(state: ProjectState) -> dict[str, Any]:
        """仅暂停续接保留修复进度，失败恢复统一由测试阶段入口重新开始。"""

        from app.agents.small_task.integration_repair import is_restricted_integration_task
        from app.services.integration_test_reentry import prepare_integration_test_reentry
        from app.observability.build_instrumentation import integration_repair_trace

        with bind_node_recovery(state, "small_task_repair"):
            prepared, fields = prepare_integration_test_reentry(state, "small_task_repair")
            tasks = prepared.get("small_task_tasks") or prepared.get("repair_tasks") or []
            source = f"{prepared.get('repair_return_node') or 'integration_test'}.small_task"
            if not any(
                isinstance(task, dict) and is_restricted_integration_task(source, task.get("owner")) for task in tasks
            ):
                return {**fields, **nodes.small_task_repair(prepared)}
            with integration_repair_trace("small_task_repair", state=prepared) as trace:
                result = nodes.small_task_repair(prepared)
                trace.status = {
                    "requires_user_input": "awaiting_user", "failed": "failed",
                }.get(result.get("status"), "completed")
                return {**fields, **result}

    builder.add_node("integration_test", observe_model_node("integration_test", integration_test_with_recovery))
    builder.add_node("small_task_repair", observe_model_node("small_task_repair", small_task_repair_with_recovery))
    # 验收必须作为真实子图挂载，协议层才能在项目启动期间逐条收到 custom 进度，
    # 不能再由同步包装节点 invoke，否则子步骤会在启动完成后才一次性交付。
    builder.add_node("acceptance", observe_model_node("acceptance", acceptance_subgraph))
    builder.add_node("finalize_project", observe_model_node("finalize_project", nodes.finalize_project))
    builder.add_node("handle_failure", observe_model_node("handle_failure", nodes.handle_failure))

    # 删除目标没有 Build / 单测可跑：删除节点自己产出测试确认门，
    # 确认后由 route_test_phase_confirmation 接续到测试 → 审查 → 验收。
    def route_delete_development_target(state: ProjectState) -> str:
        """按删除节点给出的下一步继续或结束本轮开发。"""

        if state.get("status") == "requires_user_input":
            return "await_user_input"
        if state.get("integration_next_action") == "integration_test":
            return "integration_test"
        return "completed"

    builder.add_conditional_edges(
        "delete_development_page",
        route_delete_development_target,
        {
            "await_user_input": END,
            "integration_test": "integration_test",
            "completed": END,
        },
    )
    builder.add_conditional_edges(
        "delete_development_endpoint",
        route_delete_development_target,
        {
            "await_user_input": END,
            "integration_test": "integration_test",
            "completed": END,
        },
    )
    builder.add_edge(START, "workflow_entry")
    builder.add_conditional_edges(
        "workflow_entry",
        route_workflow_start,
        {
            "api_design_readiness_gate": "api_design_readiness_gate",
            "development_readiness_gate": "development_readiness_gate",
            "delete_development_page": "delete_development_page",
            "delete_development_endpoint": "delete_development_endpoint",
            "application_revision": "application_revision",
            "technical_planning": "technical_planning",
            "entity_source_binding": "entity_source_binding",
            "project_planning": "project_planning",
            "inspect_workspace": "inspect_workspace",
            "prepare_build_tasks": "prepare_build_tasks",
            "authorization_bootstrap": "authorization_bootstrap",
            "builtin_authorization_bootstrap": "builtin_authorization_bootstrap",
            "build": "build",
            "feature_verification": "feature_verification",
            "unit_test": "unit_test",
            "unit_test_repair": "unit_test_repair",
            "test_phase_confirmation": "test_phase_confirmation",
            "review_phase_confirmation": "review_phase_confirmation",
            "code_review": "code_review",
            "acceptance_phase_confirmation": "acceptance_phase_confirmation",
            "integration_test": "integration_test",
            "small_task_repair": "small_task_repair",
            "acceptance": "acceptance",
            "finalize_project": "finalize_project",
        },
    )
    builder.add_conditional_edges(
        "application_revision",
        route_application_revision,
        {
            "api_design_readiness_gate": "api_design_readiness_gate",
            "await_user_input": END,
        },
    )
    builder.add_conditional_edges(
        "technical_planning",
        route_application_revision,
        {
            "api_design_readiness_gate": "api_design_readiness_gate",
            "await_user_input": END,
        },
    )
    builder.add_conditional_edges(
        "api_design_readiness_gate",
        route_api_design_readiness,
        {
            "inspect_workspace": "inspect_workspace",
            "await_user_input": END,
        },
    )
    builder.add_conditional_edges(
        "development_readiness_gate",
        route_development_readiness,
        {
            "inspect_workspace": "inspect_workspace",
            "await_user_input": END,
        },
    )
    builder.add_conditional_edges(
        "entity_source_binding",
        route_entity_source_binding,
        {"await_user_input": END},
    )
    builder.add_conditional_edges(
        "project_planning",
        route_project_planning,
        {
            "api_design_readiness_gate": "api_design_readiness_gate",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_edge("inspect_workspace", "prepare_build_tasks")
    builder.add_conditional_edges(
        "prepare_build_tasks",
        route_prepare_build_tasks,
        {
            "build": "build",
            "authorization_bootstrap": "authorization_bootstrap",
            "builtin_authorization_bootstrap": "builtin_authorization_bootstrap",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "authorization_bootstrap",
        route_authorization_bootstrap,
        {"build": "build", "handle_failure": "handle_failure"},
    )
    builder.add_conditional_edges(
        "builtin_authorization_bootstrap",
        route_authorization_bootstrap,
        {"build": "build", "handle_failure": "handle_failure"},
    )
    builder.add_conditional_edges(
        "build",
        route_build_result,
        {
            "api_design_readiness_gate": "api_design_readiness_gate",
            "feature_verification": "feature_verification",
            "unit_test": "unit_test",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "feature_verification", route_feature_verification,
        {"unit_test": "unit_test", "await_user_input": END, "handle_failure": "handle_failure"},
    )
    builder.add_conditional_edges(
        "unit_test",
        route_unit_test_result,
        {
            "unit_test_repair": "unit_test_repair",
            "test_phase_confirmation": "test_phase_confirmation",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "unit_test_repair",
        route_small_task_result,
        {
            "unit_test": "unit_test",
            "integration_test": "integration_test",
            "project_planning": "project_planning",
            "inspect_workspace": "inspect_workspace",
            "prepare_build_tasks": "prepare_build_tasks",
            "build": "build",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "test_phase_confirmation",
        route_test_phase_confirmation,
        {
            "completed": END,
            "build": "build",
            "unit_test": "unit_test",
            "integration_test": "integration_test",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "review_phase_confirmation",
        route_review_phase_confirmation,
        {
            "integration_test": "integration_test",
            "code_review": "code_review",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "code_review",
        route_code_review,
        {
            "acceptance_phase_confirmation": "acceptance_phase_confirmation",
            # 扫描发现问题时，子图必须在当前审查 thread 暂停，等待结构化 repair_all。
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "acceptance_phase_confirmation",
        route_acceptance_phase_confirmation,
        {
            "code_review": "code_review",
            "acceptance": "acceptance",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "integration_test",
        route_test_validation,
        {
            "review_phase_confirmation": "review_phase_confirmation",
            "small_task_repair": "small_task_repair",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "small_task_repair",
        route_small_task_result,
        {
            "integration_test": "integration_test",
            "entity_source_binding": "entity_source_binding",
            "project_planning": "project_planning",
            "inspect_workspace": "inspect_workspace",
            "prepare_build_tasks": "prepare_build_tasks",
            "build": "build",
            "await_user_input": END,
            "handle_failure": "handle_failure",
        },
    )
    builder.add_conditional_edges(
        "acceptance",
        route_acceptance,
        {
            "finalize_project": "finalize_project",
            "await_user_input": END,
        },
    )
    builder.add_edge("finalize_project", END)
    builder.add_edge("handle_failure", END)

    return builder.compile(checkpointer=checkpointer)


_WORKFLOW_GRAPHS = {}


async def workflow_graph_for_request(
    *,
    workspace: str | None = None,
    project_id: str | None = None,
):
    db_path = workflow_checkpoint_db_path(workspace=workspace, project_id=project_id)
    cache_key = str(db_path)
    checkpointer = await workflow_checkpointer(workspace=workspace, project_id=project_id)
    cached = _WORKFLOW_GRAPHS.get(cache_key)
    if cached is None or cached[0] is not checkpointer:
        cached = (
            checkpointer,
            build_graph(checkpointer=checkpointer),
        )
        _WORKFLOW_GRAPHS[cache_key] = cached
    return cached[1]


def clear_workflow_graph_cache(*, cache_key: str | None = None) -> None:
    """清理全部或单个 checkpoint 数据库对应的主 Workflow Graph 缓存。"""

    if cache_key is None:
        _WORKFLOW_GRAPHS.clear()
    else:
        _WORKFLOW_GRAPHS.pop(cache_key, None)

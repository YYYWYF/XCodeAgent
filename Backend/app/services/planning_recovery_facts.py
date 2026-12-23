"""开发前只按本机执行现场和工程文档恢复，不以生命周期镜像裁决继续资格。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.domain.application_lifecycle import utc_now
from app.services.planning_checkpoint_position import planning_checkpoint_node


@dataclass
class PlanningRecoveryFacts:
    """保留本次读取的事实来源、节点及上下文，不携带恢复授权凭据。"""

    values: dict[str, Any]
    node: str
    snapshot: Any
    origin: str
    waiting: bool = False
    running: bool = False
    source: Any = None


async def read_planning_facts(workspace: str, thread_id: str, graph: Any, *, snapshot: Any = None) -> PlanningRecoveryFacts:
    """本机真实运行优先，其次当前线程现场，最后才读取随工程交付的文档。"""
    from app.protocols.workflow.run_control import workflow_run_registry
    from app.services.recovery_checkpoint import checkpoint_thread_exists

    live_runs = workflow_run_registry.active_run_ids(workspace, thread_id=thread_id)
    if snapshot is None:
        present = await checkpoint_thread_exists(workspace, thread_id)
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}}) if present else None
    values = dict(getattr(snapshot, "values", {}) or {})
    # 克隆目录中的旧绝对路径不属于本机任务，不能借复制的现场接管别人的运行。
    if values and values.get("workspace") and Path(values["workspace"]).resolve() != Path(workspace).resolve():
        values, snapshot = {}, None
    if live_runs and values.get("active_run_id") not in live_runs:
        # 新请求已开始但尚未提交 checkpoint 时，旧确认卡或旧继续入口不能覆盖实时运行。
        # 运行标记没有新阶段含义，保留 checkpoint 的阶段；没有本机位置才按工程文档恢复。
        if not values.get("phase"):
            values["phase"] = read_planning_document_facts(workspace).node
        return PlanningRecoveryFacts({**values, "workspace": workspace, "active_run_id": next(iter(live_runs))},
                                     "running", None, "runtime", running=True)
    if values:
        if values.get("awaiting_initial_request"):
            return PlanningRecoveryFacts(values, "initial_request", snapshot, "checkpoint", waiting=True)
        from app.persistence.execution_recovery import get_execution, execution_recovery_db_path
        source_id = str(values.get("active_run_id") or "")
        source = await get_execution(workspace, source_id) if source_id and execution_recovery_db_path(workspace).is_file() else None
        running = workflow_run_registry.is_active(str(values.get("active_run_id") or ""), workspace=workspace)
        interrupt = application_planning_interrupt_from_snapshot(snapshot)
        if interrupt is not None:
            return PlanningRecoveryFacts(values, str((getattr(snapshot, "next", ()) or [values.get("phase")])[0]), snapshot,
                                         "runtime" if running else "checkpoint", waiting=True, running=running, source=source)
        template = values.get("template_bootstrap") or {}
        if template and template.get("status") != "completed":
            from app.services.workspace_bootstrap.coordinator import template_mutation_coordinator
            running = template_mutation_coordinator.has_active_mutation(workspace)
            return PlanningRecoveryFacts(values, "template_preparation", snapshot,
                                         "runtime" if running else "checkpoint", running=running, source=source)
        node = await planning_checkpoint_node(graph, snapshot, running=running)
        if node == "completed" and values.get("technical_plan"):
            from app.services.application_planning_template import pending_template_node
            # 已确认的迭代也停在显式模板入口，沿用原 reconcile 节点完成交付。
            node = "template_reconcile" if values.get("template_reconcile_pending") else pending_template_node(workspace)
            if node == "template_preparation":
                from app.services.workspace_bootstrap.coordinator import template_mutation_coordinator
                running = template_mutation_coordinator.has_active_mutation(workspace)
        return PlanningRecoveryFacts(values, node, snapshot,
                                     "runtime" if running else "checkpoint", running=running, source=source)
    return read_planning_document_facts(workspace)


def read_planning_document_facts(workspace: str) -> PlanningRecoveryFacts:
    """没有本机现场时只认现有文档；尚未产出新稿的远端修改视为未发生。"""
    import json
    from app.services.document_review_assets import find_document_review

    root = Path(workspace) / WORKSPACE_ARTIFACT_DIR
    config = json.loads((root / "application.json").read_text(encoding="utf-8")) if (root / "application.json").is_file() else {}
    values: dict[str, Any] = {"workspace": workspace, "workflow_scope": "application_planning",
                              "request": str(config.get("senario") or "继续当前应用规划。"), "editor_mode": "plan"}
    # 首次生成等待确认时还没有正式文件，优先从联合草稿恢复原确认门。
    from app.workspace.prd_documents import PRD, PRODUCT, read_prd
    if (root / "drafts" / PRD).is_file() or (root / "drafts" / PRODUCT).is_file():
        review = find_document_review(workspace, planning=True, document_only=True)
        if review:
            return PlanningRecoveryFacts(review.state, review.node, None, "documents", waiting=True)
    from app.workspace.legacy_planning import legacy_product
    if (root / PRODUCT).is_file() or legacy_product(root):
        from app.services.requirement_spec_carryover import read_requirement_spec_carryover
        bundle = read_prd(root)
        values.update(bundle.fields(root))
        # 新迭代保留上一版的整对文件。相同基线不能算作本轮已确认的产品规划。
        baseline = {k: v for k, v in bundle.spec.items() if k != "agent_note"} if bundle.legacy else bundle.spec
        if not (root / "plans/technical-plan.json").is_file() and read_requirement_spec_carryover(workspace) == baseline:
            values.update(phase="requirements", status="stopped", product_plan={},
                          product_plan_path="", product_plan_json_path="")
            return PlanningRecoveryFacts(values, "requirements", None, "documents")
    documents = (("ui_designs", "specs/ui-designs.json"), ("technical_plan", "plans/technical-plan.json"))
    for key, relative in documents:
        path = root / relative
        if path.is_file():
            from app.workspace.plan_documents import load_project_plan_json
            values[key] = load_project_plan_json(path, hydrate_detail_designs=True)
            values[key + "_json_path"] = str(path)
    # 从正式原稿和索引恢复审阅，不再单独查找产品规划文件。
    if values.get("requirement_spec") and values.get("product_plan"):
        review = find_document_review(workspace, planning=True, document_only=True)
        if review:
            return PlanningRecoveryFacts(review.state, review.node, None, "documents", waiting=True)
    if not values.get("requirement_spec") or not values.get("product_plan"):
        node = "requirements"
    elif not values.get("technical_plan"):
        node = "planning_stage_entry" if values.get("ui_designs") else "ui_confirmation"
    else:
        from app.services.application_planning_template import pending_template_node
        node = pending_template_node(workspace)
    values.update(phase=node, status="completed" if node == "completed" else "stopped")
    return PlanningRecoveryFacts(values, node, None, "documents")


def planning_fact_payload(facts: PlanningRecoveryFacts, thread_id: str) -> dict[str, Any]:
    """直接投影三档事实给原界面，不创建或更新 lifecycle 阶段副本。"""
    result = {key: value for key, value in facts.values.items() if key != "lifecycle"}
    node = facts.node
    # 本轮新运行尚无节点时仅更新运行状态，不把 running 当成业务位置覆盖已知阶段。
    position = str(result.get("phase") or "") if node == "running" else node
    phase = {"initial_request": "requirements", "requirements_review": "requirements", "requirement_document_review": "product_planning",
             "ui_confirmation_review": "ui_confirmation", "technical_planning_review": "technical_planning"}.get(position, position)
    template = result.get("template_bootstrap") or {}
    status = ("running" if facts.running else "requires_user_input" if facts.waiting else
              "completed" if node == "completed" else "failed" if template.get("error") else "stopped")
    result.update(planning_node="" if node == "running" else node, phase=phase, status=status, active_thread_id=thread_id)
    if node == "running":
        result.pop("awaiting_initial_request", None)
    if template.get("error"):
        result["error"] = template["error"]
    return result




async def planning_continue_projection(facts: PlanningRecoveryFacts, thread_id: str, graph: Any = None):
    """真实失败复用通用重试动作，普通停止仍保留轻量继续入口。"""
    from app.domain.execution_recovery import (
        DurableExecutionStatus, RecoveryAction, RecoveryActionKind, RecoveryActionPlan, RecoveryIncidentStatus,
    )
    from app.protocols.application_planning_recovery_projection import build_application_planning_recovery_projection
    failed = bool(facts.source and facts.source.status is DurableExecutionStatus.FAILED)
    classification = ("awaiting_user" if facts.waiting else "running" if facts.running else "completed"
                      if facts.node == "completed" else "failed" if failed else "ready_to_continue")
    message = ("当前应用规划正在等待你的确认。" if facts.waiting else "当前规划仍在运行。" if facts.running
               else "当前规划已经完成。" if facts.node == "completed" else "当前规划执行失败。" if failed
               else "生成已停止，可以继续生成，也可以输入新的要求。")
    action = None
    reason_code = "PLANNING_" + facts.origin.upper()
    can_continue = classification == "ready_to_continue"
    if classification == "failed":
        if graph is None:
            raise ValueError("失败规划必须提供 Graph 以解析真实重试入口。")
        from app.services.business_node_retry import retry_action_plan
        action_plan = await retry_action_plan(facts.source, graph)
        message = action_plan.message
        reason_code = action_plan.reason_code
        can_continue = action_plan.primary_action is not None
        action = action_plan.model_dump(mode="json", by_alias=True)
    elif classification == "ready_to_continue":
        action = RecoveryActionPlan(incidentId="planning:" + thread_id, sourceRunId=str(facts.values.get("active_run_id") or "documents"),
            threadId=thread_id, executionKind="application_planning", status=RecoveryIncidentStatus.RECOVERABLE,
            reasonCode="PLANNING_NODE_CONTINUE", message=message, updatedAt=utc_now(),
            primaryAction=RecoveryAction(actionId="continue-planning", kind=RecoveryActionKind.RETRY_BUSINESS_NODE,
                targetNode=facts.node, label="继续生成", description=message, requiresConfirmation=False)).model_dump(mode="json", by_alias=True)
    projection = build_application_planning_recovery_projection(classification=classification, source=facts.source, thread_id=thread_id,
        reason_code=reason_code, message=message, can_continue=can_continue,
        user_action_required=facts.waiting, recovery_action_plan=action)
    if facts.waiting and facts.snapshot is not None:
        interrupt = application_planning_interrupt_from_snapshot(facts.snapshot)
        if interrupt and interrupt.get("artifact") == "ui_designs":
            from dataclasses import replace
            from app.services.ui_design_recovery import interrupted_ui_design_pages
            page_ids = interrupted_ui_design_pages(facts.values, str(facts.values.get("workspace") or ""))
            projection = replace(projection, ui_generation_recovery={"pageIds": page_ids} if page_ids else None)
    return projection


async def planning_continue_context(*, workspace: str, thread_id: str, application_id: str | None,
                                    graph: Any, facts: PlanningRecoveryFacts, run_id: str):
    """只带当前节点及业务事实进入原运行器，不申请生命周期归属或检查恢复摘要。"""
    from types import SimpleNamespace
    from uuid import uuid4
    from app.services.retry_node_state import retry_node_state, refresh_retry_node_inputs
    from app.services.execution_recovery import observe_execution_started
    from app.services.execution_recovery_executor import NativeRecoveryRuntimeContext, _recovery_observability
    from app.services.failed_run_cleanup import require_failed_run_drained

    source_run = str(facts.values.get("active_run_id") or "")
    if source_run:
        await require_failed_run_drained(source_run)
    node = facts.node
    state = retry_node_state(facts.values, node, planning=True)
    state.update(workspace=workspace, project_id=application_id, workflow_scope="application_planning",
                 active_thread_id=thread_id, active_run_id=run_id, awaiting_initial_request=False)
    if node == "template_reconcile":
        state["workflow_action"] = "retry_template_reconcile"
        state["template_start_pending"] = False
    refresh_retry_node_inputs(state, node)
    if node == "requirements" and source_run:
        from app.graph.nodes.requirements import _request_for_requirement_node
        from app.services.prd_repair_draft import prepare_repair_retry
        from app.workspace.spec_documents import workflow_artifact_root

        # 重试会清掉一次性交互。先从失败现场恢复已合并问答的真实请求，不将回答充当确认。
        submitted = facts.values.get("application_planning_interaction") or {}
        if submitted.get("action") in {"answer", "revise"}:
            state["request"] = _request_for_requirement_node(facts.values, submitted)
        baseline = (state.get("requirement_spec") or {}).get("sourceSha256", "")
        if prepare_repair_retry(workflow_artifact_root(state), thread_id, source_run, facts.source, baseline):
            state["prd_repair_retry"] = {"source": source_run, "run": run_id}
        elif submitted.get("action") in {"answer", "revise"}:
            # 传输或工具参数失败时还没有可修复的原稿。重放原修改或回答，避免把未修改的草稿当作成功。
            state["application_planning_interaction"] = dict(submitted)
            if baseline:
                state["prd_repair_retry"] = {"run": run_id, "revision": "1"}
            state["clarification"] = facts.values.get("clarification") or {}
            state["request"] = facts.values.get("request", "")
    state.pop("lifecycle", None)
    record = await observe_execution_started(workspace=workspace, project_id=application_id,
        thread_id=thread_id, run_id=run_id, workflow_scope="application_planning", first_node=node)
    observability = _recovery_observability(run_id=run_id, thread_id=thread_id, project_id=application_id, workspace=workspace)
    state["observability"] = observability
    return NativeRecoveryRuntimeContext(source_execution=record, child_execution=record,
        recovery_plan=SimpleNamespace(target_node=node), new_run_id=run_id, thread_id=thread_id,
        project_id=application_id, workspace=workspace, workflow_scope="application_planning", graph=graph,
        fork_config={"configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": str(uuid4())}},
        observation_config={"configurable": {"thread_id": thread_id}}, fork_snapshot=SimpleNamespace(values=state),
        lifecycle_payload=None, workspace_lease=None, observability=observability, heartbeat_task=None, restart_node=True)

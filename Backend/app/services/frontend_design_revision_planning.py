"""用原 Unit 候选和编译链重建待确认的前端工程设计任务。"""

from app.services.build_task_confirmation import build_task_confirmation_read_model
from app.services.build_task_plan_lifecycle import _dag_gate_errors
from app.services.dag_planning_orchestrator import plan_dag_sequential
from app.services.planning_frozen import plain_json
from app.services.scope_assembly import _scope_review_task_ids
from app.workspace.planning_interruption_documents import load_pending_revision_candidates
from app.workspace.task_documents import build_planning_provenance


def revision_candidate_source(plan, identity):
    """普通文字修订沿用原生成证据，设计修订绑定本轮重新验证的候选。"""
    return (plan.get("revision") or {}).get("candidateSource") or {
        "workflow_run_id": identity.workflow_run_id, "planning_run_id": identity.planning_run_id,
        "input_fingerprint": identity.input_fingerprint,
    }


def _affected_units(old_inputs, new_inputs):
    """比较冻结职责、文件操作及依赖闭包，将共享变化传播给消费者。"""
    old_slices = old_inputs.build_context.get("frontend_design_slices", {})
    new_slices = new_inputs.build_context.get("frontend_design_slices", {})
    old_requirements = old_inputs.requirements().generation_requirements_by_unit
    new_requirements = new_inputs.requirements().generation_requirements_by_unit
    changed = {key for key in old_slices.keys() | new_slices.keys() if old_slices.get(key) != new_slices.get(key)}
    changed.update(key for key in old_requirements.keys() | new_requirements.keys()
                   if old_requirements.get(key) != new_requirements.get(key))
    # 即使公开接口未改，消费变化模块的任务也需要按当前依赖重新编译。
    for slices in (old_slices, new_slices):
        for _ in slices:
            downstream = {key for key, record in slices.items()
                          if any(f"frontend:shared:{module['module_id']}" in changed
                                 for module in record["shared_dependencies"])}
            if downstream <= changed:
                break
            changed.update(downstream)
    return changed


def _task_contract(task):
    """比较平台重编译合同，忽略由用户覆写的文字和额外依赖。"""
    extra = set((task.get("approved_revision") or {}).get("additional_dependencies", ()))
    return {**{key: task.get(key) for key in (
        "unit_id", "owner", "source_refs", "target_files", "allowed_paths", "change_scope", "frontend_design",
        "deliverables", "acceptance_checks", "business_acceptance_checks",
    )}, "dependencies": [key for key in task.get("dependencies", ()) if key not in extra]}


def _current_files(candidate, plan):
    """复用设计之外的候选时，保留当前草稿已经纠正的文件，仍须通过原候选校验。"""
    data = candidate.model_dump(mode="json")
    for task in data["tasks"]:
        current = plan["task_registry"].get(task["id"])
        if (current and current["unit_id"] == task["unit_id"] and not current.get("frontend_design")
                and current.get("change_scope") != task.get("change_scope")):
            for key in ("target_files", "allowed_paths", "change_scope", "deliverables"):
                task[key] = current[key]
    return type(candidate).model_validate(data)


async def _restore_approved_revisions(candidate, plan, context, changed_units, settings, policy, source, edits):
    """复用未变化的用户调整，变化合同交给原文字模型定向复核。"""
    from app.services.dag_planning_revision import Revision, _apply_edits, _suggest

    registry = candidate["task_registry"]
    old_registry = plan["task_registry"]
    review = build_task_confirmation_read_model(candidate, context.scope, project_plan=context.project_plan,
                                                build_context=context.build_context)
    editable = {item["id"] for item in review["reviewTasks"] if item["status"] == "pending"}
    unchanged, conflicts = [], {}
    replacement_fields = {edit.id: edit.model_dump(exclude={"id"}, exclude_none=True).keys() for edit in edits}
    retained = set(registry) - set(candidate["planning_provenance"]["new_task_ids"])
    old_candidates = set(plan["planning_provenance"]["new_task_ids"])
    for task_id, old in old_registry.items():
        if task_id in old_candidates and task_id not in registry and old.get("status") != "pending":
            raise ValueError(f"设计调整只能移除尚未执行的候选任务，任务 {task_id} 的状态已变化。")
        approved = old.get("approved_revision")
        current = registry.get(task_id)
        if not approved or (task_id in retained and current.get("approved_revision") == approved):
            continue
        if current is None or task_id not in editable:
            raise ValueError(f"任务 {task_id} 之前有用户调整，当前设计无法保留，请明确处理该任务后重试。")
        replacements = replacement_fields.get(task_id, ())
        if old["unit_id"] not in changed_units and _task_contract(old) == _task_contract(current):
            if preserved := {key: value for key, value in approved.items() if key not in replacements}:
                unchanged.append({"id": task_id, **preserved})
            continue
        # 标题和描述也保存于 approved_revision。仅将用户真的覆写过的字段送去合并。
        raw = source.get(old["unit_id"])
        baseline = next((task for task in raw.tasks if task["id"] == task_id), {}) if raw else {}
        previous = {key: value for key, value in approved.items()
                    if key not in replacements and (
                        key not in {"title", "description"} or value != baseline.get(key)
                    )}
        if previous:
            conflicts[task_id] = previous

    if unchanged:
        carry = Revision.model_validate({"revision_type": "task_edit", "summary": "保留原任务调整", "edits": unchanged})
        candidate = _apply_edits(candidate, carry, editable, context, allow_noop=True)
        for edit in unchanged:
            task_id = edit["id"]
            if not replacement_fields.get(task_id):
                candidate["task_registry"][task_id]["approved_revision"] = old_registry[task_id]["approved_revision"]
    if conflicts:
        revision, _ = await _suggest(context, candidate, "复核并尽量保留此前用户已修改的内容。", settings, policy,
                                     prior_revisions=conflicts)
        if revision.revision_type != "task_edit":
            raise ValueError(f"无法保留此前任务调整：{revision.summary}")
        if {edit.id for edit in revision.edits} != conflicts.keys():
            raise ValueError("前序任务调整未全部得到复核，请重新提交。")
        for edit in revision.edits:
            if edit.model_dump(exclude={"id"}, exclude_none=True) != conflicts[edit.id]:
                raise ValueError(f"任务 {edit.id} 的前序调整与新设计可能冲突，请在修改要求中明确要替换的内容。")
        candidate = _apply_edits(candidate, revision, editable, context, allow_noop=True)
    return candidate, editable


async def compile_revised_plan(state, base, old_context, design, plan, identity, revision, settings, policy,
                               *, planning_run_id, candidate_source, generate_once):
    """在内存中复用未变化候选，按新编译合同合并前序及当轮用户调整。"""
    from app.graph.nodes.task_planning_adapter import _freeze_planning_context
    from app.services.dag_planning_revision import _apply_edits

    context = _freeze_planning_context(state, base, design)
    inputs = context.inputs.sequential_inputs()
    changed_units = _affected_units(old_context.inputs.sequential_inputs(), inputs)
    source = load_pending_revision_candidates(state, **candidate_source,
                                              base_digest=identity.base_confirmed_plan_digest, scope=context.scope)
    planned = await plan_dag_sequential(
        inputs, workspace_state=state, planning_run_id=planning_run_id, workflow_run_id=context.inputs.workflow_run_id,
        thread_id=context.inputs.thread_id, policy=policy, settings=settings, generate_once=generate_once,
        reusable_candidates={key: _current_files(value, plan) for key, value in source.items() if key not in changed_units},
        persist_run=False,
    )
    assembly = planned.assembly
    candidate = plain_json(assembly.assembled_plan)
    candidate.update(confirmation_status="pending", frontend_design_binding=design.binding)
    candidate["planning_provenance"] = build_planning_provenance(
        candidate, assembly.retained_task_ids, assembly.review_task_ids, assembly.reused_task_ids, assembly.platform_task_ids,
    )
    candidate, editable = await _restore_approved_revisions(
        candidate, plan, context, changed_units, settings, policy, source, revision.edits,
    )
    if revision.edits:
        candidate = _apply_edits(candidate, revision, editable, context, allow_noop=True)
    # 文字调整可能加入额外边，按最终图重新计算审阅任务及其依赖闭包。
    review_ids, reused_ids = _scope_review_task_ids(
        candidate, current_unit_ids=set(context.build_context["required_unit_ids"]),
        retained_task_ids=assembly.retained_task_ids, candidate_task_ids=assembly.candidate_task_ids,
        platform_task_ids=assembly.platform_task_ids,
    )
    candidate["planning_provenance"] = build_planning_provenance(
        candidate, assembly.retained_task_ids, review_ids, reused_ids, assembly.platform_task_ids,
    )
    if errors := _dag_gate_errors(candidate, inputs):
        raise ValueError("调整后的计划未通过校验：" + "；".join(errors))
    return candidate, context, planned

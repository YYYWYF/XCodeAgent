"""只修改当前开发目标的待确认任务，模型没有写文件或提交正式计划的权限。"""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app.agents.messages import extract_candidate_text
from app.agents.model_factory import create_chat_model
from app.agents.model_operations import model_operation
from app.config import Settings
from app.services.backend_module_paths import pending_path_errors
from app.services.build_failure_diagnosis import task_workspace_facts
from app.services.build_task_confirmation import build_task_confirmation_read_model
from app.services.build_task_plan_lifecycle import (
    ConfirmedFrom, _abandoned_request_matches, _dag_gate_errors, _end_matching_planning_run,
    pending_compilation_context,
)
from app.services.build_task_planner import replace_build_task_plan_tasks
from app.services.frontend_implementation_design import (
    read_pending_frontend_design, revise_frontend_design, validate_frontend_design_candidate,
)
from app.services.page_development_files import page_plan_covers_current_input
from app.services.run_workers import RunCancelledError
from app.services.task_file_revision import FileChange, apply_file_changes, revision_summary
from app.services.workspace_process_registry import workspace_process_registry
from app.workspace.frontend_design_documents import remove_pending_design
from app.workspace.spec_documents import workspace_root
from app.workspace.task_documents import (
    build_task_plan_lifecycle_lock, build_task_plan_sha256,
    load_pending_build_task_plan, validate_pending_self_digest, write_pending_build_task_plan_atomic,
)

_LOGGER = logging.getLogger(__name__)

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
_Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class TaskEdit(BaseModel):
    """局部覆盖可编辑字段，交付物、必需依赖和文件授权由平台持有。"""
    model_config = ConfigDict(extra="forbid")
    id: _Short
    title: _Short | None = None
    description: _Text | None = None
    steps: list[_Short] | None = Field(default=None, max_length=30)
    acceptance: list[_Short] | None = Field(default=None, max_length=30)
    additional_dependencies: list[_Short] | None = Field(default=None, max_length=50)
    file_changes: list[FileChange] | None = Field(default=None, min_length=1, max_length=80)


class Revision(BaseModel):
    """修改摘要或无法调整的具体原因，以及受影响的任务。"""
    model_config = ConfigDict(extra="forbid")
    summary: _Text
    revision_type: Literal["task_edit", "file_edit", "frontend_design_edit", "upstream_change", "no_change"]
    edits: list[TaskEdit] = Field(default_factory=list, max_length=100)
    design_instruction: _Text | None = None

    @model_validator(mode="after")
    def validate_intent(self):
        """确保模型的分类和正文一致，不接纳未声明的混合修改。"""
        if self.revision_type == "frontend_design_edit":
            if self.design_instruction is None:
                raise ValueError("详细设计修订需要 design_instruction。")
        elif self.design_instruction is not None or bool(self.edits) != (self.revision_type in {"task_edit", "file_edit"}):
            raise ValueError("任务修订正文与 revision_type 不一致。")
        if (self.revision_type == "file_edit") != any(edit.file_changes for edit in self.edits):
            raise ValueError("文件修改必须通过 file_edit 提交实际的 file_changes。")
        return self


_PROMPT = """你是开发任务规划师。结合当前待确认版本与用户要求，只返回 JSON：
{"revision_type":"task_edit","summary":"中文调整摘要","edits":[{"id":"原任务ID",
"title":"任务名","description":"完整新描述","steps":["子任务一"],
"acceptance":["补充验收条件"],"additional_dependencies":["其他任务ID"]}]}
task_edit 仅修改标题、说明、步骤、补充验收和额外依赖，返回非空 edits，只返回受影响字段。
用户要求修正文件路径或操作时，必须使用 file_edit，不能仅改说明、步骤或补充验收。
例如 {"revision_type":"file_edit","summary":"纠正文件位置","edits":[{"id":"原任务ID",
"file_changes":[{"path":"原 change_scope 中的错误路径","new_path":"实际同名文件路径","operation":"modify"}]}]}。
fileOperations 是本次磁盘证据。仅调整受影响文件，原路径不变时省略 new_path。
add 用于真正新增，已有文件用 modify。无法确定同名文件时用 no_change 请用户指定。
不允许增删文件职责或绕过平台固定路径。页面私有和共享文件由 frontend_design_edit 调整。
列表传修改后完整列表，空列表表示清空。仅可编辑 editableIds，保留未涉及调整。
frontend_design_edit 仅在 canReviseFrontendDesign 为真时使用。待确认实施设计可以调整
组件、Hook、纯函数、模块归属、技术选型或状态所有权。提供非空 design_instruction。
用户同时明确要求任务文字、步骤或补充验收修改时，一并返回 edits，使用原任务ID。
upstream_change 用于修改已确认业务行为、UI 业务要求、正式 API 或绕过平台权限，说明应先修订对应正式产物。
no_change 用于不支持或无实质改变的要求，其 summary 解释原因。
后两类只提供 revision_type 和 summary。不能同时批准正式契约变更和任务调整。
任何分类都不得编写代码、执行命令、直接指定正式授权、必需依赖或正式验收。"""


async def _suggest(context, plan, instruction, settings, policy, *, prior_revisions=None, feedback=None):
    """用同一模型入口分类，也可按新合同定向复核前序用户调整。"""
    review = build_task_confirmation_read_model(plan, context.scope, project_plan=context.project_plan,
                                                build_context=context.build_context)
    editable = [task["id"] for task in review["reviewTasks"] if task["status"] == "pending"]
    can_revise_design = bool(plan.get("frontend_design_binding") and context.scope["type"] == "page"
                             and prior_revisions is None)
    if (not editable and not can_revise_design) or review.get("classificationBlocked"):
        raise ValueError("当前没有可修改的待执行任务。")
    tasks = [plan["task_registry"][item["id"]] for item in review["reviewTasks"]]
    for item in review["reviewTasks"]:
        task = plan["task_registry"][item["id"]]
        item["currentRevision"] = task.get("approved_revision", {})
        if item["id"] in editable and prior_revisions is None:
            item["fileOperations"] = task_workspace_facts(
                task, tasks, context.workspace_snapshot, Path(context.workspace).resolve(),
            )["file_operations"]
        if task.get("frontend_design"):
            item["frontendDesign"] = task["frontend_design"]
    data = {"target": review["targetReview"], "tasks": review["reviewTasks"], "editableIds": editable,
            "pageContract": context.build_context.get("page_implementation_contract"),
            "endpointContract": context.build_context.get("endpoint_contract"), "instruction": instruction,
            "canReviseFrontendDesign": can_revise_design}
    prompt = _PROMPT
    if feedback:
        data["validationErrors"] = feedback
        prompt += "\n上次修改未通过校验，仍以原稿和用户要求为准，针对 validationErrors 修正文件操作。"
    if prior_revisions is not None:
        data["editableIds"] = editable = [key for key in editable if key in prior_revisions]
        data["previousUserRevisions"] = prior_revisions
        prompt += ("""
只复核 previousUserRevisions 中实际提供的字段，以当前任务合同为准。
每个 ID 都必须返回且只返回其提供的字段，逐项保留原文和依赖 ID。当前轮明确要求替换的字段由平台另行应用。
任一较早的调整无法安全复用时返回 no_change，指出冲突字段和原因，整轮修订会被拒绝。""")
    model = create_chat_model(settings or Settings.from_env(), max_tokens_override=policy.model_max_tokens,
                              max_retries_override=policy.model_max_retries, timeout_seconds_override=policy.request_timeout)
    with model_operation("revise_build_tasks", business_stage="planning"):
        async with asyncio.timeout(policy.unit_session_timeout):
            reply = await model.ainvoke([SystemMessage(content=prompt),
                                         HumanMessage(content=json.dumps(data, ensure_ascii=False))])
    raw = extract_candidate_text(reply.content).strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw[3:-3].removeprefix("json").strip()
    try:
        revision = Revision.model_validate_json(raw)
    except ValidationError as exc:
        raise ValueError("模型返回的任务调整格式无效，请重试。") from exc
    return revision, set(editable)


def _apply_edits(plan, revision, editable, context, *, allow_noop=False, instruction=""):
    """从原稿复制并修改，平台生成的强制依赖和验收合同始终保留。"""
    registry = deepcopy(plan["task_registry"])
    changed, seen = False, set()
    for edit in revision.edits:
        if edit.id not in editable or edit.id in seen:
            raise ValueError("调整包含重复、已完成或不属于当前目标的任务。")
        seen.add(edit.id)
        task = registry[edit.id]
        previous = task.get("approved_revision", {})
        original = {key: task.get(key, "") for key in ("title", "description")}
        original.update({key: previous.get(key, []) for key in ("steps", "acceptance", "additional_dependencies")})
        updated = {**original, **edit.model_dump(exclude={"id", "file_changes"}, exclude_none=True)}
        if updated == original and not edit.file_changes:
            continue
        required = [key for key in task.get("dependencies", []) if key not in original["additional_dependencies"]]
        extra = updated["additional_dependencies"]
        if not set(extra) <= editable - {edit.id} or set(extra) & set(required) or len(extra) != len(set(extra)):
            raise ValueError("新增依赖必须指向当前范围内的其他任务，且不能重复。")
        if updated != original:
            task.update(title=updated["title"], description=updated["description"],
                        dependencies=required + extra, approved_revision=updated)
        changed = True
    if not changed:
        if allow_noop:
            return plan
        raise ValueError("本次调整未产生实际变化，请补充修改要求。")
    # 按平台编译器重建并行批次和拓扑顺序，再由确认门按正式输入复验。
    inputs = context.inputs.sequential_inputs()
    retained = set(registry) - set(plan["planning_provenance"]["new_task_ids"])
    compilation = pending_compilation_context(inputs, retained)
    if revision.revision_type == "file_edit":
        apply_file_changes(plan, registry, revision.edits, context, compilation, instruction)
    candidate = replace_build_task_plan_tasks(plan, list(registry.values()), compilation,
        preserve_task_contract_ids=set(registry))
    errors = candidate["task_graph"]["validation"]["errors"] or _dag_gate_errors(candidate, inputs)
    if errors:
        raise ValueError("调整后的计划未通过校验：" + "；".join(errors))
    return candidate


def _read_current(state, context, request):
    """在调用前和提交前核对真实草稿、正式基线、放弃标记及当前目标合同。"""
    plan = load_pending_build_task_plan(state)
    if not plan:
        raise ValueError("当前任务计划已不存在，请刷新。")
    identity = validate_pending_self_digest(plan)
    base = build_task_plan_sha256(context.confirmed_plan) if context.confirmed_plan else None
    scope = context.scope
    if (identity.planning_run_id != request.planning_run_id or identity.draft_digest != request.draft_digest
            or plan.get("confirmation_status") != "pending"
            or identity.base_confirmed_plan_digest != base or identity.build_execution_scope != scope
            or plan.get("build_execution_scope") != scope or scope.get("type") not in {"page", "endpoint"}
            or _abandoned_request_matches(state, request)
            or not page_plan_covers_current_input(context.workspace, scope["targetId"], plan, scope.get("apiContractId"))):
        raise ValueError("任务计划或开发要求已变化，请刷新后重新查看。")
    return plan, identity


async def revise_pending_plan(state, action, settings, policy, *, generate_once=None):
    """候选编译前后复验旧权威，成功发布后才清理旧草稿资源。"""
    from app.graph.nodes.task_planning_adapter import _assemble_planning_context, _collect_planning_context, _freeze_planning_context
    from app.services.frontend_design_revision_planning import compile_revised_plan, revision_candidate_source
    from app.workspace.planning_interruption_documents import persist_planning_interruption

    request = ConfirmedFrom(planning_run_id=action["planning_run_id"], draft_digest=action["draft_digest"])
    with build_task_plan_lifecycle_lock(workspace_root(state)):
        context = _assemble_planning_context(state, use_pending_design=True)
        if isinstance(context, dict):
            raise ValueError("任务规划上下文已变化，请刷新后重新生成任务。")
        plan, identity = _read_current(state, context, request)
        old_binding = plan.get("frontend_design_binding")
        base = _collect_planning_context(state) if old_binding and context.scope["type"] == "page" else None
        if isinstance(base, dict):
            raise ValueError("页面的正式规划依据已变化，请刷新后重试。")
        pending_design = read_pending_frontend_design(base, old_binding) if base is not None else None
        old_fingerprint = context.inputs.sequential_inputs().input_fingerprint()
    # 只对路径校验失败给一次定向反馈，重试从原稿开始，不发布中间方案。
    feedback = []
    for attempt in range(2):
        revision, editable = await _suggest(context, plan, action["instruction"], settings, policy, feedback=feedback)
        if revision.revision_type in {"upstream_change", "no_change"}:
            raise ValueError(revision.summary)
        if any(edit.id not in editable for edit in revision.edits):
            raise ValueError("调整包含已完成或不属于当前目标的任务。")
        if revision.revision_type == "frontend_design_edit":
            break
        candidate = _apply_edits(plan, revision, editable, context, instruction=action["instruction"])
        feedback = pending_path_errors(candidate, context.workspace_snapshot, workspace_root(state))
        if not feedback:
            candidate.pop("draft_identity")
            break
        if attempt:
            raise ValueError("文件操作校验未通过，原草稿已保留：" + "；".join(feedback))

    planning_run_id = f"planning-{uuid4().hex}"
    candidate_source = revision_candidate_source(plan, identity)
    candidate_context = context
    design = None
    if revision.revision_type == "frontend_design_edit":
        if pending_design is None:
            raise ValueError("当前任务没有可修订的待确认页面设计。")
        design = await revise_frontend_design(base, pending_design, action["instruction"],
                                              revision.design_instruction, revision.summary, settings, policy)
        candidate, candidate_context, planned = await compile_revised_plan(
            state, base, context, design, plan, identity, revision, settings, policy,
            planning_run_id=planning_run_id, candidate_source=candidate_source, generate_once=generate_once,
        )
        run = planned.planning_run
        candidate_source = {"workflow_run_id": run.workflow_run_id, "planning_run_id": run.planning_run_id,
                            "input_fingerprint": run.input_fingerprint, "candidate_key": run.planning_run_id}
        # 保存新 Run 独占的候选副本，旧 Run 的候选与草稿在发布前始终可读。
        persist_planning_interruption({**state, "owner_session_id": identity.owner_session_id}, run,
                                      candidate_key=run.planning_run_id)
    summary = revision_summary(plan, candidate)
    if design and design.notes:
        summary["message"] += " " + " ".join(design.notes)
    candidate["revision"] = {"sourcePlanningRunId": identity.planning_run_id, "candidateSource": candidate_source,
                             "instruction": action["instruction"], "summary": summary}
    fingerprint = candidate_context.inputs.sequential_inputs().input_fingerprint()
    with build_task_plan_lifecycle_lock(context.workspace):
        current = _assemble_planning_context(state, use_pending_design=True)
        if isinstance(current, dict) or current.inputs.sequential_inputs().input_fingerprint() != old_fingerprint:
            raise ValueError("规划依据已变化，请刷新后重试。")
        _read_current(state, current, request)
        if workspace_process_registry.is_run_cancelled(state["active_run_id"]):
            raise RunCancelledError("已停止调整任务计划。")
        if design:
            fresh_base = _collect_planning_context(state)
            if isinstance(fresh_base, dict):
                raise ValueError("页面的正式规划依据已变化，请刷新后重试。")
            validate_frontend_design_candidate(fresh_base, design)
            fresh_context = _freeze_planning_context(state, fresh_base, design)
            if fresh_context.inputs.sequential_inputs().input_fingerprint() != fingerprint:
                raise ValueError("新版任务的规划依据已变化，请刷新后重试。")
        if errors := pending_path_errors(candidate, current.workspace_snapshot, workspace_root(state)):
            raise ValueError("文件操作校验未通过，原草稿已保留：" + "；".join(errors))
        provenance = candidate.pop("planning_provenance")
        write_pending_build_task_plan_atomic(state, candidate,
            owner_session_id=identity.owner_session_id, planning_run_id=planning_run_id,
            workflow_run_id=state["active_run_id"], base_confirmed_plan_digest=identity.base_confirmed_plan_digest,
            input_fingerprint=fingerprint, build_execution_scope=context.scope,
            created_at=datetime.now(UTC).isoformat(), planning_provenance=provenance,
            frontend_design_markdown=design.markdown if design else None,
            frontend_design_binding=design.binding if design else old_binding)
        _end_matching_planning_run(state, identity.planning_run_id)
        if design and (old_binding.get("storage"), old_binding["digest"]) != (
                design.binding.get("storage"), design.binding["digest"]):
            try:
                remove_pending_design(context.workspace, old_binding)
            except (OSError, ValueError):
                _LOGGER.warning("新版草稿已发布，无法清理旧前端设计候选。", exc_info=True)
        return load_pending_build_task_plan(state), candidate_context

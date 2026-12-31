from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
import json
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from app.services.build_repair_addition import validate_repair_addition
from app.services.frontend_repair_scope import (
    expanded_page, is_design_page, page_repair_proposal, page_scope_description, validate_page_approval,
)
from app.services.build_failure_diagnosis import (
    diagnosis_only, diagnosis_sources, task_workspace_facts, unsupported_replan, validated_diagnosis,
    verified_plan_conflicts,
)
from app.services.engineering_acceptance import compile_repair_engineering_acceptance
from app.services.business_acceptance import compile_repair_business_acceptance
from app.services.build_task_planner import (
    replace_build_task_plan_tasks,
    tasks_from_build_task_plan,
)
from app.services.business_acceptance import normalize_repo_path


MAX_REPAIR_DEPTH = 1
RepairPlanner = Callable[[dict[str, Any]], dict[str, Any]]


def create_build_failure_repair_plan(
    *,
    failed_results: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    existing_repair_tasks: list[dict[str, Any]] | None = None,
    workspace_snapshot: dict[str, Any] | None = None,
    targeted_snapshot: dict[str, Any] | None = None,
    repair_planner: RepairPlanner | None = None,
    workspace: Path | None = None,
    diagnosis_scope: dict | None = None,
    project_plan: dict | None = None,
) -> dict[str, Any]:
    """为可修复构建失败生成受调度器边界约束的修复计划。"""

    tasks_by_id = {str(task.get("id")): task for task in tasks if task.get("id")}
    existing_keys = {
        _repair_key(_repair_source_ref(task))
        for task in existing_repair_tasks or []
        if isinstance(task, dict)
    }
    repair_tasks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    planner_inputs: list[dict[str, Any]] = []
    planner_outputs: list[dict[str, Any]] = []
    confirmations: list[dict[str, Any]] = []
    terminal_failures: list[dict[str, Any]] = []

    for result in failed_results:
        decision = result.get("scheduler_decision") or {}
        read_only = bool(diagnosis_scope and diagnosis_only(result))
        if decision.get("action") != "repair" and not read_only:
            continue

        parent_id = str(result.get("task_id") or "")
        if _formal_source_changed(result):
            terminal_failures.append(
                {
                    "decision": "terminal_failure",
                    "reason": "正式产物哈希已变化，不能继续使用当前 Build DAG 修复，必须重新生成任务计划。",
                    "failure_handling": "replan_build_dag",
                    "repair_input_ref": {"task_id": parent_id},
                    "tasks": [],
                }
            )
            skipped.append({"task_id": parent_id, "reason": "formal_source_changed"})
            continue
        parent_task = tasks_by_id.get(parent_id)
        if not parent_task:
            skipped.append({"task_id": parent_id, "reason": "missing_parent_task"})
            continue

        depth = _repair_depth(parent_task)
        scope_only = (depth == MAX_REPAIR_DEPTH and is_design_page(parent_task)
                      and parent_task.get("kind") == "repair" and not parent_task.get("approved_page_files")
                      and result.get("failure_category") == "plan_mismatch" and bool(result.get("change_request")))
        if scope_only:
            # 原范围修复中才发现缺少文件时，只能为同一节点申请授权，不能递归生成普通修复。
            prior = parent_task
            parent_task = tasks_by_id.get(_parent_task_id(prior))
            if (not parent_task or parent_task.get("status") != "failed"
                    or parent_task.get("frontend_design") != prior["frontend_design"]):
                skipped.append({"task_id": parent_id, "reason": "missing_parent_task"})
                continue
            source_ref = {**_repair_source_ref(prior), "failed_task_id": parent_id}
        elif depth >= MAX_REPAIR_DEPTH:
            skipped.append({"task_id": parent_id, "reason": "repair_depth_exhausted"})
            continue
        else:
            source_ref = _source_ref(parent_task, result, depth=depth + 1)
        key = _repair_key(source_ref)
        if key in existing_keys and not scope_only:
            skipped.append({"task_id": parent_id, "reason": "repair_already_exists"})
            continue

        repair_input = create_repair_planner_input(
            original_task=parent_task,
            failed_attempt=result,
            workspace_snapshot=workspace_snapshot,
            targeted_snapshot=targeted_snapshot,
            source_ref=source_ref,
        )
        if scope_only:
            repair_input["change_scope"]["policy"] = "原授权内修复已执行。仅可为同一任务申请确需的额外文件，否则终止。"
        if diagnosis_scope:
            repair_input["diagnosis_sources"] = diagnosis_sources(parent_task, tasks, project_plan or {}, diagnosis_scope)
            repair_input["diagnosis_only"] = read_only
            repair_input["workspace_snapshot"] = task_workspace_facts(
                parent_task, tasks, repair_input["workspace_snapshot"], workspace,
            )
            repair_input["diagnosis_sources"]["task_plan"]["verified_conflicts"] = verified_plan_conflicts(
                repair_input, project_plan or {}, workspace,
            )
        planner_inputs.append(repair_input)
        try:
            raw_plan = (
                repair_planner(repair_input)
                if repair_planner
                else _deterministic_repair_plan(repair_input)
            )
            # 证据不足时只纠正一次规划判断，不扩大写入权限，不让只读诊断发起修复。
            if diagnosis_scope and repair_planner and not read_only and unsupported_replan(raw_plan, repair_input):
                raw_plan = repair_planner({**repair_input, "reconsider_repair": True})
        except Exception as exc:  # pragma: no cover - defensive runtime boundary
            raw_plan = {
                "decision": "terminal_failure",
                "reason": f"RepairPlanner invocation failed: {exc}",
                "strategy": "",
                "boundaries": {},
                "repair_tasks": [],
                "failure_handling": "stop_build",
            }
        # 被阻断的验收只允许定位原因，模型不能把它升级成写代码或申请新权限。
        if read_only and (not isinstance(raw_plan, dict) or raw_plan.get("decision") != "terminal_failure"):
            raw_plan = {"decision": "terminal_failure", "reason": result.get("failure_reason")}
        if diagnosis_scope and unsupported_replan(raw_plan, repair_input):
            raw_plan = {"decision": "terminal_failure", "reason": result.get("failure_reason"),
                        "failure_handling": "stop_build"}
        page_files = []
        if not read_only and isinstance(raw_plan, dict):
            try:
                raw_plan, page_files = page_repair_proposal(raw_plan, parent_task, workspace, tasks, result)
                if scope_only and not page_files and raw_plan.get("decision") != "terminal_failure":
                    raise ValueError("原范围内修复已执行，未提供可批准的额外文件。")
            except (ValueError, OSError) as exc:
                raw_plan = {"decision": "terminal_failure", "reason": str(exc), "failure_handling": "stop_build"}
        normalized = normalize_repair_plan(
            repair_input=repair_input,
            raw_plan=raw_plan,
            parent_task=parent_task,
            result=result,
            source_ref=source_ref,
        )
        if diagnosis := validated_diagnosis(raw_plan, repair_input):
            normalized["diagnosis"] = diagnosis
            normalized["reason"] = diagnosis["reason"]
        if page_files:
            normalized["page_files"] = page_files
            normalized["requestedPaths"] = [item["path"] for item in page_files]
        elif normalized["decision"] == "requires_user_confirmation":
            _prepare_repair_addition(normalized, parent_task, result, workspace, tasks, confirmations)
        planner_outputs.append(normalized)

        if normalized["decision"] == "requires_user_confirmation":
            confirmations.append(normalized)
            continue
        if normalized["decision"] == "terminal_failure":
            terminal_failures.append(normalized)
            continue

        for task in normalized.get("tasks", []):
            repair_tasks.append(task)
            existing_keys.add(key)

    # 多个失败任务申请同一路径时，所有相关申请均失效，不按调度顺序选归属。
    terminal_failures.extend(item for item in confirmations if item["decision"] == "terminal_failure")
    confirmations = [item for item in confirmations if item["decision"] == "requires_user_confirmation"]
    decision_text = _overall_repair_decision(
        repair_tasks=repair_tasks,
        confirmations=confirmations,
        terminal_failures=terminal_failures,
    )
    status = {
        "repair": "ready",
        "requires_user_confirmation": "requires_user_confirmation",
        "terminal_failure": "terminal_failure",
    }.get(decision_text, "not_required")
    requested_paths = sorted(
        {
            path
            for confirmation in confirmations
            for path in _string_list(
                confirmation.get("requestedPaths")
                or confirmation.get("boundaries", {}).get("allowed_paths")
            )
        }
    )
    requested_resources = _deduplicated_requested_resources(
        [
            resource
            for confirmation in confirmations
            for resource in confirmation.get("requestedResources", [])
            if isinstance(resource, dict)
        ]
    )
    plan_id = _confirmation_id(planner_inputs, confirmations, requested_paths)
    return {
        "version": "0.1.0",
        "status": status,
        "generated_at": datetime.now(UTC).isoformat(),
        "source": "build_scheduler",
        "decision": decision_text,
        "planId": plan_id,
        "requestedPaths": requested_paths,
        "requestedResources": requested_resources,
        "tasks": repair_tasks if decision_text == "repair" else [],
        "repair_tasks": repair_tasks if decision_text == "repair" else [],
        "requires_user_confirmation": confirmations,
        "terminal_failures": terminal_failures,
        "reason": str(terminal_failures[0].get("reason") or "") if terminal_failures else "",
        "skipped": skipped,
        "planner_inputs": planner_inputs,
        "planner_outputs": planner_outputs,
        "summary": {
            "total": len(repair_tasks) if decision_text == "repair" else 0,
            "frontend": len([task for task in repair_tasks if task["owner"] == "frontend"]),
            "backend": len([task for task in repair_tasks if task["owner"] == "backend"]),
            "database": len([task for task in repair_tasks if task["owner"] == "database"]),
            "requires_user_confirmation": len(confirmations),
            "terminal_failure": len(terminal_failures),
        },
        "prepared_by": {
            "agent": "build-repair-planner",
            "mode": "deep_agent_constrained" if repair_planner else "deterministic",
            "source": "build_scheduler_failure_classification",
        },
    }


def _confirmation_id(inputs: list[dict], confirmations: list[dict], paths: list[str]) -> str:
    """将页面文件的具体操作、改名前路径及原文件基线绑定到待确认计划。"""
    parts = [item.get("source_ref", {}) for item in inputs]
    parts.extend({"parent": item["repair_input_ref"], "files": item["page_files"]}
                 for item in confirmations if isinstance(item, dict) and item.get("page_files"))
    return _stable_repair_plan_id(parts, paths)


def repair_confirmation_matches(plan: dict) -> bool:
    """用户确认与执行派发均按同一份清单重算确认编号。"""
    return plan.get("planId") == _confirmation_id(
        plan.get("planner_inputs", []), plan.get("requires_user_confirmation", []), plan.get("requestedPaths", []),
    )


def create_repair_planner_input(
    *,
    original_task: dict[str, Any],
    failed_attempt: dict[str, Any],
    workspace_snapshot: dict[str, Any] | None = None,
    targeted_snapshot: dict[str, Any] | None = None,
    source_ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    change_scope = original_task.get("change_scope", [])
    return {
        "version": "0.1.0",
        "original_task": original_task,
        "failed_attempt": failed_attempt,
        "change_scope": {
            "items": change_scope if isinstance(change_scope, list) else [],
            "allowed_paths": _string_list(original_task.get("allowed_paths")),
            "target_files": _string_list(original_task.get("target_files")),
            "policy": ("原授权内直接修复。确需扩大文件范围时，仅可提议本页私有文件，等待用户批准。"
                       if is_design_page(original_task) else
                       "Repair tasks must not expand the original task change_scope or allowed_paths."),
        },
        "workspace_snapshot": targeted_snapshot or workspace_snapshot or {},
        "failure_logs_refs": _failure_log_refs(failed_attempt),
        "engineering_acceptance_checks": [
            dict(item)
            for item in original_task.get("acceptance_checks", [])
            if isinstance(item, dict)
        ],
        "business_acceptance_checks": [
            dict(item)
            for item in original_task.get("business_acceptance_checks", [])
            if isinstance(item, dict)
        ],
        "constraints": {
            "max_repair_depth": MAX_REPAIR_DEPTH,
            "current_repair_depth": _repair_depth(original_task),
            "must_not_modify_scheduler_state": True,
            "must_not_change_confirmed_project_plan": True,
            "must_not_expand_contracts_without_confirmation": True,
        },
        "source_ref": source_ref or {},
        "scheduler_decision": failed_attempt.get("scheduler_decision", {}),
    }


def normalize_repair_plan(
    *,
    repair_input: dict[str, Any],
    raw_plan: dict[str, Any] | None,
    parent_task: dict[str, Any],
    result: dict[str, Any],
    source_ref: dict[str, Any],
) -> dict[str, Any]:
    """校验 RepairPlanner 输出并投射稳定路径及业务资源扩展请求。"""

    plan = raw_plan if isinstance(raw_plan, dict) else {}
    decision = str(plan.get("decision") or "").strip()
    if decision not in {"repair", "requires_user_confirmation", "terminal_failure"}:
        decision = "terminal_failure"

    normalized = {
        "decision": decision,
        "strategy": str(plan.get("strategy") or ""),
        "boundaries": _repair_boundaries(parent_task, plan.get("boundaries")),
        # 只有平台核对正式来源发生变化时才能触发工作流重新规划。
        "failure_handling": ("stop_build" if plan.get("failure_handling") == "replan_build_dag"
                             else str(plan.get("failure_handling") or "")),
        "reason": str(plan.get("reason") or ""),
        "raw_plan": plan,
        "repair_input_ref": {
            "task_id": repair_input.get("source_ref", {}).get("parent_task_id"),
            "failure_signature": repair_input.get("source_ref", {}).get(
                "failure_signature"
            ),
        },
        "tasks": [],
    }
    normalized["requestedPaths"] = _requested_repair_paths(
        parent_task,
        plan.get("boundaries"),
    )
    normalized["requestedResources"] = _requested_repair_resources(
        plan.get("boundaries")
    )
    normalized["planId"] = _stable_repair_plan_id(
        [normalized["repair_input_ref"]],
        normalized["requestedPaths"],
    )
    if decision != "repair":
        return normalized

    raw_tasks = plan.get("repair_tasks") or plan.get("tasks") or [{}]
    if not isinstance(raw_tasks, list):
        raw_tasks = [{}]
    tasks: list[dict[str, Any]] = []
    for index, raw_task in enumerate(raw_tasks):
        task = _repair_task(
            parent_task,
            result,
            source_ref,
            raw_task=raw_task if isinstance(raw_task, dict) else {},
            strategy=normalized["strategy"],
            boundaries=normalized["boundaries"],
        )
        if len(raw_tasks) > 1:
            task = {
                **task,
                "id": f"{task['id']}:{index + 1}",
                "task_id": f"{task['task_id']}:{index + 1}",
            }
        tasks.append(task)
    return {**normalized, "tasks": tasks}


def _prepare_repair_addition(
    confirmation: dict[str, Any],
    parent: dict[str, Any],
    result: dict[str, Any],
    workspace: Path | None,
    tasks: list[dict[str, Any]],
    pending: list[dict[str, Any]],
) -> None:
    """将可独立修复的后端计划缺口绑定为待批准的单个新增文件。"""
    requested = confirmation["boundaries"].pop("requested_add", None)
    endpoint_mismatch = (
        result.get("failure_category") == "plan_mismatch"
        and parent.get("owner") == "backend"
        and str(parent.get("unit_id") or "").startswith("backend:module:")
    )
    if requested is None and not endpoint_mismatch:
        return
    try:
        if not endpoint_mismatch or confirmation["requestedResources"]:
            raise ValueError("此修复需要调整任务或业务范围，请更新任务计划后继续。")
        if not isinstance(requested, dict) or set(requested) != {"path", "description"}:
            raise ValueError("修复计划未指定一个可由当前任务独立新增的 Java 文件，请调整任务计划后继续。")
        path, description = requested["path"], requested["description"]
        if not isinstance(path, str) or not isinstance(description, str) or not description.strip():
            raise ValueError("修复新增文件缺少精确路径或用途说明。")
        validate_repair_addition(path, workspace, tasks)
        previous = next((item for item in pending if item.get("addition", {}).get("path", "").casefold() == path.casefold()), None)
        if previous is not None:
            reason = f"多个修复任务申请新增 {path}，请先明确文件归属。"
            previous.update(decision="terminal_failure", reason=reason, failure_handling="stop_build")
            raise ValueError(reason)
    except ValueError as exc:
        confirmation.update(decision="terminal_failure", reason=str(exc), failure_handling="stop_build")
        return

    confirmation["addition"] = {"path": path, "operation": "add", "description": description.strip()[:1000]}
    confirmation["requestedPaths"] = [path]
    confirmation["planId"] = _stable_repair_plan_id([confirmation["repair_input_ref"]], [path])


def approve_repair_scope_confirmation(
    repair_task_plan: dict[str, Any],
    *,
    workspace: Path | None = None,
    current_tasks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """复验当前 DAG 和磁盘后，将确认范围编译为一次局部修复任务。"""

    inputs = [
        item
        for item in repair_task_plan.get("planner_inputs", [])
        if isinstance(item, dict)
    ]
    inputs_by_task = {
        str(item.get("source_ref", {}).get("parent_task_id") or ""): item
        for item in inputs
    }
    tasks: list[dict[str, Any]] = []
    pending = repair_task_plan.get("requires_user_confirmation", [])
    if any(isinstance(item, dict) and item.get("page_files") for item in pending):
        if (repair_task_plan.get("decision") != "requires_user_confirmation" or not current_tasks
                or not repair_confirmation_matches(repair_task_plan)):
            return {**repair_task_plan, "status": "terminal_failure", "decision": "terminal_failure",
                    "reason": "修复申请已变化，请重新核对。", "tasks": [], "repair_tasks": []}
        # 同批已规划的普通修复也要继续派发，不能在等待页面确认时丢失。
        tasks.extend(task for output in repair_task_plan.get("planner_outputs", [])
                     if output.get("decision") == "repair" for task in output.get("tasks", []))
    for confirmation in repair_task_plan.get("requires_user_confirmation", []):
        if not isinstance(confirmation, dict):
            continue
        task_id = str(confirmation.get("repair_input_ref", {}).get("task_id") or "")
        repair_input = inputs_by_task.get(task_id)
        if not repair_input:
            continue
        parent_task = repair_input.get("original_task")
        failed_attempt = repair_input.get("failed_attempt")
        source_ref = repair_input.get("source_ref")
        if not all(isinstance(item, dict) for item in (parent_task, failed_attempt, source_ref)):
            continue
        if files := confirmation.get("page_files"):
            try:
                validate_page_approval(parent_task, files, workspace, [*current_tasks, *tasks],
                                       repair_id=source_ref["failed_task_id"])
                page = expanded_page(parent_task, files)
                original = confirmation["raw_plan"]["repair_tasks"][0]
                description = (f"已批准本次修复：{page_scope_description(files)}。改名由平台完成。"
                               f"{original.get('description') or confirmation['strategy']}")
                task = _repair_task(page, failed_attempt, source_ref, strategy=confirmation["strategy"],
                                    raw_task={**original, "description": description, "change_scope": page["change_scope"]})
                tasks.append({**task, "approved_page_files": files})
            except (OSError, ValueError) as exc:
                return {**repair_task_plan, "status": "terminal_failure", "decision": "terminal_failure",
                        "reason": str(exc), "tasks": [], "repair_tasks": []}
            continue
        addition = confirmation.get("addition")
        if isinstance(addition, dict):
            try:
                path = addition["path"]
                current_parent = next((task for task in current_tasks or [] if task.get("id") == task_id), None)
                if current_parent is None or current_parent.get("status") != "failed":
                    raise ValueError("原任务已变化，当前修复授权已失效。")
                validate_repair_addition(path, workspace, [*(current_tasks or []), *tasks])
            except ValueError as exc:
                return {**repair_task_plan, "status": "terminal_failure", "decision": "terminal_failure",
                        "reason": str(exc), "tasks": [], "repair_tasks": []}

            raw_plan = confirmation["raw_plan"]
            proposals = raw_plan.get("repair_tasks")
            raw_task = proposals[0] if isinstance(proposals, list) and len(proposals) == 1 else None
            raw_task = dict(raw_task) if isinstance(raw_task, dict) else {}
            # 保留原任务的编号步骤，新增一步明确领域类型用途，并沿原任务层级执行。
            raw_task["description"] = f"1. {addition['description']}\n{parent_task.get('description') or ''}"
            tasks.append(_repair_task(parent_task, failed_attempt, source_ref, raw_task=raw_task,
                                      strategy=confirmation["strategy"], addition=addition))
            continue
        approved = normalize_repair_plan(
            repair_input=repair_input,
            raw_plan={
                "decision": "repair",
                "strategy": confirmation.get("strategy") or "Apply the user-approved bounded repair.",
                "boundaries": confirmation.get("boundaries", {}),
                "repair_tasks": [{}],
                "failure_handling": "append_repair_task_and_resume_scheduler",
            },
            parent_task=parent_task,
            result=failed_attempt,
            source_ref=source_ref,
        )
        tasks.extend(approved.get("tasks", []))
    return {
        **repair_task_plan,
        "status": "ready" if tasks else "terminal_failure",
        "decision": "repair" if tasks else "terminal_failure",
        "tasks": tasks,
        "repair_tasks": tasks,
        "approvedPlanId": repair_task_plan.get("planId"),
    }


def _requested_repair_paths(
    parent_task: dict[str, Any],
    raw_boundaries: Any,
) -> list[str]:
    """读取 Planner 请求路径；未显式提供时退回原任务精确授权范围。"""

    boundaries = raw_boundaries if isinstance(raw_boundaries, dict) else {}
    requested = _string_list(
        boundaries.get("requestedPaths")
        or boundaries.get("requested_paths")
        or boundaries.get("allowed_paths")
    )
    return requested or _string_list(parent_task.get("allowed_paths"))


def _requested_repair_resources(raw_boundaries: Any) -> list[dict[str, str]]:
    """只接受 RepairPlanner 明确列出的稳定业务资源，不从文件路径猜测。"""

    boundaries = raw_boundaries if isinstance(raw_boundaries, dict) else {}
    value = boundaries.get("requested_resources") or boundaries.get("requestedResources")
    return _deduplicated_requested_resources(
        [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
    )


def _deduplicated_requested_resources(
    resources: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """校验并去重修复扩展资源，应用级扩展必须由独立应用计划处理。"""

    result: dict[str, dict[str, str]] = {}
    for resource in resources:
        resource_type = str(resource.get("type") or "").strip()
        target_id = str(resource.get("targetId") or resource.get("target_id") or "").strip()
        if resource_type not in {"page", "endpoint", "api_contract", "data_source"} or not target_id:
            continue
        result.setdefault(
            f"{resource_type}:{target_id}",
            {"type": resource_type, "targetId": target_id},
        )
    return list(result.values())


def _stable_repair_plan_id(parts: Any, requested_paths: list[str]) -> str:
    """根据失败签名和请求路径生成可跨恢复请求复用的计划 ID。"""

    payload = json.dumps(
        {"parts": parts, "requestedPaths": requested_paths},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return sha256(payload.encode("utf-8")).hexdigest()[:16]


def append_repair_tasks_to_build_plan(
    *,
    build_task_plan: dict[str, Any],
    repair_task_plan: dict[str, Any],
    reset_existing_repair_tasks: bool = False,
) -> dict[str, Any]:
    """把修复任务追加回全局 Build DAG，保留原任务所属 Unit。"""

    repair_tasks = [
        task
        for task in repair_task_plan.get("tasks", [])
        if isinstance(task, dict) and task.get("id")
    ]
    if not repair_tasks:
        return build_task_plan

    existing_tasks = tasks_from_build_task_plan(build_task_plan)
    existing_ids = {str(task["id"]) for task in existing_tasks}
    incoming_by_id = {str(task["id"]): task for task in repair_tasks}
    if reset_existing_repair_tasks:
        existing_tasks = [
            _reset_existing_repair_task(
                task,
                incoming_by_id.get(str(task.get("id"))),
            )
            for task in existing_tasks
        ]
    next_tasks = [
        *existing_tasks,
        *[task for task in repair_tasks if str(task["id"]) not in existing_ids],
    ]
    summary = {
        **(build_task_plan.get("summary") if isinstance(build_task_plan.get("summary"), dict) else {}),
        "total": len(next_tasks),
        "pending": len([task for task in next_tasks if task.get("status", "pending") == "pending"]),
        "running": len([task for task in next_tasks if task.get("status") == "running"]),
        "completed": len([task for task in next_tasks if task.get("status") == "completed"]),
        "failed": len([task for task in next_tasks if task.get("status") == "failed"]),
        "repair": len([task for task in next_tasks if _is_repair_task(task)]),
    }
    return {
        **replace_build_task_plan_tasks(build_task_plan, next_tasks),
        "summary": summary,
        "repair_task_plan": repair_task_plan,
    }


def _reset_existing_repair_task(
    existing_task: dict[str, Any],
    incoming_task: dict[str, Any] | None,
) -> dict[str, Any]:
    """把显式恢复计划中残留的失败修复节点恢复为可调度状态。"""

    if (
        not incoming_task
        or not _is_repair_task(existing_task)
        or existing_task.get("status") in {"completed", "already_satisfied"}
    ):
        return existing_task

    now = datetime.now(UTC).isoformat()
    try:
        retry_count = max(int(existing_task.get("retry_count", 0) or 0), 0) + 1
    except (TypeError, ValueError):
        retry_count = 1
    reset_task = {
        **existing_task,
        **incoming_task,
        "status": "pending",
        "retry_count": retry_count,
        "scheduler": {
            **(
                existing_task.get("scheduler")
                if isinstance(existing_task.get("scheduler"), dict)
                else {}
            ),
            "last_action": "retry_repair_task",
            "retry_count": retry_count,
            "retry_at": now,
        },
        "updated_by": "build-repair-recovery",
        "updated_at": now,
    }
    for field in (
        "last_result_status",
        "failure_category",
        "failure_reason",
        "failure_detail",
    ):
        reset_task.pop(field, None)
    return reset_task


def close_repaired_parent_tasks(
    *,
    tasks: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    successful_repair_status_by_parent = {
        _parent_task_id(task): str(task.get("status"))
        for task in tasks
        if _is_repair_task(task)
        and task.get("status") in {"completed", "already_satisfied"}
        and _has_successful_result(task, results)
        and _parent_task_id(task)
    }
    if not successful_repair_status_by_parent:
        return tasks

    now = datetime.now(UTC).isoformat()
    return [
        {
            **task,
            "status": successful_repair_status_by_parent[str(task.get("id"))],
            "completed_by_repair": True,
            "repair_closed_at": now,
        }
        if str(task.get("id")) in successful_repair_status_by_parent
        and task.get("status") == "failed"
        else task
        for task in tasks
    ]


def _repair_task(
    parent_task: dict[str, Any],
    result: dict[str, Any],
    source_ref: dict[str, Any],
    *,
    raw_task: dict[str, Any] | None = None,
    strategy: str = "",
    boundaries: dict[str, Any] | None = None,
    addition: dict[str, str] | None = None,
) -> dict[str, Any]:
    """基于失败父任务创建受限修复任务，并继承 Unit 与来源引用。"""

    raw_task = raw_task or {}
    parent_id = str(parent_task["id"])
    repair_id = f"repair:{parent_id}:{source_ref['failure_signature'][:12]}"
    description = (
        str(raw_task.get("description") or "").strip()
        or f"修复任务 {parent_id} 的执行失败："
        f"{result.get('agent_note') or result.get('failure_category') or '实现未通过验证'}"
    )
    repair_change_scope = _repair_change_scope(
        parent_task,
        raw_task,
        strategy=strategy,
        require_parent_operations=addition is not None,
    )
    extra_paths = [addition["path"]] if addition else []
    if addition:
        repair_change_scope.append(addition)
    # 修复任务仅继承父任务的结果型工程契约，文件差异必须按本轮修复范围重新编译。
    repair_task = {
        "id": repair_id,
        "kind": "repair",
        **({"frontend_design": parent_task["frontend_design"]} if parent_task.get("frontend_design") else {}),
        **({"approved_revision": parent_task["approved_revision"]} if parent_task.get("approved_revision") else {}),
        "owner": parent_task.get("owner"),
        "task_type": parent_task.get("task_type"),
        "unit_id": parent_task.get("unit_id", "application:root"),
        "title": str(raw_task.get("title") or "").strip()
        or f"修复 {parent_task.get('title') or parent_id}",
        "description": description,
        "dependencies": [],
        "status": "pending",
        "source_refs": {
            # 后端模块修复继承精确阶段和接口范围，不能从修复 ID 猜测原任务边界。
            **{key: value for key, value in (parent_task.get("source_refs") or {}).items()
               if key in {"backend_stage", "target", "endpoint_ids", "entity_ids", "foundation_paths"}},
            "parent": (
                parent_task.get("source_refs")
                if isinstance(parent_task.get("source_refs"), dict)
                else {}
            ),
            # Java 执行器读取原任务绑定的设计，公共阶段可以覆盖多个接口。
            **(
                {
                    "endpoint_designs": [
                        dict(item)
                        for item in parent_task["source_refs"]["endpoint_designs"]
                        if isinstance(item, dict)
                    ],
                    **(
                        {"business_descriptions": list(parent_task["source_refs"]["business_descriptions"])}
                        if isinstance(parent_task["source_refs"].get("business_descriptions"), list)
                        else {}
                    ),
                }
                if isinstance(parent_task.get("source_refs"), dict)
                and isinstance(parent_task["source_refs"].get("endpoint_designs"), list)
                else {}
            ),
            # 权限切片必须作为 Repair Task 的直接只读来源，不能只埋在 parent 下。
            **(
                {
                    "authorization": dict(parent_task["source_refs"]["authorization"])
                }
                if isinstance(parent_task.get("source_refs"), dict)
                and isinstance(parent_task["source_refs"].get("authorization"), dict)
                else {}
            ),
            "repair": source_ref,
        },
        "repairs": {
            "task_id": parent_id,
            "result_task_id": result.get("task_id"),
        },
        "allowed_paths": [*_string_list(parent_task.get("allowed_paths")), *extra_paths],
        "target_files": [*_string_list(parent_task.get("target_files")), *extra_paths],
        **({"approved_add_path": addition["path"]} if addition else {}),
        "change_scope": repair_change_scope,
        "database_scope": parent_task.get("database_scope", {}),
        "approval": parent_task.get("approval", {}),
        "impact_scope": parent_task.get("impact_scope", {}),
        "can_run_in_parallel": False,
        "parallel_reason": "repair task must serialize with the failed parent scope.",
        "repair_strategy": strategy,
        "repair_boundaries": boundaries or _repair_boundaries(parent_task, {}),
        "deliverables": [
            dict(item)
            for item in parent_task.get("deliverables", [])
            if isinstance(item, dict)
        ],
        "acceptance_checks": [],
        "business_acceptance_checks": [],
        "engineering_context": parent_task.get("engineering_context", {}),
        "failure_evidence": {
            "failure_category": result.get("failure_category"),
            "failure_signature": source_ref["failure_signature"],
            "agent_note": result.get("agent_note"),
            "changed_files": result.get("changed_files", []),
            "commands": result.get("commands", []),
        },
    }
    compiled = compile_repair_engineering_acceptance(repair_task, parent_task)
    return compile_repair_business_acceptance(compiled, parent_task)


def _repair_change_scope(
    parent_task: dict[str, Any],
    raw_task: dict[str, Any],
    *,
    strategy: str,
    require_parent_operations: bool = False,
) -> list[dict[str, str]]:
    """提取 RepairPlanner 的精确修复范围，并拒绝越过父任务授权的路径。"""

    allowed_paths = _string_list(parent_task.get("allowed_paths"))
    parent_operations = {
        normalize_repo_path(item.get("path")): item.get("operation")
        for item in parent_task.get("change_scope", [])
        if isinstance(item, dict) and normalize_repo_path(item.get("path"))
    }
    parent_paths = list(parent_operations)
    raw_scope = raw_task.get("change_scope")
    result: list[dict[str, str]] = []
    if isinstance(raw_scope, list):
        for item in raw_scope:
            if not isinstance(item, dict):
                continue
            path = normalize_repo_path(item.get("path"))
            if not path or not _repair_path_allowed(path, allowed_paths, parent_paths):
                continue
            operation = str(item.get("operation") or "modify").lower()
            if require_parent_operations and operation != parent_operations.get(path):
                continue
            if operation not in {"add", "modify", "delete"}:
                operation = "modify"
            result.append(
                {
                    "operation": operation,
                    "path": path,
                    "description": str(item.get("description") or "执行受限修复。"),
                }
            )
    if result or require_parent_operations:
        return result

    # 兼容旧 RepairPlanner：只在描述明确提到某个父任务精确路径时推导 modify。
    repair_text = "\n".join(
        str(value or "")
        for value in (
            raw_task.get("title"),
            raw_task.get("description"),
            strategy,
        )
    )
    normalized_repair_text = repair_text.replace("\\", "/")
    return [
        {
            "operation": "modify",
            "path": path,
            "description": "根据修复描述修改该精确目标文件。",
        }
        for path in parent_paths
        if path in normalized_repair_text
    ]


def _repair_path_allowed(
    path: str,
    allowed_paths: list[str],
    parent_paths: list[str],
) -> bool:
    """判断 RepairPlanner 声明路径是否仍位于父任务文件授权范围。"""

    normalized = normalize_repo_path(path).casefold()
    patterns = [normalize_repo_path(item).casefold() for item in [*allowed_paths, *parent_paths]]
    for pattern in patterns:
        candidate = pattern
        if candidate.endswith("/**") and normalized.startswith(candidate[:-3].rstrip("/") + "/"):
            return True
        if fnmatch(normalized, candidate):
            return True
    return False


def _source_ref(
    parent_task: dict[str, Any],
    result: dict[str, Any],
    *,
    depth: int,
) -> dict[str, Any]:
    signature = str(
        result.get("failure_signature")
        or result.get("failure_category")
        or result.get("agent_note")
        or result.get("task_id")
        or "unknown_failure"
    )
    return {
        "type": "build_task_failure",
        "parent_task_id": parent_task["id"],
        "failed_task_id": result.get("task_id"),
        "failure_category": result.get("failure_category"),
        "failure_signature": signature,
        "repair_depth": depth,
    }


def _repair_key(source_ref: Any) -> tuple[str, str]:
    source = source_ref if isinstance(source_ref, dict) else {}
    return (
        str(source.get("parent_task_id") or source.get("failed_task_id") or ""),
        str(source.get("failure_signature") or ""),
    )


def _repair_source_ref(task: dict[str, Any]) -> dict[str, Any]:
    """读取 repair 任务附带的内部修复来源，避免污染通用来源引用。"""

    source_refs = task.get("source_refs")
    if not isinstance(source_refs, dict):
        return {}
    repair = source_refs.get("repair")
    return repair if isinstance(repair, dict) else {}


def _repair_depth(task: dict[str, Any]) -> int:
    source_ref = _repair_source_ref(task)
    try:
        return int(source_ref.get("repair_depth") or 0)
    except (TypeError, ValueError):
        return 0


def _is_repair_task(task: dict[str, Any]) -> bool:
    return task.get("kind") == "repair" or (
        _repair_source_ref(task).get("type") == "build_task_failure"
    )


def _parent_task_id(task: dict[str, Any]) -> str:
    repairs = task.get("repairs") if isinstance(task.get("repairs"), dict) else {}
    source_ref = _repair_source_ref(task)
    return str(repairs.get("task_id") or source_ref.get("parent_task_id") or "")


def _has_successful_result(task: dict[str, Any], results: list[dict[str, Any]]) -> bool:
    """确认修复任务存在 completed 或 already_satisfied 的成功结果。"""

    task_id = str(task.get("id") or "")
    return any(
        result.get("task_id") == task_id
        and result.get("status") in {"completed", "already_satisfied"}
        for result in results
    )


def _string_list(value: Any) -> list[str]:
    """把不可信数组规整为非空字符串列表。"""

    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _dict_value(value: Any) -> dict[str, Any]:
    """把不可信对象规整为字典，便于读取业务验收原因码。"""

    return dict(value) if isinstance(value, dict) else {}


def _deterministic_repair_plan(repair_input: dict[str, Any]) -> dict[str, Any]:
    result = repair_input.get("failed_attempt") if isinstance(repair_input, dict) else {}
    original_task = repair_input.get("original_task") if isinstance(repair_input, dict) else {}
    task_id = original_task.get("id") if isinstance(original_task, dict) else ""
    return {
        "decision": "repair",
        "strategy": (
            "Create a bounded repair task that fixes the failed implementation "
            "inside the original task scope, then rerun the inherited engineering and business checks."
        ),
        "boundaries": {
            "change_scope_policy": "stay_within_original_task_change_scope",
            "allowed_paths_policy": "stay_within_original_task_allowed_paths",
            "contract_policy": "do_not_change_confirmed_contracts_without_user_confirmation",
        },
        "repair_tasks": [
            {
                "title": f"修复 {task_id}",
                "description": (
                    "根据失败结果修复实现："
                    f"{result.get('agent_note') or result.get('failure_category') or '实现未通过验证'}"
                )
                if isinstance(result, dict)
                else "根据失败结果修复实现。",
            }
        ],
        "failure_handling": "append_repair_task_and_resume_scheduler",
    }


def _repair_boundaries(
    parent_task: dict[str, Any],
    raw_boundaries: Any,
) -> dict[str, Any]:
    raw = raw_boundaries if isinstance(raw_boundaries, dict) else {}
    return {
        **raw,
        "allowed_paths": _string_list(parent_task.get("allowed_paths")),
        "change_scope": parent_task.get("change_scope", []),
        "target_files": _string_list(parent_task.get("target_files")),
        "scope_policy": "must_not_expand_original_task_scope",
        "scheduler_policy": "planner_may_only_return_plan_not_mutate_state",
    }


def _failure_log_refs(result: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ("failure_logs_refs", "failure_log_refs", "logs_ref", "log_ref"):
        value = result.get(key)
        if isinstance(value, list):
            refs.extend(str(item) for item in value if str(item).strip())
        elif value:
            refs.append(str(value))
    commands = result.get("commands")
    if isinstance(commands, list):
        for command in commands:
            if isinstance(command, dict) and command.get("log_ref"):
                refs.append(str(command["log_ref"]))
    return refs


def _formal_source_changed(result: dict[str, Any]) -> bool:
    """识别业务验收发现的正式来源哈希变化，阻止在旧 DAG 上继续 Repair。"""

    evidence = result.get("business_acceptance_evidence")
    if not isinstance(evidence, list):
        return False
    return any(
        isinstance(item, dict)
        and item.get("status") == "blocked"
        and _dict_value(item.get("facts")).get("reason_code") == "formal_source_changed"
        for item in evidence
    )


def _overall_repair_decision(
    *,
    repair_tasks: list[dict[str, Any]],
    confirmations: list[dict[str, Any]],
    terminal_failures: list[dict[str, Any]],
) -> str:
    if confirmations:
        return "requires_user_confirmation"
    if terminal_failures:
        return "terminal_failure"
    if repair_tasks:
        return "repair"
    return "terminal_failure"

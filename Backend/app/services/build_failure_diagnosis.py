"""按本次失败、任务边界和正式依据定位需要重新生成的阶段。"""

from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any

from app.services.backend_module_paths import planned_file_exists
from app.services.backend_module_scope import scope_endpoint_keys, task_endpoint_keys
from app.services.execution_failure_classifier import sanitize_failure_diagnostic
from app.services.retry_guidance import prepare_retry_guidance


def diagnosis_only(result: dict) -> bool:
    """验收被阻断时允许只读诊断，保留调度器禁止直接修复的决定。"""
    return ((result.get("scheduler_decision") or {}).get("action") == "terminal_failure"
            and result.get("status") == "failed"
            and bool(result.get("business_acceptance_evidence") or result.get("acceptance_evidence")))


def diagnosis_sources(task: dict, tasks: list[dict], project: dict, scope: dict) -> dict:
    """只提供相关任务和正式资料，模型不能自行指定跳转节点或审批动作。"""
    sources = {"task_plan": {
        key: task[key] for key in ("description", "dependencies", "change_scope", "allowed_paths",
                                  "deliverables", "target_files") if task.get(key)
    }}
    # 验收所依据的正式合同已在原输入中，避免把整份合同误作任务生成的文字。
    sources["task_plan"]["checks"] = [
        {key: check[key] for key in ("kind", "description", "target_paths") if key in check}
        for field in ("acceptance_checks", "business_acceptance_checks") for check in task.get(field, [])
        if isinstance(check, dict)
    ]
    sources["task_plan"]["related_tasks"] = [
        {key: item.get(key) for key in ("id", "title", "target_files", "dependencies")}
        for item in tasks if item.get("id") != task.get("id") and (
            item.get("id") in (task.get("dependencies") or [])
            or item.get("unit_id") == task.get("unit_id") and task.get("unit_id"))
    ]
    if scope["type"] == "page" and task.get("owner") == "frontend":
        sources["product_design"] = [
            item for item in project.get("page_implementation_contracts", [])
            if item.get("pageId") == scope["targetId"]
        ]
    # 以正式注册的接口身份筛选合同，不让其他页面或同名接口成为回退依据。
    keys = scope_endpoint_keys(tasks, scope)
    if covered := task_endpoint_keys(task):
        keys &= covered
    if keys:
        sources["technical_plan"] = [
            endpoint for contract in project.get("api_contracts", []) for endpoint in contract.get("endpoints", [])
            if (contract.get("id"), endpoint.get("id")) in keys
        ]
    return sources


def task_workspace_facts(task: dict, tasks: list[dict], snapshot: dict, workspace: Path | None) -> dict:
    """逐项列出执行前清单、当前磁盘和计划创建者，不让模型按相似文件名猜测存在性。"""
    files = set((snapshot.get("backend") or {}).get("source_paths", []))
    indexed = "source_paths" in (snapshot.get("backend") or {}) and not (snapshot.get("file_manifest") or {}).get("truncated")
    creators: dict[str, list[str]] = {}
    for other in tasks:
        for item in other.get("change_scope") or []:
            if isinstance(item, dict) and item.get("operation") == "add" and item.get("path"):
                creators.setdefault(item["path"], []).append(other["id"])
    facts = []
    for change in task.get("change_scope") or []:
        if not isinstance(change, dict) or not isinstance(path := change.get("path"), str):
            continue
        relative = PurePosixPath(path)
        if relative.is_absolute() or ".." in relative.parts or any(c in path for c in "\\:*?[]"):
            continue
        present = None
        if workspace:
            try:
                present = planned_file_exists(workspace, path)
            except (OSError, RuntimeError, ValueError):
                pass  # 无法访问时保留未知，不能当成不存在。
        matches = sorted(p for p in files if p != path and p.rsplit("/", 1)[-1].casefold() == relative.name.casefold())
        facts.append({"path": path, "operation": change.get("operation"),
                      "exact_path_in_snapshot": path in files if indexed and path.startswith("backend/src/main/") else None,
                      "exact_file_now": present, "planned_creators": creators.get(path, []),
                      "different_paths_with_same_name": matches[:5]})
    return {"file_operations": facts, "entrypoints": snapshot.get("entrypoints", [])}


def _contains_quote(value: Any, quote: str) -> bool:
    """只接受原文中的连续片段，不能引用 JSON 键名或模型编造的事实。"""
    if isinstance(value, dict):
        return any(_contains_quote(item, quote) for item in value.values())
    if isinstance(value, list):
        return any(_contains_quote(item, quote) for item in value)
    return isinstance(value, str) and quote in value


def validated_diagnosis(plan: dict, repair_input: dict) -> dict | None:
    """要求上游归因同时引用本次失败和对应阶段的依据，证据不足保留原失败。"""
    diagnosis = plan.get("diagnosis") if isinstance(plan, dict) else None
    if not isinstance(diagnosis, dict) or plan.get("decision") != "terminal_failure":
        return None
    origin = diagnosis.get("origin")
    if origin not in ("task_plan", "technical_plan", "product_design"):
        return None
    source = repair_input.get("diagnosis_sources", {}).get(origin)
    result = repair_input["failed_attempt"]
    failure = [result.get(key) for key in ("failure_reason", "acceptance_evidence", "business_acceptance_evidence")]
    for key, data in (("source_quote", source), ("failure_quote", failure)):
        quote = diagnosis.get(key)
        if not isinstance(quote, str) or not 4 <= len(quote.strip()) <= 300 or not _contains_quote(data, quote):
            return None
    reason = sanitize_failure_diagnostic(ValueError(plan["reason"])) if isinstance(plan.get("reason"), str) else None
    if not reason:
        return None
    return {"origin": origin, "reason": reason, "source_quote": diagnosis["source_quote"],
            "failure_quote": diagnosis["failure_quote"]}


def _failure_summary(diagnosis: dict, planner_input: dict) -> str:
    """从已核对的证据生成一句提示，完整诊断仅用于详情和重新规划。"""
    origin = diagnosis["origin"]
    if origin == "task_plan":
        # 只说明本次失败涉及的文件，不从同名文件推断正确位置或其他任务的情况。
        for item in planner_input["workspace_snapshot"]["file_operations"]:
            if (item["operation"] == "modify" and item["exact_file_now"] is False
                    and not item["planned_creators"] and item["path"] in diagnosis["failure_quote"]):
                name = PurePosixPath(item["path"]).name
                target = name if 0 < len(name) <= 40 and name.isprintable() else "要修改的文件"
                return f"按计划中的路径找不到 {target}，请重新生成任务。"
    reason = diagnosis["reason"]
    if len(reason) <= 48 and reason.isprintable() and not any(char in reason for char in "/\\_="):
        return reason
    return {
        "task_plan": "当前计划无法满足开发要求，请重新生成任务。",
        "technical_plan": "请返回技术规划，核对接口定义。",
        "product_design": "请返回产品设计，核对页面要求。",
    }[origin]


def recovery_flow(saved: dict, failed: list[dict]) -> dict | None:
    """只消费本次仍失败的任务，多个明确原因优先回到较早的正式阶段。"""
    plan = saved.get("repair_task_plan") or {}
    if not failed or plan.get("decision") != "terminal_failure" or saved.get("clarification"):
        return None
    latest = {item["task_id"]: item for item in saved.get("build_results", []) if item.get("task_id")}
    failures = {task["id"]: task for task in failed}
    diagnoses: dict[str, list[tuple[str, str]]] = {}
    for item in plan.get("terminal_failures", []):
        task_id = item.get("repair_input_ref", {}).get("task_id")
        if task_id not in failures or latest.get(task_id, {}).get("status") != "failed":
            continue
        # 再次执行同一任务后，旧尝试的诊断不能覆盖新的失败或重试入口。
        entry = next((entry for entry in plan.get("planner_inputs", [])
                      if entry.get("failed_attempt") == latest[task_id]), None)
        if entry is None:
            continue
        if diagnosis := item.get("diagnosis"):
            detail = f"{failures[task_id].get('title') or task_id}：{diagnosis['reason']}"
            diagnoses.setdefault(diagnosis["origin"], []).append((_failure_summary(diagnosis, entry), detail))
    for origin in ("product_design", "technical_plan", "task_plan"):
        if origin not in diagnoses:
            continue
        replan = origin == "task_plan"
        summary, _ = diagnoses[origin][0]
        return {"stage": "planning" if replan else "build",
                "status": "needs_regeneration" if replan else "failed",
                "action": "redevelop" if replan else None, "failureOrigin": origin,
                "failureSummary": summary,
                "failureReason": "\n".join(detail for _, detail in diagnoses[origin])}
    return None


def replanning_guidance(tasks: Iterable[dict], failure: str):
    """重排时保留已确认的补充业务要求，旧授权路径和调度结果不作为新计划。"""
    notes = []
    for task in tasks:
        revision = task.get("approved_revision") or {}
        requirements = [*revision.get("acceptance", []), *revision.get("steps", [])]
        if requirements:
            notes.append(f"{task['id']} 已确认的补充要求：{'、'.join(requirements)}")
    text = "请核对本次失败原因，重新检查任务分工、文件范围、依赖与验收要求。"
    return prepare_retry_guidance("prepare_build_tasks", "\n".join([text, *notes])[:4000], failure)

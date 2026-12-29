"""按本次失败、任务边界和正式依据定位需要重新生成的阶段。"""

from collections.abc import Iterable
from pathlib import Path, PurePosixPath
import re
from typing import Any

from app.services.backend_module_paths import planned_file_exists
from app.services.backend_module_scope import scope_endpoint_keys, task_endpoint_keys
from app.services.execution_failure_classifier import sanitize_failure_diagnostic
from app.services.retry_guidance import prepare_retry_guidance
from app.services.task_execution_preflight import check_errors, target_errors


def _failed_checks(result: dict) -> list[dict]:
    """已通过或跳过的检查不能触发诊断，也不能被模型引用为失败证据。"""
    return [item for key in ("business_acceptance_evidence", "acceptance_evidence")
            for item in result.get(key) or []
            if isinstance(item, dict) and item.get("status") in {"blocked", "failed"}]


def diagnosis_only(result: dict) -> bool:
    """验收被阻断时允许只读诊断，保留调度器禁止直接修复的决定。"""
    return ((result.get("scheduler_decision") or {}).get("action") == "terminal_failure"
            and result.get("status") == "failed" and bool(_failed_checks(result)))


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


def _evidence_texts(value: Any) -> Iterable[str]:
    """逐条保留证据原文，不能引用 JSON 键名或拼接多个字段。"""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _evidence_texts(item)
    elif isinstance(value, str):
        yield value


def verified_plan_conflicts(repair_input: dict, project: dict, workspace: Path | None) -> list[dict]:
    """只列出能由平台复核的计划矛盾，不能从模型的失败分类反推任务有错。"""
    task = repair_input["original_task"]
    result = repair_input["failed_attempt"]
    conflicts = []
    for item in repair_input["workspace_snapshot"]["file_operations"]:
        path = item["path"]
        # 新增文件可能刚被本次执行写入。原来存在、已被改动或将由前置任务创建的文件也不能归责于计划。
        if (item["operation"] == "modify" and item["exact_file_now"] is False
                and item["exact_path_in_snapshot"] is not True and not item["planned_creators"]
                and path not in (result.get("changed_files") or [])):
            conflicts.append({"reason": f"要求修改 {path}，但文件不存在且无创建任务。", "references": [path]})
    for reason in [*target_errors(task), *check_errors(task, project)]:
        conflicts.append({"reason": reason, "references": [reason]})
    design = task.get("frontend_design")
    if workspace and design:
        from app.services.frontend_design_reuse import MissingSharedDependency, check_shared_references

        try:
            # 失败后只认已实际导入并核过导出的模块，不能根据相似名称猜测缺失依赖。
            check_shared_references(workspace, design, {})
        except MissingSharedDependency as exc:
            conflicts.append({"reason": str(exc), "references": [exc.symbol, exc.path]})
        except (OSError, ValueError, RuntimeError):
            pass  # 源码无法核验时保留原失败，不据此要求重新规划。
    return conflicts


def _matches_conflict(conflict: dict, diagnosis: dict, failure: list) -> bool:
    """要求同一条确切路径、符号或校验错误同时支持来源和失败，排除相似名称。"""
    source = diagnosis["source_quote"]
    if source not in conflict["reason"]:
        return False
    quote = diagnosis["failure_quote"]
    for ref in conflict["references"]:
        if ref not in source or ref not in quote:
            continue
        # 在报错原文中检查引用边界，防止截短文件名或符号后碰巧命中另一条冲突。
        pattern = re.compile(rf"(?<![\w$./-]){re.escape(ref)}(?![\w$./-])", re.ASCII)
        for text in _evidence_texts(failure):
            for match in re.finditer(re.escape(quote), text):
                hit = pattern.search(text, match.start(), min(len(text), match.end() + 1))
                if hit and hit.end() <= match.end():
                    return True
    return False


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
    failure = [result.get("failure_reason"), *_failed_checks(result)]
    for key, data in (("source_quote", source), ("failure_quote", failure)):
        quote = diagnosis.get(key)
        if (not isinstance(quote, str) or not 4 <= len(quote.strip()) <= 300
                or not any(quote in text for text in _evidence_texts(data))):
            return None
    if origin == "task_plan":
        # 两段真实文字不一定存在因果关系。必须指向同一个程序核实的冲突。
        if not any(_matches_conflict(item, diagnosis, failure) for item in source.get("verified_conflicts", [])):
            return None
    reason = sanitize_failure_diagnostic(ValueError(plan["reason"])) if isinstance(plan.get("reason"), str) else None
    if not reason:
        return None
    return {"origin": origin, "reason": reason, "source_quote": diagnosis["source_quote"],
            "failure_quote": diagnosis["failure_quote"]}


def unsupported_replan(plan: dict, repair_input: dict) -> bool:
    """只对明确要求重排但缺乏证据的结论发起纠正，保留正常修复及权限申请。"""
    if not isinstance(plan, dict) or plan.get("decision") != "terminal_failure":
        return False
    diagnosis = plan.get("diagnosis")
    replan = (isinstance(diagnosis, dict) and diagnosis.get("origin") == "task_plan"
              or plan.get("failure_handling") == "replan_build_dag")
    return replan and not validated_diagnosis(plan, repair_input)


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

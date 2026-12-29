"""在生成和失败诊断时复用开发阶段无需读取未生成源码的检查。"""

from collections.abc import Mapping, Sequence

from app.services.planning_frozen import plain_json
from app.services.planning_issues import ValidationIssue


def target_errors(task: Mapping) -> list[str]:
    """只检查当前职责能确定的文件边界，允许同一职责由多个交付物共同实现。"""
    if task.get("platform_executor") or task.get("kind") == "repair":
        return []
    if task.get("owner") == "frontend":
        from app.agents.frontend.task_packet import API, PAGE, SHARED, _target_operations, task_kind

        kind = task_kind(task)
        if kind in {API, PAGE, SHARED}:
            try:
                _target_operations(task, kind)
            except ValueError as exc:
                return [str(exc)]
    if not str(task.get("unit_id", "")).startswith("backend:module:"):
        return []
    from app.services.business_acceptance import _aggregate_deliverables_by_kind

    errors = []
    for item in _aggregate_deliverables_by_kind(plain_json(task.get("deliverables", ()))):
        # Repository 可由 Mapper XML 验收，其他 Java 职责不能只交配置或 XML。
        if item["kind"] in {"backend.foundation", "backend.objects", "backend.application_service",
                            "backend.upstream", "backend.endpoint_controller"} and not any(
            path.endswith(".java") for path in item["paths"]
        ):
            errors.append(f"{item['kind']} 未分配可供验收的 Java 源文件，请核对文件职责 covers。")
    return errors


def check_errors(task: dict, project: dict) -> list[str]:
    """用编译后的真实检查范围核对接口和执行条件，复用验收原始错误。"""
    from app.services.business_acceptance_verifier import (
        MISSING_ROUTE_CHECK, ROUTE_CHECKS, _runtime_check_contract_errors, check_route_contract, required_route_checks,
    )

    checks = task.get("business_acceptance_checks", [])
    missing = required_route_checks(task) - {item.get("kind") for item in checks}
    errors = [MISSING_ROUTE_CHECK] if missing else []
    for check in checks:
        problems = _runtime_check_contract_errors(check)
        if project and not problems and check.get("kind") in ROUTE_CHECKS.values():
            if reason := check_route_contract(check, project):
                problems.append(reason)
        errors.extend(problems)
    # 编译完才能确定任务实际读取的接口、字段映射和授权。绝不提前运行代码或访问数据库。
    if project and not errors and not task.get("platform_executor"):
        try:
            if str(task.get("unit_id", "")).startswith("backend:module:"):
                from app.agents.data_source.prompt_context import module_execution_inputs, task_implementation_contract

                if (task.get("source_refs") or {}).get("backend_stage") == "foundation":
                    module_execution_inputs(project, task)
                else:
                    task_implementation_contract(project, task)
            elif task.get("owner") == "frontend":
                from app.agents.frontend.project_plan_context import project_frontend_task_project_plan
                from app.agents.frontend.task_packet import API, PAGE, SHARED, task_kind

                if task_kind(task) in {API, PAGE, SHARED}:
                    project_frontend_task_project_plan(project, [task])
        except ValueError as exc:
            errors.append(str(exc))
        except (KeyError, TypeError):
            errors.append("无法生成开发输入，请核对任务引用的正式设计字段及来源映射。")
    return errors


def execution_issues(tasks: Sequence[Mapping], *, project: Mapping | None = None) -> tuple[ValidationIssue, ...]:
    """批次和候选先查文件，组装后再查平台编译的验收要求，沿用原单元反馈。"""
    issues = []
    assembled = project is not None
    formal = plain_json(project) if assembled else None
    for task in tasks:
        if task.get("status", "pending") != "pending" or task.get("kind") == "repair":
            continue
        errors = target_errors(task)
        if assembled:
            errors.extend(check_errors(plain_json(task), formal))
        if errors:
            unit, key = task["unit_id"], task["id"]
            issues.append(ValidationIssue(
                code="GLOBAL_CONTRACT_VIOLATION" if assembled else "UNIT_PATH_MISMATCH",
                level="global" if assembled else "unit", category="generation",
                unit_ids=(unit,), task_ids=(key,), retry_unit_ids=(unit,), retryable=True,
                message=f"{task.get('title') or key}：{'；'.join(errors)}",
                details={"execution_errors": errors},
            ))
    return tuple(issues)

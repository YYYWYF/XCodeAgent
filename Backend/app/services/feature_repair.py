"""将单页明确缺失的功能合成一个受限 SmallTask。证据只定位问题，不能授予写权限。"""

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable

from app.agents.small_task.scope import is_small_task_path_allowed, small_task_path_scope
from app.services.application_config import read_application_config
from app.services.build_context_resolver import resolve_confirmation_context
from app.services.development_review_files import current_review_file, reviewable_file_path
from app.services.feature_verification import Report
from app.services.page_development_files import page_build_record, page_scope
from app.services.page_task_freshness import page_task_covers_current_input
from app.services.run_workers import run_worker
from app.services.small_task import execute_small_task_batch
from app.services.small_task_scope import small_task_preflight

MAX_REPAIRS = 2
SOURCE = "feature_verification.small_task"


@dataclass(frozen=True)
class RepairDecision:
    """复验和人工核对可以同时发生，部分写入不能消除明确的规划或权限冲突。"""

    recheck: bool = False
    review_ids: frozenset[str] = frozenset()


def _page_source(root: Path, name: str) -> bool:
    """只允许精确的业务源码，排除测试、通配、跨目录与链接重定向。"""
    if not isinstance(name, str) or not name.startswith("frontend/src/") or len(name) > 1000:
        return False
    if any(char in name for char in "*?[]\\:") or reviewable_file_path(name) != name:
        return False
    path = PurePosixPath(name)
    if path.suffix not in {".ts", ".tsx", ".js", ".jsx"} or name.endswith(".d.ts"):
        return False
    if set(part.casefold() for part in path.parts) & {"tests", "__tests__", "__mocks__", "apis"}:
        return False
    if any(token in path.name.casefold() for token in (".test.", ".spec.")):
        return False
    file = root / name
    if file.resolve() != file or file.is_symlink():
        return False
    return current_review_file(root, name) if file.exists() else name.startswith("frontend/src/pages/")


def _repair_inputs(root: Path, report: Report) -> tuple[list[str], dict]:
    """使用本次 Build 的冻结计划和当前正式合同，不借其他页面或接口依赖的写入权限。"""
    saved = page_build_record(root, report.pageId)
    if not saved or saved[0]["build_run_id"] != report.buildId:
        raise ValueError("本页开发记录已变化。")
    plan = saved[1]
    if plan.get("confirmation_status") != "confirmed":
        raise ValueError("开发计划未确认。")
    scope = page_scope(report.pageId)
    context = resolve_confirmation_context(root, scope)
    project = context["project_plan"]
    contract = context["build_context"]["page_implementation_contract"]
    if not contract or contract["pageId"] != report.pageId:
        raise ValueError("未找到本页实现合同。")
    paths = set()
    for task in plan["task_registry"].values():
        if task.get("unit_id") != f"page:{report.pageId}" or task.get("owner") != "frontend":
            continue
        if not page_task_covers_current_input(task, project):
            raise ValueError("本页合同已变化。")
        if (task.get("source_refs") or {}).get("kind") == "frontend.api_module":
            continue
        # 目录或 glob 只用于检查原任务授权，不传给修复 Agent。
        with small_task_path_scope(task.get("allowed_paths") or []):
            for name in task.get("target_files") or []:
                if _page_source(root, name) and is_small_task_path_allowed(name):
                    paths.add(name)
    return sorted(paths), contract


def repair_missing_features(
    root: Path, state: dict, report: Report, context: str, publish: Callable, changes: list[dict],
) -> RepairDecision:
    """改动后全页复验。判断冲突时只复核一次，不允许因争议重复改写。"""
    missing = [row for row in report.rows if row.status == "failed"]
    if report.ready():
        report.repairNote = ""
        return RepairDecision()
    if not missing or report.repairNote:
        return RepairDecision()
    if report.repairRound >= MAX_REPAIRS:
        report.repairNote = "已自动修复 2 轮，仍有未通过项，请核对。"
        return RepairDecision()
    try:
        paths, contract = _repair_inputs(root, report)
    except (ValueError, KeyError, TypeError, OSError):
        report.repairNote = "无法确认本页最新的开发范围或规划，已暂停自动修复。"
        return RepairDecision()
    # 登录关闭时保留个人数据权限的写入限制，仅影响修复授权，不改变验收结论及建议。
    login_enabled = read_application_config(root)["auth"]["enable"]
    checks = [{
        "id": row.id, "text": row.title, "reason": row.detail,
        "evidence": [ref.model_dump(exclude={"sha256"}) for ref in row.evidence],
        "cause": row.cause.model_dump(exclude={"sha256"}),
    } for row in missing if row.cause in row.evidence and row.cause.path in paths and not row.needsReview
        and (login_enabled or not re.search(r"本人|他人|其他人|当前使用者|当前用户", row.title))]
    # 仅授权两次取证一致的直接原因文件，页面引用后端缺陷不构成页面修复权限。
    paths = sorted({item["cause"]["path"] for item in checks})
    attempt = report.repairRound + 1
    task = {
        "id": f"feature-repair-{report.id}-{attempt}", "kind": "repair", "owner": "frontend",
        "allowed_paths": paths, "target_files": paths, "repair_attempt": attempt,
        "confirmed_context": {"pageId": report.pageId, "product": context, "technical": contract},
        "business_acceptance_checks": checks,
    }
    if not checks or len(paths) > 100 or small_task_preflight(task):
        report.repairNote = "缺漏无法定位到本页已授权的源码，已暂停自动修复。"
        return RepairDecision()
    report.repairRound = attempt
    publish({item["id"] for item in checks})
    with run_worker():
        batch = execute_small_task_batch(state=state, tasks=[task], source=SOURCE)
    # SmallTask 将工具异常归一为失败，取消必须在下一次写入或模型调用之前重新检查。
    with run_worker():
        changes.extend(batch["codeChangeSets"])
        if batch["unauthorizedPaths"]:
            raise ValueError("检测到修复范围外的变更，不能放行。")
        result = batch["results"][0]
        status = result["status"]
        if status == "requires_workflow":
            report.repairNote = "修复涉及已确认的规划或接口契约，请先核对规划。"
        elif status == "requires_user_confirmation":
            report.repairNote = "修复需要本页授权外的文件，请核对修改范围。"
        elif not batch["codeChangeSets"] and (
            status == "already_satisfied" or result.get("failureCode") == "invalid_agent_output"
        ):
            # 不从自由文本猜测是否已经实现。没有差异时允许一次只读复核，仍有争议则停。
            report.repairNote = "本轮未改动源码，整页复验后仍有疑问，请核对。"
            return RepairDecision(recheck=True)
        elif status not in {"completed", "already_satisfied"}:
            report.repairNote = "自动修复未完成，请核对后重试。"
        elif not batch["codeChangeSets"]:
            report.repairNote = "本轮没有产生源码变更，保留原验收结论。"
        if not batch["codeChangeSets"]:
            return RepairDecision()
        if status in {"requires_workflow", "requires_user_confirmation"}:
            return RepairDecision(recheck=True, review_ids=frozenset(item["id"] for item in checks))
        return RepairDecision(recheck=True)

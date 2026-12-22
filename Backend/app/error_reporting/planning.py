"""创建规划工作流的错误入口，覆盖设计和技术计划，不参与开发工作流。"""

from pathlib import Path

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.error_reporting import sender
from app.error_reporting.design import capture_context, report


def _mapping(value) -> dict:
    """外部动作可能因输入格式错误失败，仅访问现有字典字段。"""
    return value if isinstance(value, dict) else {}


# 前端的文档探测有独立 runId。按生成 Run 登记工作区，避免串用其他应用的状态。
_initial_plans: dict[str, Path] = {}


def _plan_absent(root: Path) -> bool:
    """只检查文件是否存在。任一原文、索引或损坏的链接都不能视作尚未生成。"""
    for directory in (root / "plans", root / "drafts" / "plans"):
        for name in ("technical-plan.json", "technical-plan.md"):
            try:
                (directory / name).lstat()
            except FileNotFoundError:
                continue
            return False
    return True


def begin_initial_plan(state: dict, interaction: dict | None, run_id: str) -> str | None:
    """仅标记通过入口校验且没有旧版规划的首次生成，不影响工作流状态。"""
    if (not sender.enabled() or state.get("workflow_scope") != "application_planning"
            or _mapping(interaction).get("action") != "enter_planning" or not state.get("workspace")
            or state.get("technical_plan") or state.get("technical_plan_baseline")
            or state.get("technical_plan_json_path") or state.get("formal_revision")):
        return None
    try:
        root = Path(state["workspace"]).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR
        if root.is_dir() and _plan_absent(root):
            _initial_plans[run_id] = root
            return run_id
    except (OSError, ValueError, TypeError, RuntimeError):
        # 无法核实文件状态时保留原错误埋点。
        pass
    return None


def end_initial_plan(run_id: str | None) -> None:
    """提交后立即结束探测期，异常、取消和提前退出由工作流 finally 兜底。"""
    if run_id is not None:
        _initial_plans.pop(run_id, None)


def expected_plan_probe(raw: dict, exc: Exception) -> bool:
    """仅忽略首次生成期间的非正式版探测，保留真实文件异常和显式正式版读取失败。"""
    cause = exc.__cause__
    if (not _initial_plans or raw.get("action") != "read" or raw.get("confirmed", False) is not False
            or not isinstance(cause, FileNotFoundError) or not cause.filename):
        return False
    try:
        root = Path(raw["workspaceRoot"]).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR
        return (root in _initial_plans.values() and Path(cause.filename) == root / "plans" / "technical-plan.json"
                and root.is_dir() and _plan_absent(root))
    except (OSError, ValueError, TypeError, RuntimeError, KeyError):
        return False


def report_update(state: dict, node: str, update: dict, *, thread_id: str, run_id: str) -> None:
    """仅消费当前节点新形成的错误；确认门和对话恢复时不回读历史错误。"""
    if not sender.enabled() or state.get("workflow_scope") != "application_planning":
        return
    if update.get("status") not in ("failed", "requires_user_input"):
        return
    if node == "technical_planning_generate" and update.get("technical_plan_candidate"):
        # 已生成可提交的候选，本次仍在继续，不回报修复过程中的校验信息。
        return
    if node == "technical_planning_review" and update.get("technical_plan_edit_error"):
        report(capture_context(state, node, thread_id=thread_id, run_id=run_id),
               "technical_plan_edit_error", message=update["technical_plan_edit_error"],
               action="edit_technical_plan")
        return
    if node not in {"product_planning", "technical_planning_generate", "technical_planning_confirm"}:
        return
    clarification = _mapping(update.get("clarification"))
    errors = clarification.get("errors")
    repair_errors = update.get("technical_plan_repair_errors")
    # 生成失败时展示层只保留前八条，确认失败时展示层可能比修复列表更完整。
    if isinstance(repair_errors, list) and (not isinstance(errors, list) or len(repair_errors) > len(errors)):
        errors = repair_errors
    if errors or clarification.get("mode") in ("technical_plan_generation_error", "project_plan_dependency_validation_error"):
        report(capture_context(state, node, thread_id=thread_id, run_id=run_id),
               "clarification.errors", errors=errors, message=clarification.get("message"))

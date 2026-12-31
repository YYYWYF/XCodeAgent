"""在授权后的页面任务内执行文件操作，不开放通用重命名或删除工具。"""

from contextvars import ContextVar
from hashlib import sha256
import os
from pathlib import Path

from app.services.frontend_design_contracts import design_source_path
from app.services.frontend_repair_scope import _signature, expanded_page, validate_page_approval
from app.workspace.spec_documents import workspace_root

_BASELINES: ContextVar[dict[str, dict | None] | None] = ContextVar("page_repair_baselines", default=None)


def pending_creation(path: str) -> bool:
    """只有本次批准且尚未由工具排他创建的目标需要额外保护。"""
    baselines = _BASELINES.get()
    return baselines is not None and path in baselines and baselines[path] is None


def approved_edit_error(path: str, root: Path, original: bytes | None) -> str:
    """用工具即将写回的原文核对文件身份和内容，避免授权后被替换。"""
    baselines = _BASELINES.get()
    if baselines is None or path not in baselines:
        return ""
    baseline = baselines[path]
    if baseline is None:
        return "新增文件尚未由本次修复创建，不能覆盖外部文件。"
    if original is None:
        return "已授权的修改目标不存在，不能重新创建。"
    info = design_source_path(root, path.removeprefix("/")).stat()
    if (str(info.st_dev) != baseline["device"] or str(info.st_ino) != baseline["inode"]
            or sha256(original).hexdigest() != baseline["digest"]):
        return "文件与本次授权的版本不一致，无法写入。"
    return ""


def record_approved_write(path: str, root: Path, digest: str, previous: tuple | None = None) -> None:
    """只有授权工具实际写回后才能更新本次修复的文件基线。"""
    baselines = _BASELINES.get()
    if baselines is not None and path in baselines:
        if previous is None:
            info = design_source_path(root, path.removeprefix("/")).stat()
            previous = (info.st_dev, info.st_ino)
        baselines[path] = {"device": str(previous[0]), "inode": str(previous[1]), "digest": digest}


def _rename(root: Path, file: dict) -> None:
    """保留原始字节，不覆盖并发出现的同名文件，不向模型暴露删除能力。"""
    source = design_source_path(root, file["from"])
    target = design_source_path(root, file["path"])
    if _signature(root, file["from"]) != file["baseline"]:
        raise ValueError(f"改名前原文件发生变化：{file['from']}。")
    if os.name == "nt":
        # Windows 的 rename 在目标已存在时失败，所有读取句柄均已关闭。
        source.rename(target)
    else:
        # POSIX rename 可能覆盖目标。先排他建立同目录硬链接，核实身份后移除旧目录项。
        os.link(source, target, follow_symlinks=False)
        info = target.lstat()
        if (str(info.st_dev) != file["baseline"]["device"] or str(info.st_ino) != file["baseline"]["inode"]
                or info.st_nlink != 2 or not os.path.samestat(info, source.lstat())):
            raise ValueError("改名期间文件身份发生变化，已停止。")
        source.unlink()
    if _signature(root, file["path"]) != file["baseline"]:
        raise ValueError("改名后文件与批准的原文不一致。")


def run_approved_page_repair(state: dict, task: dict, mutations: set, run):
    """只消费当前已批准的修复，复核权限后自动调用原前端 Agent 并验证创建结果。"""
    from app.services.build_repair_planner import repair_confirmation_matches

    plan = state.get("repair_task_plan") or {}
    parent_id = task.get("repairs", {}).get("task_id")
    files = task["approved_page_files"]
    try:
        if (task.get("kind") != "repair" or not plan.get("approvedPlanId")
                or plan.get("decision") != "repair" or plan["approvedPlanId"] != plan.get("planId")
                or not repair_confirmation_matches(plan)
                or not any(item.get("page_files") == files and item["repair_input_ref"]["task_id"] == parent_id
                           for item in plan.get("requires_user_confirmation", []))):
            raise ValueError("页面修复缺少对应的用户授权。")
        parent = next((item["original_task"] for item in plan["planner_inputs"]
                       if item["original_task"]["id"] == parent_id), None)
        if not parent:
            raise ValueError("无法核对原页面任务。")
        root = workspace_root(state).resolve(strict=True)
        validate_page_approval(parent, files, root, state["tasks"], repair_id=task["id"])
        expected = expanded_page(parent, files)
        if any(task[key] != expected[key] for key in (
                "target_files", "allowed_paths", "change_scope", "frontend_design", "deliverables")):
            raise ValueError("修复文件与批准的页面范围不匹配。")
        for item in files:
            if item["operation"] == "rename":
                mutations.add(item["from"])
                _rename(root, item)
    except (OSError, ValueError) as exc:
        return [{"task_id": task["id"], "status": "failed", "failure_category": "repair_scope_stale",
                 "failure_reason": str(exc)}]
    baselines = {"/" + item["path"]: item.get("baseline") for item in files}
    token = _BASELINES.set(baselines)
    try:
        results = run()
        pending = [path for path, baseline in baselines.items() if baseline is None]
        if pending:
            for result in results:
                if result.get("status") in {"completed", "already_satisfied"}:
                    result.update(status="failed", failure_category="repair_addition_missing",
                                  failure_reason="本次修复未实际创建授权文件：" + "、".join(sorted(pending)))
        return results
    finally:
        _BASELINES.reset(token)

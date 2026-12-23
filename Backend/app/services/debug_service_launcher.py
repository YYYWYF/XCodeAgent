"""接口调试的独立后端进程管理。"""

from pathlib import Path
from typing import Any

from app.services.backend_process_registry import backend_launch_lock
from app.services.backend_project_launcher import (
    launch_backend_project,
    stop_workspace_backend_project,
)
from app.services.preview_diagnostics import diagnostic_from_exception
from app.services.preview_runtime_state import (
    begin_backend_attempt, finish_backend_attempt, mark_interrupted_attempt,
    read_record, record_progress, record_service_stop,
)
from app.services.project_launcher import LaunchProgressCallback, _application_has_no_backend_business
from app.services.template_reconcile.desired import is_frontend_only_workspace


def restart_debug_backend(
    workspace: str | Path, *, on_progress: LaunchProgressCallback | None = None,
) -> dict[str, Any]:
    """独立启动或重启后端，并沿用同应用的进程和构建锁。"""
    root = Path(workspace).expanduser().resolve()
    with backend_launch_lock(root):
        # 先停止旧进程再清空该端日志；停止失败时保留原进程记录供重试。
        stopped = stop_workspace_backend_project(root)
        if stopped.get("status") == "failed":
            return {"status": "failed", "message": stopped["message"], "failed_stage": "stop", "backend": stopped}
        attempt = begin_backend_attempt(root)

        def report(message: str) -> None:
            """实时更新当前服务，供右侧状态与日志订阅显示。"""
            record_progress(root, "backend", "running", message)
            if on_progress:
                on_progress("backend", "running", message)

        try:
            if is_frontend_only_workspace(root):
                result = {
                    "status": "skipped",
                    "reason": "frontend_only_application",
                    "message": "当前应用为纯前端工程，无需启动本地后端服务。",
                }
            elif _application_has_no_backend_business(root):
                result = {"status": "skipped", "message": "当前应用无后端业务实体与 API 契约。"}
            else:
                report("正在启动后端服务…")
                result = launch_backend_project(root, on_progress=report)
                result.pop("_process", None)
        except Exception as exc:
            stage = "backend_start"
            result = {"status": "failed", "message": str(exc), "failed_stage": stage,
                      "diagnostics": [diagnostic_from_exception(root, stage, exc)]}
        finish_backend_attempt(root, result)
        return {**result, "attempt_id": attempt, "backend": result}


def recover_interrupted_debug_backend(workspace: str) -> None:
    """清理未完成的独立后端启动，保留已提交的结果。"""
    root = Path(workspace).resolve()
    with backend_launch_lock(root):
        if read_record(root)["backend"].get("status") != "starting":
            return
        result = stop_workspace_backend_project(root)
        if result.get("status") != "failed":
            record_service_stop(root, "backend", result)
        mark_interrupted_attempt(root, layer="backend", scoped=True)

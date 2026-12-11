from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from app.services.backend_project_launcher import (
    find_backend_project_root,
    launch_backend_project,
    stop_backend_project,
    stop_workspace_backend_project,
)
from app.services.frontend_project_launcher import (
    _find_frontend_package_json,
    launch_frontend_project,
    stop_frontend_project,
)
from app.services.frontend_node_runtime import FrontendNodeError, FrontendNodeRuntime, resolve_frontend_node
from app.services.backend_runtime_jar import BACKEND_PROCESS_FILENAME, read_backend_process_record
from app.services.preview_authorization_advisory import get_preview_authorization_advisory
from app.services.stage_prerequisites import frontend_only_development, frontend_only_scope
from app.utils.process_liveness import pid_is_running


LaunchProgressCallback = Callable[[str, str, str], None]
LaunchValidationProgressCallback = Callable[[dict[str, Any]], None]


def _empty_list(value: Any) -> bool:
    """判断是否为"存在且为空"的列表；字段缺失或类型不符都不算空。"""

    return isinstance(value, list) and len(value) == 0


def _plan_declares_no_backend_business(root: Path) -> bool | None:
    """从 TechnicalPlan 判定是否无后端业务；计划文件不可用时返回 None。"""

    plan_path = root / WORKSPACE_ARTIFACT_DIR / "plans" / "technical-plan.json"
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(plan, dict):
        return None
    return _empty_list(plan.get("entities")) and _empty_list(plan.get("api_contracts"))


def _lifecycle_declares_no_backend_business(root: Path) -> bool | None:
    """从 lifecycle 的已确认产物判定是否无后端业务；状态文件不可用时返回 None。"""

    lifecycle_path = root / WORKSPACE_ARTIFACT_DIR / "application-lifecycle.json"
    try:
        lifecycle = json.loads(lifecycle_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(lifecycle, dict):
        return None
    artifacts = lifecycle.get("developmentArtifacts")
    if not isinstance(artifacts, dict):
        return None
    # 产物进度按对象 id 建字典：没有任何实体与接口即纯前端运行时。
    entities = artifacts.get("entities")
    endpoints = artifacts.get("endpoints")
    if not isinstance(entities, dict) or not isinstance(endpoints, dict):
        return None
    return not entities and not endpoints


def _application_has_no_backend_business(root: Path) -> bool:
    """工作区无后端业务实体且无 API 契约时，视为纯前端运行时。

    与 integration_test_runner._application_has_no_backend_business 同样的判定，
    但直接读工作区状态文件，因为启动入口只有 workspace_path 而无 Graph state。

    计划文件优先，缺失时回退读 lifecycle：发起新迭代会清空 `.devagentstudio/plans`，
    此时"计划文件不存在"只说明还没规划，**不等于"需要后端"**——按后者处理会让纯前端
    应用白白拉起一个后端（慢、占端口，且本机没有 java 时直接启动失败、连预览都看不到）。
    两处状态都读不到时才保守认为需要后端。
    """

    declared = _plan_declares_no_backend_business(root)
    if declared is not None:
        return declared
    return _lifecycle_declares_no_backend_business(root) is True


def _confirmed_plan_requests_frontend_only(root: Path) -> bool:
    """让独立预览重启沿用当前已确认页面计划的仅前端范围。"""

    plan_path = root / WORKSPACE_ARTIFACT_DIR / "plans" / "build-task-plan.json"
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(plan, dict) or plan.get("confirmation_status") != "confirmed":
        return False
    scope = plan.get("build_execution_scope")
    return frontend_only_scope(scope if isinstance(scope, dict) else None)


def launch_project_preview(
    workspace_path: str | Path,
    *,
    on_progress: LaunchProgressCallback | None = None,
    force_restart: bool = False,
    frontend_only: bool | None = None,
) -> dict[str, Any]:
    """串行维护标准预览；独立入口从已确认计划恢复仅前端范围。"""
    from app.services.backend_process_registry import backend_launch_lock
    from app.services.preview_runtime_state import begin_attempt, finish_attempt, record_progress

    root = Path(workspace_path).expanduser().resolve()
    frontend_only = (
        _confirmed_plan_requests_frontend_only(root)
        if frontend_only is None
        else frontend_only
    )
    with backend_launch_lock(root):
        # 在清空本轮日志前停止旧进程，避免旧输出污染新的诊断证据。
        if force_restart:
            frontend_stop = stop_frontend_project(root)
            backend_stop = stop_workspace_backend_project(root)
            if any(part.get("status") == "failed" for part in (frontend_stop, backend_stop)):
                result = {"status": "failed", "message": "旧服务停止失败，未启动新的服务。", "failed_stage": "stop", "frontend": frontend_stop, "backend": backend_stop}
                finish_attempt(root, result)
                return result
        attempt_id = begin_attempt(root)

        def report(stage: str, status: str, message: str) -> None:
            """同时向公共状态和调用者推送阶段变化。"""
            record_progress(root, stage, status, message)
            if on_progress:
                on_progress(stage, status, message)

        try:
            # Maven 可能耗时较长，前端仍使用本轮预览开始时选中的 Node。
            node_runtime = resolve_frontend_node(root) if _find_frontend_package_json(root) else None
            result = _launch_project_preview(
                root, on_progress=report, force_restart=force_restart, node_runtime=node_runtime,
                frontend_only=frontend_only,
            )
        except FrontendNodeError as exc:
            from app.services.preview_diagnostics import make_diagnostic

            result = {
                "status": "failed", "message": str(exc), "failed_stage": "frontend_start",
                "frontend": {"status": "failed", "message": str(exc)},
                "diagnostics": [make_diagnostic(stage="frontend_start", category="dependency", message=str(exc))],
            }
        except Exception as exc:
            from app.services.preview_diagnostics import diagnostic_from_exception

            result = {"status": "failed", "message": str(exc), "failed_stage": "launch", "diagnostics": [diagnostic_from_exception(root, "launch", exc)]}
        finish_attempt(root, result)
        if result["status"] == "running":
            result["authorization_advisory"] = get_preview_authorization_advisory(root)
        return {**result, "attempt_id": attempt_id}


def _launch_project_preview(
    workspace_path: str | Path,
    *,
    on_progress: LaunchProgressCallback | None = None,
    force_restart: bool = False,
    node_runtime: FrontendNodeRuntime | None = None,
    frontend_only: bool = False,
) -> dict[str, Any]:
    """按工作区工程结构启动应用预览；仅前端模式不探测后端环境。"""

    def report(stage: str, status: str, message: str) -> None:
        """把启动阶段进度转发给调用方，供节点流式展示真实耗时阶段。"""

        if on_progress is not None:
            on_progress(stage, status, message)

    root = Path(workspace_path).expanduser().resolve()
    report("structure", "running", "正在识别工程结构…")
    backend_project_root = find_backend_project_root(root)
    no_backend_business = _application_has_no_backend_business(root)
    report("structure", "completed", "工程结构识别完成")
    backend_process = None
    if frontend_only or backend_project_root is None or no_backend_business:
        backend = {
            "status": "skipped",
            "reason": (
                "frontend_only_scope"
                if frontend_only
                else "no_backend_business"
                if no_backend_business
                else "backend_project_missing"
            ),
            "message": (
                "本次仅开发前端，已跳过后端环境检查与后端启动。"
                if frontend_only
                else "应用无后端业务实体与 API 契约，跳过后端启动。"
                if no_backend_business
                else "未识别到后端 Maven 工程，已跳过后端启动。"
            ),
            "workspace": str(root),
            "failed_stage": None,
        }
        report("backend", "skipped", backend["message"])
    else:
        report("backend", "running", "正在构建并启动后端服务，完成后进入前端启动…")
        backend = launch_backend_project(root, on_progress=lambda message: report("backend", "running", message))
        backend_process = backend.pop("_process", None)
        if backend.get("status") == "failed":
            report(
                "backend",
                "failed",
                str(backend.get("message") or "Java 后端启动失败。"),
            )
            return {
                "status": "failed",
                "message": str(backend.get("message") or "Java 后端启动失败。"),
                "workspace": str(root),
                "preview_url": None,
                "package_json_path": None,
                "server": None,
                "datasource_type": None,
                "backend": backend,
                "frontend": None,
                "failed_stage": backend.get("failed_stage") or "backend_start",
                "diagnostics": backend.get("diagnostics", []),
            }
        report(
            "backend",
            "completed",
            str(backend.get("message") or "后端服务已就绪。"),
        )

    report("frontend", "running", "正在启动前端服务并等待健康检查就绪…")
    frontend_options: dict[str, Any] = {}
    if force_restart:
        frontend_options["force_restart"] = True
    if node_runtime is not None:
        frontend_options["node_runtime"] = node_runtime
    frontend = launch_frontend_project(root, **frontend_options)
    if frontend.get("status") == "failed":
        if backend_process is not None:
            stop_backend_project(backend, backend_process)
        report(
            "frontend",
            "failed",
            str(frontend.get("message") or "前端启动失败。"),
        )
        return {
            **frontend,
            "status": "failed",
            "message": str(frontend.get("message") or "前端启动失败。"),
            "workspace": str(root),
            "datasource_type": None,
            "backend": backend,
            "frontend": frontend,
            "failed_stage": "frontend_start",
        }

    report(
        "frontend",
        "completed",
        str(frontend.get("message") or "前端服务已就绪。"),
    )
    backend_skipped = backend.get("status") == "skipped"
    report(
        "ready",
        "completed",
        "前端服务已就绪，可以开始预览。" if backend_skipped else "前后端服务均已就绪，可以开始预览。",
    )
    return {
        **frontend,
        "status": "running",
        "message": (
            "前端项目已启动并就绪，本次未检查或启动后端。"
            if frontend_only
            else "前端项目已启动并就绪，未启动后端服务。"
            if backend_skipped
            else "Java 后端与前端项目均已启动并就绪。"
        ),
        "workspace": str(root),
        "datasource_type": None,
        "backend": backend,
        "frontend": frontend,
        "failed_stage": None,
    }


def stop_preview_service(
    workspace_path: str | Path, layer: Literal["frontend", "backend"], attempt_id: str,
) -> dict[str, Any]:
    """串行停止指定标准预览进程，避免迟到请求影响新的启动尝试。"""

    from app.services.backend_process_registry import backend_launch_lock
    from app.services.preview_runtime_state import read_record, record_service_stop, service_attempt_id

    root = Path(workspace_path).expanduser().resolve()
    with backend_launch_lock(root):
        if not attempt_id or service_attempt_id(read_record(root), layer) != attempt_id:
            raise ValueError("服务启动记录已变化，请刷新状态后再停止。")
        stop = stop_frontend_project if layer == "frontend" else stop_workspace_backend_project
        result = stop(root)
        if result["status"] == "failed":
            raise RuntimeError(result["message"])
        record_service_stop(root, layer, result)
        return {"status": "stopped", "message": result["message"], layer: result}


def stop_project_preview(workspace_path: str | Path) -> dict[str, Any]:
    """停止指定工作区已启动的前后端预览进程。"""

    root = Path(workspace_path).expanduser().resolve()
    frontend = stop_frontend_project(root)
    ui_design_frontend = stop_frontend_project(root, runtime_subdir="launch-ui-design")
    backend = stop_workspace_backend_project(root)
    failed_parts = [
        name
        for name, result in (
            ("frontend", frontend),
            ("ui_design_frontend", ui_design_frontend),
            ("backend", backend),
        )
        if result.get("status") == "failed"
    ]
    result = {
        "status": "failed" if failed_parts else "stopped",
        "message": (
            "部分预览服务停止失败：" + "、".join(failed_parts)
            if failed_parts
            else "工作区预览服务已停止。"
        ),
        "workspace": str(root),
        "frontend": frontend,
        "ui_design_frontend": ui_design_frontend,
        "backend": backend,
    }
    from app.services.preview_runtime_state import finish_attempt

    # 外部删除后的停机仍需清理进程登记，但不能为了保存停止状态重建项目目录。
    if root.is_dir():
        finish_attempt(root, result)
    return result


def stop_standard_project_preview(workspace_path: str | Path) -> dict[str, Any]:
    """只停止标准项目预览，避免模板验收影响 UI Design 等独立 Runtime。"""

    root = Path(workspace_path).expanduser().resolve()
    frontend = stop_frontend_project(root)
    backend = stop_workspace_backend_project(root)
    failed_parts = [
        name
        for name, result in (("frontend", frontend), ("backend", backend))
        if result.get("status") == "failed"
    ]
    result = {
        "status": "failed" if failed_parts else "stopped",
        "message": "部分标准预览服务停止失败：" + "、".join(failed_parts) if failed_parts else "标准项目预览已停止。",
        "workspace": str(root),
        "frontend": frontend,
        "backend": backend,
    }
    from app.services.preview_runtime_state import finish_attempt

    finish_attempt(root, result)
    return result


def inspect_project_preview(workspace_path: str | Path) -> dict[str, Any]:
    """只读取 standard preview PID 存活状态，不启动、停止或修改工作区。"""

    root = Path(workspace_path).expanduser().resolve()
    runtime_root = root / WORKSPACE_ARTIFACT_DIR / "runtime" / "launch"
    try:
        backend_record = read_backend_process_record(runtime_root / BACKEND_PROCESS_FILENAME)
        backend_running = backend_record is not None and pid_is_running(backend_record.pid)
    except (OSError, ValueError):
        backend_running = False
    backend = {"running": backend_running}
    frontend = {"running": _pid_file_is_running(runtime_root / "frontend.pid")}
    return {
        "workspace": str(root),
        "backend": backend,
        "frontend": frontend,
        "running": backend["running"] or frontend["running"],
    }


def run_project_restart_validation(
    state: dict[str, Any],
    *,
    on_progress: LaunchValidationProgressCallback | None = None,
) -> dict[str, Any]:
    """将真实工程强制重启适配为既有质量门使用的结构化启动验收结果。"""

    workspace = str(state.get("workspace") or state.get("workspace_path") or "").strip()
    if not workspace:
        check = _project_restart_check(
            passed=False,
            message="缺少当前 Workspace，无法执行项目重启验收。",
            code="PROJECT_LAUNCH_FAILED",
            layers=["workspace"],
        )
        return {"test_results": [check], "test_events": [check["id"]]}

    def report(stage: str, status: str, message: str) -> None:
        """将 Launcher 进度转发成测试和审查子图可消费的检查事件。"""

        if on_progress is not None:
            on_progress({
                "status": "passed" if status == "completed" else "failed" if status == "failed" else "running",
                "check": {
                    "id": "project_restart",
                    "name": "项目重启验收",
                    "layer": "workspace",
                    "evidence": f"{stage}/{status}：{message}",
                },
            })

    launch = launch_project_preview(
        workspace,
        force_restart=True,
        on_progress=report,
        frontend_only=frontend_only_development(state),
    )
    layers = _validation_layers(state)
    checks = [
        _project_restart_check(
            passed=launch.get("status") == "running",
            message=str(launch.get("message") or "项目重启验收失败。"),
            code=None if launch.get("status") == "running" else "PROJECT_LAUNCH_FAILED",
            layers=[layer],
            launch=launch,
        )
        for layer in layers
    ]
    return {"test_results": checks, "test_events": [check["id"] for check in checks]}


def _validation_layers(state: dict[str, Any]) -> list[str]:
    """从当前 ChangeSet 推导展示层；无法归类时保留 workspace 级验收。"""

    layers: list[str] = []
    for key in ("code_changes", "code_change_sets", "direct_code_change_sets", "small_task_code_change_sets"):
        value = state.get(key)
        change_sets = [value] if isinstance(value, dict) else value if isinstance(value, list) else []
        for change_set in change_sets:
            if not isinstance(change_set, dict):
                continue
            for item in change_set.get("files", []):
                path = str(item.get("path") or "").replace("\\", "/").lstrip("/") if isinstance(item, dict) else ""
                layer = path.split("/", 1)[0].casefold()
                if layer in {"frontend", "backend"} and layer not in layers:
                    layers.append(layer)
    return layers or ["workspace"]


def _project_restart_check(*, passed: bool, message: str, code: str | None, layers: list[str], launch: dict[str, Any] | None = None) -> dict[str, Any]:
    """构造与既有质量门兼容的单层真实项目重启验收结果。"""

    layer = layers[0]
    return {
        "id": f"{layer}_project_restart",
        "name": f"{layer} 项目重启验收",
        "layer": layer,
        "passed": passed,
        "required": True,
        "blocking": True,
        "repairable": False,
        "code": code,
        "evidence": message,
        "startup": {"launch": launch or {}, "code": code},
    }


def _pid_file_is_running(path: Path) -> bool:
    """读取启动器 PID 文件并只读确认进程仍存活。"""

    try:
        pid = int(path.read_text(encoding="utf-8").strip())
        if pid <= 0:
            return False
        return pid_is_running(pid)
    except (OSError, ValueError):
        return False


__all__ = [
    "find_backend_project_root",
    "launch_backend_project",
    "launch_frontend_project",
    "launch_project_preview",
    "run_project_restart_validation",
    "inspect_project_preview",
    "stop_backend_project",
    "stop_frontend_project",
    "stop_preview_service",
    "stop_project_preview",
    "stop_standard_project_preview",
    "stop_workspace_backend_project",
]

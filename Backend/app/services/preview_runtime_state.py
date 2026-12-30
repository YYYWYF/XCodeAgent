
from app.branding import WORKSPACE_ARTIFACT_DIR
"""统一预览启动事实、分端日志及当前进程健康投影。"""

import json
import re
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import uuid4

from app.services.preview_runtime_guard import maintenance_owner
from app.services.preview_authorization_advisory import get_preview_authorization_advisory
from app.services.preview_diagnostics import diagnostics_from_command, launch_diagnostics
from app.services.backend_runtime_jar import BACKEND_PROCESS_FILENAME, read_backend_process_record
from app.utils.process_liveness import pid_is_running
from app.utils.subprocess_output import read_utf8_log_tail


_lock = RLock()
LOG_LIMIT = 32_768
ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
LOG_FILES = {
    "frontend": ("install.stdout.log", "install.stderr.log", "frontend.stdout.log", "frontend.stderr.log"),
    "backend": ("backend-build.stdout.log", "backend-build.stderr.log", "backend-repackage.stdout.log", "backend-repackage.stderr.log", "backend.stdout.log", "backend.stderr.log"),
}
PreviewLayer = Literal["frontend", "backend"]
_NON_REPAIRABLE = {"stop", "launch_interrupted", "backend_database_resource"}


def service_attempt_id(record: dict[str, Any], layer: PreviewLayer) -> str:
    """读取分端启动身份，标准预览共用整轮的启动身份。"""
    return str(record[layer].get("attemptId", record.get("attemptId")) or "")


def repair_attempt_id(record: dict[str, Any], layer: PreviewLayer | None) -> str:
    """按诊断入口选择需要绑定的启动轮次。"""
    return service_attempt_id(record, layer) if layer else str(record.get("attemptId") or "")


def service_in_maintenance(owner: dict[str, Any] | None, layer: PreviewLayer) -> bool:
    """判断当前维护是否会停止或替换目标服务。"""
    owner = owner or {}
    action = owner.get("action")
    return (
        action in {"restart", "stop", f"stop_{layer}"}
        or (action == "restart_backend" and layer == "backend")
        or (action == "confirm" and owner.get("layer") in {None, layer})
    )


def repair_available(record: dict[str, Any], layer: PreviewLayer | None = None) -> bool:
    """仅允许诊断当前启动失败，排除需要手动恢复的环境与停止问题。"""
    part = record[layer] if layer else record
    return bool(repair_attempt_id(record, layer) and part.get("status") == "failed"
                and part.get("failedStage") not in _NON_REPAIRABLE)


def _coerce_port(value: Any) -> int | None:
    """把启动器或旧快照中的端口值规范为合法整数。"""

    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if 0 < port <= 65535 else None


def _port_from_url(value: Any) -> int | None:
    """从前端预览地址提取端口，兼容已有快照没有独立 port 字段的情况。"""

    if not value:
        return None
    try:
        return _coerce_port(urlparse(str(value)).port)
    except ValueError:
        return None


def _service_port(root: Path, layer: str, part: dict[str, Any]) -> int | None:
    """优先使用启动器端口，旧快照则从地址或受控启动日志补齐。"""

    port = _coerce_port(part.get("port"))
    if port is not None:
        return port
    port = _port_from_url(part.get("url"))
    if port is not None or layer != "backend":
        return port
    try:
        from app.services.backend_project_launcher import _detect_backend_port

        return _detect_backend_port(
            stdout_log=root / "backend.stdout.log",
            stdout_offset=0,
            stderr_log=root / "backend.stderr.log",
            stderr_offset=0,
        )
    except (ImportError, OSError, ValueError):
        return None


def runtime_root(workspace: str | Path) -> Path:
    """返回平台管理的标准预览目录。"""
    return Path(workspace).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR / "runtime" / "launch"


def redact(text: str) -> str:
    """在日志离开服务端前隐藏凭据和连接字符串中的密码。"""
    text = re.sub(r"(?i)(bearer\s+)[\w.\-]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)", "[REDACTED PRIVATE KEY]", text)
    text = re.sub(r"(?i)((?:password|passwd|secret|token|api[_-]?key|authorization)[\"']?\s*[=:]\s*[\"']?)[^\s,;\"']+", r"\1[REDACTED]", text)
    text = re.sub(r"(?is)(<(?:password|secret|token)>).*?(</(?:password|secret|token)>)", r"\1[REDACTED]\2", text)
    return re.sub(r"(://[^\s/:]+:)[^\s@]+@", r"\1[REDACTED]@", text)


def _plain_log_text(text: str) -> str:
    """去掉终端颜色控制码后再脱敏，避免抽屉显示乱码或颜色码绕过脱敏。"""

    return redact(ANSI_ESCAPE_PATTERN.sub("", text))


def read_record(workspace: str | Path) -> dict[str, Any]:
    """读取当前启动事实；没有启动记录时返回未启动状态。"""
    path = runtime_root(workspace) / "preview-runtime.json"
    with _lock:
        if not path.exists():
            return {"attemptId": "", "status": "stopped", "diagnostics": [], "frontend": {"status": "stopped"}, "backend": {"status": "stopped"}}
        return json.loads(path.read_text(encoding="utf-8"))


def write_record(workspace: str | Path, value: dict[str, Any]) -> None:
    """原子写入当前启动事实，避免日志订阅读到半个 JSON。"""
    with _lock:
        root = runtime_root(workspace)
        root.mkdir(parents=True, exist_ok=True)
        temporary = root / f".preview-{uuid4().hex}.tmp"
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temporary.replace(root / "preview-runtime.json")


def begin_attempt(workspace: str | Path) -> str:
    """清空本轮标准日志并创建新的启动身份，避免混入上一轮错误；纯前端不将后端置为启动中。"""
    from app.services.template_reconcile.desired import is_frontend_only_workspace

    with _lock:
        root = runtime_root(workspace)
        root.mkdir(parents=True, exist_ok=True)
        _clear_service_logs(root, "frontend")
        _clear_service_logs(root, "backend")
        attempt = uuid4().hex
        frontend_only = is_frontend_only_workspace(workspace)
        initial_backend = (
            {"status": "skipped", "message": "当前应用为纯前端工程，无需启动本地后端服务。"}
            if frontend_only
            else {"status": "starting"}
        )
        initial_frontend = {"status": "starting"} if frontend_only else {"status": "stopped"}
        write_record(
            workspace,
            {
                "attemptId": attempt,
                "startedAt": datetime.now(UTC).isoformat(),
                "status": "starting",
                "diagnostics": [],
                "frontend": initial_frontend,
                "backend": initial_backend,
            },
        )
        return attempt


def _clear_service_logs(root: Path, layer: PreviewLayer) -> None:
    """只清理目标一端的受管日志。"""
    for name in LOG_FILES[layer]:
        path = root / name
        if path.exists() and not path.is_symlink():
            path.write_text("", encoding="utf-8")


def begin_backend_attempt(workspace: str | Path) -> str:
    """建立接口调试的后端启动轮次，保留前端身份、日志和运行事实。"""
    with _lock:
        value = read_record(workspace)
        _clear_service_logs(runtime_root(workspace), "backend")
        value["frontend"].setdefault("attemptId", service_attempt_id(value, "frontend"))
        attempt = uuid4().hex
        value.update(attemptId=attempt, startedAt=datetime.now(UTC).isoformat())
        value["backend"] = {"attemptId": attempt, "status": "starting"}
        value.pop("databaseCheck", None)
        _summarize_services(value, "backend")
        write_record(workspace, value)
        return attempt


def record_progress(workspace: str | Path, stage: str, status: str, message: str) -> None:
    """记录启动阶段，供独立抽屉实时读取。"""
    with _lock:
        value = read_record(workspace)
        if stage in {"frontend", "backend"}:
            current = value.get(stage) if isinstance(value.get(stage), dict) else {}
            # 进度事件没有 PID 和就绪证据，完整启动结果落盘前必须保持 starting，
            # 否则 watch 会把缺少 PID 的临时 running 误判为服务异常退出。
            projected_status = "starting" if status in {"running", "completed"} else status
            value[stage] = {
                **current,
                "status": projected_status,
                "message": redact(message),
            }
        write_record(workspace, value)


def record_database_check(workspace: str | Path, report: dict[str, Any]) -> None:
    """保存本轮结构检查的安全投影，随现有预览 AG-UI 快照发布。"""

    def safe(value: Any) -> Any:
        """递归脱敏显示文案和差异，避免数据库默认值等文本泄露凭据。"""

        if isinstance(value, str):
            return redact(value)
        if isinstance(value, dict):
            return {key: safe(item) for key, item in value.items()}
        if isinstance(value, list):
            return [safe(item) for item in value]
        return value

    with _lock:
        value = read_record(workspace)
        value["databaseCheck"] = safe(report)
        write_record(workspace, value)


def mark_interrupted_attempt(workspace: str | Path, *, layer: str, scoped: bool = False) -> None:
    """把平台进程重启时遗留的启动中状态收口为可重新启动的失败状态。"""

    with _lock:
        value = read_record(workspace)
        message = "预览启动任务意外中断，已清理残留进程，请重新启动服务。"
        diagnostics = diagnostics_from_command(workspace, "launch_interrupted", "process", message)
        if layer in {"frontend", "backend"}:
            part = value.get(layer) if isinstance(value.get(layer), dict) else {}
            value[layer] = {**part, "status": "failed", "message": message,
                            "failedStage": "launch_interrupted", "diagnostics": diagnostics}
        if scoped:
            _summarize_services(value, layer)
        else:
            value.update(status="failed", message=message, previewUrl=None,
                         failedStage="launch_interrupted", diagnostics=diagnostics)
        write_record(workspace, value)


def finish_attempt(workspace: str | Path, result: dict[str, Any]) -> None:
    """保存启动结果与受管理 PID，隐藏内部进程对象。"""
    with _lock:
        value = read_record(workspace)
        value.update({"status": result.get("status", "failed"), "message": redact(str(result.get("message") or "")), "previewUrl": result.get("preview_url") if result.get("status") == "running" else None, "failedStage": result.get("failed_stage")})
        for layer in ("backend", "frontend"):
            part = result.get(layer) or {}
            value[layer] = _service_result(part)
            if not part.get("message") and layer == "frontend" and result.get("status") == "failed":
                backend_failed = (result.get("backend") or {}).get("status") == "failed"
                value[layer]["message"] = "未启动：后端启动失败" if backend_failed else "前端启动失败"
            if part.get("status") == "failed":
                _record_service_failure(value[layer], workspace, layer, part, result.get("failed_stage"))
        # 只保留本轮失败证据，成功或主动停止不得带入旧故障。
        value["diagnostics"] = result.get("diagnostics", []) if result.get("status") == "failed" else []
        if result.get("status") == "failed" and not value["diagnostics"]:
            value["diagnostics"] = [item for layer in ("backend", "frontend") for item in launch_diagnostics(workspace, layer, result.get(layer) or {})]
        write_record(workspace, value)


def _service_result(result: dict[str, Any]) -> dict[str, Any]:
    """从启动器结果提取可公开的进程身份和就绪信息。"""
    server = result.get("server") or {}
    return {
        "status": result.get("status", "stopped"), "message": redact(str(result.get("message") or "")),
        "pid": server.get("pid"), "port": _coerce_port(server.get("port") or result.get("port")) or _port_from_url(result.get("preview_url")),
        "url": result.get("preview_url"), "command": str(server.get("command") or ""), "ready": server.get("ready", False),
    }


def _record_service_failure(part: dict[str, Any], workspace: str | Path, layer: str,
                            result: dict[str, Any], failed_stage: str | None) -> None:
    """保留只属于当前服务的失败证据，用于分端诊断。"""
    part["failedStage"] = failed_stage or result.get("failed_stage") or f"{layer}_start"
    part["diagnostics"] = launch_diagnostics(workspace, layer, result)


def _summarize_services(value: dict[str, Any], layer: str) -> None:
    """为标准预览投影聚合状态，分端操作继续读取独立的进程状态。"""
    parts = (value[layer], value["backend" if layer == "frontend" else "frontend"])
    for status in ("failed", "starting", "running"):
        current = next((part for part in parts if part["status"] == status), None)
        if current is not None:
            break
    else:
        status, current = "stopped", parts[0]
    value.update(status=status, message=current.get("message", ""),
                 previewUrl=value["frontend"].get("url") if status == "running" else None,
                 failedStage=current.get("failedStage"), diagnostics=current.get("diagnostics", []))


def finish_backend_attempt(workspace: str | Path, result: dict[str, Any]) -> None:
    """提交独立后端的启动结果，保留前端状态。"""
    with _lock:
        value = read_record(workspace)
        part = {**_service_result(result), "attemptId": service_attempt_id(value, "backend")}
        if part["status"] == "failed":
            _record_service_failure(part, workspace, "backend", result, result.get("failed_stage"))
        value["backend"] = part
        _summarize_services(value, "backend")
        write_record(workspace, value)


def record_service_stop(workspace: str | Path, layer: PreviewLayer, result: dict[str, Any]) -> None:
    """只提交已停止的一端，保留另一端运行事实和本轮日志。"""
    with _lock:
        value = read_record(workspace)
        message = redact(str(result["message"]))
        value[layer] = {"status": result["status"], "message": message, "stoppedByUser": True,
                        "attemptId": service_attempt_id(value, layer)}
        _summarize_services(value, layer)
        if value["status"] != "failed":
            value["message"] = message
        write_record(workspace, value)


def record_frontend_runtime(workspace: str | Path, result: dict[str, Any]) -> None:
    """同步性能检查复用的标准前端服务，避免公共抽屉保留旧 PID。"""
    with _lock:
        value = read_record(workspace)
        server = result.get("server") or {}
        previous = value["frontend"]
        attempt = service_attempt_id(value, "frontend") if previous.get("pid") == server.get("pid") else ""
        value["frontend"] = {
            "status": result.get("status", "stopped"),
            "attemptId": attempt or uuid4().hex,
            "message": redact(str(result.get("message") or "")),
            "pid": server.get("pid"),
            "port": _coerce_port(server.get("port") or result.get("port")) or _port_from_url(result.get("preview_url")),
            "url": result.get("preview_url"),
            "ready": server.get("ready", False),
        }
        states = {value["frontend"]["status"], value["backend"]["status"]}
        value["status"] = "failed" if "failed" in states else "running" if states <= {"running", "skipped"} else "stopped"
        value["previewUrl"] = result.get("preview_url") if result.get("status") == "running" else None
        if result.get("status") == "failed":
            value["failedStage"] = "frontend_start"
            value["diagnostics"] = launch_diagnostics(workspace, "frontend", result)
        elif value["status"] != "failed":
            value["diagnostics"] = []
        write_record(workspace, value)


def read_logs(workspace: str | Path) -> dict[str, Any]:
    """只读取白名单日志的有界尾部，不接受客户端路径。"""
    root = runtime_root(workspace)
    logs: dict[str, Any] = {}
    for layer, names in LOG_FILES.items():
        entries: list[dict[str, Any]] = []
        for name in names:
            path = root / name
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as stream:
                raw_content, truncated = read_utf8_log_tail(stream, LOG_LIMIT)
                content = _plain_log_text(raw_content)
            if content:
                entries.append({"name": name, "stream": "stderr" if ".stderr." in name else "stdout", "stage": "install" if name.startswith("install") else "build" if "build" in name or "repackage" in name else "start", "content": content, "truncated": truncated})
        logs[layer] = entries
    return logs


def _frontend_runtime_is_ready(root: Path, part: dict[str, Any]) -> bool:
    """使用实时 HTTP 探测，并在 localhost 不可达但 127.0.0.1 可达时同步修正运行地址。"""
    from app.services.frontend_project_launcher import (
        _dev_server_log_is_ready,
        _dev_server_stderr_is_fatal,
        _resolve_reachable_preview_url,
    )

    url = str(part.get("url") or "").strip()
    if not url:
        return False
    reachable_url = _resolve_reachable_preview_url(url)
    if reachable_url is not None:
        if reachable_url != url:
            part["url"] = reachable_url
            part["port"] = _port_from_url(reachable_url)
        return True
    # 桌面后端可能无法主动访问 Renderer 绑定的 loopback 端口。此时只有
    # 当前 PID 仍存活、Launcher 已完成 Ready 检查、本轮日志包含就绪标志且
    # stderr 没有致命错误时，才允许保留 running，避免只信历史成功记录。
    return bool(
        part.get("ready")
        and _dev_server_log_is_ready(root / "frontend.stdout.log", 0)
        and not _dev_server_stderr_is_fatal(root / "frontend.stderr.log")
    )


def runtime_snapshot(workspace: str | Path, *, logs: bool = True) -> dict[str, Any]:
    """校验启动事实对应的进程仍存在，并投影最新状态与占用。"""
    with _lock:
        value = deepcopy(read_record(workspace))
        if logs:
            value["logs"] = read_logs(workspace)
    root = runtime_root(workspace)
    for layer in ("frontend", "backend"):
        part = value[layer]
        if not part.get("stoppedByUser") and _coerce_port(part.get("port")) is None:
            port = _service_port(root, layer, part)
            if port is not None:
                part["port"] = port
        if part.get("status") == "running":
            try:
                pid = int(part.get("pid") or 0)
                if not pid_is_running(pid):
                    raise ProcessLookupError()
                if layer == "frontend":
                    if int((root / "frontend.pid").read_text(encoding="utf-8").strip()) != pid:
                        raise ProcessLookupError()
                    from app.services.frontend_project_launcher import (
                        _loopback_fallback_url,
                        _resolve_actual_preview_url,
                    )

                    # 当前存活 PID 的启动日志优先于推算端口，校准 HTTP 被旧项目响应的误绑定；
                    # 若此前已收敛到同端口的 127.0.0.1 可达地址，则保留它，避免轮询反复覆写回 localhost。
                    previous_url = str(part.get("url") or "").strip()
                    actual_url = _resolve_actual_preview_url(root / "frontend.stdout.log", 0, "")
                    if actual_url:
                        if previous_url and previous_url == _loopback_fallback_url(actual_url):
                            actual_url = previous_url
                        part.update(url=actual_url, port=_port_from_url(actual_url))
                        if value.get("status") == "running":
                            value["previewUrl"] = actual_url
                    if not _frontend_runtime_is_ready(root, part):
                        raise ProcessLookupError()
                    if value.get("status") == "running" and part.get("url"):
                        value["previewUrl"] = part["url"]
                else:
                    record = read_backend_process_record(root / BACKEND_PROCESS_FILENAME)
                    if record is None or record.pid != pid:
                        raise ProcessLookupError()
                    from app.services.backend_project_launcher import _backend_logs_are_ready
                    if not _backend_logs_are_ready(stdout_log=root / "backend.stdout.log", stdout_offset=0, stderr_log=root / "backend.stderr.log", stderr_offset=0):
                        raise ProcessLookupError()
            except (OSError, ValueError):
                message = "服务进程已退出或就绪检测失败，请重启服务。"
                stage = f"{layer}_process"
                diagnostics = diagnostics_from_command(workspace, stage, "readiness", message, {
                    "stdout_log": str(root / f"{layer}.stdout.log"),
                    "stderr_log": str(root / f"{layer}.stderr.log"),
                })
                part.update(status="failed", ready=False, message=message, failedStage=stage, diagnostics=diagnostics)
                value.update(status="failed", message=message, failedStage=stage, previewUrl=None, diagnostics=diagnostics)
    # 必须在实时健康校准之后计算；否则历史 running 在本轮变成 failed 时，
    # UI 会显示失败却仍把诊断按钮禁用。
    value["repairAvailable"] = repair_available(value)
    for layer in ("frontend", "backend"):
        if value[layer]["status"] == "failed":
            value[layer]["repairAvailable"] = repair_available(value, layer)
    value["maintenance"] = maintenance_owner(workspace)
    value["authorizationAdvisory"] = get_preview_authorization_advisory(Path(workspace).expanduser().resolve())
    return value

"""执行生成应用中模板提供的权限数据库 Bootstrap。"""

from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from threading import Lock
from typing import Any

from app.utils.subprocess_output import subprocess_output_text
from app.services.backend_java_runtime import resolve_backend_toolchain
from app.services.backend_launch_support import _backend_runtime_environment
from app.services.database_credentials import DatabaseCredentialError
from app.services.authorization_bootstrap_policy import (
    AUTHORIZATION_SCHEMA_RELATIVE_PATH,
    resolve_bootstrap_mode as _resolve_bootstrap_mode,
    read_authorization_ddl as _read_authorization_ddl,
    manual_result as _manual_result,
)
from app.services.workspace_process_registry import workspace_process_registry


AUTHORIZATION_BOOTSTRAP_TIMEOUT_SECONDS = 600
_WORKSPACE_LOCKS: dict[str, Lock] = {}
_WORKSPACE_LOCKS_GUARD = Lock()


def clear_authorization_bootstrap_lock(workspace: str | Path) -> bool:
    """在应用停止后移除目标工作区的权限初始化互斥锁缓存。"""

    key = _authorization_workspace_key(workspace)
    with _WORKSPACE_LOCKS_GUARD:
        return _WORKSPACE_LOCKS.pop(key, None) is not None


def authorization_bootstrap_enabled(
    technical_plan: Any,
    *,
    application_config: dict[str, Any],
) -> bool:
    """只按 application.json 的权限开关判断是否执行模板权限初始化。"""

    if not isinstance(technical_plan, dict):
        return False
    manifest = technical_plan.get("authorization_manifest")
    authorization = application_config.get("authorization") if isinstance(application_config, dict) else None
    return (
        technical_plan.get("artifact_type") == "technical-plan"
        and technical_plan.get("confirmation_status") == "confirmed"
        and isinstance(authorization, dict)
        and authorization.get("enabled") is True
        and isinstance(manifest, dict)
        and isinstance(manifest.get("fingerprint"), str)
        and bool(manifest["fingerprint"].strip())
    )


def run_authorization_bootstrap(
    workspace: str | Path,
    technical_plan: dict[str, Any],
    *,
    application_config: dict[str, Any],
) -> dict[str, Any]:
    """以固定模板脚本执行或复用权限 Bootstrap，并返回可安全投影的结果。"""

    root = Path(workspace).expanduser().resolve()
    manifest = (
        technical_plan.get("authorization_manifest")
        if isinstance(technical_plan, dict)
        else None
    )
    fingerprint = (
        str(manifest.get("fingerprint") or "").strip()
        if isinstance(manifest, dict)
        else ""
    )
    if not authorization_bootstrap_enabled(
        technical_plan,
        application_config=application_config,
    ):
        return {"status": "skipped", "reason": "authorization_disabled"}
    if not root.is_dir():
        return _manual_result(root, fingerprint, "unknown", "failed", "workspace_invalid", "工作区不存在或不是目录。")

    # 仅捕获预期的文件及配置错误，编程错误继续上抛。
    try:
        return _run_bootstrap(root, fingerprint)
    except (OSError, UnicodeError):
        return _manual_result(root, fingerprint, "unknown", "failed", "local_io_failed",
                              "权限初始化本地文件访问失败，请检查工作区权限。")


def _run_bootstrap(root: Path, fingerprint: str) -> dict[str, Any]:
    """在同一工作区锁内分流数据源，再执行、缓存或返回人工 DDL。"""

    lock = _workspace_lock(root)
    with lock:
        mode, identity = _resolve_bootstrap_mode(root)
        if mode not in {"direct", "builtin"}:
            return _manual_result(root, fingerprint, mode, "manual_required",
                                  "database_configuration_invalid" if mode == "unknown" else "manual_only_datasource",
                                  "数据源配置异常，请检查当前应用配置。" if mode == "unknown" else "当前数据源需手动执行权限 DDL。")
        runtime_root = (
            root
            / WORKSPACE_ARTIFACT_DIR
            / "runtime"
            / "authorization-bootstrap"
            / _fingerprint_key(fingerprint)
        )
        marker_path = runtime_root / "result.json"
        if _successful_marker(marker_path, fingerprint, identity):
            return {
                "status": "reused",
                "datasource_mode": mode,
                "execution_attempted": False,
                "requires_manual_action": False,
                "manifest_fingerprint": fingerprint,
                "message": "当前权限 manifest 已成功初始化，复用已有结果。",
                "log_directory": _relative_path(runtime_root, root),
            }

        ddl = _read_authorization_ddl(root)
        command, error = _command_for_workspace(root)
        if not ddl["ddl_available"]:
            error = str(ddl["ddl_error"])
        if error:
            return _manual_result(root, fingerprint, mode, "failed", "template_contract_invalid", error)
        try:
            environment = _bootstrap_environment(root)
        except DatabaseCredentialError:
            return _manual_result(
                root, fingerprint, mode, "failed", "database_configuration_invalid",
                "权限数据库初始化无法解析当前应用的数据库连接，请检查工作台数据源配置。",
            )
        runtime_root.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        try:
            completed = workspace_process_registry.run(
                command,
                workspace=root,
                cwd=root,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=AUTHORIZATION_BOOTSTRAP_TIMEOUT_SECONDS,
                check=False,
            )
            stdout = subprocess_output_text(completed.stdout)
            stderr = subprocess_output_text(completed.stderr)
            exit_code = completed.returncode
            failure_category = "script_failed" if exit_code else ""
        except subprocess.TimeoutExpired as exc:
            stdout = subprocess_output_text(exc.stdout)
            stderr = subprocess_output_text(exc.stderr)
            exit_code = None
            failure_category = "timeout"
        except OSError as exc:
            stdout = ""
            stderr = str(exc)
            exit_code = None
            failure_category = "process_start_failed"

        duration_ms = round((time.monotonic() - started) * 1000)
        stdout_path = runtime_root / "stdout.log"
        stderr_path = runtime_root / "stderr.log"
        try:
            stdout_path.write_text(stdout, encoding="utf-8")
            stderr_path.write_text(stderr, encoding="utf-8")
        except OSError:
            return _manual_result(root, fingerprint, mode, "failed", "local_io_failed",
                                  "权限脚本日志保存失败，无法记录完整初始化结果。", execution_attempted=True)
        base = {
            "datasource_mode": mode,
            "datasource_identity_fingerprint": identity,
            "execution_attempted": True,
            "requires_manual_action": False,
            "manifest_fingerprint": fingerprint,
            "duration_ms": duration_ms,
            "exit_code": exit_code,
            "log_directory": _relative_path(runtime_root, root),
            "stdout_log": _relative_path(stdout_path, root),
            "stderr_log": _relative_path(stderr_path, root),
        }
        if failure_category:
            message = (
                f"权限数据库初始化超时（超过 {AUTHORIZATION_BOOTSTRAP_TIMEOUT_SECONDS}s）。"
                if failure_category == "timeout"
                else "权限数据库初始化脚本执行失败，请检查本地 Bootstrap 日志。"
            )
            return {**base, **_manual_result(root, fingerprint, mode, "failed",
                                              failure_category, message, execution_attempted=True)}
        result = {"status": "executed", "message": "权限数据库初始化完成。", **base}
        try:
            _write_json_atomically(marker_path, result)
        except OSError:
            # 数据库已真实成功，缓存失败仅导致下次重试，不伪造脚本失败。
            result["message"] += "成功缓存未保存。"
        return result


def _command_for_workspace(root: Path) -> tuple[list[str], str | None]:
    """按宿主系统返回唯一允许的模板脚本调用命令。"""

    root = root.resolve()
    backend = root / "backend"
    if not backend.is_dir():
        return [], "生成项目缺少 backend 目录。"
    if os.name == "nt":
        script = backend / "scripts" / "bootstrap-authorization.ps1"
        command = [
            "powershell.exe",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
        ]
    else:
        script = backend / "scripts" / "bootstrap-authorization.sh"
        command = ["/bin/bash", str(script)]
    try:
        resolved_script = script.resolve(strict=True)
        resolved_backend = backend.resolve(strict=True)
    except OSError:
        return [], f"权限 Bootstrap 模板脚本不存在：{script.relative_to(root)}。"
    if (not resolved_script.is_file() or script.is_symlink()
            or not resolved_backend.is_relative_to(root)
            or not resolved_script.is_relative_to(resolved_backend)):
        return [], "权限 Bootstrap 脚本必须是 backend 目录内的普通文件。"
    schema_path = root / AUTHORIZATION_SCHEMA_RELATIVE_PATH
    if not schema_path.is_file():
        return [], f"权限 Bootstrap 缺少 {AUTHORIZATION_SCHEMA_RELATIVE_PATH.as_posix()}。"
    return command, None


def _bootstrap_environment(root: Path) -> dict[str, str]:
    """隔离宿主连接后，复用 Java 启动器解析并注入当前应用数据库凭据与工具链路径。"""

    maven_command, _java_command, toolchain_env = resolve_backend_toolchain(root / "backend")
    if maven_command:
        # 模板脚本 bootstrap-authorization.sh 支持通过 MAVEN_CMD 指定精确 Maven 路径。
        toolchain_env["MAVEN_CMD"] = maven_command
    environment, error = _backend_runtime_environment(root, base_env=toolchain_env)
    if error or not environment.get("SPRING_DATASOURCE_URL"):
        # 初始化会产生数据库副作用，缺少连接时不能沿用模板默认值继续执行。
        raise DatabaseCredentialError("权限初始化缺少有效的当前应用数据库连接。")
    # 保留原有 DB_* 隔离；MYSQL_* 和 SPRING_DATASOURCE_* 已由启动器清理并重建。
    return {
        key: value
        for key, value in environment.items()
        if not key.upper().startswith("DB_")
    }


def _workspace_lock(root: Path) -> Lock:
    """获取同一工作区的进程内互斥锁，避免并发重复启动脚本。"""

    key = _authorization_workspace_key(root)
    with _WORKSPACE_LOCKS_GUARD:
        return _WORKSPACE_LOCKS.setdefault(key, Lock())


def _authorization_workspace_key(workspace: str | Path) -> str:
    """生成权限初始化锁使用的规范化绝对工作区键。"""

    return os.path.normcase(str(Path(workspace).expanduser().resolve(strict=False)))


def _successful_marker(path: Path, fingerprint: str, identity: str) -> bool:
    """只把同一权限指纹的完整成功记录视为可复用结果。"""

    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return (
        isinstance(value, dict)
        and value.get("status") == "executed"
        and value.get("manifest_fingerprint") == fingerprint
        and bool(identity)
        and value.get("datasource_identity_fingerprint") == identity
    )


def _fingerprint_key(fingerprint: str) -> str:
    """将 manifest 指纹转换为跨平台安全的运行时目录名。"""

    return fingerprint.removeprefix("sha256:") or "unknown"


def _relative_path(path: Path, root: Path) -> str:
    """返回仅限当前工作区的相对日志引用。"""

    return path.resolve().relative_to(root).as_posix()


def _write_json_atomically(path: Path, value: dict[str, Any]) -> None:
    """原子持久化成功标记，避免中断留下可误复用的半文件。"""

    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True)
        stream.flush()
        temporary_path = Path(stream.name)
    temporary_path.replace(path)

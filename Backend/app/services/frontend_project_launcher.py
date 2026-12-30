from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

from app.services.workspace_process_registry import workspace_process_registry
from app.services.frontend_node_runtime import (
    FRONTEND_NODE_FILE, FrontendNodeError, FrontendNodeRuntime, frontend_operation_lock,
    frontend_package_manager, frontend_package_manager_argv,
    has_matching_frontend_dependencies, read_node_record,
    record_frontend_dependencies, resolve_frontend_node, write_node_record,
)
from app.services.preview_diagnostics import launch_diagnostics, make_diagnostic, read_json_object
from app.utils.process_liveness import pid_is_running
from app.utils.subprocess_output import subprocess_output_text
from app.utils.subprocess_platform import (
    WINDOWS_CREATE_NO_WINDOW,
    apply_sanitized_subprocess_env,
    preview_process_creation_options,
    sanitized_subprocess_env,
)


INSTALL_TIMEOUT_SECONDS = 600
# Windows 杀软扫描或 Rsbuild/cmbjs-scripts 冷启动偶发超过 20s，与后端 60s 就绪超时对齐。
SERVER_READY_TIMEOUT_SECONDS = 60
SERVER_READY_INTERVAL_SECONDS = 1
FRONTEND_STOP_TIMEOUT_SECONDS = 5
FRONTEND_STOP_POLL_INTERVAL_SECONDS = 0.05
_FRONTEND_PROCESSES: dict[str, subprocess.Popen[bytes]] = {}
_FRONTEND_PROCESS_GUARD = threading.Lock()


def launch_frontend_project(
    workspace_path: str | Path,
    *,
    project_dir: str | Path | None = None,
    runtime_subdir: str = "launch",
    skip_install: bool = False,
    force_restart: bool = False,
    linked_dependencies: bool = False,
    node_runtime: FrontendNodeRuntime | None = None,
    preserve_running: bool = False,
    server_config: Path | None = None,
    install_timeout_seconds: int = INSTALL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """按普通工作目录安装并启动前端，不依赖 LangGraph 状态。

    project_dir 指定时直接定位该目录下的 package.json（跳过工作区 glob），
    用于启动非标准位置的前端工程（如 .devagentstudio/ui-design 设计稿工程）。
    runtime_subdir 指定运行时目录名（默认 launch），设计稿工程传
    "launch-ui-design" 以独立 PID 文件避免与正式前端预览冲突。
    skip_install 为 True 时复用调用方已经完成的依赖安装，不再重复执行
    install；性能测试节点在集成测试完成安装后使用该模式。
    linked_dependencies 为 True 时表示该工程的 node_modules 是指向别处的软链（历史版本
    预览复用工作区依赖就是这么做的），需要让包管理器跳过"启动前校验依赖是否最新"这一步：
    pnpm 的校验按 lstat 判断 node_modules 是不是目录，软链会被判成"没有依赖目录"，于是它
    去执行 install，而 install 又要先清空这个它不认识的目录 —— 无终端时直接以
    ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY 失败，dev server 根本起不来。
    force_restart 为 True 时不复用健康服务，而是停止 standard preview 后
    重新安装、启动并执行 Ready 检查，供模板更新后的真实工程验收使用。
    server_config 指定仅本轮开发服务器加载的配置，例如历史分支的 API 代理。
    install_timeout_seconds 控制本轮依赖安装的最长等待时间（秒）。
    """

    root = Path(workspace_path).expanduser().resolve()
    if project_dir is not None:
        package_path = Path(project_dir).expanduser().resolve() / "package.json"
        if not package_path.is_file():
            return _failed_launch(
                f"未找到设计稿工程 package.json：{package_path}", root=root
            )
    else:
        package_path = _find_frontend_package_json(root)
        if package_path is None:
            return _failed_launch("未找到前端 package.json。", root=root)

    package_json, diagnostics = read_json_object(root, package_path, "frontend_config")
    if package_json is None:
        return _failed_launch(
            f"无法读取或解析 package.json：{_relative(package_path, root)}",
            root=root,
            package_json_path=package_path,
            diagnostics=diagnostics,
        )

    scripts = package_json.get("scripts") if isinstance(package_json.get("scripts"), dict) else {}
    script_name = _select_launch_script(scripts)
    if not script_name:
        return _failed_launch(
            "package.json 中未找到可启动脚本（优先 dev，其次 start）。",
            root=root,
            package_json_path=package_path,
        )

    package_manager = frontend_package_manager(package_path.parent, package_json)
    with frontend_operation_lock(root):
        return _launch_frontend_runtime(
            root=root, package_path=package_path, package_manager=package_manager,
            package_manager_declaration=package_json.get("packageManager"),
            script_name=script_name, script_command=str(scripts.get(script_name, "")),
            runtime_subdir=runtime_subdir, skip_install=skip_install, force_restart=force_restart,
            linked_dependencies=linked_dependencies, node_runtime=node_runtime, preserve_running=preserve_running,
            server_config=server_config, install_timeout_seconds=install_timeout_seconds,
        )


def _launch_frontend_runtime(
    *,
    root: Path,
    package_path: Path,
    package_manager: str,
    package_manager_declaration: Any,
    script_name: str,
    script_command: str,
    runtime_subdir: str,
    skip_install: bool,
    force_restart: bool,
    linked_dependencies: bool,
    node_runtime: FrontendNodeRuntime | None,
    preserve_running: bool,
    server_config: Path | None,
    install_timeout_seconds: int,
) -> dict[str, Any]:
    """在同一工作区锁内复用、安装并启动当前 Node 对应的预览。"""
    runtime_root = root / WORKSPACE_ARTIFACT_DIR / "runtime" / runtime_subdir
    runtime_root.mkdir(parents=True, exist_ok=True)
    preview_url = _preview_url(script_command)
    try:
        node_runtime = node_runtime or resolve_frontend_node(root)
    except FrontendNodeError as exc:
        return _failed_launch(str(exc), root=root, package_json_path=package_path, category="dependency")
    existing_server = None if force_restart else _reuse_ready_server(runtime_root, preview_url, node_runtime)
    if existing_server is not None:
        preview_url = existing_server["preview_url"]
        return {
            **_base_launch_payload(
                root=root,
                package_json_path=package_path,
                package_manager=package_manager,
                script_name=script_name,
                runtime_root=runtime_root,
            ),
            "status": "running",
            "message": "前端项目已在运行并可访问。",
            "preview_url": preview_url,
            "install": {
                "skipped": True,
                "reason": "预览服务已就绪，无需重复安装依赖。",
            },
            "server": existing_server,
        }

    if preserve_running and _pid_is_running(_read_frontend_pid(runtime_root / "frontend.pid")):
        return {**_failed_launch(
            f"当前前端预览无法按 {node_runtime.describe()} 复用。请重启预览后再执行性能检查。",
            root=root, package_json_path=package_path, category="dependency",
        ), "preserved_running": True}
    if skip_install and not linked_dependencies and not has_matching_frontend_dependencies(
        runtime_root, package_path.parent, node_runtime,
    ):
        return _failed_launch(
            f"缺少与 {node_runtime.describe()} 匹配的依赖安装记录。请重新构建或启动预览。",
            root=root, package_json_path=package_path, category="dependency",
        )
    try:
        node_runtime = node_runtime.configure_npm_registry(workspace=root, cwd=package_path.parent)
        package_manager_argv = frontend_package_manager_argv(
            node_runtime, package_manager, package_manager_declaration, workspace=root, cwd=package_path.parent,
        )
        node_runtime.verify(
            package_manager_argv, workspace=root, cwd=package_path.parent, before_install=not skip_install,
        )
    except FrontendNodeError as exc:
        return _failed_launch(str(exc), root=root, package_json_path=package_path, category="dependency")

    # 复用失败但可能存在僵尸进程占用端口（如上次启动的 Vite 仍在运行），
    # 这里主动清理，避免新启动必然端口冲突导致 Vite 自动递增端口。
    _stop_frontend_process_from_pid_file(runtime_root / "frontend.pid")

    if skip_install:
        install_result = {
            "skipped": True,
            "reason": "集成测试已完成依赖安装，跳过重复安装。",
            "argv": [],
            "cwd": str(package_path.parent),
            "returncode": 0,
            "timed_out": False,
            "error": None,
            "started_at": None,
            "finished_at": None,
            "stdout_log": None,
            "stderr_log": None,
        }
    else:
        install_result = _run_install(
            package_manager_argv=package_manager_argv,
            workspace=root,
            cwd=package_path.parent,
            runtime_root=runtime_root,
            node_runtime=node_runtime,
            timeout_seconds=install_timeout_seconds,
        )
    if install_result["returncode"] != 0:
        result = {
            **_base_launch_payload(
                root=root,
                package_json_path=package_path,
                package_manager=package_manager,
                script_name=script_name,
                runtime_root=runtime_root,
            ),
            "status": "failed",
            "message": (
                "前端依赖安装命令执行失败。"
                if install_result.get("error")
                else "前端依赖安装失败。"
            ),
            "install": install_result,
        }
        result["diagnostics"] = launch_diagnostics(root, "frontend", result)
        return result

    if not skip_install:
        try:
            node_runtime.verify(package_manager_argv, workspace=root, cwd=package_path.parent)
            record_frontend_dependencies(runtime_root, package_path.parent, node_runtime)
        except (FrontendNodeError, OSError) as exc:
            return _failed_launch(str(exc), root=root, package_json_path=package_path, category="dependency")

    launch_result, process = _start_dev_server(
        workspace=root,
        package_manager_argv=package_manager_argv,
        script_name=script_name,
        script_command=script_command,
        cwd=package_path.parent,
        runtime_root=runtime_root,
        preview_url=preview_url,
        node_runtime=node_runtime,
        runtime_subdir=runtime_subdir,
        extra_argv=_dependency_check_bypass_argv(package_manager, linked_dependencies),
        **({"script_argv": _dev_server_config_argv(package_manager, server_config)} if server_config else {}),
    )
    if process is not None:
        _register_frontend_process(root, process, runtime_subdir=runtime_subdir)
    _stdout_log = Path(str(launch_result.get("stdout_log") or ""))
    _stdout_offset = int(launch_result.get("stdout_offset") or 0)
    _stderr_log = Path(str(launch_result.get("stderr_log") or ""))
    _stderr_offset = int(launch_result.get("stderr_offset") or 0)
    reachable_urls: list[str] = []
    ready = process is not None and _wait_until_ready(
        preview_url,
        process,
        stdout_log=_stdout_log,
        stdout_offset=_stdout_offset,
        stderr_log=_stderr_log,
        stderr_offset=_stderr_offset,
        resolved_url_out=reachable_urls,
    )
    # Vite / webpack dev server 在端口被占用时会自动递增端口，
    # 这里优先使用实际探测连通的地址（例如 Linux/UOS 下 localhost 不可达时回退到的 127.0.0.1），
    # 否则从日志中提取实际监听地址并覆写 preview_url。
    resolved_url = (
        reachable_urls[-1]
        if reachable_urls
        else _resolve_actual_preview_url(
            stdout_log=_stdout_log,
            stdout_offset=_stdout_offset,
            fallback_url=preview_url,
        )
    )
    # 已发布的本轮地址是端口事实；HTTP 受限时也不能退回别的项目占用的默认端口。
    preview_url = resolved_url
    returncode = process.poll() if process is not None else None
    process_running = process is not None and returncode is None
    launch_status = "running" if ready and process_running else "failed"
    cleanup: dict[str, Any] | None = None
    if launch_status == "running":
        message = "前端项目已启动并可访问。"
    elif returncode is not None:
        privileged_port = (
            _privileged_port_permission_error(_stdout_log, _stdout_offset, _stderr_log)
            if sys.platform == "linux"
            else None
        )
        if privileged_port is not None:
            message = (
                f"前端启动进程已退出（退出码：{returncode}）：Linux 非 root 用户无权监听特权端口 {privileged_port}（EACCES）。"
                f"请放开非特权端口限制（如 sudo sysctl -w net.ipv4.ip_unprivileged_port_start={privileged_port}）"
                "或将前端开发端口修改为 1024 以上。"
            )
        else:
            message = f"前端启动进程已退出（退出码：{returncode}）。"
    elif process is None:
        message = "前端启动命令执行失败。"
    elif _dev_server_stderr_is_fatal(_stderr_log, _stderr_offset):
        message = "前端启动日志检测到致命编译或模块解析错误，请查看前端错误日志。"
    else:
        message = "前端服务健康检查超时。"

    if launch_status == "failed" and process is not None and returncode is None:
        # 就绪失败但进程仍存活时主动回收，避免后台残留进程继续写成功日志并占用端口。
        pid_file_path = Path(str(launch_result.get("pid_file") or (runtime_root / "frontend.pid")))
        cleanup = _cleanup_unready_frontend_process(
            workspace=root,
            process=process,
            pid_file=pid_file_path,
            runtime_subdir=runtime_subdir,
        )

    server_payload: dict[str, Any] = {
        **launch_result,
        "preview_url": preview_url,
        "ready": ready,
        "returncode": returncode,
        "ready_checked_at": datetime.now(UTC).isoformat(),
    }
    if cleanup is not None:
        server_payload["cleanup"] = cleanup

    result = {
        **_base_launch_payload(
            root=root,
            package_json_path=package_path,
            package_manager=package_manager,
            script_name=script_name,
            runtime_root=runtime_root,
        ),
        "status": launch_status,
        "message": message,
        "preview_url": preview_url,
        "install": install_result,
        "server": server_payload,
    }
    result["diagnostics"] = launch_diagnostics(root, "frontend", result)
    return result


def stop_frontend_project(
    workspace_path: str | Path,
    *,
    runtime_subdir: str = "launch",
) -> dict[str, Any]:
    """停止指定工作区由前端预览启动器记录的开发服务器进程。

    runtime_subdir 与 launch_frontend_project 对应，用于定位独立运行的工程
    （设计稿工程传 "launch-ui-design"）。
    """

    root = Path(workspace_path).expanduser().resolve()
    runtime_root = root / WORKSPACE_ARTIFACT_DIR / "runtime" / runtime_subdir
    pid_file = runtime_root / "frontend.pid"
    cleanup = _stop_frontend_process(root, pid_file, runtime_subdir=runtime_subdir)
    return {
        "status": "stopped" if cleanup.get("success") else "failed",
        "message": (
            "前端预览进程已停止。"
            if cleanup.get("success") and cleanup.get("attempted")
            else "未发现正在运行的前端预览进程。"
            if cleanup.get("success")
            else "前端预览进程停止失败。"
        ),
        "workspace": str(root),
        "runtime_root": str(runtime_root),
        "cleanup": cleanup,
    }


def _workspace_key(workspace: Path, runtime_subdir: str = "launch") -> str:
    """生成跨平台稳定的工作区+运行目录进程登记键。

    同一工作区可能有多个独立运行的前端工程（正式预览 + 设计稿工程），
    用 runtime_subdir 区分，避免进程登记互相覆盖、停止时误杀。
    """

    resolved = str(workspace.expanduser().resolve())
    prefix = resolved.lower() if os.name == "nt" else resolved
    return f"{prefix}::{runtime_subdir}"


def _register_frontend_process(
    workspace: Path,
    process: subprocess.Popen[bytes],
    *,
    runtime_subdir: str = "launch",
) -> None:
    """登记指定工作区最近一次启动的前端预览进程。"""

    with _FRONTEND_PROCESS_GUARD:
        _FRONTEND_PROCESSES[_workspace_key(workspace, runtime_subdir)] = process


def _unregister_frontend_process(
    workspace: Path,
    process: subprocess.Popen[bytes] | None,
    *,
    runtime_subdir: str = "launch",
) -> None:
    """清理指定工作区的前端预览进程登记。"""

    workspace_key = _workspace_key(workspace, runtime_subdir)
    with _FRONTEND_PROCESS_GUARD:
        current_process = _FRONTEND_PROCESSES.get(workspace_key)
        if process is None or current_process is process:
            _FRONTEND_PROCESSES.pop(workspace_key, None)


def _stop_frontend_process(
    workspace: Path,
    pid_file: Path,
    *,
    runtime_subdir: str = "launch",
) -> dict[str, Any]:
    """优先停止内存登记的前端进程，缺失时回退到 PID 文件。"""

    with _FRONTEND_PROCESS_GUARD:
        process = _FRONTEND_PROCESSES.get(_workspace_key(workspace, runtime_subdir))
    if process is None:
        return _stop_frontend_process_from_pid_file(pid_file)
    cleanup = _terminate_frontend_process(
        workspace=workspace,
        process=process,
        pid_file=pid_file,
        runtime_subdir=runtime_subdir,
    )
    if cleanup.get("success"):
        return cleanup
    return _stop_frontend_process_from_pid_file(pid_file)


def _find_frontend_package_json(root: Path) -> Path | None:
    # 直接平铺到根目录：frontend/package.json
    candidates = [
        root / "frontend" / "package.json",
        root / "Frontend" / "package.json",
        root / "app" / "frontend" / "package.json",
        root / "package.json",
    ]
    for path in candidates:
        if path.is_file():
            return path
    for path in root.glob("*/package.json"):
        if path.parent.name in {"node_modules", ".devagentstudio"}:
            continue
        package = _read_package_json(path)
        scripts = package.get("scripts", {}) if isinstance(package, dict) else {}
        if isinstance(scripts, dict) and ("dev" in scripts or "start" in scripts):
            return path
    return None


def _read_package_json(path: Path) -> dict[str, Any] | None:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _select_launch_script(scripts: dict[str, Any]) -> str | None:
    for name in ("dev", "start"):
        if name in scripts:
            return name
    return None


def _run_install(
    *,
    package_manager_argv: list[str],
    workspace: Path,
    cwd: Path,
    runtime_root: Path,
    node_runtime: FrontendNodeRuntime,
    timeout_seconds: int,
) -> dict[str, Any]:
    """执行依赖安装并记录受本轮时限约束的进程结果及日志。"""
    argv = [*package_manager_argv, "install"]
    started_at = datetime.now(UTC).isoformat()
    try:
        record_frontend_dependencies(runtime_root, cwd, None)
        completed = workspace_process_registry.run(
            argv,
            workspace=workspace,
            cwd=str(cwd),
            env=node_runtime.env,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
        stdout = subprocess_output_text(completed.stdout)
        stderr = subprocess_output_text(completed.stderr)
        returncode = completed.returncode
        timed_out = False
        error = None
    except subprocess.TimeoutExpired as exc:
        # TimeoutExpired 的输出可能是 bytes，统一解码后再写入运行日志。
        stdout = subprocess_output_text(exc.stdout)
        stderr = subprocess_output_text(exc.stderr)
        returncode = None
        timed_out = True
        error = None
    except OSError as exc:
        # Windows 上 npm/pnpm/yarn 通常是 .cmd，启动异常需落盘并返回给 Workflow。
        stdout = ""
        stderr = str(exc)
        returncode = None
        timed_out = False
        error = str(exc)

    stdout_path = runtime_root / "install.stdout.log"
    stderr_path = runtime_root / "install.stderr.log"
    stdout_path.write_text(f"{node_runtime.describe()}\n{stdout}", encoding="utf-8")
    stderr_path.write_text(stderr, encoding="utf-8")
    return {
        "argv": argv,
        "cwd": str(cwd),
        "returncode": returncode,
        "timed_out": timed_out,
        "error": error,
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(),
        "stdout_log": str(stdout_path),
        "stderr_log": str(stderr_path),
    }


def _dependency_check_bypass_argv(
    package_manager: str, linked_dependencies: bool
) -> list[str]:
    """复用软链依赖时，给出跳过"启动前依赖校验"的包管理器参数。

    只有 pnpm 有这一步校验（见 `launch_frontend_project` 的 linked_dependencies 说明）。
    只认 CLI 参数：同名设置的 .npmrc 与 npm_config_* 环境变量实测都拦不住它。
    """

    if not linked_dependencies or package_manager != "pnpm":
        return []
    return ["--config.verify-deps-before-run=false"]


def _dev_server_config_argv(package_manager: str, server_config: Path) -> list[str]:
    """把配置路径交给开发服务器，npm 需要用分隔符转发参数。"""

    separator = ["--"] if package_manager == "npm" else []
    return [*separator, "--config", str(server_config)]


def _start_dev_server(
    *,
    workspace: Path,
    package_manager_argv: list[str],
    script_name: str,
    script_command: str,
    cwd: Path,
    runtime_root: Path,
    preview_url: str,
    node_runtime: FrontendNodeRuntime,
    runtime_subdir: str,
    extra_argv: list[str] | None = None,
    script_argv: list[str] | None = None,
) -> tuple[dict[str, Any], subprocess.Popen[bytes] | None]:
    """以后台进程启动开发服务器，并保留进程对象供健康检查监督。"""
    # 额外参数要排在子命令之前：pnpm 只把 `run` 之前的参数当自己的选项。
    argv = [*package_manager_argv, *(extra_argv or []), "run", script_name, *(script_argv or [])]
    stdout_path = runtime_root / "frontend.stdout.log"
    stderr_path = runtime_root / "frontend.stderr.log"
    stdout = stdout_path.open("ab")
    stderr = stderr_path.open("ab")
    stdout_offset = stdout.tell()
    stderr_offset = stderr.tell()
    stdout.write(f"{node_runtime.describe()}\n".encode("utf-8"))
    stdout.flush()
    env = sanitized_subprocess_env(_launch_environment(script_command, node_runtime))
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdout=stdout,
            stderr=stderr,
            stdin=subprocess.DEVNULL,
            env=env,
            **preview_process_creation_options(),
        )
    except OSError as exc:
        stdout.close()
        stderr.close()
        return (
            {
                "argv": argv,
                "cwd": str(cwd),
                "pid": None,
                "error": str(exc),
                "stdout_log": str(stdout_path),
                "stderr_log": str(stderr_path),
                "preview_url": preview_url,
            },
            None,
        )
    stdout.close()
    stderr.close()
    pid_path = runtime_root / "frontend.pid"
    try:
        write_node_record(
            runtime_root / FRONTEND_NODE_FILE,
            {"pid": process.pid, "nodeRuntime": node_runtime.evidence()},
        )
        pid_path.write_text(str(process.pid), encoding="utf-8")
    except OSError as exc:
        cleanup = _terminate_frontend_process(
            workspace=workspace, process=process, pid_file=pid_path, runtime_subdir=runtime_subdir,
        )
        return {
            "argv": argv, "cwd": str(cwd), "error": str(exc), "cleanup": cleanup,
            "stdout_log": str(stdout_path), "stderr_log": str(stderr_path),
        }, None
    return (
        {
            "argv": argv,
            "cwd": str(cwd),
            "pid": process.pid,
            "nodeRuntime": node_runtime.evidence(),
            "pid_file": str(pid_path),
            "stdout_log": str(stdout_path),
            "stdout_offset": stdout_offset,
            "stderr_log": str(stderr_path),
            "stderr_offset": stderr_offset,
            "preview_url": preview_url,
            "started_at": datetime.now(UTC).isoformat(),
        },
        process,
    )


def _launch_environment(script_command: str, node_runtime: FrontendNodeRuntime) -> dict[str, str]:
    """构造无终端颜色的启动环境，并避免 CRA 收到非法 loopback HOST。"""

    env = {**node_runtime.env, "BROWSER": "none", "NO_COLOR": "1"}
    # FORCE_COLOR 会覆盖 NO_COLOR；重定向到日志文件时不应继承终端颜色设置。
    env.pop("FORCE_COLOR", None)
    if "react-scripts" in script_command:
        env.pop("HOST", None)
    else:
        env["HOST"] = "localhost"
    return env


def _read_frontend_pid(path: Path) -> int:
    """读取前端 PID，缺失或无效时返回零。"""
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def _reuse_ready_server(
    runtime_root: Path, preview_url: str, node_runtime: FrontendNodeRuntime,
) -> dict[str, Any] | None:
    """复用 launcher 先前启动且仍可访问的服务，避免调试续跑重复占用端口。"""

    pid_path = runtime_root / "frontend.pid"
    pid = _read_frontend_pid(pid_path)
    if pid <= 0 or not _pid_is_running(pid):
        return None
    record = read_node_record(runtime_root / FRONTEND_NODE_FILE)
    if record.get("pid") != pid or not node_runtime.matches(record.get("nodeRuntime")):
        return None
    stdout_log = runtime_root / "frontend.stdout.log"
    if not _dev_server_log_is_ready(stdout_log, 0) or _dev_server_stderr_is_fatal(runtime_root / "frontend.stderr.log"):
        return None
    preview_url = _resolve_actual_preview_url(stdout_log, 0, preview_url)
    reachable_url = _resolve_reachable_preview_url(preview_url)
    if reachable_url is None:
        return None
    return {
        "pid": pid,
        "nodeRuntime": node_runtime.evidence(),
        "pid_file": str(pid_path),
        "preview_url": reachable_url,
        "ready": True,
        "reused": True,
        "returncode": None,
        "ready_checked_at": datetime.now(UTC).isoformat(),
    }


def _preview_url(script: str) -> str:
    port = _script_port(script)
    if port is None:
        port = 80
    return f"http://localhost:{port}"


def _script_port(script: str) -> int | None:
    match = re.search(r"(?:--port\s+|--port=|PORT=)(\d{2,5})", script)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


_ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_DEV_SERVER_URL_PATTERN = re.compile(
    r"(?:Local|localhost|127\.0\.0\.1)\s*:\s*(https?://[^\s\n]+)",
    re.IGNORECASE,
)


def _strip_ansi(text: str) -> str:
    """移除终端 ANSI 颜色转义序列，避免干扰日志就绪和地址正则匹配。"""

    return _ANSI_ESCAPE_PATTERN.sub("", text)


def _resolve_actual_preview_url(
    stdout_log: Path,
    stdout_offset: int,
    fallback_url: str,
) -> str:
    """从本次启动的 stdout 日志中提取 dev server 实际监听地址。

    Vite 在端口被占用时会自动递增端口（如 3000→3001），
    ``_preview_url`` 根据启动命令推算的端口可能与实际不符。
    这里优先从日志中的 ``Local:`` 行解析真实地址。
    """
    try:
        with stdout_log.open("rb") as stream:
            stream.seek(max(0, stdout_offset))
            content = _strip_ansi(stream.read().decode("utf-8", errors="replace"))
    except OSError:
        return fallback_url

    matches = _DEV_SERVER_URL_PATTERN.findall(content)
    if matches:
        return matches[-1].rstrip("/")
    return fallback_url


def _wait_until_ready(
    preview_url: str,
    process: subprocess.Popen[bytes],
    *,
    stdout_log: Path | None = None,
    stdout_offset: int = 0,
    stderr_log: Path | None = None,
    stderr_offset: int = 0,
    resolved_url_out: list[str] | None = None,
) -> bool:
    """结合 HTTP 与本次启动日志轮询就绪状态，并监督启动进程存活。

    Vite 在缺失依赖时仍能启动 HTTP 服务并在 stdout 打印 ``Local:``，
    但 stderr 会输出 ``Cannot find module`` 编译错误。这里检查 stderr
    致命错误，避免将半死的 dev server 误判为就绪。
    当 HTTP 探测通过回退地址（如 127.0.0.1）连通时，通过 ``resolved_url_out`` 回传可达地址。
    """

    deadline = time.monotonic() + SERVER_READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        if _dev_server_stderr_is_fatal(stderr_log, stderr_offset):
            return False
        if stdout_log is not None and _dev_server_log_is_ready(stdout_log, stdout_offset):
            # 默认端口可能属于其他应用，只有本轮日志就绪后才探测它发布的地址。
            actual_url = _resolve_actual_preview_url(stdout_log, stdout_offset, preview_url)
            reachable_url = _resolve_reachable_preview_url(actual_url)
            if reachable_url is not None or _dev_server_log_is_ready(stdout_log, stdout_offset):
                if resolved_url_out is not None and reachable_url:
                    resolved_url_out.append(reachable_url)
                return process.poll() is None
        time.sleep(SERVER_READY_INTERVAL_SECONDS)
    return False


def _loopback_fallback_url(preview_url: str) -> str | None:
    """将 localhost 本地预览地址转换为等价的 127.0.0.1 地址，非 localhost 返回 None。"""

    try:
        parsed = urlsplit(preview_url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or (parsed.hostname or "").lower() != "localhost":
        return None
    netloc = "127.0.0.1"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _resolve_reachable_preview_url(
    preview_url: str,
    *,
    probe: Callable[[str], bool] | None = None,
) -> str | None:
    """依次探测原地址与 127.0.0.1 回退地址，返回实际可访问的预览地址。"""

    if not preview_url:
        return None
    check = probe or _preview_is_ready
    if check(preview_url):
        return preview_url
    fallback = _loopback_fallback_url(preview_url)
    if fallback and fallback != preview_url and check(fallback):
        return fallback
    return None


def _localhost_prefers_unreachable_ipv6(preview_url: str) -> bool:
    """检查 localhost 是否优先解析为不可达的 IPv6 地址，避免 urllib 静默回退 IPv4 掩盖不一致。"""

    try:
        parsed = urlsplit(preview_url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"} or (parsed.hostname or "").lower() != "localhost":
        return False
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo("localhost", port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos or infos[0][0] != socket.AF_INET6:
        return False
    family, socktype, proto, _canonname, sockaddr = infos[0]
    try:
        with socket.socket(family, socktype, proto) as sock:
            sock.settimeout(0.5)
            sock.connect(sockaddr)
        return False
    except OSError:
        return True


def _preview_is_ready(preview_url: str) -> bool:
    """对单个本地预览地址执行一次 HTTP 探测；若 localhost 优先解析到不可达 IPv6 则判定不可达以触发 127.0.0.1 回退。"""

    if _localhost_prefers_unreachable_ipv6(preview_url):
        return False
    try:
        with urlopen(preview_url, timeout=2) as response:
            return 200 <= response.status < 500
    except HTTPError as exc:
        return 200 <= exc.code < 500
    except (OSError, URLError):
        return False


def _dev_server_log_is_ready(stdout_log: Path, stdout_offset: int) -> bool:
    """仅检查本次启动追加的日志，识别常见前端开发服务器就绪标志。"""

    try:
        with stdout_log.open("rb") as stream:
            stream.seek(max(0, stdout_offset))
            content = _strip_ansi(stream.read().decode("utf-8", errors="replace")).lower()
    except OSError:
        return False
    ready_markers = (
        "compiled successfully",
        "compiled with warnings",
        "webpack compiled successfully",
        "you can now view",
        "built in ",
    )
    # Vite 的 ready in 会早于 Local 地址输出，不能在地址发布之前放行。
    return bool(_DEV_SERVER_URL_PATTERN.search(content)) or any(marker in content for marker in ready_markers)


_FATAL_STDERR_PATTERNS = (
    "cannot find module",
    "module not found",
    "failed to resolve",
    "could not resolve",
    "error:  ts",
    "syntaxerror:",
    "unexpected token",
)
_PRIVILEGED_PORT_EACCES_PATTERN = re.compile(
    r"listen\s+EACCES[^\n]*?(?:permission denied[^\n]*?)?:(\d+)\b",
    re.IGNORECASE,
)


def _privileged_port_permission_error(
    stdout_log: Path,
    stdout_offset: int,
    stderr_log: Path,
) -> int | None:
    """检查本轮前端启动日志是否包含 Linux 绑定 1024 以下特权端口的 EACCES 错误。"""

    chunks: list[str] = []
    try:
        with stdout_log.open("rb") as stream:
            stream.seek(max(0, stdout_offset))
            chunks.append(stream.read().decode("utf-8", errors="replace"))
    except OSError:
        pass
    try:
        chunks.append(stderr_log.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    match = _PRIVILEGED_PORT_EACCES_PATTERN.search("\n".join(chunks))
    if not match:
        return None
    port = int(match.group(1))
    return port if 0 < port < 1024 else None


def _dev_server_stderr_is_fatal(stderr_log: Path | None, stderr_offset: int = 0) -> bool:
    """仅检查本次启动追加的 stderr 日志是否包含致命编译错误。"""

    if stderr_log is None:
        return False
    try:
        with stderr_log.open("rb") as stream:
            stream.seek(max(0, stderr_offset))
            content = _strip_ansi(stream.read().decode("utf-8", errors="replace")).lower()
    except OSError:
        return False
    return any(pattern in content for pattern in _FATAL_STDERR_PATTERNS)


def _cleanup_unready_frontend_process(
    *,
    workspace: Path,
    process: subprocess.Popen[bytes],
    pid_file: Path,
    runtime_subdir: str,
) -> dict[str, Any] | None:
    """回收就绪检查失败但仍存活的真实前端子进程，避免后台残留继续占端口或写日志。"""

    if not callable(getattr(process, "wait", None)) or not callable(getattr(process, "kill", None)):
        _unregister_frontend_process(workspace, process, runtime_subdir=runtime_subdir)
        return None
    return _terminate_frontend_process(
        workspace=workspace,
        process=process,
        pid_file=pid_file,
        runtime_subdir=runtime_subdir,
    )


def _stop_frontend_process_from_pid_file(pid_file: Path) -> dict[str, Any]:
    """根据前端 PID 文件停止启动器创建的那个开发服务器进程。"""

    cleanup = {
        "attempted": False,
        "success": False,
        "source": "pid_file",
        "pid": None,
        "terminated": False,
        "forced": False,
    }
    if not pid_file.is_file():
        cleanup["success"] = True
        cleanup["finished_at"] = datetime.now(UTC).isoformat()
        return cleanup
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        if pid <= 0:
            raise ValueError("PID 必须为正整数")
    except (OSError, ValueError) as exc:
        cleanup["error"] = f"无法读取有效的前端 PID 文件：{exc}"
        cleanup["finished_at"] = datetime.now(UTC).isoformat()
        return cleanup

    cleanup["pid"] = pid
    if not _pid_is_running(pid):
        cleanup["stale"] = True
        cleanup["success"] = True
        _remove_pid_file(pid_file, cleanup, expected_pid=pid)
        cleanup["finished_at"] = datetime.now(UTC).isoformat()
        return cleanup

    cleanup["attempted"] = True
    _terminate_frontend_pid(pid, cleanup)
    if cleanup["success"]:
        _remove_pid_file(pid_file, cleanup, expected_pid=pid)
    cleanup["finished_at"] = datetime.now(UTC).isoformat()
    return cleanup


def _terminate_frontend_process(
    *,
    workspace: Path,
    process: subprocess.Popen[bytes],
    pid_file: Path,
    runtime_subdir: str = "launch",
) -> dict[str, Any]:
    """终止仍由当前后端持有的前端预览 Popen 对象。"""

    pid = process.pid if isinstance(process.pid, int) else None
    cleanup = {
        "attempted": process.poll() is None,
        "success": False,
        "source": "memory",
        "pid": pid,
        "terminated": False,
        "forced": False,
    }
    try:
        if process.poll() is None and os.name == "nt" and pid is not None:
            # Windows 直接终止启动器及其子进程树，不向共享控制台发送 Ctrl+C。
            cleanup["forced"] = True
            _force_kill_pid(pid)
            process.wait(timeout=FRONTEND_STOP_TIMEOUT_SECONDS)
        elif process.poll() is None and pid is not None:
            # POSIX 同样必须整树终止：包装链里的开发服务器是子进程，
            # 只 terminate Popen 会让它变成孤儿并继续重建受管目录。
            tree_exited, forced = _terminate_process_tree(pid)
            cleanup["forced"] = forced
            # 先回收 Popen，再判定结果：未回收的僵尸会让存活检查误判为仍在运行。
            try:
                process.wait(timeout=FRONTEND_STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                cleanup["forced"] = True
                process.kill()
                process.wait(timeout=FRONTEND_STOP_TIMEOUT_SECONDS)
            cleanup["terminated"] = process.poll() is not None and not _running_pids(
                _process_tree_pids(pid)
            )
            cleanup["success"] = cleanup["terminated"] and tree_exited
            cleanup["finished_at"] = datetime.now(UTC).isoformat()
            if cleanup["success"]:
                _unregister_frontend_process(workspace, process, runtime_subdir=runtime_subdir)
                _remove_pid_file(pid_file, cleanup, expected_pid=pid)
            return cleanup
        cleanup["terminated"] = process.poll() is not None
        cleanup["success"] = cleanup["terminated"]
    except (OSError, subprocess.TimeoutExpired) as exc:
        cleanup["error"] = str(exc)
    if cleanup["success"]:
        _unregister_frontend_process(workspace, process, runtime_subdir=runtime_subdir)
        _remove_pid_file(pid_file, cleanup, expected_pid=pid)
    cleanup["finished_at"] = datetime.now(UTC).isoformat()
    return cleanup


def _terminate_frontend_pid(pid: int, cleanup: dict[str, Any]) -> None:
    """先温和停止前端启动进程及其全部后代，超时后再强制结束。"""

    try:
        success, forced = _terminate_process_tree(pid)
        cleanup["forced"] = forced
        cleanup["terminated"] = success
        cleanup["success"] = success
        if not success:
            cleanup["error"] = "强制结束前端预览进程后仍无法确认进程退出。"
    except OSError as exc:
        cleanup["error"] = str(exc)


def _process_tree_pids(pid: int) -> list[int]:
    """展开指定进程及其全部后代，父进程排在子进程之前。

    预览前端由包管理器包装启动（`pnpm run dev` 实际是 外层 pnpm → 内层 pnpm → vite
    三层），只终止记录在案的 PID 会把真正的开发服务器留成孤儿——它继续运行并重建
    `frontend/.vite/deps`，让下一次 Bootstrap 误判成"已存在受管产物"而拒绝生成模板。
    POSIX 没有 `taskkill /T` 的等价物，必须自己展开进程树。

    父进程退出后子进程会被 reparent 到 1，树就再也找不回来了，因此调用方必须在
    发送任何终止信号之前完成展开。
    """

    try:
        ps_kwargs: dict[str, Any] = {
            "capture_output": True,
            "timeout": FRONTEND_STOP_TIMEOUT_SECONDS,
            "check": False,
        }
        apply_sanitized_subprocess_env(ps_kwargs)
        completed = subprocess.run(["ps", "-eo", "pid=,ppid="], **ps_kwargs)
    except (OSError, subprocess.SubprocessError):
        return [pid]

    children: dict[int, list[int]] = {}
    for line in subprocess_output_text(completed.stdout).splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        try:
            child_pid, parent_pid = int(fields[0]), int(fields[1])
        except ValueError:
            continue
        children.setdefault(parent_pid, []).append(child_pid)

    ordered = [pid]
    cursor = 0
    while cursor < len(ordered):
        ordered.extend(children.get(ordered[cursor], []))
        cursor += 1
    return ordered


def _terminate_process_tree(pid: int) -> tuple[bool, bool]:
    """终止指定进程及其全部后代，返回 (是否确认全部退出, 是否动用了强制终止)。"""

    if os.name == "nt":
        # PID 文件恢复与内存进程停机使用相同的整树终止能力。
        _force_kill_pid(pid)
        return _wait_for_pid_exit(pid, FRONTEND_STOP_TIMEOUT_SECONDS), True

    targets = _process_tree_pids(pid)
    for target in targets:
        try:
            os.kill(target, signal.SIGTERM)
        except OSError:
            continue
    if _wait_for_pids_exit(targets, FRONTEND_STOP_TIMEOUT_SECONDS):
        return True, False
    for target in targets:
        if not _pid_is_running(target):
            continue
        try:
            os.kill(target, signal.SIGKILL)
        except OSError:
            continue
    return _wait_for_pids_exit(targets, FRONTEND_STOP_TIMEOUT_SECONDS), True


def _wait_for_pids_exit(pids: list[int], timeout_seconds: float) -> bool:
    """在有限时间内轮询一组 PID 是否全部退出。"""

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not _running_pids(pids):
            return True
        time.sleep(FRONTEND_STOP_POLL_INTERVAL_SECONDS)
    return not _running_pids(pids)


def _running_pids(pids: list[int]) -> set[int]:
    """返回其中仍真实在运行的 PID。

    不能直接用 `os.kill(pid, 0)`：它对**僵尸进程**同样成功（进程已退出但尚未被父进程
    回收），等待循环会因此永远超时而误报"无法确认进程退出"。这里按进程状态排除 Z。
    """

    if not pids:
        return set()
    try:
        ps_kwargs: dict[str, Any] = {
            "capture_output": True,
            "timeout": FRONTEND_STOP_TIMEOUT_SECONDS,
            "check": False,
        }
        apply_sanitized_subprocess_env(ps_kwargs)
        completed = subprocess.run(
            ["ps", "-o", "pid=,stat=", "-p", ",".join(str(pid) for pid in pids)],
            **ps_kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        # 状态查询不可用时退回零信号检查，宁可保守也不要漏判存活。
        return {pid for pid in pids if _pid_is_running(pid)}

    running: set[int] = set()
    for line in subprocess_output_text(completed.stdout).splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        try:
            pid = int(fields[0])
        except ValueError:
            continue
        if not fields[1].upper().startswith("Z"):
            running.add(pid)
    return running


def _force_kill_pid(pid: int) -> None:
    """使用当前操作系统的强制终止能力结束指定 PID。"""

    if os.name == "nt":
        completed = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=FRONTEND_STOP_TIMEOUT_SECONDS,
            check=False,
            # 重启会先清理旧预览，taskkill 也必须显式隐藏自己的控制台。
            creationflags=WINDOWS_CREATE_NO_WINDOW,
        )
        if completed.returncode != 0 and _pid_is_running(pid):
            message = (
                subprocess_output_text(completed.stderr)
                or subprocess_output_text(completed.stdout)
                or "taskkill 执行失败"
            ).strip()
            raise OSError(message)
        return
    os.kill(pid, signal.SIGKILL)


def _wait_for_pid_exit(pid: int, timeout_seconds: float) -> bool:
    """在有限时间内轮询指定 PID 是否已经退出。"""

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not _pid_is_running(pid):
            return True
        time.sleep(FRONTEND_STOP_POLL_INTERVAL_SECONDS)
    return not _pid_is_running(pid)


def _pid_is_running(pid: int) -> bool:
    """只读检查 PID，避免 Windows 零信号调用意外终止进程。"""

    return pid_is_running(pid)


def _remove_pid_file(
    pid_file: Path,
    cleanup: dict[str, Any],
    *,
    expected_pid: int | None,
) -> None:
    """仅在 PID 文件仍指向预期进程时删除它，避免清掉新启动记录。"""

    try:
        if not pid_file.is_file():
            return
        current_pid = int(pid_file.read_text(encoding="utf-8").strip())
        if expected_pid is not None and current_pid != expected_pid:
            cleanup["pid_file_preserved"] = True
            return
        pid_file.unlink()
        cleanup["pid_file_removed"] = True
    except (OSError, ValueError) as exc:
        cleanup["pid_file_error"] = str(exc)


def _base_launch_payload(
    *,
    root: Path,
    package_json_path: Path,
    package_manager: str,
    script_name: str,
    runtime_root: Path,
) -> dict[str, Any]:
    return {
        "workspace": str(root),
        "package_json_path": str(package_json_path),
        "package_json_relative_path": _relative(package_json_path, root),
        "package_manager": package_manager,
        "script": script_name,
        "runtime_root": str(runtime_root),
    }


def _failed_launch(
    message: str,
    *,
    root: Path,
    package_json_path: Path | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    category: str = "process",
) -> dict[str, Any]:
    """统一返回启动失败摘要及可进入后续诊断的结构化证据。"""
    result = {
        "status": "failed",
        "message": message,
        "workspace": str(root),
        "package_json_path": str(package_json_path) if package_json_path else None,
        "diagnostics": diagnostics or [make_diagnostic(stage="frontend_validation", category=category, message=message)],
    }
    result["diagnostics"] = launch_diagnostics(root, "frontend", result)
    return result


def _relative(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)

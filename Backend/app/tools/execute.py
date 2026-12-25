"""Standalone shell execution tool for code-generation agents.

The deepagents ``FilesystemMiddleware`` does not support ``SandboxBackendProtocol``
backends when ``FilesystemPermission`` rules are in use — it raises
``NotImplementedError``. Rather than pushing execute into the backend layer,
this tool uses the workspace process registry in the workspace root, preserving
deletion-time process cancellation while bypassing middleware execution.

This is intentionally NOT a ``SandboxBackendProtocol.execute()`` implementation —
it's a standalone tool passed via ``create_deep_agent(tools=[...])``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app.services.workspace_process_registry import workspace_process_registry

WORKSPACE_ROOT: str | None = None
"""Injected workspace root — set by :func:`create_execute_tool` once per agent."""


class ExecuteInput(BaseModel):
    command: str = Field(
        description=(
            "Shell command to execute in the workspace root directory. "
            "Use absolute paths or prefix frontend commands with 'cd frontend &&'. "
            "Prefer the repository's declared package manager, local dependencies, and package scripts. "
            "Run checks directly without output-truncating or success-forcing constructs such as "
            "'| head', '| tail', '|| true', or '; true', because they can hide the real exit code. "
            "Examples: 'cd frontend && pnpm typecheck', "
            "'cd frontend && pnpm build', 'pnpm test'."
        )
    )
    timeout: int | None = Field(
        default=None,
        description="Optional timeout in seconds. Defaults to no timeout.",
    )


def _merge_path_entries(extra_dirs: list[str], current_path: str) -> str:
    """按优先级将兜底工具目录前置到 PATH 并去重。"""

    merged: list[str] = []
    seen: set[str] = set()
    for entry in [*extra_dirs, *current_path.split(os.pathsep)]:
        cleaned = entry.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        merged.append(cleaned)
    return os.pathsep.join(merged)


def _linux_execute_env(workspace_root: Path) -> dict[str, str] | None:
    """在 Linux/UOS 下为 execute 补齐兜底探测到的 Node/Java/Maven 与内网镜像源环境。"""

    if sys.platform != "linux":
        return None
    base_env = dict(os.environ)
    env = dict(base_env)
    extra_paths: list[str] = []

    # 1. 尝试补齐前端 Node 路径与企业内网 npm registry（仅注环境变量，不重复写 .npmrc）。
    try:
        from app.services.frontend_node_runtime import FrontendNodeError, resolve_frontend_node

        node_runtime = resolve_frontend_node(workspace_root)
        node_dir = str(node_runtime.executable.parent)
        if node_dir:
            extra_paths.append(node_dir)
    except (FrontendNodeError, OSError):
        pass

    registry = env.get("DEVAGENTSTUDIO_NPM_REGISTRY", "").strip().rstrip("/")
    if registry:
        for key in ("npm_config_registry", "pnpm_config_registry", "COREPACK_NPM_REGISTRY"):
            env.setdefault(key, registry)

    # 2. 尝试补齐后端 Maven 与 Java 工具链路径及 JAVA_HOME / MAVEN_HOME。
    try:
        from app.services.backend_java_runtime import resolve_java_command, resolve_maven_command

        backend_root = next(
            (
                candidate
                for candidate in (workspace_root / "backend", workspace_root / "Backend", workspace_root)
                if (candidate / "pom.xml").is_file()
            ),
            workspace_root,
        )
        maven_cmd, maven_env = resolve_maven_command(backend_root, env)
        if maven_cmd:
            maven_path = Path(maven_cmd)
            if maven_path.is_absolute() and maven_path.parent.is_dir():
                extra_paths.append(str(maven_path.parent))
        if maven_env.get("MAVEN_HOME") and not env.get("MAVEN_HOME"):
            env["MAVEN_HOME"] = maven_env["MAVEN_HOME"]

        java_cmd, java_env = resolve_java_command(maven_env)
        if java_cmd:
            java_path = Path(java_cmd)
            if java_path.is_absolute() and java_path.parent.is_dir():
                extra_paths.append(str(java_path.parent))
        if java_env.get("JAVA_HOME") and not env.get("JAVA_HOME"):
            env["JAVA_HOME"] = java_env["JAVA_HOME"]
    except OSError:
        pass

    if extra_paths:
        env["PATH"] = _merge_path_entries(extra_paths, env.get("PATH", ""))
    return env if env != base_env else None


def create_execute_tool(
    workspace_root: str | None, *, blocked_by: Callable[[], str | None] | None = None,
):
    """创建工作区命令工具，可在启动任何进程前执行场景授权策略。"""

    cwd_path = Path(workspace_root).resolve() if workspace_root else Path.cwd()
    cwd = str(cwd_path)

    @tool("execute", args_schema=ExecuteInput)
    def execute_command(command: str, timeout: int | None = None) -> str:
        """Execute a shell command in the workspace root directory.

        Use this tool to run build, typecheck, lint, test, and dev-server
        commands.  Do NOT create temporary .sh/.js/.py scripts — call this
        tool directly instead. Use the returned exit_code, stdout, and stderr
        to diagnose failures, fix relevant code, and rerun the failed check.

        Commands execute in the workspace's frontend/ directory by default.
        Long-running commands like dev servers may time out; use timeout=0
        for those if needed.
        """
        if blocked_by is not None and (reason := blocked_by()):
            return json.dumps({"exit_code": 1, "stdout": "", "stderr": reason}, ensure_ascii=False)
        try:
            shell_kwargs: dict[str, Any] = {}
            # Debian/UOS 默认 /bin/sh 指向 dash，不支持 source 和 bash 语法；优先使用 /bin/bash。
            if sys.platform == "linux" and os.path.isfile("/bin/bash") and os.access("/bin/bash", os.X_OK):
                shell_kwargs["executable"] = "/bin/bash"
            linux_env = _linux_execute_env(cwd_path)
            if linux_env is not None:
                shell_kwargs["env"] = linux_env
            result = workspace_process_registry.run(
                command,
                workspace=cwd,
                shell=True,
                capture_output=True,
                text=True,
                cwd=cwd,
                timeout=timeout,
                **shell_kwargs,
            )
            return json.dumps(
                {
                    "tool": "execute",
                    "exit_code": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                },
                ensure_ascii=False,
            )
        except subprocess.TimeoutExpired:
            return json.dumps(
                {
                    "tool": "execute",
                    "exit_code": -1,
                    "stdout": "",
                    "stderr": f"Command timed out after {timeout}s: {command}",
                },
                ensure_ascii=False,
            )
        except OSError as exc:
            return json.dumps(
                {
                    "tool": "execute",
                    "exit_code": -1,
                    "stdout": "",
                    "stderr": str(exc),
                },
                ensure_ascii=False,
            )

    return execute_command

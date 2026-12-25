"""二次修改的前端编译、打包与项目重启验收。"""

from __future__ import annotations

import re
import shutil
from typing import Any

from app.services.backend_process_registry import backend_launch_lock
from app.services.direct_restart_diagnostics import capture_direct_restart_failure
from app.services.frontend_node_runtime import (
    FrontendNodeError,
    frontend_package_manager_argv,
    resolve_frontend_node,
)
from app.services.integration_test_runner import (
    _find_frontend_package,
    _missing_tool_result,
    _run_command_result,
)
from app.services.project_launcher import run_project_restart_validation
from app.services.small_task_context import repair_candidate_files
from app.workspace.spec_documents import workflow_artifact_root, workspace_root


DIRECT_FRONTEND_BUILD_CHECKS: frozenset[str] = frozenset({"frontend_typecheck", "frontend_build"})
_VITE_SOURCE_PATH = re.compile(
    r'''\bfrom\s+["']([^"'\n]+\.[jt]sx?)["']|^file:\s*(.+?\.[jt]sx?)(?::\d|$)''',
    re.MULTILINE,
)


def run_direct_fix_validation(
    state: dict[str, Any],
    *,
    affected_layers: set[str],
) -> dict[str, Any]:
    """按类型检查、工程声明的构建脚本及重启验收，修复后也不能省略失败门禁。"""

    results: list[dict[str, Any]] = []
    if "frontend" in affected_layers:
        root = workspace_root(state).resolve()
        frontend = _find_frontend_package(root)
        node_runtime = None
        package_manager_argv: list[str] | None = None
        missing_evidence: str | None = None
        if frontend is None:
            missing_evidence = "未找到前端 package.json。"
        else:
            try:
                node_runtime = resolve_frontend_node(root).configure_npm_registry(
                    workspace=root,
                    cwd=frontend.cwd,
                )
                package_manager_argv = frontend_package_manager_argv(
                    node_runtime,
                    frontend.package_manager,
                    frontend.package_json.get("packageManager"),
                    workspace=root,
                    cwd=frontend.cwd,
                )
            except FrontendNodeError as exc:
                # 兜底兼容测试环境中只模拟 shutil.which 的旧路径。
                fallback_manager = shutil.which(frontend.package_manager)
                if fallback_manager:
                    package_manager_argv = [fallback_manager]
                    node_runtime = None
                else:
                    missing_evidence = str(exc) or f"未找到包管理器命令：{frontend.package_manager}。"
        if frontend is None or package_manager_argv is None:
            result = _missing_tool_result(
                check_id="frontend_typecheck",
                name="前端类型检查（tsc -b）",
                layer="frontend",
                language="typescript",
                required=True,
                evidence=missing_evidence or "未找到前端包管理器。",
                on_progress=None,
            )
            return {"test_results": [result], "test_events": [result["id"]]}

        log_root = workflow_artifact_root(state).resolve() / "runtime" / "direct-validation"
        # 构建工具由当前工程的 build 脚本决定，不能把 Rsbuild 等工程当成 Vite。
        checks = (
            ("frontend_typecheck", "前端类型检查（tsc -b）", ["exec", "tsc", "-b"]),
            ("frontend_build", "前端构建检查（build 脚本）", ["run", "build"]),
        )
        # 分开执行以保留准确的命令、退出码和日志，同时保证 && 的短路语义。
        for check_id, name, command in checks:
            result = _run_command_result(
                check_id=check_id,
                name=name,
                layer="frontend",
                language="typescript",
                argv=[*package_manager_argv, *command],
                cwd=frontend.cwd,
                root=root,
                log_root=log_root,
                required=True,
                on_progress=None,
                node_runtime=node_runtime,
                package_manager_argv=package_manager_argv,
            )
            results.append(result)
            if not result["passed"]:
                return {"test_results": results, "test_events": [item["id"] for item in results]}

    # 修复后的产物也要完成整套验收，避免只通过类型检查就遗漏打包或启动错误。
    workspace = str(state.get("workspace") or state.get("workspace_path") or "").strip()
    if workspace:
        root = workspace_root(state).expanduser().resolve()
        # 手动重启与验收共用同一把锁，确保日志快照仍对应本轮启动。
        with backend_launch_lock(root):
            restart = run_project_restart_validation(state)
            capture_direct_restart_failure(root, restart["test_results"])
    else:
        restart = run_project_restart_validation(state)
    results.extend(restart["test_results"])
    return {"test_results": results, "test_events": [item["id"] for item in results]}


def direct_frontend_diagnostic_paths(state: dict[str, Any]) -> list[str]:
    """复用单测诊断解析，仅授权当前前端工程中真实存在的报错源码。"""

    workspace = str(state.get("workspace") or state.get("workspace_path") or "").strip()
    if not workspace:
        return []
    root = workspace_root(state).resolve()
    frontend = _find_frontend_package(root)
    if frontend is None:
        return []
    requests = state.get("revision_requests")
    candidates: list[str] = []
    for request in requests if isinstance(requests, list) else []:
        check = request.get("failed_check") if isinstance(request, dict) else None
        if not isinstance(check, dict) or check.get("id") not in DIRECT_FRONTEND_BUILD_CHECKS:
            continue
        execution = check.get("execution")
        if check.get("passed") is not False or not isinstance(execution, dict):
            continue
        cwd = (root / str(execution.get("cwd") or "")).resolve()
        if cwd != frontend.cwd.resolve() or not cwd.is_relative_to(root):
            continue
        diagnostic = "\n".join(
            str(value or "") for value in (
                execution.get("stdout_tail"), execution.get("stderr_tail"), check.get("evidence"),
            )
        )
        # Vite 的模块解析错误通常只有 importer/file 路径，没有行列号。
        # 转成统一诊断格式后仍由共享解析器执行存在性、工作区和源码范围检查。
        vite_paths = [
            next(value for value in match.groups() if value)
            for match in _VITE_SOURCE_PATH.finditer(diagnostic[:24_000])
        ]
        task = {
            "allowed_paths": [(cwd / "src").relative_to(root).as_posix()],
            "failure_evidence": {
                "evidence": "\n".join(f"{path}:1:1" for path in vite_paths),
                "failed_attempt": {"execution": execution},
            },
        }
        candidates.extend(repair_candidate_files(task, workspace))
    return list(dict.fromkeys(candidates))[:100]

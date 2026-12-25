from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from app.observability.build_instrumentation import unit_test_child_trace

from app.services.data_source_policy import read_application_datasource_type
from app.services.backend_launch_support import _maven_log_environment
from app.services.backend_process_registry import backend_launch_lock
from app.services.frontend_node_runtime import (
    FrontendNodeError, FrontendNodeRuntime, frontend_dependencies_node, frontend_operation_lock,
    frontend_package_manager, frontend_package_manager_argv, has_matching_frontend_dependencies,
    record_frontend_dependencies, resolve_frontend_node,
)
from app.services.workspace_process_registry import workspace_process_registry
from app.services.backend_startup_check import run_backend_startup_check
from app.services.backend_startup_diagnostics import startup_source_fingerprint
from app.utils.subprocess_output import subprocess_output_text
from app.workspace.spec_documents import workflow_artifact_root, workspace_root


COMMAND_TIMEOUT_SECONDS = 180
FRONTEND_INSTALL_TIMEOUT_SECONDS = 600
COMMAND_OUTPUT_SUMMARY_LIMIT = 4_000
CheckProgressCallback = Callable[[dict[str, Any]], None]
IntegrationCheckPhase = Literal["all", "build", "unit"]


@dataclass(frozen=True)
class PackageProject:
    cwd: Path
    package_json: dict[str, Any]
    package_json_path: Path
    package_manager: str


def _application_has_no_backend_business(state: dict[str, Any]) -> bool:
    """应用无后端业务实体且无 API 契约时，视为纯前端运行时。"""

    plan = state.get("technical_plan")
    if not isinstance(plan, dict):
        return False
    entities = plan.get("entities")
    api_contracts = plan.get("api_contracts")
    entities_empty = isinstance(entities, list) and len(entities) == 0
    api_empty = isinstance(api_contracts, list) and len(api_contracts) == 0
    return entities_empty and api_empty


def run_integration_checks(
    state: dict[str, Any],
    *,
    on_progress: CheckProgressCallback | None = None,
    phase: IntegrationCheckPhase = "all",
    artifact_namespace: str = "tests",
    frontend_install_result: dict[str, Any] | None = None,
    affected_layers: set[str] | None = None,
    install_frontend_dependencies: bool = True,
    frontend_install_timeout_seconds: int = FRONTEND_INSTALL_TIMEOUT_SECONDS,
    include_backend_startup: bool = False,
) -> dict[str, Any]:
    """按阶段和受影响层执行检查，支持快速修改复用同一套确定性命令。"""

    if phase not in {"all", "build", "unit"}:
        raise ValueError(f"不支持的集成检查阶段：{phase}")

    root = workspace_root(state).resolve()
    from app.services.template_reconcile.desired import is_frontend_only_workspace

    frontend_only_app = is_frontend_only_workspace(root)
    safe_namespace = _safe_artifact_namespace(artifact_namespace)
    log_root = workflow_artifact_root(state).resolve() / "runtime" / safe_namespace
    log_root.mkdir(parents=True, exist_ok=True)
    frontend = _find_frontend_package(root)
    datasource_type = _configured_datasource_type(root)
    affected_unit_test_layers = _unit_test_affected_layers(state)
    default_layers = {"frontend"} if frontend_only_app else {"frontend", "backend"}
    selected_layers = (
        default_layers
        if affected_layers is None
        else {str(layer).strip().lower() for layer in affected_layers}
        & default_layers
    )

    results: list[dict[str, Any]] = []
    events: list[str] = []
    frontend_unit_tests_affected = (
        affected_unit_test_layers is None
        or "frontend" in affected_unit_test_layers
    )
    backend_unit_tests_affected = (
        affected_unit_test_layers is None
        or "backend" in affected_unit_test_layers
    )

    frontend_results: list[dict[str, Any]] = []
    if "frontend" in selected_layers:
        with frontend_operation_lock(root):
            if phase in {"all", "build"}:
                frontend_results = _frontend_checks(
                    root,
                    log_root,
                    frontend,
                    state=state,
                    unit_tests_affected=frontend_unit_tests_affected,
                    include_unit_tests=phase == "all",
                    on_progress=on_progress,
                    preinstalled_result=frontend_install_result,
                    install_dependencies=install_frontend_dependencies,
                    install_timeout_seconds=frontend_install_timeout_seconds,
                )
            else:
                frontend_results = _frontend_unit_checks(
                    root,
                    log_root,
                    frontend,
                    state=state,
                    unit_tests_affected=frontend_unit_tests_affected,
                    on_progress=on_progress,
                    install_dependencies=install_frontend_dependencies,
                )
    for result in frontend_results:
        results.append(result)
        events.append(result["id"])
    # 纯前端工程只执行前端检查，不进入后端分支，也不输出后端跳过检查项。
    if frontend_only_app:
        return {"test_results": results, "test_events": events}
    no_backend_business = _application_has_no_backend_business(state)
    # 纯前端应用（无实体、无 API 契约）即使数据源为 database，也不启动 Maven/Java，
    # 避免后端骨架模板触发环境级阻塞（如 macOS 未注册 JRE）。
    if no_backend_business:
        backend_results = _backend_checks_skipped_for_frontend_only(
            phase=phase,
            include_backend_startup=include_backend_startup,
            on_progress=on_progress,
        )
        for result in backend_results:
            results.append(result)
            events.append(result["id"])
    # Static 是纯前端运行时，即使模板保留 pom.xml 也不得触发后端质量门。
    elif "backend" in selected_layers and datasource_type != "static":
        frontend_failed = (
            "frontend" in selected_layers
            and frontend is not None
            and _has_blocking_failure(frontend_results)
        )
        # 后端构建与启动检查之间始终持锁，确保复制的是同一次 Maven 构建产物。
        with nullcontext() if frontend_failed else backend_launch_lock(root):
            if frontend_failed:
                backend_results = _backend_checks_skipped_after_frontend_failure(
                    phase=phase,
                    on_progress=on_progress,
                )
            elif phase in {"all", "build"}:
                backend_results = _backend_checks(
                    root,
                    log_root,
                    state=state,
                    unit_tests_affected=backend_unit_tests_affected,
                    include_unit_tests=phase == "all",
                    on_progress=on_progress,
                )
            else:
                backend_results = _backend_unit_checks(
                    root,
                    log_root,
                    state=state,
                    unit_tests_affected=backend_unit_tests_affected,
                    on_progress=on_progress,
                )
            if include_backend_startup and phase in {"all", "build"}:
                startup = _backend_startup_result(state, root, log_root, backend_results, on_progress)
                index = next((i + 1 for i, item in enumerate(backend_results)
                              if item["id"] == "backend_build"), len(backend_results))
                backend_results.insert(index, startup)
        for result in backend_results:
            results.append(result)
            events.append(result["id"])
    elif include_backend_startup and phase in {"all", "build"}:
        results.append(_skipped_after_blocking_failure_result(
            check_id="backend_startup", name="后端启动检查", layer="backend", language=None,
            evidence="本轮不执行后端检查，跳过后端启动检测。", required=False,
            on_progress=on_progress,
        ))
        events.append("backend_startup")
    if include_backend_startup:
        for check in results:
            if check["id"] == "backend_startup" and "source_fingerprint" not in check:
                check["source_fingerprint"] = startup_source_fingerprint(root)
    return {"test_results": results, "test_events": events}


def _backend_startup_result(
    state: dict[str, Any], root: Path, log_root: Path,
    backend_results: list[dict[str, Any]], on_progress: CheckProgressCallback | None,
) -> dict[str, Any]:
    """仅在真实后端构建成功后检测新产物；前置失败不产生重复修复请求。"""
    build = next((item for item in backend_results if item["id"] == "backend_build"), {})
    backend_root = _find_maven_project_root(root)
    if not backend_root or not build.get("passed") or build.get("skipped"):
        return _skipped_after_blocking_failure_result(
            check_id="backend_startup", name="后端启动检查", layer="backend", language="java",
            evidence=("未发现 Maven 工程，跳过后端启动检查。" if not backend_root
                      else "前置检查失败，后端启动检查未执行。"),
            required=bool(backend_root), on_progress=on_progress,
        )
    maven = _maven_command(backend_root)
    # 构建成功说明 Maven 已被识别；仍在启动服务中显式处理命令消失后的失败。
    return run_backend_startup_check(
        root=root, backend_root=backend_root, log_root=log_root,
        run_id=str(state.get("active_run_id") or ""),
        maven_command=maven[0] if maven else "mvn", on_progress=on_progress,
    )


def _safe_artifact_namespace(value: str) -> str:
    """把检查日志命名空间限制为单层相对目录名。"""

    normalized = str(value or "tests").strip().replace("\\", "_").replace("/", "_")
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", normalized).strip("._")
    return normalized[:80] or "tests"


def _unit_test_affected_layers(state: dict[str, Any]) -> set[str] | None:
    """规范化单元测试受影响层；字段缺失时返回 None 以兼容旧调用方。"""

    if "unit_test_affected_layers" not in state:
        return None
    raw_layers = state.get("unit_test_affected_layers")
    if isinstance(raw_layers, str):
        raw_layers = [raw_layers]
    if not isinstance(raw_layers, (list, tuple, set)):
        return set()
    return {
        str(layer).strip().lower()
        for layer in raw_layers
        if str(layer).strip()
    }


def _configured_datasource_type(root: Path) -> str | None:
    """仅在合法应用配置存在时读取权威类型，普通快速修改工作区继续自动发现工程。"""

    application_path = root / WORKSPACE_ARTIFACT_DIR / "application.json"
    if not application_path.is_file():
        return None
    return read_application_datasource_type(root)


def report_check_progress(
    on_progress: CheckProgressCallback | None,
    *,
    check: dict[str, Any],
    status: str,
) -> None:
    """安全地发送单项检查的实时状态，进度展示失败不能影响实际测试。"""

    if on_progress is None:
        return
    try:
        on_progress({"check": check, "status": status})
    except Exception:
        return


def _frontend_checks(
    root: Path,
    log_root: Path,
    frontend: PackageProject | None,
    *,
    state: dict[str, Any] | None = None,
    unit_tests_affected: bool = True,
    include_unit_tests: bool = True,
    on_progress: CheckProgressCallback | None = None,
    preinstalled_result: dict[str, Any] | None = None,
    install_dependencies: bool = True,
    install_timeout_seconds: int,
) -> list[dict[str, Any]]:
    """依次执行前端安装、构建和可选的单元测试。"""

    if frontend is None:
        results = [
            _missing_tool_result(
                check_id="frontend_install",
                name="前端依赖安装检查",
                layer="frontend",
                language="typescript",
                evidence="未找到前端 package.json，无法执行前端依赖安装和构建检查。",
                required=True,
                on_progress=on_progress,
            ),
        ]
        if include_unit_tests:
            results.append(
                _missing_tool_result(
                    check_id="frontend_unit_tests",
                    name="前端单元测试",
                    layer="frontend",
                    language="typescript",
                    evidence="未找到前端 package.json，无法确认对应单元测试文件，跳过前端单元测试。",
                    required=False,
                    on_progress=on_progress,
                )
            )
        return results

    node_runtime: FrontendNodeRuntime | None = None
    package_manager_argv: list[str] | None = None
    setup_error: str | None = None
    try:
        node_runtime = resolve_frontend_node(root).configure_npm_registry(workspace=root, cwd=frontend.cwd)
        package_manager_argv = frontend_package_manager_argv(
            node_runtime, frontend.package_manager, frontend.package_json.get("packageManager"),
            workspace=root, cwd=frontend.cwd,
        )
    except FrontendNodeError as exc:
        setup_error = str(exc)
    reuse_install = (
        package_manager_argv is not None and node_runtime is not None
        and isinstance(preinstalled_result, dict)
        and preinstalled_result.get("passed") is True
        and node_runtime.matches(_check_node_evidence(preinstalled_result))
        and has_matching_frontend_dependencies(
            root / WORKSPACE_ARTIFACT_DIR / "runtime/launch", frontend.cwd, node_runtime,
        )
    )
    install_result = dict(preinstalled_result) if reuse_install and preinstalled_result is not None else (
        _run_command_result(
            check_id="frontend_install",
            name="前端依赖安装检查",
            layer="frontend",
            language="typescript",
            argv=[*package_manager_argv, "install"],
            timeout_seconds=install_timeout_seconds,
            cwd=frontend.cwd,
            root=root,
            log_root=log_root,
            required=True,
            on_progress=on_progress,
            node_runtime=node_runtime,
            package_manager_argv=package_manager_argv,
        )
        if package_manager_argv and install_dependencies
        else _missing_tool_result(
            check_id="frontend_install",
            name="前端依赖安装检查",
            layer="frontend",
            language="typescript",
            evidence=(
                "快速修改验证复用工作区现有依赖，不重复执行依赖安装。"
                if not install_dependencies
                else setup_error or f"未找到包管理器命令：{frontend.package_manager}。"
            ),
            required=install_dependencies,
            on_progress=on_progress,
        )
    )
    if reuse_install:
        report_check_progress(
            on_progress,
            status="passed" if install_result.get("passed") is True else "failed",
            check=install_result,
        )
    build_result = _run_script_result(
        check_id="frontend_build",
        name="前端构建检查",
        layer="frontend",
        language="typescript",
        package=frontend,
        script_name="build",
        root=root,
        log_root=log_root,
        required=True,
        on_progress=on_progress,
        node_runtime=node_runtime,
        package_manager_argv=package_manager_argv,
        setup_error=setup_error,
    )
    if not include_unit_tests:
        return [install_result, build_result]
    blocked_reason = None
    if not install_result["passed"]:
        blocked_reason = "前端依赖安装检查失败，跳过本轮前端单元测试。"
    elif not build_result["passed"]:
        blocked_reason = "前端构建检查失败，跳过本轮前端单元测试。"
    unit_results = _frontend_unit_test_results(
        root=root,
        log_root=log_root,
        frontend=frontend,
        state=state or {},
        unit_tests_affected=unit_tests_affected,
        blocked_reason=blocked_reason,
        on_progress=on_progress,
        node_runtime=node_runtime,
        package_manager_argv=package_manager_argv,
        setup_error=setup_error,
    )
    return [install_result, build_result, *unit_results]


def _frontend_unit_checks(
    root: Path,
    log_root: Path,
    frontend: PackageProject | None,
    *,
    state: dict[str, Any],
    unit_tests_affected: bool,
    on_progress: CheckProgressCallback | None,
    install_dependencies: bool,
) -> list[dict[str, Any]]:
    """独立执行前端单测，存在对应测试时按需准备依赖。"""

    if frontend is None:
        return [
            _missing_tool_result(
                check_id="frontend_unit_tests",
                name="前端单元测试",
                layer="frontend",
                language="typescript",
                evidence="未找到前端 package.json，无法确认对应单元测试文件，跳过前端单元测试。",
                required=False,
                on_progress=on_progress,
            )
        ]
    blocked_reason = _blocked_by_previous_check(
        state,
        check_ids=("frontend_install", "frontend_build"),
        evidence="前端构建检查未通过，跳过本轮前端单元测试。",
    )
    return _frontend_unit_test_results(
        root=root,
        log_root=log_root,
        frontend=frontend,
        state=state,
        unit_tests_affected=unit_tests_affected,
        blocked_reason=blocked_reason,
        on_progress=on_progress,
        prepare_dependencies=install_dependencies,
    )


def _frontend_unit_test_results(
    *,
    root: Path,
    log_root: Path,
    frontend: PackageProject,
    state: dict[str, Any] | None = None,
    unit_tests_affected: bool = True,
    blocked_reason: str | None = None,
    on_progress: CheckProgressCallback | None = None,
    node_runtime: FrontendNodeRuntime | None = None,
    package_manager_argv: list[str] | None = None,
    setup_error: str | None = None,
    prepare_dependencies: bool = False,
) -> list[dict[str, Any]]:
    """仅在存在对应测试且配置了测试脚本时准备依赖并执行测试。"""

    state = state or {}
    has_tests = (
        _has_corresponding_unit_tests(state, root, "frontend")
        if "unit_test_affected_layers" in state
        else _has_frontend_unit_tests(frontend.cwd)
    )
    if not has_tests:
        blocked_reason = "本次前端功能没有对应单元测试文件，按策略通过。"
    elif not unit_tests_affected:
        blocked_reason = "本次变更未影响前端业务代码，跳过前端单元测试。"
    script_name = _first_script(_scripts(frontend), ("test:unit", "test"))
    results: list[dict[str, Any]] = []
    if prepare_dependencies and script_name and not blocked_reason:
        try:
            node_runtime = resolve_frontend_node(root).configure_npm_registry(workspace=root, cwd=frontend.cwd)
            package_manager_argv = frontend_package_manager_argv(
                node_runtime, frontend.package_manager, frontend.package_json.get("packageManager"),
                workspace=root, cwd=frontend.cwd,
            )
        except FrontendNodeError as exc:
            setup_error = str(exc)
        else:
            if not _frontend_unit_dependencies_ready(root, frontend, node_runtime):
                argv = [*package_manager_argv, "install"]
                if frontend.package_manager == "pnpm":
                    argv.append("--prod=false")
                    if (frontend.cwd / "pnpm-lock.yaml").is_file():
                        argv.append("--frozen-lockfile")
                install = _run_command_result(
                    check_id="frontend_install", name="前端依赖安装检查",
                    layer="frontend", language="typescript", argv=argv,
                    cwd=frontend.cwd, root=root, log_root=log_root, required=True,
                    on_progress=on_progress, node_runtime=node_runtime,
                    package_manager_argv=package_manager_argv,
                    timeout_seconds=FRONTEND_INSTALL_TIMEOUT_SECONDS,
                )
                results.append(install)
                if not install["passed"]:
                    blocked_reason = "前端依赖安装检查失败，跳过本轮前端单元测试。"
    if blocked_reason:
        unit_result = _missing_tool_result(
            check_id="frontend_unit_tests", name="前端单元测试",
            layer="frontend", language="typescript", evidence=blocked_reason,
            required=False, on_progress=on_progress,
        )
    else:
        unit_result = _run_script_result(
            check_id="frontend_unit_tests", name="前端单元测试",
            layer="frontend", language="typescript", package=frontend,
            script_name=script_name, root=root, log_root=log_root, required=True,
            missing_evidence="发现前端单元测试文件，但 package.json 未声明 test:unit 或 test script。",
            on_progress=on_progress, node_runtime=node_runtime,
            package_manager_argv=package_manager_argv, setup_error=setup_error,
        )
    return [*results, unit_result]


def _frontend_unit_dependencies_ready(root: Path, package: PackageProject, node: FrontendNodeRuntime) -> bool:
    """检查依赖目录、已安装的锁文件及开发依赖是否可用于本轮单测。"""
    runtime_root = root / WORKSPACE_ARTIFACT_DIR / "runtime/launch"
    installed_node = frontend_dependencies_node(runtime_root, package.cwd)
    if installed_node and not node.matches(installed_node):
        return False
    if package.package_manager == "yarn" and (package.cwd / ".pnp.cjs").is_file():
        return True
    modules = package.cwd / "node_modules"
    if package.package_manager == "pnpm":
        installed_lock = modules / ".pnpm" / "lock.yaml"
        project_lock = package.cwd / "pnpm-lock.yaml"
        if installed_lock.is_file() and project_lock.is_file():
            try:
                # 兼容 Windows 生成的 CRLF 锁文件与 Linux 下 pnpm 写入的 LF 副本，避免重复安装。
                installed_text = installed_lock.read_text(encoding="utf-8").replace("\r\n", "\n")
                project_text = project_lock.read_text(encoding="utf-8").replace("\r\n", "\n")
                if installed_text != project_text:
                    return False
            except (OSError, UnicodeError):
                return False
    dev_dependencies = package.package_json.get("devDependencies")
    return modules.is_dir() and (
        not isinstance(dev_dependencies, dict)
        or all((modules / name).is_dir() for name in dev_dependencies)
    )


def _backend_checks(
    root: Path,
    log_root: Path,
    *,
    state: dict[str, Any] | None = None,
    unit_tests_affected: bool = True,
    include_unit_tests: bool = True,
    on_progress: CheckProgressCallback | None = None,
) -> list[dict[str, Any]]:
    """执行后端生产构建和可选的 Maven 单测。"""

    state = state or {}
    maven_root = _find_maven_project_root(root)
    if maven_root is not None:
        maven_argv, backend_env = _maven_command_with_env(maven_root)
        has_unit_tests = (
            _has_corresponding_unit_tests(state or {}, root, "backend")
            if "unit_test_affected_layers" in state
            else _has_backend_unit_tests(maven_root)
        )
        if maven_argv is None:
            results = [
                _missing_tool_result(
                    check_id=check_id,
                    name=name,
                    layer="backend",
                    language="java",
                    evidence="发现 Maven 工程，但未找到可用的 Maven wrapper 或全局 mvn。",
                    required=required,
                    on_progress=on_progress,
                )
                for check_id, name, required in (
                    ("backend_build", "后端构建检查", True),
                    ("backend_static_check", "后端静态检查通过", False),
                )
            ]
            if include_unit_tests:
                results.append(
                    _missing_tool_result(
                        check_id="backend_unit_tests",
                        name="后端单元测试",
                        layer="backend",
                        language="java",
                        evidence=(
                            "本次后端功能没有对应单元测试文件，按策略通过。"
                            if not has_unit_tests
                            else (
                                "本次变更未影响后端业务代码，跳过后端单元测试。"
                                if not unit_tests_affected
                                else "发现后端单元测试文件，但未找到可用的 Maven wrapper 或全局 mvn。"
                            )
                        ),
                        required=has_unit_tests and unit_tests_affected,
                        on_progress=on_progress,
                    )
                )
            return results

        build_result = _run_command_result(
            check_id="backend_build",
            name="后端构建检查",
            layer="backend",
            language="java",
            argv=[*maven_argv, "-B", "-Dmaven.test.skip=true", "clean", "install"],
            cwd=maven_root,
            root=root,
            log_root=log_root,
            required=True,
            on_progress=on_progress,
            command_env=backend_env,
        )
        if not include_unit_tests:
            return [build_result]
        if not has_unit_tests:
            unit_test_result = _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence="本次后端功能没有对应单元测试文件，按策略通过。",
                required=False,
                on_progress=on_progress,
            )
        elif not unit_tests_affected:
            unit_test_result = _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence="本次变更未影响后端业务代码，跳过后端单元测试。",
                required=False,
                on_progress=on_progress,
            )
        elif not build_result["passed"]:
            unit_test_result = _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence="后端构建检查失败，跳过本轮后端单元测试以避免重复失败。",
                required=False,
                on_progress=on_progress,
            )
        else:
            unit_test_result = _run_command_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                argv=[*maven_argv, "-B", "-DfailIfNoTests=true", "test"],
                cwd=maven_root,
                root=root,
                log_root=log_root,
                required=True,
                on_progress=on_progress,
                command_env=backend_env,
            )
        return [build_result, unit_test_result]

    results = [
        _missing_tool_result(
            check_id="backend_build",
            name="后端构建检查",
            layer="backend",
            language=None,
            evidence="未发现 Maven 或 pom.xml 项目配置，跳过后端构建检查。",
            required=False,
            on_progress=on_progress,
        )
    ]
    if include_unit_tests:
        results.append(
            _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence="未发现 Maven 工程，跳过后端单元测试。",
                required=False,
                on_progress=on_progress,
            )
        )
    return results


def _backend_unit_checks(
    root: Path,
    log_root: Path,
    *,
    state: dict[str, Any],
    unit_tests_affected: bool,
    on_progress: CheckProgressCallback | None,
) -> list[dict[str, Any]]:
    """在后端构建阶段完成后执行 Maven 单测，不重复执行生产构建。"""

    maven_root = _find_maven_project_root(root)
    if maven_root is None:
        return [
            _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence="未发现 Maven 工程，跳过后端单元测试。",
                required=False,
                on_progress=on_progress,
            )
        ]
    maven_argv, backend_env = _maven_command_with_env(maven_root)
    has_unit_tests = (
        _has_corresponding_unit_tests(state, root, "backend")
        if "unit_test_affected_layers" in state
        else _has_backend_unit_tests(maven_root)
    )
    if maven_argv is None:
        evidence = (
            "本次后端功能没有对应单元测试文件，按策略通过。"
            if not has_unit_tests
            else (
                "本次变更未影响后端业务代码，跳过后端单元测试。"
                if not unit_tests_affected
                else "发现后端单元测试文件，但未找到可用的 Maven wrapper 或全局 mvn。"
            )
        )
        return [
            _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence=evidence,
                required=has_unit_tests and unit_tests_affected,
                on_progress=on_progress,
            )
        ]
    blocked_reason = _blocked_by_previous_check(
        state,
        check_ids=("backend_build",),
        evidence="后端构建检查未通过，跳过本轮后端单元测试。",
    )
    if not has_unit_tests:
        return [
            _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence="本次后端功能没有对应单元测试文件，按策略通过。",
                required=False,
                on_progress=on_progress,
            )
        ]
    if not unit_tests_affected:
        return [
            _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence="本次变更未影响后端业务代码，跳过后端单元测试。",
                required=False,
                on_progress=on_progress,
            )
        ]
    if blocked_reason:
        return [
            _missing_tool_result(
                check_id="backend_unit_tests",
                name="后端单元测试",
                layer="backend",
                language="java",
                evidence=blocked_reason,
                required=False,
                on_progress=on_progress,
            )
        ]
    return [
        _run_command_result(
            check_id="backend_unit_tests",
            name="后端单元测试",
            layer="backend",
            language="java",
            argv=[*maven_argv, "-B", "-DfailIfNoTests=true", "test"],
            cwd=maven_root,
            root=root,
            log_root=log_root,
            required=True,
            on_progress=on_progress,
            command_env=backend_env,
        )
    ]


def _blocked_by_previous_check(
    state: dict[str, Any],
    *,
    check_ids: tuple[str, ...],
    evidence: str,
) -> str | None:
    """读取前一阶段检查结果，只有明确失败时才阻断对应单元测试。"""

    results_by_id = {
        str(result.get("id") or ""): result
        for result in state.get("test_results", [])
        if isinstance(result, dict)
    }
    if any(
        check_id in results_by_id and not bool(results_by_id[check_id].get("passed"))
        for check_id in check_ids
    ):
        return evidence
    return None



def _run_script_result(
    *,
    check_id: str,
    name: str,
    layer: str,
    language: str | None,
    package: PackageProject,
    script_name: str | None,
    root: Path,
    log_root: Path,
    required: bool,
    missing_evidence: str | None = None,
    on_progress: CheckProgressCallback | None,
    node_runtime: FrontendNodeRuntime | None = None,
    package_manager_argv: list[str] | None = None,
    setup_error: str | None = None,
) -> dict[str, Any]:
    """按当前前端工具链执行项目脚本并保留环境失败证据。"""
    if not script_name or script_name not in _scripts(package):
        return _missing_tool_result(
            check_id=check_id,
            name=name,
            layer=layer,
            language=language,
            evidence=missing_evidence or f"package.json 未声明 {script_name or '目标'} script。",
            required=required,
            on_progress=on_progress,
        )
    try:
        if setup_error:
            raise FrontendNodeError(setup_error)
        node_runtime = node_runtime or resolve_frontend_node(root).configure_npm_registry(workspace=root, cwd=package.cwd)
        package_manager_argv = package_manager_argv or frontend_package_manager_argv(
            node_runtime, package.package_manager, package.package_json.get("packageManager"),
            workspace=root, cwd=package.cwd,
        )
    except FrontendNodeError as exc:
        return _missing_tool_result(
            check_id=check_id,
            name=name,
            layer=layer,
            language=language,
            evidence=str(exc),
            required=required,
            on_progress=on_progress,
        )
    return _run_command_result(
        check_id=check_id,
        name=name,
        layer=layer,
        language=language,
        argv=[*package_manager_argv, "run", script_name],
        cwd=package.cwd,
        root=root,
        log_root=log_root,
        required=required,
        on_progress=on_progress,
        node_runtime=node_runtime,
        package_manager_argv=package_manager_argv,
    )


def _check_node_evidence(check: dict[str, Any]) -> Any:
    """提取安装或构建检查记录的 Node 身份。"""
    execution = check.get("execution")
    return execution.get("nodeRuntime") if isinstance(execution, dict) else None


def _run_command_result(
    *,
    check_id: str,
    name: str,
    layer: str,
    language: str | None,
    argv: list[str],
    cwd: Path,
    root: Path,
    log_root: Path,
    required: bool,
    on_progress: CheckProgressCallback | None,
    node_runtime: FrontendNodeRuntime | None = None,
    package_manager_argv: list[str] | None = None,
    command_env: dict[str, str] | None = None,
    timeout_seconds: int = COMMAND_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """执行实际检查，并为前端命令校验和记录同一 Node。"""
    report_check_progress(
        on_progress,
        status="running",
        check={
            "id": check_id,
            "name": name,
            "required": required,
            "skipped": False,
            "evidence": "正在执行检查。",
        },
    )
    started_at = datetime.now(UTC).isoformat()
    stdout = ""
    stderr = ""
    returncode: int | None = None
    timed_out = False
    error: str | None = None
    try:
        env_options: dict[str, Any] = {}
        if command_env is not None:
            env_options["env"] = command_env
        if node_runtime is not None:
            node_runtime.verify(
                package_manager_argv or argv[0], workspace=root, cwd=cwd,
                before_install=check_id == "frontend_install",
            )
            env_options["env"] = node_runtime.env
            runtime_root = root / WORKSPACE_ARTIFACT_DIR / "runtime/launch"
            if check_id == "frontend_install":
                record_frontend_dependencies(runtime_root, cwd, None)
            else:
                installed_node = frontend_dependencies_node(runtime_root, cwd)
                if installed_node and not node_runtime.matches(installed_node):
                    raise FrontendNodeError(
                        f"现有依赖由 Node {installed_node.get('version')} 安装，与当前选择的 "
                        f"{node_runtime.describe()} 不一致。请重新安装依赖后再验证。"
                    )
        with unit_test_child_trace(check_id, kind="tool") as trace:
            completed = workspace_process_registry.run(
                argv,
                workspace=root,
                cwd=str(cwd),
                text=True,
                capture_output=True,
                timeout=timeout_seconds,
                check=False,
                **env_options,
            )
            trace.status = "failed" if completed.returncode else "completed"
        stdout = subprocess_output_text(completed.stdout)
        stderr = subprocess_output_text(completed.stderr)
        returncode = completed.returncode
        if node_runtime is not None and check_id == "frontend_install" and returncode == 0:
            node_runtime.verify(package_manager_argv or argv[0], workspace=root, cwd=cwd)
            record_frontend_dependencies(runtime_root, cwd, node_runtime)
    except subprocess.TimeoutExpired as exc:
        # TimeoutExpired 即使在 text=True 下也可能携带 bytes，写日志前必须解码。
        stdout = subprocess_output_text(exc.stdout)
        stderr = subprocess_output_text(exc.stderr)
        timed_out = True
    except (OSError, FrontendNodeError) as exc:
        error = str(exc)

    finished_at = datetime.now(UTC).isoformat()
    command_log_root = log_root / check_id
    command_log_root.mkdir(parents=True, exist_ok=True)
    stdout_log = command_log_root / "stdout.log"
    stderr_log = command_log_root / "stderr.log"
    node_heading = f"{node_runtime.describe()}\n" if node_runtime is not None else ""
    stdout_log.write_text(node_heading + stdout, encoding="utf-8")
    stderr_log.write_text(stderr, encoding="utf-8")
    passed = returncode == 0 and not timed_out and error is None
    passed_tests, total_tests = _extract_test_counts(
        check_id,
        stdout,
        stderr,
    )
    evidence = (
        f"命令执行通过：{' '.join(argv)}"
        if passed
        else f"命令执行失败：{' '.join(argv)}"
    )
    if error:
        evidence = f"{evidence}；错误：{error}"
    if node_runtime is not None:
        evidence = f"{node_heading}{evidence}"
    if timed_out:
        evidence = f"{evidence}；超过 {timeout_seconds}s 超时。"
    if returncode not in (0, None):
        evidence = f"{evidence}；退出码：{returncode}。"
    if not passed:
        truncated_stdout = stdout[-COMMAND_OUTPUT_SUMMARY_LIMIT:] if stdout else ""
        truncated_stderr = stderr[-COMMAND_OUTPUT_SUMMARY_LIMIT:] if stderr else ""
        if truncated_stderr.strip():
            evidence = f"{evidence}；stderr 末尾:\n{truncated_stderr}"
        if truncated_stdout.strip():
            evidence = f"{evidence}；stdout 末尾:\n{truncated_stdout}"
        total_evidence = len(evidence)
        if total_evidence > COMMAND_OUTPUT_SUMMARY_LIMIT * 2:
            evidence = evidence[:COMMAND_OUTPUT_SUMMARY_LIMIT * 2] + "\n…(evidence truncated)"

    result = {
        "id": check_id,
        "name": name,
        "layer": layer,
        "language": language,
        "passed": passed,
        "skipped": False,
        "required": required,
        "command": " ".join(argv),
        "evidence": evidence,
        "failure_category": None if passed else _failure_category(check_id),
        "execution": {
            "tool": "subprocess",
            "argv": argv,
            "cwd": _relative(cwd, root),
            "returncode": returncode,
            "timed_out": timed_out,
            "error": error,
            "started_at": started_at,
            "finished_at": finished_at,
            "stdout_log": str(stdout_log),
            "stderr_log": str(stderr_log),
            "stdout_log_virtual": f"/{_relative(stdout_log, root)}",
            "stderr_log_virtual": f"/{_relative(stderr_log, root)}",
            "stdout_tail": stdout[-COMMAND_OUTPUT_SUMMARY_LIMIT:],
            "stderr_tail": stderr[-COMMAND_OUTPUT_SUMMARY_LIMIT:],
        },
    }
    if passed_tests is not None and total_tests is not None:
        result["passed_tests"] = passed_tests
        result["total_tests"] = total_tests
    if node_runtime is not None:
        result["execution"]["nodeRuntime"] = node_runtime.evidence()
    report_check_progress(on_progress, status="passed" if passed else "failed", check=result)
    return result


def _extract_test_counts(
    check_id: str,
    stdout: str,
    stderr: str,
) -> tuple[int | None, int | None]:
    """从常见测试运行器输出提取单元测试通过数和总数。"""

    if not check_id.endswith("_unit_tests"):
        return None, None
    output = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", "\n".join((stdout, stderr)))

    # Jest: Tests: 3 passed, 1 failed, 4 total；无 Tests 行时兼容 Test Suites 摘要。
    jest_line = re.search(r"(?im)^[ \t]*Tests:[ \t]*(?P<details>.+)$", output)
    if jest_line is None:
        jest_line = re.search(r"(?im)^[ \t]*Test Suites:[ \t]*(?P<details>.+)$", output)
    if jest_line:
        counts = _counts_from_summary_line(jest_line.group("details"))
        if counts != (None, None):
            return counts

    # Vitest: Tests  3 passed (3) / Tests  3 passed | 1 failed (4)
    vitest_line = re.search(r"(?im)^\s*Tests\s+(?P<details>.+)$", output)
    if vitest_line:
        details = vitest_line.group("details")
        total_match = re.search(r"\((\d+)\)\s*$", details)
        passed_match = re.search(r"(\d+)\s+passed\b", details)
        if total_match and passed_match:
            return int(passed_match.group(1)), int(total_match.group(1))

    # Maven Surefire: Tests run: 3, Failures: 0, Errors: 0, Skipped: 0
    maven_summary = (
        r"Tests run:[ \t]*(\d+),[ \t]*Failures:[ \t]*(\d+),"
        r"[ \t]*Errors:[ \t]*(\d+),[ \t]*Skipped:[ \t]*(\d+)"
    )
    # Maven 先打印每个类的结果，汇总行已包含这些数字。多模块项目只累加各模块汇总。
    maven_matches = re.findall(maven_summary + r"[ \t]*$", output, re.IGNORECASE | re.MULTILINE)
    if not maven_matches:
        maven_matches = re.findall(maven_summary, output, re.IGNORECASE)
    maven_counts = [
        (int(total), int(failed), int(errors), int(skipped))
        for total, failed, errors, skipped in maven_matches
    ]
    if maven_counts:
        total = sum(item[0] for item in maven_counts)
        passed = max(0, total - sum(item[1] + item[2] + item[3] for item in maven_counts))
        return passed, total

    # pytest: 3 passed, 1 failed, 4 total / 3 passed in 0.12s
    pytest_line = re.search(r"(?im)^\s*(?P<details>\d+\s+passed.+)$", output)
    if pytest_line:
        counts = _counts_from_summary_line(pytest_line.group("details"))
        if counts != (None, None):
            return counts

    return None, None


def _counts_from_summary_line(details: str) -> tuple[int | None, int | None]:
    """解析包含 passed、failed、error、skipped 和 total 的摘要行。"""

    passed_match = re.search(r"(\d+)\s+passed\b", details, re.IGNORECASE)
    total_match = re.search(r"(\d+)\s+total\b", details, re.IGNORECASE)
    if total_match:
        return int(passed_match.group(1)) if passed_match else 0, int(total_match.group(1))
    if not passed_match:
        return None, None
    passed = int(passed_match.group(1))

    other_count = sum(
        int(match.group(1))
        for match in re.finditer(
            r"(\d+)\s+(?:failed|failure|failures|error|errors|skipped)\b",
            details,
            re.IGNORECASE,
        )
    )
    if other_count:
        return passed, passed + other_count
    if re.search(r"\bpassed\s+in\b", details, re.IGNORECASE):
        return passed, passed
    return None, None


def _missing_tool_result(
    *,
    check_id: str,
    name: str,
    layer: str,
    language: str | None,
    evidence: str,
    required: bool,
    on_progress: CheckProgressCallback | None,
) -> dict[str, Any]:
    passed = not required
    result = {
        "id": check_id,
        "name": name,
        "layer": layer,
        "language": language,
        "passed": passed,
        "skipped": True,
        "required": required,
        "command": None,
        "evidence": evidence,
        "failure_category": None if passed else "missing_test_tool",
        "execution": {
            "tool": "none",
            "argv": [],
            "cwd": ".",
            "returncode": None,
            "timed_out": False,
            "stdout_log": None,
            "stderr_log": None,
        },
    }
    report_check_progress(
        on_progress,
        status="skipped" if passed else "failed",
        check=result,
    )
    return result


def _has_blocking_failure(results: list[dict[str, Any]]) -> bool:
    """判断当前顺序检查是否已出现阻塞失败，供后续步骤立即短路。"""

    return any(
        not bool(result.get("passed")) and bool(result.get("blocking", True))
        for result in results
        if isinstance(result, dict)
    )


def _backend_checks_skipped_after_frontend_failure(
    *,
    phase: IntegrationCheckPhase,
    on_progress: CheckProgressCallback | None,
) -> list[dict[str, Any]]:
    """前端阻塞失败后生成后端未执行证据，不再启动 Maven 或后端单测。"""

    checks: list[tuple[str, str, bool]] = []
    if phase in {"all", "build"}:
        checks.append(("backend_build", "后端构建检查", True))
    if phase in {"all", "unit"}:
        checks.append(("backend_unit_tests", "后端单元测试", False))
    return [
        _skipped_after_blocking_failure_result(
            check_id=check_id,
            name=name,
            layer="backend",
            language="java",
            evidence="前端检查已发生阻塞失败，本步骤未执行并直接进入修复任务。",
            required=required,
            on_progress=on_progress,
        )
        for check_id, name, required in checks
    ]


def _backend_checks_skipped_for_frontend_only(
    *,
    phase: IntegrationCheckPhase,
    include_backend_startup: bool,
    on_progress: CheckProgressCallback | None,
) -> list[dict[str, Any]]:
    """纯前端应用跳过全部后端检查，不启动 Maven/Java。"""

    checks: list[tuple[str, str, bool]] = []
    if phase in {"all", "build"}:
        checks.append(("backend_build", "后端构建检查", False))
        checks.append(("backend_static_check", "后端静态检查通过", False))
    if phase in {"all", "unit"}:
        checks.append(("backend_unit_tests", "后端单元测试", False))
    results = [
        _skipped_after_blocking_failure_result(
            check_id=check_id,
            name=name,
            layer="backend",
            language="java",
            evidence="应用无后端业务实体与 API 契约，跳过后端检查。",
            required=required,
            on_progress=on_progress,
        )
        for check_id, name, required in checks
    ]
    if include_backend_startup and phase in {"all", "build"}:
        results.append(_skipped_after_blocking_failure_result(
            check_id="backend_startup", name="后端启动检查", layer="backend",
            language="java",
            evidence="应用无后端业务实体与 API 契约，跳过后端启动检查。",
            required=False, on_progress=on_progress,
        ))
    return results


def _skipped_after_blocking_failure_result(
    *,
    check_id: str,
    name: str,
    layer: str,
    language: str | None,
    evidence: str,
    required: bool,
    on_progress: CheckProgressCallback | None,
) -> dict[str, Any]:
    """构造因前置阻塞失败而未执行的检查结果，且不新增第二个门禁失败。"""

    result = {
        "id": check_id,
        "name": name,
        "layer": layer,
        "language": language,
        "passed": True,
        "skipped": True,
        "required": required,
        "command": None,
        "evidence": evidence,
        "failure_category": None,
        "execution": {
            "tool": "none",
            "argv": [],
            "cwd": ".",
            "returncode": None,
            "timed_out": False,
            "stdout_log": None,
            "stderr_log": None,
        },
    }
    report_check_progress(on_progress, status="skipped", check=result)
    return result


def _find_frontend_package(root: Path) -> PackageProject | None:
    # 直接平铺到根目录：frontend/package.json
    candidate_paths: list[Path] = [
        root / "frontend" / "package.json",
        root / "Frontend" / "package.json",
        root / "app" / "frontend" / "package.json",
        root / "package.json",
    ]
    for path in candidate_paths:
        package = _read_package_project(path)
        if package is not None:
            return package
    return None


def _read_package_project(path: Path) -> PackageProject | None:
    if not path.is_file():
        return None
    try:
        package_json = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(package_json, dict):
        return None
    return PackageProject(
        cwd=path.parent,
        package_json=package_json,
        package_json_path=path,
        package_manager=frontend_package_manager(path.parent, package_json),
    )


def _find_maven_project_root(root: Path) -> Path | None:
    """按稳定顺序识别根目录及大小写不同的后端 Maven 工程。"""

    for candidate in (root, root / "backend", root / "Backend"):
        if (candidate / "pom.xml").is_file():
            return candidate
    return None


def _maven_command(cwd: Path) -> list[str] | None:
    """优先选择当前平台可用的 Maven wrapper，再回退到 MAVEN_HOME、PATH 与常见安装目录。"""

    from app.services.backend_java_runtime import resolve_maven_command

    command, _ = resolve_maven_command(cwd, which_fn=shutil.which)
    return [command] if command else None


def _maven_command_with_env(cwd: Path) -> tuple[list[str] | None, dict[str, str] | None]:
    """解析 Maven 命令并补齐 JAVA_HOME、PATH 及 Linux 下的 UTF-8 日志参数。"""

    from app.services.backend_java_runtime import resolve_java_command, resolve_maven_command

    # 通过 _maven_command 保留既有调用方与测试桩的扩展点。
    command_argv = _maven_command(cwd)
    if not command_argv:
        return None, None
    _resolved_command, maven_env = resolve_maven_command(cwd, which_fn=shutil.which)
    _java, merged_env = resolve_java_command(maven_env, which_fn=shutil.which)
    # 仅在 Linux 或解析出额外 JAVA_HOME/PATH 时显式透传 env，避免在桌面图标启动丢失 locale 时乱码，
    # 同时保持非 Linux 下既有测试桩行为兼容。
    env_changed = (
        sys.platform == "linux"
        or merged_env.get("PATH") != os.environ.get("PATH")
        or merged_env.get("JAVA_HOME") != os.environ.get("JAVA_HOME")
    )
    return command_argv, (_maven_log_environment(merged_env) if env_changed else None)


def _scripts(package: PackageProject) -> dict[str, Any]:
    """读取 package.json 中合法的 scripts 映射。"""

    scripts = package.package_json.get("scripts")
    return scripts if isinstance(scripts, dict) else {}


def _first_script(scripts: dict[str, Any], names: tuple[str, ...]) -> str | None:
    """按优先级返回首个已声明脚本名称。"""

    for name in names:
        if name in scripts:
            return name
    return None


def _has_frontend_unit_tests(frontend_root: Path) -> bool:
    """检测约定 tests 根目录内平铺的 TypeScript 单元测试文件。"""

    tests_root = frontend_root / "tests"
    if not tests_root.is_dir():
        return False
    return any(tests_root.glob("*.test.ts")) or any(tests_root.glob("*.test.tsx"))


def _has_corresponding_unit_tests(
    state: dict[str, Any],
    workspace_root_path: Path,
    layer: str,
) -> bool:
    """优先依据本轮生成映射判断测试目标，避免执行无关的旧测试。"""

    generation = state.get("unit_test_generation")
    if not isinstance(generation, dict):
        if layer == "frontend":
            for project_name in ("frontend", "Frontend", ""):
                if _has_frontend_unit_tests(workspace_root_path / project_name):
                    return True
            return False
        return _has_backend_unit_tests(workspace_root_path / "backend") or _has_backend_unit_tests(
            workspace_root_path / "Backend"
        ) or _has_backend_unit_tests(workspace_root_path)
    test_files = generation.get("test_files")
    if not isinstance(test_files, list):
        return False
    prefix = "frontend/tests/" if layer == "frontend" else "backend/src/test/java/"
    for value in test_files:
        path = str(value or "").replace("\\", "/").lstrip("/")
        normalized = path.casefold()
        valid_suffix = (
            normalized.endswith((".test.ts", ".test.tsx"))
            if layer == "frontend"
            else normalized.endswith("test.java")
        )
        if (
            normalized.startswith(prefix)
            and valid_suffix
            and (workspace_root_path / path).is_file()
        ):
            return True
    return False


def _has_backend_unit_tests(maven_root: Path) -> bool:
    """检测 Maven 标准测试源码目录内可由 Surefire 发现的测试类。"""

    tests_root = maven_root / "src" / "test" / "java"
    return tests_root.is_dir() and any(tests_root.rglob("*Test.java"))


def _failure_category(check_id: str) -> str:
    if check_id.endswith("_install"):
        return "dependency_install_failed"
    if "lint" in check_id:
        return "lint_failure"
    if "build" in check_id:
        return "compile_error"
    if "integration" in check_id:
        return "integration_test_failure"
    return "test_failure"


def _relative(path: Path, root: Path) -> str:
    """返回稳定的 POSIX 风格工作区相对路径，供跨平台事件和虚拟路径使用。"""

    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)

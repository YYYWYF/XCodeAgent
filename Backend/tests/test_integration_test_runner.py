from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import patch
from tests.frontend_node_fixture import stub_frontend_node
from app.services.frontend_node_runtime import FrontendNodeRuntime, record_frontend_dependencies

from app.services.integration_test_runner import run_integration_checks
from app.services.test_validation import create_revision_requests, evaluate_quality_gate


class IntegrationTestRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        """用固定 Node 验证命令次序和检查结果投影。"""
        self.node_runtime = stub_frontend_node(self, "app.services.integration_test_runner")

    def test_build_and_unit_commands_use_registry_before_version_probe(self) -> None:
        """构建用 Corepack 启动声明的 pnpm 11，单测复用 pnpm 8，源在探测前生效。"""
        registry = "https://registry.example.invalid/artifactory/api/npm/company"
        runtime = replace(self.node_runtime, env={
            **self.node_runtime.env, "DEVAGENTSTUDIO_NPM_REGISTRY": registry,
        })
        cases: tuple[tuple[Literal["build", "unit"], str, list[str], str], ...] = (
            ("build", "11.9.0", ["corepack", "pnpm@11.9.0"], "build"),
            ("unit", "8.12.0", ["pnpm"], "test:unit"),
        )
        for phase, version, launcher, script in cases:
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as workspace:
                frontend = Path(workspace) / "frontend"
                tests = frontend / "tests"
                tests.mkdir(parents=True)
                (tests / "orders.test.ts").touch()
                (frontend / "package.json").write_text(
                    f'{{"packageManager":"pnpm@{version}","scripts":{{"{script}":"runner"}}}}', encoding="utf-8",
                )
                with (
                    patch("app.services.integration_test_runner.resolve_frontend_node", return_value=runtime),
                    patch.object(FrontendNodeRuntime, "command", side_effect=["npm", "pnpm", "corepack"]),
                    patch("app.services.integration_test_runner.workspace_process_registry.run",
                          return_value=SimpleNamespace(returncode=0, stdout="8.12.0\n", stderr="")) as run,
                ):
                    run_integration_checks({"workspace": workspace}, phase=phase, affected_layers={"frontend"})

                install_args = ["--prod=false"] if phase == "unit" else []
                self.assertEqual([call.args[0] for call in run.call_args_list], [
                    ["npm", "config", "set", f"registry={registry}", "--location=user"],
                    ["pnpm", "--version"], [*launcher, "install", *install_args], [*launcher, "run", script],
                ])
                for call in run.call_args_list[1:]:
                    for key in ("npm_config_registry", "pnpm_config_registry", "COREPACK_NPM_REGISTRY"):
                        self.assertEqual(call.kwargs["env"][key], registry)

    def test_direct_frontend_scope_skips_install_and_backend_checks(self) -> None:
        """快速前端修复只验证前端层，不重复安装依赖或执行后端命令。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            frontend = root / "frontend"
            backend = root / "backend"
            frontend.mkdir()
            backend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text(
                "lockfileVersion: '9.0'",
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            calls: list[list[str]] = []

            def fake_run(argv, **_kwargs):
                """记录实际执行命令并统一返回成功。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks(
                    {
                        "workspace": workspace,
                        "unit_test_affected_layers": ["frontend"],
                    },
                    affected_layers={"frontend"},
                    install_frontend_dependencies=False,
                )

        self.assertNotIn(["pnpm", "install"], calls)
        self.assertIn(["pnpm", "run", "build"], calls)
        self.assertFalse(any("mvn" in str(part) for call in calls for part in call))
        self.assertTrue(
            all(item["layer"] == "frontend" for item in result["test_results"])
        )

    def test_frontend_only_scope_skips_backend_environment_and_startup(self) -> None:
        """即使计划包含数据库接口且模板有 Maven 工程，也只执行前端检查。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            backend = root / "backend"
            backend.mkdir()
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            config = root / ".devagentstudio"
            config.mkdir()
            (config / "application.json").write_text(
                '{"datasource":{"type":"database"}}', encoding="utf-8",
            )
            with (
                patch("app.services.integration_test_runner._frontend_checks", return_value=[]),
                patch(
                    "app.services.integration_test_runner._backend_checks",
                    side_effect=AssertionError("仅前端模式不得执行后端构建"),
                ),
                patch(
                    "app.services.integration_test_runner.run_backend_startup_check",
                    side_effect=AssertionError("仅前端模式不得检测后端启动"),
                ),
            ):
                result = run_integration_checks(
                    {
                        "workspace": workspace,
                        "technical_plan": {
                            "entities": [{"id": "Order"}],
                            "api_contracts": [{"id": "orders-api"}],
                        },
                        "build_execution_scope": {
                            "type": "page", "targetId": "orders", "frontendOnly": True,
                        },
                    },
                    phase="build",
                    include_backend_startup=True,
                )

        backend_results = [
            item for item in result["test_results"] if item["layer"] == "backend"
        ]
        self.assertEqual(
            {item["id"] for item in backend_results},
            {"backend_build", "backend_static_check", "backend_startup"},
        )
        self.assertTrue(all(item["passed"] and item["skipped"] for item in backend_results))
        self.assertTrue(all(not item["required"] for item in backend_results))
        self.assertTrue(all("仅开发前端" in item["evidence"] for item in backend_results))

    def test_build_reuses_supplied_frontend_install_result(self) -> None:
        """审查安装证据匹配当前 Node 时才跳过 pnpm install。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text(
                "lockfileVersion: '9.0'",
                encoding="utf-8",
            )
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录构建命令并统一返回成功。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            install_result = {
                "id": "frontend_install",
                "name": "前端依赖安装检查",
                "layer": "frontend",
                "passed": True,
                "required": True,
                "evidence": "修复 Agent 已执行安装。",
                "execution": {"nodeRuntime": self.node_runtime.evidence()},
            }
            root = Path(workspace).resolve()
            record_frontend_dependencies(root / ".devagentstudio/runtime/launch", frontend.resolve(), self.node_runtime)
            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks(
                    {"workspace": workspace},
                    phase="build",
                    frontend_install_result=install_result,
                )

                self.assertEqual(calls, [["pnpm", "run", "build"]])
                self.assertIs(result["test_results"][0]["passed"], True)
                calls.clear()
                install_result["execution"]["nodeRuntime"]["version"] = "v20.19.0"
                run_integration_checks(
                    {"workspace": workspace},
                    phase="build",
                    frontend_install_result=install_result,
                )
                self.assertEqual(calls, [["pnpm", "install"], ["pnpm", "run", "build"]])
                record_frontend_dependencies(
                    root / ".devagentstudio/runtime/launch",
                    frontend.resolve(),
                    replace(self.node_runtime, version="v20.19.0"),
                )
                calls.clear()
                result = run_integration_checks(
                    {"workspace": workspace},
                    affected_layers={"frontend"},
                    phase="build",
                    install_frontend_dependencies=False,
                )
                self.assertEqual(calls, [])
                self.assertIn("请重新安装依赖", result["test_results"][1]["evidence"])

    def test_frontend_build_failure_skips_backend_build_immediately(self) -> None:
        """前端构建阻塞失败后不得再启动 Maven，后端步骤只记录未执行。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            frontend = root / "frontend"
            backend = root / "backend"
            frontend.mkdir()
            backend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text(
                "lockfileVersion: '9.0'",
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """只让前端 build 失败，并记录是否错误启动了 Maven。"""

                calls.append(argv)
                failed = argv[-2:] == ["run", "build"]
                return SimpleNamespace(
                    returncode=1 if failed else 0,
                    stdout="TypeScript compilation failed" if failed else "ok",
                    stderr="",
                )

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks(
                    {"workspace": workspace},
                    phase="build",
                )

        frontend_build = next(
            item for item in result["test_results"] if item["id"] == "frontend_build"
        )
        backend_build = next(
            item for item in result["test_results"] if item["id"] == "backend_build"
        )
        self.assertFalse(frontend_build["passed"])
        self.assertTrue(backend_build["passed"])
        self.assertTrue(backend_build["skipped"])
        self.assertIn("未执行", backend_build["evidence"])
        self.assertFalse(any("clean" in argv and "install" in argv for argv in calls))

    def test_backend_checks_run_when_backend_project_exists(self) -> None:
        """应用级不再有数据源类型；存在后端 Maven 工程时执行前后端质量门。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            frontend = root / "frontend"
            backend = root / "backend"
            frontend.mkdir()
            backend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text(
                "lockfileVersion: '9.0'",
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录实际执行命令并统一返回成功。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks({"workspace": workspace})

        check_ids = [item["id"] for item in result["test_results"]]
        self.assertIn("frontend_build", check_ids)
        self.assertTrue(any(check_id.startswith("backend_") for check_id in check_ids))
        self.assertTrue(any("clean" in argv and "install" in argv for argv in calls))
        report = evaluate_quality_gate(
            test_results=result["test_results"],
        )
        self.assertTrue(
            any(
                check_id.startswith("backend_")
                for check_id in report["quality_gate"]["required_checks"]
            )
        )

    def test_runs_real_project_scripts_and_returns_structured_results(self) -> None:
        """验证真实项目脚本会生成结构化结果，且完全跳过 E2E 命令。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "Frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build","lint":"eslint .","typecheck":"tsc --noEmit","test":"vitest run","test:e2e":"playwright test"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'", encoding="utf-8")

            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录待执行命令并返回成功结果。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks({"workspace": workspace})

        ids = [item["id"] for item in result["test_results"]]
        self.assertIn("frontend_install", ids)
        self.assertIn("frontend_build", ids)
        self.assertIn("frontend_unit_tests", ids)
        self.assertNotIn("e2e_tests", ids)
        self.assertIn(["pnpm", "install"], calls)
        self.assertIn(["pnpm", "run", "build"], calls)
        self.assertNotIn(["pnpm", "run", "tsc"], calls)
        self.assertNotIn(["pnpm", "run", "test"], calls)
        self.assertNotIn(["pnpm", "run", "test:e2e"], calls)
        self.assertNotIn(["npx", "playwright", "test"], calls)
        frontend_unit_tests = next(
            item for item in result["test_results"] if item["id"] == "frontend_unit_tests"
        )
        self.assertTrue(frontend_unit_tests["passed"])
        self.assertTrue(frontend_unit_tests["skipped"])
        self.assertTrue(all(item["passed"] for item in result["test_results"]))
        self.assertTrue(all("execution" in item for item in result["test_results"]))
        report = evaluate_quality_gate(
            test_results=result["test_results"],
        )
        self.assertNotIn("e2e_tests", report["quality_gate"]["required_checks"])

    def test_frontend_unit_tests_run_after_build_when_flat_test_exists(self) -> None:
        """验证约定测试文件存在时优先执行 test:unit，且位于构建检查之后。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            tests = frontend / "tests"
            tests.mkdir(parents=True)
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build","test":"jest","test:unit":"jest --runInBand"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text(
                "lockfileVersion: '9.0'",
                encoding="utf-8",
            )
            (tests / "page-orders.test.tsx").write_text(
                "test('renders', () => expect(true).toBe(true));",
                encoding="utf-8",
            )
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录前端命令并统一模拟成功。"""

                calls.append(argv)
                return SimpleNamespace(
                    returncode=0,
                    stdout="Test Suites: 1 passed, 1 total\nTests: 3 passed, 3 total",
                    stderr="",
                )

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks({"workspace": workspace})

        unit_tests = next(
            item for item in result["test_results"] if item["id"] == "frontend_unit_tests"
        )
        self.assertTrue(unit_tests["passed"])
        self.assertFalse(unit_tests["skipped"])
        self.assertEqual(unit_tests["passed_tests"], 3)
        self.assertEqual(unit_tests["total_tests"], 3)
        self.assertEqual(
            calls,
            [
                ["pnpm", "install"],
                ["pnpm", "run", "build"],
                ["pnpm", "run", "test:unit"],
            ],
        )

    def test_build_and_unit_phases_do_not_repeat_frontend_build(self) -> None:
        """构建阶段完成后进入单测阶段时不得重复安装或构建。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            tests = frontend / "tests"
            tests.mkdir(parents=True)
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build","test:unit":"jest --runInBand"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text(
                "lockfileVersion: '9.0'",
                encoding="utf-8",
            )
            application_dir = Path(workspace) / ".devagentstudio"
            application_dir.mkdir()
            (application_dir / "application.json").write_text(
                '{"datasource":{"type":"static"}}',
                encoding="utf-8",
            )
            test_path = "frontend/tests/page-orders.test.tsx"
            (tests / "page-orders.test.tsx").write_text(
                "test('renders', () => expect(true).toBe(true));",
                encoding="utf-8",
            )
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录两个阶段的前端命令并统一模拟成功。"""

                calls.append(argv)
                if argv == ["pnpm", "install"]:
                    (frontend / "node_modules").mkdir()
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                build_result = run_integration_checks(
                    {
                        "workspace": workspace,
                        "unit_test_affected_layers": ["frontend"],
                    },
                    phase="build",
                )
                unit_result = run_integration_checks(
                    {
                        "workspace": workspace,
                        "unit_test_affected_layers": ["frontend"],
                        "unit_test_generation": {"test_files": [test_path]},
                        "test_results": build_result["test_results"],
                    },
                    phase="unit",
                )

        self.assertEqual(
            [item["id"] for item in build_result["test_results"]],
            ["frontend_install", "frontend_build"],
        )
        self.assertEqual(
            [item["id"] for item in unit_result["test_results"]],
            ["frontend_unit_tests"],
        )
        self.assertEqual(
            calls,
            [
                ["pnpm", "install"],
                ["pnpm", "run", "build"],
                ["pnpm", "run", "test:unit"],
            ],
        )

    def test_unit_phase_installs_missing_development_dependencies(self) -> None:
        """仅生产安装时补装开发依赖，安装失败时保留真实错误且不运行 Jest。"""

        for install_code in (0, 1):
            with self.subTest(install_code=install_code), tempfile.TemporaryDirectory() as workspace:
                frontend = Path(workspace) / "frontend"
                (frontend / "node_modules").mkdir(parents=True)
                (frontend / "tests").mkdir()
                (frontend / "tests" / "orders.test.ts").touch()
                (frontend / "pnpm-lock.yaml").touch()
                (frontend / "package.json").write_text(
                    '{"scripts":{"test":"jest"},"devDependencies":{"jest":"^27.0.0"}}', encoding="utf-8",
                )
                calls: list[list[str]] = []

                def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
                    """分别模拟依赖安装和 Jest 并记录实际命令。"""
                    calls.append(argv)
                    if argv[1] == "install":
                        return SimpleNamespace(returncode=install_code, stdout="", stderr="registry error")
                    return SimpleNamespace(returncode=0, stdout="Tests: 1 passed, 1 total", stderr="")

                with (
                    patch("app.services.integration_test_runner.shutil.which", return_value="pnpm"),
                    patch("app.services.integration_test_runner.workspace_process_registry.run", side_effect=fake_run),
                ):
                    result = run_integration_checks(
                        {"workspace": workspace},
                        phase="unit",
                        affected_layers={"frontend"},
                    )

                install, unit = result["test_results"]
                self.assertEqual([install["id"], unit["id"]], ["frontend_install", "frontend_unit_tests"])
                self.assertEqual(calls[0], ["pnpm", "install", "--prod=false", "--frozen-lockfile"])
                self.assertEqual(install["passed"], install_code == 0)
                if install_code == 0:
                    self.assertEqual(calls[1:], [["pnpm", "run", "test"]])
                    self.assertEqual(unit["passed_tests"], 1)
                else:
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(install["failure_category"], "dependency_install_failed")
                    self.assertIn("registry error", install["evidence"])
                    self.assertTrue(unit["skipped"])

    def test_affected_layers_skip_existing_frontend_unit_tests(self) -> None:
        """验证受影响层未包含 frontend 时不执行已有的前端测试。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            tests = frontend / "tests"
            tests.mkdir(parents=True)
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build","test":"jest"}}',
                encoding="utf-8",
            )
            (tests / "page-orders.test.tsx").write_text(
                "test('renders', () => expect(true).toBe(true));",
                encoding="utf-8",
            )
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录非测试前端命令并统一模拟成功。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks(
                    {
                        "workspace": workspace,
                        "unit_test_affected_layers": ["backend"],
                    }
                )

        unit_tests = next(
            item for item in result["test_results"] if item["id"] == "frontend_unit_tests"
        )
        self.assertNotIn(["pnpm", "run", "test"], calls)
        self.assertTrue(unit_tests["passed"])
        self.assertTrue(unit_tests["skipped"])
        self.assertIn("未影响前端", unit_tests["evidence"])

    def test_missing_package_manager_returns_structured_failures(self) -> None:
        """验证缺少包管理器时返回结构化检查失败而不是把 None 传给 subprocess。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build"}}',
                encoding="utf-8",
            )
            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    return_value=None,
                ),
                patch("app.services.integration_test_runner.workspace_process_registry.run") as run,
            ):
                result = run_integration_checks({"workspace": workspace})

        install = next(item for item in result["test_results"] if item["id"] == "frontend_install")
        build = next(item for item in result["test_results"] if item["id"] == "frontend_build")
        self.assertFalse(install["passed"])
        self.assertFalse(build["passed"])
        self.assertIn("未找到包管理器命令", install["evidence"])
        run.assert_not_called()

    def test_python_project_markers_do_not_trigger_backend_commands(self) -> None:
        """验证 Python 配置文件不会触发解释器探测或 pytest 命令。"""

        for marker, content in (
            ("pyproject.toml", "[tool.pytest.ini_options]\n"),
            ("pytest.ini", "[pytest]\n"),
            ("setup.cfg", "[tool:pytest]\n"),
        ):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as workspace:
                (Path(workspace) / marker).write_text(content, encoding="utf-8")
                with patch("app.services.integration_test_runner.workspace_process_registry.run") as run:
                    result = run_integration_checks({"workspace": workspace})

                backend_build = next(
                    item
                    for item in result["test_results"]
                    if item["id"] == "backend_build"
                )
                self.assertTrue(backend_build["skipped"])
                self.assertIsNone(backend_build["command"])
                self.assertIsNone(backend_build["language"])
                run.assert_not_called()

    def test_maven_wrapper_matches_host_platform(self) -> None:
        """验证 Maven 工程优先使用当前系统可执行的 wrapper。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            backend = root / "Backend"
            application_dir = root / ".devagentstudio"
            backend.mkdir()
            application_dir.mkdir()
            (application_dir / "application.json").write_text(
                '{"datasource":{"type":"database"}}',
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            (backend / "mvnw").write_text("#!/bin/sh\n", encoding="utf-8")
            (backend / "mvnw.cmd").write_text("@echo off\r\n", encoding="utf-8")
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录 Maven 命令并返回成功结果。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with patch(
                "app.services.integration_test_runner.workspace_process_registry.run",
                side_effect=fake_run,
            ):
                run_integration_checks({"workspace": workspace})

        wrapper_name = "mvnw.cmd" if os.name == "nt" else "mvnw"
        self.assertTrue(calls)
        self.assertTrue(all(Path(argv[0]).name == wrapper_name for argv in calls))

    def test_maven_zero_tests_passes_and_skips_test_command(self) -> None:
        """验证 Maven 工程没有测试类时只构建，并以 passed/skipped 放行单元测试。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            backend = root / "backend"
            application_dir = root / ".devagentstudio"
            backend.mkdir()
            application_dir.mkdir()
            (application_dir / "application.json").write_text(
                '{"datasource":{"type":"database"}}',
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录 Maven 命令并统一模拟成功。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks({"workspace": workspace})

        unit_tests = next(
            item for item in result["test_results"] if item["id"] == "backend_unit_tests"
        )
        self.assertEqual(
            calls,
            [["mvn", "-B", "-Dmaven.test.skip=true", "clean", "install"]],
        )
        self.assertTrue(unit_tests["passed"])
        self.assertTrue(unit_tests["skipped"])
        self.assertIsNone(unit_tests["command"])

    def test_maven_build_and_unit_tests_are_separate_and_ordered(self) -> None:
        """验证 Maven 先跳过测试完成构建，再独立执行非空单元测试。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            backend = root / "Backend"
            tests = backend / "src" / "test" / "java" / "example"
            application_dir = root / ".devagentstudio"
            tests.mkdir(parents=True)
            application_dir.mkdir()
            (application_dir / "application.json").write_text(
                '{"datasource":{"type":"database"}}',
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            (tests / "OrderServiceTest.java").write_text(
                "class OrderServiceTest {}",
                encoding="utf-8",
            )
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录 Maven 两阶段命令并统一模拟成功。"""

                calls.append(argv)
                stdout = (
                    "[INFO] Tests run: 2, Failures: 0, Errors: 0, Skipped: 0, Time elapsed: 0.1 s\n"
                    "[INFO] Tests run: 1, Failures: 0, Errors: 0, Skipped: 0, Time elapsed: 0.1 s\n"
                    "[INFO] Results:\n"
                    "[INFO] Tests run: 3, Failures: 0, Errors: 0, Skipped: 0\n"
                )
                return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks({"workspace": workspace})

        unit_tests = next(
            item for item in result["test_results"] if item["id"] == "backend_unit_tests"
        )
        self.assertEqual(
            calls,
            [
                ["mvn", "-B", "-Dmaven.test.skip=true", "clean", "install"],
                ["mvn", "-B", "-DfailIfNoTests=true", "test"],
            ],
        )
        self.assertTrue(unit_tests["passed"])
        self.assertFalse(unit_tests["skipped"])
        self.assertEqual(unit_tests["passed_tests"], 3)
        self.assertEqual(unit_tests["total_tests"], 3)

    def test_affected_layers_skip_existing_backend_unit_tests(self) -> None:
        """验证受影响层未包含 backend 时仍构建后端但不执行已有测试。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            backend = root / "backend"
            tests = backend / "src" / "test" / "java" / "example"
            application_dir = root / ".devagentstudio"
            tests.mkdir(parents=True)
            application_dir.mkdir()
            (application_dir / "application.json").write_text(
                '{"datasource":{"type":"database"}}',
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            (tests / "OrderServiceTest.java").write_text(
                "class OrderServiceTest {}",
                encoding="utf-8",
            )
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录后端构建命令并统一模拟成功。"""

                calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks(
                    {
                        "workspace": workspace,
                        "unit_test_affected_layers": ["frontend"],
                    }
                )

        unit_tests = next(
            item for item in result["test_results"] if item["id"] == "backend_unit_tests"
        )
        self.assertEqual(
            calls,
            [["mvn", "-B", "-Dmaven.test.skip=true", "clean", "install"]],
        )
        self.assertTrue(unit_tests["passed"])
        self.assertTrue(unit_tests["skipped"])
        self.assertIn("未影响后端", unit_tests["evidence"])

    def test_maven_build_failure_blocks_unit_test_command(self) -> None:
        """验证生产构建失败时不重复执行 Maven 单元测试命令。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            backend = root / "backend"
            tests = backend / "src" / "test" / "java" / "example"
            application_dir = root / ".devagentstudio"
            tests.mkdir(parents=True)
            application_dir.mkdir()
            (application_dir / "application.json").write_text(
                '{"datasource":{"type":"database"}}',
                encoding="utf-8",
            )
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            (tests / "OrderServiceTest.java").write_text(
                "class OrderServiceTest {}",
                encoding="utf-8",
            )
            calls: list[list[str]] = []

            def fake_run(argv, **kwargs):
                """记录构建失败前实际执行的 Maven 命令。"""

                calls.append(argv)
                return SimpleNamespace(returncode=1, stdout="", stderr="compile failed")

            with (
                patch(
                    "app.services.integration_test_runner.shutil.which",
                    side_effect=lambda name, **_kwargs: name,
                ),
                patch(
                    "app.services.integration_test_runner.workspace_process_registry.run",
                    side_effect=fake_run,
                ),
            ):
                result = run_integration_checks({"workspace": workspace})

        unit_tests = next(
            item for item in result["test_results"] if item["id"] == "backend_unit_tests"
        )
        self.assertEqual(
            calls,
            [["mvn", "-B", "-Dmaven.test.skip=true", "clean", "install"]],
        )
        self.assertTrue(unit_tests["passed"])
        self.assertTrue(unit_tests["skipped"])
        self.assertIn("构建检查失败", unit_tests["evidence"])

    def test_timeout_bytes_are_decoded_and_recorded_as_failed_check(self) -> None:
        """验证超时命令的字节输出会被解码并记录为失败检查。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build"}}',
                encoding="utf-8",
            )
            timeout = subprocess.TimeoutExpired(
                cmd=["npm", "install"],
                timeout=180,
                output="安装中".encode(),
                stderr=b"network timeout",
            )

            with patch(
                "app.services.integration_test_runner.workspace_process_registry.run",
                side_effect=timeout,
            ):
                result = run_integration_checks({"workspace": workspace})

            install = next(
                item
                for item in result["test_results"]
                if item["id"] == "frontend_install"
            )
            stdout_log = Path(install["execution"]["stdout_log"])
            stderr_log = Path(install["execution"]["stderr_log"])
            self.assertFalse(install["passed"])
            self.assertTrue(install["execution"]["timed_out"])
            self.assertEqual(stdout_log.read_text(encoding="utf-8"), f"{self.node_runtime.describe()}\n安装中")
            self.assertEqual(
                stderr_log.read_text(encoding="utf-8"),
                "network timeout",
            )
            self.assertTrue(install["execution"]["stdout_log_virtual"].startswith("/.devagentstudio/"))
            self.assertTrue(install["execution"]["stderr_log_virtual"].startswith("/.devagentstudio/"))
            self.assertEqual(install["execution"]["stdout_tail"], "安装中")
            self.assertEqual(install["execution"]["stderr_tail"], "network timeout")

    def test_reports_running_and_terminal_progress_for_each_check(self) -> None:
        """验证实时进度先进入运行中，再以通过、跳过或失败状态收敛。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "Frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"build":"vite build"}}',
                encoding="utf-8",
            )
            progress: list[dict] = []

            def fake_run(argv, **kwargs):
                """模拟成功命令，避免测试依赖本机工具链。"""

                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with patch(
                "app.services.integration_test_runner.workspace_process_registry.run",
                side_effect=fake_run,
            ):
                run_integration_checks(
                    {"workspace": workspace},
                    on_progress=progress.append,
                )

        frontend_install_states = [
            event["status"]
            for event in progress
            if event["check"]["id"] == "frontend_install"
        ]
        backend_build_states = [
            event["status"]
            for event in progress
            if event["check"]["id"] == "backend_build"
        ]
        self.assertEqual(frontend_install_states, ["running", "passed"])
        self.assertEqual(backend_build_states, ["skipped"])

    def test_javascript_tests_directory_does_not_trigger_pytest(self) -> None:
        """验证仅包含 JavaScript 测试的 tests 目录不会被误判为 pytest 项目。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend_tests = Path(workspace) / "tests" / "backend"
            backend_tests.mkdir(parents=True)
            (backend_tests / "api.test.js").write_text(
                "console.log('node test');",
                encoding="utf-8",
            )

            with patch("app.services.integration_test_runner.workspace_process_registry.run") as run:
                result = run_integration_checks({"workspace": workspace})

        backend_build = next(
            item
            for item in result["test_results"]
            if item["id"] == "backend_build"
        )
        self.assertTrue(backend_build["skipped"])
        self.assertIsNone(backend_build["command"])
        self.assertIsNone(backend_build["language"])
        run.assert_not_called()

    def test_failed_result_becomes_scheduler_friendly_revision_request(self) -> None:
        """验证失败检查会转换为调度器可消费的返修请求。"""

        failed_result = {
            "id": "frontend_build",
            "name": "前端构建检查",
            "passed": False,
            "failure_category": "compile_error",
            "command": "pnpm run build",
            "evidence": "命令执行失败：pnpm run build；退出码：1。",
            "execution": {
                "argv": ["pnpm", "run", "build"],
                "cwd": "Frontend",
                "returncode": 1,
                "stdout_log": "/tmp/stdout.log",
                "stderr_log": "/tmp/stderr.log",
            },
        }

        requests = create_revision_requests([failed_result])

        self.assertEqual(requests[0]["failed_attempt"]["failure_category"], "compile_error")
        self.assertEqual(requests[0]["failed_attempt"]["logs"]["stderr"], "/tmp/stderr.log")
        self.assertEqual(requests[0]["failed_attempt"]["execution"]["returncode"], 1)

    def test_advisory_performance_failure_does_not_block_quality_gate(self) -> None:
        """前端性能测试失败属于咨询项：不阻断门禁、不生成返修请求。"""

        passed_result = {
            "id": "frontend_build",
            "name": "前端构建检查",
            "passed": True,
            "required": True,
        }
        advisory_failed = {
            "id": "frontend_performance",
            "name": "前端性能测试",
            "passed": False,
            "required": False,
            "blocking": False,
            "advisory": True,
            "evidence": "Lighthouse 执行失败。",
        }

        report = evaluate_quality_gate(
            test_results=[passed_result, advisory_failed],
        )

        self.assertTrue(report["passed"])
        self.assertFalse(report["needs_revision"])
        self.assertEqual(report["revision_requests"], [])
        self.assertEqual(report["summary"]["total"], 2)
        self.assertEqual(report["summary"]["failed"], 1)


if __name__ == "__main__":
    unittest.main()

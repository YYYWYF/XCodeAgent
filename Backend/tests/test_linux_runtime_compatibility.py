"""验证 Linux/UOS 下的子进程净化、JDK/Maven 解析、Node/Corepack 及进程存活兼容逻辑。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.agents.small_task import unit_test_repair
from app.services import backend_java_runtime as java_runtime
from app.services import backend_process_registry
from app.services import backend_project_launcher
from app.services import frontend_node_runtime as node_runtime
from app.services import frontend_performance_runner
from app.services import frontend_project_launcher
from app.services import integration_repair_evidence
from app.services import integration_test_runner
from app.tools.code_review_pnpm import create_code_review_pnpm_install_tool
from app.tools.execute import create_execute_tool
from app.utils import process_liveness
from app.utils import subprocess_platform


class LinuxRuntimeCompatibilityTests(unittest.TestCase):
    """覆盖 UOS/Linux 打包版启动前后端用户工程时的关键兼容路径。"""

    def setUp(self) -> None:
        """创建隔离临时根目录，模拟含特殊字符（如 @）的 UOS 用户目录。"""
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="uos-home-@80273431-"))
        self.root = Path(directory).resolve()

    def _make_executable(self, path: Path, content: str = "#!/bin/sh\nexit 0\n") -> Path:
        """创建带可执行权限的模拟命令文件。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)
        return path

    def test_sanitized_subprocess_env_restores_or_strips_pyinstaller_ld_library_path(self) -> None:
        """Linux 冻结后端应恢复 LD_LIBRARY_PATH_ORIG，或在无原值时移除 LD_LIBRARY_PATH。"""
        with (
            patch.object(subprocess_platform.sys, "platform", "linux"),
            patch.object(subprocess_platform.sys, "frozen", True, create=True),
        ):
            restored = subprocess_platform.sanitized_subprocess_env(
                {
                    "PATH": "/usr/bin",
                    "LD_LIBRARY_PATH": "/opt/DevAgent Studio/resources/backend/_internal",
                    "LD_LIBRARY_PATH_ORIG": "/usr/local/lib",
                }
            )
            self.assertEqual(restored["LD_LIBRARY_PATH"], "/usr/local/lib")

            stripped = subprocess_platform.sanitized_subprocess_env(
                {
                    "PATH": "/usr/bin",
                    "LD_LIBRARY_PATH": "/opt/DevAgent Studio/resources/backend/_internal",
                }
            )
            self.assertNotIn("LD_LIBRARY_PATH", stripped)

        # 非冻结或非 Linux 环境保持原样。
        with patch.object(subprocess_platform.sys, "platform", "darwin"):
            kept = subprocess_platform.sanitized_subprocess_env({"LD_LIBRARY_PATH": "/custom/lib"})
            self.assertEqual(kept["LD_LIBRARY_PATH"], "/custom/lib")

    def test_resolve_java_prefers_java_home_and_linux_opt_fallback_prefers_jdk8(self) -> None:
        """JAVA_HOME 在 Linux 下优先于 PATH 中默认 Java，兜底目录优先匹配 JDK 8。"""
        jdk8 = self._make_executable(self.root / "opt" / "jdk1.8.0_211" / "bin" / "java")
        jdk11 = self._make_executable(self.root / "opt" / "jdk-11.0.20" / "bin" / "java")

        # Linux 下显式 JAVA_HOME 优先于 PATH 中已有的 OpenJDK 11。
        with patch.object(java_runtime.sys, "platform", "linux"):
            cmd, env = java_runtime.resolve_java_command(
                {"JAVA_HOME": str(jdk8.parent.parent), "PATH": str(jdk11.parent)},
            )
        self.assertEqual(cmd, str(jdk8))
        self.assertEqual(env["PATH"].split(os.pathsep)[0], str(jdk8.parent))

        # PATH 为空时，Linux 兜底扫描 ~/opt 目录并优先返回 JDK 8。
        with (
            patch.object(java_runtime.sys, "platform", "linux"),
            patch.object(java_runtime.Path, "home", return_value=self.root),
        ):
            fallback_cmd, fallback_env = java_runtime.resolve_java_command({"PATH": ""})
        self.assertEqual(fallback_cmd, str(jdk8))
        self.assertEqual(fallback_env["JAVA_HOME"], str(jdk8.parent.parent))

    @unittest.skipIf(os.name == "nt", "POSIX 权限与 CRLF wrapper 检查仅适用于非 Windows 环境")
    def test_resolve_maven_handles_mvnw_permissions_crlf_maven_home_and_linux_opt(self) -> None:
        """校验 mvnw 缺执行位补权、CRLF 降级、MAVEN_HOME 解析及 ~/opt 兜底扫描。"""
        backend_dir = self.root / "project" / "backend"
        backend_dir.mkdir(parents=True)

        # 1. mvnw 存在但缺执行位时自动补齐 +x。
        mvnw = backend_dir / "mvnw"
        mvnw.write_bytes(b"#!/bin/sh\necho ok\n")
        mvnw.chmod(0o644)
        cmd, _ = java_runtime.resolve_maven_command(backend_dir, {"PATH": ""})
        self.assertEqual(cmd, str(mvnw))
        self.assertTrue(os.access(mvnw, os.X_OK))

        # 2. mvnw 携带 Windows CRLF shebang 时安全回退到 MAVEN_HOME。
        mvnw.write_bytes(b"#!/bin/sh\r\necho crlf\r\n")
        maven_bin = self._make_executable(self.root / "opt" / "apache-maven-3.9.16" / "bin" / "mvn")
        cmd_home, env_home = java_runtime.resolve_maven_command(
            backend_dir,
            {"PATH": "", "MAVEN_HOME": str(maven_bin.parent.parent)},
        )
        self.assertEqual(cmd_home, str(maven_bin))
        self.assertEqual(env_home["PATH"].split(os.pathsep)[0], str(maven_bin.parent))

        # 3. 无 mvnw 且无 PATH/MAVEN_HOME 时，Linux 兜底命中 ~/opt/apache-maven-*。
        mvnw.unlink()
        with (
            patch.object(java_runtime.sys, "platform", "linux"),
            patch.object(java_runtime.Path, "home", return_value=self.root),
        ):
            cmd_opt, _ = java_runtime.resolve_maven_command(backend_dir, {"PATH": ""})
        self.assertEqual(cmd_opt, str(maven_bin))

    @unittest.skipIf(os.name == "nt", "POSIX Corepack shim 检测与软链测试仅适用于非 Windows 环境")
    def test_linux_node_runtime_skips_corepack_shim_and_scans_nvm_fallback(self) -> None:
        """Linux 下跳过 Corepack shim 选择真实 pnpm，并在 PATH 缺失时扫描 ~/.nvm。"""
        corepack_dir = self.root / "corepack-bin"
        real_dir = self.root / "real-pnpm-bin"
        corepack_pnpm = self._make_executable(
            corepack_dir / "pnpm",
            "#!/usr/bin/env node\nrequire('corepack');\n",
        )
        real_pnpm = self._make_executable(
            real_dir / "pnpm",
            "#!/usr/bin/env node\nconsole.log('11.9.0');\n",
        )
        node_bin = self._make_executable(
            self.root / ".nvm" / "versions" / "node" / "v20.19.0" / "bin" / "node"
        )
        alias_file = self.root / ".nvm" / "alias" / "default"
        alias_file.parent.mkdir(parents=True, exist_ok=True)
        alias_file.write_text("20.19.0\n", encoding="utf-8")

        with patch.object(node_runtime.sys, "platform", "linux"):
            self.assertTrue(node_runtime._is_corepack_shim(str(corepack_pnpm)))
            self.assertFalse(node_runtime._is_corepack_shim(str(real_pnpm)))
            runtime = node_runtime.FrontendNodeRuntime(
                node_bin,
                "v20.19.0",
                "PATH",
                {"PATH": os.pathsep.join([str(corepack_dir), str(real_dir)])},
            )
            self.assertEqual(runtime.command("pnpm"), str(real_pnpm))

        # PATH 为空时通过 ~/.nvm/alias/default 兜底找到 Node 20.19.0。
        with (
            patch.object(node_runtime.sys, "platform", "linux"),
            patch.object(node_runtime.Path, "home", return_value=self.root),
            patch.dict(os.environ, {"PATH": ""}, clear=True),
            patch.object(node_runtime, "_probe_node", return_value=(node_bin, "v20.19.0")),
        ):
            resolved = node_runtime.resolve_frontend_node(self.root)
        self.assertEqual(resolved.executable, node_bin)
        self.assertEqual(resolved.source, "LINUX_FALLBACK")

    def test_linux_zombie_process_is_not_reported_running_and_proc_cmdline_is_used(self) -> None:
        """Linux /proc/<pid>/stat 为 Z 时判定未运行，且进程身份优先从 /proc/cmdline 读取。"""
        with (
            patch.object(process_liveness.sys, "platform", "linux"),
            patch.object(process_liveness.Path, "read_text", return_value="1234 (java (preview)) Z 1 1234 1234"),
            patch.object(process_liveness.os, "kill") as mock_kill,
        ):
            self.assertFalse(process_liveness.pid_is_running(1234))
            mock_kill.assert_not_called()

        with (
            patch.object(backend_process_registry.sys, "platform", "linux"),
            patch.object(
                backend_process_registry.Path,
                "read_bytes",
                return_value=b"/opt/jdk8/bin/java\x00-jar\x00/tmp/app.jar\x00",
            ),
            patch.object(backend_process_registry.subprocess, "run") as mock_run,
        ):
            command, error = backend_process_registry._query_process_command(1234)
        self.assertIsNone(error)
        self.assertEqual(command, "/opt/jdk8/bin/java -jar /tmp/app.jar")
        mock_run.assert_not_called()

    def test_execute_tool_uses_bash_on_linux(self) -> None:
        """Linux 下 execute 工具显式传递 /bin/bash，避免 Debian/UOS dash 不支持 source。"""
        tool = create_execute_tool(str(self.root))
        with (
            patch("app.tools.execute.sys.platform", "linux"),
            patch("app.tools.execute.os.path.isfile", return_value=True),
            patch("app.tools.execute.os.access", return_value=True),
            patch(
                "app.tools.execute.workspace_process_registry.run",
                return_value=SimpleNamespace(returncode=0, stdout="ok", stderr=""),
            ) as mock_run,
        ):
            tool.invoke({"command": "source ~/.nvm/nvm.sh && node -v"})
        self.assertEqual(mock_run.call_args.kwargs.get("executable"), "/bin/bash")

    def test_execute_tool_enriches_linux_toolchain_env_and_keeps_non_linux_unchanged(self) -> None:
        """Linux 下 execute 注入兜底 JDK/Maven/内网 npm 镜像源，非 Linux 保持原行为。"""
        jdk8 = self._make_executable(self.root / "opt" / "jdk1.8.0_211" / "bin" / "java")
        maven_bin = self._make_executable(self.root / "opt" / "apache-maven-3.9.16" / "bin" / "mvn")
        workspace = self.root / "demo-app"
        (workspace / "backend").mkdir(parents=True)
        (workspace / "backend" / "pom.xml").write_text("<project/>", encoding="utf-8")
        tool = create_execute_tool(str(workspace))

        with (
            patch("app.tools.execute.sys.platform", "linux"),
            patch.object(java_runtime.sys, "platform", "linux"),
            patch.object(java_runtime.Path, "home", return_value=self.root),
            patch.dict(
                os.environ,
                {"PATH": "", "DEVAGENTSTUDIO_NPM_REGISTRY": "https://npm.internal.example/"},
                clear=True,
            ),
            patch("app.tools.execute.os.path.isfile", return_value=True),
            patch("app.tools.execute.os.access", return_value=True),
            patch(
                "app.services.frontend_node_runtime.resolve_frontend_node",
                side_effect=node_runtime.FrontendNodeError("no node"),
            ),
            patch(
                "app.tools.execute.workspace_process_registry.run",
                return_value=SimpleNamespace(returncode=0, stdout="ok", stderr=""),
            ) as mock_run,
        ):
            tool.invoke({"command": "cd backend && mvn test"})

        injected_env = mock_run.call_args.kwargs.get("env") or {}
        self.assertEqual(injected_env.get("JAVA_HOME"), str(jdk8.parent.parent))
        self.assertIn(str(maven_bin.parent), injected_env.get("PATH", "").split(os.pathsep))
        self.assertEqual(injected_env.get("npm_config_registry"), "https://npm.internal.example")
        self.assertEqual(injected_env.get("pnpm_config_registry"), "https://npm.internal.example")

        with (
            patch("app.tools.execute.sys.platform", "win32"),
            patch(
                "app.tools.execute.workspace_process_registry.run",
                return_value=SimpleNamespace(returncode=0, stdout="ok", stderr=""),
            ) as win_run,
        ):
            tool.invoke({"command": "mvn -v"})
        self.assertNotIn("executable", win_run.call_args.kwargs)
        self.assertNotIn("env", win_run.call_args.kwargs)

    def test_frontend_performance_config_and_linux_chrome_skip_and_registry(self) -> None:
        """Linux 性能测试注入 --no-sandbox 与内网 registry，缺失浏览器时提前跳过。"""
        with patch.object(frontend_performance_runner.sys, "platform", "linux"):
            linux_cfg = frontend_performance_runner._lighthouserc_config("http://localhost:3000")
            self.assertIn("--no-sandbox", linux_cfg["ci"]["collect"]["settings"]["chromeFlags"])
        with patch.object(frontend_performance_runner.sys, "platform", "darwin"):
            mac_cfg = frontend_performance_runner._lighthouserc_config("http://localhost:3000")
            self.assertNotIn("chromeFlags", mac_cfg["ci"]["collect"]["settings"])

        frontend = self.root / "perf-app" / "frontend"
        frontend.mkdir(parents=True)
        (frontend / "package.json").write_text('{"scripts":{"dev":"rsbuild dev"}}', encoding="utf-8")
        fake_runtime = node_runtime.FrontendNodeRuntime(
            self.root / "node",
            "v20.19.0",
            "PATH",
            {"PATH": ""},
        )
        state = {
            "workspace": str(self.root / "perf-app"),
            "test_results": [
                {
                    "id": "frontend_build",
                    "passed": True,
                    "execution": {"nodeRuntime": fake_runtime.evidence()},
                }
            ],
        }
        with (
            patch.object(frontend_performance_runner.sys, "platform", "linux"),
            patch.object(frontend_performance_runner, "resolve_frontend_node", return_value=fake_runtime),
            patch.object(
                node_runtime.FrontendNodeRuntime,
                "configure_npm_registry",
                return_value=fake_runtime,
            ) as mock_registry,
            patch.object(node_runtime.FrontendNodeRuntime, "command", return_value="/usr/bin/npx"),
            patch.object(frontend_performance_runner, "_resolve_linux_chrome_path", return_value=None),
            patch.object(frontend_performance_runner, "launch_frontend_project") as mock_launch,
        ):
            result = frontend_performance_runner.run_frontend_performance_check(state)

        mock_registry.assert_called_once()
        mock_launch.assert_not_called()
        check = result["test_results"][0]
        self.assertTrue(check["passed"])
        self.assertTrue(check["skipped"])
        self.assertIn("Chrome/Chromium/UOS", check["evidence"])

    def test_frontend_unit_dependencies_ready_tolerates_crlf_vs_lf_lockfile(self) -> None:
        """Windows CRLF 与 Linux LF 锁文件行尾差异不应触发重复 pnpm install。"""
        frontend = self.root / "crlf-app" / "frontend"
        (frontend / "node_modules" / ".pnpm").mkdir(parents=True)
        (frontend / "node_modules" / "jest").mkdir(parents=True)
        (frontend / "package.json").write_text(
            '{"devDependencies":{"jest":"^29.0.0"}}',
            encoding="utf-8",
        )
        (frontend / "pnpm-lock.yaml").write_bytes(b"lockfileVersion: '9.0'\r\nimporters: {}\r\n")
        (frontend / "node_modules" / ".pnpm" / "lock.yaml").write_bytes(
            b"lockfileVersion: '9.0'\nimporters: {}\n"
        )
        package = integration_test_runner.PackageProject(
            cwd=frontend,
            package_json={"devDependencies": {"jest": "^29.0.0"}},
            package_json_path=frontend / "package.json",
            package_manager="pnpm",
        )
        fake_runtime = node_runtime.FrontendNodeRuntime(self.root / "node", "v20.19.0", "PATH", {"PATH": ""})
        self.assertTrue(
            integration_test_runner._frontend_unit_dependencies_ready(
                self.root / "crlf-app",
                package,
                fake_runtime,
            )
        )

    def test_integration_maven_command_injects_utf8_maven_opts_on_linux(self) -> None:
        """Linux 下集成测试执行 Maven 时自动补充 UTF-8 MAVEN_OPTS。"""
        maven_bin = self._make_executable(self.root / "opt" / "apache-maven-3.9.16" / "bin" / "mvn")
        jdk8 = self._make_executable(self.root / "opt" / "jdk1.8.0_211" / "bin" / "java")
        backend_dir = self.root / "mvn-app" / "backend"
        backend_dir.mkdir(parents=True)
        with (
            patch.object(integration_test_runner.sys, "platform", "linux"),
            patch.object(java_runtime.sys, "platform", "linux"),
            patch.object(java_runtime.Path, "home", return_value=self.root),
            patch.dict(os.environ, {"PATH": ""}, clear=True),
        ):
            argv, env = integration_test_runner._maven_command_with_env(backend_dir)
        self.assertEqual(argv, [str(maven_bin)])
        assert env is not None
        self.assertEqual(env.get("JAVA_HOME"), str(jdk8.parent.parent))
        self.assertIn("-Dfile.encoding=UTF-8", env.get("MAVEN_OPTS", ""))

    def test_chinese_bind_exception_and_linux_privileged_port_eacces_diagnostics(self) -> None:
        """正确识别中文 BindException 端口占用与 Linux 1024 以下端口 EACCES 错误。"""
        self.assertIsNotNone(
            backend_project_launcher._BACKEND_FAILURE_PATTERN.search(
                "Caused by: java.net.BindException: 地址已在使用"
            )
        )
        stdout_log = self.root / "frontend.stdout.log"
        stderr_log = self.root / "frontend.stderr.log"
        stdout_log.write_text(
            "error   Failed to start dev server.\nerror   listen EACCES: permission denied 0.0.0.0:80\n",
            encoding="utf-8",
        )
        stderr_log.write_text("", encoding="utf-8")
        self.assertEqual(
            frontend_project_launcher._privileged_port_permission_error(stdout_log, 0, stderr_log),
            80,
        )
        stdout_log.write_text("error   listen EACCES: permission denied 0.0.0.0:3000\n", encoding="utf-8")
        self.assertIsNone(
            frontend_project_launcher._privileged_port_permission_error(stdout_log, 0, stderr_log)
        )

    def test_unit_test_repair_classifies_bash_and_chinese_command_not_found_as_tool_failure(self) -> None:
        """Linux bash 与中文 locale 下的缺命令报错应归类为工具链失败。"""
        for sample in (
            "bash: line 1: mvn: command not found",
            "pnpm: command not found",
            "bash: mvn: 未找到命令",
        ):
            self.assertIsNotNone(unit_test_repair._DEPENDENCY_OR_TOOL_FAILURE.search(sample), sample)

    def test_code_review_pnpm_configures_npm_registry_and_package_manager(self) -> None:
        """代码审查 pnpm_install_frontend 应同步应用内网 registry 与 packageManager 约束。"""
        workspace = self.root / "review-app"
        frontend = workspace / "frontend"
        frontend.mkdir(parents=True)
        (frontend / "package.json").write_text('{"packageManager":"pnpm@11.9.0"}', encoding="utf-8")
        fake_runtime = node_runtime.FrontendNodeRuntime(
            self.root / "node",
            "v20.19.0",
            "PATH",
            {"PATH": "/usr/local/bin"},
        )
        tool = create_code_review_pnpm_install_tool(str(workspace))

        def fake_run(*_args, **_kwargs):
            (frontend / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with (
            patch("app.tools.code_review_pnpm.resolve_frontend_node", return_value=fake_runtime),
            patch.object(
                node_runtime.FrontendNodeRuntime,
                "configure_npm_registry",
                return_value=fake_runtime,
            ) as mock_registry,
            patch(
                "app.tools.code_review_pnpm.frontend_package_manager_argv",
                return_value=["/usr/local/bin/pnpm"],
            ) as mock_pm_argv,
            patch.object(node_runtime.FrontendNodeRuntime, "verify"),
            patch("app.tools.code_review_pnpm.workspace_process_registry.run", side_effect=fake_run),
        ):
            tool.invoke({})

        mock_registry.assert_called_once()
        mock_pm_argv.assert_called_once()
        self.assertEqual(mock_pm_argv.call_args.args[2], "pnpm@11.9.0")

    def test_integration_repair_evidence_includes_platform(self) -> None:
        """单测与集成修复规划证据应包含当前运行平台字段。"""
        with patch.object(integration_repair_evidence.sys, "platform", "linux"):
            evidence = integration_repair_evidence.integration_repair_evidence(
                self.root,
                self.root / ".devagentstudio" / "runtime",
                [],
                [],
            )
        self.assertEqual(evidence.get("platform"), "linux")


if __name__ == "__main__":
    unittest.main()

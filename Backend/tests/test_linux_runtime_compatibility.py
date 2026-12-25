"""验证 Linux/UOS 下的子进程净化、JDK/Maven 解析、Node/Corepack 及进程存活兼容逻辑。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services import backend_java_runtime as java_runtime
from app.services import backend_process_registry
from app.services import frontend_node_runtime as node_runtime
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


if __name__ == "__main__":
    unittest.main()

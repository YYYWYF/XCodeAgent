"""验证 Node 解析、操作内锁定与实际包管理器 Node 核对。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services import frontend_node_runtime as node_runtime


class FrontendNodeRuntimeTests(unittest.TestCase):
    """通过可控的安装目录模拟跨平台的 Node 选择。"""

    def setUp(self) -> None:
        """创建带空格的隔离安装路径。"""
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="node versions "))
        self.root = Path(directory).resolve()

    def _installed_node(self, version: str, name: str = "node") -> Path:
        """创建可供解析器查找的可执行文件。"""
        directory = self.root / version
        directory.mkdir()
        executable = directory / name
        executable.touch(mode=0o755)
        return executable

    @unittest.skipIf(os.name == "nt", "使用 POSIX 临时链接模拟 Windows NVM 链接切换")
    def test_windows_nvm_retarget_only_changes_next_operation(self) -> None:
        """已解析操作保留原版本，新操作读取重新指向的 NVM 链接。"""
        first = self._installed_node("v20.19.0", "node.exe")
        second = self._installed_node("v22.12.0", "node.exe")
        link = self.root / "active node"
        link.symlink_to(first.parent, target_is_directory=True)
        for node in (first, second):
            (node.parent / "pnpm.cmd").touch(mode=0o755)

        def probe(argv: list[str], *_args: object) -> tuple[Path, str]:
            """返回本次被探测的 Node 真实路径及完整版本。"""
            executable = Path(argv[0])
            return executable, executable.parent.name

        def which(name: str) -> str | None:
            """模拟 Windows 的可执行文件与 CMD 启动脚本后缀查找。"""
            candidate = Path(name)
            if not candidate.suffix:
                candidate = candidate.with_suffix(".cmd")
            return str(candidate) if candidate.is_file() else None

        with (
            patch.object(node_runtime.sys, "platform", "win32"),
            patch.dict(os.environ, {"PATH": str(link), "NVM_SYMLINK": str(link)}, clear=True),
            patch.object(node_runtime, "_probe_node", side_effect=probe),
            patch.object(node_runtime.shutil, "which", side_effect=which),
        ):
            original = node_runtime.resolve_frontend_node(self.root)
            link.unlink()
            link.symlink_to(second.parent, target_is_directory=True)
            switched = node_runtime.resolve_frontend_node(self.root)
            self.assertEqual(os.environ["PATH"], str(link))
            self.assertEqual(original.command("pnpm"), str(first.parent / "pnpm.cmd"))
            self.assertEqual(switched.command("pnpm"), str(second.parent / "pnpm.cmd"))
            (second.parent / "pnpm.cmd").unlink()
            with self.assertRaisesRegex(node_runtime.FrontendNodeError, r"pnpm.*v22\.12\.0"):
                switched.command("pnpm")
            del os.environ["NVM_SYMLINK"]
            fallback = node_runtime.resolve_frontend_node(self.root)
            self.assertEqual(fallback.source, "PATH")
            self.assertEqual(fallback.executable, second)
        self.assertEqual(original.executable, first)
        self.assertEqual(switched.executable, second)
        self.assertFalse(switched.matches(original.evidence()))

    def test_macos_nvm_and_path_default_have_explicit_precedence(self) -> None:
        """NVM_BIN 优先，没有 NVM 变量时才按 PATH 选择。"""
        default = self._installed_node("v20.19.0")
        nvm = self._installed_node("v22.12.0")
        with (
            patch.object(node_runtime.sys, "platform", "darwin"),
            patch.dict(os.environ, {"PATH": str(default.parent)}, clear=True),
            patch.object(node_runtime, "_probe_node", side_effect=[(default, "v20.19.0"), (nvm, "v22.12.0")]),
        ):
            self.assertEqual(node_runtime.resolve_frontend_node(self.root).source, "PATH")
            os.environ["NVM_BIN"] = str(nvm.parent)
            selected = node_runtime.resolve_frontend_node(self.root)
            self.assertEqual(selected.source, "NVM_BIN")
            self.assertEqual(selected.env["PATH"].split(os.pathsep)[0], str(nvm.parent))
            os.environ["NVM_BIN"] = str(self.root / "missing")
            with self.assertRaisesRegex(node_runtime.FrontendNodeError, "nvm use"):
                node_runtime.resolve_frontend_node(self.root)

    def test_package_manager_override_reports_actual_and_selected_versions(self) -> None:
        """包管理器选择了另一个 Node 时失败，缺工具同样包含当前 Node。"""
        wanted = self._installed_node("v22.12.0")
        override = self._installed_node("v20.19.0")
        runtime = node_runtime.FrontendNodeRuntime(wanted, "v22.12.0", "NVM_BIN", {"PATH": str(wanted.parent)})
        with patch.object(node_runtime, "_probe_node", return_value=(override, "v20.19.0")):
            with self.assertRaisesRegex(node_runtime.FrontendNodeError, r"v20\.19\.0.*v22\.12\.0"):
                runtime.verify("pnpm", workspace=self.root, cwd=self.root)
        with self.assertRaisesRegex(node_runtime.FrontendNodeError, r"pnpm.*v22\.12\.0"):
            runtime.command("pnpm")

    def test_yarn_uses_launcher_before_install_and_script_environment_after(self) -> None:
        """初次安装先核对 Yarn 启动器，依赖就绪后才用 exec 核对脚本。"""
        node = self._installed_node("v22.12.0")
        runtime = node_runtime.FrontendNodeRuntime(node, "v22.12.0", "NVM_BIN", {"PATH": str(node.parent)})
        self.assertEqual(node_runtime.frontend_package_manager(self.root, {"packageManager": "yarn@4.6.0"}), "yarn")
        with patch.object(node_runtime, "_probe_node", return_value=(node, "v22.12.0")) as probe:
            runtime.verify("yarn", workspace=self.root, cwd=self.root, before_install=True)
            self.assertEqual(probe.call_args.args[0], ["yarn", "--version"])
            self.assertIn("--require", probe.call_args.args[1]["NODE_OPTIONS"])
            runtime.verify("yarn", workspace=self.root, cwd=self.root)
            self.assertEqual(probe.call_args.args[0][:3], ["yarn", "exec", "node"])
            self.assertNotIn("NODE_OPTIONS", probe.call_args.args[1])

    def test_registry_overrides_inherited_case_variants_only_for_child_commands(self) -> None:
        """给 pnpm 8、pnpm 11 和 Corepack 设置同一个源，保留原环境和其他配置。"""
        registry = "https://registry.example.invalid/artifactory/api/npm/company"
        original = {
            "DEVAGENTSTUDIO_NPM_REGISTRY": f" {registry}/ ",
            "NPM_CONFIG_REGISTRY": "https://npm.example.invalid",
            "PNPM_CONFIG_REGISTRY": "https://pnpm.example.invalid",
            "corepack_npm_registry": "https://corepack.example.invalid",
            "NPM_CONFIG_USERCONFIG": "user.npmrc",
        }
        runtime = node_runtime.FrontendNodeRuntime(self.root / "node", "v22.12.0", "PATH", original)

        with (
            patch.object(node_runtime.sys, "platform", "darwin"),
            patch.object(node_runtime.FrontendNodeRuntime, "command", return_value="npm"),
            patch.object(node_runtime.workspace_process_registry, "run", return_value=SimpleNamespace(returncode=0)) as run,
        ):
            configured = runtime.configure_npm_registry(workspace=self.root, cwd=self.root)
        self.assertEqual(run.call_args.args[0], ["npm", "config", "set", f"registry={registry}", "--location=user"])
        self.assertNotEqual(Path(run.call_args.kwargs["cwd"]), self.root)
        self.assertEqual(run.call_args.kwargs["env"]["NPM_CONFIG_USERCONFIG"], str(self.root / "user.npmrc"))
        self.assertEqual(configured.env, {
            "DEVAGENTSTUDIO_NPM_REGISTRY": original["DEVAGENTSTUDIO_NPM_REGISTRY"],
            "NPM_CONFIG_USERCONFIG": "user.npmrc",
            "npm_config_registry": registry,
            "pnpm_config_registry": registry,
            "COREPACK_NPM_REGISTRY": registry,
        })
        self.assertEqual(runtime.env["NPM_CONFIG_REGISTRY"], "https://npm.example.invalid")
        self.assertNotIn("npm_config_registry", runtime.env)

    def test_empty_registry_leaves_inherited_environment_intact(self) -> None:
        """缺少配置或配置为空白时不覆盖用户已有的源。"""
        for config in ({}, {"DEVAGENTSTUDIO_NPM_REGISTRY": "  "}):
            with self.subTest(config=config):
                runtime = node_runtime.FrontendNodeRuntime(self.root / "node", "v22.12.0", "PATH", {
                    "NPM_CONFIG_REGISTRY": "https://npm.example.invalid", **config,
                })
                with patch.object(node_runtime.workspace_process_registry, "run") as run:
                    self.assertIs(runtime.configure_npm_registry(workspace=self.root, cwd=self.root), runtime)
                run.assert_not_called()

    def test_windows_config_write_invokes_npm_cli_without_batch_shell(self) -> None:
        """带空格的 Node 路径和 registry 参数按独立参数传给 npm CLI。"""
        node = self._installed_node("v22.12.0", "node.exe")
        npm = node.with_name("npm.cmd")
        cli = node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
        cli.parent.mkdir(parents=True)
        cli.touch()
        registry = "https://registry.example.invalid/team%20npm"
        runtime = node_runtime.FrontendNodeRuntime(node, "v22.12.0", "PATH", {
            "DEVAGENTSTUDIO_NPM_REGISTRY": registry,
        })
        with (
            patch.object(node_runtime.sys, "platform", "win32"),
            patch.object(node_runtime.FrontendNodeRuntime, "command", return_value=str(npm)),
            patch.object(node_runtime.workspace_process_registry, "run", return_value=SimpleNamespace(returncode=1)) as run,
        ):
            with self.assertRaisesRegex(node_runtime.FrontendNodeError, r"用户级 \.npmrc.*退出码 1"):
                runtime.configure_npm_registry(workspace=self.root, cwd=self.root)
        self.assertEqual(
            run.call_args.args[0], [str(node), str(cli), "config", "set", f"registry={registry}", "--location=user"],
        )

    def test_unit_testing_uses_pinned_pnpm_when_path_has_older_version(self) -> None:
        """PATH 工具版本不符时选择 Corepack，安装前的 Node 探测不得触发安装。"""
        node = self._installed_node("v22.23.5")
        runtime = node_runtime.FrontendNodeRuntime(node, "v22.23.5", "NVM_BIN", {"PATH": str(node.parent)})
        with (
            patch.object(node_runtime.FrontendNodeRuntime, "command", side_effect=["pnpm", "corepack"]),
            patch.object(node_runtime.workspace_process_registry, "run",
                         return_value=SimpleNamespace(returncode=0, stdout=b"8.12.0\n")),
            patch.object(node_runtime, "_probe_node", return_value=(node, runtime.version)) as probe,
        ):
            launcher = node_runtime.frontend_package_manager_argv(
                runtime, "pnpm", "pnpm@11.9.0", workspace=self.root, cwd=self.root,
            )
            self.assertEqual(launcher, ["corepack", "pnpm@11.9.0"])
            runtime.verify(launcher, workspace=self.root, cwd=self.root, before_install=True)
            self.assertEqual(probe.call_args.args[0][:4], [*launcher, "exec", "node"])
            self.assertEqual(probe.call_args.args[1]["pnpm_config_verify_deps_before_run"], "false")

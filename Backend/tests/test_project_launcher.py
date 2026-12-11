from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, call, patch
from tests.frontend_node_fixture import stub_frontend_node
from urllib.error import HTTPError

from app.graph.nodes.lifecycle import acceptance, launch_project
from app.services import backend_process_registry
from app.services.backend_project_launcher import (
    _backend_logs_are_ready,
    _find_backend_jar,
    _start_backend_server,
    _wait_for_backend_ready,
)
from app.services.backend_process_registry import (
    backend_launch_lock,
    register_backend_process,
    stop_previous_backend_process,
)
from app.services.backend_runtime_jar import (
    BACKEND_PROCESS_FILENAME, BackendProcessRecord, read_backend_process_record, write_backend_process_record,
)
from app.services.frontend_project_launcher import (
    _dev_server_log_is_ready,
    _pid_is_running,
    _preview_is_ready,
    _process_tree_pids,
    _running_pids,
    _terminate_frontend_process,
    _terminate_process_tree,
    _wait_until_ready,
)
from app.services.frontend_node_runtime import FrontendNodeError, FrontendNodeRuntime
from app.services.project_launcher import (
    _application_has_no_backend_business,
    find_backend_project_root,
    launch_backend_project,
    launch_frontend_project,
    launch_project_preview,
    run_project_restart_validation,
    stop_backend_project,
)
from app.services.preview_runtime_state import read_record
from app.utils.subprocess_platform import (
    WINDOWS_CREATE_NEW_PROCESS_GROUP,
    WINDOWS_CREATE_NO_WINDOW,
    preview_process_creation_options,
)
from app.utils.subprocess_output import subprocess_output_text


def _write_manifest_jar(path: Path, main_class: str | None = None) -> None:
    """写入启动器测试所需的最小 JAR 清单。"""

    manifest = "Manifest-Version: 1.0\n"
    if main_class:
        manifest += f"Main-Class: {main_class}\n"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", manifest)


class NoBackendBusinessDetectionTests(unittest.TestCase):
    """纯前端应用不该被拉起后端；计划文件缺失不等于"需要后端"。"""

    def _workspace(self, directory: str) -> Path:
        root = Path(directory)
        (root / ".devagentstudio" / "plans").mkdir(parents=True, exist_ok=True)
        return root

    def _write_plan(self, root: Path, *, entities: object, api_contracts: object) -> None:
        (root / ".devagentstudio" / "plans" / "technical-plan.json").write_text(
            json.dumps({"entities": entities, "api_contracts": api_contracts}), encoding="utf-8"
        )

    def _write_lifecycle(self, root: Path, *, entities: dict, endpoints: dict) -> None:
        (root / ".devagentstudio" / "application-lifecycle.json").write_text(
            json.dumps({"developmentArtifacts": {"entities": entities, "endpoints": endpoints}}),
            encoding="utf-8",
        )

    def test_plan_with_no_entities_or_contracts_is_pure_frontend(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._workspace(directory)
            self._write_plan(root, entities=[], api_contracts=[])
            self.assertTrue(_application_has_no_backend_business(root))

    def test_plan_with_entities_needs_backend(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._workspace(directory)
            self._write_plan(root, entities=[{"id": "order"}], api_contracts=[])
            self.assertFalse(_application_has_no_backend_business(root))

    def test_plan_with_api_contracts_needs_backend(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._workspace(directory)
            self._write_plan(root, entities=[], api_contracts=[{"id": "orders"}])
            self.assertFalse(_application_has_no_backend_business(root))

    def test_missing_plan_falls_back_to_lifecycle(self) -> None:
        """发起新迭代会清空 plans/，此时"计划文件不存在"只说明还没规划，不等于需要后端。"""

        with tempfile.TemporaryDirectory() as directory:
            root = self._workspace(directory)
            self._write_lifecycle(root, entities={}, endpoints={})
            self.assertFalse((root / ".devagentstudio" / "plans" / "technical-plan.json").exists())
            self.assertTrue(
                _application_has_no_backend_business(root),
                "计划文件缺失时误判为需要后端：纯前端应用会白拉一个后端",
            )

    def test_missing_plan_with_lifecycle_entities_needs_backend(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._workspace(directory)
            self._write_lifecycle(
                root, entities={"order": {"initialDevelopmentStatus": "completed"}}, endpoints={}
            )
            self.assertFalse(_application_has_no_backend_business(root))

    def test_unreadable_plan_falls_back_to_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._workspace(directory)
            (root / ".devagentstudio" / "plans" / "technical-plan.json").write_text("{", encoding="utf-8")
            self._write_lifecycle(root, entities={}, endpoints={})
            self.assertTrue(_application_has_no_backend_business(root))

    def test_both_sources_unavailable_is_conservative(self) -> None:
        """两处状态都读不到时不猜：保守认为需要后端，避免漏起真正需要的服务。"""

        with tempfile.TemporaryDirectory() as directory:
            root = self._workspace(directory)
            self.assertFalse(_application_has_no_backend_business(root))


def _zombie_state(pid: int) -> bool:
    """判断指定 PID 是否已退出但尚未被父进程回收（僵尸）。"""

    completed = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return completed.stdout.strip().upper().startswith("Z")


class ProjectLauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        """清空跨用例共享的后端进程登记，避免临时工作区之间相互影响。"""

        backend_process_registry._BACKEND_PROCESSES.clear()
        backend_process_registry._BACKEND_LAUNCH_LOCKS.clear()
        self.node_runtime = stub_frontend_node(self, "app.services.frontend_project_launcher")

    def _write_application(self, workspace: str, datasource_type: str) -> None:
        """写入启动测试所需的最小应用数据源配置。"""

        config_dir = Path(workspace) / ".devagentstudio"
        config_dir.mkdir(parents=True, exist_ok=True)
        config_dir.joinpath("application.json").write_text(
            json.dumps({"datasource": {"type": datasource_type}}),
            encoding="utf-8",
        )

    def test_preview_healthcheck_accepts_http_404_as_listening(self) -> None:
        """验证 urllib 将 404 表示为 HTTPError 时仍判定服务已经监听。"""

        error = HTTPError("http://127.0.0.1:3000", 404, "Not Found", {}, None)
        with patch("app.services.frontend_project_launcher.urlopen", side_effect=error):
            ready = _preview_is_ready("http://127.0.0.1:3000")

        self.assertTrue(ready)

    def test_preview_process_creation_options_are_platform_safe(self) -> None:
        """验证 Windows 隔离宿主控制台且 macOS 保留既有进程组语义。"""

        windows = preview_process_creation_options("nt")
        posix = preview_process_creation_options("posix")

        self.assertEqual(
            windows["creationflags"],
            WINDOWS_CREATE_NEW_PROCESS_GROUP | WINDOWS_CREATE_NO_WINDOW,
        )
        self.assertNotIn("start_new_session", windows)
        self.assertEqual(posix, {})

    def test_readiness_falls_back_to_current_launch_log_when_http_is_blocked(self) -> None:
        """验证 Python socket 受限时可通过本次 CRA 编译成功日志确认就绪。"""

        with tempfile.TemporaryDirectory() as directory:
            stdout_log = Path(directory) / "frontend.stdout.log"
            stdout_log.write_text("Starting...\nCompiled successfully!\n", encoding="utf-8")
            fake_process = SimpleNamespace(poll=lambda: None)
            with patch("app.services.frontend_project_launcher._preview_is_ready", return_value=False):
                ready = _wait_until_ready(
                    "http://127.0.0.1:3000",
                    fake_process,
                    stdout_log=stdout_log,
                )

        self.assertTrue(ready)

    def test_readiness_ignores_ready_marker_before_current_launch_offset(self) -> None:
        """验证追加日志中的历史成功记录不会让新启动被误判为就绪。"""

        with tempfile.TemporaryDirectory() as directory:
            stdout_log = Path(directory) / "frontend.stdout.log"
            historical = "Compiled successfully!\n"
            stdout_log.write_text(f"{historical}Starting...\n", encoding="utf-8")

            self.assertFalse(_dev_server_log_is_ready(stdout_log, len(historical)))

    def test_launch_frontend_project_reads_frontend_package_and_starts_dev_server(self) -> None:
        """验证 Windows Corepack 路径和 registry 传到预览安装与启动命令。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "Frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"packageManager":"pnpm@11.9.0","scripts":{"dev":"vite --host 127.0.0.1"}}',
                encoding="utf-8",
            )
            (frontend / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'", encoding="utf-8")

            fake_process = SimpleNamespace(pid=12345, poll=lambda: None)
            registry = "https://registry.example.invalid/artifactory/api/npm/company"
            runtime = replace(self.node_runtime, env={
                **self.node_runtime.env, "DEVAGENTSTUDIO_NPM_REGISTRY": registry, "FORCE_COLOR": "3",
            })
            launcher = [r"C:\Program Files\nodejs\corepack.cmd", "pnpm@11.9.0"]
            with (
                patch(
                    "app.services.frontend_node_runtime.FrontendNodeRuntime.command",
                    side_effect=["npm", FrontendNodeError("缺少 pnpm"), launcher[0]],
                ),
                patch.object(FrontendNodeRuntime, "verify") as verify,
                patch(
                    "app.services.frontend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(returncode=0, stdout="installed", stderr=""),
                ) as run,
                patch(
                    "app.services.frontend_project_launcher.subprocess.Popen",
                    return_value=fake_process,
                ) as popen,
                patch("app.services.frontend_project_launcher._wait_until_ready", return_value=True),
            ):
                result = launch_frontend_project(workspace, node_runtime=runtime)

        self.assertEqual(result["status"], "running")
        self.assertEqual(result["preview_url"], "http://localhost:80")
        self.assertTrue(
            result["package_json_path"].replace("\\", "/").lower().endswith(
                "frontend/package.json"
            )
        )
        self.assertEqual(result["package_manager"], "pnpm")
        self.assertEqual(result["script"], "dev")
        self.assertEqual(result["server"]["pid"], 12345)
        self.assertEqual(
            run.call_args_list[0].args[0], ["npm", "config", "set", f"registry={registry}", "--location=user"],
        )
        self.assertEqual(run.call_args.args[0], [*launcher, "install"])
        self.assertEqual(verify.call_args_list[0].args[0], launcher)
        self.assertNotIn("text", run.call_args.kwargs)
        self.assertEqual(
            popen.call_args.args[0],
            [*launcher, "run", "dev"],
        )
        for key in ("npm_config_registry", "pnpm_config_registry", "COREPACK_NPM_REGISTRY"):
            self.assertEqual(run.call_args.kwargs["env"][key], registry)
            self.assertEqual(popen.call_args.kwargs["env"][key], registry)
        self.assertEqual(popen.call_args.kwargs["env"]["HOST"], "localhost")
        self.assertEqual(popen.call_args.kwargs["env"]["BROWSER"], "none")
        self.assertEqual(popen.call_args.kwargs["env"]["NO_COLOR"], "1")
        self.assertNotIn("FORCE_COLOR", popen.call_args.kwargs["env"])
        for key, value in preview_process_creation_options().items():
            self.assertEqual(popen.call_args.kwargs[key], value)
        self.assertNotIn("start_new_session", popen.call_args.kwargs)

    def test_react_scripts_launch_does_not_force_loopback_host(self) -> None:
        """验证 CRA 启动时移除可能导致 allowedHosts 校验失败的 HOST。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "Frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"dev":"react-scripts start"}}',
                encoding="utf-8",
            )
            fake_process = SimpleNamespace(pid=12345, poll=lambda: None)
            with (
                patch.dict("app.services.frontend_project_launcher.os.environ", {"HOST": "inherited"}),
                patch("app.services.frontend_node_runtime.shutil.which", return_value="/usr/bin/npm"),
                patch(
                    "app.services.frontend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(returncode=0, stdout="installed", stderr=""),
                ),
                patch(
                    "app.services.frontend_project_launcher.subprocess.Popen",
                    return_value=fake_process,
                ) as popen,
                patch("app.services.frontend_project_launcher._wait_until_ready", return_value=True),
            ):
                result = launch_frontend_project(workspace)

        self.assertEqual(result["status"], "running")
        self.assertNotIn("HOST", popen.call_args.kwargs["env"])
        self.assertEqual(popen.call_args.kwargs["env"]["BROWSER"], "none")

    def test_existing_ready_preview_is_reused_without_starting_duplicate_server(self) -> None:
        """验证调试续跑会复用已有预览，避免端口占用被误报为启动失败。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "Frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"dev":"react-scripts start"}}',
                encoding="utf-8",
            )
            existing_server = {
                "pid": 12345,
                "preview_url": "http://127.0.0.1:3000",
                "ready": True,
                "reused": True,
            }
            with (
                patch(
                    "app.services.frontend_project_launcher._reuse_ready_server",
                    return_value=existing_server,
                ),
                patch("app.services.frontend_project_launcher._run_install") as run_install,
                patch("app.services.frontend_project_launcher._start_dev_server") as start_dev_server,
            ):
                result = launch_frontend_project(workspace)

        self.assertEqual(result["status"], "running")
        self.assertEqual(result["server"], existing_server)
        self.assertTrue(result["install"]["skipped"])
        run_install.assert_not_called()
        start_dev_server.assert_not_called()

    def test_exited_dev_server_is_reported_as_failed(self) -> None:
        """验证启动进程提前退出时不会仅凭 PID 误报为 running。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "Frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"dev":"react-scripts start"}}',
                encoding="utf-8",
            )
            fake_process = SimpleNamespace(pid=12345, poll=lambda: 1)
            with (
                patch("app.services.frontend_node_runtime.shutil.which", return_value="/usr/bin/npm"),
                patch(
                    "app.services.frontend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(returncode=0, stdout="installed", stderr=""),
                ),
                patch(
                    "app.services.frontend_project_launcher.subprocess.Popen",
                    return_value=fake_process,
                ),
                patch("app.services.frontend_project_launcher._wait_until_ready", return_value=False),
            ):
                result = launch_frontend_project(workspace)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["server"]["returncode"], 1)
        self.assertIn("退出码：1", result["message"])

    def test_readiness_timeout_is_reported_as_failed(self) -> None:
        """验证进程仍存活但健康检查超时时不会进入验收阶段。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "Frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"dev":"vite"}}',
                encoding="utf-8",
            )
            fake_process = SimpleNamespace(pid=12345, poll=lambda: None)
            with (
                patch("app.services.frontend_node_runtime.shutil.which", return_value="/usr/bin/npm"),
                patch(
                    "app.services.frontend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(returncode=0, stdout="installed", stderr=""),
                ),
                patch(
                    "app.services.frontend_project_launcher.subprocess.Popen",
                    return_value=fake_process,
                ),
                patch("app.services.frontend_project_launcher._wait_until_ready", return_value=False),
            ):
                result = launch_frontend_project(workspace)

        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["server"]["returncode"])
        self.assertIn("健康检查超时", result["message"])

    def test_readiness_check_stops_when_process_has_exited(self) -> None:
        """验证健康检查在子进程退出后不会继续请求预览地址。"""

        fake_process = SimpleNamespace(poll=lambda: 1)
        with patch("app.services.frontend_project_launcher.urlopen") as urlopen:
            ready = _wait_until_ready("http://127.0.0.1:3000", fake_process)

        self.assertFalse(ready)
        urlopen.assert_not_called()

    def test_install_timeout_bytes_are_logged_without_crashing(self) -> None:
        """验证前端安装超时的 bytes 输出可以安全写入日志。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"start":"react-scripts start"}}',
                encoding="utf-8",
            )
            timeout = subprocess.TimeoutExpired(
                cmd=["npm", "install"],
                timeout=120,
                output=b"partial output",
                stderr=b"network timeout",
            )
            with (
                patch(
                    "app.services.frontend_node_runtime.shutil.which",
                    return_value="/usr/bin/npm",
                ),
                patch(
                    "app.services.frontend_project_launcher.workspace_process_registry.run",
                    side_effect=timeout,
                ) as run_install,
            ):
                result = launch_frontend_project(workspace)

            self.assertEqual(run_install.call_args.kwargs["timeout"], 120)
            self.assertEqual(result["status"], "failed")
            self.assertTrue(result["install"]["timed_out"])
            self.assertEqual(
                Path(result["install"]["stdout_log"]).read_text(encoding="utf-8"),
                f"{self.node_runtime.describe()}\npartial output",
            )

    def test_frontend_install_oserror_is_returned_as_structured_failure(self) -> None:
        """验证 Windows 包管理器启动异常不会中断 Workflow。"""

        with tempfile.TemporaryDirectory() as workspace:
            frontend = Path(workspace) / "frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text(
                '{"scripts":{"start":"react-scripts start"}}',
                encoding="utf-8",
            )
            package_manager_command = r"C:\Program Files\nodejs\npm.cmd"
            error = FileNotFoundError(2, "系统找不到指定的文件", package_manager_command)
            with (
                patch(
                    "app.services.frontend_node_runtime.shutil.which",
                    return_value=package_manager_command,
                ),
                patch(
                    "app.services.frontend_project_launcher.workspace_process_registry.run",
                    side_effect=error,
                ),
            ):
                result = launch_frontend_project(workspace)

            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["message"], "前端依赖安装命令执行失败。")
            self.assertEqual(result["install"]["argv"][0], package_manager_command)
            self.assertEqual(result["install"]["error"], str(error))
            self.assertEqual(
                Path(result["install"]["stderr_log"]).read_text(encoding="utf-8"),
                str(error),
            )

    def test_launch_backend_project_builds_and_starts_unique_snapshot_jar(self) -> None:
        """验证 Java 后端按 Maven 构建、JAR 启动的顺序成功运行。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "backend"
            target = backend / "target"
            target.mkdir(parents=True)
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            jar_path = target / "testApp-1.0.0-SNAPSHOT.jar"
            jar_path.write_bytes(b"jar")
            fake_process = SimpleNamespace(pid=24680, poll=lambda: None)
            maven_command = r"C:\Program Files\Maven\bin\mvn.cmd"
            java_command = r"C:\Program Files\Java\bin\java.exe"
            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    side_effect=[maven_command, java_command],
                ) as which,
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(returncode=0, stdout="built", stderr=""),
                ) as run,
                patch(
                    "app.services.backend_project_launcher.subprocess.Popen",
                    return_value=fake_process,
                ) as popen,
                patch(
                    "app.services.backend_project_launcher._wait_for_backend_ready",
                    return_value=True,
                ),
                patch.dict(os.environ, {"MAVEN_OPTS": "-Xmx512m", "SPRING_PROFILES_ACTIVE": "prod"}),
            ):
                result = launch_backend_project(workspace)
            staged_jar = Path(popen.call_args.args[0][-1])
            self.assertEqual(staged_jar.read_bytes(), jar_path.read_bytes())
            self.assertEqual(staged_jar.name, jar_path.name)
            self.assertEqual(staged_jar.parent.parent, Path(result["runtime_root"]) / "backend-jar")
            record = read_backend_process_record(
                Path(result["server"]["pid_file"])
            )
            self.assertEqual(record, BackendProcessRecord(fake_process.pid, staged_jar))

        self.assertEqual(result["status"], "running")
        self.assertEqual(Path(result["jar_path"]), jar_path.resolve())
        self.assertIs(result["_process"], fake_process)
        self.assertEqual(which.call_args_list, [call("mvn"), call("java")])
        self.assertEqual(
            run.call_args.args[0],
            [maven_command, "clean", "install"],
        )
        self.assertEqual(Path(run.call_args.kwargs["cwd"]), backend.resolve())
        self.assertNotIn("text", run.call_args.kwargs)
        maven_options = run.call_args.kwargs["env"]["MAVEN_OPTS"].split()
        self.assertEqual(run.call_args.kwargs["env"]["SPRING_PROFILES_ACTIVE"], "prod")
        self.assertEqual(maven_options[0], "-Xmx512m")
        self.assertIn("-Dfile.encoding=UTF-8", maven_options)
        self.assertEqual(
            popen.call_args.args[0],
            [
                java_command,
                "-Dfile.encoding=UTF-8",
                "-Dsun.stdout.encoding=UTF-8",
                "-Dsun.stderr.encoding=UTF-8",
                "-Dstdout.encoding=UTF-8",
                "-Dstderr.encoding=UTF-8",
                "-Dlogging.charset.console=UTF-8",
                "-jar",
                str(staged_jar),
            ],
        )
        self.assertEqual(Path(popen.call_args.kwargs["cwd"]), staged_jar.parent)
        self.assertEqual(popen.call_args.kwargs["env"]["SPRING_PROFILES_ACTIVE"], "dev")
        for key, value in preview_process_creation_options().items():
            self.assertEqual(popen.call_args.kwargs[key], value)
        self.assertNotIn("start_new_session", popen.call_args.kwargs)
        self.assertTrue(result["prebuild_cleanup"]["success"])
        self.assertEqual(result["prebuild_cleanup"]["source"], "none")

    def test_maven_output_preserves_utf8_and_native_windows_lines(self) -> None:
        """同一输出中的 JVM 中文和 Windows 中文提示应各自按原编码解码。"""

        jvm_log = "[INFO] 开始构建\r\n"
        cmd_log = "系统找不到指定的路径。\r\n"
        output = jvm_log.encode("utf-8") + cmd_log.encode("gbk") + jvm_log.encode("utf-8")

        self.assertEqual(
            subprocess_output_text(output, fallback_encoding="cp936"),
            jvm_log + cmd_log + jvm_log,
        )
        self.assertEqual(subprocess_output_text(jvm_log.encode("utf-8")), jvm_log)

    def test_process_record_write_failure_stops_java_and_removes_copy(self) -> None:
        """启动后的进程记录落盘失败时回滚进程与副本，并保留日志。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            runtime = root / ".devagentstudio" / "runtime" / "launch"
            jar = runtime / "backend-jar" / ("a" * 32) / "app.jar"
            jar.parent.mkdir(parents=True)
            jar.write_bytes(b"jar")
            process = MagicMock(pid=12345)
            process.poll.side_effect = [None, 0]
            with (
                patch("app.services.backend_project_launcher.subprocess.Popen", return_value=process),
                patch(
                    "app.services.backend_project_launcher.write_backend_process_record",
                    side_effect=OSError("cannot write process record"),
                ),
            ):
                server, started = _start_backend_server(
                    workspace=root, java_command="java", jar_path=jar, runtime_root=runtime, environment={},
                )
            self.assertIsNone(started)
            self.assertIn("cannot write process record", server["error"])
            self.assertTrue(server["cleanup"]["success"])
            self.assertFalse(jar.exists())
            self.assertFalse((runtime / BACKEND_PROCESS_FILENAME).exists())
            self.assertTrue((runtime / "backend.stdout.log").exists())
            process.terminate.assert_called_once_with()

    def test_windows_frontend_stop_terminates_only_registered_process_tree(self) -> None:
        """验证 Windows 停止前端时强制回收子树且不发送控制台 Ctrl+C。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            pid_file = workspace / "frontend.pid"
            pid_file.write_text("12345", encoding="utf-8")
            process = MagicMock(pid=12345)
            process.poll.side_effect = [None, None, 0]
            with (
                patch("app.services.frontend_project_launcher.os.name", "nt"),
                patch(
                    "app.services.frontend_project_launcher._force_kill_pid"
                ) as force_kill,
            ):
                cleanup = _terminate_frontend_process(
                    workspace=workspace,
                    process=process,
                    pid_file=pid_file,
                )

        self.assertTrue(cleanup["success"])
        self.assertTrue(cleanup["forced"])
        force_kill.assert_called_once_with(12345)
        process.terminate.assert_not_called()

    def test_posix_frontend_stop_terminates_wrapped_dev_server(self) -> None:
        """POSIX 停止前端必须整树终止：开发服务器是包管理器包装链里的子进程。

        `pnpm run dev` 实际是 外层 pnpm → 内层 pnpm → vite 三层；只终止记录在案的
        PID 会把真正的开发服务器留成孤儿，它继续运行并重建 `frontend/.vite/deps`，
        让下一次 Bootstrap 误判成"已存在受管产物"而拒绝生成模板。
        """

        if os.name == "nt":
            self.skipTest("本用例验证 POSIX 进程树终止。")

        # 复刻包装链：两层 shell 再挂一个长驻进程。
        parent = subprocess.Popen(["sh", "-c", "sh -c 'sleep 60' & sleep 60"])
        try:
            time.sleep(0.5)
            tree = _process_tree_pids(parent.pid)
            self.assertGreaterEqual(
                len(tree), 2, f"进程树未展开出后代，实际只找到 {tree}"
            )
            descendants = [pid for pid in tree if pid != parent.pid]
            self.assertTrue(
                all(_pid_is_running(pid) for pid in descendants),
                "前置条件不成立：后代进程未全部存活",
            )

            success, _forced = _terminate_process_tree(parent.pid)
            parent.wait(timeout=10)

            self.assertTrue(success, "整树终止未确认成功")
            self.assertEqual(
                _running_pids(descendants),
                set(),
                "包装链里的后代进程仍存活：只终止了记录在案的 PID",
            )
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=10)

    def test_running_pids_excludes_zombies(self) -> None:
        """僵尸进程不算运行，否则等待循环永远超时并误报"无法确认进程退出"。"""

        if os.name == "nt":
            self.skipTest("僵尸进程语义仅在 POSIX 下成立。")

        parent = subprocess.Popen(["sh", "-c", "true"])
        try:
            # 不回收直接等待：子进程退出后成为僵尸，零信号检查仍返回存活。
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not _zombie_state(parent.pid):
                time.sleep(0.05)
            if not _zombie_state(parent.pid):
                self.skipTest("未能构造出僵尸进程。")
            self.assertTrue(_pid_is_running(parent.pid), "前置条件：零信号检查对僵尸返回存活")
            self.assertEqual(_running_pids([parent.pid]), set())
        finally:
            parent.wait(timeout=10)

    def test_launch_backend_project_supports_uppercase_backend_directory(self) -> None:
        """验证大小写敏感文件系统上的 Backend Maven 工程可正常启动。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "Backend"
            target = backend / "target"
            target.mkdir(parents=True)
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            jar_path = target / "sample-1.0-SNAPSHOT.jar"
            jar_path.write_bytes(b"jar")
            fake_process = SimpleNamespace(pid=13579, poll=lambda: None)
            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    side_effect=["mvn", "java"],
                ),
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(returncode=0, stdout="built", stderr=""),
                ) as run,
                patch(
                    "app.services.backend_project_launcher.subprocess.Popen",
                    return_value=fake_process,
                ),
                patch(
                    "app.services.backend_project_launcher._wait_for_backend_ready",
                    return_value=True,
                ),
            ):
                result = launch_backend_project(workspace)

        self.assertEqual(result["status"], "running")
        self.assertEqual(Path(run.call_args.kwargs["cwd"]), backend.resolve())

    def test_launch_backend_project_repackages_plain_jar_before_starting(self) -> None:
        """验证普通 Maven JAR 缺少 Main-Class 时会先补执行 Spring Boot repackage。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "backend"
            target = backend / "target"
            target.mkdir(parents=True)
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            jar_path = target / "sample-1.0-SNAPSHOT.jar"
            _write_manifest_jar(jar_path)
            fake_process = SimpleNamespace(pid=97531, poll=lambda: None)
            maven_command = "/usr/local/bin/mvn"

            commands: list[list[str]] = []

            def run_maven(*args: object, **kwargs: object) -> SimpleNamespace:
                """记录构建和补打包命令，并模拟补打包生成可执行清单。"""

                argv = list(args[0])
                commands.append(argv)
                if len(commands) == 2:
                    _write_manifest_jar(
                        jar_path,
                        "org.springframework.boot.loader.JarLauncher",
                    )
                return SimpleNamespace(returncode=0, stdout="built", stderr="")

            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    side_effect=[maven_command, "/usr/bin/java"],
                ),
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run",
                    side_effect=run_maven,
                ),
                patch(
                    "app.services.backend_project_launcher.subprocess.Popen",
                    return_value=fake_process,
                ),
                patch(
                    "app.services.backend_project_launcher._wait_for_backend_ready",
                    return_value=True,
                ),
            ):
                result = launch_backend_project(workspace)

        self.assertEqual(result["status"], "running")
        self.assertEqual(
            commands,
            [
                [maven_command, "clean", "install"],
                [maven_command, "-B", "package", "spring-boot:repackage"],
            ],
        )
        self.assertEqual(result["repackage"]["returncode"], 0)

    def test_second_backend_launch_stops_registered_process_before_maven_build(self) -> None:
        """验证同一工作区再次启动时先停止旧 Java 进程，再执行 Maven 构建。"""

        events: list[str] = []
        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "backend"
            target = backend / "target"
            target.mkdir(parents=True)
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            (target / "app-1.0-SNAPSHOT.jar").write_bytes(b"jar")
            first_process = MagicMock(pid=111)
            first_process.poll.side_effect = [None, None, 0]
            first_process.terminate.side_effect = lambda: events.append("terminate")
            second_process = MagicMock(pid=222)
            second_process.poll.return_value = None

            def run_build(*args: object, **kwargs: object) -> SimpleNamespace:
                """记录 Maven 调用顺序并返回成功结果。"""

                events.append("build")
                return SimpleNamespace(returncode=0, stdout="built", stderr="")

            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    return_value="/usr/bin/tool",
                ),
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run",
                    side_effect=run_build,
                ),
                patch(
                    "app.services.backend_project_launcher.subprocess.Popen",
                    side_effect=[first_process, second_process],
                ),
                patch(
                    "app.services.backend_project_launcher._wait_for_backend_ready",
                    return_value=True,
                ),
            ):
                first = launch_backend_project(workspace)
                second = launch_backend_project(workspace)

        self.assertEqual(first["status"], "running")
        self.assertEqual(second["status"], "running")
        self.assertEqual(events, ["build", "terminate", "build"])
        self.assertEqual(second["prebuild_cleanup"]["source"], "memory")
        self.assertTrue(second["prebuild_cleanup"]["terminated"])

    def test_backend_cleanup_failure_aborts_maven_build(self) -> None:
        """验证旧进程无法安全停止时返回清理失败且不调用 Maven。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "backend"
            backend.mkdir()
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            cleanup = {
                "success": False,
                "source": "pid_file",
                "pid": 123,
                "error": "identity unknown",
            }
            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    return_value="/usr/bin/tool",
                ),
                patch(
                    "app.services.backend_project_launcher.stop_previous_backend_process",
                    return_value=cleanup,
                ),
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run"
                ) as run,
            ):
                result = launch_backend_project(workspace)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_stage"], "backend_cleanup")
        self.assertEqual(result["prebuild_cleanup"], cleanup)
        run.assert_not_called()

    def test_pid_file_recovers_and_stops_matching_backend_process(self) -> None:
        """验证服务重启后可从 PID 文件恢复并停止身份匹配的 Java 后端。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            runtime = root / ".devagentstudio" / "runtime" / "launch"
            jar_path = runtime / "backend-jar" / ("a" * 32) / "app.jar"
            jar_path.parent.mkdir(parents=True)
            jar_path.write_bytes(b"jar")
            log = runtime / "backend.stdout.log"
            log.write_text("Started Application")
            pid_file = runtime / BACKEND_PROCESS_FILENAME
            write_backend_process_record(pid_file, pid=24680, jar=jar_path)
            with (
                patch(
                    "app.services.backend_process_registry._pid_is_running",
                    side_effect=[True, False],
                ),
                patch(
                    "app.services.backend_process_registry._query_process_command",
                    return_value=(f'"java" -Dfile.encoding=UTF-8 -jar "{jar_path.resolve()}"', None),
                ),
                patch("app.services.backend_process_registry.os.kill") as kill,
            ):
                cleanup = stop_previous_backend_process(
                    workspace=root,
                    runtime_root=runtime,
                )
            self.assertFalse(pid_file.exists())
            self.assertFalse(jar_path.parent.exists())
            self.assertEqual(log.read_text(), "Started Application")

        self.assertTrue(cleanup["success"])
        self.assertTrue(cleanup["identity_matched"])
        self.assertEqual(cleanup["source"], "pid_file")
        kill.assert_called_once_with(24680, backend_process_registry.signal.SIGTERM)

    def test_backend_process_identity_accepts_history_server_args(self) -> None:
        """恢复历史预览时识别独立端口参数，仍校验确切的运行副本。"""

        jar = Path("historical checkout") / "app.jar"
        arguments = "--server.address=127.0.0.1 --server.port=0"
        java = f'java -Dfile.encoding=UTF-8 -jar "{jar}"'
        self.assertTrue(backend_process_registry._command_matches_backend_jar(f"{java} {arguments}", jar))
        self.assertFalse(backend_process_registry._command_matches_backend_jar(f"{java} {arguments} extra", jar))
        self.assertFalse(backend_process_registry._command_matches_backend_jar(f"{java} {arguments}", jar.with_name("other.jar")))

    def test_invalid_and_stale_pid_files_are_handled_deterministically(self) -> None:
        """验证损坏 PID 会阻止构建，而已退出 PID 会作为陈旧记录清理。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            runtime = root / ".devagentstudio" / "runtime" / "launch"
            jar = runtime / "backend-jar" / ("a" * 32) / "app.jar"
            jar.parent.mkdir(parents=True)
            pid_file = runtime / BACKEND_PROCESS_FILENAME
            pid_file.write_text("not-a-pid", encoding="utf-8")
            invalid = stop_previous_backend_process(
                workspace=root,
                runtime_root=runtime,
            )
            jar.write_bytes(b"jar")
            write_backend_process_record(pid_file, pid=13579, jar=jar)
            with patch(
                "app.services.backend_process_registry._pid_is_running",
                return_value=False,
            ):
                stale = stop_previous_backend_process(
                    workspace=root,
                    runtime_root=runtime,
                )
            stale_pid_removed = not pid_file.exists()
            self.assertFalse(jar.exists())

        self.assertFalse(invalid["success"])
        self.assertIn("PID", invalid["error"])
        self.assertTrue(stale["success"])
        self.assertTrue(stale["stale"])
        self.assertTrue(stale_pid_removed)

    def test_pid_file_refuses_to_stop_unrelated_java_process(self) -> None:
        """验证 PID 指向其他 Java 命令时拒绝终止并保留诊断文件。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            runtime = root / ".devagentstudio" / "runtime" / "launch"
            jar = runtime / "backend-jar" / ("a" * 32) / "app.jar"
            jar.parent.mkdir(parents=True)
            jar.write_bytes(b"jar")
            pid_file = runtime / BACKEND_PROCESS_FILENAME
            write_backend_process_record(pid_file, pid=97531, jar=jar)
            with (
                patch(
                    "app.services.backend_process_registry._pid_is_running",
                    return_value=True,
                ),
                patch(
                    "app.services.backend_process_registry._query_process_command",
                    return_value=(f'java "-Dexample={jar.resolve()}" -jar other-project.jar', None),
                ),
                patch("app.services.backend_process_registry.os.kill") as kill,
            ):
                cleanup = stop_previous_backend_process(
                    workspace=root,
                    runtime_root=runtime,
                )
            pid_file_preserved = pid_file.exists()
            self.assertTrue(jar.exists())

        self.assertFalse(cleanup["success"])
        self.assertFalse(cleanup["identity_matched"])
        self.assertTrue(pid_file_preserved)
        kill.assert_not_called()

    def test_recovered_pid_is_forced_and_reports_final_failure(self) -> None:
        """验证恢复 PID 温和停止超时后会强杀，且无法退出时保留明确错误。"""

        successful = backend_process_registry._cleanup_result(
            attempted=True,
            source="pid_file",
            pid=123,
        )
        with (
            patch("app.services.backend_process_registry.os.kill"),
            patch(
                "app.services.backend_process_registry._wait_for_pid_exit",
                side_effect=[False, True],
            ),
            patch("app.services.backend_process_registry._force_kill_pid") as force,
        ):
            backend_process_registry._terminate_recovered_pid(123, successful)

        failed = backend_process_registry._cleanup_result(
            attempted=True,
            source="pid_file",
            pid=456,
        )
        with (
            patch("app.services.backend_process_registry.os.kill"),
            patch(
                "app.services.backend_process_registry._wait_for_pid_exit",
                side_effect=[False, False],
            ),
            patch("app.services.backend_process_registry._force_kill_pid") as failed_force,
        ):
            backend_process_registry._terminate_recovered_pid(456, failed)

        self.assertTrue(successful["success"])
        self.assertTrue(successful["forced"])
        force.assert_called_once_with(123)
        self.assertFalse(failed["success"])
        self.assertTrue(failed["forced"])
        self.assertIn("仍无法确认", failed["error"])
        failed_force.assert_called_once_with(456)

    def test_backend_registry_is_workspace_scoped_and_launch_lock_serializes(self) -> None:
        """验证不同工作区登记互不影响，并且同一工作区启动锁会串行执行。"""

        with tempfile.TemporaryDirectory() as first_directory, tempfile.TemporaryDirectory() as second_directory:
            first_root = Path(first_directory)
            second_root = Path(second_directory)
            process = MagicMock(pid=12345)
            register_backend_process(first_root, process)
            second_cleanup = stop_previous_backend_process(
                workspace=second_root,
                runtime_root=second_root / ".devagentstudio" / "runtime" / "launch",
            )

            entered: list[str] = []
            first_acquired = threading.Event()
            release_first = threading.Event()

            def hold_lock() -> None:
                """持有工作区启动锁，直到测试允许释放。"""

                with backend_launch_lock(first_root):
                    entered.append("first")
                    first_acquired.set()
                    release_first.wait(timeout=1)

            def wait_for_lock() -> None:
                """等待同一工作区启动锁并记录进入顺序。"""

                first_acquired.wait(timeout=1)
                with backend_launch_lock(first_root):
                    entered.append("second")

            with ThreadPoolExecutor(max_workers=2) as executor:
                first_future = executor.submit(hold_lock)
                second_future = executor.submit(wait_for_lock)
                self.assertTrue(first_acquired.wait(timeout=1))
                time.sleep(0.02)
                self.assertEqual(entered, ["first"])
                release_first.set()
                first_future.result(timeout=1)
                second_future.result(timeout=1)

        self.assertTrue(second_cleanup["success"])
        self.assertEqual(second_cleanup["source"], "none")
        self.assertIs(
            backend_process_registry._BACKEND_PROCESSES[
                backend_process_registry._workspace_key(first_root)
            ].process,
            process,
        )
        self.assertEqual(entered, ["first", "second"])

    def test_launch_backend_project_requires_maven_project_and_runtime_tools(self) -> None:
        """验证 backend/pom.xml、mvn 和 java 均为启动前置条件。"""

        with tempfile.TemporaryDirectory() as workspace:
            missing_project = launch_backend_project(workspace)
            backend = Path(workspace) / "backend"
            backend.mkdir()
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            with patch(
                "app.services.backend_project_launcher.shutil.which",
                return_value=None,
            ):
                missing_maven = launch_backend_project(workspace)
            with patch(
                "app.services.backend_project_launcher.shutil.which",
                side_effect=["/usr/bin/mvn", None],
            ):
                missing_java = launch_backend_project(workspace)

        self.assertEqual(missing_project["failed_stage"], "backend_validation")
        self.assertIn("backend/pom.xml", missing_project["message"])
        self.assertIn("mvn", missing_maven["message"])
        self.assertIn("java", missing_java["message"])

    def test_find_backend_project_root_requires_maven_project(self) -> None:
        """验证探测器只识别直属 backend/Backend 下包含 pom.xml 的工程。"""

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            backend = root / "backend"
            backend.mkdir()
            missing_pom = find_backend_project_root(root)
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            detected = find_backend_project_root(root)

        self.assertIsNone(missing_pom)
        self.assertEqual(detected, backend.resolve())

    def test_launch_backend_project_reports_maven_failure_without_starting_java(self) -> None:
        """验证 Maven 构建失败时保存日志且不会启动 Java。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "backend"
            backend.mkdir()
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    return_value="/usr/bin/tool",
                ),
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(
                        returncode=1,
                        stdout="compile output",
                        stderr="compile error",
                    ),
                ),
                patch(
                    "app.services.backend_project_launcher.subprocess.Popen"
                ) as popen,
            ):
                result = launch_backend_project(workspace)

            self.assertEqual(result["failed_stage"], "backend_build")
            self.assertEqual(result["build"]["returncode"], 1)
            self.assertEqual(
                Path(result["build"]["stderr_log"]).read_text(encoding="utf-8"),
                "compile error",
            )
            popen.assert_not_called()

    def test_backend_build_oserror_is_returned_as_structured_failure(self) -> None:
        """验证 Windows mvn.cmd 启动异常会记录证据而不是冒泡终止 Workflow。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "backend"
            backend.mkdir()
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            maven_command = r"C:\Program Files\Maven\bin\mvn.cmd"
            java_command = r"C:\Program Files\Java\bin\java.exe"
            error = FileNotFoundError(2, "系统找不到指定的文件", maven_command)
            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    side_effect=[maven_command, java_command],
                ),
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run",
                    side_effect=error,
                ),
                patch(
                    "app.services.backend_project_launcher.subprocess.Popen"
                ) as popen,
            ):
                result = launch_backend_project(workspace)

            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["failed_stage"], "backend_build")
            self.assertEqual(result["message"], "后端 Maven 构建命令执行失败。")
            self.assertEqual(result["build"]["argv"][0], maven_command)
            self.assertEqual(result["build"]["error"], str(error))
            self.assertEqual(
                Path(result["build"]["stderr_log"]).read_text(encoding="utf-8"),
                str(error),
            )
            popen.assert_not_called()

    def test_launch_backend_project_rejects_missing_or_ambiguous_snapshot_jar(self) -> None:
        """验证 Maven 成功后缺少唯一主 JAR 时仍然不会启动 Java。"""

        with tempfile.TemporaryDirectory() as workspace:
            backend = Path(workspace) / "backend"
            backend.mkdir()
            (backend / "pom.xml").write_text("<project />", encoding="utf-8")
            with (
                patch(
                    "app.services.backend_project_launcher.shutil.which",
                    return_value="/usr/bin/tool",
                ),
                patch(
                    "app.services.backend_project_launcher.workspace_process_registry.run",
                    return_value=SimpleNamespace(returncode=0, stdout="built", stderr=""),
                ),
                patch(
                    "app.services.backend_project_launcher.subprocess.Popen"
                ) as popen,
            ):
                missing = launch_backend_project(workspace)
                target = backend / "target"
                target.mkdir()
                (target / "first-1.0-SNAPSHOT.jar").write_bytes(b"jar")
                (target / "second-1.0-SNAPSHOT.jar").write_bytes(b"jar")
                ambiguous = launch_backend_project(workspace)

        self.assertEqual(missing["failed_stage"], "backend_jar")
        self.assertEqual(missing["jar_candidates"], [])
        self.assertEqual(ambiguous["failed_stage"], "backend_jar")
        self.assertEqual(len(ambiguous["jar_candidates"]), 2)
        popen.assert_not_called()

    def test_snapshot_jar_selection_excludes_auxiliary_jars_and_rejects_ambiguity(self) -> None:
        """验证附属 JAR 被排除，同时多个主 JAR 不会被随意选择。"""

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            primary = target / "app-1.0-SNAPSHOT.jar"
            primary.write_bytes(b"jar")
            for name in (
                "original-app-1.0-SNAPSHOT.jar",
                "app-1.0-SNAPSHOT-sources.jar",
                "app-1.0-SNAPSHOT-javadoc.jar",
                "app-1.0-SNAPSHOT-tests.jar",
            ):
                (target / name).write_bytes(b"jar")

            selected, candidates = _find_backend_jar(target)
            self.assertEqual(selected, primary)
            self.assertEqual(candidates, [primary])

            second = target / "app.jar"
            second.write_bytes(b"jar")
            selected, candidates = _find_backend_jar(target)
            self.assertIsNone(selected)
            self.assertEqual(candidates, [primary, second])
            primary.unlink()
            selected, candidates = _find_backend_jar(target)

        self.assertEqual(selected, second)
        self.assertEqual(candidates, [second])

    def test_backend_readiness_requires_current_application_started_log(self) -> None:
        """启动横幅、端口初始化和历史完成日志均不能替代本轮应用启动完成。"""

        with tempfile.TemporaryDirectory() as directory:
            stdout_log = Path(directory) / "backend.stdout.log"
            stderr_log = Path(directory) / "backend.stderr.log"
            historical = "Started Application in 3.5 seconds (process running for 4)\n"
            stdout_log.write_text(f"{historical}Spring Boot Version 3.5\n", encoding="utf-8")
            stderr_log.write_text("", encoding="utf-8")
            self.assertFalse(
                _backend_logs_are_ready(
                    stdout_log=stdout_log,
                    stdout_offset=len(historical),
                    stderr_log=stderr_log,
                    stderr_offset=0,
                )
            )

            cases = (
                ("Spring Boot Version 3.5\n", False),
                ("ZA21 Version 2.0\n", False),
                ("Started Application\n", False),
                ("Tomcat initialized with port(s): 8080 (http)\n", False),
                ("Tomcat started on port(s): 8080 (http)\n", False),
                ("INFO 123 --- [main] com.example.Application : Started Application in 3.5 seconds (JVM running for 4)\n", True),
                ("INFO Started com.example.Main$Application in 3 seconds (process running for 4)\n", True),
                ("INFO \x1b[32mStarted\x1b[0m Application in 3.5 seconds\n", True),
            )
            for content, expected in cases:
                for output in (stdout_log, stderr_log):
                    with self.subTest(content=content, output=output.name):
                        stdout_log.write_text("", encoding="utf-8")
                        stderr_log.write_text("", encoding="utf-8")
                        output.write_text(content, encoding="utf-8")
                        self.assertEqual(
                            _backend_logs_are_ready(
                                stdout_log=stdout_log, stdout_offset=0,
                                stderr_log=stderr_log, stderr_offset=0,
                            ), expected,
                        )

    def test_backend_startup_failure_overrides_ready_log_before_process_exits(self) -> None:
        """端口冲突等明确失败必须覆盖双流成功信号，无需等待仍存活的进程退出。"""
        failures = (
            "APPLICATION FAILED TO START\n",
            "Application run failed\n",
            "Web server failed to start. Port 8080 was already in use.\n",
            "java.net.BindException: Address already in use\n",
        )
        with tempfile.TemporaryDirectory() as directory:
            stdout_log = Path(directory) / "stdout.log"
            stderr_log = Path(directory) / "stderr.log"
            for failure in failures:
                for failed_output in (stdout_log, stderr_log):
                    with self.subTest(failure=failure, output=failed_output.name):
                        stdout_log.write_text("Started Application in 3.5 seconds\n", encoding="utf-8")
                        stderr_log.write_text("Started Application in 3.5 seconds\n", encoding="utf-8")
                        failed_output.write_text(failure, encoding="utf-8")
                        with patch("app.services.backend_project_launcher.time.sleep") as sleep:
                            ready = _wait_for_backend_ready(
                                SimpleNamespace(poll=lambda: None),
                                stdout_log=stdout_log, stdout_offset=0,
                                stderr_log=stderr_log, stderr_offset=0,
                            )
                        self.assertFalse(ready)
                        sleep.assert_not_called()

            # 旧轮失败也不能污染已通过偏移隔离的新启动。
            stdout_log.write_text(failures[0] + "Started Application in 3.5 seconds\n", encoding="utf-8")
            stderr_log.write_text("", encoding="utf-8")
            self.assertTrue(_backend_logs_are_ready(
                stdout_log=stdout_log, stdout_offset=len(failures[0]),
                stderr_log=stderr_log, stderr_offset=0,
            ))

    def test_backend_readiness_stops_for_exited_process_and_times_out(self) -> None:
        """验证 Java 进程提前退出或未完成启动时不会误报就绪。"""

        fake_process = SimpleNamespace(poll=lambda: 1)
        with tempfile.TemporaryDirectory() as directory:
            stdout_log = Path(directory) / "stdout.log"
            stderr_log = Path(directory) / "stderr.log"
            stdout_log.write_text("Spring Boot Version 3.5\n", encoding="utf-8")
            stderr_log.write_text("", encoding="utf-8")
            exited = _wait_for_backend_ready(
                fake_process,
                stdout_log=stdout_log,
                stdout_offset=0,
                stderr_log=stderr_log,
                stderr_offset=0,
            )
            with patch(
                "app.services.backend_project_launcher.time.monotonic",
                side_effect=[0, 61],
            ):
                timed_out = _wait_for_backend_ready(
                    SimpleNamespace(poll=lambda: None),
                    stdout_log=stdout_log,
                    stdout_offset=len("Spring Boot Version 3.5\n"),
                    stderr_log=stderr_log,
                    stderr_offset=0,
                )

        self.assertFalse(exited)
        self.assertFalse(timed_out)

    def test_stop_backend_project_terminates_process_and_removes_pid_file(self) -> None:
        """验证前端失败回滚会终止本次 Java 进程并清理 PID 文件。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jar = root / "backend-jar" / ("a" * 32) / "app.jar"
            jar.parent.mkdir(parents=True)
            jar.write_bytes(b"jar")
            pid_file = root / BACKEND_PROCESS_FILENAME
            write_backend_process_record(pid_file, pid=12345, jar=jar)
            process = MagicMock(pid=12345)
            process.poll.side_effect = [None, 0, 0]
            launch_result = {"status": "running", "server": {"pid_file": str(pid_file)}}

            cleanup = stop_backend_project(launch_result, process)
            self.assertFalse(pid_file.exists())
            self.assertFalse(jar.exists())

        self.assertTrue(cleanup["terminated"])
        self.assertFalse(cleanup["forced"])
        self.assertEqual(launch_result["status"], "stopped")
        process.terminate.assert_called_once_with()

    def test_process_cleanup_preserves_newer_pid_file(self) -> None:
        """验证旧进程回滚不会删除并发启动后写入的新进程 PID。"""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pid_file = root / BACKEND_PROCESS_FILENAME
            jar = root / "backend-jar" / ("a" * 32) / "app.jar"
            write_backend_process_record(pid_file, pid=222, jar=jar)
            process = MagicMock(pid=111)
            process.poll.return_value = 0
            cleanup = backend_process_registry.terminate_backend_process(
                workspace=root,
                process=process,
                pid_file=pid_file,
            )
            preserved_record = read_backend_process_record(pid_file)

        self.assertTrue(cleanup["success"])
        self.assertTrue(cleanup["pid_file_preserved"])
        self.assertEqual(preserved_record.pid, 222)

    def test_preview_starts_frontend_only_when_backend_project_missing(self) -> None:
        """未识别到后端 Maven 工程时只启动前端，不再读取应用级数据源类型。"""

        frontend_result = {
            "status": "running",
            "preview_url": "http://127.0.0.1:80",
            "server": {"pid": 123},
        }
        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.services.project_launcher.find_backend_project_root",
                    return_value=None,
                ) as find_backend,
                patch("app.services.project_launcher.launch_backend_project") as launch_backend,
                patch(
                    "app.services.project_launcher.launch_frontend_project",
                    return_value=frontend_result,
                ) as launch_frontend,
            ):
                result = launch_project_preview(workspace)

        self.assertEqual(result["status"], "running")
        self.assertIsNone(result["datasource_type"])
        self.assertEqual(result["backend"]["reason"], "backend_project_missing")
        find_backend.assert_called_once()
        launch_backend.assert_not_called()
        launch_frontend.assert_called_once()

    def test_frontend_only_preview_never_launches_existing_backend(self) -> None:
        """工作流显式标记和独立重启读取的正式计划都只启动前端。"""

        for persisted in (False, True):
            with self.subTest(persisted=persisted), tempfile.TemporaryDirectory() as workspace:
                root = Path(workspace).resolve()
                if persisted:
                    plans = root / ".devagentstudio" / "plans"
                    plans.mkdir(parents=True)
                    (plans / "build-task-plan.json").write_text(json.dumps({
                        "confirmation_status": "confirmed",
                        "build_execution_scope": {
                            "type": "page", "targetId": "orders", "frontendOnly": True,
                        },
                    }), encoding="utf-8")
                with (
                    patch(
                        "app.services.project_launcher.find_backend_project_root",
                        return_value=root / "backend",
                    ),
                    patch(
                        "app.services.project_launcher.launch_backend_project",
                        side_effect=AssertionError("仅前端预览不得探测或启动后端"),
                    ) as launch_backend,
                    patch(
                        "app.services.project_launcher.launch_frontend_project",
                        return_value={
                            "status": "running",
                            "preview_url": "http://127.0.0.1:80",
                            "server": {"pid": 123},
                        },
                    ) as launch_frontend,
                ):
                    result = launch_project_preview(
                        root, **({} if persisted else {"frontend_only": True}),
                    )

                self.assertEqual(result["status"], "running")
                self.assertEqual(result["backend"]["status"], "skipped")
                self.assertEqual(result["backend"]["reason"], "frontend_only_scope")
                self.assertIn("跳过后端环境检查", result["backend"]["message"])
                self.assertNotIn("前后端服务均已就绪", result["message"])
                launch_backend.assert_not_called()
                launch_frontend.assert_called_once()

    def test_force_restart_forwards_only_to_standard_frontend_preview(self) -> None:
        """模板验收强制重启前端，但不触及独立 UI Design Runtime。"""

        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch("app.services.project_launcher.find_backend_project_root", return_value=None),
                patch(
                    "app.services.project_launcher.launch_frontend_project",
                    return_value={"status": "running", "message": "前端已就绪。", "preview_url": "http://127.0.0.1:80"},
                ) as frontend,
            ):
                result = launch_project_preview(workspace, force_restart=True)

        self.assertEqual("running", result["status"])
        frontend.assert_called_once_with(Path(workspace).resolve(), force_restart=True)

    def test_project_preview_pins_node_before_starting_backend(self) -> None:
        """后端构建期间切换 Node 时，前端仍收到开始时锁定的身份。"""
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace).resolve()
            (root / "frontend").mkdir()
            (root / "frontend/package.json").write_text('{"scripts":{"dev":"vite"}}', encoding="utf-8")
            with (
                patch("app.services.project_launcher.resolve_frontend_node", return_value=self.node_runtime) as resolve,
                patch("app.services.project_launcher.find_backend_project_root", return_value=root / "backend"),
                patch("app.services.project_launcher.launch_backend_project", return_value={"status": "running"}) as backend,
                patch(
                    "app.services.project_launcher.launch_frontend_project",
                    return_value={"status": "running", "preview_url": "http://127.0.0.1:80"},
                ) as frontend,
            ):
                def assert_node_was_selected(*_args, **_kwargs):
                    """以已经完成的探测作为后端启动的前置条件。"""
                    resolve.assert_called_once_with(root)
                    return backend.return_value

                backend.side_effect = assert_node_was_selected
                result = launch_project_preview(root)
        self.assertEqual(result["status"], "running")
        frontend.assert_called_once_with(root, node_runtime=self.node_runtime)

    def test_restart_validation_adapts_launcher_result_for_changed_layer(self) -> None:
        """旧质量门可消费统一 Launcher 的真实重启结果，不再依赖独立运行时。"""

        with patch(
            "app.services.project_launcher.launch_project_preview",
            return_value={"status": "running", "message": "项目已就绪。"},
        ) as launcher:
            result = run_project_restart_validation(
                {
                    "workspace": "/workspace",
                    "direct_code_change_sets": [{"files": [{"path": "Frontend/src/Page.tsx"}]}],
                }
            )

        self.assertEqual("frontend_project_restart", result["test_results"][0]["id"])
        self.assertTrue(result["test_results"][0]["passed"])
        launcher.assert_called_once_with("/workspace", force_restart=True, on_progress=ANY, frontend_only=False)

    def test_database_preview_starts_backend_then_frontend(self) -> None:
        """Database 在后端工程存在时保持先后端、后前端的启动顺序。"""

        calls: list[str] = []
        backend_process = MagicMock(pid=321)
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace).resolve()
            with (
                patch(
                    "app.services.project_launcher.find_backend_project_root",
                    return_value=root / "backend",
                ),
                patch(
                    "app.services.project_launcher.launch_backend_project",
                    side_effect=lambda _root, **_kwargs: calls.append("backend") or {
                        "status": "running",
                        "_process": backend_process,
                    },
                ),
                patch(
                    "app.services.project_launcher.launch_frontend_project",
                    side_effect=lambda _root: calls.append("frontend") or {
                        "status": "running",
                        "preview_url": "http://127.0.0.1:80",
                    },
                ),
            ):
                result = launch_project_preview(workspace)

        self.assertEqual(result["status"], "running")
        self.assertIsNone(result["datasource_type"])
        self.assertEqual(calls, ["backend", "frontend"])
        self.assertNotIn("_process", result["backend"])

    def test_launch_preview_reports_real_stage_progress(self) -> None:
        """启动进度有序，并将同一个启动身份传给 Workflow 和预览运行时。"""

        events: list[tuple[str, str]] = []
        backend_process = MagicMock(pid=321)
        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.services.project_launcher.find_backend_project_root",
                    return_value=Path(workspace).resolve() / "backend",
                ),
                patch(
                    "app.services.project_launcher.launch_backend_project",
                    return_value={
                        "status": "running",
                        "message": "后端服务已就绪。",
                        "_process": backend_process,
                    },
                ),
                patch(
                    "app.services.project_launcher.launch_frontend_project",
                    return_value={
                        "status": "running",
                        "message": "前端服务已就绪。",
                        "preview_url": "http://127.0.0.1:80",
                    },
                ),
            ):
                result = launch_project_preview(
                    workspace,
                    on_progress=lambda stage, status, _message: events.append(
                        (stage, status)
                    ),
                )
            self.assertTrue(result["attempt_id"])
            self.assertEqual(result["attempt_id"], read_record(workspace)["attemptId"])

        self.assertEqual(result["status"], "running")
        self.assertEqual(
            events,
            [
                ("structure", "running"),
                ("structure", "completed"),
                ("backend", "running"),
                ("backend", "completed"),
                ("frontend", "running"),
                ("frontend", "completed"),
                ("ready", "completed"),
            ],
        )

    def test_preview_rejects_missing_or_disabled_datasource_config(self) -> None:
        """缺少应用级数据源配置时仍按工程结构启动预览（数据源只属于实体设计）。"""

        frontend_result = {
            "status": "running",
            "preview_url": "http://127.0.0.1:80",
            "server": {"pid": 123},
        }
        with tempfile.TemporaryDirectory() as workspace:
            with (
                patch(
                    "app.services.project_launcher.find_backend_project_root",
                    return_value=None,
                ),
                patch("app.services.project_launcher.launch_backend_project") as backend,
                patch(
                    "app.services.project_launcher.launch_frontend_project",
                    return_value=frontend_result,
                ) as frontend,
            ):
                result = launch_project_preview(workspace)
        self.assertEqual(result["status"], "running")
        backend.assert_not_called()
        frontend.assert_called_once()

    def test_launch_project_returns_acceptance_request_after_successful_launch(self) -> None:
        frontend_result = {
            "status": "running",
            "message": "ok",
            "preview_url": "http://127.0.0.1:80",
            "package_json_path": "/workspace/Frontend/package.json",
            "server": {"pid": 123},
        }
        launch_result = {
            **frontend_result,
            "status": "running",
            "backend": {"status": "running", "server": {"pid": 321}},
            "frontend": frontend_result,
            "failed_stage": None,
            "authorization_advisory": {"applicable": True, "status": "needs_attention", "seedReady": False},
        }
        with patch(
            "app.graph.nodes.lifecycle.launch_project_preview",
            return_value=launch_result,
        ) as launcher:
            result = launch_project({"workspace": "/workspace"})

        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(result["preview_url"], "http://127.0.0.1:80")
        self.assertEqual(result["acceptance_request"]["preview_url"], "http://127.0.0.1:80")
        self.assertEqual(result["launch_result"]["backend"]["status"], "running")
        self.assertEqual(result["launch_result"]["frontend"], frontend_result)
        self.assertFalse(result["launch_result"]["authorization_advisory"]["seedReady"])
        launcher.assert_called_once_with(Path("/workspace").resolve(), on_progress=ANY, frontend_only=False)

    def test_launch_project_reports_startup_failure(self) -> None:
        launch_result = {
            "status": "failed",
            "message": "未找到前端 package.json。",
            "backend": {"status": "running"},
            "frontend": {"status": "failed"},
            "failed_stage": "frontend_start",
        }
        with patch(
            "app.graph.nodes.lifecycle.launch_project_preview",
            return_value=launch_result,
        ):
            result = launch_project({"workspace": "/workspace"})

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["launch_result"]["failed_stage"], "frontend_start")
        self.assertIn("项目启动失败", result["acceptance_request"]["message"])
        self.assertEqual(result["preview_url"], "未找到前端 package.json。")
        self.assertEqual(result["launch_result"]["preview_url"], result["preview_url"])
        self.assertEqual(result["acceptance_request"]["preview_url"], result["preview_url"])

    def test_launch_project_does_not_start_frontend_when_backend_fails(self) -> None:
        """验证后端失败时工作流立即终止且不调用前端 launcher。"""

        backend_result = {
            "status": "failed",
            "message": "Maven build failed",
            "failed_stage": "backend_build",
        }
        backend_result["backend"] = backend_result.copy()
        backend_result["frontend"] = None
        with patch(
            "app.graph.nodes.lifecycle.launch_project_preview",
            return_value=backend_result,
        ):
            result = launch_project({"workspace": "/workspace"})

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["launch_result"]["failed_stage"], "backend_build")
        self.assertEqual(result["preview_url"], "Maven build failed")
        self.assertEqual(result["launch_result"]["preview_url"], result["preview_url"])
        self.assertIsNone(result["launch_result"]["frontend"])

    def test_launch_project_starts_frontend_when_backend_is_missing(self) -> None:
        """验证统一启动结果中的纯前端应用正常进入预览验收。"""

        frontend_result = {
            "status": "running",
            "message": "frontend ok",
            "preview_url": "http://127.0.0.1:80",
            "package_json_path": "/workspace/Frontend/package.json",
            "server": {"pid": 123},
        }
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace).resolve()
            launch_result = {
                **frontend_result,
                "status": "running",
                "message": "Static 应用前端项目已启动并就绪。",
                "backend": {"status": "skipped", "reason": "static_frontend_only"},
                "frontend": frontend_result,
                "failed_stage": None,
            }
            with patch(
                "app.graph.nodes.lifecycle.launch_project_preview",
                return_value=launch_result,
            ) as launcher:
                result = launch_project({"workspace": workspace})

        self.assertEqual(result["status"], "requires_user_input")
        self.assertEqual(result["preview_url"], "http://127.0.0.1:80")
        self.assertEqual(result["launch_result"]["backend"]["status"], "skipped")
        self.assertEqual(result["launch_result"]["frontend"], frontend_result)
        self.assertIn("前端项目已启动", result["launch_result"]["message"])
        self.assertNotIn("Java 后端与前端", result["launch_result"]["message"])
        launcher.assert_called_once_with(root, on_progress=ANY, frontend_only=False)

    def test_launch_project_forwards_frontend_only_scope(self) -> None:
        """工作流启动节点把当前页面模式交给统一预览启动器。"""

        with tempfile.TemporaryDirectory() as workspace:
            launch_result = {
                "status": "running",
                "message": "前端已就绪。",
                "preview_url": "http://127.0.0.1:80",
                "package_json_path": None,
                "server": {"pid": 123},
                "frontend": {"status": "running"},
                "backend": {"status": "skipped", "reason": "frontend_only_scope"},
            }
            with patch(
                "app.graph.nodes.lifecycle.launch_project_preview",
                return_value=launch_result,
            ) as launcher:
                result = launch_project({
                    "workspace": workspace,
                    "build_execution_scope": {
                        "type": "page", "targetId": "orders", "frontendOnly": True,
                    },
                })

        self.assertEqual(result["status"], "requires_user_input")
        launcher.assert_called_once_with(
            Path(workspace).resolve(), on_progress=ANY, frontend_only=True,
        )

    def test_launch_project_preserves_code_review_build_state(self) -> None:
        """启动进度快照继续携带审查完成状态和三项构建检查。"""

        launch_result = {
            "status": "running",
            "message": "preview ready",
            "preview_url": "http://127.0.0.1:80",
            "frontend": {"status": "running"},
            "backend": {"status": "running"},
        }
        review_result = {"status": "completed", "issues": [{"id": "CKR6002-1"}]}
        repair_result = {
            "status": "completed",
            "build_checks": [
                {"id": "frontend_install", "status": "passed"},
                {"id": "frontend_build", "status": "passed"},
                {"id": "backend_build", "status": "passed"},
            ],
        }
        with patch(
            "app.graph.nodes.lifecycle.launch_project_preview",
            return_value=launch_result,
        ):
            result = launch_project(
                {
                    "workspace": "/workspace",
                    "code_review_result": review_result,
                    "code_review_repair_status": "completed",
                    "code_review_repair_result": repair_result,
                    "code_review_build_results": list(repair_result["build_checks"]),
                    "code_review_repair_iteration": 1,
                    "code_review_max_repair_iterations": 3,
                }
            )

        self.assertEqual(result["code_review_repair_status"], "completed")
        self.assertEqual(
            [item["id"] for item in result["code_review_repair_result"]["build_checks"]],
            ["frontend_install", "frontend_build", "backend_build"],
        )

    def test_launch_project_does_not_stop_backend_for_frontend_only_failure(self) -> None:
        """验证纯前端启动失败能被 Workflow 正确映射。"""

        frontend_result = {"status": "failed", "message": "frontend failed"}
        with tempfile.TemporaryDirectory() as workspace:
            launch_result = {
                **frontend_result,
                "backend": {"status": "skipped", "reason": "static_frontend_only"},
                "frontend": frontend_result,
                "failed_stage": "frontend_start",
            }
            with patch(
                "app.graph.nodes.lifecycle.launch_project_preview",
                return_value=launch_result,
            ):
                result = launch_project({"workspace": workspace})

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["launch_result"]["failed_stage"], "frontend_start")
        self.assertEqual(result["launch_result"]["backend"]["status"], "skipped")
        self.assertEqual(result["launch_result"]["frontend"], frontend_result)

    def test_acceptance_rejects_implicit_confirmation(self) -> None:
        """缺少结构化验收动作时不能完成交付。"""

        waiting = acceptance({})
        accepted = acceptance({"acceptance_decision": "accepted"})

        # 新契约中验收门面必须先启动项目；无 workspace 时启动失败并结束子图。
        self.assertEqual(waiting["status"], "failed")
        self.assertEqual(accepted["status"], "completed")
        self.assertTrue(accepted["accepted"])


if __name__ == "__main__":
    unittest.main()

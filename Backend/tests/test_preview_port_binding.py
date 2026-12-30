"""预览端口必须来自当前应用启动日志，不能误用其他应用的 HTTP 响应。"""

import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tests.frontend_node_fixture import stub_frontend_node
from app.services.frontend_node_runtime import (
    FRONTEND_NODE_FILE,
    record_frontend_dependencies,
    write_node_record,
)

from app.services.frontend_project_launcher import (
    SERVER_READY_TIMEOUT_SECONDS,
    _dev_server_log_is_ready,
    _dev_server_stderr_is_fatal,
    _loopback_fallback_url,
    _preview_is_ready,
    _resolve_actual_preview_url,
    _resolve_reachable_preview_url,
    _reuse_ready_server,
    _wait_until_ready,
    launch_frontend_project,
)
from app.services.revision_preview import _await_revision_preview_url
from app.services.preview_runtime_state import begin_attempt, finish_attempt, runtime_root, runtime_snapshot


class PreviewPortBindingTests(unittest.TestCase):
    """使用文件与 HTTP 替身重现两个应用分别监听 3000、3001 的场景。"""

    def setUp(self) -> None:
        """创建独立临时工作区，不启动或停止真实预览进程。"""

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.node_runtime = stub_frontend_node(self, "app.services.frontend_project_launcher")
        self.log = self.root / "frontend.stdout.log"
        self.process = SimpleNamespace(poll=lambda: None)

    def test_old_port_response_does_not_beat_current_address_publication(self) -> None:
        """旧项目已响应时仍等待新项目发布 3001，不能提前确认 3000。"""

        self.log.write_text("Port 3000 is in use\nVITE ready in 200 ms\n")

        def publish(_seconds):
            """模拟下一轮轮询前，新进程完成实际地址输出。"""

            self.log.write_text(self.log.read_text() + "➜ Local: http://localhost:3001/\n")

        with patch("app.services.frontend_project_launcher._preview_is_ready", return_value=True) as probe, \
             patch("app.services.frontend_project_launcher.time.monotonic", side_effect=[0, 0, 1]), \
             patch("app.services.frontend_project_launcher.time.sleep", side_effect=publish):
            ready = _wait_until_ready("http://localhost:3000", self.process, stdout_log=self.log)
        self.assertTrue(ready)
        probe.assert_called_once_with("http://localhost:3001")

    def test_previous_log_and_vite_banner_alone_cannot_confirm_new_launch(self) -> None:
        """上轮地址和本轮单独的 Vite 横幅均不能放行，也不探测旧端口。"""

        old = "Local: http://localhost:3000/\n"
        self.log.write_text(old + "VITE ready in 200 ms\n")
        self.assertFalse(_dev_server_log_is_ready(self.log, len(old)))
        with patch("app.services.frontend_project_launcher._preview_is_ready", return_value=True) as probe, \
             patch(
                 "app.services.frontend_project_launcher.time.monotonic",
                 side_effect=[0, 0, SERVER_READY_TIMEOUT_SECONDS + 5],
             ), \
             patch("app.services.frontend_project_launcher.time.sleep"):
            self.assertFalse(_wait_until_ready("http://localhost:3000", self.process, stdout_log=self.log, stdout_offset=len(old)))
        probe.assert_not_called()

    def test_address_resolution_uses_latest_published_address(self) -> None:
        """复用日志有多次地址输出时，取最新地址而不是第一次监听地址。"""

        self.log.write_text("Local: http://localhost:3000/\nLocal: http://localhost:3001/\n")
        self.assertEqual(_resolve_actual_preview_url(self.log, 0, "http://localhost:80"), "http://localhost:3001")

    def test_reuse_probes_owned_process_actual_address(self) -> None:
        """复用受管进程时检查实际地址，死亡 PID 不能借旧项目端口复活。"""

        (self.root / "frontend.pid").write_text("12345")
        self.log.write_text("Local: http://localhost:3001/\n")
        with patch("app.services.frontend_project_launcher._pid_is_running", return_value=True), \
             patch("app.services.frontend_project_launcher._preview_is_ready", return_value=True) as probe:
            write_node_record(
                self.root / FRONTEND_NODE_FILE,
                {"pid": 12345, "nodeRuntime": self.node_runtime.evidence()},
            )
            result = _reuse_ready_server(self.root, "http://localhost:3000", self.node_runtime)
        self.assertEqual(result["preview_url"], "http://localhost:3001")
        probe.assert_called_once_with("http://localhost:3001")
        with patch("app.services.frontend_project_launcher._pid_is_running", return_value=False), \
             patch("app.services.frontend_project_launcher._preview_is_ready") as probe:
            self.assertIsNone(_reuse_ready_server(self.root, "http://localhost:3000", self.node_runtime))
        probe.assert_not_called()

    def test_launcher_returns_reused_actual_address(self) -> None:
        """外层启动结果也使用复用进程地址，不重新返回脚本默认端口。"""

        frontend = self.root / "frontend"
        frontend.mkdir()
        (frontend / "package.json").write_text('{"scripts":{"dev":"vite --port 3000"}}')
        with patch("app.services.frontend_project_launcher._reuse_ready_server", return_value={"preview_url": "http://localhost:3001", "pid": 12345}):
            result = launch_frontend_project(self.root)
        self.assertEqual(result["preview_url"], "http://localhost:3001")

    def test_performance_does_not_replace_running_preview_on_old_node(self) -> None:
        """活着的旧 Node 进程不能被性能检查复用，也不能被该检查停止。"""
        frontend = self.root / "frontend"
        frontend.mkdir()
        (frontend / "package.json").write_text('{"scripts":{"dev":"vite"}}')
        runtime = runtime_root(self.root)
        runtime.mkdir(parents=True)
        (runtime / "frontend.pid").write_text("12345")
        write_node_record(
            runtime / FRONTEND_NODE_FILE,
            {"pid": 12345, "nodeRuntime": {**self.node_runtime.evidence(), "version": "v20.19.0"}},
        )
        with (
            patch("app.services.frontend_project_launcher._pid_is_running", return_value=True),
            patch("app.services.frontend_project_launcher._stop_frontend_process_from_pid_file") as stop,
            patch("app.services.frontend_project_launcher._preview_is_ready") as probe,
        ):
            result = launch_frontend_project(self.root, skip_install=True, preserve_running=True)
        self.assertTrue(result["preserved_running"])
        self.assertIn("重启预览", result["message"])
        stop.assert_not_called()
        probe.assert_not_called()

    def test_runtime_snapshot_corrects_current_process_port(self) -> None:
        """状态读取按存活 PID 的日志校准地址与端口，预览可自动离开旧项目。"""

        begin_attempt(self.root)
        runtime = runtime_root(self.root)
        (runtime / "frontend.pid").write_text("12345")
        (runtime / "frontend.stdout.log").write_text("Local: http://localhost:3001/\n")
        finish_attempt(self.root, {"status": "running", "preview_url": "http://localhost:3000",
            "frontend": {"status": "running", "preview_url": "http://localhost:3000",
                         "server": {"pid": 12345, "port": 3000, "ready": True}}, "backend": {"status": "skipped"}})
        with patch("app.services.preview_runtime_state.pid_is_running", return_value=True), \
             patch("app.services.frontend_project_launcher._preview_is_ready", return_value=True) as probe:
            value = runtime_snapshot(self.root, logs=False)
        self.assertEqual(value["status"], "running")
        self.assertEqual(value["previewUrl"], "http://localhost:3001")
        self.assertEqual(value["frontend"]["url"], "http://localhost:3001")
        self.assertEqual(value["frontend"]["port"], 3001)
        probe.assert_called_once_with("http://localhost:3001")

    def test_ansi_colored_rsbuild_output_is_detected_as_ready(self) -> None:
        """剥离 ANSI 颜色码后能正确提取 Local 地址，并识别 Rsbuild Built in 标志。"""

        self.assertEqual(SERVER_READY_TIMEOUT_SECONDS, 60)
        self.log.write_text(
            "  \x1b[32m➜\x1b[39m Local:    \x1b[36mhttp://localhost:80/\x1b[39m\n",
            encoding="utf-8",
        )
        self.assertTrue(_dev_server_log_is_ready(self.log, 0))
        self.assertEqual(
            _resolve_actual_preview_url(self.log, 0, "http://localhost:3000"),
            "http://localhost:80",
        )

        self.log.write_text("ready   Built in 5.32 s (web)\n", encoding="utf-8")
        self.assertTrue(_dev_server_log_is_ready(self.log, 0))

    def test_stderr_fatal_error_uses_offset_and_distinct_failure_message(self) -> None:
        """仅检查本轮 stderr 致命错误，并在失败文案中区分编译错误与超时。"""

        stderr_log = self.root / "frontend.stderr.log"
        historical = "Error: Cannot find module 'old-pkg'\n"
        stderr_log.write_text(historical + "Warning: normal deprecation\n", encoding="utf-8")
        self.assertTrue(_dev_server_stderr_is_fatal(stderr_log, 0))
        self.assertFalse(_dev_server_stderr_is_fatal(stderr_log, len(historical.encode("utf-8"))))

        frontend = self.root / "frontend"
        frontend.mkdir()
        (frontend / "package.json").write_text('{"scripts":{"start":"cmbjs-scripts dev"}}', encoding="utf-8")
        runtime = runtime_root(self.root)
        runtime.mkdir(parents=True, exist_ok=True)
        record_frontend_dependencies(runtime, frontend.resolve(), self.node_runtime)

        class FakePopen:
            """模拟仍存活但就绪失败的真实 Popen 实例，验证清理调用。"""

            def __init__(self) -> None:
                self.pid = 54321

            def poll(self):
                return None

            def wait(self, timeout=None):
                return 0

            def kill(self):
                return None

        fake_popen = FakePopen()

        def fake_popen_factory(*_args, **kwargs):
            stderr_stream = kwargs.get("stderr")
            if stderr_stream is not None:
                stderr_stream.write(b"Error: Cannot find module 'missing-dep'\n")
                stderr_stream.flush()
            return fake_popen

        with (
            patch("app.services.frontend_node_runtime.shutil.which", return_value="/usr/bin/pnpm"),
            patch(
                "app.services.frontend_project_launcher.subprocess.Popen",
                side_effect=fake_popen_factory,
            ),
            patch(
                "app.services.frontend_project_launcher._terminate_frontend_process",
                return_value={"attempted": True, "success": True, "terminated": True},
            ) as mock_terminate,
        ):
            result = launch_frontend_project(self.root, skip_install=True, force_restart=True)

        self.assertEqual(result["status"], "failed")
        self.assertIn("致命编译或模块解析错误", result["message"])
        self.assertNotIn("健康检查超时", result["message"])
        mock_terminate.assert_called_once()
        self.assertTrue(result["server"]["cleanup"]["terminated"])

    def test_localhost_fallback_switches_preview_url_to_reachable_127_0_0_1(self) -> None:
        """Linux/UOS 下 localhost 连接被重置或走 IPv6 失败时，启动与复用都应回写可达的 127.0.0.1 地址。"""

        self.assertEqual(_loopback_fallback_url("http://localhost:80"), "http://127.0.0.1:80")
        self.assertEqual(_loopback_fallback_url("http://localhost"), "http://127.0.0.1")
        self.assertEqual(_loopback_fallback_url("http://localhost:3000/page/home"), "http://127.0.0.1:3000/page/home")
        self.assertIsNone(_loopback_fallback_url("http://localhost.example.com:80"))
        self.assertIsNone(_loopback_fallback_url("http://127.0.0.1:80"))

        def only_ipv4(url: str) -> bool:
            """模拟仅 127.0.0.1 可连通、localhost 失败的 Linux/UOS 网络环境。"""

            return url.startswith("http://127.0.0.1")

        self.assertEqual(
            _resolve_reachable_preview_url("http://localhost:80", probe=only_ipv4),
            "http://127.0.0.1:80",
        )

        # 1. 新启动：日志打印 Local: http://localhost:80/，最终 preview_url 应落为 http://127.0.0.1:80。
        frontend = self.root / "frontend"
        frontend.mkdir()
        (frontend / "package.json").write_text('{"scripts":{"dev":"rsbuild dev"}}', encoding="utf-8")
        runtime = runtime_root(self.root)
        runtime.mkdir(parents=True, exist_ok=True)
        record_frontend_dependencies(runtime, frontend.resolve(), self.node_runtime)

        class RunningPopen:
            """模拟持续运行并输出 Local: http://localhost:80/ 的前端进程。"""

            def __init__(self) -> None:
                self.pid = 54322

            def poll(self):
                return None

        def fake_popen_factory(*_args, **kwargs):
            stdout_stream = kwargs.get("stdout")
            if stdout_stream is not None:
                stdout_stream.write(b"  Local:    http://localhost:80/\n")
                stdout_stream.flush()
            return RunningPopen()

        with (
            patch("app.services.frontend_node_runtime.shutil.which", return_value="/usr/bin/pnpm"),
            patch("app.services.frontend_project_launcher.subprocess.Popen", side_effect=fake_popen_factory),
            patch("app.services.frontend_project_launcher._preview_is_ready", side_effect=only_ipv4),
        ):
            launched = launch_frontend_project(self.root, skip_install=True, force_restart=True)

        self.assertEqual(launched["status"], "running")
        self.assertEqual(launched["preview_url"], "http://127.0.0.1:80")
        self.assertEqual(launched["server"]["preview_url"], "http://127.0.0.1:80")

        # 2. 复用已运行服务：同样返回 127.0.0.1 地址。
        with (
            patch("app.services.frontend_project_launcher._pid_is_running", return_value=True),
            patch("app.services.frontend_project_launcher._preview_is_ready", side_effect=only_ipv4),
        ):
            reused = _reuse_ready_server(runtime, "http://localhost:80", self.node_runtime)
        self.assertIsNotNone(reused)
        self.assertEqual(reused["preview_url"], "http://127.0.0.1:80")

    def test_runtime_snapshot_and_revision_preview_preserve_127_0_0_1_fallback(self) -> None:
        """状态轮询与历史预览在 localhost 不可达时应收敛并保持 127.0.0.1，不再被日志覆写回 localhost。"""

        def only_ipv4(url: str) -> bool:
            """模拟仅 127.0.0.1 可连通的探测结果。"""

            return url.startswith("http://127.0.0.1")

        begin_attempt(self.root)
        runtime = runtime_root(self.root)
        (runtime / "frontend.pid").write_text("12345", encoding="utf-8")
        (runtime / "frontend.stdout.log").write_text("Local: http://localhost:80/\n", encoding="utf-8")
        finish_attempt(self.root, {
            "status": "running",
            "preview_url": "http://localhost:80",
            "frontend": {
                "status": "running",
                "preview_url": "http://localhost:80",
                "server": {"pid": 12345, "port": 80, "ready": True},
            },
            "backend": {"status": "skipped"},
        })

        # 初始记录为 localhost 时，轮询探测失败后应自动回退并修正为 127.0.0.1。
        with (
            patch("app.services.preview_runtime_state.pid_is_running", return_value=True),
            patch("app.services.frontend_project_launcher._preview_is_ready", side_effect=only_ipv4) as probe,
        ):
            snapshot = runtime_snapshot(self.root, logs=False)
        self.assertEqual(snapshot["status"], "running")
        self.assertEqual(snapshot["previewUrl"], "http://127.0.0.1:80")
        self.assertEqual(snapshot["frontend"]["url"], "http://127.0.0.1:80")
        self.assertEqual(
            [call.args[0] for call in probe.call_args_list],
            ["http://localhost:80", "http://127.0.0.1:80"],
        )

        # 持久化已是 127.0.0.1 时，再次轮询不再反复覆写回 localhost 也不再重复探测 localhost。
        finish_attempt(self.root, {
            "status": "running",
            "preview_url": "http://127.0.0.1:80",
            "frontend": {
                "status": "running",
                "preview_url": "http://127.0.0.1:80",
                "server": {"pid": 12345, "port": 80, "ready": True},
            },
            "backend": {"status": "skipped"},
        })
        with (
            patch("app.services.preview_runtime_state.pid_is_running", return_value=True),
            patch("app.services.frontend_project_launcher._preview_is_ready", side_effect=only_ipv4) as probe,
        ):
            snapshot_again = runtime_snapshot(self.root, logs=False)
        self.assertEqual(snapshot_again["previewUrl"], "http://127.0.0.1:80")
        probe.assert_called_once_with("http://127.0.0.1:80")

        # 历史分支预览同样在 localhost 不可达时返回 127.0.0.1。
        revision_runtime = self.root / "revision-runtime"
        revision_runtime.mkdir()
        (revision_runtime / "frontend.pid").write_text("12345", encoding="utf-8")
        (revision_runtime / "frontend.stdout.log").write_text("Local: http://localhost:3001/\n", encoding="utf-8")
        (revision_runtime / "frontend.stderr.log").write_text("", encoding="utf-8")
        with (
            patch("app.services.revision_preview._running_pids", return_value=[12345]),
            patch("app.services.revision_preview._preview_is_ready", side_effect=only_ipv4),
        ):
            self.assertEqual(_await_revision_preview_url(revision_runtime), "http://127.0.0.1:3001")

    def test_ipv6_first_localhost_refused_forces_fallback_to_127_0_0_1(self) -> None:
        """localhost 优先解析为 ::1 且 ::1 拒绝连接时，即使 urllib 本可静默回退 IPv4 也应切换为 127.0.0.1。"""

        dual_stack_ipv6_first = [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 80, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
        ]

        class OkResponse:
            """模拟返回 HTTP 200 的上下文响应对象。"""

            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class RefusedSocket:
            """模拟直连 ::1 收到 ConnectionRefusedError 的套接字。"""

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def settimeout(self, _timeout: float) -> None:
                return None

            def connect(self, _address) -> None:
                raise ConnectionRefusedError("Connection refused")

        with (
            patch("app.services.frontend_project_launcher.socket.getaddrinfo", return_value=dual_stack_ipv6_first),
            patch("app.services.frontend_project_launcher.socket.socket", return_value=RefusedSocket()),
            patch("app.services.frontend_project_launcher.urlopen", return_value=OkResponse()) as mock_urlopen,
        ):
            self.assertFalse(_preview_is_ready("http://localhost:80"))
            mock_urlopen.assert_not_called()
            self.assertEqual(_resolve_reachable_preview_url("http://localhost:80"), "http://127.0.0.1:80")
            mock_urlopen.assert_called_once_with("http://127.0.0.1:80", timeout=2)

        class ConnectedSocket(RefusedSocket):
            """模拟 ::1 已正常监听、直连成功的套接字。"""

            def connect(self, _address) -> None:
                return None

        with (
            patch("app.services.frontend_project_launcher.socket.getaddrinfo", return_value=dual_stack_ipv6_first),
            patch("app.services.frontend_project_launcher.socket.socket", return_value=ConnectedSocket()),
            patch("app.services.frontend_project_launcher.urlopen", return_value=OkResponse()) as mock_urlopen,
        ):
            self.assertEqual(_resolve_reachable_preview_url("http://localhost:80"), "http://localhost:80")
            mock_urlopen.assert_called_once_with("http://localhost:80", timeout=2)

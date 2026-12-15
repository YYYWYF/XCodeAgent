"""验证统一管道的输出、快照和故障隔离。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import httpx

from app.observability import telemetry
from app.observability.telemetry_pipeline import TelemetryPipeline
from app.observability.telemetry_sinks import HttpSink, LocalSink


class TelemetryPipelineTests(unittest.TestCase):
    """覆盖 OFF、LOCAL、HTTP 和异常输出边界。"""

    def test_off_and_legacy_precedence(self):
        """OFF 不触碰输入或创建管道，旧 URL 仅在 MODE 缺失时生效。"""
        with patch.object(telemetry, "_pipeline", None), patch.dict(
            "os.environ", {"DEVAGENTSTUDIO_TELEMETRY_URL": "https://example.test"}, clear=True,
        ):
            self.assertEqual(telemetry.mode(), "http")
            with patch.dict("os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_MODE": "off"}):
                telemetry.publish(object())
                self.assertIsNone(telemetry._pipeline)

    def test_local_and_invalid_record(self):
        """LOCAL 写入冻结后的嵌套记录，坏记录独立计数。"""
        with TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_EXPERIMENT": "baseline"},
        ):
            root = Path(tmp)
            project_a = root / "项目 A"
            project_b = root / "项目 B"
            blocked = root / "blocked"
            for project in (project_a, project_b, blocked):
                (project / ".devagentstudio").mkdir(parents=True)
            (blocked / ".devagentstudio" / "observability").touch()
            (project_b / ".devagentstudio" / "application-lifecycle.json").write_text(
                '{"application":{"id":"b"}}', encoding="utf-8",
            )

            pipeline = TelemetryPipeline(LocalSink())
            record = {"identity": {"project_id": "a"}, "data": {"duration_ms": None}}
            pipeline.submit(record, "execution_trace", workspace=str(project_a))
            record["identity"]["project_id"] = "changed"
            pipeline.submit({"data": {"unexpected": "invalid"}}, "execution_trace", workspace=str(project_a))
            pipeline.submit({"data": {"run_name": "\ud800"}}, "execution_trace", workspace=str(project_a))
            pipeline.submit({}, "telemetry_event", workspace=str(blocked))
            pipeline.submit({}, "telemetry_event")
            pipeline.submit({}, "telemetry_event", workspace=str(project_b), expected_project_id="wrong")
            pipeline.submit({"identity": {"project_id": "b"}}, "telemetry_event",
                            workspace=str(project_b), expected_project_id="b")
            pipeline.close(2)

            for project, expected in ((project_a, "a"), (project_b, "b")):
                directory = project / ".devagentstudio" / "observability" / "baseline"
                saved = json.loads(next(directory.glob("events-*.jsonl")).read_text(encoding="utf-8"))
                self.assertEqual(saved["identity"]["project_id"], expected)
                self.assertNotIn("workspaceRoot", saved)
            self.assertEqual(len(list(root.rglob("*.jsonl"))), 2)
            counts = pipeline.diagnostics()
            self.assertEqual(counts["written"], 2)
            self.assertEqual(counts["validation_failed"], 2)
            self.assertEqual(counts["project_resolution_failed"], 2)
            self.assertEqual(counts["local_write_failed"], 1)

    def test_redirected_log_directory_is_rejected(self):
        """日志目录指向别的项目时拒绝写入，保护正常项目的批次。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata = root / "project" / ".devagentstudio"
            metadata.mkdir(parents=True)
            other = root / "other"
            other.mkdir()
            try:
                (metadata / "observability").symlink_to(other, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("当前环境不支持创建目录符号链接")
            pipeline = TelemetryPipeline(LocalSink())
            pipeline.submit({}, "telemetry_event", workspace=str(metadata.parent))
            pipeline.close(2)
            self.assertFalse(list(other.iterdir()))
            self.assertEqual(pipeline.diagnostics()["local_write_failed"], 1)

    def test_http_mock(self):
        """HTTP 发送既有批次协议并分类非 2xx 状态。"""
        client = httpx.Client
        for status in (200, 400, 503):
            with self.subTest(status=status):
                requests = []

                def respond(request):
                    """读取真实 HTTP 客户端构造的请求并返回模拟状态。"""
                    self.assertEqual(request.method, "POST")
                    requests.append(json.loads(request.content))
                    return httpx.Response(status)

                with patch.dict("os.environ", {
                    "DEVAGENTSTUDIO_OBSERVABILITY_MODE": "http",
                    "DEVAGENTSTUDIO_OBSERVABILITY_URL": "https://example.test/batches",
                }), patch.object(httpx, "Client", side_effect=lambda **kw: client(
                    transport=httpx.MockTransport(respond), **kw,
                )):
                    pipeline = TelemetryPipeline(HttpSink())
                    pipeline.submit({"data": {"duration_ms": None}}, "execution_trace")
                    pipeline.close(2)
                self.assertEqual(requests[0]["schemaVersion"], 1)
                self.assertEqual(requests[0]["records"][0]["data"], {"durationMs": None})
                self.assertEqual(pipeline.diagnostics()["sent" if status == 200 else "http_failed"], 1)

    def test_queue_full_and_bounded_shutdown(self):
        """阻塞的 Sink 无法阻塞业务提交或停机。"""
        started = threading.Event()
        release = threading.Event()

        class BlockingSink:
            success = "written"

            def write(self, records):
                """模拟不可及时返回的 I/O。"""
                started.set()
                release.wait(3)

        pipeline = TelemetryPipeline(BlockingSink(), capacity=1)
        try:
            pipeline.submit({}, "execution_trace")
            self.assertTrue(started.wait(1))
            pipeline.submit({}, "execution_trace")
            pipeline.submit({}, "execution_trace")
            pipeline.close(0)
            self.assertTrue(pipeline.worker.is_alive())
            self.assertEqual(pipeline.diagnostics()["dropped"], 1)
        finally:
            release.set()
            pipeline.close(2)
        self.assertEqual(pipeline.diagnostics()["pending"], 0)


class TelemetryProtocolTests(unittest.TestCase):
    """验证前端已有的 AG-UI 提交入口。"""

    def test_ag_ui_lifecycle(self):
        """有效与无效记录均有完整生命周期，坏字段或原文不回显。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.routes.telemetry import telemetry_router

        app = FastAPI()
        app.include_router(telemetry_router)
        with TestClient(app) as client, patch.object(telemetry, "publish") as publish:
            for record in ({}, {"unsupported": "private-content"}):
                response = client.post("/telemetry/run", headers={"accept": "text/event-stream"}, json={
                    "runId": "run", "threadId": "thread",
                    "forwardedProps": {"telemetry": {"action": "emit_trace", "record": record, "workspaceRoot": "/example/project"}},
                })
                self.assertEqual(response.status_code, 200)
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                self.assertEqual(events[0]["type"], "RUN_STARTED")
                self.assertEqual(events[-1]["type"], "RUN_FINISHED")
                self.assertTrue(any(event["type"] == "TEXT_MESSAGE_CONTENT" for event in events))
                self.assertTrue(any(event["type"] == "STATE_SNAPSHOT" for event in events))
                custom = next(event for event in events if event["type"] == "CUSTOM")
                self.assertEqual(custom["value"]["status"], "failed" if record else "completed")
                self.assertNotIn("private-content", response.text)
            publish.assert_called_once()
            self.assertEqual(publish.call_args.kwargs,
                             {"workspace": "/example/project", "expected_project_id": ""})

    def test_ag_ui_routes_to_project_lifecycle(self):
        """从独立 AG-UI 入口到真实项目文件，校验合法归属和错误归属。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.routes.telemetry import telemetry_router

        app = FastAPI()
        app.include_router(telemetry_router)
        with TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_MODE": "local"},
        ), TestClient(app) as client:
            root = Path(tmp)
            metadata = root / ".devagentstudio"
            metadata.mkdir()
            (metadata / "application-lifecycle.json").write_text(
                '{"application":{"id":"project"}}', encoding="utf-8",
            )
            pipeline = TelemetryPipeline(LocalSink())
            with patch.object(telemetry, "_pipeline", pipeline):
                try:
                    for project_id in ("other", "project"):
                        response = client.post("/telemetry/run", json={
                            "runId": "run", "threadId": "thread",
                            "forwardedProps": {"telemetry": {
                                "action": "emit_event", "workspaceRoot": tmp,
                                "record": {"identity": {"project_id": project_id}},
                            }},
                        })
                        self.assertEqual(response.status_code, 200)
                finally:
                    pipeline.close(2)
            output = next((metadata / "observability").glob("*/*.jsonl"))
            row = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(row["identity"]["project_id"], "project")
            self.assertNotIn(tmp, json.dumps(row))
            self.assertEqual(pipeline.diagnostics()["project_resolution_failed"], 1)


class ModelTimingPipelineTests(unittest.TestCase):
    """首耗时字段沿既有验证和本地/上传协议完整保留。"""

    def test_timing_fields_local_http_and_missing(self):
        """本地保留 snake_case，HTTP 保留 camelCase，旧记录不补虚假零。"""
        from app.observability.telemetry_models import ExecutionTraceRecord
        model = {"ttft_ms": 2, "output_duration_ms": 8}
        with TemporaryDirectory() as tmp:
            (Path(tmp) / ".devagentstudio").mkdir()
            pipeline = TelemetryPipeline(LocalSink())
            pipeline.submit({"data": {"span_kind": "model", "duration_ms": 10, "model": model}},
                            "execution_trace", workspace=tmp)
            pipeline.close(2)
            saved = json.loads(next(Path(tmp).glob(".devagentstudio/observability/*/*.jsonl")).read_text(encoding="utf-8"))
            self.assertEqual(saved["data"]["model"], model)
            ExecutionTraceRecord.model_validate(saved)
            self.assertEqual(pipeline.diagnostics()["written"], 1)
        requests = []
        client = httpx.Client

        def respond(request):
            """捕获既有 HTTP sink 的真实序列化结果，不访问外网。"""
            requests.append(json.loads(request.content))
            return httpx.Response(200)

        with patch.dict("os.environ", {"DEVAGENTSTUDIO_OBSERVABILITY_MODE": "http",
                                       "DEVAGENTSTUDIO_OBSERVABILITY_URL": "https://example.test/batches"}), patch.object(
            httpx, "Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
        ):
            pipeline = TelemetryPipeline(HttpSink())
            pipeline.submit({"data": {"duration_ms": 10, "model": model}}, "execution_trace")
            pipeline.submit({"data": {"duration_ms": 10, "model": {"name": "old"}}}, "execution_trace")
            pipeline.close(2)
        self.assertEqual(requests[0]["records"][0]["data"]["model"], {"ttftMs": 2, "outputDurationMs": 8})
        self.assertNotIn("ttftMs", requests[0]["records"][1]["data"]["model"])

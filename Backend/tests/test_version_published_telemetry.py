"""验证工作台通过既有 AG-UI 接口提交版本事件后发给 Ops 的 HTTP 批次。"""

import json
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.observability import telemetry
from app.observability.telemetry_pipeline import TelemetryPipeline
from app.observability.telemetry_sinks import HttpSink
from app.routes.telemetry import telemetry_router


class VersionTelemetryTests(TestCase):
    """采用真实事件校验和批次序列化，仅替换外部 HTTP 传输。"""

    def test_version_events_http_payloads(self):
        """验证四类事件各自的字段、顺序及身份，覆盖超过 32 位整数范围的版本耗时。"""
        app = FastAPI()
        app.include_router(telemetry_router)
        cases = [
            ("application_version_created", {}, []),
            ("page_completed", {"completed_page_count": 2, "new_page_count": 1},
             [("completedPageCount", 2), ("newPageCount", 1)]),
            ("api_completed", {"completed_api_count": 3, "new_api_count": 0},
             [("completedApiCount", 3), ("newApiCount", 0)]),
            ("version_published", {"version_duration_ms": 2592000000}, [("versionDurationMs", 2592000000)]),
        ]
        requests = []
        client = httpx.Client

        def receive(request):
            """收集发往模拟 Ops 的实际请求。"""
            requests.append(request)
            return httpx.Response(204)

        sink = HttpSink()
        sink.url = "https://ops.invalid/event/dispatch"
        sink.legacy = False
        with (
            TestClient(app) as browser,
            patch.object(telemetry, "mode", return_value="http"),
            patch("app.services.user_context.current_user", return_value=("test-user", "测试")),
            patch.object(httpx, "Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(receive), **kw)),
            patch.object(telemetry, "_pipeline", TelemetryPipeline(sink)) as pipeline,
        ):
            try:
                for name, fields, _ in cases:
                    record = {
                        "record_id": f"{name}:app1:v1_1",
                        "producer": {"source": "frontend"},
                        "identity": {"project_id": "app1"},
                        "data": {"event_name": name, "payload": {"version_key": "v1_1", **fields}},
                    }
                    response = browser.post("/telemetry/run", headers={"accept": "text/event-stream"}, json={
                        "threadId": "thread", "runId": name,
                        "forwardedProps": {"telemetry": {
                            "action": "emit_event", "workspaceRoot": "/example/project", "record": record,
                        }},
                    })
                    self.assertEqual(response.status_code, 200)
            finally:
                pipeline.close(3)

        events = []
        for request in requests:
            self.assertEqual((request.method, str(request.url)), ("POST", sink.url))
            batch = json.loads(request.content)
            self.assertEqual(batch["schemaVersion"], 1)
            events.extend(batch["records"])
        self.assertEqual(len(events), len(cases))
        for event, (name, _, expected) in zip(events, cases):
            self.assertEqual(event["recordId"], f"{name}:app1:v1_1")
            self.assertEqual(event["type"], "telemetry_event")
            self.assertEqual(event["producer"]["source"], "frontend")
            self.assertEqual(event["identity"], {"projectId": "app1", "userId": "test-user"})
            self.assertEqual(event["data"]["eventName"], name)
            self.assertEqual(list(event["data"]["payload"].items()), [("versionKey", "v1_1"), *expected])

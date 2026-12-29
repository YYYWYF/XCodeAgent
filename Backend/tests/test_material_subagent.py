"""公司内部 dev-subagent 多模态网关及开关配置的全链路回归测试（纯 Mock，无真实网络请求）。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import unittest
import zipfile
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from langchain_core.messages import AIMessageChunk
from PIL import Image

from app.config import Settings
from app.main import health
from app.protocols.requirement_materials import build_requirement_material_stream
from app.services.material_recognition import (
    ImageRecognitionRequest,
    MaterialRecognitionError,
    recognize_requirement_image,
    recognize_requirement_images,
)
from app.services.material_subagent_client import (
    IMAGE_SCENE_TYPE,
    MaterialSubagentCancelled,
    MaterialSubagentClient,
    MaterialSubagentError,
    make_file_key,
)
from app.services.requirement_document_parser import MaterialFileRequest
from app.services.requirement_document_recognition import (
    DocumentRecognitionError,
    recognize_requirement_file,
)
from app.services.requirement_material_matching import _resolve_matching_settings
from app.services.requirement_material_merge import (
    RequirementMaterialMergeItem,
    RequirementMaterialMergeRequest,
    merge_requirement_materials,
)
from app.services.ui_design_generator import UiDesignStreamCancelled, generate_page_react_code


def _png_bytes(width: int = 320, height: int = 240, color: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    """生成用于单测的内存 PNG 字节，不依赖磁盘文件。"""
    with Image.new("RGB", (width, height), color) as image:
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()


def _image_request(width: int = 320, height: int = 240, color: tuple[int, int, int] = (200, 30, 30)) -> ImageRecognitionRequest:
    """构造单张 PNG 截图请求对象。"""
    raw = _png_bytes(width, height, color)
    return ImageRecognitionRequest(mediaType="image/png", data=base64.b64encode(raw).decode("ascii"))


def _docx_bytes() -> bytes:
    """构造最小合法 DOCX 内存字节，满足静态解析与 VQA 请求双重校验。"""
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>月度排期评审需求正文</w:t></w:r></w:p></w:body></w:document>'
    ).encode("utf-8")
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def _sse_response(frames: list[dict]) -> httpx.Response:
    """把多帧 JSON 编码为网关契约要求的 `text/event-stream` SSE 响应。"""
    body = "".join(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n" for frame in frames).encode("utf-8")
    return httpx.Response(200, content=body, headers={"content-type": "text/event-stream; charset=utf-8"})


def _valid_image_candidate_json() -> str:
    """构造符合 ScreenshotRecognitionResult 严格 Schema 的完整候选 JSON。"""
    return json.dumps({
        "pageName": "月度排期评审台",
        "observations": "页面展示团队与研发人员的月度排期时间线与筛选栏。",
        "visualNotes": "顶部汇总指标卡，中部按团队分组的甘特时间线，右侧详情抽屉。",
        "recognition": {
            "version": "0.1.0", "status": "draft", "generated_at": "2026-12-28T00:00:00Z",
            "app_info": {
                "name": "研发需求排期评审台", "summary": "集中展示月度排期与变更试算",
                "target": "PC", "menu_enabled": True, "route_root_path": "/page",
            },
            "user_roles": [],
            "feature_modules": [
                {"id": "schedule_board", "name": "月度排期总表", "description": "排期展示", "priority": "must"}
            ],
            "pages": [{
                "pageId": "board_page", "name": "月度排期评审台", "path": "/page/board",
                "module_id": "schedule_board", "description": "按团队展示排期",
                "visible_information": ["汇总指标", "排期时间线"], "visible_controls": ["筛选", "自动顺排"],
            }],
            "entities": [], "business_flows": [],
            "authorization_requirements": {"enabled": False, "restrictedPages": [], "restrictedOperations": []},
            "acceptance_criteria": ["展示团队月度排期"], "clarification_questions": [],
            "unresolved_requirement_dimensions": [], "agent_note": "截图 1：排期总表。",
        },
    }, ensure_ascii=False)


def _valid_doc_result_json() -> str:
    """构造符合文档识别严格 Schema 的 JSON 字符串。"""
    return json.dumps({
        "observations": "文档明确说明了排期总表、变更影响试算和确认回写流程。",
        "visualNotes": "顶部六项汇总指标卡，底部警告面板。",
        "issues": [],
        "facts": [{"text": "排期变更须先试算后确认回写", "source": "段落 1"}],
        "inferences": [],
        "questions": [],
    }, ensure_ascii=False)


def _subagent_settings(**overrides) -> Settings:
    """构造启用公司内部多模态网关（搭配主转发模型）的 Settings。"""
    base = dict(
        model_transport="transmit",
        model_transmit_url="http://transmit.invalid:8100",
        model_transmit_token="transmit-secret",
        model_transmit_spaid="spaid-01",
        material_model_transport="subagent",
        material_subagent_url="http://subagent.invalid/dev-subagent",
        material_subagent_token="test-aicode-token-abc+123/xyz=",
        material_subagent_sap_id="public",
        material_subagent_trust_env=False,
        material_subagent_vqa_scene_type="vqa",
    )
    base.update(overrides)
    return Settings(**base)


class _FakeAsyncChatModel:
    """仅支持 astream 的极简主聊天模型替身，验证纯文本链路路由与内容聚合。"""

    def __init__(self, responses: list[str]) -> None:
        """按调用顺序依次吐出文本分片。"""
        self._responses = list(responses)
        self.calls: list[list] = []

    async def astream(self, messages):
        """异步产出单个 AIMessageChunk 并附带正常 finish_reason。"""
        self.calls.append(messages)
        text = self._responses.pop(0)
        yield AIMessageChunk(content=text, response_metadata={"finish_reason": "stop"})


class MaterialSubagentConfigTests(unittest.TestCase):
    """验证 MATERIAL_MODEL_TRANSPORT 开关、参数校验及 /health 元数据边界。"""

    def test_default_transport_keeps_direct_behavior(self) -> None:
        """未打开开关时保持 direct 模式，不读取也不要求 subagent 配置。"""
        direct = Settings(
            model_provider="openai",
            model_base_url="https://direct.invalid/v1",
            model_api_key="direct-key",
            model_name="vision-model",
        )
        resolved = direct.for_material_model()
        self.assertEqual(resolved.material_model_transport, "direct")
        self.assertEqual(resolved.model_api_key, "direct-key")

    def test_invalid_transport_is_rejected(self) -> None:
        """非法 MATERIAL_MODEL_TRANSPORT 值必须显式报错，不得静默回退。"""
        with self.assertRaisesRegex(ValueError, "MATERIAL_MODEL_TRANSPORT"):
            Settings(material_model_transport="unknown").for_material_model()

    def test_subagent_settings_validate_url_token_and_preserve_primary_model(self) -> None:
        """subagent 模式校验网关地址与 Token，不要求直连密钥，且保留主转发模型字段。"""
        active = _subagent_settings().for_material_model()
        self.assertEqual(active.material_model_transport, "subagent")
        self.assertEqual(active.material_subagent_url, "http://subagent.invalid/dev-subagent")
        self.assertEqual(active.model_transport, "transmit")
        self.assertEqual(active.model_transmit_url, "http://transmit.invalid:8100")

        # 未填 sap_id 时继承 model_transmit_spaid，均空时落回 public。
        inherited = _subagent_settings(material_subagent_sap_id="").for_material_model()
        self.assertEqual(inherited.material_subagent_sap_id, "spaid-01")
        defaulted = _subagent_settings(material_subagent_sap_id="", model_transmit_spaid="").for_material_model()
        self.assertEqual(defaulted.material_subagent_sap_id, "public")

        with self.assertRaisesRegex(ValueError, "MATERIAL_SUBAGENT_URL"):
            _subagent_settings(material_subagent_url="http://user:pass@subagent.invalid").for_material_model()
        for bad_token in ("", "   ", "abc;evil=1", "abc\ndef"):
            with self.subTest(bad_token=bad_token), self.assertRaisesRegex(ValueError, "MATERIAL_SUBAGENT_TOKEN"):
                _subagent_settings(material_subagent_token=bad_token).for_material_model()

    def test_from_env_switch_controls_subagent_loading(self) -> None:
        """环境变量开关关闭时忽略 subagent 变量，开启时加载对应连接参数。"""
        base_env = {
            "MODEL_TRANSPORT": "transmit",
            "MODEL_TRANSMIT_URL": "http://transmit.invalid:8100",
            "MATERIAL_MODEL_TRANSPORT": "subagent",
            "MATERIAL_SUBAGENT_URL": "http://subagent.invalid/dev-subagent/",
            "MATERIAL_SUBAGENT_TOKEN": "tok-123",
            "MATERIAL_SUBAGENT_SAP_ID": "sap-99",
            "MATERIAL_SUBAGENT_TRUST_ENV": "true",
        }
        with patch.dict(os.environ, base_env, clear=False):
            loaded = Settings.from_env()
        self.assertEqual(loaded.material_model_transport, "subagent")
        self.assertEqual(loaded.material_subagent_url, "http://subagent.invalid/dev-subagent")
        self.assertEqual(loaded.material_subagent_token, "tok-123")
        self.assertEqual(loaded.material_subagent_sap_id, "sap-99")
        self.assertTrue(loaded.material_subagent_trust_env)

    def test_health_publishes_material_subagent_metadata_without_leaking_token(self) -> None:
        """/health 仅公开材料接入模式和端点路径，绝不泄漏 Cookie Token。"""
        subagent = _subagent_settings()
        with patch("app.main.settings", subagent):
            payload = asyncio.run(health())
        self.assertEqual(payload["material_model_transport"], "subagent")
        self.assertEqual(payload["material_subagent"]["imageEndpoint"], "/model/multi-modal/stream")
        self.assertEqual(payload["material_subagent"]["documentEndpoints"]["docx"], "/model/vqa/docx/stream")
        self.assertNotIn(subagent.material_subagent_token, json.dumps(payload))


class MaterialSubagentClientTests(unittest.IsolatedAsyncioTestCase):
    """验证 dev-subagent HTTP/SSE 协议契约、鉴权头、幂等上传与错误码分类。"""

    async def test_image_upload_then_stream_contract(self) -> None:
        """exists=false 时按 input_{md5}.png 上传并携带 cookie 鉴权流式读取图片理解结果。"""
        raw = _png_bytes()
        expected_key = f"input_{hashlib.md5(raw, usedforsecurity=False).hexdigest()}.png"
        self.assertEqual(make_file_key(raw, "PNG"), expected_key)
        seen: list[tuple[str, dict[str, str], bytes]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path, dict(request.headers), request.read()))
            self.assertEqual(request.headers.get("cookie"), "x-aicode-token=tok+abc/=")
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("x-aicode-authorization", request.headers)
            self.assertNotIn("x-ai-token", request.headers)
            if request.url.path.endswith("/file/exists"):
                body = json.loads(seen[-1][2])
                self.assertEqual(body, {"file_key": expected_key, "scene_type": IMAGE_SCENE_TYPE})
                return httpx.Response(200, json={"returnCode": "SUC0000", "errorMsg": None, "body": {"exist_status": False}})
            if request.url.path.endswith("/file/upload"):
                multipart = seen[-1][2].decode("latin1")
                self.assertIn(f'name="custom_name"\r\n\r\n{expected_key}', multipart)
                self.assertIn(f'name="scene_type"\r\n\r\n{IMAGE_SCENE_TYPE}', multipart)
                return httpx.Response(200, json={"returnCode": "SUC0000", "errorMsg": None, "body": None})
            if request.url.path.endswith("/model/multi-modal/stream"):
                body = json.loads(seen[-1][2])
                self.assertEqual(body, {
                    "uuid": "sess-img-1", "file_key": expected_key,
                    "user_input": "描述颜色", "sap_id": "public",
                })
                return _sse_response([
                    {"type": "token", "content": "图片为"},
                    {"type": "token", "content": "纯红色。"},
                    {"type": "done"},
                ])
            raise AssertionError(f"Unexpected path: {request.url.path}")

        client = MaterialSubagentClient(
            base_url="http://subagent.invalid/dev-subagent",
            token="tok+abc/=",
            transport=httpx.MockTransport(handler),
        )
        text = await client.astream_image(raw, "png", "image/png", "描述颜色", uuid="sess-img-1")
        self.assertEqual(text, "图片为纯红色。")
        self.assertEqual([item[0] for item in seen], [
            "/dev-subagent/file/exists",
            "/dev-subagent/file/upload",
            "/dev-subagent/model/multi-modal/stream",
        ])

    async def test_image_exists_true_skips_upload(self) -> None:
        """OSS 已存在相同 MD5 文件时跳过 `/file/upload`，直接进入流式理解。"""
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path.endswith("/file/exists"):
                return httpx.Response(200, json={"returnCode": "SUC0000", "errorMsg": None, "body": {"exist_status": True}})
            if request.url.path.endswith("/model/multi-modal/stream"):
                return _sse_response([{"type": "token", "content": "复用成功"}, {"type": "done"}])
            raise AssertionError(f"Should not call {request.url.path}")

        client = MaterialSubagentClient(
            base_url="http://subagent.invalid/dev-subagent",
            token="tok-ok",
            transport=httpx.MockTransport(handler),
        )
        result = await client.astream_image(_png_bytes(), "png", "image/png", "hello")
        self.assertEqual(result, "复用成功")
        self.assertEqual(paths, ["/dev-subagent/file/exists", "/dev-subagent/model/multi-modal/stream"])

    async def test_vqa_document_endpoints_prefixes_and_answer_priority(self) -> None:
        """PDF/DOCX/PPTX 严格使用 `data:{ext};base64,` 前缀，并按 done > final > token 取答案。"""
        for doc_type, expected_prefix in (
            ("pdf", "data:pdf;base64,"),
            ("docx", "data:docx;base64,"),
            ("pptx", "data:pptx;base64,"),
        ):
            captured_payload: dict = {}
            observed_events: list[str] = []

            def handler(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/file/exists"):
                    return httpx.Response(200, json={"returnCode": "SUC0000", "errorMsg": None, "body": {"exist_status": True}})
                if request.url.path.endswith(f"/model/vqa/{doc_type}/stream"):
                    captured_payload.update(json.loads(request.read()))
                    return _sse_response([
                        {"type": "tool", "tool_call_id": "tc-1", "content": {"hit": 1}},
                        {"type": "token", "content": "中间流式文本"},
                        {"type": "final", "answer": "final 答案", "reason": "ok"},
                        {"type": "done", "answer": f"{doc_type} 最终答案"},
                    ])
                raise AssertionError(f"Unexpected path: {request.url.path}")

            client = MaterialSubagentClient(
                base_url="http://subagent.invalid/dev-subagent",
                token="tok-vqa",
                transport=httpx.MockTransport(handler),
            )
            answer = await client.astream_document(
                b"sample-doc-bytes", doc_type, "application/octet-stream", "总结核心结论",
                session_id="sess-vqa", system_prompt="系统规则",
                on_event=lambda kind, _v: observed_events.append(kind),
            )
            self.assertEqual(answer, f"{doc_type} 最终答案")
            self.assertEqual(captured_payload["session_id"], "sess-vqa")
            self.assertEqual(captured_payload["system_prompt"], "系统规则")
            self.assertTrue(captured_payload["file_key"].endswith(f".{doc_type}"))
            data_url = captured_payload["messages"][0]["content"][0]["image_url"]["url"]
            self.assertTrue(data_url.startswith(expected_prefix))
            self.assertEqual(observed_events, ["connected", "tool", "token", "final", "done"])

    async def test_error_codes_redirect_and_incomplete_stream_classification(self) -> None:
        """网关错误码、重定向和未收 done 帧按精确重试策略分类，不泄漏 Token 或上游地址。"""
        cases = (
            ("XCDAG02", False, "unauthorized"),
            ("XCDAG03", False, "unauthorized"),
            ("XCDZB90", False, "request_rejected"),
            ("XCDZB17", True, "upstream_unavailable"),
        )
        for code, expected_retryable, expected_category in cases:
            def handler(request: httpx.Request, error_code: str = code) -> httpx.Response:
                if request.url.path.endswith("/file/exists"):
                    return httpx.Response(200, json={"returnCode": "SUC0000", "errorMsg": None, "body": {"exist_status": True}})
                return _sse_response([{"type": "error", "returnCode": error_code, "message": "raw secret detail"}])

            client = MaterialSubagentClient(
                base_url="http://subagent.invalid/dev-subagent",
                token="super-secret-token",
                transport=httpx.MockTransport(handler),
            )
            with self.subTest(code=code), self.assertRaises(MaterialSubagentError) as ctx:
                await client.astream_image(_png_bytes(), "png", "image/png", "test")
            self.assertEqual(ctx.exception.retryable, expected_retryable)
            self.assertEqual(ctx.exception.category, expected_category)
            self.assertNotIn("super-secret-token", str(ctx.exception))
            self.assertNotIn("raw secret detail", str(ctx.exception))

        # 重定向禁止自动跟随，避免泄漏 Cookie。
        urls: list[str] = []

        def redirect_handler(request: httpx.Request) -> httpx.Response:
            urls.append(str(request.url))
            return httpx.Response(307, headers={"location": "http://evil.invalid/steal"}, text="redirect body")

        client = MaterialSubagentClient(
            base_url="http://subagent.invalid/dev-subagent",
            token="super-secret-token",
            transport=httpx.MockTransport(redirect_handler),
        )
        with self.assertRaises(MaterialSubagentError):
            await client.astream_image(_png_bytes(), "png", "image/png", "test")
        self.assertEqual(urls, ["http://subagent.invalid/dev-subagent/file/exists"])

        # 缺少 done 帧视为流中断（可重试）。
        def incomplete_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/file/exists"):
                return httpx.Response(200, json={"returnCode": "SUC0000", "errorMsg": None, "body": {"exist_status": True}})
            return _sse_response([{"type": "token", "content": "半截内容"}])

        incomplete_client = MaterialSubagentClient(
            base_url="http://subagent.invalid/dev-subagent",
            token="tok",
            transport=httpx.MockTransport(incomplete_handler),
        )
        with self.assertRaises(MaterialSubagentError) as ctx:
            await incomplete_client.astream_image(_png_bytes(), "png", "image/png", "test")
        self.assertTrue(ctx.exception.retryable)

    def test_sync_stream_image_honors_should_cancel(self) -> None:
        """UI 设计阶段同步解析参考图在取消信号触发时立即中止。"""
        calls = 0

        def should_cancel() -> bool:
            nonlocal calls
            calls += 1
            return calls >= 3

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/file/exists"):
                return httpx.Response(200, json={"returnCode": "SUC0000", "errorMsg": None, "body": {"exist_status": True}})
            return _sse_response([
                {"type": "token", "content": "第一段"},
                {"type": "token", "content": "第二段"},
                {"type": "done"},
            ])

        client = MaterialSubagentClient(
            base_url="http://subagent.invalid/dev-subagent",
            token="tok",
            transport=httpx.MockTransport(handler),
        )
        with self.assertRaises(MaterialSubagentCancelled):
            client.stream_image(_png_bytes(), "png", "image/png", "解析布局", should_cancel=should_cancel)


class MaterialSubagentIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """验证新建应用材料识别、文档识别、合并、默认匹配与 UI 设计稿生成全链路适配。"""

    async def test_single_image_recognition_with_retry_and_text_repair(self) -> None:
        """单图走内部多模态网关，遇可重试故障缩图补试一次，结构不完整时经主模型纯文本修复。"""
        settings = _subagent_settings()
        attempts = 0
        image_sizes: list[int] = []

        async def fake_astream_image(self, raw, ext, media_type, user_input, **kwargs):
            nonlocal attempts
            attempts += 1
            image_sizes.append(len(raw))
            if attempts == 1:
                raise MaterialSubagentError("下载失败", code="XCDZB17", retryable=True)
            return "not-valid-json"

        fake_chat = _FakeAsyncChatModel([_valid_image_candidate_json()])
        on_retry = AsyncMock()
        with patch.object(MaterialSubagentClient, "astream_image", fake_astream_image), \
             patch("app.services.material_subagent_recognition.create_chat_model", return_value=fake_chat):
            evidence = await recognize_requirement_image(_image_request(), settings, on_retry=on_retry)

        self.assertEqual(evidence.page_name, "月度排期评审台")
        self.assertEqual(attempts, 2)
        on_retry.assert_awaited_once()
        self.assertEqual(len(fake_chat.calls), 1)

    async def test_multi_image_recognition_describes_each_view_then_synthesizes(self) -> None:
        """多图批量识别逐视图调用 `/model/multi-modal/stream`，再由主模型汇总为严格候选 JSON。"""
        settings = _subagent_settings()
        seen_uuids: list[str] = []

        async def fake_astream_image(self, raw, ext, media_type, user_input, **kwargs):
            seen_uuids.append(kwargs.get("uuid", ""))
            return f"视图观察：{kwargs.get('uuid', '')}"

        fake_chat = _FakeAsyncChatModel([_valid_image_candidate_json()])
        with patch.object(MaterialSubagentClient, "astream_image", fake_astream_image), \
             patch("app.services.material_subagent_recognition.create_chat_model", return_value=fake_chat):
            result = await recognize_requirement_images(
                [_image_request(color=(10, 20, 30)), _image_request(color=(30, 40, 50))],
                settings,
                context="研发排期应用",
                on_retry=AsyncMock(),
            )
        self.assertEqual(result["pageName"], "月度排期评审台")
        self.assertEqual(len(seen_uuids), 2)
        self.assertEqual(len(fake_chat.calls), 1)

    async def test_ag_ui_single_image_stream_uses_subagent_when_enabled(self) -> None:
        """/requirement-materials/run 单图识别（新建应用与 UI 添加截图共用）完整输出 AG-UI 生命周期。"""
        settings = _subagent_settings()
        req = _image_request()
        payload = {
            "threadId": "mat-subagent-1",
            "runId": "run-1",
            "forwardedProps": {"requirementMaterial": {"mediaType": req.media_type, "data": req.data}},
        }

        async def fake_astream_image(self, raw, ext, media_type, user_input, **kwargs):
            return _valid_image_candidate_json()

        events = []
        with patch.object(MaterialSubagentClient, "astream_image", fake_astream_image):
            async for chunk in build_requirement_material_stream(payload=payload, settings=settings):
                for line in chunk.splitlines():
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertEqual(events[-1]["result"]["requirementMaterial"]["status"], "completed")
        self.assertEqual(events[-1]["result"]["requirementMaterial"]["evidence"]["pageName"], "月度排期评审台")

    async def test_docx_uses_vqa_and_structures_natural_language_answer(self) -> None:
        """DOCX 在 subagent 模式下调用 `/model/vqa/docx/stream`，自然语言回复自动经主模型结构化。"""
        settings = _subagent_settings()
        docx_raw = _docx_bytes()
        request = MaterialFileRequest(
            kind="document",
            name="排期需求.docx",
            mediaType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            data=base64.b64encode(docx_raw).decode("ascii"),
        )
        vqa_calls: list[tuple[str, bytes]] = []

        async def fake_astream_document(self, raw, doc_type, media_type, prompt, **kwargs):
            vqa_calls.append((doc_type, raw))
            return "该文档描述了研发需求排期评审台，核心规则为变更须先试算再确认回写。"

        fake_chat = _FakeAsyncChatModel([_valid_doc_result_json()])
        with patch.object(MaterialSubagentClient, "astream_document", fake_astream_document), \
             patch("app.services.material_subagent_recognition.create_chat_model", return_value=fake_chat):
            result = await recognize_requirement_file(request, settings)

        self.assertEqual(len(vqa_calls), 1)
        self.assertEqual(vqa_calls[0][0], "docx")
        self.assertEqual(vqa_calls[0][1], docx_raw)
        self.assertEqual(len(fake_chat.calls), 1)
        self.assertEqual(result["entries"][0]["observations"], "文档明确说明了排期总表、变更影响试算和确认回写流程。")

    async def test_markdown_and_merge_route_through_primary_text_model(self) -> None:
        """subagent 模式下 Markdown/HTML 识别与材料合并走当前主聊天模型，不报错缺直连密钥。"""
        settings = _subagent_settings()
        md_request = MaterialFileRequest(
            kind="document",
            name="需求说明.md",
            mediaType="text/markdown",
            data=base64.b64encode("# 排期总表\n\n支持按团队筛选。\n".encode("utf-8")).decode("ascii"),
        )
        fake_chat = _FakeAsyncChatModel([_valid_doc_result_json(), "面向研发团队的月度排期评审台，支持筛选、顺排与影响试算。"])
        with patch("app.services.material_subagent_recognition.create_chat_model", return_value=fake_chat):
            doc_res = await recognize_requirement_file(md_request, settings)
            merge_res = await merge_requirement_materials(
                RequirementMaterialMergeRequest(
                    description="做一个排期评审台",
                    materials=[RequirementMaterialMergeItem(
                        name="需求说明.md", kind="document",
                        observations=doc_res["entries"][0]["observations"],
                        visualNotes=doc_res["entries"][0]["visualNotes"],
                    )],
                ),
                settings,
            )
        self.assertEqual(len(fake_chat.calls), 2)
        self.assertIn("月度排期评审台", merge_res.description)

    def test_default_screenshot_matching_falls_back_to_ui_model_in_subagent_mode(self) -> None:
        """UI 设计阶段默认截图匹配在 subagent 模式下直接走 UI/主聊天模型，不把 subagent 传给 create_chat_model。"""
        settings = _subagent_settings()
        resolved = _resolve_matching_settings(settings)
        self.assertEqual(resolved.model_transport, "transmit")

    def test_ui_design_generation_subagent_extracts_blueprint_and_sends_pure_text(self) -> None:
        """UI 设计稿生成在 subagent 模式下先经内部多模态解析参考图，再以纯文本送入代码模型。"""
        settings = _subagent_settings()
        png_b64 = base64.b64encode(_png_bytes()).decode("ascii")
        image_block = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png_b64}"}}
        fake_model = MagicMock()
        fake_bound = fake_model.bind.return_value
        fake_bound.stream.return_value = [AIMessageChunk(content="export default function BoardPage() { return <div />; }")]
        subagent_calls: list[str] = []

        def fake_stream_image(self, raw, ext, media_type, user_input, **kwargs):
            subagent_calls.append(ext)
            return "整体采用浅灰底色 #F5F7FA，顶部六张指标卡，中部按团队分组的时间线表格。"

        with patch("app.services.ui_design_generator.Settings.from_env", return_value=settings), \
             patch("app.services.ui_design_generator.create_chat_model", return_value=fake_model), \
             patch("app.services.ui_design_generator.validate_page_code", return_value=(True, "")), \
             patch.object(MaterialSubagentClient, "stream_image", fake_stream_image):
            code = generate_page_react_code(
                {"pageId": "board_page", "name": "月度排期评审台"}, "BoardPage",
                screenshot_visual_notes=("顶部汇总指标卡",),
                screenshot_reference_images=(image_block,),
            )

        self.assertIn("BoardPage", code)
        self.assertEqual(subagent_calls, ["png"])
        sent_input = fake_bound.stream.call_args.args[0]
        self.assertIsInstance(sent_input, str)
        self.assertIn("MULTIMODAL VISUAL LAYOUT BLUEPRINT", sent_input)
        self.assertIn("#F5F7FA", sent_input)
        self.assertNotIn("data:image/png;base64,", sent_input)

    def test_ui_design_generation_subagent_cancel_propagates_stream_cancelled(self) -> None:
        """UI 设计稿生成解析参考图期间点击停止，立即转换为 UiDesignStreamCancelled。"""
        settings = _subagent_settings()
        png_b64 = base64.b64encode(_png_bytes()).decode("ascii")
        image_block = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png_b64}"}}
        fake_model = MagicMock()

        with patch("app.services.ui_design_generator.Settings.from_env", return_value=settings), \
             patch("app.services.ui_design_generator.create_chat_model", return_value=fake_model), \
             self.assertRaises(UiDesignStreamCancelled):
            generate_page_react_code(
                {"pageId": "board_page", "name": "月度排期评审台"}, "BoardPage",
                screenshot_reference_images=(image_block,),
                should_cancel=lambda: True,
            )

    async def test_material_model_max_tokens_config_and_propagation(self) -> None:
        """MATERIAL_MODEL_MAX_TOKENS 默认 32768（跟随 AGENT_MAX_TOKENS），可配置且拒绝非法值。"""
        with self.assertRaisesRegex(ValueError, "MATERIAL_MODEL_MAX_TOKENS"):
            _subagent_settings(material_model_max_tokens=0).for_material_model()
        with patch.dict(os.environ, {
            "MODEL_TRANSPORT": "transmit",
            "MODEL_TRANSMIT_URL": "http://transmit.invalid:8100",
            "AGENT_MAX_TOKENS": "24576",
            "MATERIAL_MODEL_TRANSPORT": "subagent",
            "MATERIAL_SUBAGENT_URL": "http://subagent.invalid/dev-subagent",
            "MATERIAL_SUBAGENT_TOKEN": "tok-123",
        }, clear=False):
            os.environ.pop("MATERIAL_MODEL_MAX_TOKENS", None)
            loaded = Settings.from_env()
        self.assertEqual(loaded.material_model_max_tokens, 24576)

        settings = _subagent_settings(material_model_max_tokens=16384)
        md_request = MaterialFileRequest(
            kind="document",
            name="规则.md",
            mediaType="text/markdown",
            data=base64.b64encode("# 规则\n\n支持筛选。\n".encode("utf-8")).decode("ascii"),
        )
        observed_max_tokens: list[int | None] = []
        fake_chat = _FakeAsyncChatModel([_valid_doc_result_json(), "整理后的自然需求描述。"])

        def capture_create(s, *, max_tokens_override=None, **_kwargs):
            observed_max_tokens.append(max_tokens_override)
            return fake_chat

        with patch("app.services.material_subagent_recognition.create_chat_model", side_effect=capture_create):
            await recognize_requirement_file(md_request, settings)
            await merge_requirement_materials(
                RequirementMaterialMergeRequest(
                    description="需求",
                    materials=[RequirementMaterialMergeItem(name="规则.md", kind="document", observations="支持筛选")],
                ),
                settings,
            )
        self.assertEqual(observed_max_tokens, [16384, 16384])

    async def test_docx_vqa_output_limit_falls_back_to_chunked_structuring_and_summary(self) -> None:
        """DOCX VQA 自然语言总结单轮结构化超限时，自动拆段结构化并汇总，不再直接失败。"""
        settings = _subagent_settings()
        docx_raw = _docx_bytes()
        request = MaterialFileRequest(
            kind="document",
            name="排期逻辑说明.docx",
            mediaType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            data=base64.b64encode(docx_raw).decode("ascii"),
        )
        # 构造大于 1024 字节的多行 VQA 自然语言总结，满足二分细化条件。
        long_vqa_prose = "\n".join(
            f"第 {idx} 条业务规则：当团队排期出现跨封网期冲突时，须在试算弹窗内展示延期警告并经确认回写。"
            for idx in range(1, 35)
        )

        async def fake_astream_document(self, raw, doc_type, media_type, prompt, **kwargs):
            return long_vqa_prose

        part1 = json.dumps({
            "observations": "前半段规则：封网期冲突需试算预警。",
            "visualNotes": "顶部汇总指标卡。",
            "issues": [],
            "facts": [{"text": "跨封网期冲突须展示延期警告", "source": "行 1"}],
            "inferences": [],
            "questions": [],
        }, ensure_ascii=False)
        part2 = json.dumps({
            "observations": "后半段规则：变更确认后回写排期并发起审批。",
            "visualNotes": "试算弹窗含纵向审批时间线。",
            "issues": [],
            "facts": [{"text": "确认后回写排期", "source": "行 20"}],
            "inferences": [],
            "questions": [],
        }, ensure_ascii=False)
        merged = json.dumps({
            "observations": "完整汇总：封网期冲突试算预警并确认回写审批。",
            "visualNotes": "顶部指标卡与试算审批时间线。",
            "issues": [],
            "facts": [{"text": "跨封网期冲突须展示延期警告", "source": "行 1"}],
            "inferences": [],
            "questions": [],
        }, ensure_ascii=False)

        class _TruncateThenSucceedModel:
            """首次单轮结构化模拟 finish_reason=length，后续分段与汇总正常返回。"""

            def __init__(self) -> None:
                self.call_count = 0
                self.payloads = [part1, part2, merged]

            async def astream(self, messages):
                self.call_count += 1
                if self.call_count == 1:
                    yield AIMessageChunk(content="{truncated", response_metadata={"finish_reason": "length"})
                    return
                yield AIMessageChunk(content=self.payloads.pop(0), response_metadata={"finish_reason": "stop"})

        model = _TruncateThenSucceedModel()
        progress_phases: list[str] = []
        with patch.object(MaterialSubagentClient, "astream_document", fake_astream_document), \
             patch("app.services.material_subagent_recognition.create_chat_model", return_value=model):
            result = await recognize_requirement_file(
                request, settings, on_progress=lambda p: progress_phases.append(p["phase"]),
            )

        self.assertEqual(model.call_count, 4)
        self.assertIn("refining", progress_phases)
        self.assertIn("summarizing", progress_phases)
        self.assertIn("完整汇总", result["entries"][0]["observations"])
        self.assertTrue(len(result["entries"][0]["facts"]) >= 1)

    async def test_docx_vqa_over_64kb_goes_straight_to_chunked_structuring(self) -> None:
        """超过 64 KiB 的 VQA 自然语言总结跳过必然超限的单轮整理，直接走分段+汇总。"""
        settings = _subagent_settings()
        docx_raw = _docx_bytes()
        request = MaterialFileRequest(
            kind="document",
            name="超长排期PRD.docx",
            mediaType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            data=base64.b64encode(docx_raw).decode("ascii"),
        )
        huge_vqa_prose = "\n".join(
            f"章节 {idx}：排期总表支持按研发团队筛选、自动顺排、影响试算与审批回写，确保节假日和封网期规则严格执行。"
            for idx in range(1, 650)
        )
        self.assertGreater(len(huge_vqa_prose.encode("utf-8")), 64 * 1024)

        async def fake_astream_document(self, raw, doc_type, media_type, prompt, **kwargs):
            return huge_vqa_prose

        class _ChunkModel:
            """为每个片段和最终汇总返回有效 JSON，验证全程走分段与汇总链路。"""

            def __init__(self) -> None:
                self.calls = 0

            async def astream(self, messages):
                self.calls += 1
                yield AIMessageChunk(
                    content=json.dumps({
                        "observations": f"整理结果 {self.calls}",
                        "visualNotes": "",
                        "issues": [],
                        "facts": [{"text": "严格执行封网期规则", "source": "行 1"}],
                        "inferences": [],
                        "questions": [],
                    }, ensure_ascii=False),
                    response_metadata={"finish_reason": "stop"},
                )

        model = _ChunkModel()
        progress_phases: list[str] = []
        with patch.object(MaterialSubagentClient, "astream_document", fake_astream_document), \
             patch("app.services.material_subagent_recognition.create_chat_model", return_value=model):
            result = await recognize_requirement_file(
                request, settings, on_progress=lambda p: progress_phases.append(p["phase"]),
            )

        self.assertGreaterEqual(model.calls, 3)
        self.assertIn("segment", progress_phases)
        self.assertIn("summarizing", progress_phases)
        self.assertTrue(result["entries"][0]["observations"])

    async def test_ag_ui_material_stream_emits_live_thinking_and_output_in_progress_only(self) -> None:
        """/requirement-materials/run 进行中推送实时思考与输出尾流，完成后不污染正式识别结果。"""
        settings = _subagent_settings()
        md_raw = "# 排期台\n\n按团队展示月度排期。\n".encode("utf-8")
        payload = {
            "threadId": "mat-live-1",
            "runId": "run-live-1",
            "forwardedProps": {
                "requirementFile": {
                    "kind": "document",
                    "name": "排期.md",
                    "mediaType": "text/markdown",
                    "data": base64.b64encode(md_raw).decode("ascii"),
                }
            },
        }

        class _ThinkingAndTextModel:
            """先吐思考增量再吐正式 JSON，验证 AG-UI 快照完整携带 liveOutput。"""

            async def astream(self, messages):
                yield AIMessageChunk(content="", additional_kwargs={"reasoning_content": "先分析排期总表核心模块。"})
                yield AIMessageChunk(content=_valid_doc_result_json(), response_metadata={"finish_reason": "stop"})

        events = []
        with patch("app.services.material_subagent_recognition.create_chat_model", return_value=_ThinkingAndTextModel()):
            async for frame in build_requirement_material_stream(payload=payload, settings=settings):
                for line in frame.splitlines():
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))

        live_snapshots = [
            event["snapshot"]["requirementMaterial"]["liveOutput"]
            for event in events
            if event["type"] == "STATE_SNAPSHOT"
            and event["snapshot"]["requirementMaterial"].get("status") == "in_progress"
            and event["snapshot"]["requirementMaterial"].get("liveOutput")
        ]
        self.assertTrue(live_snapshots, "进行中快照应携带 liveOutput 尾流")
        self.assertTrue(any("先分析排期总表核心模块" in item["thinkingTail"] for item in live_snapshots))
        self.assertTrue(any(item["outputChars"] > 0 and "排期总表" in item["outputTail"] for item in live_snapshots))
        final_result = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(final_result["status"], "completed")
        self.assertNotIn("liveOutput", final_result)

    async def test_summary_prompt_budget_and_binary_split_on_first_text_timeout(self) -> None:
        """汇总提示词抑制冗长推演，汇总首段正文预算放宽至 1.5x（上限读取超时），3 段超时自动二分归约。"""
        from app.services.requirement_document_parser import ParsedMaterial
        from app.services.requirement_document_recognition import (
            _EntryRecognition,
            _RecognitionInput,
            _StreamTiming,
            _TextDeadlineExceeded,
            _prompt,
            _read_attempt,
        )

        settings = _subagent_settings(
            material_file_first_text_timeout_seconds=180.0,
            material_model_timeout_seconds=300.0,
        )
        summary_req = _RecognitionInput("排期.html", "html", "[{}]", "summary")
        fragment_req = _RecognitionInput("排期.html", "html", "[行 1] 内容", "fragment")
        self.assertIn("直接合并去重并立即输出紧凑 JSON", _prompt(summary_req))

        # 验证汇总首段正文预算为 270s（180 * 1.5 <= 300），片段仍保持 180s。
        observed_budgets: list[float] = []
        real_timeout = asyncio.timeout

        def spy_timeout(delay):
            observed_budgets.append(delay)
            return real_timeout(delay)

        with patch("app.services.requirement_document_recognition.asyncio.timeout", side_effect=spy_timeout), \
             patch("app.services.requirement_document_recognition._stream_text", new=AsyncMock(return_value=_valid_doc_result_json())):
            await _read_attempt(settings, fragment_req, "s1", _StreamTiming())
            await _read_attempt(settings, summary_req, "s2", _StreamTiming())
        self.assertEqual(observed_budgets, [180.0, 270.0])

        # 验证 3 段汇总首次连接后遇首段正文超时，自动拆成 2 段归约再与第 3 段合并完成。
        entry = ParsedMaterial(
            material_id="a" * 64, name="排期.html", kind="html", content="[行 1] 内容",
            raw=b"<main/>", media_type="text/html", relative_path="inputs/materials/x/排期.html",
        )
        notes = [
            json.dumps({
                "observations": f"第 {idx} 段摘要",
                "visualNotes": "",
                "issues": [],
                "facts": [{"text": f"规则 {idx}", "source": f"行 {idx}"}],
                "inferences": [],
                "questions": [],
            }, ensure_ascii=False, separators=(",", ":"))
            for idx in (1, 2, 3)
        ]
        summary_group_sizes: list[int] = []

        async def fake_stream(active_settings, req, session_id, timing):
            timing.connected = 1.0
            items = json.loads(req.content)
            summary_group_sizes.append(len(items))
            if len(items) == 3:
                raise _TextDeadlineExceeded()
            first_fact = items[0]["facts"][0]
            return json.dumps({
                "observations": " + ".join(item["observations"] for item in items),
                "visualNotes": "",
                "issues": [],
                "facts": [first_fact],
                "inferences": [],
                "questions": [],
            }, ensure_ascii=False)

        run = _EntryRecognition(entry, settings, None, 0, 1)
        with patch("app.services.requirement_document_recognition._stream_text", side_effect=fake_stream):
            merged = await run.summarize(notes)
        self.assertEqual(summary_group_sizes, [3, 2, 2])
        self.assertIn("第 1 段摘要", merged.observations)
        self.assertIn("第 3 段摘要", merged.observations)

    async def test_primary_text_model_disables_thinking_by_default_unless_opted_out(self) -> None:
        """内部材料纯文本识别默认传 thinking.type=disabled，显式设 MODEL_DISABLE_THINKING=false 时不传。"""
        from types import SimpleNamespace
        from app.services.material_subagent_recognition import astream_primary_text_model

        settings = _subagent_settings()
        captured_kwargs: list[dict | None] = []

        class _FakeModel:
            """返回最小单帧流，记录 create_chat_model 收到的 extra_model_kwargs。"""

            async def astream(self, _messages):
                yield SimpleNamespace(content="ok", response_metadata={"finish_reason": "stop"}, additional_kwargs={})

        def spy_create(_settings, **kwargs):
            captured_kwargs.append(kwargs.get("extra_model_kwargs"))
            return _FakeModel()

        with patch("app.services.material_subagent_recognition.create_chat_model", side_effect=spy_create):
            with patch.dict("os.environ", {}, clear=False) as env:
                env.pop("MODEL_DISABLE_THINKING", None)
                await astream_primary_text_model(
                    settings, system_prompt="s", user_prompt="u",
                    max_tokens=1024, timeout_seconds=30.0, max_chars=4096, disable_thinking=True,
                )
            with patch.dict("os.environ", {"MODEL_DISABLE_THINKING": "false"}, clear=False):
                await astream_primary_text_model(
                    settings, system_prompt="s", user_prompt="u",
                    max_tokens=1024, timeout_seconds=30.0, max_chars=4096, disable_thinking=True,
                )
            with patch.dict("os.environ", {}, clear=False) as env:
                env.pop("MODEL_DISABLE_THINKING", None)
                await astream_primary_text_model(
                    settings, system_prompt="s", user_prompt="u",
                    max_tokens=1024, timeout_seconds=30.0, max_chars=4096, disable_thinking=False,
                )
        self.assertEqual(captured_kwargs, [{"thinking": {"type": "disabled"}}, None, None])

    async def test_subagent_dense_three_and_four_segment_summaries_reduce_in_pairs_directly(self) -> None:
        """内部 subagent 模式下 3~4 段大摘要直接两两平衡归约，不先白试 3/4 合 1 撞首段超时。"""
        from app.services.requirement_document_parser import ParsedMaterial
        from app.services.requirement_document_recognition import _EntryRecognition

        settings = _subagent_settings()
        entry = ParsedMaterial(
            material_id="b" * 64, name="大原型.html", kind="html", content="[行 1] 内容",
            raw=b"<main/>", media_type="text/html", relative_path="inputs/materials/x/大原型.html",
        )

        def make_dense_note(idx: int) -> str:
            """构造接近 11 KiB 的真实体量紧凑分段摘要。"""
            return json.dumps({
                "observations": f"第 {idx} 段详细业务与交互规则：" + ("排期与封网规则说明" * 350),
                "visualNotes": "视觉布局说明" * 80,
                "issues": [],
                "facts": [{"text": f"规则 {idx}", "source": f"行 {idx}"}],
                "inferences": [],
                "questions": [],
            }, ensure_ascii=False, separators=(",", ":"))

        for count, expected_groups in ((3, [2, 2]), (4, [2, 2, 2])):
            notes = [make_dense_note(idx) for idx in range(1, count + 1)]
            observed_sizes: list[int] = []

            async def fake_stream(_active_settings, req, _session_id, timing):
                timing.connected = 1.0
                items = json.loads(req.content)
                observed_sizes.append(len(items))
                return json.dumps({
                    "observations": " + ".join(item["observations"].split("：", 1)[0] for item in items),
                    "visualNotes": "",
                    "issues": [],
                    "facts": [item["facts"][0] for item in items],
                    "inferences": [],
                    "questions": [],
                }, ensure_ascii=False)

            run = _EntryRecognition(entry, settings, None, 0, 1)
            with patch("app.services.requirement_document_recognition._stream_text", side_effect=fake_stream):
                merged = await run.summarize(notes)
            self.assertEqual(observed_sizes, expected_groups)
            self.assertIn("第 1 段", merged.observations)
            self.assertIn(f"第 {count} 段", merged.observations)


if __name__ == "__main__":
    unittest.main()

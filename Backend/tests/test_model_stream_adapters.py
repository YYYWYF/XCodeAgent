"""真实 SDK 消息转换与 LangChain 流式回调入口的离线回归。"""

import asyncio
import base64
import json
import unittest
from io import BytesIO
from unittest.mock import Mock, patch

import httpx
import httpx2
import openai
from PIL import Image
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI
from langchain_openai.chat_models.base import _convert_delta_to_message_chunk
from langsmith import tracing_context

from app.agents.transmit_chat_model import TransmitChatModel
from app.compat.provider_compat import (
    has_langchain_anthropic,
    optional_anthropic,
    optional_anthropic_submodule,
    optional_chat_anthropic,
)
from app.config import Settings

anthropic = optional_anthropic()
from app.observability.model_stream_timing import has_effective_model_delta
from app.protocols.requirement_materials import build_requirement_material_stream
from tests.test_requirement_image_recognition import recognition_payload


class DeltaProbe(BaseCallbackHandler):
    """记录有效增量个数供断言，生产代码不保存正文。"""

    run_inline = True

    def __init__(self):
        """建立单次测试的回调计数。"""
        self.effective = 0

    def on_llm_new_token(self, token, *, chunk=None, **kwargs):
        """使用生产判定器检查 SDK 实际交付的增量。"""
        self.effective += int(has_effective_model_delta(token, chunk))


class ModelStreamAdapterTests(unittest.TestCase):
    """覆盖 OpenAI 和 Transmit 的同步异步、流式和完整响应。"""

    def test_openai_sync_async_stream_and_nonstream(self):
        """真实 OpenAI HTTP 解析后仅文本/工具参数计时，非流式没有首增量。"""
        completion = {"id": "c", "object": "chat.completion", "model": "test", "created": 0,
                      "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
        frames = [{"role": "assistant", "content": ""}, {"content": " "},
                  {"tool_calls": [{"index": 0, "id": "id", "type": "function", "function": {"name": "lookup", "arguments": ""}}]},
                  {"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}]

        def respond(request):
            """按请求标志提供离线 OpenAI SSE 或完整 JSON。"""
            if not json.loads(request.content).get("stream"):
                return httpx.Response(200, json=completion)
            rows = [{"id": "c", "model": "test", "object": "chat.completion.chunk", "created": 0,
                     "choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in frames]
            rows.append({"id": "c", "model": "test", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            return httpx.Response(200, text="".join("data: " + json.dumps(row) + "\n\n" for row in rows) + "data: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})

        async def exercise():
            """在同一事件循环内关闭异步客户端，不遗留资源。"""
            with httpx.Client(transport=httpx.MockTransport(respond)) as sync_client:
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as async_client:
                    for streaming in (True, False):
                        for asynchronous in (True, False):
                            probe = DeltaProbe()
                            model = ChatOpenAI(model="test", api_key="fixture", streaming=streaming,
                                               http_client=sync_client, http_async_client=async_client, callbacks=[probe])
                            if asynchronous:
                                await model.ainvoke("test")
                            else:
                                model.invoke("test")
                            self.assertEqual(probe.effective, 3 if streaming else 0)
        with tracing_context(enabled=False):
            asyncio.run(exercise())

    def test_transmit_sync_async_stream_final_only_and_nonstream(self):
        """官方 stream/astream 回调合成 Chunk 时，仅完整结果也不产生首增量。"""
        result = {"model": "test", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
        delta = {"choices": [{"index": 0, "delta": {"content": "ok"}}]}
        for streaming in (True, False):
            for real_delta in (True, False):
                for asynchronous in (True, False):
                    probe = DeltaProbe()
                    client = Mock()
                    events = ([('chunk', delta)] if real_delta else []) + [('result', result)]
                    def sync_iterate(*args, **kwargs):
                        """真实同步客户端返回可关闭生成器。"""
                        yield from events

                    client.iterate.side_effect = sync_iterate

                    async def iterate(*args, **kwargs):
                        """模拟既有客户端异步事件，保留适配层处理顺序。"""
                        for item in events:
                            yield item

                    async def info(*args, **kwargs):
                        """模拟无网络的模型元数据检查。"""
                        return {}

                    client.aiterate = iterate
                    client.amodel_info = info
                    model = TransmitChatModel(transmit_url="https://example.test", callbacks=[probe])
                    with tracing_context(enabled=False), patch.object(TransmitChatModel, "_client", return_value=client):
                        if streaming and asynchronous:
                            async def consume():
                                """消费真实 LangChain 异步流以触发官方回调。"""
                                return [chunk async for chunk in model.astream("test")]
                            chunks = asyncio.run(consume())
                            self.assertEqual("".join(chunk.text for chunk in chunks), "ok")
                        elif streaming:
                            self.assertEqual("".join(chunk.text for chunk in model.stream("test")), "ok")
                        elif asynchronous:
                            self.assertEqual(asyncio.run(model.ainvoke("test")).content, "ok")
                        else:
                            self.assertEqual(model.invoke("test").content, "ok")
                    self.assertEqual(probe.effective, int(streaming and real_delta))

    def test_sdk_real_converters_and_final_aggregate(self):
        """锁定版本 SDK 的 thinking/tool 增量有效，签名和完整结果补帧无效。"""
        delta = _convert_delta_to_message_chunk({"tool_calls": [{"index": 0, "id": "id",
                    "function": {"name": "lookup", "arguments": ""}}]}, AIMessageChunk)
        self.assertTrue(has_effective_model_delta("", ChatGenerationChunk(message=delta)))
        ChatAnthropic = optional_chat_anthropic()
        anthropic_types = optional_anthropic_submodule("types")
        if ChatAnthropic is not None and anthropic_types is not None:
            RawContentBlockDeltaEvent = anthropic_types.RawContentBlockDeltaEvent
            anthropic_model = ChatAnthropic(model="claude-test", api_key="fixture")
            for data, expected in (({"type": "thinking_delta", "thinking": "thought"}, True),
                                   ({"type": "signature_delta", "signature": "signed"}, False),
                                   ({"type": "input_json_delta", "partial_json": "{"}, True)):
                message, _ = anthropic_model._make_message_chunk_from_anthropic_event(
                    RawContentBlockDeltaEvent(type="content_block_delta", index=0, delta=data),
                    coerce_content_to_string=False)
                self.assertEqual(has_effective_model_delta(message.content, ChatGenerationChunk(message=message)), expected)
        model = ChatOpenAI(api_key="fixture", model="test")
        final = model._get_generation_chunk_from_completion({"model": "test", "choices": [
            {"message": {"role": "assistant", "content": "whole"}, "finish_reason": "stop"}]})
        self.assertFalse(has_effective_model_delta(final.text, final))

    @unittest.skipUnless(has_langchain_anthropic(), "当前环境未安装 Anthropic SDK")
    def test_anthropic_sync_async_stream_and_nonstream(self):
        """真实 Anthropic thinking/tool 事件通过官方入口，完整消息无流式观测。"""
        ChatAnthropic = optional_chat_anthropic()
        anthropic_types = optional_anthropic_submodule("types")
        assert ChatAnthropic is not None and anthropic_types is not None
        Message = anthropic_types.Message
        RawContentBlockDeltaEvent = anthropic_types.RawContentBlockDeltaEvent
        RawMessageDeltaEvent = anthropic_types.RawMessageDeltaEvent
        events = [RawContentBlockDeltaEvent(type="content_block_delta", index=0, delta=delta) for delta in (
            {"type": "signature_delta", "signature": "signed"},
            {"type": "thinking_delta", "thinking": "thought"},
            {"type": "input_json_delta", "partial_json": "{"},
        )]
        # SDK 校验流式终态，fixture 需要提供真实 message_delta 停止信号。
        events.append(RawMessageDeltaEvent(type="message_delta",
                                          delta={"stop_reason": "end_turn", "stop_sequence": None},
                                          usage={"output_tokens": 1}))
        complete = Message(id="m", type="message", role="assistant", model="claude-test",
                           content=[{"type": "text", "text": "ok"}], stop_reason="end_turn",
                           usage={"input_tokens": 2, "output_tokens": 1})
        for streaming in (True, False):
            for asynchronous in (True, False):
                probe = DeltaProbe()
                model = ChatAnthropic(model="claude-test", api_key="fixture", callbacks=[probe],
                                      thinking={"type": "enabled", "budget_tokens": 1024})

                async def async_events():
                    """提供真实 SDK 事件的异步迭代器。"""
                    for event in events:
                        yield event

                # 当前 SDK 的创建接口返回原始响应，LangChain 再调用 parse 读取正文。
                raw_response = Mock()
                raw_response.parse.return_value = iter(events) if streaming else complete

                async def create(*args, **kwargs):
                    """模拟异步 SDK 原始响应，其 parse 方法也是异步的。"""
                    async_raw_response = Mock()

                    async def parse():
                        """按模式解析为异步事件流或完整消息。"""
                        return async_events() if streaming else complete

                    async_raw_response.parse = parse
                    return async_raw_response

                with tracing_context(enabled=False), patch.object(ChatAnthropic, "_create", return_value=raw_response), patch.object(
                    ChatAnthropic, "_acreate", side_effect=create,
                ):
                    if streaming and asynchronous:
                        async def consume():
                            """经真实 LangChain astream 交付结构化增量。"""
                            return [chunk async for chunk in model.astream("test")]
                        asyncio.run(consume())
                    elif streaming:
                        list(model.stream("test"))
                    elif asynchronous:
                        asyncio.run(model.ainvoke("test"))
                    else:
                        model.invoke("test")
                self.assertEqual(probe.effective, 2 if streaming else 0)


class MaterialRecognitionStreamTests(unittest.IsolatedAsyncioTestCase):
    """用合成截图和本地响应验证真实 SDK 及识图的 AG-UI 终态。"""

    evidence = json.loads(recognition_payload())

    def _model_stream(self, http):
        """模拟两种协议的分片文本响应，不替换 SDK 解析器。"""
        text = json.dumps(self.evidence, ensure_ascii=False)
        midpoint = len(text) // 2
        parts = (text[:midpoint], text[midpoint:])
        if http is httpx2:
            events = [
                {"type": "message_start", "message": {"id": "msg-test", "type": "message", "role": "assistant",
                 "model": "test-model", "content": [], "stop_reason": None, "stop_sequence": None,
                 "usage": {"input_tokens": 1, "output_tokens": 0}}},
                {"type": "content_block_start", "index": 0,
                 "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
                {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "thinking_delta", "thinking": "分析截图中的页面与布局"}},
                {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "signature_delta", "signature": "fixture-signature"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
                *({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": part}}
                  for part in parts),
                {"type": "content_block_stop", "index": 1},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                 "usage": {"output_tokens": 1}},
                {"type": "message_stop"},
            ]
            sse = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
        else:
            chunks = [{"id": "chat-test", "object": "chat.completion.chunk", "created": 0, "model": "test-model",
                       "choices": [{"index": 0, "delta": {"content": part}, "finish_reason": None}]}
                      for part in parts]
            sse = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return http.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    async def _recognize(self, provider, **settings_overrides):
        """提交合成图片，允许覆盖独立预算，并保留真实 AG-UI 事件。"""
        with Image.new("RGB", (1600, 96), "navy") as image, BytesIO() as buffer:
            image.save(buffer, format="PNG")
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        suffix = "" if provider == "anthropic" else "/v1"
        settings = Settings(model_provider=provider, model_base_url="https://model.invalid" + suffix,
                            model_api_key="test-key", model_name="test-model",
                            model_custom_headers={"x-test-gateway": "fixture"}, model_trust_env=False,
                            **settings_overrides)
        payload = {"threadId": "material-test", "runId": "material-run", "forwardedProps": {
            "requirementMaterial": {"mediaType": "image/png", "data": encoded},
        }}
        with patch.dict("os.environ", {"HTTPS_PROXY": "unsupported://proxy.invalid"}, clear=True):
            return [json.loads(frame.removeprefix("data: "))
                    async for frame in build_requirement_material_stream(payload=payload, settings=settings)]

    async def test_material_recognition_streams_with_both_sdks(self):
        """两个协议都使用自己的 HTTP 栈，保留模型头并返回结构化结果。"""
        cases = [("openai", httpx, "/v1/chat/completions")]
        if anthropic is not None:
            cases.insert(0, ("anthropic", httpx2, "/v1/messages"))
        for provider, http, path in cases:
            requests = []

            async def respond(_transport, request):
                """在实际 SDK 发出请求时返回本地流式响应。"""
                requests.append(request)
                return self._model_stream(http)

            with self.subTest(provider=provider), patch.object(http.AsyncHTTPTransport, "handle_async_request", respond):
                events = await self._recognize(provider)
                self.assertEqual(events[0]["type"], "RUN_STARTED")
                self.assertEqual(events[-1]["type"], "RUN_FINISHED")
                result = events[-1]["result"]["requirementMaterial"]
                actual = result.get("evidence")
                self.assertEqual(actual["pageName"], self.evidence["pageName"], result)
                self.assertEqual(actual["observations"], self.evidence["observations"], result)
                self.assertEqual(actual["recognition"]["pages"], self.evidence["recognition"]["pages"], result)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(len(requests), 1)
                request = requests[0]
                self.assertEqual(request.url.path, path)
                self.assertEqual(request.headers["x-test-gateway"], "fixture")
                self.assertTrue(json.loads(request.content)["stream"])
                progress = [event["value"]["progress"] for event in events
                            if event["type"] == "CUSTOM" and event.get("value", {}).get("progress")]
                expected = ["recognizing", "preparing", "waiting", "connected"]
                if provider == "anthropic":
                    expected.append("analyzing")
                expected.extend(["receiving", "validating"])
                self.assertEqual([item["stage"] for item in progress], expected)
                messages = {item["stage"]: item["message"] for item in progress}
                self.assertIn("已收到模型识别结果", messages["receiving"])
                if provider == "anthropic":
                    self.assertIn("已收到模型分析增量", messages["analyzing"])

    async def test_material_recognition_uses_configured_sdk_read_timeout(self):
        """两种 SDK 都使用材料模型独立读取超时，不再写死八十秒。"""
        cases = [("openai", openai, httpx)]
        if anthropic is not None:
            cases.insert(0, ("anthropic", anthropic, httpx2))
        for provider, sdk, http in cases:
            async def respond(_transport, _request):
                """返回本地成功流，只观察客户端实际收到的超时配置。"""
                return self._model_stream(http)

            with self.subTest(provider=provider), \
                 patch.object(http.AsyncHTTPTransport, "handle_async_request", respond), \
                 patch.object(sdk, "Timeout", wraps=sdk.Timeout) as timeout:
                events = await self._recognize(
                    provider, material_model_timeout_seconds=12.5, material_model_total_timeout_seconds=34.5,
                )
            self.assertEqual(events[-1]["result"]["requirementMaterial"]["status"], "completed")
            timeout.assert_called_once_with(12.5, connect=10.0)

    @unittest.skipIf(anthropic is None, "当前环境未安装 Anthropic SDK")
    async def test_anthropic_stream_read_timeout_retries_with_smaller_image(self):
        """流开始后发生读取超时，缩图后只补发一次。"""
        widths = []

        class InterruptedStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                """模拟响应体开始后连接超时。"""
                yield b": heartbeat\n\n"
                raise httpx2.ReadTimeout("private mock upstream detail")

        async def respond(_transport, request):
            """记录两次请求中的图像宽度，缩图后返回有效摘要。"""
            image_data = json.loads(request.content)["messages"][0]["content"][1]["source"]["data"]
            with Image.open(BytesIO(base64.b64decode(image_data))) as image:
                self.assertEqual(image.format, "JPEG")
                widths.append(image.width)
            if len(widths) == 1:
                return httpx2.Response(200, stream=InterruptedStream(), headers={"content-type": "text/event-stream"})
            return self._model_stream(httpx2)

        with patch.object(httpx2.AsyncHTTPTransport, "handle_async_request", respond):
            events = await self._recognize("anthropic")
        actual = events[-1]["result"]["requirementMaterial"].get("evidence")
        self.assertEqual(actual["observations"], self.evidence["observations"])
        self.assertEqual(actual["recognition"]["pages"], self.evidence["recognition"]["pages"])
        self.assertEqual(widths, [1536, 1024])
        self.assertTrue(any(event["type"] == "CUSTOM" and event["value"].get("progress", {}).get("stage") == "retrying"
                            for event in events))

    @unittest.skipIf(anthropic is None, "当前环境未安装 Anthropic SDK")
    async def test_anthropic_does_not_forward_gateway_headers_on_redirect(self):
        """网关重定向时不再发请求，日志不保留上游地址、正文或凭据。"""
        urls = []

        async def respond(_transport, request):
            """返回重定向，记录实际访问的地址。"""
            urls.append(str(request.url))
            return httpx2.Response(307, headers={"location": "https://redirect.invalid/private"}, text="private body")

        with patch.object(httpx2.AsyncHTTPTransport, "handle_async_request", respond), self.assertLogs(
            "app.services.material_recognition", "WARNING",
        ) as logs:
            events = await self._recognize("anthropic")
        self.assertEqual(urls, ["https://model.invalid/v1/messages"])
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertEqual(events[-1]["result"]["requirementMaterial"]["status"], "failed")
        self.assertIn("status=307", "\n".join(logs.output))
        for private in ("private body", "test-key", "model.invalid", "redirect.invalid"):
            self.assertNotIn(private, str(events) + str(logs.output))

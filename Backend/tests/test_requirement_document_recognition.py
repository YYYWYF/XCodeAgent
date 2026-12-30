"""文档与 HTML 模型识别的 mock 回归，不发起任何网络请求。"""

from __future__ import annotations

import asyncio
import base64
import json
import unittest
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import openai

from app.compat.provider_compat import optional_anthropic
from app.config import Settings

anthropic = optional_anthropic()
_DOC_PROVIDERS = ("anthropic", "openai") if anthropic is not None else ("openai",)
from app.protocols.requirement_materials import build_requirement_material_stream
from app.services.requirement_document_parser import (
    MATERIAL_MODEL_INPUT_BYTES, MaterialChunk, MaterialFileRequest, parse_requirement_file, split_material_for_model,
)
from app.services.requirement_document_recognition import (
    DocumentRecognitionError, _IncompleteStreamError, _ModelOutputLimit, _RecognitionInput, _StreamTiming,
    _TextDeadlineExceeded, _parse_result, _read_attempt, _stream_anthropic, _stream_openai,
    recognize_requirement_file,
)


class _Settings:
    """只提供识别入口需要的材料配置视图。"""

    model_provider = "openai"
    material_model_total_timeout_seconds = 900.0
    material_model_timeout_seconds = 300.0
    material_file_first_text_timeout_seconds = 180.0
    material_file_text_idle_timeout_seconds = 60.0

    def for_material_model(self):
        """返回自身以便断言确实经过材料模型配置解析。"""
        return self


def _request() -> MaterialFileRequest:
    """构造带解锁规则和角色权限的合成 Markdown。"""
    raw = "# 学习规则\n学习者完成当前阶段后解锁下一阶段；访客只能查看介绍。".encode()
    return MaterialFileRequest(kind="document", name="学习.md", mediaType="text/markdown",
                               data=base64.b64encode(raw).decode("ascii"))


def _response(**extra) -> str:
    """生成完整结构响应，测试可添加额外字段验证 strict 拒绝。"""
    value = {"observations": "学习阶段与解锁规则", "visualNotes": "", "issues": [],
             "facts": [{"text": "完成后解锁", "source": "行 1"}],
             "inferences": [{"text": "阶段可能按顺序组织", "source": "行 1"}],
             "questions": ["未完成的判定条件是什么？"], **extra}
    return json.dumps(value, ensure_ascii=False)


def _long_request() -> MaterialFileRequest:
    """构造前半声明能力、末段限制权限的 7 段独立长材料，覆盖 64 KiB 分段与多层汇总。"""
    body = "\n".join(f"条款 {i}：{'甲' * 1000}" for i in range(1, 145))
    text = f"# 业务需求\n支持报表导出。\n{body}\n## 权限\n仅管理员可导出。\n"
    return MaterialFileRequest(kind="document", name="长需求.md", mediaType="text/markdown",
                               data=base64.b64encode(text.encode("utf-8")).decode("ascii"))


async def _collect_file_events(request: MaterialFileRequest, settings: Settings | _Settings) -> list[dict]:
    """收集原材料端点的真实 AG-UI 生命周期，测试只替换上游模型。"""
    return [json.loads(frame.removeprefix("data: ")) async for frame in build_requirement_material_stream(
        payload={"threadId": "file-thread", "runId": "file-run",
                 "forwardedProps": {"requirementFile": request.model_dump(by_alias=True)}}, settings=settings,
    )]


class _StreamBase:
    """提供原生 SDK 流式上下文的最小生命周期。"""

    async def __aenter__(self):
        """进入模拟响应流。"""
        return self

    async def __aexit__(self, *_args):
        """退出模拟响应流，无需释放网络资源。"""
        return None


class _AnthropicStream(_StreamBase):
    """模拟 Anthropic 管理器交付的纯文本增量和最终终态。"""

    def __init__(self, stop_reason="end_turn", *, finished: bool = True):
        """保存可替换的模型结束原因和官方终止事件开关。"""
        self.stop_reason = stop_reason
        self.finished = finished

    async def __aiter__(self):
        """交付官方消息流的正文增量与可控结束事件。"""
        yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=_response()))
        if self.finished:
            yield SimpleNamespace(type="message_stop")

    async def get_final_message(self):
        """返回只含结束原因的最终消息。"""
        return SimpleNamespace(stop_reason=self.stop_reason)


class _OpenAIStream(_StreamBase):
    """模拟 OpenAI 聊天补全的分片流和最终终态。"""

    def __init__(self, finish_reason="stop"):
        """保存可替换的模型结束原因。"""
        self.finish_reason = finish_reason

    async def __aiter__(self):
        """交付一个包含完整文本的选项分片。"""
        yield SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content=_response()), finish_reason=self.finish_reason,
        )])


class RequirementDocumentRecognitionTests(unittest.TestCase):
    """验证稳定来源、结构化事实推断、进度和异常信息边界。"""

    def test_mocked_recognition_returns_sources_and_progress(self):
        """模型只生成语义，materialId/name/kind 始终由解析器确定性补充。"""
        progress = []

        async def on_progress(event):
            """记录异步 AG-UI 适配器会收到的进度数据。"""
            progress.append(event)

        async def run():
            """在真实识别入口中仅替换 SDK 流式文本函数。"""
            with patch("app.services.requirement_document_recognition._stream_text",
                       new=AsyncMock(return_value=_response())) as stream:
                result = await recognize_requirement_file(_request(), _Settings(), on_progress)
                return result, stream

        result, stream = asyncio.run(run())
        parsed = parse_requirement_file(_request()).entries[0]
        entry = result["entries"][0]
        self.assertEqual(entry["materialId"], parsed.material_id)
        self.assertEqual(entry["name"], "学习.md")
        self.assertEqual(entry["observations"], "学习阶段与解锁规则")
        self.assertEqual([item["certainty"] for item in entry["sourceLocations"]], ["fact", "inference"])
        self.assertEqual(progress[-1]["phase"], "completed")
        self.assertEqual(progress[-1]["completed"], 1)
        active, material, _, _timing = stream.await_args.args
        self.assertIsInstance(active, _Settings)
        self.assertIn("学习者完成当前阶段后解锁下一阶段", material.content)

    def test_native_sdks_use_material_read_timeout(self):
        """两种原生 SDK 都使用材料读取预算，不再写死八十秒。"""
        settings = Settings(model_base_url="https://model.invalid", model_api_key="fixture", model_name="fixture",
                            material_model_timeout_seconds=12.5, material_model_total_timeout_seconds=34.5)
        material = parse_requirement_file(_request()).entries[0]

        async def run():
            """使用模拟流执行两个 SDK 入口，实际传输不会发送网络请求。"""
            anthropic_text = None
            if anthropic is not None:
                anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: _AnthropicStream()))
                with patch("app.services.requirement_document_recognition.anthropic.Timeout", wraps=anthropic.Timeout) as timeout, \
                     patch("app.services.requirement_document_recognition.anthropic.AsyncAnthropic", return_value=anthropic_client):
                    anthropic_text = await _stream_anthropic(settings, material, "anthropic-test")
                timeout.assert_called_once_with(12.5, connect=10.0)

            openai_stream = _OpenAIStream()
            openai_client = SimpleNamespace(chat=SimpleNamespace(
                completions=SimpleNamespace(create=AsyncMock(return_value=openai_stream))))
            with patch("app.services.requirement_document_recognition.openai.Timeout", wraps=openai.Timeout) as timeout, \
                 patch("app.services.requirement_document_recognition.openai.AsyncOpenAI", return_value=openai_client):
                openai_text = await _stream_openai(settings, material, "openai-test")
            timeout.assert_called_once_with(12.5, connect=10.0)
            return anthropic_text, openai_text

        anthropic_text, openai_text = asyncio.run(run())
        if anthropic is not None:
            self.assertEqual(anthropic_text, _response())
        self.assertEqual(openai_text, _response())

    def test_each_document_entry_uses_material_total_timeout(self):
        """每个文档条目都使用材料总预算，不再共用固定的一百秒。"""
        parsed = parse_requirement_file(_request()).entries[0]
        batch = SimpleNamespace(entries=[parsed, parsed])
        budgets = []
        original_timeout = asyncio.timeout

        @asynccontextmanager
        async def capture_timeout(seconds):
            """记录每条材料的预算，同时保留真实取消上下文。"""
            budgets.append(seconds)
            async with original_timeout(seconds):
                yield

        settings = _Settings()
        settings.material_model_total_timeout_seconds = 34.5

        async def run():
            """用两条解析条目执行真实编排，模型文本仍完全由 mock 提供。"""
            with patch("app.services.requirement_document_recognition.parse_requirement_file", return_value=batch), \
                 patch("app.services.requirement_document_recognition._stream_text", new=AsyncMock(return_value=_response())), \
                 patch("app.services.requirement_document_recognition.asyncio.timeout", new=capture_timeout):
                return await recognize_requirement_file(_request(), settings)

        result = asyncio.run(run())
        self.assertEqual(len(result["entries"]), 2)
        self.assertEqual(budgets, [34.5, 180.0, 34.5, 180.0])

    def test_complete_json_envelope_supports_controlled_local_repair(self):
        """完整包络的代码围栏和多余逗号可在本地修复，截断仍严格拒绝。"""
        text = "```JSON\n" + _response()[:-1] + ",}\n```"
        result = _parse_result(text)
        self.assertEqual(result.observations, "学习阶段与解锁规则")
        with self.assertRaisesRegex(DocumentRecognitionError, "完整、合法"):
            _parse_result('{"observations":"未完成')

    def test_object_issues_and_questions_are_normalized_without_losing_fields(self):
        """模型常见的对象型提示保留全部字段，不再因此丢弃整份识别结果。"""
        data = json.loads(_response())
        data["issues"] = [{"type": "ambiguity", "description": "解锁条件不明确"}, "保留原提示"]
        data["questions"] = [{"question": "由谁确认完成？", "reason": "缺少责任人"}]
        result = _parse_result(json.dumps(data, ensure_ascii=False))
        self.assertEqual(result.issues, ["类型：ambiguity；描述：解锁条件不明确", "保留原提示"])
        self.assertEqual(result.questions, ["问题：由谁确认完成？；原因：缺少责任人"])

    def test_output_budget_terminal_state_is_explicit(self):
        """两种 SDK 的长度终态都明确报错，不再降级成通用结构错误。"""
        settings = Settings(model_base_url="https://model.invalid", model_api_key="fixture", model_name="fixture")
        material = parse_requirement_file(_request()).entries[0]
        if anthropic is not None:
            anthropic_client = SimpleNamespace(messages=SimpleNamespace(
                stream=lambda **_kwargs: _AnthropicStream(stop_reason="max_tokens"),
            ))
            with patch("app.services.requirement_document_recognition.anthropic.AsyncAnthropic", return_value=anthropic_client), \
                 self.assertRaisesRegex(DocumentRecognitionError, "输出预算"):
                asyncio.run(_stream_anthropic(settings, material, "length-test"))

        openai_stream = _OpenAIStream(finish_reason="length")
        openai_client = SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=openai_stream)),
        ))
        with patch("app.services.requirement_document_recognition.openai.AsyncOpenAI", return_value=openai_client), \
             self.assertRaisesRegex(DocumentRecognitionError, "输出预算"):
            asyncio.run(_stream_openai(settings, material, "length-test"))

    def test_structure_log_contains_field_paths_but_not_material_text(self):
        """结构诊断只保留字段路径与错误类型，不记录模型正文或字段值。"""
        private_text = "用户私密材料正文"
        with self.assertLogs("app.services.requirement_document_recognition", "WARNING") as logs, \
             self.assertRaises(DocumentRecognitionError):
            _parse_result(json.dumps({"observations": private_text, "visualNotes": 1}))
        output = "\n".join(logs.output)
        self.assertIn("visualNotes", output)
        self.assertIn("type", output)
        self.assertNotIn(private_text, output)

    def test_strict_schema_and_safe_upstream_errors(self):
        """额外字段不回退接受，上游异常正文和秘密不会进入公开错误。"""
        async def invalid_result():
            """模拟模型添加未声明 materialId 的响应。"""
            with patch("app.services.requirement_document_recognition._stream_text",
                       new=AsyncMock(return_value=_response(materialId="forged"))):
                await recognize_requirement_file(_request(), _Settings())

        with self.assertRaisesRegex(DocumentRecognitionError, "完整、合法"):
            asyncio.run(invalid_result())

        async def failed_request():
            """模拟包含敏感细节的上游异常，只暴露通用诊断。"""
            with patch("app.services.requirement_document_recognition._stream_text",
                       new=AsyncMock(side_effect=RuntimeError("secret-key and private material"))):
                await recognize_requirement_file(_request(), _Settings())

        with self.assertRaises(DocumentRecognitionError) as caught:
            asyncio.run(failed_request())
        self.assertNotIn("secret-key", str(caught.exception))
        self.assertNotIn("private material", str(caught.exception))


class LongMaterialRecognitionTests(unittest.IsolatedAsyncioTestCase):
    """用生产识别与 AG-UI 编排验证分段覆盖、预算、补试和失败终态。"""

    async def test_all_segments_contribute_to_bounded_summary_and_retry_only_failed_one(self):
        """模拟中间断流；汇总不含全文，结尾权限和真实证据仍进入结果。"""
        request = _long_request()
        entry = parse_requirement_file(request).entries[0]
        expected = [chunk.render(entry.content) for chunk in split_material_for_model(entry)]
        self.assertGreaterEqual(len(expected), 3)
        calls: list[str] = []
        summaries: list[list[dict]] = []
        tail_fact = {"source": "行 148", "text": "仅管理员可导出。"}
        start_fact = {"source": "行 2", "text": "支持报表导出。"}

        async def model(_settings, part, _session, timing):
            """根据真实模型输入生成不同证据；第二段第一次响应中断。"""
            self.assertLessEqual(len(part.content.encode("utf-8")), MATERIAL_MODEL_INPUT_BYTES)
            if part.phase == "summary":
                self.assertNotIn("甲" * 100, part.content)
                notes = json.loads(part.content)
                summaries.append(notes)
                facts = [fact for note in notes for fact in note["facts"]]
                # 中间摘要尽量逼近结果配额，确认能继续递归；最后才综合首尾权限。
                if {"行 2", "行 148"} <= {fact["source"] for fact in facts}:
                    return _response(observations="支持报表导出，但仅管理员可导出。",
                                     facts=[start_fact, {"text": "伪造事实", "source": "行 999"}], inferences=[])
                return _response(observations="乙" * 2600, facts=facts, inferences=[], questions=[])
            calls.append(part.content)
            if part.content == expected[1] and calls.count(expected[1]) == 1:
                timing.connected = timing.started
                timing.receive("不完整响应")
                raise httpx.RemoteProtocolError("不得记录的上游内容")
            facts = [fact for fact in (start_fact, tail_fact) if fact["text"] in part.content]
            return _response(observations="丙" * 3500, facts=facts,
                             inferences=[], questions=[])

        with patch("app.services.requirement_document_recognition._stream_text", side_effect=model), \
             patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0), \
             self.assertLogs("app.services.requirement_document_recognition", "WARNING") as logs:
            events = await _collect_file_events(request, _Settings())
        self.assertEqual(Counter(calls), Counter([*expected, expected[1]]))
        self.assertGreater(len(summaries), 1)
        self.assertNotIn("不得记录的上游内容", "\n".join(logs.output))
        self.assertIn("outcome=stream_interrupted", "\n".join(logs.output))
        payload = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(len(payload["entries"]), 1)
        material = payload["entries"][0]
        self.assertEqual(material["materialId"], entry.material_id)
        self.assertIn("仅管理员可导出", material["observations"])
        self.assertIn({**tail_fact, "certainty": "fact"}, material["sourceLocations"])
        self.assertNotIn("伪造事实", json.dumps(material, ensure_ascii=False))
        progress = [event["snapshot"]["requirementMaterial"]["progress"] for event in events
                    if event["type"] == "STATE_SNAPSHOT" and event["snapshot"]["requirementMaterial"].get("progress")]
        columns = [item["percent"] for item in progress]
        self.assertEqual(columns, sorted(columns))
        self.assertTrue(any("正在补试第 2 段" in item["message"] for item in progress))
        self.assertIn("正在汇总各段识别结果…", [item["message"] for item in progress])

    async def test_failed_segment_never_publishes_partial_success(self):
        """两次断流只产生一次补试、结构化失败和完整 AG-UI 终态。"""
        request = _long_request()
        entry = parse_requirement_file(request).entries[0]
        failed = split_material_for_model(entry)[1].render(entry.content)
        attempts = Counter()

        async def model(_settings, part, _session, _timing):
            """指定第 2 段失败，其他并发请求的先后不参与断言。"""
            self.assertEqual(part.phase, "fragment")
            attempts[part.content] += 1
            if part.content == failed:
                raise _IncompleteStreamError()
            return _response()

        with patch("app.services.requirement_document_recognition._stream_text", side_effect=model), \
             patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0):
            events = await _collect_file_events(request, _Settings())
        payload = events[-1]["result"]["requirementMaterial"]
        self.assertEqual((events[0]["type"], events[-1]["type"]), ("RUN_STARTED", "RUN_FINISHED"))
        self.assertTrue({"CUSTOM", "STATE_SNAPSHOT", "TEXT_MESSAGE_END"} <= {event["type"] for event in events})
        self.assertEqual(payload["status"], "failed")
        self.assertRegex(payload["error"]["message"], r"第 2/\d+ 段识别失败.*中途断开")
        self.assertNotIn("entries", payload)
        self.assertEqual(attempts.pop(failed), 2)
        self.assertTrue(all(count == 1 for count in attempts.values()))

    async def test_refines_output_limit_without_restarting_successful_segment(self):
        """输出超限只拆当前段，所有后续请求继续沿原顺序完成。"""
        request = _long_request()
        phases = []
        calls = []

        async def model(_settings, part, _session, _timing):
            """第二个模型请求产生输出超限，后续返回完整结构。"""
            if part.phase == "fragment":
                self.assertLessEqual(len(part.content.encode("utf-8")), MATERIAL_MODEL_INPUT_BYTES)
                calls.append(part.content)
                if len(calls) == 2:
                    raise _ModelOutputLimit("材料识别结果超出模型输出预算。")
            return _response()

        with patch("app.services.requirement_document_recognition._stream_text", side_effect=model):
            result = await recognize_requirement_file(request, _Settings(), phases.append)
        self.assertEqual(len(result["entries"]), 1)
        self.assertEqual(calls.count(calls[0]), 1)
        self.assertIn("refining", [event["phase"] for event in phases])
        self.assertTrue(any("仅管理员可导出。" in content for content in calls))

    async def test_total_budget_cancels_current_segment_without_retry(self):
        """挂起的分段由同一总预算取消，不重启并且不开始汇总。"""
        cancelled = asyncio.Event()
        settings = _Settings()
        settings.material_model_total_timeout_seconds = 0.15

        async def model(*_args):
            """模拟读取永远挂起，验证上游调用收到取消。"""
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        with patch("app.services.requirement_document_recognition._stream_text", side_effect=model) as stream, \
             self.assertRaisesRegex(DocumentRecognitionError, "总时间上限"):
            await recognize_requirement_file(_long_request(), settings)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(stream.await_count, 3)

    async def test_missing_sdk_terminal_event_is_not_success(self):
        """完整 JSON 也不能替代原生 SDK 完成标记，防止中途结束被标成功。"""
        entry = parse_requirement_file(_request()).entries[0]
        settings = Settings(model_base_url="https://model.invalid", model_api_key="fixture", model_name="fixture")
        openai_client = SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=_OpenAIStream(finish_reason=None))),
        ))
        if anthropic is not None:
            anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: _AnthropicStream(finished=False)))
            with patch("app.services.requirement_document_recognition.anthropic.AsyncAnthropic", return_value=anthropic_client), \
                 self.assertRaises(_IncompleteStreamError):
                await _stream_anthropic(settings, entry, "incomplete-anthropic")
        with patch("app.services.requirement_document_recognition.openai.AsyncOpenAI", return_value=openai_client), \
             self.assertRaises(_IncompleteStreamError):
            await _stream_openai(settings, entry, "incomplete-openai")

    def test_html_and_summary_prompts_preserve_interaction_trigger_chains(self):
        """HTML 识别与分段汇总提示词必须显式要求保留触发元素到界面反馈的完整交互链。"""
        from app.services.requirement_document_recognition import _RecognitionInput, _prompt

        html_fragment = _prompt(_RecognitionInput(name="board.html", kind="html", content="<div/>", phase="fragment"))
        html_summary = _prompt(_RecognitionInput(name="board.html", kind="html", content="{}", phase="summary"))
        self.assertIn("触发元素 + 触发方式", html_fragment)
        self.assertIn("pointerdown", html_fragment)
        self.assertIn("必须经过润色", html_fragment)
        self.assertIn("触发元素 + 触发方式", html_summary)
        self.assertIn("侧栏/抽屉/弹窗", html_summary)
        self.assertIn("业务人员一眼能看懂的中文需求说明", html_summary)
        doc_fragment = _prompt(_RecognitionInput(name="prd.docx", kind="document", content="内容", phase="fragment"))
        self.assertIn("必须经过润色", doc_fragment)


class _StalledStream(_StreamBase):
    """按场景交付 SDK 形状事件，随后挂起并验证超时退出流。"""

    def __init__(self, provider: str, *, text: str | None = None, whitespace_only: bool = False):
        """保存不联网的事件流和退出标记，不保存任何真实材料。"""
        self.provider = provider
        self.text = text
        self.whitespace_only = whitespace_only
        self.closed = False

    async def __aexit__(self, *_args):
        """模拟 SDK 上下文退出时释放当前流。"""
        self.closed = True

    async def __aiter__(self):
        """先发送分析元数据与可选空白/正文，之后一直等待。"""
        if self.provider == "anthropic":
            yield SimpleNamespace(type="message_start")
            yield SimpleNamespace(type="content_block_start", content_block=SimpleNamespace(type="thinking"))
            yield SimpleNamespace(
                type="content_block_delta",
                delta=SimpleNamespace(type="thinking_delta", thinking="私密思考过程"),
            )
            if self.whitespace_only:
                yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="  \n\t"))
            if self.text is not None:
                yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=self.text))
        else:
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(role="assistant", content=None, reasoning_content="私密思考过程"), finish_reason=None,
            )])
            if self.whitespace_only:
                yield SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content="  \n\t"), finish_reason=None,
                )])
            if self.text is not None:
                yield SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content=self.text), finish_reason=None,
                )])
        await asyncio.Future()


class SlowRecognitionTests(unittest.IsolatedAsyncioTestCase):
    """复现建流后迟迟无正文、正文停止更新和分段并发故障。"""

    def setUp(self):
        """准备完全合成的请求与最小配置，不读取用户材料或访问模型。"""
        self.request = _request()
        self.entry = parse_requirement_file(self.request).entries[0]

    def _settings(self, provider: str, *, first_text: float = 0.02, idle: float = 0.02) -> Settings:
        """构造与指定原生 SDK 匹配的本地测试配置，不发起真实网络请求。"""
        return Settings(
            model_provider=provider, model_base_url="https://model.invalid",
            model_api_key="fixture", model_name="fixture",
            material_file_first_text_timeout_seconds=first_text,
            material_file_text_idle_timeout_seconds=idle,
        )

    def _sdk_patch(self, provider: str, factory):
        """为两家原生 SDK 安装按次返回模拟流的测试客户端。"""
        if provider == "anthropic":
            client = SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: factory()))
            return patch("app.services.requirement_document_recognition.anthropic.AsyncAnthropic", return_value=client)
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=lambda **_kwargs: factory()))))
        return patch("app.services.requirement_document_recognition.openai.AsyncOpenAI", return_value=client)

    async def test_first_text_deadline_ignores_analysis_and_whitespace_and_closes_stream(self):
        """建流后收到分析事件或纯空白均不续期，关闭流、补试一次并明确失败。"""
        from app.services.requirement_document_recognition import _recognize_part

        for provider in _DOC_PROVIDERS:
            streams = [_StalledStream(provider, whitespace_only=True), _StalledStream(provider, whitespace_only=True)]
            pending = iter(streams)
            retries: list[str] = []
            entry = _RecognitionInput(self.entry.name, self.entry.kind, "[{}]", "summary")

            async def on_retry(reason: str) -> None:
                """记录传给上层的安全补试原因。"""
                retries.append(reason)

            with self.subTest(provider=provider), \
                 self._sdk_patch(provider, lambda: next(pending)), \
                 patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0), \
                 self.assertLogs("app.services.requirement_document_recognition", "WARNING") as logs, \
                 self.assertRaisesRegex(DocumentRecognitionError, "未及时返回正文"):
                await _recognize_part(self._settings(provider), entry, "first-text", on_retry, part=1)
            self.assertTrue(all(stream.closed for stream in streams))
            self.assertEqual(retries, ["first_text_timeout"])
            output = "\n".join(logs.output)
            self.assertIn("outcome=first_text_timeout", output)
            self.assertNotIn("私密思考过程", output)

    async def test_text_idle_deadline_and_milestone_logs(self):
        """收到非空白正文后切换空窗时限，记录完整里程碑且不泄露正文。"""
        from app.services.requirement_document_recognition import _recognize_part

        for provider in _DOC_PROVIDERS:
            streams = [_StalledStream(provider, text=_response()), _StalledStream(provider, text=_response())]
            pending = iter(streams)
            retries: list[str] = []

            async def on_retry(reason: str) -> None:
                """记录正文停滞后的补试分类。"""
                retries.append(reason)

            with self.subTest(provider=provider), \
                 self._sdk_patch(provider, lambda: next(pending)), \
                 patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0), \
                 self.assertLogs("app.services.requirement_document_recognition", "WARNING") as logs, \
                 self.assertRaisesRegex(DocumentRecognitionError, "正文长时间未更新"):
                await _recognize_part(self._settings(provider, first_text=0.5, idle=0.02), self.entry, "idle", on_retry)
            self.assertTrue(all(stream.closed for stream in streams))
            self.assertEqual(retries, ["text_idle_timeout"])
            diagnostic = logs.output[-1]
            self.assertIn("outcome=text_idle_timeout", diagnostic)
            for key in ("stream_after=", "first_event_after=", "first_reasoning_after=", "first_text_after=", "last_text_after="):
                self.assertIn(key, diagnostic)
                self.assertNotIn(f"{key}-", diagnostic)
            self.assertNotIn("私密思考过程", diagnostic)
            self.assertNotIn("学习阶段与解锁规则", diagnostic)

    async def test_short_material_slow_first_text_shrinks_once_with_clean_ag_ui_progress(self):
        """较大短材料（≥32 KiB）首段正文超时后缩小一次，进度文案不含无效的第 0 段。"""
        raw = ("# 短文档\n" + "规则说明与限制条件。".join(f"条款{i}" for i in range(1100)) + "\n").encode("utf-8")
        request = MaterialFileRequest(kind="document", name="短文档.md", mediaType="text/markdown",
                                      data=base64.b64encode(raw).decode("ascii"))
        provider = "anthropic" if anthropic is not None else "openai"
        stalled = _StalledStream(provider)
        seen: list[str] = []
        original_stream = _stream_anthropic if provider == "anthropic" else _stream_openai

        async def stream(settings, part, session, timing=None):
            """首次调用走真实慢流触发首段正文超时，拆分后的子段和汇总立即返回。"""
            seen.append(part.content)
            if len(seen) == 1:
                return await original_stream(settings, part, session, timing)
            return _response(observations=f"摘要 {len(seen)}", facts=[], inferences=[])

        with self._sdk_patch(provider, lambda: stalled), \
             patch("app.services.requirement_document_recognition._stream_text", side_effect=stream):
            events = await _collect_file_events(request, self._settings(provider, first_text=0.02, idle=0.5))
        self.assertTrue(stalled.closed)
        self.assertEqual(len(seen), 4)
        self.assertLess(len(seen[1]), len(seen[0]))
        self.assertLess(len(seen[2]), len(seen[0]))
        self.assertNotEqual(seen[1], seen[2])
        payload = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(payload["status"], "completed")
        messages = [event["snapshot"]["requirementMaterial"]["progress"]["message"] for event in events
                    if event["type"] == "STATE_SNAPSHOT" and event["snapshot"]["requirementMaterial"].get("progress")]
        self.assertTrue(any("拆分为较小片段后重试" in message for message in messages))
        self.assertTrue(all("第 0 段" not in message for message in messages))

    async def test_small_chunk_slow_first_text_retries_without_splitting(self):
        """小于 32 KiB 的文档首段超时不拆碎，只补试一次并明确报错。"""
        raw = ("# 小文档\n" + "规则说明。".join(f"条款{i}" for i in range(180)) + "\n").encode("utf-8")
        request = MaterialFileRequest(kind="document", name="小文档.md", mediaType="text/markdown",
                                      data=base64.b64encode(raw).decode("ascii"))
        provider = "anthropic" if anthropic is not None else "openai"
        streams: list[_StalledStream] = []

        def make_stream():
            """记录每次请求生成的模拟流。"""
            stream = _StalledStream(provider)
            streams.append(stream)
            return stream

        with self._sdk_patch(provider, make_stream), \
             patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0):
            events = await _collect_file_events(request, self._settings(provider, first_text=0.015, idle=0.5))
        payload = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(payload["status"], "failed")
        self.assertIn("未及时返回正文", payload["error"]["message"])
        self.assertEqual(len(streams), 2)
        self.assertTrue(all(stream.closed for stream in streams))

    async def test_short_material_transient_retry_uses_single_material_message(self):
        """未拆分的短材料遇到瞬态断流时，不展示分段计数。"""
        mock = AsyncMock(side_effect=[_IncompleteStreamError(), _response()])
        with patch("app.services.requirement_document_recognition._stream_text", new=mock), \
             patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0):
            events = await _collect_file_events(self.request, _Settings())
        messages = [event["snapshot"]["requirementMaterial"]["progress"]["message"] for event in events
                    if event["type"] == "STATE_SNAPSHOT" and event["snapshot"]["requirementMaterial"].get("progress")]
        self.assertIn("模型响应中途断开，正在补试…", messages)
        self.assertTrue(all("第 0 段" not in message for message in messages))

    async def test_slow_split_only_shrinks_one_generation(self):
        """首段超时只缩小一代，子段再次首段超时只补试而不再继续细分。"""
        raw = ("# 慢文档\n" + "规则说明与限制条件。".join(f"条款{i}" for i in range(1100)) + "\n").encode("utf-8")
        request = MaterialFileRequest(kind="document", name="慢文档.md", mediaType="text/markdown",
                                      data=base64.b64encode(raw).decode("ascii"))
        provider = "anthropic" if anthropic is not None else "openai"
        stalled_streams: list[_StalledStream] = []

        def make_stream():
            """每次请求返回一个挂起在分析阶段的流，验证子段不再二次细分。"""
            stream = _StalledStream(provider)
            stalled_streams.append(stream)
            return stream

        with self._sdk_patch(provider, make_stream), \
             patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0):
            events = await _collect_file_events(request, self._settings(provider, first_text=0.015, idle=0.5))
        payload = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(payload["status"], "failed")
        self.assertRegex(payload["error"]["message"], r"第 [12]/2 段识别失败.*未及时返回正文")
        # 1 次原请求触发拆分 + 最多 2 个并发子段各 2 次尝试（总调用 <= 5，绝不递归放大）。
        self.assertLessEqual(len(stalled_streams), 5)
        self.assertTrue(all(stream.closed for stream in stalled_streams))

    async def test_multi_segments_overlap_slow_work_at_three_concurrency_and_keep_summary_order(self):
        """6 段 HTML 中第 1 段变慢时其余 5 段按 3 并发推进，汇总保持 1..6 原顺序。"""
        raw = (
            "<html><body>"
            + "".join(f'<section id="page-{i}">页面{i}：{"结构与字段规则。" * 1900}</section>\n' for i in range(1, 7))
            + "</body></html>"
        ).encode("utf-8")
        request = MaterialFileRequest(kind="html", name="六段原型.html", mediaType="text/html",
                                      data=base64.b64encode(raw).decode("ascii"))
        entry = parse_requirement_file(request).entries[0]
        chunks = split_material_for_model(entry)
        self.assertEqual(len(chunks), 6)
        by_content = {chunk.render(entry.content): index for index, chunk in enumerate(chunks, start=1)}
        slow_started = asyncio.Event()
        others_done = asyncio.Event()
        completed: list[int] = []
        summary_orders: list[list[str]] = []
        active = peak = 0

        async def model(_settings, part, _session, _timing):
            """第 1 段等其余 5 段全部完成才返回，验证 3 并发不阻塞，汇总仍按原序。"""
            nonlocal active, peak
            if part.phase == "summary":
                notes = [item["observations"] for item in json.loads(part.content)]
                summary_orders.append(notes)
                return _response(observations="|".join(notes), facts=[], inferences=[])
            index = by_content[part.content]
            active += 1
            peak = max(peak, active)
            try:
                if index == 1:
                    slow_started.set()
                    await asyncio.wait_for(others_done.wait(), timeout=2.0)
                else:
                    await asyncio.wait_for(slow_started.wait(), timeout=2.0)
                    await asyncio.sleep(0)
            finally:
                active -= 1
            completed.append(index)
            if len(completed) == 5:
                others_done.set()
            return _response(observations=f"段{index}", facts=[], inferences=[])

        with patch("app.services.requirement_document_recognition._stream_text", side_effect=model):
            events = await _collect_file_events(request, _Settings())
        payload = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(peak, 3)
        self.assertEqual(len(completed), 6)
        self.assertEqual(completed[-1], 1)
        self.assertEqual(payload["entries"][0]["observations"], "|".join(f"段{i}" for i in range(1, 7)))
        self.assertEqual(summary_orders, [[f"段{i}" for i in range(1, 7)]])
        messages = [event["snapshot"]["requirementMaterial"]["progress"]["message"] for event in events
                    if event["type"] == "STATE_SNAPSHOT" and event["snapshot"]["requirementMaterial"].get("progress")]
        self.assertIn("正在识别材料，已完成 0/6 段…", messages)
        self.assertIn("正在识别材料，已完成 6/6 段…", messages)

    async def test_model_disable_thinking_forwards_extra_body_to_both_sdks(self):
        """开启 MODEL_DISABLE_THINKING 时透传 extra_body，关闭时不附带未声明参数。"""
        anthropic_calls: list[dict] = []
        openai_calls: list[dict] = []

        def fake_anthropic(**kwargs):
            """记录 Anthropic stream 参数并返回最小成功流。"""
            anthropic_calls.append(kwargs)
            return _AnthropicStream()

        async def fake_openai(**kwargs):
            """记录 OpenAI create 参数并返回最小成功流。"""
            openai_calls.append(kwargs)
            return _OpenAIStream()

        openai_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_openai)))
        with patch("app.services.requirement_document_recognition.openai.AsyncOpenAI", return_value=openai_client):
            with patch.dict("os.environ", {"MODEL_DISABLE_THINKING": "true"}):
                await _stream_openai(self._settings("openai"), self.entry, "o-on")
            with patch.dict("os.environ", {"MODEL_DISABLE_THINKING": "false"}):
                await _stream_openai(self._settings("openai"), self.entry, "o-off")
        self.assertEqual(openai_calls[0]["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertNotIn("extra_body", openai_calls[1])

        if anthropic is not None:
            anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=fake_anthropic))
            with patch("app.services.requirement_document_recognition.anthropic.AsyncAnthropic", return_value=anthropic_client):
                with patch.dict("os.environ", {"MODEL_DISABLE_THINKING": "true"}):
                    await _stream_anthropic(self._settings("anthropic"), self.entry, "a-on")
                with patch.dict("os.environ", {"MODEL_DISABLE_THINKING": "false"}):
                    await _stream_anthropic(self._settings("anthropic"), self.entry, "a-off")
            self.assertEqual(anthropic_calls[0]["extra_body"], {"thinking": {"type": "disabled"}})
            self.assertNotIn("extra_body", anthropic_calls[1])

    async def test_failed_segment_cancels_other_in_flight_request(self):
        """任一分段最终失败后立即取消另一在途分段，不进入汇总。"""
        request = _long_request()
        entry = parse_requirement_file(request).entries[0]
        chunks = split_material_for_model(entry)
        first_chunk = chunks[0].render(entry.content)
        other_started = asyncio.Event()
        other_cancelled = asyncio.Event()
        summary_called = False

        async def model(_settings, part, _session, _timing):
            """第 1 段等另一并发段进入等待后再断流，验证失败时回收在途任务。"""
            nonlocal summary_called
            if part.phase == "summary":
                summary_called = True
                return _response()
            if part.content == first_chunk:
                await asyncio.wait_for(other_started.wait(), timeout=2.0)
                raise _IncompleteStreamError()
            other_started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                other_cancelled.set()
                raise

        with patch("app.services.requirement_document_recognition._stream_text", side_effect=model), \
             patch("app.services.requirement_document_recognition._SEGMENT_RETRY_DELAY_SECONDS", 0):
            events = await _collect_file_events(request, _Settings())
        self.assertTrue(other_cancelled.is_set())
        self.assertFalse(summary_called)
        payload = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(payload["status"], "failed")
        self.assertRegex(payload["error"]["message"], r"第 1/\d+ 段识别失败.*中途断开")


if __name__ == "__main__":
    unittest.main()

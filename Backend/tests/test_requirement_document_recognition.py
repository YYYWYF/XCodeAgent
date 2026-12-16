"""文档与 HTML 模型识别的 mock 回归，不发起任何网络请求。"""

from __future__ import annotations

import asyncio
import base64
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import anthropic
import openai

from app.config import Settings

from app.services.requirement_document_parser import MaterialFileRequest, parse_requirement_file
from app.services.requirement_document_recognition import (
    DocumentRecognitionError, _parse_result, _stream_anthropic, _stream_openai, recognize_requirement_file,
)


class _Settings:
    """只提供识别入口需要的材料配置视图。"""

    model_provider = "openai"
    material_model_total_timeout_seconds = 900.0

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

    def __init__(self, stop_reason="end_turn"):
        """保存可替换的模型结束原因。"""
        self.stop_reason = stop_reason

    @property
    def text_stream(self):
        """返回只含一个完整文本分片的异步迭代器。"""
        async def values():
            """交付完整结构文本。"""
            yield _response()
        return values()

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
        active, material, _ = stream.await_args.args
        self.assertIsInstance(active, _Settings)
        self.assertIn("学习者完成当前阶段后解锁下一阶段", material.content)

    def test_native_sdks_use_material_read_timeout(self):
        """两种原生 SDK 都使用材料读取预算，不再写死八十秒。"""
        settings = Settings(model_base_url="https://model.invalid", model_api_key="fixture", model_name="fixture",
                            material_model_timeout_seconds=12.5, material_model_total_timeout_seconds=34.5)
        material = parse_requirement_file(_request()).entries[0]

        async def run():
            """使用模拟流执行两个 SDK 入口，实际传输不会发送网络请求。"""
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
        self.assertEqual(budgets, [34.5, 34.5])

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


if __name__ == "__main__":
    unittest.main()

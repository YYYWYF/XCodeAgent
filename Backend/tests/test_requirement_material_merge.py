"""材料需求正文润色与 AG-UI 协议的本地回归，不访问真实模型或网络。"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import openai

from app.compat.provider_compat import optional_anthropic
from app.config import Settings

anthropic = optional_anthropic()
from app.protocols.requirement_materials import build_requirement_material_stream
from app.services.requirement_material_merge import (
    RequirementMaterialMergeError,
    RequirementMaterialMergeRequest,
    RequirementMaterialMergeResult,
    _parse_description,
    _stream_merge_text,
    merge_requirement_materials,
)

_POLISHED = "应用面向学习者，提供按阶段学习与解锁能力。\n\n用户完成当前阶段后解锁下一阶段。"


class _StreamBase:
    """提供原生 SDK 流式上下文的最小生命周期。"""

    async def __aenter__(self):
        """进入模拟响应流。"""
        return self

    async def __aexit__(self, *_args):
        """退出模拟响应流，不访问网络资源。"""
        return None


class _AnthropicStream(_StreamBase):
    """模拟 Anthropic 正文增量和最终结束原因。"""

    def __init__(self, stop_reason="end_turn"):
        """保存测试结束原因。"""
        self.stop_reason = stop_reason

    @property
    def text_stream(self):
        """交付自然需求正文。"""
        async def values():
            """返回合成正文。"""
            yield _POLISHED
        return values()

    async def get_final_message(self):
        """返回只含结束原因的最终消息。"""
        return SimpleNamespace(stop_reason=self.stop_reason)


class _OpenAIStream(_StreamBase):
    """模拟 OpenAI 正文增量和最终结束原因。"""

    def __init__(self, finish_reason="stop"):
        """保存测试结束原因。"""
        self.finish_reason = finish_reason

    async def __aiter__(self):
        """交付自然需求正文和结束原因。"""
        yield SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content=_POLISHED), finish_reason=self.finish_reason,
        )])


class RequirementMaterialMergeTests(unittest.IsolatedAsyncioTestCase):
    """模型只润色需求正文，过程信息、截断和传输失败均不能成为可用草稿。"""

    def setUp(self) -> None:
        """构造包含原文和一份文档摘要的标准输入。"""
        self.request = RequirementMaterialMergeRequest.model_validate({
            "description": "保留用户手写目标。",
            "materials": [{
                "name": "流程说明.docx", "kind": "document",
                "observations": "阶段完成后解锁下一阶段。", "visualNotes": "两列布局",
                "issues": ["完成标准未说明"],
            }],
        })
        self.settings = Settings(
            model_provider="openai", model_base_url="https://model.invalid/v1",
            model_api_key="test-key", model_name="test-model",
        )

    async def test_model_polish_returns_natural_description(self) -> None:
        """模型输入保留原始事实，输出直接使用自然正文而非材料清单。"""
        with patch(
            "app.services.requirement_material_merge._stream_merge_text", new=AsyncMock(return_value=_POLISHED),
        ) as stream:
            result = await merge_requirement_materials(self.request, self.settings)
        self.assertEqual(result.model_dump(), {"description": _POLISHED})
        content = stream.await_args.args[1]
        self.assertIn("保留用户手写目标", content)
        self.assertIn("阶段完成后解锁下一阶段", content)
        self.assertNotIn("材料识别结果", result.description)
        self.assertNotIn("UI 截图", result.description)

    async def test_merge_forwards_html_interaction_facts_and_rejects_blank_fact(self) -> None:
        """合并请求透传高确定性交互事实，空白事实项被严格 Pydantic 合同拒绝。"""
        from pydantic import ValidationError

        request = RequirementMaterialMergeRequest.model_validate({
            "description": "保留用户目标。",
            "materials": [{
                "name": "排期台.html", "kind": "html",
                "observations": "包含甘特图和右侧详情面板。", "visualNotes": "右侧栏默认隐藏",
                "facts": [
                    "甘特图色块 pointerdown 左键点击选中对应需求并展开右侧详情面板。",
                    "双击色块打开排期段编辑弹窗。",
                ],
            }],
        })
        with patch(
            "app.services.requirement_material_merge._stream_merge_text", new=AsyncMock(return_value=_POLISHED),
        ) as stream:
            await merge_requirement_materials(request, self.settings)
        content = stream.await_args.args[1]
        self.assertIn("展开右侧详情面板", content)
        self.assertIn("双击色块打开排期段编辑弹窗", content)
        with self.assertRaises(ValidationError):
            RequirementMaterialMergeRequest.model_validate({
                "description": "目标",
                "materials": [{"name": "a.html", "kind": "html", "facts": ["   "]}],
            })

    async def test_process_headings_and_empty_output_are_rejected(self) -> None:
        """材料元数据和空响应不能回填为需求描述。"""
        for text in (
            "## 材料识别结果\n\n以下内容为待核对的识别候选，不是已确认事实。",
            "### UI 截图：完整主图.jpg\n可观察事实",
            "### PRD 文档：流程说明.docx\n阶段规则",
            "",
        ):
            with self.subTest(text=text), self.assertRaises(RequirementMaterialMergeError):
                _parse_description(text)
        self.assertEqual(_parse_description(_POLISHED).description, _POLISHED)

    async def test_transient_disconnect_uses_material_budget_and_retries_once(self) -> None:
        """瞬态断连使用材料总预算补试一次，成功正文直接返回。"""
        settings = replace(
            self.settings, material_model_timeout_seconds=12.5, material_model_total_timeout_seconds=34.5,
        )
        stream = AsyncMock(side_effect=[httpx.TransportError("private upstream detail"), _POLISHED])
        retry = AsyncMock()
        budgets = []
        original_timeout = asyncio.timeout

        @asynccontextmanager
        async def capture_timeout(seconds):
            """记录每次模型调用的总预算并保留真实取消语义。"""
            budgets.append(seconds)
            async with original_timeout(seconds):
                yield

        with patch("app.services.requirement_material_merge._stream_merge_text", new=stream), \
             patch("app.services.requirement_material_merge.asyncio.timeout", new=capture_timeout), \
             patch("app.services.requirement_material_merge.asyncio.sleep", new=AsyncMock()):
            result = await merge_requirement_materials(self.request, settings, on_retry=retry)
        self.assertEqual(result.description, _POLISHED)
        self.assertEqual(budgets, [34.5, 34.5])
        self.assertEqual(stream.await_count, 2)
        retry.assert_awaited_once()

    async def test_exhausted_total_timeout_does_not_start_another_call(self) -> None:
        """总时限耗尽直接失败，避免连续等待两轮完整超时。"""
        stream = AsyncMock(side_effect=TimeoutError("private timeout detail"))
        retry = AsyncMock()
        with patch("app.services.requirement_material_merge._stream_merge_text", new=stream), \
             self.assertRaisesRegex(RequirementMaterialMergeError, "超时或连接中断"):
            await merge_requirement_materials(self.request, self.settings, on_retry=retry)
        stream.assert_awaited_once()
        retry.assert_not_awaited()

    async def test_native_sdks_use_material_read_timeout_and_check_terminal_state(self) -> None:
        """两种原生 SDK 都使用材料读取预算，并拒绝长度截断的正文。"""
        settings = replace(
            self.settings, material_model_timeout_seconds=12.5, material_model_total_timeout_seconds=34.5,
        )
        if anthropic is not None:
            anthropic_stream = _AnthropicStream()
            anthropic_client = SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: anthropic_stream))
            with patch("app.services.requirement_material_merge.anthropic.Timeout", wraps=anthropic.Timeout) as timeout, \
                 patch("app.services.requirement_material_merge.anthropic.AsyncAnthropic", return_value=anthropic_client):
                text = await _stream_merge_text(
                    replace(settings, model_provider="anthropic"), "content", "anthropic-test",
                )
            timeout.assert_called_once_with(12.5, connect=8.0)
            self.assertEqual(text, _POLISHED)

        openai_stream = _OpenAIStream()
        openai_client = SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=openai_stream)),
        ))
        with patch("app.services.requirement_material_merge.openai.Timeout", wraps=openai.Timeout) as timeout, \
             patch("app.services.requirement_material_merge.openai.AsyncOpenAI", return_value=openai_client):
            text = await _stream_merge_text(settings, "content", "openai-test")
        timeout.assert_called_once_with(12.5, connect=8.0)
        self.assertEqual(text, _POLISHED)

        if anthropic is not None:
            truncated_client = SimpleNamespace(messages=SimpleNamespace(
                stream=lambda **_kwargs: _AnthropicStream(stop_reason="max_tokens"),
            ))
            with patch("app.services.requirement_material_merge.anthropic.AsyncAnthropic", return_value=truncated_client), \
                 self.assertRaisesRegex(RequirementMaterialMergeError, "输出预算"):
                await _stream_merge_text(
                    replace(settings, model_provider="anthropic"), "content", "anthropic-length",
                )

    async def test_merge_uses_complete_ag_ui_lifecycle(self) -> None:
        """合并动作沿材料端点返回标准开始、自然正文和结束事件。"""
        merged = RequirementMaterialMergeResult(description=_POLISHED)
        payload = {
            "threadId": "merge-thread", "runId": "merge-run",
            "forwardedProps": {"requirementMaterialMerge": self.request.model_dump()},
        }
        with patch(
            "app.protocols.requirement_materials.merge_requirement_materials",
            new=AsyncMock(return_value=merged),
        ) as merge:
            events = [
                json.loads(frame.removeprefix("data: "))
                async for frame in build_requirement_material_stream(payload=payload, settings=self.settings)
            ]
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        result = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["description"], _POLISHED)
        self.assertNotIn("conflicts", result)
        self.assertNotIn("questions", result)
        self.assertTrue(callable(merge.await_args.kwargs.get("on_retry")))

    async def test_file_recognition_uses_same_ag_ui_material_state(self) -> None:
        """文件识别复用材料端点并返回条目，不暴露原始字节或资源内容。"""
        entries = [{
            "materialId": "a" * 64, "name": "规则.md", "kind": "document",
            "observations": "阶段解锁规则", "visualNotes": "", "issues": [], "sourceLocations": [],
        }]
        payload = {
            "threadId": "file-thread", "runId": "file-run",
            "forwardedProps": {"requirementFile": {
                "kind": "document", "name": "规则.md", "mediaType": "text/markdown",
                "data": base64.b64encode(b"# rules\n").decode("ascii"),
            }},
        }
        with patch(
            "app.protocols.requirement_materials.recognize_requirement_file",
            new=AsyncMock(return_value={"entries": entries}),
        ) as recognize:
            events = [
                json.loads(frame.removeprefix("data: "))
                async for frame in build_requirement_material_stream(payload=payload, settings=self.settings)
            ]
        result = events[-1]["result"]["requirementMaterial"]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["entries"], entries)
        self.assertNotIn("data", result)
        self.assertIn("on_progress", recognize.await_args.kwargs)


if __name__ == "__main__":
    unittest.main()

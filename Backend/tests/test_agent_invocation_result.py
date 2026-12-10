"""验证公开调用边界的终态归属、分片聚合、异常与旧调用合同。"""

from asyncio import CancelledError
from types import SimpleNamespace
import unittest

import httpx
import openai
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage

from app.agents.invocation_result import AgentInvocationResult
from app.agents.tool_activity_stream import invoke_agent_with_tool_activity
from app.services.model_transmit_client import ModelTransmitError
from app.services.run_workers import RunCancelledError


class ResultAgent:
    """使用相同消息驱动同步和流式调用，避免真实模型与网络依赖。"""

    def __init__(self, messages, events=None):
        """冻结本次测试的最终消息和可选原始流事件。"""
        self.messages, self.events = messages, events

    def invoke(self, payload):
        """返回完整 Agent state。"""
        return {"messages": self.messages}

    def stream(self, payload, **kwargs):
        """返回指定流或与 invoke 一致的根图最终 state。"""
        yield from self.events if self.events is not None else [((), "values", self.invoke(payload))]


class AgentInvocationResultTests(unittest.TestCase):
    """严格排除子图、工具、旧模型消息和 Token 数带来的误归因。"""

    def call(self, agent, streamed=False, structured=True):
        """通过生产公共入口取得结果。"""
        return invoke_agent_with_tool_activity(
            agent, {}, workspace=None, on_tool_activity=(lambda _: None) if streamed else None,
            return_result=structured,
        )

    def test_sdk_wrapped_stop_remains_cancellation(self):
        """模型 SDK 或转发包装明确取消时仍向上传播，不能归为模型服务失败。"""
        for error in (RunCancelledError("停止"), openai.APIConnectionError(request=httpx.Request("POST", "https://model.invalid")),
                      ModelTransmitError("停止", code="MODEL_TRANSMIT_TRANSPORT_ERROR")):
            if not isinstance(error, RunCancelledError):
                error.__cause__ = RunCancelledError("停止")

            class StoppedAgent:
                """模拟 SDK 在普通与流式调用处传播同一个取消异常。"""

                def invoke(self, payload):
                    """保留异常身份供调度器识别。"""
                    raise error

                def stream(self, payload, **kwargs):
                    """流式调用同样不把取消转成任务结果。"""
                    raise error

            for streamed in (False, True):
                with self.assertRaises(type(error)) as caught:
                    self.call(StoppedAgent(), streamed)
                self.assertIs(caught.exception, error)

    def test_invoke_and_stream_keep_final_assistant_metadata(self):
        """最后一条工具消息不能覆盖模型终态；两种调用方式返回相同事实。"""
        final = AIMessage(content="", response_metadata={
            "finish_reason": "length", "model_name": "provider-model",
            "token_usage": {"completion_tokens": 32768},
        })
        agent = ResultAgent([HumanMessage(content="任务"), final,
                             ToolMessage(content="工具结果", tool_call_id="call")])
        outcomes = [self.call(agent, streamed) for streamed in (False, True)]
        self.assertEqual(outcomes[0].finish_reason, "length")
        self.assertEqual(outcomes[0].usage, {"completion_tokens": 32768})
        self.assertEqual(outcomes[0].model_name_source, "provider_response")
        self.assertFalse(outcomes[0].final_message_has_text)
        self.assertEqual(outcomes[0].finish_reason, outcomes[1].finish_reason)
        self.assertEqual(outcomes[0].usage, outcomes[1].usage)
        self.assertEqual(outcomes[0].text, outcomes[1].text)

    def test_empty_root_final_state_wins_over_child(self):
        """根图空正文仍有确定终态，不能改用较晚子图的成功消息。"""
        root = AIMessage(content="", response_metadata={"finish_reason": "length"})
        child = AIMessage(content="child", response_metadata={"finish_reason": "stop"})
        events = [((), "values", {"messages": [root]}),
                  (("child",), "values", {"messages": [child]})]
        result = self.call(ResultAgent([], events), True)
        self.assertEqual(result.finish_reason, "length")
        self.assertFalse(result.final_message_has_text)

    def test_chunk_metadata_merges_only_within_one_message(self):
        """同一消息的 usage 和终止原因可以分帧，上一轮 length 不得污染本轮。"""
        events = [
            ((), "messages", (AIMessageChunk(content="旧结果", id="old",
                                             response_metadata={"finish_reason": "length"}), {})),
            ((), "messages", (AIMessageChunk(content="", id="new",
                                             usage_metadata={"input_tokens": 10, "output_tokens": 7, "total_tokens": 17}), {})),
            ((), "messages", (AIMessageChunk(content="{}", id="new",
                                             response_metadata={"finish_reason": "stop", "model_name": "actual"}), {})),
        ]
        result = self.call(ResultAgent([], events), True)
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(result.usage["output_tokens"], 7)
        self.assertEqual(result.model_name, "actual")
        # 原文本选择行为保持不变；元数据始终只属于最终模型消息。
        self.assertEqual(result.text, "旧结果{}")

    def test_full_state_does_not_inherit_previous_finish_reason(self):
        """最终消息字段缺失保持未知，而非从较早模型调用补齐。"""
        old = AIMessage(content="old", response_metadata={"finish_reason": "length"})
        result = self.call(ResultAgent([old, AIMessage(content="new")]), True)
        self.assertIsNone(result.finish_reason)
        self.assertEqual(result.usage, {})
        self.assertEqual(result.model_name_source, "unknown")

    def test_placeholder_model_name_is_never_provider_name(self):
        """占位模型名明确标记为配置来源；Anthropic 终止原因也保留。"""
        result = self.call(ResultAgent([AIMessage(content="", response_metadata={
            "model_name": "studio-model", "stop_reason": "max_tokens",
        })]))
        self.assertEqual(result.model_name_source, "configured")
        self.assertEqual(result.stop_reason, "max_tokens")

    def test_default_string_and_original_exceptions_are_preserved(self):
        """未启用结构化模式的调用方继续收到字符串，并保留原异常传播。"""
        self.assertEqual(self.call(ResultAgent([AIMessage(content="done")]), structured=False), "done")
        for error in [ModelTransmitError("private", code="UPSTREAM_TIMEOUT"), ValueError("bug")]:
            with self.subTest(error=type(error).__name__):
                def fail(payload):
                    """模拟调用边界抛出异常。"""
                    raise error
                with self.assertRaises(type(error)):
                    self.call(SimpleNamespace(invoke=fail), structured=False)

    def test_known_provider_errors_are_safe_and_cancellation_propagates(self):
        """只处理模型错误类型或稳定码，不泄露原异常敏感正文。"""
        cases = [
            (ModelTransmitError("Authorization: private", code="UPSTREAM_TIMEOUT"), "model_timeout"),
            (ModelTransmitError("private", code="UPSTREAM_RATE_LIMIT"), "model_invocation_error"),
            (openai.APITimeoutError(request=httpx.Request("POST", "https://example.invalid")), "model_timeout"),
        ]
        for error, expected in cases:
            def fail(payload):
                """模拟已明确类型的模型服务异常。"""
                raise error
            result = self.call(SimpleNamespace(invoke=fail))
            self.assertEqual(result.invocation_error, expected)
            self.assertNotIn("private", str(result))
        for error in [CancelledError(), ValueError("bug")]:
            def fail(payload):
                """模拟取消或代码错误，不能转换为空响应。"""
                raise error
            with self.assertRaises(type(error)):
                self.call(SimpleNamespace(invoke=fail))

    def test_transmit_transport_timeout_keeps_explicit_cause(self):
        """转发包装不能把明确的 HTTP 超时变成普通调用异常。"""
        def fail(payload):
            """保留生产转发客户端的异常因果链。"""
            try:
                raise httpx.ReadTimeout("private response")
            except httpx.TimeoutException as exc:
                raise ModelTransmitError("private", code="MODEL_TRANSMIT_TRANSPORT_ERROR") from exc
        self.assertEqual(self.call(SimpleNamespace(invoke=fail)).invocation_error, "model_timeout")

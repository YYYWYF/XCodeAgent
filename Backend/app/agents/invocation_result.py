"""保留单次主 Agent 的终态事实，不改变默认字符串调用合同。"""

from dataclasses import dataclass, field
from typing import Any

import httpx
import openai
from langchain_core.messages import AIMessageChunk

from app.agents.messages import optional_last_agent_text
from app.compat.provider_compat import optional_anthropic_exceptions
from app.services.model_transmit_client import ModelTransmitError
from app.services.run_workers import is_run_cancelled_error

_ANTHROPIC_TIMEOUT_ERRORS = optional_anthropic_exceptions("APITimeoutError")
_ANTHROPIC_API_ERRORS = optional_anthropic_exceptions("APIError")


@dataclass
class AgentInvocationResult:
    """只携带服务端终态、用量和平台步骤，不保存敏感请求或异常正文。"""

    text: str = ""
    finish_reason: str | None = None
    stop_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    model_name: str | None = None
    model_name_source: str = "unknown"
    invocation_error: str | None = None
    current_step: int | None = None
    current_task_id: str | None = None
    final_message_has_text: bool | None = None
    tool_calls_count: int | None = None
    max_output_tokens: int | None = None


def is_assistant(message: Any) -> bool:
    """只接受正式 assistant 消息，工具和用户消息不能提供模型终态。"""
    return getattr(message, "type", None) in {"ai", "AIMessageChunk"}


def final_assistant(state: dict) -> Any:
    """读取当前主图历史中的最后一条 assistant，不从工具结果取元数据。"""
    return next((message for message in reversed(state.get("messages", []))
                 if is_assistant(message)), None)


def invocation_from_message(text: str, message: Any) -> AgentInvocationResult:
    """以最终消息为唯一来源提取 Provider 元数据，缺失值不从旧消息补齐。"""
    result = AgentInvocationResult(text=text)
    if message is None:
        return result
    metadata = getattr(message, "response_metadata", None) or {}
    result.finish_reason = metadata.get("finish_reason")
    result.stop_reason = metadata.get("stop_reason")
    usage = metadata.get("token_usage") or metadata.get("usage") or getattr(message, "usage_metadata", None)
    result.usage = dict(usage) if isinstance(usage, dict) else {}
    model = metadata.get("model_name") or metadata.get("model")
    if isinstance(model, str) and model.strip():
        result.model_name = model
        result.model_name_source = "configured" if model == "studio-model" else "provider_response"
    result.final_message_has_text = bool(optional_last_agent_text({"messages": [message]}))
    return result


def model_exception_result(exc: Exception) -> AgentInvocationResult | None:
    """仅识别模型 SDK 类型及转发稳定错误码；取消和非模型异常继续传播。"""
    if is_run_cancelled_error(exc):
        return None
    if isinstance(exc, (openai.APITimeoutError, *_ANTHROPIC_TIMEOUT_ERRORS)):
        return AgentInvocationResult(invocation_error="model_timeout")
    if isinstance(exc, ModelTransmitError):
        category = "model_timeout" if exc.code == "UPSTREAM_TIMEOUT" or isinstance(
            exc.__cause__, httpx.TimeoutException
        ) else "model_invocation_error"
        return AgentInvocationResult(invocation_error=category)
    if isinstance(exc, (openai.APIError, *_ANTHROPIC_API_ERRORS)):
        return AgentInvocationResult(invocation_error="model_invocation_error")
    return None


class InvocationMessages:
    """按 namespace 和消息 ID 聚合终态分片，绝不拼接不同模型轮次的元数据。"""

    def __init__(self):
        """初始化每个图最后一条模型消息及其顺序。"""
        self.latest = {}
        self.calls = set()

    def add(self, namespace: tuple, order: int, message: Any, metadata: dict):
        """在同一消息内合并分片；无 ID 时使用 LangGraph 运行身份区分轮次。"""
        if not is_assistant(message):
            return
        identity = getattr(message, "id", None) or metadata.get("langgraph_step")
        previous = self.latest.get(namespace)
        if (previous and identity is not None and previous[1] == identity
                and isinstance(previous[2], AIMessageChunk) and isinstance(message, AIMessageChunk)):
            message = previous[2] + message
        self.latest[namespace] = (order, identity, message)
        for call in getattr(message, "tool_calls", []) or []:
            if call.get("id"):
                self.calls.add((namespace, call["id"]))

    def result(self, text: str, states: dict) -> AgentInvocationResult:
        """根图优先，其次浅层和最新图；完整终态优先于同图流式分片。"""
        candidates = {}
        for namespace, (order, state) in states.items():
            if (message := final_assistant(state)) is not None:
                candidates[namespace] = (order, message)
            for item in state.get("messages", []):
                for call in getattr(item, "tool_calls", []) or []:
                    if call.get("id"):
                        self.calls.add((namespace, call["id"]))
        for namespace, (order, _, message) in self.latest.items():
            candidates.setdefault(namespace, (order, message))
        ranked = sorted(candidates, key=lambda ns: (len(ns), -candidates[ns][0]))
        message = candidates[ranked[0]][1] if ranked else None
        result = invocation_from_message(text, message)
        result.tool_calls_count = len(self.calls)
        return result

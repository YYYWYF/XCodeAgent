"""评测专用模型调用与出站 HTTP 请求尝试采集器（区分逻辑调用、SDK 重试与降级）。"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any
from unittest.mock import patch

import httpx
from langchain_core.callbacks import BaseCallbackHandler

from app.agents.model_business_context import current_model_context
from app.agents.model_factory import create_chat_model as real_create_chat_model
from app.observability.model_usage_callback import _detail_counts, _usage


@dataclass
class HttpAttemptRecord:
    """记录单次实际出站 HTTP 请求尝试，与逻辑模型调用 run_id 及评测执行 ID 关联。"""

    attempt_index: int
    logical_run_id: str | None
    execution_id: str | None
    attempt_kind: str  # initial | sdk_retry | business_retry | fallback
    latency_ms: float
    status_code: int | None = None
    outcome: str = "unknown"  # success | http_error | timeout | network_error | cancelled
    retry_reason: str | None = None
    request_prefix_sha256: str | None = None
    transport_mode: str = "real_http"  # real_http | mock_transport | fault_double

    def to_dict(self) -> dict[str, Any]:
        """将出站请求尝试记录转换为字典。"""
        return asdict(self)


@dataclass
class ModelCallRecord:
    """记录单次逻辑模型调用的观测数据；缺失服务端用量字段保持 None，绝不补零。"""

    run_id: str
    execution_id: str | None = None
    model_role: str = "general"
    provider: str | None = None
    model_name: str | None = None
    business_operation: str | None = None
    business_stage: str | None = None
    call_kind: str = "primary"  # primary | business_retry | fallback
    latency_ms: float | None = None
    ttft_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    uncached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    usage_source: str = "unavailable"
    usage_status: str = "unavailable"
    sdk_retry_count: int | None = None
    http_attempt_count: int | None = None
    is_retry: bool = False
    is_fallback: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """将逻辑模型调用记录转换为字典。"""
        return asdict(self)


def _extract_prefix_sha256(request: httpx.Request) -> str | None:
    """提取聊天请求中固定前缀部分的 SHA-256 摘要，不保存任何敏感正文。"""
    try:
        raw = request.content
        if not raw:
            return None
        payload = json.loads(raw.decode("utf-8"))
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            return None
        # 提取除最后一条动态用户输入外的系统/固定指令前缀；若单条消息则取最后一个动态分隔符之前的前缀。
        prefix_parts: list[str] = []
        if len(messages) > 1:
            for msg in messages[:-1]:
                if isinstance(msg, dict):
                    prefix_parts.append(f"{msg.get('role')}:{msg.get('content')}")
        last_content = str(messages[-1].get("content") or "") if isinstance(messages[-1], dict) else ""
        for marker in (
            "\n\nLatest user input:\n",
            "\nLatest user input:\n",
            "\n\nCurrent user request:\n",
            "\n\nOriginal requirement:\n",
        ):
            if marker in last_content:
                prefix_parts.append(last_content.split(marker, 1)[0])
                break
        if not prefix_parts:
            return None
        return hashlib.sha256("\n---\n".join(prefix_parts).encode("utf-8")).hexdigest()
    except Exception:
        return None


class EvaluationModelCallback(BaseCallbackHandler):
    """按 LangChain run_id 采集逻辑模型调用，并关联同线程出站 HTTP 请求尝试。"""

    run_inline = True

    def __init__(
        self,
        *,
        execution_id: str | None = None,
        model_role: str = "general",
        provider: str | None = None,
        model_name: str | None = None,
        transport_mode: str = "real_http",
    ) -> None:
        """初始化逻辑调用与出站请求尝试采集容器。"""
        self.execution_id = execution_id
        self.model_role = model_role
        self.default_provider = provider
        self.default_model_name = model_name
        self.transport_mode = transport_mode
        self._lock = threading.Lock()
        self._inflight: dict[str, dict[str, Any]] = {}
        self._active_run_stack: list[str] = []
        self._attempts_by_run: dict[str, list[HttpAttemptRecord]] = {}
        self.records: list[ModelCallRecord] = []
        self.http_attempts: list[HttpAttemptRecord] = []

    def current_logical_run_id(self) -> str | None:
        """返回当前正在执行的逻辑模型调用 run_id。"""
        with self._lock:
            return self._active_run_stack[-1] if self._active_run_stack else None

    def record_http_attempt(
        self,
        *,
        latency_ms: float,
        status_code: int | None,
        outcome: str,
        retry_reason: str | None,
        request_prefix_sha256: str | None = None,
        logical_run_id: str | None = None,
        transport_mode: str | None = None,
    ) -> HttpAttemptRecord:
        """登记单次出站 HTTP 请求尝试，自动识别同逻辑调用内的 SDK 重试。"""
        run_id = logical_run_id or self.current_logical_run_id()
        with self._lock:
            bucket = self._attempts_by_run.setdefault(run_id or "__unbound__", [])
            attempt_index = len(bucket) + 1
            prior_reason = bucket[-1].retry_reason if bucket else None
            attempt_kind = "initial" if attempt_index == 1 else "sdk_retry"
            record = HttpAttemptRecord(
                attempt_index=attempt_index,
                logical_run_id=run_id,
                execution_id=self.execution_id,
                attempt_kind=attempt_kind,
                latency_ms=round(latency_ms, 3),
                status_code=status_code,
                outcome=outcome,
                retry_reason=retry_reason if attempt_index == 1 else (prior_reason or retry_reason or "sdk_retry"),
                request_prefix_sha256=request_prefix_sha256,
                transport_mode=transport_mode or self.transport_mode,
            )
            bucket.append(record)
            self.http_attempts.append(record)
            return record

    def on_chat_model_start(self, serialized: dict[str, Any], messages: Any, *, run_id: Any, **kwargs: Any) -> None:
        """记录聊天模型逻辑调用开始时刻。"""
        self._start_run(str(run_id))

    def on_llm_start(self, serialized: dict[str, Any], prompts: Any, *, run_id: Any, **kwargs: Any) -> None:
        """兼容非 chat 接口的模型逻辑调用开始回调。"""
        self._start_run(str(run_id))

    def _start_run(self, key: str) -> None:
        """登记单次逻辑调用的起始时钟、业务操作及活跃栈。"""
        ctx = current_model_context({})
        with self._lock:
            if key in self._inflight:
                return
            self._inflight[key] = {
                "start_ns": time.perf_counter_ns(),
                "first_token_ns": None,
                "business_operation": ctx.get("business_operation"),
                "business_stage": ctx.get("business_stage"),
            }
            self._active_run_stack.append(key)

    def on_llm_new_token(self, token: str, *, run_id: Any, **kwargs: Any) -> None:
        """在流式调用中捕获首 Token 到达时刻以计算 TTFT。"""
        key = str(run_id)
        with self._lock:
            entry = self._inflight.get(key)
            if entry is not None and entry["first_token_ns"] is None and token:
                entry["first_token_ns"] = time.perf_counter_ns()

    def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        """在逻辑调用结束时汇总服务端用量与关联的出站 HTTP 尝试次数。"""
        key = str(run_id)
        ended_ns = time.perf_counter_ns()
        with self._lock:
            entry = self._inflight.pop(key, None)
            if key in self._active_run_stack:
                self._active_run_stack.remove(key)
            linked_attempts = list(self._attempts_by_run.get(key, []))
        if entry is None:
            return
        usage_info = _usage(response, self.default_provider, self.default_model_name)
        details = self._extract_details(response)
        input_tokens = usage_info.get("input_tokens")
        cached = details.get("cached_input_tokens")
        uncached = details.get("uncached_input_tokens")
        if uncached is None and isinstance(input_tokens, int) and isinstance(cached, int):
            uncached = max(0, input_tokens - cached)
        latency_ms = round((ended_ns - entry["start_ns"]) / 1_000_000.0, 3)
        ttft_ms = (
            round((entry["first_token_ns"] - entry["start_ns"]) / 1_000_000.0, 3)
            if entry["first_token_ns"] is not None
            else None
        )
        sdk_retries = sum(1 for item in linked_attempts if item.attempt_kind == "sdk_retry")
        record = ModelCallRecord(
            run_id=key,
            execution_id=self.execution_id,
            model_role=self.model_role,
            provider=usage_info.get("provider"),
            model_name=usage_info.get("name"),
            business_operation=entry.get("business_operation"),
            business_stage=entry.get("business_stage"),
            latency_ms=latency_ms,
            ttft_ms=ttft_ms,
            input_tokens=input_tokens,
            output_tokens=usage_info.get("output_tokens"),
            total_tokens=usage_info.get("total_tokens"),
            cached_input_tokens=cached,
            uncached_input_tokens=uncached,
            reasoning_tokens=details.get("reasoning_tokens"),
            usage_source=str(usage_info.get("usage_source") or "unavailable"),
            usage_status=str(usage_info.get("usage_status") or "unavailable"),
            sdk_retry_count=sdk_retries if linked_attempts else None,
            http_attempt_count=len(linked_attempts) if linked_attempts else None,
            is_retry=sdk_retries > 0,
        )
        with self._lock:
            self.records.append(record)

    def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        """在逻辑调用异常时记录错误并保留全部已发生的出站 HTTP 尝试计数。"""
        key = str(run_id)
        ended_ns = time.perf_counter_ns()
        with self._lock:
            entry = self._inflight.pop(key, None)
            if key in self._active_run_stack:
                self._active_run_stack.remove(key)
            linked_attempts = list(self._attempts_by_run.get(key, []))
        if entry is None:
            return
        latency_ms = round((ended_ns - entry["start_ns"]) / 1_000_000.0, 3)
        sdk_retries = sum(1 for item in linked_attempts if item.attempt_kind == "sdk_retry")
        record = ModelCallRecord(
            run_id=key,
            execution_id=self.execution_id,
            model_role=self.model_role,
            provider=self.default_provider,
            model_name=self.default_model_name,
            business_operation=entry.get("business_operation"),
            business_stage=entry.get("business_stage"),
            latency_ms=latency_ms,
            sdk_retry_count=sdk_retries if linked_attempts else None,
            http_attempt_count=len(linked_attempts) if linked_attempts else None,
            is_retry=sdk_retries > 0,
            error=f"{type(error).__name__}: {error}",
        )
        with self._lock:
            self.records.append(record)

    def _extract_details(self, response: Any) -> dict[str, int]:
        """复用仓库用量解析器，仅提取服务端明确返回的缓存与思考 Token。"""
        output = getattr(response, "llm_output", None) or {}
        details = _detail_counts(output.get("token_usage"))
        for group in getattr(response, "generations", None) or []:
            for generation in group:
                message = getattr(generation, "message", None)
                metadata = getattr(message, "response_metadata", None) or {}
                details.update(_detail_counts(getattr(message, "usage_metadata", None)))
                details.update(_detail_counts(metadata.get("token_usage")))
        return details


@dataclass
class _FakeMessage:
    """极简消息对象，仅用于承载故障注入用例的受控异常文本。"""

    content: str


class _FaultInjectedChatModel:
    """仅用于独立故障注入集的可控模型替身，完整记录逻辑调用与受控尝试。"""

    def __init__(self, *, fault_mode: str, callback: EvaluationModelCallback) -> None:
        """初始化故障类型与采集回调句柄。"""
        self.fault_mode = fault_mode
        self.callback = callback

    def invoke(self, _messages: Any, *args: Any, **kwargs: Any) -> Any:
        """按故障类型抛出异常或返回损坏报文，确保两种路径均留下完整尝试记录。"""
        run_id = f"fault-{self.fault_mode}-{time.perf_counter_ns()}"
        self.callback._start_run(run_id)
        start_ns = time.perf_counter_ns()
        if self.fault_mode == "timeout":
            exc = TimeoutError("Simulated model request timeout")
            self.callback.record_http_attempt(
                latency_ms=(time.perf_counter_ns() - start_ns) / 1_000_000.0,
                status_code=None,
                outcome="timeout",
                retry_reason="timeout",
                logical_run_id=run_id,
                transport_mode="fault_double",
            )
            self.callback.on_llm_error(exc, run_id=run_id)
            raise exc
        if self.fault_mode == "provider_error":
            exc = RuntimeError("Simulated upstream 503 service unavailable")
            self.callback.record_http_attempt(
                latency_ms=(time.perf_counter_ns() - start_ns) / 1_000_000.0,
                status_code=503,
                outcome="http_error",
                retry_reason="http_503",
                logical_run_id=run_id,
                transport_mode="fault_double",
            )
            self.callback.on_llm_error(exc, run_id=run_id)
            raise exc
        content_map = {
            "invalid_json": "not valid json {{{",
            "invalid_schema": '{"intent": "unknown_route", "unexpected": true}',
            "empty_output": "",
        }
        if self.fault_mode not in content_map:
            raise ValueError(f"Unsupported fault_mode: {self.fault_mode}")
        msg = _FakeMessage(content=content_map[self.fault_mode])
        self.callback.record_http_attempt(
            latency_ms=(time.perf_counter_ns() - start_ns) / 1_000_000.0,
            status_code=200,
            outcome="success",
            retry_reason=None,
            logical_run_id=run_id,
            transport_mode="fault_double",
        )
        # 无服务端用量响应，usage 字段保持 None，仅记录本次逻辑调用已执行。
        self.callback.on_llm_end(response=None, run_id=run_id)
        return msg


@contextmanager
def capture_model_calls(
    *,
    execution_id: str | None = None,
    model_role: str = "general",
    fault_mode: str | None = None,
    custom_http_transport: httpx.BaseTransport | None = None,
) -> Iterator[EvaluationModelCallback]:
    """在评测边界同时采集逻辑模型调用与真实出站 httpx 请求尝试（含 SDK 重试）。"""
    transport_mode = (
        "fault_double"
        if fault_mode is not None
        else ("mock_transport" if custom_http_transport is not None else "real_http")
    )
    callback = EvaluationModelCallback(
        execution_id=execution_id,
        model_role=model_role,
        transport_mode=transport_mode,
    )
    orig_sync_send = httpx.Client.send

    def _observed_sync_send(client: httpx.Client, request: httpx.Request, *args: Any, **kwargs: Any) -> httpx.Response:
        """拦截同步 httpx 出站请求，记录每次真实请求尝试、状态码、重试原因与前缀摘要。"""
        start_ns = time.perf_counter_ns()
        prefix_hash = _extract_prefix_sha256(request)
        try:
            response = orig_sync_send(client, request, *args, **kwargs)
        except Exception as exc:
            elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            exc_name = type(exc).__name__
            if "Cancel" in exc_name:
                outcome, reason = "cancelled", exc_name
            elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                outcome, reason = "timeout", exc_name
            else:
                outcome, reason = "network_error", exc_name
            callback.record_http_attempt(
                latency_ms=elapsed_ms,
                status_code=None,
                outcome=outcome,
                retry_reason=reason,
                request_prefix_sha256=prefix_hash,
            )
            raise
        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
        status = response.status_code
        outcome = "success" if 200 <= status < 300 else "http_error"
        retry_reason = None if outcome == "success" else f"http_{status}"
        callback.record_http_attempt(
            latency_ms=elapsed_ms,
            status_code=status,
            outcome=outcome,
            retry_reason=retry_reason,
            request_prefix_sha256=prefix_hash,
        )
        return response

    def _wrapped_create_chat_model(settings: Any, *args: Any, **kwargs: Any) -> Any:
        """在模型创建边界挂载评测回调，并在受控传输验证时注入 httpx MockTransport。"""
        callback.default_provider = getattr(settings, "model_provider", None)
        callback.default_model_name = getattr(settings, "model_name", None)
        if fault_mode is not None:
            return _FaultInjectedChatModel(fault_mode=fault_mode, callback=callback)
        model = real_create_chat_model(settings, *args, **kwargs)
        if custom_http_transport is not None and hasattr(model, "http_client") and model.http_client is not None:
            model.http_client._transport = custom_http_transport
        existing = list(getattr(model, "callbacks", None) or [])
        existing.append(callback)
        model.callbacks = existing
        return model

    targets = (
        "app.agents.model_factory.create_chat_model",
        "app.agents.design_conversation.router.create_chat_model",
        "app.agents.main.requirements_analyzer.create_chat_model",
        "app.agents.technical_planning_conversation.create_chat_model",
        "app.agents.direct_modification.create_chat_model",
    )
    patches = [patch(target, side_effect=_wrapped_create_chat_model) for target in targets]
    if fault_mode is None:
        patches.append(patch.object(httpx.Client, "send", _observed_sync_send))
    for item in patches:
        item.start()
    try:
        yield callback
    finally:
        for item in reversed(patches):
            item.stop()

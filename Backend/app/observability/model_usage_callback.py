"""消费 LangChain 真实用量和单测首轮输入大小，不保存消息正文。"""

from collections import OrderedDict
from threading import Lock
from dataclasses import dataclass
from time import monotonic_ns

from app.observability.model_stream_diagnostics import (
    UNAVAILABLE_RAW_FIELDS, CallbackStreamObservation, RawStreamObservation,
)
from app.observability.model_stream_timing import ModelStreamTiming
from app.observability.model_request_observation import safe_tool_id
from app.observability.frontend_context_observation import claim_frontend_context

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessageChunk

from app.observability.build_instrumentation import Span, finish, record_prompt, start_model, _exception_status, _is_cancelled


def _usage(response, provider, name, stream_usage=None):
    """选用同一份最终 Usage 快照，不叠加重复尾帧或估算缺失字段。"""
    last = None
    output = getattr(response, "llm_output", None) or {}
    for group in getattr(response, "generations", []) or []:
        for generation in group:
            message = getattr(generation, "message", None)
            metadata = getattr(message, "response_metadata", None) or {}
            name = metadata.get("model_name") or metadata.get("model") or name
            provider = metadata.get("model_provider") or provider
            usage = metadata.get("token_usage") or getattr(message, "usage_metadata", None)
            if usage:
                last = usage
    last = stream_usage or last or output.get("token_usage") or {}
    name = output.get("model_name") or name
    values = {}
    for key, provider_key in (("input_tokens", "prompt_tokens"),
                              ("output_tokens", "completion_tokens"),
                              ("total_tokens", "total_tokens")):
        count = last.get(key, last.get(provider_key))
        values[key] = count if type(count) is int and count >= 0 else None
    present = sum(value is not None for value in values.values())
    return {**values, "provider": provider, "name": name,
            "usage_source": "provider" if present else "unavailable",
            "usage_status": "complete" if present == 3 else "partial" if present else "unavailable"}


def _detail_counts(usage):
    """只提取供应商明确给出的思考和缓存命中 Token 数。"""
    result = {}
    if not isinstance(usage, dict):
        return result
    for field, normalized, key, raw_sections in (
        ("reasoning_tokens", "output_token_details", "reasoning", ("completion_tokens_details", "output_tokens_details")),
        ("cached_input_tokens", "input_token_details", "cache_read", ("prompt_tokens_details", "input_tokens_details")),
        ("cached_write_input_tokens", "input_token_details", "cache_creation", ()),
        ("uncached_input_tokens", "", "", ()),
    ):
        raw_key = "reasoning_tokens" if field == "reasoning_tokens" else "cached_tokens"
        candidates = [usage.get(field)]
        if field == "cached_input_tokens":
            candidates.extend((usage.get("cache_read_input_tokens"), usage.get("prompt_cache_hit_tokens"),
                               usage.get("cached_tokens")))
        elif field == "cached_write_input_tokens":
            candidates.append(usage.get("cache_creation_input_tokens"))
        elif field == "uncached_input_tokens":
            candidates.append(usage.get("prompt_cache_miss_tokens"))
        for section in raw_sections:
            details = usage.get(section)
            if isinstance(details, dict):
                candidates.append(details.get(raw_key))
        details = usage.get(normalized)
        if isinstance(details, dict):
            tier_counts = [details.get(prefix + key) for prefix in ("priority_", "flex_")]
            if field == "cached_write_input_tokens":
                tier_counts = [details.get(tier) for tier in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")]
            tier_counts = [count for count in tier_counts if type(count) is int and count >= 0]
            candidates.extend((sum(tier_counts) if tier_counts else None, details.get(key)))
        value = next((count for count in candidates if type(count) is int and count >= 0), None)
        if value is not None:
            result[field] = value
    return result


def _terminal_details(response):
    """只读取首候选的终态元数据及已合并的供应商用量。"""
    output = getattr(response, "llm_output", None) or {}
    details = _detail_counts(output.get("token_usage"))
    groups = getattr(response, "generations", None) or []
    generation = next((group[0] for group in groups if group), None)
    message = getattr(generation, "message", None)
    metadata = getattr(message, "response_metadata", None) or {}
    info = getattr(generation, "generation_info", None) or {}
    details.update(_detail_counts(getattr(message, "usage_metadata", None)))
    details.update(_detail_counts(metadata.get("token_usage")))
    reason = (info.get("finish_reason") or metadata.get("finish_reason")
              or info.get("stop_reason") or metadata.get("stop_reason"))
    return details, reason if isinstance(reason, str) and reason else None, message


def _raw_usage(raw, provider):
    """标准化供应商原始用量；Anthropic 原始 input 不含缓存读取和写入。"""
    if provider != "anthropic":
        return raw
    source = dict(raw)
    base = raw.get("input_tokens")
    if type(base) is int:
        source["input_tokens"] = base + sum(raw.get(key, 0) for key in (
            "cache_read_input_tokens", "cache_creation_input_tokens",
        ))
        if type(raw.get("output_tokens")) is int:
            source["total_tokens"] = source["input_tokens"] + raw["output_tokens"]
    return source


def _capture_context(current, ended_ns):
    """只在同一父尝试串行发起相邻模型调用时比较消息序列。"""
    span = current.span
    raw = current.raw
    if raw is None or raw.request_digest is None:
        return
    history_key = (span.parent, span.extra.get("attempt_id"))
    sequence = raw.request_digest
    with span.trace.lock:
        previous = span.trace.model_contexts.get(history_key)
        # 并行先发后结束时不能用更晚调用充当前序。
        if previous is not None and previous[0] < span.started < previous[1]:
            span.trace.model_contexts[history_key] = (span.started, ended_ns, sequence)
            return
        if previous is not None and previous[0] >= span.started:
            return
        if len(span.trace.model_contexts) < 128 or previous is not None:
            span.trace.model_contexts[history_key] = (span.started, ended_ns, sequence)
    old = previous[2] if previous else None
    raw.request_fields["context_change"] = (
        "initial" if old is None else "unchanged" if sequence == old else
        "append" if sequence[:len(old)] == old else "trimmed" if sequence and old[-len(sequence):] == sequence
        else "changed"
    )


def transmit_request_id(context):
    """从既有调用上下文提取每次请求身份，用于关联标准流式入口。"""
    if isinstance(context, tuple) and len(context) == 2 and isinstance(context[1], dict):
        request_id = context[1].get("requestId")
        if isinstance(request_id, str) and request_id:
            return request_id
    return None


@dataclass
class ModelCallState:
    """隔离每次模型调用的 Span、最新用量快照和首增量时钟。"""

    span: Span
    timing: ModelStreamTiming
    callback: CallbackStreamObservation
    raw: RawStreamObservation | None
    request_id: str | None = None
    stream_usage: dict | None = None
    stream_details: dict | None = None
    frontend_context: dict | None = None


class BuildModelUsageCallback(BaseCallbackHandler):
    """同一个 LangChain run_id 恰好产生一次终态片段。"""

    run_inline = True

    def __init__(self, provider, name, *, transport="direct"):
        """保存直连模型标识，并为可能中断的调用保留有限的在途表。"""
        self.provider = provider
        self.name = name
        self.transport = transport
        self.inflight = OrderedDict()
        self.transmit_runs = {}
        self.lock = Lock()

    def transport_observation(self, *, run_manager, context):
        """优先使用子 Run 身份，标准流入口缺少 manager 时使用已有请求身份。"""
        with self.lock:
            if run_manager is not None:
                run_id = run_manager.run_id
            else:
                runs = self.transmit_runs.get(transmit_request_id(context))
                run_id = next(iter(runs)) if runs and len(runs) == 1 else None
            current = self.inflight.get(run_id)
            return current.raw if current is not None else None

    def direct_observation(self, run_id):
        """按真实 Callback Run ID 获取直连 SDK 观测对象。"""
        with self.lock:
            current = self.inflight.get(run_id)
            return current.raw if current is not None else None

    def _forget_request(self, current, run_id):
        """在已有锁中清理请求索引，包括异常、取消和上限淘汰。"""
        if current.request_id is not None:
            runs = self.transmit_runs[current.request_id]
            runs.discard(run_id)
            if not runs:
                del self.transmit_runs[current.request_id]

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        """入栈时捕获并发上下文，只统计单测首轮的实际消息长度。"""
        try:
            span = start_model()
            if span is None:
                return
            span.extra["callback_run_id"] = str(run_id)
            parent_id = kwargs.get("parent_run_id")
            if parent_id is not None:
                span.extra["callback_parent_run_id"] = str(parent_id)
            raw = RawStreamObservation()
            frontend = claim_frontend_context(messages)
            if frontend:
                span.extra.update(frontend_active_task_id=frontend[1], frontend_active_step_id=frontend[2])
            request_id = None
            if self.transport == "transmit" and kwargs.get("batch_size", 1) == 1:
                request_id = transmit_request_id((kwargs.get("invocation_params") or {}).get("_transmit_context"))
            with self.lock:
                previous = self.inflight.get(run_id)
                if previous is not None:
                    self._forget_request(previous, run_id)
                self.inflight[run_id] = ModelCallState(
                    span, ModelStreamTiming(span.started), CallbackStreamObservation(), raw, request_id,
                    frontend_context=frontend[0] if frontend else None,
                )
                if request_id is not None:
                    self.transmit_runs.setdefault(request_id, set()).add(run_id)
                evicted = None
                if len(self.inflight) > 1024:
                    evicted_id, evicted = self.inflight.popitem(last=False)
                    self._forget_request(evicted, evicted_id)
            if evicted is not None:
                self._publish(evicted, None, "interrupted", monotonic_ns())
            if span.trace.business_stage == "unit_test" and span.extra.get("model_round") == 1 and messages:
                first_request = messages[0]
                record_prompt(
                    "\n".join(message.text for message in first_request),
                    task_context="\n".join(message.text for message in first_request if message.type == "human"),
                )
        except Exception:
            pass

    def on_llm_new_token(self, token, *, chunk=None, run_id, **kwargs):
        """对累计 Usage 尾帧取最新快照，Anthropic 的分段用量沿用 SDK 聚合。"""
        try:
            observed_ns = monotonic_ns()
            with self.lock:
                current = self.inflight.get(run_id)
                if current is not None:
                    current.timing.observe(token, chunk, observed_ns=observed_ns)
                    current.callback.observe(token, chunk, observed_ns,
                                             supplemental=current.raw is not None and current.raw.supplemental)
        except Exception:
            pass
        if self.provider == "anthropic" or chunk is None:
            return
        try:
            message = getattr(chunk, "message", None)
            meta = getattr(message, "response_metadata", None) or {}
            usage = meta.get("token_usage") or getattr(message, "usage_metadata", None)
            if not isinstance(usage, dict) or not usage:
                return
            with self.lock:
                current = self.inflight.get(run_id)
                if current is not None:
                    # 仅读取标准 Token 数字，不保存供应商其他元数据。
                    keys = ("input_tokens", "prompt_tokens", "output_tokens", "completion_tokens", "total_tokens")
                    snapshot = {key: usage[key] for key in keys if type(usage.get(key)) is int}
                    if snapshot:
                        current.stream_usage = snapshot
                    details = _detail_counts(getattr(message, "usage_metadata", None))
                    details.update(_detail_counts(usage))
                    if details:
                        current.stream_details = details
        except Exception:
            pass

    def on_llm_end(self, response, *, run_id, **kwargs):
        """正常结束时仅读取 LangChain 已合并的终态消息。"""
        self._finish(run_id, response, "completed")

    def on_llm_error(self, error, *, run_id, **kwargs):
        """取消或失败时仍使用已有的部分响应，缺失用量保留 null。"""
        self._finish(run_id, kwargs.get("response"), _exception_status(error))

    def _finish(self, run_id, response, status):
        """原子取出状态以避免重复回调被再次累计。"""
        try:
            with self.lock:
                current = self.inflight.pop(run_id, None)
                if current is not None:
                    self._forget_request(current, run_id)
            if current is None:
                return
            self._publish(current, response, status, monotonic_ns())
        except Exception:
            pass

    def _publish(self, current, response, status, ended_ns):
        """锁外提交唯一终态，所有耗时共享同一结束时间。"""
        span = current.span
        raw_usage = current.raw.raw_usage if current.raw is not None else {}
        try:
            snapshot = _raw_usage(raw_usage, self.provider)
            if self.provider == "anthropic":
                # 原生 SDK 的累计 usage 首尾可能只传其中一部分。
                complete = all(key in snapshot for key in ("input_tokens", "output_tokens", "total_tokens"))
                snapshot = snapshot if status == "completed" and complete else None
            usage = _usage(response, self.provider, self.name, snapshot or current.stream_usage)
        except Exception:
            usage = _usage(None, self.provider, self.name)
        duration = (ended_ns - span.started) // 1_000_000
        usage.update(current.timing.finish(ended_ns, duration_ms=duration))
        try:
            details, reason, message = _terminal_details(response)
        except Exception:
            details, reason, message = {}, None, None
        raw_fields = current.raw.fields(span.started) if current.raw is not None else UNAVAILABLE_RAW_FIELDS
        streaming = raw_fields["streaming"]
        if streaming is None:
            streaming = current.callback.streaming
        if (streaming is None and status == "completed" and message is not None
                and not isinstance(message, BaseMessageChunk)):
            streaming = False
        source = "direct_sdk" if self.transport == "direct" else "unavailable"
        raw = current.raw
        if raw is not None:
            if self.transport == "transmit" and raw_fields["streaming"]:
                source = "transmit_sse"
            elif self.transport == "direct" and (raw.protocol_observed or raw.attempts and raw.protocol_supported):
                source = "direct_anthropic" if self.provider == "anthropic" else "direct_openai"
            elif not raw.protocol_supported:
                raw_fields["stream_observation_status"] = "raw_protocol_unavailable"
            if self.provider == "anthropic" and raw.attempts == 1:
                raw_fields["stream_observation_status"] = "sdk_attempts_hidden"
            _capture_context(current, ended_ns)
            usage.update(raw.request_fields)
        usage.update(raw_fields, model_transport=self.transport, stream_observation_source=source,
                     streaming=streaming, finish_reason=reason or (raw.reason if raw else None),
                     reasoning_tokens=None, cached_input_tokens=None, cached_write_input_tokens=None,
                     uncached_input_tokens=None)
        usage.update(current.callback.fields(span.started, streaming))
        usage.update(details)
        if current.frontend_context is not None:
            usage["frontend_context"] = current.frontend_context
        usage.update(current.stream_details or {})
        usage.update(_detail_counts(raw_usage))
        if self.provider == "anthropic" and type(raw_usage.get("input_tokens")) is int:
            usage["uncached_input_tokens"] = raw_usage["input_tokens"]
        read, written, miss = (usage[key] for key in (
            "cached_input_tokens", "cached_write_input_tokens", "uncached_input_tokens"
        ))
        total = usage["input_tokens"]
        if miss is None and read is not None and total is not None and 0 <= read <= total:
            if self.provider != "anthropic":
                miss = total - read
                usage["uncached_input_tokens"] = miss
            elif written is not None and read + written <= total:
                miss = total - read - written
                usage["uncached_input_tokens"] = miss
        usage["cache_usage_status"] = (
            "complete" if all(value is not None for value in (total, read, written, miss))
            else "partial" if any(value is not None for value in (read, written, miss)) else "unavailable"
        )
        if message is not None:
            usage["tool_call_ids"] = [identifier for call in getattr(message, "tool_calls", ())[:16]
                                      if (identifier := safe_tool_id(call.get("id"))) is not None]
        finish(span, "cancelled" if status != "completed" and _is_cancelled(span) else status,
               model=usage, ended_ns=ended_ns)

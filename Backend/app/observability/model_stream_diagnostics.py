"""只保留增量的类别、计数和时钟，独立于既有 TTFT 判定。"""

from contextlib import contextmanager
from threading import Lock
from time import monotonic_ns, monotonic_ns as transport_clock_ns

from app.observability.model_request_observation import request_facts

from langchain_core.messages import BaseMessageChunk
from langchain_core.outputs import ChatGenerationChunk

from app.observability.model_stream_timing import (
    SYNTHETIC_TIMING_KEY, _content, _text, _tool, has_effective_model_delta,
)


REASONING_KEYS = ("reasoning_content", "thinking", "reasoning")
DELTA_KINDS = ("content", "reasoning", "tool_call", "tool_arguments")
DELTA_TIMES = tuple(f"{bound}_{kind}_delta" for kind in DELTA_KINDS for bound in ("first", "last"))
DELTA_COUNTS = tuple(f"{kind}_chunk_count" for kind in DELTA_KINDS)
RAW_TIMES = ("first_chunk", "first_effective_delta", "last_effective_delta", *DELTA_TIMES)
RAW_COUNTS = ("chunk_count", "effective_chunk_count", *DELTA_COUNTS, "max_tool_arguments_delta_bytes")
TRANSPORT_TIMES = ("transport_start", "transport_headers_received", "transport_end")
UNAVAILABLE_RAW_FIELDS = dict.fromkeys((
    "streaming", "transport_attempt_count", "stream_observation_status",
    *(f"{key}_ms" for key in TRANSPORT_TIMES),
    *(f"raw_{key}_ms" for key in RAW_TIMES), *(f"raw_{key}" for key in RAW_COUNTS),
))


def _mark(times, counts, kinds, now):
    """更新帧内独立类别区间，避免将同帧的多个类别误算为多帧。"""
    for kind in kinds:
        times.setdefault(f"first_{kind}_delta", now)
        times[f"last_{kind}_delta"] = now
        counts[f"{kind}_chunk_count"] += 1


def _elapsed(started_ns, observed_ns):
    """使用模型 Span 起点和已有终态的毫秒取整方式。"""
    return (observed_ns - started_ns) // 1_000_000 if observed_ns is not None else None


def _content_types(content):
    """区分 SDK 的文本、思考和工具块，保留空白文本的有效性。"""
    if isinstance(content, str):
        return {"content"} if content else set()
    types = set()
    for block in content if isinstance(content, list) else ():
        if not _content([block]):
            continue
        kind = block.get("type") if isinstance(block, dict) else None
        if kind in {"thinking", "thinking_delta", "reasoning", "summary_text"}:
            types.add("reasoning")
        elif kind in {"tool_call_chunk", "function_call", "tool_use", "input_json_delta"}:
            types.add("tool_call")
        else:
            types.add("content")
    return types


def _functions(delta):
    """枚举当前 OpenAI 协议工具字段及协议已有的 function_call 形式。"""
    yield delta.get("function_call")
    calls = delta.get("tool_calls")
    for call in calls if isinstance(calls, list) else ():
        if isinstance(call, dict):
            yield call.get("function")


class CallbackStreamObservation:
    """统计进入既有 Callback 的真实增量，首类型沿用旧有效性口径。"""

    def __init__(self):
        """区分尚无流式证据和已观测到零次真实增量。"""
        self.streaming = None
        self.chunk_count = 0
        self.effective_count = 0
        self.first_type = None
        self.last_effective_ns = None
        self.times = {}
        self.counts = dict.fromkeys(DELTA_COUNTS, 0)

    def observe(self, token, chunk, observed_ns, *, supplemental=False):
        """排除 SDK 空收尾及适配器合成帧，逐次更新最后有效时间。"""
        if chunk is not None and (
            not isinstance(chunk, ChatGenerationChunk) or not isinstance(chunk.message, BaseMessageChunk)
        ):
            return
        self.streaming = True
        message = chunk.message if chunk is not None else None
        info = (chunk.generation_info or {}) if chunk is not None else {}
        if supplemental or info.get(SYNTHETIC_TIMING_KEY):
            return
        if message is not None and getattr(message, "chunk_position", None) == "last" and (
            not message.content and not message.additional_kwargs and not info
            and not getattr(message, "usage_metadata", None) and not message.response_metadata
            and not getattr(message, "tool_call_chunks", None)
        ):
            return
        # OpenAI 结构化流用完整结果生成一个附带累计 token_usage 的收尾块。
        if message is not None and not message.content and "token_usage" in info and "model_name" in info:
            return
        self.chunk_count += 1
        self.times.setdefault("first_chunk", observed_ns)
        if not has_effective_model_delta(token, chunk):
            return
        self.effective_count += 1
        self.last_effective_ns = observed_ns
        types = set()
        if message is not None:
            types.update(_content_types(message.content))
            additional = message.additional_kwargs
            if any(_text(additional.get(key)) for key in REASONING_KEYS):
                types.add("reasoning")
            if any(_tool(item) for item in getattr(message, "tool_call_chunks", ())) or any(
                _tool(item) for item in _functions(additional)
            ):
                types.add("tool_call")
        types = types or _content_types(token)
        if self.first_type is None:
            self.first_type = "mixed" if len(types) > 1 else next(iter(types), "unknown")
        if message is not None and (
            any(isinstance(item, dict) and _text(item.get("args"))
                for item in getattr(message, "tool_call_chunks", ()))
            or any(isinstance(item, dict) and _text(item.get("arguments"))
                   for item in _functions(message.additional_kwargs))
            or isinstance(message.content, list) and any(
                isinstance(item, dict) and item.get("type") == "input_json_delta"
                and _text(item.get("partial_json")) for item in message.content
            )
        ):
            types.add("tool_arguments")
        _mark(self.times, self.counts, types, observed_ns)

    def fields(self, started_ns, streaming):
        """只有流式已知时才输出真实回调计数。"""
        return {
            "first_delta_type": self.first_type,
            "callback_chunk_count": self.chunk_count if streaming else None,
            "callback_effective_chunk_count": self.effective_count if streaming else None,
            "callback_last_effective_delta_ms": _elapsed(started_ns, self.last_effective_ns),
            **{f"callback_{key}_ms": _elapsed(started_ns, self.times.get(key))
               for key in ("first_chunk", *DELTA_TIMES)},
            **{f"callback_{key}": value if streaming else None for key, value in self.counts.items()},
        }


class RawStreamObservation:
    """仅累积转换前协议帧的数值，同一调用的客户端尝试可重复进入。"""

    def __init__(self):
        """用独立锁保护跨线程终态快照。"""
        self.lock = Lock()
        self.streaming = None
        self.attempts = 0
        self.supplemental = False
        self.times = {}
        self.counts = dict.fromkeys(RAW_COUNTS, 0)
        self.request_streaming = None
        self.request_fields = {}
        self.request_digest = None
        self.protocol_observed = False
        self.protocol_supported = True
        self.transport_times = {}
        self.raw_usage = {}
        self.reason = None

    def request(self, payload, *, streaming):
        """度量真实请求形状及输出配置，观测错误不影响原请求。"""
        try:
            fields, digest = request_facts(payload)
            self.request_streaming = bool(streaming)
            self.protocol_supported = "input" not in payload or "messages" in payload
            self.request_fields, self.request_digest = fields, digest
        except Exception:
            pass

    def start_attempt(self, streaming):
        """仅统计本客户端可见的推理 HTTP 尝试，不包含目录请求。"""
        with self.lock:
            self.attempts += 1
            self.streaming = streaming
            self.times.clear()
            self.counts = dict.fromkeys(RAW_COUNTS, 0)
            self.protocol_observed = False
            self.raw_usage = {}
            self.reason = None
            self.transport_times = {"transport_start": transport_clock_ns()}

    def headers(self):
        """记录本次请求收到响应头的时钟。"""
        with self.lock:
            self.transport_times["transport_headers_received"] = transport_clock_ns()

    def end(self, *, attempt=None):
        """记录本次响应清理时钟，旧响应关闭时不得覆盖当前尝试。"""
        with self.lock:
            if self.attempts and (attempt is None or attempt == self.attempts):
                self.transport_times.setdefault("transport_end", transport_clock_ns())

    @contextmanager
    def supplement(self):
        """在同步或异步消费者处理终态补全期间标识回调来源。"""
        self.supplemental = True
        try:
            yield
        finally:
            self.supplemental = False

    def observe_chunk(self, chunk):
        """按首候选统计帧，参数只取原始字符串的 UTF-8 字节数。"""
        try:
            choices = chunk.get("choices")
            if not isinstance(choices, list):
                choices = ()
            choice = next((item for item in choices if isinstance(item, dict) and item.get("index", 0) == 0), {})
            delta = choice.get("delta")
            delta = delta if isinstance(delta, dict) else {}
            kinds = _content_types(delta.get("content"))
            if any(_text(delta.get(key)) for key in REASONING_KEYS):
                kinds.add("reasoning")
            argument_bytes = 0
            for function in _functions(delta):
                if not isinstance(function, dict):
                    continue
                arguments = function.get("arguments")
                if _text(arguments):
                    # 异常代理字符也不得打断原模型流。
                    argument_bytes = max(argument_bytes, len(arguments.encode("utf-8", errors="replace")))
                    kinds.add("tool_call")
                if _text(function.get("name")):
                    kinds.add("tool_call")
            self._frame(kinds, argument_bytes, usage=chunk.get("usage"), reason=choice.get("finish_reason"))
        except Exception:
            # 诊断不得改变异常协议数据原本的处理结果。
            pass

    def observe_anthropic(self, event):
        """区分 native content block、输入和终态用量事件。"""
        try:
            kind = event.type
            block = getattr(event, "content_block", None) if kind == "content_block_start" else getattr(event, "delta", None)
            block_type = getattr(block, "type", None)
            labels = set()
            argument_bytes = 0
            if block_type in ("text", "text_delta") and _text(getattr(block, "text", None)):
                labels.add("content")
            elif block_type in ("thinking", "thinking_delta") and _text(getattr(block, "thinking", None)):
                labels.add("reasoning")
            elif block_type in ("tool_use", "server_tool_use") and _text(getattr(block, "name", None)):
                labels.add("tool_call")
            elif block_type == "input_json_delta" and _text(getattr(block, "partial_json", None)):
                argument_bytes = len(block.partial_json.encode("utf-8", errors="replace"))
                labels.add("tool_call")
            usage = getattr(event.message, "usage", None) if kind == "message_start" else getattr(event, "usage", None)
            self._frame(labels, argument_bytes,
                        usage=usage.model_dump(exclude_none=True) if usage is not None else None,
                        reason=getattr(block, "stop_reason", None))
        except Exception:
            pass

    def _frame(self, kinds, argument_bytes, *, usage, reason):
        """累计单次可见尝试；仅保留用量中的白名单数值和结束原因。"""
        now = monotonic_ns()
        with self.lock:
            self.streaming = self.protocol_observed = True
            self.counts["chunk_count"] += 1
            self.times.setdefault("first_chunk", now)
            if argument_bytes:
                kinds.add("tool_arguments")
                self.counts["max_tool_arguments_delta_bytes"] = max(
                    self.counts["max_tool_arguments_delta_bytes"], argument_bytes
                )
            if kinds:
                self.counts["effective_chunk_count"] += 1
                self.times.setdefault("first_effective_delta", now)
                self.times["last_effective_delta"] = now
                _mark(self.times, self.counts, kinds, now)
            if isinstance(usage, dict):
                for key in ("input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens",
                            "cache_read_input_tokens", "cache_creation_input_tokens", "prompt_cache_hit_tokens",
                            "prompt_cache_miss_tokens"):
                    if type(usage.get(key)) is int:
                        self.raw_usage[key] = usage[key]
                for key, field in (("prompt_tokens_details", "cached_tokens"),
                                   ("completion_tokens_details", "reasoning_tokens")):
                    if isinstance(usage.get(key), dict) and type(usage[key].get(field)) is int:
                        self.raw_usage[field] = usage[key][field]
            if reason in ("stop", "length", "tool_calls", "function_call", "content_filter",
                          "end_turn", "max_tokens", "stop_sequence", "tool_use", "pause_turn", "refusal"):
                self.reason = reason

    def fields(self, started_ns):
        """非流式或未进入传输时，原始帧数据保持 null。"""
        with self.lock:
            return {
                "streaming": self.streaming,
                "transport_attempt_count": self.attempts or None,
                "stream_observation_status": "multiple_client_attempts" if self.attempts > 1 else None,
                **{f"{key}_ms": _elapsed(started_ns, self.transport_times.get(key)) for key in TRANSPORT_TIMES},
                **{f"raw_{key}_ms": _elapsed(started_ns, self.times.get(key)) for key in RAW_TIMES},
                **{f"raw_{key}": self.counts[key] if self.streaming and self.protocol_supported else None for key in RAW_COUNTS},
            }

"""消费 LangChain 真实用量和单测首轮输入大小，不保存消息正文。"""

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic_ns

from app.observability.model_stream_timing import ModelStreamTiming

from langchain_core.callbacks import BaseCallbackHandler

from app.agents.model_business_context import current_model_action_run_id, current_model_context
from app.observability.build_instrumentation import Span, finish, record_prompt, start_model, _exception_status, _is_cancelled


_DISPLAY_SCOPE: ContextVar[str] = ContextVar("model_usage_display_scope", default="")
_DISPLAY_USAGE_LIMIT = 2048


@dataclass
class ModelUsageTotals:
    """只累计真实调用指标，分别记录 Token 覆盖数，未知值不按零计算。"""

    call_count: int = 0
    duration_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    input_call_count: int = 0
    output_call_count: int = 0
    total_call_count: int = 0


_DISPLAY_USAGE: OrderedDict[str, ModelUsageTotals] = OrderedDict()
_DISPLAY_USAGE_LOCK = Lock()


@contextmanager
def bind_model_usage_scope(scope: str):
    """给脱离原 Graph 请求的后台模型任务绑定稳定的界面统计归属。"""
    token = _DISPLAY_SCOPE.set(scope)
    try:
        yield
    finally:
        _DISPLAY_SCOPE.reset(token)


def ui_design_model_usage_scope(thread_id: str, workspace: str) -> str:
    """按规划线程归属后台 UI 生成，工作区回退键只保留不可逆摘要。"""
    thread = str(thread_id or "").strip()
    if thread:
        return f"ui-design:thread:{thread}"
    root = str(workspace or "").strip()
    return f"ui-design:workspace:{sha256(root.encode('utf-8')).hexdigest()}" if root else ""


def _run_model_usage_scope(run_id: str) -> str:
    """构造普通 Workflow 调用的统计键。"""
    return f"run:{run_id}" if run_id else ""


def _record_display_usage(scope: str, usage: dict, duration_ms: int) -> None:
    """累计一次已结束调用，并限制进程内统计键数量。"""
    if not scope:
        return
    total_tokens = usage.get("total_tokens")
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    with _DISPLAY_USAGE_LOCK:
        current = _DISPLAY_USAGE.get(scope) or ModelUsageTotals()
        current.call_count += 1
        current.duration_ms += max(0, duration_ms)
        for key, value in (
            ("input_tokens", input_tokens),
            ("output_tokens", output_tokens),
            ("total_tokens", total_tokens),
        ):
            if value is None:
                continue
            setattr(current, key, getattr(current, key) + value)
            count_key = f"{key.removesuffix('_tokens')}_call_count"
            setattr(current, count_key, getattr(current, count_key) + 1)
        _DISPLAY_USAGE[scope] = current
        _DISPLAY_USAGE.move_to_end(scope)
        while len(_DISPLAY_USAGE) > _DISPLAY_USAGE_LIMIT:
            _DISPLAY_USAGE.popitem(last=False)


def _display_usage_snapshot(scope: str) -> dict | None:
    """输出公开统计快照，Token 完整性按真实上报覆盖率计算。"""
    with _DISPLAY_USAGE_LOCK:
        current = _DISPLAY_USAGE.get(scope)
        if current is None or current.call_count == 0:
            return None
        coverage = (
            "complete" if current.total_call_count == current.call_count
            else "partial" if current.total_call_count else "unavailable"
        )
        return {
            "callCount": current.call_count,
            "durationMs": current.duration_ms,
            "inputTokens": current.input_tokens if current.input_call_count else None,
            "outputTokens": current.output_tokens if current.output_call_count else None,
            "totalTokens": current.total_tokens if current.total_call_count else None,
            "tokenCallCount": current.total_call_count,
            "tokenCoverage": coverage,
        }


def model_usage_for_workflow(
    run_id: str, *, thread_id: str = "", workspace: str = "", ui_design: bool = False
) -> dict[str, dict] | None:
    """按 Run 与后台 UI 归属返回用量分片，由前端跨恢复 Run 去重合并。"""
    scopes = [_run_model_usage_scope(run_id)]
    if ui_design:
        scopes.append(ui_design_model_usage_scope(thread_id, workspace or ""))
    result = {
        scope: snapshot
        for scope in dict.fromkeys(scopes)
        if scope and (snapshot := _display_usage_snapshot(scope)) is not None
    }
    return result or None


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


@dataclass
class ModelCallState:
    """隔离每次模型调用的可选 Trace、界面统计归属和首增量时钟。"""

    span: Span | None
    timing: ModelStreamTiming
    display_scope: str = ""
    stream_usage: dict | None = None


class BuildModelUsageCallback(BaseCallbackHandler):
    """同一个 LangChain run_id 恰好产生一次终态片段。"""

    run_inline = True

    def __init__(self, provider, name, *, display_enabled=False):
        """分别保存 Telemetry 标识和界面展示开关，二者互不强依赖。"""
        self.provider = provider
        self.name = name
        self.display_enabled = display_enabled
        self.inflight = OrderedDict()
        self.lock = Lock()

    def _display_scope(self, metadata: dict) -> str:
        """优先采用后台任务的显式归属，否则使用 Graph 或独立动作 Run ID。"""
        bound = _DISPLAY_SCOPE.get()
        if bound:
            return bound
        run_id = metadata.get("run_id") or current_model_action_run_id()
        return _run_model_usage_scope(run_id) if isinstance(run_id, str) else ""

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        """入栈时捕获并发上下文，只统计单测首轮的实际消息长度。"""
        try:
            span = start_model()
            metadata = kwargs.get("metadata") if isinstance(kwargs.get("metadata"), dict) else {}
            display_scope = self._display_scope(metadata) if self.display_enabled else ""
            if span is None and not display_scope:
                return
            started_ns = span.started if span is not None else monotonic_ns()
            with self.lock:
                self.inflight[run_id] = ModelCallState(
                    span, ModelStreamTiming(started_ns), display_scope=display_scope
                )
                evicted = self.inflight.popitem(last=False)[1] if len(self.inflight) > 1024 else None
            if evicted is not None:
                self._publish(evicted, None, "interrupted", monotonic_ns())
            if span is not None and span.trace.business_stage == "unit_test" and span.extra.get("model_round") == 1 and messages:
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
            if current is None:
                return
            self._publish(current, response, status, monotonic_ns())
        except Exception:
            pass

    def _publish(self, current, response, status, ended_ns):
        """锁外提交唯一终态，所有耗时共享同一结束时间。"""
        span = current.span
        try:
            usage = _usage(response, self.provider, self.name, current.stream_usage)
        except Exception:
            usage = _usage(None, self.provider, self.name)
        duration = (ended_ns - current.timing.started_ns) // 1_000_000
        usage.update(current.timing.finish(ended_ns, duration_ms=duration))
        finish(span, "cancelled" if status != "completed" and _is_cancelled(span) else status,
               model=usage, ended_ns=ended_ns)
        _record_display_usage(current.display_scope, usage, duration)

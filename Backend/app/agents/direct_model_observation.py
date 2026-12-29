"""在锁定 LangChain 适配器的实际请求和增量转换入口附加观测。"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from uuid import uuid4

import httpx

from langchain_core.runnables.config import ensure_config
from langchain_openai import ChatOpenAI

from app.agents.model_request_headers import OpenCodeGoChatAnthropic, OpenCodeGoChatOpenAI
from app.compat.provider_compat import optional_chat_anthropic
from app.observability.model_usage_callback import BuildModelUsageCallback

_active = ContextVar("direct_model_observation", default=None)


def _current():
    """延迟查找，公开流的首轮读取先启动 LangChain Callback。"""
    lookup = _active.get()
    try:
        return lookup() if lookup is not None else None
    except Exception:
        return None


def _observe(action, *args, **kwargs):
    """采集失败时保留 SDK 请求、迭代和关闭的原结果。"""
    try:
        action(*args, **kwargs)
    except Exception:
        pass


class _ObservedResponseStream(httpx.SyncByteStream):
    """沿 HTTPX 原始迭代和关闭协议记录同步传输结束。"""

    def __init__(self, stream, observation):
        """绑定当前可见请求，后续尝试不消费该边界。"""
        self.stream = stream
        self.observation = observation
        self.attempt = observation.attempts

    def __iter__(self):
        """按原顺序交付传输层字节，由 SDK 负责解码及异常处理。"""
        yield from self.stream

    def close(self):
        """关闭已有字节流后记录当前尝试的时钟。"""
        try:
            self.stream.close()
        finally:
            _observe(self.observation.end, attempt=self.attempt)


class _AsyncObservedResponseStream(httpx.AsyncByteStream):
    """保留异步 HTTPX 同一连接、读取、关闭和取消路径。"""

    def __init__(self, stream, observation):
        """绑定本响应所处的真实尝试。"""
        self.stream = stream
        self.observation = observation
        self.attempt = observation.attempts

    async def __aiter__(self):
        """直接转发同一个迭代器的字节。"""
        async for part in self.stream:
            yield part

    async def aclose(self):
        """由原传输释放连接后记录结束。"""
        try:
            await self.stream.aclose()
        finally:
            _observe(self.observation.end, attempt=self.attempt)


def direct_request_started(request):
    """从 OpenAI HTTP 请求钩子计量每个可见尝试，不读取请求正文。"""
    if (observation := _current()) is not None and request.method == "POST":
        _observe(observation.start_attempt, observation.request_streaming)


def direct_headers_received(response):
    """记录当前 OpenAI HTTP 尝试的响应头时钟。"""
    if (observation := _current()) is not None and response.request.method == "POST":
        _observe(observation.headers)
        if isinstance(response.stream, httpx.SyncByteStream):
            response.stream = _ObservedResponseStream(response.stream, observation)


async def async_direct_request_started(request):
    """在原异步 HTTP 客户端保持相同尝试口径。"""
    direct_request_started(request)


async def async_direct_headers_received(response):
    """在原异步 HTTP 客户端记录响应头。"""
    if (observation := _current()) is not None and response.request.method == "POST":
        _observe(observation.headers)
        if isinstance(response.stream, httpx.AsyncByteStream):
            response.stream = _AsyncObservedResponseStream(response.stream, observation)


class _DirectObservation:
    """用真实 LangChain Run ID 绑定观测，暂停迭代时立即释放上下文。"""

    def _observation(self, run_id):
        """读取模型已注册的回调，关闭或无业务根时无观测实例。"""
        callbacks = getattr(self.callbacks, "handlers", self.callbacks) or ()
        for callback in callbacks:
            if isinstance(callback, BuildModelUsageCallback):
                return callback.direct_observation(run_id)
        return None

    @contextmanager
    def _observation_scope(self, run_id=None, *, manager=None):
        """标准 stream 使用已指定的 Run ID，invoke 使用框架分配的身份。"""
        if manager is not None:
            run_id = manager.run_id
        token = _active.set(partial(self._observation, run_id))
        try:
            yield
        finally:
            _active.reset(token)

    def stream(self, input, config=None, **kwargs):
        """为纯流式入口预先分配原本由 LangChain 生成的 UUID。"""
        config = ensure_config(config)
        run_id = config.get("run_id") or uuid4()
        stream = super().stream(input, {**config, "run_id": run_id}, **kwargs)
        try:
            while True:
                with self._observation_scope(run_id):
                    chunk = next(stream)
                yield chunk
        except StopIteration:
            return
        finally:
            with self._observation_scope(run_id):
                stream.close()

    async def astream(self, input, config=None, **kwargs):
        """异步流在同一次读取中完成回调绑定及解绑定。"""
        config = ensure_config(config)
        run_id = config.get("run_id") or uuid4()
        stream = super().astream(input, {**config, "run_id": run_id}, **kwargs)
        try:
            while True:
                with self._observation_scope(run_id):
                    chunk = await anext(stream)
                yield chunk
        except StopAsyncIteration:
            return
        finally:
            with self._observation_scope(run_id):
                await stream.aclose()

    def _generate_with_cache(self, messages, *, run_manager=None, **kwargs):
        """覆盖 invoke、batch 和 SDK 内部流式消费，保留缓存语义。"""
        with self._observation_scope(manager=run_manager):
            try:
                return super()._generate_with_cache(messages, run_manager=run_manager, **kwargs)
            finally:
                if (observation := _current()) is not None:
                    _observe(observation.end)

    async def _agenerate_with_cache(self, messages, *, run_manager=None, **kwargs):
        """并发批次沿各自的回调 Run 生命周期隔离。"""
        with self._observation_scope(manager=run_manager):
            try:
                return await super()._agenerate_with_cache(messages, run_manager=run_manager, **kwargs)
            finally:
                if (observation := _current()) is not None:
                    _observe(observation.end)

    def _stream(self, *args, **kwargs):
        """标记 SDK 迭代完毕或失败，沿用原始 Chunk 流。"""
        try:
            yield from super()._stream(*args, **kwargs)
        finally:
            if (observation := _current()) is not None:
                _observe(observation.end)

    async def _astream(self, *args, **kwargs):
        """关闭原异步迭代器，退出时记录传输收尾。"""
        stream = super()._astream(*args, **kwargs)
        try:
            async for chunk in stream:
                yield chunk
        finally:
            try:
                await stream.aclose()
            finally:
                if (observation := _current()) is not None:
                    _observe(observation.end)

    def _get_request_payload(self, *args, **kwargs):
        """只读取真正交给 SDK 的 payload，保留原对象。"""
        payload = super()._get_request_payload(*args, **kwargs)
        if (observation := _current()) is not None:
            _observe(observation.request, payload, streaming=kwargs.get("stream", payload.get("stream", False)))
        return payload


class _OpenAIObservation(_DirectObservation):
    """观察 Chat Completions 转换前的 SDK 协议字典。"""

    def _convert_chunk_to_generation_chunk(self, chunk, *args, **kwargs):
        """结构化输出的 SDK 合成事件不作为真实协议帧。"""
        if (observation := _current()) is not None:
            if chunk.get("type") == "chunk":
                _observe(observation.observe_chunk, chunk.get("chunk", {}))
            elif not chunk.get("type"):
                _observe(observation.observe_chunk, chunk)
        return super()._convert_chunk_to_generation_chunk(chunk, *args, **kwargs)


class _AnthropicObservation(_DirectObservation):
    """观察 Anthropic Messages SDK 解码出的 content block 增量。"""

    def _create(self, payload):
        """保留原生客户端的内部重试，并标注只能看到一次 SDK 调用。"""
        observation = _current()
        if observation is not None:
            _observe(observation.start_attempt, bool(payload.get("stream")))
        response = super()._create(payload)
        if observation is not None:
            _observe(observation.headers)
        return response

    async def _acreate(self, payload):
        """保留异步 SDK 所有调用参数、取消及异常。"""
        observation = _current()
        if observation is not None:
            _observe(observation.start_attempt, bool(payload.get("stream")))
        response = await super()._acreate(payload)
        if observation is not None:
            _observe(observation.headers)
        return response

    def _make_message_chunk_from_anthropic_event(self, event, *args, **kwargs):
        """在 SDK event 被 LangChain 合并或过滤之前采集。"""
        if (observation := _current()) is not None:
            _observe(observation.observe_anthropic, event)
        return super()._make_message_chunk_from_anthropic_event(event, *args, **kwargs)


class ObservedChatOpenAI(_OpenAIObservation, ChatOpenAI):
    """直连 OpenAI 的可选原始流观测。"""


class ObservedOpenCodeGoChatOpenAI(OpenCodeGoChatOpenAI, ObservedChatOpenAI):
    """继承原 OpenCodeGo 请求头透传。"""


_ChatAnthropic = optional_chat_anthropic()
if _ChatAnthropic is not None and OpenCodeGoChatAnthropic is not None:
    class ObservedChatAnthropic(_AnthropicObservation, _ChatAnthropic):
        """直连 Anthropic 的可选原始流观测。"""

    class ObservedOpenCodeGoChatAnthropic(OpenCodeGoChatAnthropic, ObservedChatAnthropic):
        """继承原 Anthropic OpenCodeGo 请求头透传。"""
else:
    ObservedChatAnthropic = None
    ObservedOpenCodeGoChatAnthropic = None

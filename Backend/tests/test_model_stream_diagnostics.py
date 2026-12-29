"""用真实 AG-UI 解析、模型回调和 JSONL 管道验证双层观测。"""

import asyncio
import json
from collections import Counter

import httpx
import pytest
from ag_ui.core import CustomEvent, RunFinishedEvent, RunStartedEvent
from ag_ui.encoder import EventEncoder
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI
from langsmith import tracing_context

from app.agents.model_factory import _model_callbacks
from app.agents.transmit_chat_model import TransmitChatModel
from app.branding import PROJECT_OBSERVABILITY_DIR
from app.config import Settings
from app.observability import build_instrumentation as observe, model_stream_diagnostics as diagnostics
from app.observability import model_usage_callback as callback_module
from app.observability.model_stream_diagnostics import UNAVAILABLE_RAW_FIELDS
from app.services.model_transmit_client import ModelTransmitError


ARGUMENTS = '{"value":"' + "汉" * 5500 + '"}'
USAGE = {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12,
         "prompt_tokens_details": {"cached_tokens": 3}, "completion_tokens_details": {"reasoning_tokens": 2}}


def _chunk(delta, *, index=0):
    """构建单个协议增量事件，不做转换。"""
    return {"choices": [{"index": index, "delta": delta}]}


def _respond(request, chunks, *, error=False):
    """按原协议生成 SSE 流，包括心跳、完整结果或明确的服务错误。"""
    payload = json.loads(request.content)
    ids = {"thread_id": payload["threadId"], "run_id": payload["runId"]}
    events = [RunStartedEvent(**ids)]
    if request.url.path == "/model-info/run":
        events.append(CustomEvent(name="model-info.result", value={
            "provider": "openai", "model": "fixture-model", "upstream": "gateway",
        }))
    else:
        streaming = payload["forwardedProps"]["modelInference"]["request"]["stream"]
        if streaming:
            events.extend(CustomEvent(name="model-inference.chunk", value=frame) for frame in chunks)
        if error:
            events.append(CustomEvent(name="model-inference.error", value={
                "returnCode": "UPSTREAM_CONNECTION_ERROR", "errorMsg": "private error detail",
            }))
        else:
            events.append(CustomEvent(name="model-inference.result", value={
                "model": "fixture-model", "usage": USAGE,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "private final"},
                             "finish_reason": "stop"}],
            }))
    if not error or request.url.path == "/model-info/run":
        events.append(RunFinishedEvent(**ids))
    encoder = EventEncoder()
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          text=": heartbeat\n\n" + "".join(encoder.encode(event) for event in events))


@pytest.fixture
def journal(monkeypatch, tmp_path):
    """建立真实本地日志管道、独立的可控时钟以及 Build 身份。"""
    (tmp_path / ".devagentstudio").mkdir()
    monkeypatch.setenv("DEVAGENTSTUDIO_OBSERVABILITY_MODE", "local")
    monkeypatch.setattr(observe.telemetry, "_pipeline", None)
    monkeypatch.setattr("app.services.user_context.current_user", lambda: ("fixture-user", None))
    clock = {"ns": 0}

    def tick():
        """每次观测恰好推进一毫秒，便于分别断言两层时钟。"""
        clock["ns"] += 1_000_000
        return clock["ns"]

    monkeypatch.setattr(callback_module, "monotonic_ns", tick)
    monkeypatch.setattr(diagnostics, "monotonic_ns", tick)
    monkeypatch.setattr(diagnostics, "transport_clock_ns", lambda: clock["ns"])
    trace = observe.BuildTrace({"run_id": "fixture-run"}, {}, workspace=str(tmp_path), started=0)
    root = observe.Span(trace, "build", "workflow", extra={"task_id": "fixture-task"})
    monkeypatch.setattr(
        callback_module, "start_model",
        lambda: observe.Span(trace, "model_inference", "model", root.span_id, root.extra, started=clock["ns"]),
    )

    def read():
        """刷新并读取真实 JSONL，断言队列和严格字段校验没有丢弃记录。"""
        pipeline = observe.telemetry._pipeline
        pipeline.close(timeout=2)
        rows = []
        for path in (tmp_path / PROJECT_OBSERVABILITY_DIR).rglob("*.jsonl"):
            contents = path.read_text(encoding="utf-8")
            for private in ("private", "lookup", ARGUMENTS, "汉"):
                assert private not in contents
            rows.extend(json.loads(line) for line in contents.splitlines())
        counts = pipeline.diagnostics()
        assert counts["written"] == counts["accepted"] == len(rows)
        assert counts["validation_failed"] == counts["pending"] == 0
        assert all(row["identity"]["run_id"] == "fixture-run" for row in rows)
        assert all(row["context"]["extra"]["task_id"] == "fixture-task" for row in rows)
        return [row["data"] for row in rows]

    with tracing_context(enabled=False):
        yield read
    if observe.telemetry._pipeline is not None:
        observe.telemetry._pipeline.close()


def _model(handler):
    """通过工厂选择现有 Callback，并用 HTTP 模拟替代网络。"""
    callbacks = _model_callbacks(Settings(model_transport="transmit", model_output_log_enabled=False))
    return TransmitChatModel(transmit_url="https://fixture.invalid",
                             transport=httpx.MockTransport(handler), callbacks=callbacks)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("mode", ["stream", "implicit"])
def test_transmit_writes_full_model_observation(journal, asynchronous, mode):
    """覆盖两套 SSE 入口、候选投影、集中参数、思考丢失及真实 JSONL 全字段。"""
    frames = [
        _chunk({"role": "assistant"}), _chunk({"content": "private other"}, index=1),
        _chunk({"reasoning_content": "private thoughts"}),
        _chunk({"tool_calls": [{"index": 0, "id": "tool-id", "function": {}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"name": "lookup", "arguments": ""}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": ARGUMENTS[:12]}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": ARGUMENTS[12:]}}]}),
        _chunk({"content": " "}), _chunk({"content": "private body"}),
        {"choices": [], "usage": USAGE},
    ]
    calls = Counter()

    def handle(request):
        """记录模型请求数量，复用同一份响应验证各入口。"""
        calls[request.url.path] += 1
        return _respond(request, frames)

    async def consume(model):
        """沿异步公开入口消费相同的模型响应。"""
        if mode == "implicit":
            return await model.ainvoke("fixture", stream=True)
        messages = [chunk async for chunk in model.astream("fixture")]
        return sum(messages[1:], messages[0])

    model = _model(handle)
    if asynchronous:
        message = asyncio.run(consume(model))
    elif mode == "implicit":
        message = model.invoke("fixture", stream=True)
    else:
        messages = list(model.stream("fixture"))
        message = sum(messages[1:], messages[0])
    assert calls == {"/model-info/run": 1, "/model-inference/run": 1}
    assert message.content == " private body"
    assert "reasoning_content" not in message.additional_kwargs
    assert message.tool_calls[0]["args"] == json.loads(ARGUMENTS)
    assert message.usage_metadata["total_tokens"] == 12
    assert message.response_metadata["finish_reason"] == "stop"
    assert not model.callbacks[0].inflight and not model.callbacks[0].transmit_runs
    data, = journal()
    assert data["status"] == "completed" and data["span_kind"] == "model"
    row = data["model"]
    expected = {
        "streaming": True, "transport_attempt_count": 1, "stream_observation_status": None,
        "raw_first_chunk_ms": 1, "raw_first_effective_delta_ms": 4, "raw_first_reasoning_delta_ms": 4,
        "raw_first_content_delta_ms": 14, "raw_first_tool_call_delta_ms": 8, "raw_first_tool_arguments_delta_ms": 10,
        "raw_last_effective_delta_ms": 16, "raw_chunk_count": 10, "raw_effective_chunk_count": 6,
        "raw_tool_arguments_chunk_count": 2, "raw_max_tool_arguments_delta_bytes": len(ARGUMENTS[12:].encode("utf-8")),
    }
    assert all(row[key] == value for key, value in expected.items())
    assert row["transport_start_ms"] <= row["transport_headers_received_ms"] <= row["raw_first_chunk_ms"]
    assert row["raw_last_effective_delta_ms"] <= row["transport_end_ms"] <= data["duration_ms"]
    assert row["raw_last_content_delta_ms"] == 16
    assert row["raw_tool_call_chunk_count"] == 3
    assert row["model_transport"] == "transmit" and row["stream_observation_source"] == "transmit_sse"
    assert row["first_delta_type"] == "tool_call" and row["ttft_ms"] == 9
    assert row["callback_chunk_count"] == 9 and row["callback_effective_chunk_count"] == 5
    assert row["callback_last_effective_delta_ms"] == 17
    assert row["ttft_ms"] + row["output_duration_ms"] == data["duration_ms"]
    assert (row["finish_reason"], row["reasoning_tokens"], row["cached_input_tokens"]) == ("stop", 2, 3)
    assert (row["input_tokens"], row["output_tokens"], row["total_tokens"]) == (8, 4, 12)


@pytest.mark.parametrize("stream", [False, True])
def test_full_result_is_never_counted_as_a_delta(journal, stream):
    """真实流零帧与非流式缺失用 null 和 0 分别表达。"""
    model = _model(lambda request: _respond(request, []))
    if stream:
        assert "".join(message.content for message in model.stream("fixture")) == "private final"
    else:
        assert model.invoke("fixture").content == "private final"
    data, = journal()
    row = data["model"]
    assert row["streaming"] is stream and row["transport_attempt_count"] == 1
    assert row["raw_chunk_count"] == row["callback_chunk_count"] == (0 if stream else None)
    assert row["ttft_ms"] is row["first_delta_type"] is None
    assert row["finish_reason"] == "stop"


def test_async_concurrent_error_cancel_and_retry(journal):
    """在同一模型上交错取消、失败和应用重试，断言每个 Run 只写一次。"""
    requests = Counter()

    both_started = asyncio.Event()

    async def handle(request):
        """令 retry 首次在输出后失败，下一 Run 则返回两个正文增量。"""
        inference = json.loads(request.content)["forwardedProps"].get("modelInference")
        if inference is None:
            return _respond(request, [])
        prompt = inference["request"]["messages"][0]["content"]
        requests[prompt] += 1
        if len(requests) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=2)
        error = prompt == "retry" and requests[prompt] == 1
        return _respond(request, [_chunk({"content": " "})] * (1 if error or prompt == "cancel" else 2), error=error)

    async def call(model, prompt):
        """让取消分支关闭已有流，其他分支正常消费至终态。"""
        stream = model.astream(prompt)
        if prompt == "cancel":
            await anext(stream)
            await stream.aclose()
        else:
            return [message async for message in stream]

    async def run(model):
        """使用同一实例交错执行，再以独立 Run 重试原本的请求。"""
        _, error = await asyncio.gather(call(model, "cancel"), call(model, "retry"), return_exceptions=True)
        assert isinstance(error, ModelTransmitError) and error.code == "UPSTREAM_CONNECTION_ERROR"
        assert "".join(message.content for message in await call(model, "retry")) == "  "

    model = _model(handle)
    asyncio.run(run(model))
    assert requests == {"cancel": 1, "retry": 2}
    assert not model.callbacks[0].inflight and not model.callbacks[0].transmit_runs
    entries = journal()
    assert len(entries) == 3
    rows = {data["status"]: data["model"] for data in entries}
    assert set(rows) == {"cancelled", "failed", "completed"}
    for status, row in rows.items():
        assert row["raw_chunk_count"] == row["callback_chunk_count"] == (2 if status == "completed" else 1)
        assert row["transport_attempt_count"] == 1 and row["first_delta_type"] == "content"


def test_direct_openai_writes_callback_only(journal):
    """真实 OpenAI SDK 的正文、用量和合成空收尾在 JSONL 内可区分。"""
    def handle(_request):
        """提供标准 OpenAI Chat Completions SSE。"""
        chunks = [
            {"choices": [{"index": 0, "delta": {"role": "assistant"}}]},
            {"choices": [{"index": 0, "delta": {"content": " "}}]},
            {"choices": [{"index": 0, "delta": {"content": "private body"}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": USAGE},
        ]
        rows = [json.dumps({"id": "fixture", "model": "fixture", **chunk}) for chunk in chunks]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join("data: " + row + "\n\n" for row in rows) + "data: [DONE]\n\n")

    settings = Settings(model_provider="openai", model_output_log_enabled=False)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        model = ChatOpenAI(model="fixture", api_key="fixture", base_url="https://fixture.invalid",
                           callbacks=_model_callbacks(settings), http_client=client, stream_usage=True)
        assert "".join(chunk.text for chunk in model.stream("fixture")) == " private body"
    entry, = journal()
    row = entry["model"]
    assert row["model_transport"] == "direct" and row["stream_observation_source"] == "direct_sdk"
    assert row["streaming"] is True
    assert all(row[key] is None for key in UNAVAILABLE_RAW_FIELDS if key != "streaming")
    assert (row["callback_chunk_count"], row["callback_effective_chunk_count"]) == (5, 2)
    assert (row["first_delta_type"], row["ttft_ms"], row["callback_last_effective_delta_ms"]) == ("content", 2, 3)
    assert (row["finish_reason"], row["reasoning_tokens"], row["cached_input_tokens"]) == ("stop", 2, 3)



@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("entrypoint", ["stream", "invoke"])
def test_observed_openai_sdk_conversion(journal, asynchronous, entrypoint):
    """沿真实 SDK 的同步及异步调用验证思考至工具的原始时钟和标准终态。"""
    from app.agents.direct_model_observation import (
        ObservedOpenCodeGoChatOpenAI, async_direct_headers_received, async_direct_request_started,
        direct_headers_received, direct_request_started,
    )

    def respond(request):
        """发送合法协议增量，并确认原会话头和推理参数仍到达服务端。"""
        assert request.headers["x-opencode-session"] == "fixture-thread"
        body = json.loads(request.content)
        assert body["thinking"] == {"type": "enabled"}
        frames = [
            _chunk({"role": "assistant"}),
            _chunk({"reasoning_content": "private thinking"}),
            _chunk({"tool_calls": [{"index": 0, "id": "tool-1", "type": "function",
                                    "function": {"name": "lookup", "arguments": ""}}]}),
            _chunk({"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}),
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {**USAGE, "prompt_cache_hit_tokens": 3, "prompt_cache_miss_tokens": 5}},
        ]
        output = "".join("data: " + json.dumps({"id": "fixture", "model": "fixture", **frame}) + "\n\n"
                         for frame in frames)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=output + "data: [DONE]\n\n")

    def config():
        """使用工厂采用的 Callback，并开启测试用量尾帧。"""
        return dict(model="fixture", api_key="fixture", base_url="https://fixture.invalid",
                    callbacks=_model_callbacks(Settings(model_provider="openai", model_output_log_enabled=False)),
                    stream_usage=True, streaming=True, max_tokens=128, extra_body={"thinking": {"type": "enabled"}})

    runnable = {"configurable": {"thread_id": "fixture-thread"}}

    async def consume():
        """经异步客户端消费原生 Chat Completions SSE。"""
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), event_hooks={
            "request": [async_direct_request_started], "response": [async_direct_headers_received],
        }) as client:
            instance = ObservedOpenCodeGoChatOpenAI(**config(), http_async_client=client)
            if entrypoint == "invoke":
                return await instance.ainvoke("fixture", config=runnable)
            chunks = [chunk async for chunk in instance.astream("fixture", config=runnable)]
            return sum(chunks[1:], chunks[0])

    if asynchronous:
        result = asyncio.run(consume())
    else:
        with httpx.Client(transport=httpx.MockTransport(respond), event_hooks={
            "request": [direct_request_started], "response": [direct_headers_received],
        }) as client:
            instance = ObservedOpenCodeGoChatOpenAI(**config(), http_client=client)
            if entrypoint == "invoke":
                result = instance.invoke("fixture", config=runnable)
            else:
                chunks = list(instance.stream("fixture", config=runnable))
                result = sum(chunks[1:], chunks[0])
    assert result.tool_calls[0]["id"] == "tool-1"
    data, = journal()
    row = data["model"]
    assert row["stream_observation_source"] == "direct_openai"
    assert row["transport_attempt_count"] == 1
    assert row["raw_chunk_count"] == 6 and row["raw_reasoning_chunk_count"] == 1
    assert row["raw_first_reasoning_delta_ms"] < row["raw_first_tool_call_delta_ms"]
    assert row["raw_first_tool_call_delta_ms"] <= row["raw_first_tool_arguments_delta_ms"]
    assert row["requested_thinking_mode"] == "enabled" and row["requested_max_output_tokens"] == 128
    assert row["cached_input_tokens"] == 3 and row["uncached_input_tokens"] == 5
    assert row["tool_call_ids"] == ["tool-1"]
    assert row["ttft_ms"] + row["output_duration_ms"] == data["duration_ms"]

def test_task_cancelled_before_first_frame_keeps_zero_counts(journal):
    """取消正在等待首帧的真实异步请求，保留观测次数并释放索引。"""
    entered = asyncio.Event()
    released = asyncio.Event()

    async def handle(request):
        """模拟模型目录立即返回，推理 HTTP 等待期间才发生取消。"""
        if request.url.path == "/model-info/run":
            return _respond(request, [])
        entered.set()
        try:
            await asyncio.Future()
        finally:
            released.set()

    async def run(model):
        """在推理请求进入 HTTP 层之后取消调用。"""
        stream = model.astream("fixture")
        task = asyncio.create_task(anext(stream))
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert released.is_set()
        await stream.aclose()

    model = _model(handle)
    asyncio.run(run(model))
    entry, = journal()
    assert entry["status"] == "cancelled"
    row = entry["model"]
    assert (row["transport_attempt_count"], row["raw_chunk_count"], row["callback_chunk_count"]) == (1, 0, 0)
    assert row["raw_first_chunk_ms"] is row["ttft_ms"] is None
    assert not model.callbacks[0].inflight and not model.callbacks[0].transmit_runs


def test_observation_categories_and_multiple_client_attempts(monkeypatch):
    """同帧多类别分别记时但只计一次，纯标识及空参数对象不产生有效帧。"""
    monkeypatch.setattr(diagnostics, "monotonic_ns", lambda: 2_000_000)
    raw = diagnostics.RawStreamObservation()
    raw.start_attempt(True)
    raw.observe_chunk(_chunk({"tool_calls": [{"index": 0, "id": "id", "function": {"arguments": {}}}]}))
    raw.start_attempt(True)
    raw.observe_chunk(_chunk({"content": " ", "thinking": "private", "function_call": {"arguments": "{}"}}))
    fields = raw.fields(0)
    assert fields["transport_attempt_count"] == 2
    assert fields["raw_chunk_count"] == 1
    assert fields["stream_observation_status"] == "multiple_client_attempts"
    assert fields["raw_effective_chunk_count"] == fields["raw_tool_arguments_chunk_count"] == 1
    assert fields["raw_first_content_delta_ms"] == fields["raw_first_reasoning_delta_ms"] == fields["raw_first_tool_call_delta_ms"] == 2
    callback = diagnostics.CallbackStreamObservation()
    callback.observe("", ChatGenerationChunk(message=AIMessageChunk(content=" ", additional_kwargs={
        "reasoning_content": "private", "function_call": {"arguments": "{}"},
    })), 2_000_000)
    callback_fields = callback.fields(0, True)
    assert callback_fields["first_delta_type"] == "mixed"
    assert callback_fields["callback_effective_chunk_count"] == callback_fields["callback_tool_arguments_chunk_count"] == 1
    assert callback_fields["callback_first_content_delta_ms"] == callback_fields["callback_first_reasoning_delta_ms"] == 2


def test_telemetry_off_avoids_diagnostic_state_and_events(monkeypatch):
    """沿实际工厂和 SSE 入口检查 OFF 时不分配诊断状态或写性能事件。"""
    monkeypatch.setenv("DEVAGENTSTUDIO_OBSERVABILITY_MODE", "off")
    monkeypatch.setattr(observe.telemetry, "_pipeline", None)

    def unexpected(*args, **kwargs):
        """关闭时任何诊断对象创建都应使测试失败。"""
        pytest.fail("diagnostic state allocated with telemetry off")

    monkeypatch.setattr(callback_module, "RawStreamObservation", unexpected)
    monkeypatch.setattr(callback_module, "CallbackStreamObservation", unexpected)
    with tracing_context(enabled=False):
        model = _model(lambda request: _respond(request, [_chunk({"content": " "})]))
        assert "".join(message.content for message in model.stream("fixture")) == " "
    assert model.callbacks is None and observe.telemetry._pipeline is None


@pytest.mark.parametrize("asynchronous", [False, True])
def test_anthropic_native_sdk_events_and_cache(journal, asynchronous):
    """原生 SDK 的消息首尾用量合并一次，缓存读写纳入规范化输入。"""
    import httpx2

    from app.agents.direct_model_observation import ObservedChatAnthropic

    if ObservedChatAnthropic is None:
        pytest.skip("当前环境未安装 Anthropic SDK")

    def respond(request):
        """发送真实 Messages SSE 形状，包含独立签名帧及工具参数。"""
        assert json.loads(request.content)["stream"]
        frames = [
            {"type": "message_start", "message": {
                "id": "msg-fixture", "type": "message", "role": "assistant", "model": "fixture",
                "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 7, "output_tokens": 1, "cache_read_input_tokens": 3,
                          "cache_creation_input_tokens": 2},
            }},
            {"type": "content_block_start", "index": 0,
             "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
            {"type": "content_block_delta", "index": 0,
             "delta": {"type": "thinking_delta", "thinking": "private thought"}},
            {"type": "content_block_delta", "index": 0,
             "delta": {"type": "signature_delta", "signature": "private signature"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1,
             "content_block": {"type": "tool_use", "id": "tool-anthropic", "name": "lookup", "input": {}}},
            {"type": "content_block_delta", "index": 1,
             "delta": {"type": "input_json_delta", "partial_json": "{}"}},
            {"type": "content_block_stop", "index": 1},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
             "usage": {"output_tokens": 5}},
            {"type": "message_stop"},
        ]
        body = "".join(f"event: {frame['type']}\n" + "data: " + json.dumps(frame) + "\n\n" for frame in frames)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    callbacks = _model_callbacks(Settings(model_provider="anthropic", model_output_log_enabled=False))
    options = dict(model="fixture", api_key="fixture", base_url="https://fixture.invalid",
                   callbacks=callbacks, streaming=True, max_tokens=128)

    async def consume():
        """异步 SDK 同时覆盖实际原生使用量转换。"""
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
            instance = ObservedChatAnthropic(**options, http_async_client=client)
            return await instance.ainvoke("fixture")

    if asynchronous:
        result = asyncio.run(consume())
    else:
        with httpx2.Client(transport=httpx2.MockTransport(respond)) as client:
            instance = ObservedChatAnthropic(**options, http_client=client)
            result = instance.invoke("fixture")
    assert result.tool_calls[0]["id"] == "tool-anthropic"
    data, = journal()
    row = data["model"]
    assert row["stream_observation_source"] == "direct_anthropic"
    assert row["stream_observation_status"] == "sdk_attempts_hidden"
    assert row["raw_chunk_count"] == 10 and row["raw_effective_chunk_count"] == 3
    assert row["raw_reasoning_chunk_count"] == row["raw_tool_arguments_chunk_count"] == 1
    assert (row["input_tokens"], row["output_tokens"], row["total_tokens"]) == (12, 5, 17)
    assert (row["uncached_input_tokens"], row["cached_input_tokens"], row["cached_write_input_tokens"]) == (7, 3, 2)


def test_openai_structured_sdk_stream_supplements_without_inflating_raw(journal):
    """结构化响应仍走 SDK 原生解析，终态补全不增加原始帧数。"""
    from pydantic import BaseModel

    from app.agents.direct_model_observation import (
        ObservedChatOpenAI, direct_headers_received, direct_request_started,
    )

    class Result(BaseModel):
        """本地合成结果。"""

        value: int

    def respond(request):
        """复用原 JSON Schema 参数和 OpenAI 原生协议帧。"""
        payload = json.loads(request.content)
        assert payload["response_format"]["type"] == "json_schema"
        frames = [
            _chunk({"role": "assistant", "content": ""}),
            _chunk({"content": '{"value":'}),
            _chunk({"content": "42}"}),
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": USAGE},
        ]
        body = "".join("data: " + json.dumps({
            "id": "fixture", "object": "chat.completion.chunk", "created": 1, "model": "fixture", **frame,
        }) + "\n\n" for frame in frames)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body + "data: [DONE]\n\n")

    with httpx.Client(transport=httpx.MockTransport(respond), event_hooks={
        "request": [direct_request_started], "response": [direct_headers_received],
    }) as client:
        instance = ObservedChatOpenAI(
            model="fixture", api_key="fixture", base_url="https://fixture.invalid",
            callbacks=_model_callbacks(Settings(model_provider="openai", model_output_log_enabled=False)),
            streaming=True, stream_usage=True, http_client=client,
        )
        result = instance.with_structured_output(Result, method="json_schema").invoke("fixture")
    assert result == Result(value=42)
    data, = journal()
    assert data["model"]["raw_chunk_count"] == 5
    assert data["model"]["raw_effective_chunk_count"] == 2
    assert data["model"]["transport_attempt_count"] == 1

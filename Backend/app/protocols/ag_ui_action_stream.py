"""AG-UI 公共生命周期"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, AsyncIterator
from uuid import uuid4

from ag_ui.core import (
    CustomEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from fastapi.encoders import jsonable_encoder

from app.agents.model_business_context import bind_model_action_run
from app.error_reporting.actions import report_action
from app.protocols.workflow.run_control import workflow_run_registry


@dataclass(frozen=True)
class AgUiActionResult:
    """产品操作返回的业务数据和面向用户的助手消息。"""

    data: dict[str, Any]
    message: str


@dataclass(frozen=True)
class AgUiActionProgress:
    """描述长耗时产品操作当前阶段，并允许附带结构化状态。"""

    stage: str
    message: str
    percent: int
    detail: str = ""
    data: dict[str, Any] | None = None


@dataclass(frozen=True)
class AgUiActionTextDelta:
    """保存一次需要立即转发给客户端的模型文本增量。"""

    delta: str


@dataclass(frozen=True)
class _QueuedActionEvent:
    """为阶段进度保存发送回执，文本增量仍使用原来的非阻塞队列。"""

    event: AgUiActionProgress | AgUiActionTextDelta
    delivered: asyncio.Future[None] | None = None


ActionOperation = Callable[[], Awaitable[AgUiActionResult]]
ProgressReporter = Callable[[AgUiActionProgress], Awaitable[None]]
TextDeltaReporter = Callable[[str], Awaitable[None]]
ProgressActionOperation = Callable[[ProgressReporter], Awaitable[AgUiActionResult]]
StreamingActionOperation = Callable[
    [ProgressReporter, TextDeltaReporter], Awaitable[AgUiActionResult]
]
ErrorDataFactory = Callable[[Exception], dict[str, Any]]


def build_ag_ui_action_stream(
    *,
    payload: dict[str, Any],
    event_name: str,
    state_key: str,
    run_id_prefix: str,
    operation: ActionOperation | None = None,
    progress_operation: ProgressActionOperation | None = None,
    streaming_operation: StreamingActionOperation | None = None,
    error_message_prefix: str,
    error_data: ErrorDataFactory | None = None,
    accept: str | None = None,
    emit_progress_text: bool = True,
    emit_error_text: bool = True,
    workspace_root: str | None = None,
    register_workspace_run: bool = True,
    model_workspace: str | None = None,
) -> AsyncIterator[str]:
    """
    业务异常会被编码为失败结果，并正常发送 RUN_FINISHED，使 HttpAgent可以用与成功响应相同的流结构消费失败信息。
    """

    operation_count = sum(
        candidate is not None
        for candidate in (operation, progress_operation, streaming_operation)
    )
    if operation_count != 1:
        raise ValueError(
            "operation、progress_operation 和 streaming_operation 必须且只能提供一个。"
        )

    # 模型归属只取操作明确提供的工作区；登记工作区仍沿用原有发现规则。
    model_workspace = model_workspace or workspace_root
    # 独立产品动作也登记工作区，确保预览维护不能与隐式写入并发。
    if (
        register_workspace_run
        and not workspace_root
        and event_name not in {"preview-runtime", "application-deletion"}
    ):
        forwarded = payload.get("forwardedProps") or {}
        for candidate in [forwarded, *forwarded.values()]:
            if isinstance(candidate, dict):
                root = candidate.get("workspaceRoot") or candidate.get("workspace")
                action = candidate.get("action")
                if root and action not in {"get", "list", "read", "watch"}:
                    workspace_root = str(root)
                    break

    encoder = EventEncoder(accept or "text/event-stream")
    thread_id = str(payload.get("threadId") or uuid4())
    run_id = str(payload.get("runId") or f"{run_id_prefix}-{uuid4().hex[:12]}")
    message_id = str(uuid4())

    async def run_operation(
        action: Callable[..., Awaitable[AgUiActionResult]], *args: Any
    ) -> AgUiActionResult:
        """使动作内部的模型请求继承当前 AG-UI Run ID 和工作区。"""
        with bind_model_action_run(run_id, workspace=model_workspace):
            return await action(*args)

    async def stream() -> AsyncIterator[str]:
        """发送标准生命周期，并在长耗时操作期间持续转发阶段进度。"""

        current_task = asyncio.current_task()
        operation_task: asyncio.Task[AgUiActionResult] | None = None
        yield encoder.encode(RunStartedEvent(threadId=thread_id, runId=run_id))
        yield encoder.encode(
            TextMessageStartEvent(messageId=message_id, role="assistant")
        )
        try:
            if register_workspace_run and workspace_root and current_task is not None:
                workflow_run_registry.register(
                    run_id,
                    current_task,
                    workspace=workspace_root,
                    thread_id=thread_id,
                )
            if progress_operation or streaming_operation:
                event_queue: asyncio.Queue[_QueuedActionEvent] = asyncio.Queue()

                async def report(progress: AgUiActionProgress) -> None:
                    """等待阶段帧交给流消费者后再继续业务，避免显示落后于实际执行。"""

                    delivered = asyncio.get_running_loop().create_future()
                    await event_queue.put(_QueuedActionEvent(progress, delivered))
                    await delivered

                async def report_text(delta: str) -> None:
                    """把模型文本增量放入当前 AG-UI 流队列。"""

                    if delta:
                        await event_queue.put(_QueuedActionEvent(AgUiActionTextDelta(delta=delta)))

                operation_task = asyncio.create_task(
                    run_operation(streaming_operation, report, report_text)
                    if streaming_operation
                    else run_operation(progress_operation, report)  # type: ignore[arg-type]
                )
                while not operation_task.done() or not event_queue.empty():
                    if event_queue.empty():
                        progress_task = asyncio.create_task(event_queue.get())
                        try:
                            done, _pending = await asyncio.wait(
                                {operation_task, progress_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if progress_task not in done:
                                continue
                            queued_event = progress_task.result()
                        finally:
                            # asyncio.wait 被取消不会连带取消子任务；每次退出都回收消息等待者。
                            if not progress_task.done():
                                progress_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await progress_task
                    else:
                        queued_event = event_queue.get_nowait()

                    stream_event = queued_event.event
                    if isinstance(stream_event, AgUiActionTextDelta):
                        yield encoder.encode(
                            TextMessageContentEvent(
                                messageId=message_id,
                                delta=stream_event.delta,
                            )
                        )
                        continue

                    progress_payload: dict[str, Any] = {
                        "schemaVersion": 1,
                        "runId": run_id,
                        "threadId": thread_id,
                        "status": "in_progress",
                        "progress": {
                            "stage": stream_event.stage,
                            "message": stream_event.message,
                            "detail": stream_event.detail,
                            "percent": max(0, min(stream_event.percent, 100)),
                        },
                        **(stream_event.data or {}),
                    }
                    safe_progress = jsonable_encoder(progress_payload)
                    yield encoder.encode(CustomEvent(name=event_name, value=safe_progress))
                    yield encoder.encode(
                        StateSnapshotEvent(snapshot={state_key: safe_progress})
                    )
                    if not streaming_operation and emit_progress_text:
                        yield encoder.encode(
                            TextMessageContentEvent(
                                messageId=message_id,
                                delta=f"{stream_event.message}\n",
                            )
                        )
                    # yield 恢复表示消费者已经处理上一帧；阶段帧发出前不进入模型调用。
                    if queued_event.delivered is not None and not queued_event.delivered.done():
                        queued_event.delivered.set_result(None)
                result = await operation_task
            else:
                result = await run_operation(operation)  # type: ignore[arg-type]
            if workspace_root:
                from app.services.preview_runtime_guard import record_product_interaction
                record_product_interaction(workspace_root, thread_id, result.data)
            response_payload: dict[str, Any] = {
                "schemaVersion": 1,
                "runId": run_id,
                "threadId": thread_id,
                "status": "completed",
                # 注意：动作数据在信封字段之后展开，所以它里面的 `status` 会顶掉上面这个
                # 运行态。前端的载荷校验只认 completed / failed，被顶掉后整条结果会被判成
                # 无效（历史版本预览就踩过这个坑）。动作数据请另起字段名，别用 `status`。
                **result.data,
            }
            message = result.message
            if response_payload.get("status") == "failed" or event_name == "preview-runtime":
                report_action(payload, event_name, state_key, response_payload, message=message)
        except Exception as exc:
            response_payload = {
                "schemaVersion": 1,
                "runId": run_id,
                "threadId": thread_id,
                "status": "failed",
                **(error_data(exc) if error_data else {}),
                "error": {"type": type(exc).__name__, "message": str(exc)},
            }
            message = f"{error_message_prefix}：{type(exc).__name__}: {exc}"
            report_action(payload, event_name, state_key, response_payload, exc)

        finally:
            if operation_task is not None and not operation_task.done():
                operation_task.cancel()
                with suppress(asyncio.CancelledError):
                    await operation_task
            if register_workspace_run and workspace_root and current_task is not None:
                workflow_run_registry.unregister(run_id, current_task)

        safe_payload = jsonable_encoder(response_payload)
        yield encoder.encode(CustomEvent(name=event_name, value=safe_payload))
        yield encoder.encode(StateSnapshotEvent(snapshot={state_key: safe_payload}))
        # 卡片承载失败时只保留结构化结果，不把同一异常再写成助手正文。
        if emit_error_text or response_payload.get("status") != "failed":
            yield encoder.encode(
                TextMessageContentEvent(messageId=message_id, delta=message)
            )
        yield encoder.encode(TextMessageEndEvent(messageId=message_id))
        yield encoder.encode(
            RunFinishedEvent(
                threadId=thread_id,
                runId=run_id,
                result={state_key: safe_payload},
            )
        )

    return stream()

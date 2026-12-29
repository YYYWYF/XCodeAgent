"""材料识别与需求合并期间的实时模型思考/正文尾流缓冲与 AG-UI 节流上报。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from typing import Any, Iterator, Literal

from app.protocols.ag_ui_action_stream import AgUiActionProgress, ProgressReporter

MAX_THINKING_TAIL_CHARS = 6000
MAX_OUTPUT_TAIL_CHARS = 10000
_PUSH_INTERVAL_SECONDS = 0.35

_current_live_stream: ContextVar[MaterialLiveStreamEmitter | None] = ContextVar(
    "material_live_stream_emitter",
    default=None,
)
_current_live_section: ContextVar[str] = ContextVar(
    "material_live_stream_section",
    default="",
)


class MaterialLiveStreamEmitter:
    """为单次材料 AG-UI 运行维护有界思考/输出尾流，并以节流方式随进度快照推送。"""

    def __init__(self, reporter: ProgressReporter) -> None:
        """初始化空尾流缓冲、当前阶段状态与串行推送锁。"""
        self._reporter = reporter
        self._stage = "recognizing"
        self._message = "正在识别材料…"
        self._percent = 15
        self._thinking_chars = 0
        self._output_chars = 0
        self._thinking_tail = ""
        self._output_tail = ""
        self._truncated_thinking = False
        self._truncated_output = False
        self._stream_kind: Literal["thinking", "output", ""] = ""
        self._last_thinking_section = ""
        self._last_output_section = ""
        self._last_pushed_at = 0.0
        self._push_lock = asyncio.Lock()

    @property
    def has_content(self) -> bool:
        """返回本轮运行是否已经收到过任意思考或输出正文。"""
        return self._thinking_chars > 0 or self._output_chars > 0

    def snapshot(self) -> dict[str, Any]:
        """返回面向前端折叠预览面板的只读有界快照。"""
        return {
            "thinkingChars": self._thinking_chars,
            "outputChars": self._output_chars,
            "thinkingTail": self._thinking_tail,
            "outputTail": self._output_tail,
            "truncatedThinking": self._truncated_thinking,
            "truncatedOutput": self._truncated_output,
            "streamKind": self._stream_kind,
        }

    async def report_stage(self, stage: str, message: str, percent: int) -> None:
        """记录最新业务阶段并附带已有尾流，防止阶段切换冲掉正在查看的输出。"""
        self._stage = stage
        self._message = message
        self._percent = percent
        data = {"liveOutput": self.snapshot()} if self.has_content else None
        async with self._push_lock:
            self._last_pushed_at = monotonic()
            await self._reporter(AgUiActionProgress(stage, message, percent, data=data))

    def _append_tail(self, current: str, addition: str, limit: int) -> tuple[str, bool]:
        """向环形尾流追加文本并按字符上限从头部裁剪。"""
        combined = current + addition
        if len(combined) > limit:
            return combined[-limit:], True
        return combined, False

    def record_chunk(
        self,
        kind: Literal["thinking", "output"],
        text: str,
        *,
        section: str = "",
    ) -> bool:
        """同步追加一段思考或输出到尾流缓冲，返回这是否是该类别的首段内容。"""
        if not text:
            return False
        active_section = section or _current_live_section.get()
        if kind == "thinking":
            first_of_kind = self._thinking_chars == 0
            prefix = ""
            if active_section and active_section != self._last_thinking_section:
                self._last_thinking_section = active_section
                prefix = f"\n── {active_section} ──\n" if self._thinking_tail else f"── {active_section} ──\n"
            self._thinking_chars += len(text)
            self._thinking_tail, truncated = self._append_tail(
                self._thinking_tail, prefix + text, MAX_THINKING_TAIL_CHARS,
            )
            self._truncated_thinking = self._truncated_thinking or truncated
            self._stream_kind = "thinking"
            return first_of_kind
        first_of_kind = self._output_chars == 0
        prefix = ""
        if active_section and active_section != self._last_output_section:
            self._last_output_section = active_section
            prefix = f"\n── {active_section} ──\n" if self._output_tail else f"── {active_section} ──\n"
        self._output_chars += len(text)
        self._output_tail, truncated = self._append_tail(
            self._output_tail, prefix + text, MAX_OUTPUT_TAIL_CHARS,
        )
        self._truncated_output = self._truncated_output or truncated
        self._stream_kind = "output"
        return first_of_kind

    async def flush(self, *, force: bool = False) -> None:
        """按时间窗节流把当前尾流快照推送到前端；force=True 时立即发送。"""
        if not self.has_content:
            return
        now = monotonic()
        if not force and now - self._last_pushed_at < _PUSH_INTERVAL_SECONDS:
            return
        if self._push_lock.locked() and not force:
            # 上一帧仍在刷出时跳过本次非强制推送，最新缓冲将在下一帧自然送达。
            return
        async with self._push_lock:
            self._last_pushed_at = monotonic()
            await self._reporter(
                AgUiActionProgress(
                    self._stage,
                    self._message,
                    self._percent,
                    data={"liveOutput": self.snapshot()},
                )
            )

    async def emit_chunk(
        self,
        kind: Literal["thinking", "output"],
        text: str,
        *,
        section: str = "",
    ) -> None:
        """写入一段思考或输出增量；首个分片立即推送，后续分片按时间窗节流推送。"""
        if not text:
            return
        first_of_kind = self.record_chunk(kind, text, section=section)
        await self.flush(force=first_of_kind)


@contextmanager
def bind_material_live_stream(
    emitter: MaterialLiveStreamEmitter | None,
) -> Iterator[MaterialLiveStreamEmitter | None]:
    """在当前异步上下文绑定材料实时输出推送器，退出时还原原上下文。"""
    token = _current_live_stream.set(emitter)
    try:
        yield emitter
    finally:
        _current_live_stream.reset(token)


@contextmanager
def material_live_section(label: str) -> Iterator[None]:
    """为当前分段、汇总或修复子任务标记尾流分隔标题，退出时自动恢复。"""
    token = _current_live_section.set(label)
    try:
        yield
    finally:
        _current_live_section.reset(token)


def record_material_live_chunk(
    kind: Literal["thinking", "output"],
    text: str,
    *,
    section: str = "",
) -> None:
    """只将增量写入当前上下文尾流，供紧随其后的阶段帧一并携带而不产生重复帧。"""
    emitter = _current_live_stream.get()
    if emitter is not None and text:
        emitter.record_chunk(kind, text, section=section)


async def flush_material_live_stream() -> None:
    """按节流间隔推送已写入的尾流快照，用于无新阶段切换的持续流式输出。"""
    emitter = _current_live_stream.get()
    if emitter is not None:
        await emitter.flush(force=False)


async def emit_material_live_chunk(
    kind: Literal["thinking", "output"],
    text: str,
    *,
    section: str = "",
) -> None:
    """若当前处于材料 AG-UI 运行中，则向前端推送一段思考或正文尾流；否则静默跳过。"""
    emitter = _current_live_stream.get()
    if emitter is not None and text:
        await emitter.emit_chunk(kind, text, section=section)

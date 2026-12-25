"""UI 单页后台生成池的线程安全实时阶段进度与模型输出尾流缓冲。"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import monotonic
from typing import Any, Iterator

from app.agents.messages import _coerce_content_text, extract_chunk_thinking_text

MAX_THINKING_TAIL_CHARS = 6000
MAX_OUTPUT_TAIL_CHARS = 10000
MAX_ISSUE_SUMMARY_CHARS = 160

_current_live_progress: ContextVar[UiDesignLiveProgress | None] = ContextVar(
    "ui_design_live_progress",
    default=None,
)


def summarize_validation_issue(err: str) -> str:
    """将单页校验失败信息压缩为一行简明提示，用于修复轮次实时进度展示。"""

    lines = [line.strip() for line in str(err or "").splitlines() if line.strip()]
    if not lines:
        return ""
    bullet_count = sum(1 for line in lines if line.startswith("- "))
    head = lines[0]
    if bullet_count > 1:
        summary = f"发现 {bullet_count} 处校验问题（{head}）"
    else:
        summary = head
    if len(summary) > MAX_ISSUE_SUMMARY_CHARS:
        return summary[: MAX_ISSUE_SUMMARY_CHARS - 1] + "…"
    return summary


class UiDesignLiveProgress:
    """单页设计稿生成任务的线程安全进度与环形尾流状态。

    后台生成在工作线程同步迭代 LLM 流，而 AG-UI `/ui-design-generation/run` 在
    asyncio 事件循环读取快照；所有读写通过独立互斥锁隔离，且仅保留有限长度的尾部
    输出防止长代码或异常复读占用过多内存。
    """

    def __init__(self) -> None:
        """初始化排队态进度与空尾流缓冲。"""
        now = monotonic()
        self._lock = Lock()
        self._stage = "queued"
        self._stage_label = "排队等待生成槽位"
        self._attempt = 1
        self._max_attempts = 1
        self._repair_mode = ""
        self._issue_summary = ""
        self._started_at = now
        self._updated_at = now
        self._thinking_chars = 0
        self._output_chars = 0
        self._thinking_tail = ""
        self._output_tail = ""
        self._truncated_thinking = False
        self._truncated_output = False
        self._stream_kind = ""
        self._seq = 1

    def set_stage(
        self,
        stage: str,
        label: str,
        *,
        attempt: int | None = None,
        max_attempts: int | None = None,
        repair_mode: str | None = None,
        issue_summary: str | None = None,
        new_call: bool = False,
    ) -> None:
        """更新当前阶段、轮次与修复摘要；开启新一轮模型调用时重置本轮计数并插入分隔线。"""
        with self._lock:
            now = monotonic()
            self._stage = stage
            self._stage_label = label
            if attempt is not None:
                self._attempt = max(1, attempt)
            if max_attempts is not None:
                self._max_attempts = max(self._attempt, max_attempts)
            if repair_mode is not None:
                self._repair_mode = repair_mode
            if issue_summary is not None:
                self._issue_summary = issue_summary
            if new_call:
                self._thinking_chars = 0
                self._output_chars = 0
                self._stream_kind = ""
                if self._output_tail:
                    divider = f"\n── {label} ──\n"
                    self._append_output_locked(divider, count_chars=False)
                if self._thinking_tail:
                    divider = f"\n── {label} ──\n"
                    self._append_thinking_locked(divider, count_chars=False)
            self._updated_at = now
            self._seq += 1

    def _append_thinking_locked(self, text: str, *, count_chars: bool = True) -> None:
        """在持锁状态下追加思考尾流并按上限裁剪头部。"""
        if not text:
            return
        if count_chars:
            self._thinking_chars += len(text)
            self._stream_kind = "thinking"
        combined = self._thinking_tail + text
        if len(combined) > MAX_THINKING_TAIL_CHARS:
            self._thinking_tail = combined[-MAX_THINKING_TAIL_CHARS:]
            self._truncated_thinking = True
        else:
            self._thinking_tail = combined

    def _append_output_locked(self, text: str, *, count_chars: bool = True) -> None:
        """在持锁状态下追加模型代码/补丁尾流并按上限裁剪头部。"""
        if not text:
            return
        if count_chars:
            self._output_chars += len(text)
            self._stream_kind = "output"
        combined = self._output_tail + text
        if len(combined) > MAX_OUTPUT_TAIL_CHARS:
            self._output_tail = combined[-MAX_OUTPUT_TAIL_CHARS:]
            self._truncated_output = True
        else:
            self._output_tail = combined

    def append_chunk(self, chunk: Any) -> None:
        """提取流式 chunk 中的思考片段与正式输出片段并更新心跳时间戳。"""
        thinking = extract_chunk_thinking_text(chunk)
        output = _coerce_content_text(getattr(chunk, "content", ""))
        if not thinking and not output:
            return
        with self._lock:
            if thinking:
                self._append_thinking_locked(thinking)
            if output:
                self._append_output_locked(output)
            self._updated_at = monotonic()
            self._seq += 1

    def snapshot(self) -> dict[str, Any]:
        """返回面向 AG-UI 推送的只读 JSON 快照。"""
        with self._lock:
            now = monotonic()
            return {
                "stage": self._stage,
                "stageLabel": self._stage_label,
                "attempt": self._attempt,
                "maxAttempts": self._max_attempts,
                "repairMode": self._repair_mode,
                "issueSummary": self._issue_summary,
                "elapsedSeconds": max(0, int(now - self._started_at)),
                "idleSeconds": max(0, int(now - self._updated_at)),
                "thinkingChars": self._thinking_chars,
                "outputChars": self._output_chars,
                "thinkingTail": self._thinking_tail,
                "outputTail": self._output_tail,
                "truncatedThinking": self._truncated_thinking,
                "truncatedOutput": self._truncated_output,
                "streamKind": self._stream_kind,
                "seq": self._seq,
            }


@contextmanager
def bind_ui_design_live_progress(
    tracker: UiDesignLiveProgress | None,
) -> Iterator[UiDesignLiveProgress | None]:
    """在当前执行上下文内绑定单页实时进度记录器，退出时恢复原上下文。"""
    token = _current_live_progress.set(tracker)
    try:
        yield tracker
    finally:
        _current_live_progress.reset(token)


def record_ui_design_stage(
    stage: str,
    label: str,
    *,
    attempt: int | None = None,
    max_attempts: int | None = None,
    repair_mode: str | None = None,
    issue_summary: str | None = None,
    new_call: bool = False,
) -> None:
    """若当前上下文已绑定进度记录器，则写入阶段状态，否则静默跳过。"""
    tracker = _current_live_progress.get()
    if tracker is not None:
        tracker.set_stage(
            stage,
            label,
            attempt=attempt,
            max_attempts=max_attempts,
            repair_mode=repair_mode,
            issue_summary=issue_summary,
            new_call=new_call,
        )


def record_ui_design_chunk(chunk: Any) -> None:
    """若当前上下文已绑定进度记录器，则记录模型流式 chunk 尾流。"""
    tracker = _current_live_progress.get()
    if tracker is not None:
        tracker.append_chunk(chunk)

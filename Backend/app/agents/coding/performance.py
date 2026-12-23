"""仅统计二次修改模型调用，复用平台的首增量和供应商用量口径。"""

import json
import logging
from threading import Lock
from time import monotonic_ns
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler

from app.observability.model_stream_timing import ModelStreamTiming
from app.observability.model_usage_callback import _terminal_details, _usage

logger = logging.getLogger(__name__)


class CodingPerformance(BaseCallbackHandler):
    """按本次执行隔离统计，仅输出计时、工具次数和服务实际返回的用量。"""

    def __init__(self):
        """分配独立标识，避免同一工作区多个任务混合。"""
        self.execution = uuid4().hex
        self.lock = Lock()
        self.rounds = 0
        self.active = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        """从请求开始计时，不保留请求消息。"""
        with self.lock:
            self.rounds += 1
            self.active[run_id] = (self.rounds, ModelStreamTiming(monotonic_ns()))

    def on_llm_new_token(self, token, *, run_id, chunk=None, **kwargs):
        """首个有效增量包括工具名、参数、正文或推理，排除空帧。"""
        with self.lock:
            current = self.active.get(run_id)
            if current and current[1].first_token_ns is None:
                current[1].observe(token, chunk)

    def on_llm_end(self, response, *, run_id, **kwargs):
        """记录成功调用，包括以工具请求结束的轮次。"""
        self._finish(run_id, response)

    def on_llm_error(self, error, *, run_id, **kwargs):
        """失败或取消也记录已等待时间，不输出异常正文。"""
        self._finish(run_id, None)

    def _finish(self, run_id, response):
        """只采信明确返回的 Token 数，缺失时保留空值以区别于零命中。"""
        ended = monotonic_ns()
        with self.lock:
            current = self.active.pop(run_id, None)
        if not current:
            return
        number, timing = current
        duration = (ended - timing.started_ns) // 1_000_000
        usage = _usage(response, None, None)
        details, _, message = _terminal_details(response)
        calls = getattr(message, "tool_calls", None) or []
        counts = {name: sum(call.get("name") == name for call in calls)
                  for name in ("edit_file", "edit_file_batch", "write_file", "delete_file")}
        metrics = {
            "execution": self.execution, "round": number, "status": "ok" if response is not None else "error",
            "duration_ms": duration, **timing.finish(ended, duration_ms=duration),
            "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
            "cached_input_tokens": details.get("cached_input_tokens"),
            "reasoning_tokens": details.get("reasoning_tokens"),
            "tool_calls": len(calls), **counts,
        }
        logger.info("coding_model_performance %s", json.dumps(metrics))

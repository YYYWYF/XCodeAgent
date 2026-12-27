"""前端详细设计的临时进度，沿原 LangGraph custom stream 发送。"""

import asyncio
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from time import monotonic
import re

from langchain_core.callbacks import BaseCallbackHandler
from langgraph.config import get_stream_writer

from app.services.run_workers import is_run_cancelled_error

DESIGN_PROGRESS_EVENT = "frontend_implementation_design.progress"
_STEPS = ("上下文准备", "详细设计生成", "详细设计校验", "设计草稿保存")
_current = ContextVar("frontend_design_progress", default=None)


class FrontendDesignProgress(BaseCallbackHandler):
    """记录四个真实步骤和正文活动，不存储模型正文或修改调用参数。"""

    run_inline = True

    def __init__(self, writer):
        """绑定本次节点的临时写入器和单调时间。"""
        self.writer = writer
        self.started = monotonic()
        self.last_emit = 0.0
        self.active = True
        self.step = 0
        self.rows = [{"id": f"frontend-design-{index}", "title": title,
                      "status": "pending", "detail": ""} for index, title in enumerate(_STEPS)]
        self.retry_count = 0
        self.characters = 0
        self.sections = []
        self.line = ""
        self.activity = ""
        self.error = ""

    def stage(self, step, detail=""):
        """切换真实步骤，关键边界立即推送。"""
        if step > self.step:
            self.rows[self.step]["status"] = "completed"
        self.step = step
        self.rows[step].update(status="running", detail=detail)
        self.activity = detail
        self.emit(force=True)

    def model_attempt(self, retry_count):
        """在实际调用前记录当前尝试，清空上一轮正文计数。"""
        self.retry_count = retry_count
        self.characters = 0
        self.sections = []
        self.line = ""
        if retry_count:
            self.rows[2].update(status="pending", detail="")
        self.stage(1, "正在自动修复详细设计" if retry_count else "等待模型响应")

    def on_llm_new_token(self, token, *, chunk=None, **kwargs):
        """只统计模型正文增量，排除推理块并有界识别完整章节标题。"""
        if not self.active:
            return
        content = chunk.message.content if chunk is not None and hasattr(chunk, "message") else token
        if isinstance(content, list):
            content = "".join(item.get("text", "") for item in content
                              if isinstance(item, dict) and item.get("type") == "text")
        if not isinstance(content, str) or not content:
            return
        first_body = self.characters == 0
        self.characters += len(content)
        self.activity = "正在生成"
        lines = (self.line + content).split("\n")
        self.line = lines.pop()[-512:]
        for line in lines:
            match = re.fullmatch(r"## (Page|页面|Shared Module|公共模块|共享模块)\s*[:：]\s*([A-Za-z0-9_ -]{1,100})",
                                 line.strip())
            if match and len(self.sections) < 20:
                label = ("页面 " if match[1] in {"Page", "页面"} else "公共模块 ") + match[2].strip()
                if label not in self.sections:
                    self.sections.append(label)
        self.emit(force=first_body)

    def response(self, text):
        """非流式提供方仍按真实最终正文补齐计数，不伪造中间活动。"""
        if not self.characters:
            self.on_llm_new_token(text + "\n")
            self.characters = len(text)
        elif self.line:
            self.on_llm_new_token("\n")
            self.characters -= 1
        self.emit(force=True)

    def failed(self, error, *, retrying=False):
        """保留当前失败步骤和实际错误，重试继续使用原业务循环。"""
        self.error = str(error)[:500]
        self.rows[self.step].update(status="running" if retrying else "failed", detail=self.error)
        self.activity = "正在准备自动修复" if retrying else "执行失败"
        self.emit(force=True)

    def finish(self):
        """全部实际步骤完成后等待既有 DAG 进度接管面板。"""
        self.rows[self.step]["status"] = "completed"
        self.error = ""
        self.activity = "详细设计已就绪，准备生成 DAG 任务"
        self.emit(force=True)

    def emit(self, *, force=False):
        """流式更新最多每半秒一次，正文和 Prompt 不进入进度事件。"""
        now = monotonic()
        if not self.active or (not force and now - self.last_emit < 0.5):
            return
        self.last_emit = now
        elapsed = int((now - self.started) * 1000)
        summary = f"累计耗时 {elapsed // 1000} 秒 · 已接收正文 {self.characters} 字符 · 设计重试 {self.retry_count} 次 · DAG 尚未开始"
        detail = self.activity
        if self.sections:
            detail += " · 已识别章节：" + "、".join(self.sections)
        if self.error:
            detail += " · 最近失败：" + self.error
        rows = [dict(row) for row in self.rows]
        if rows[self.step]["status"] == "running":
            rows[self.step]["detail"] = detail
        try:
            self.writer({"type": DESIGN_PROGRESS_EVENT, "node_name": "prepare_build_tasks",
                         "message": self.activity, "summary": summary, "rows": rows,
                         "elapsedMs": elapsed, "retryCount": self.retry_count,
                         "bodyChars": self.characters, "sections": list(self.sections), "dagStarted": False})
        except Exception:
            pass  # 展示失败不影响业务执行和现有确认门。

    async def heartbeat(self):
        """等待首个正文时仍按真实墙钟更新，退出时由调用者取消并回收。"""
        while self.active:
            await asyncio.sleep(1)
            self.emit()


def current_design_progress():
    """取得当前协程专属进度，离线调用或确认路径允许为空。"""
    return _current.get()


@asynccontextmanager
async def frontend_design_progress(enabled):
    """在既有规划节点内管理进度生命周期和取消后的迟到回调。"""
    progress = None
    if enabled:
        try:
            progress = FrontendDesignProgress(get_stream_writer())
        except (KeyError, RuntimeError):
            pass
    token = _current.set(progress)
    heartbeat = None
    try:
        if progress:
            progress.stage(0, "正在准备详细设计上下文")
            heartbeat = asyncio.create_task(progress.heartbeat())
        yield progress
    except BaseException as error:
        if progress:
            if isinstance(error, asyncio.CancelledError) or is_run_cancelled_error(error):
                progress.rows[progress.step].update(status="aborted", detail="已取消执行，DAG 尚未开始")
                progress.activity = "详细设计已取消"
                progress.emit(force=True)
            else:
                progress.failed(error)
        raise
    finally:
        if progress:
            progress.active = False
        if heartbeat:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        _current.reset(token)

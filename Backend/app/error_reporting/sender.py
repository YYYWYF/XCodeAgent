"""独立错误通道。两种模式均打印一次完整报文，HTTP 模式额外发送同一份 JSON。"""

import json
import logging
import os
from queue import Full, Queue
from threading import Event, Thread
from app.error_reporting.local_sink import LocalSink
from app.error_reporting.http_sink import HttpSink

logger = logging.getLogger("uvicorn.error")


class _Sender:
    """后台消费有界队列，关闭时处理完已提交的记录再退出。"""

    def __init__(self, http: HttpSink | None) -> None:
        """单个工作线程按提交顺序处理错误。"""
        self.local = LocalSink()
        self.http = http
        self.queue: Queue[dict | None] = Queue(maxsize=128)
        self.closing = Event()
        self.worker = Thread(target=self._run, name="studio-error-reporter", daemon=True)
        self.worker.start()

    def _run(self) -> None:
        """输出异常只生成诊断日志，不回流至采集入口。"""
        while not self.closing.is_set() or not self.queue.empty():
            record = self.queue.get()
            try:
                if record is None:
                    return
                body = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                # 在网络重试之前打印，连接失败或重试都不重复记录正文。
                try:
                    self.local.write(record["recordId"], body)
                except Exception as exc:
                    logger.warning("studio_error_print_failed recordId=%s errorType=%s",
                                   record["recordId"], type(exc).__name__)
                if self.http is not None:
                    self.http.write(record["recordId"], body)
            except Exception as exc:
                logger.warning("studio_error_report_failed recordId=%s errorType=%s",
                               record.get("recordId"), type(exc).__name__)
            finally:
                self.queue.task_done()


_sender: _Sender | None = None


def start() -> None:
    """由 FastAPI 生命周期在环境加载后启动，配置错误只停用当前通道。"""
    global _sender
    if _sender is not None:
        return
    if os.getenv("DEVAGENTSTUDIO_ERROR_REPORT_ENABLED", "").strip().lower() not in {"true", "1", "yes", "on"}:
        logger.info("studio_error_reporting_initialized enabled=False")
        return
    mode = os.getenv("DEVAGENTSTUDIO_ERROR_REPORT_MODE", "").strip().lower()
    if mode not in {"local", "http"}:
        logger.warning("studio_error_reporting_init_failed mode=%s", mode)
        return
    http = None
    if mode == "http":
        try:
            http = HttpSink()
        except Exception as exc:
            # 接收端配置错误只影响上传，控制台仍保留本次启动后的完整报文。
            logger.warning("studio_error_http_init_failed errorType=%s", type(exc).__name__)
    try:
        _sender = _Sender(http)
    except Exception as exc:
        logger.warning("studio_error_reporting_init_failed mode=%s errorType=%s", mode, type(exc).__name__)
        return
    logger.info("studio_error_reporting_initialized enabled=True mode=%s sink=%s", mode,
                "LocalSink+HttpSink" if _sender.http else "LocalSink")


def enabled() -> bool:
    """只有输出初始化成功才收集上下文。"""
    return _sender is not None


def submit(record: dict) -> None:
    """非阻塞提交，满载时保留原有业务处理和本地日志。"""
    sender = _sender
    if sender is not None:
        try:
            sender.queue.put_nowait(record)
        except Full:
            logger.warning("studio_error_report_dropped recordId=%s", record["recordId"])


def close() -> None:
    """停止接收新错误，尽量排空尾部记录，避免退出被网络阻塞。"""
    global _sender
    sender, _sender = _sender, None
    if sender is not None:
        sender.closing.set()
        try:
            sender.queue.put_nowait(None)
        except Full:
            # 满队列时工作线程不会阻塞在 get，排空后可直接观察停止标记。
            pass
        sender.worker.join(timeout=2)
        if sender.worker.is_alive():
            logger.warning("studio_error_report_shutdown_pending")

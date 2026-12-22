"""仅在 HTTP 模式下向独立的 OPS 错误日志接口提交单条报文。"""

import logging
import math
import os
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger("uvicorn.error")


class HttpSink:
    """配置在后台服务启动时固定，连接只在工作线程中建立。"""

    def __init__(self) -> None:
        """校验当前环境提供的完整接收地址和超时时间。"""
        self.url = os.getenv("DEVAGENTSTUDIO_ERROR_REPORT_URL", "").strip()
        url = urlsplit(self.url)
        if (url.scheme not in {"http", "https"} or not url.hostname
                or url.username is not None or url.password is not None or url.fragment):
            raise ValueError("错误上报地址无效")
        self.timeout = float(os.getenv("DEVAGENTSTUDIO_ERROR_REPORT_TIMEOUT_SECONDS", "5"))
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("错误上报超时值无效")

    def write(self, record_id: str, body: str) -> None:
        """仅在未建立连接时重试一次，响应或读取超时不重复发送。"""
        with httpx.Client(timeout=self.timeout, follow_redirects=False, trust_env=False) as client:
            for attempt in range(2):
                try:
                    response = client.post(self.url, content=body.encode("utf-8"),
                                           headers={"Content-Type": "application/json"})
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if attempt:
                        raise
        if response.status_code == 204:
            logger.info("studio_error_report_sent recordId=%s status=204", record_id)
        else:
            logger.warning("studio_error_report_failed recordId=%s status=%s", record_id, response.status_code)

"""行内外均使用现有后端日志输出最终报文。"""

import logging

logger = logging.getLogger("uvicorn.error")


class LocalSink:
    """本地模式不读取 OPS 地址，也不创建 HTTP 客户端。"""

    def write(self, record_id: str, body: str) -> None:
        """完整 JSON 在一条日志内输出，堆栈换行由 JSON 转义。"""
        logger.info("studio_error_report_local %s", body)

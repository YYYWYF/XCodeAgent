"""需求文档沿原 AG-UI 节点进度展示生成、校验与修复，不发送模型工具参数。"""

from langgraph.config import get_stream_writer


def progress(message: str) -> None:
    """只发送本次需求节点的简短执行事实，离线编译时不产生事件。"""
    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer({"type": "requirements.repair.progress", "node_name": "requirements", "message": message})

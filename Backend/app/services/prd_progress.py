"""需求文档沿原 AG-UI 节点进度展示生成、校验与修复，不发送模型工具参数。"""

from typing import Literal

from langgraph.config import get_stream_writer


def progress(message: str) -> None:
    """只发送本次需求节点的简短执行事实，离线编译时不产生事件。"""
    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer({"type": "requirements.repair.progress", "node_name": "requirements", "message": message})


def emit_prd_output(
    kind: Literal["thinking", "output"] = "thinking",
    text: str = "",
    *,
    done: bool = False,
) -> None:
    """向 LangGraph custom stream 实时推送需求生成模型的思考过程与正式输出增量，不写入检查点。"""
    if not text and not done:
        return
    try:
        writer = get_stream_writer()
    except (KeyError, RuntimeError):
        return
    writer({
        "type": "requirements.output",
        "node_name": "requirements",
        "kind": kind,
        **({"text": text} if text else {}),
        **({"done": True} if done else {}),
    })

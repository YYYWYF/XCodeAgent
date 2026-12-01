"""指定节点调试读取当前 Thread，不把聊天回执当作旧执行恢复凭据。"""

from pathlib import Path
from typing import Any


def is_node_debug_request(payload: dict[str, Any]) -> bool:
    """按现有 workflowDebug 开关和目标节点识别节点调试。"""

    props = payload.get("forwardedProps") or {}
    if not isinstance(props, dict):
        return False
    debug = payload.get("workflowDebug") or props.get("workflowDebug") or {}
    return isinstance(debug, dict) and debug.get("enabled") is True and bool(debug.get("resumeFrom"))


async def read_node_debug_source(graph: Any, payload: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    """直接读取本轮所选 Thread 的当前 checkpoint，保留工程隔离而不查询执行索引。"""

    props = payload.get("forwardedProps") or {}
    application = props.get("application") or {}
    workspace = str(props.get("workspaceRoot") or payload.get("workspace") or "").strip()
    project_id = str(application.get("id") or props.get("projectId") or payload.get("projectId") or "").strip()
    thread_id = str(payload.get("threadId") or payload.get("thread_id") or "").strip()
    if not workspace or not thread_id:
        raise ValueError("节点调试需要明确的工作区和工作流 Thread。")
    target = graph(workspace=workspace, project_id=project_id or None) if callable(graph) else graph
    if hasattr(target, "__await__"):
        target = await target
    saved = await target.aget_state({"configurable": {"thread_id": thread_id}})
    values = dict(getattr(saved, "values", {}) or {})
    saved_workspace = values.get("workspace")
    if saved_workspace and Path(str(saved_workspace)).resolve() != Path(workspace).expanduser().resolve():
        raise ValueError("节点调试的 Thread 不属于当前应用工作区。")
    # 业务字段由现有请求适配器选取；只移除会被识别为旧确认提交的投影。
    values.pop("lifecycle", None)
    values["clarification"] = {}
    return target, values

"""仅在同一请求已注入权威状态时，省略无独立信息的步骤交换。"""

import json

from app.agents.frontend.model_step_context import ordinary_page_step


def redundant_step_control(scope, receipt, assistant, result):
    """边界已由真实回执确认，再检查模型协议、证据归属和返回字段。"""
    step = receipt["step"]
    # 最近一次成功控制必须留在对话中，否则模型可能重发上一阶段记录而跳过当前实施。
    if not (receipt["advanced"] and 1 <= step < ordinary_page_step(scope) - 1
            and receipt["task"] == scope.current["id"]):
        return False
    # 仅允许通用用量与结束标识；签名、推理块和未知协议原样保留。
    if (assistant.invalid_tool_calls or assistant.name not in {None, "frontend-generation-agent"}
            or result.artifact is not None
            or result.name != "advance_frontend_step" or result.additional_kwargs
            or assistant.response_metadata.keys() - {
                "finish_reason", "model_name", "model_provider", "token_usage", "system_fingerprint",
                "logprobs", "id", "service_tier",
            }):
        return False
    call = assistant.tool_calls[0]
    args = call["args"]
    # Provider 同时保留原始调用时，只接受同一条标准函数调用，不能丢弃扩展字段。
    if "tool_calls" in assistant.additional_kwargs:
        raw = assistant.additional_kwargs["tool_calls"]
        if not isinstance(raw, list) or len(raw) != 1 or not isinstance(raw[0], dict):
            return False
        item = raw[0]
        function = item.get("function")
        if (item.keys() - {"index", "id", "type", "function"} or item.get("id") != call["id"]
                or item.get("type") != "function" or not isinstance(function, dict)
                or function.keys() != {"name", "arguments"} or function["name"] != call["name"]):
            return False
        try:
            if json.loads(function["arguments"]) != args:
                return False
        except (TypeError, ValueError):
            return False
    evidence = scope.evidence.get(receipt["task"], [])
    if (args.keys() - {"task_id", "completion_evidence", "defer_to_repair"}
            or args.get("defer_to_repair", False) is not False or args.get("task_id") != receipt["task"]
            or len(evidence) < step or not isinstance(evidence[step - 1], str)
            or args.get("completion_evidence") != evidence[step - 1]):
        return False
    # 未知字段（包括 AST 告警）和非平台清单都不得被折叠。
    try:
        state = json.loads(result.content)
    except ValueError:
        return False
    return (isinstance(state, dict) and state.keys() == {"step", "readable_files", "writable_files"}
            and state["step"] == f"step_{step + 1}"
            and all(isinstance(state[key], list) and all(isinstance(path, str) and path.startswith("/")
                                                         for path in state[key])
                    for key in ("readable_files", "writable_files")))

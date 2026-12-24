"""最终前端主模型边界的互斥归因；不保存 Prompt 或源码正文。"""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.observability import telemetry
from app.observability.model_request_observation import observation_digest, serialized_size

_active = ContextVar("frontend_final_context", default=None)
CATEGORIES = ("system_instructions", "core_documents", "task_contract", "platform_state",
              "history_assistant", "history_tool_result", "history_summary", "framework_extras",
              "tool_schema", "history_other", "protocol_or_unclassified")


def _signature(messages):
    """绑定真实消息内容与调用参数，忽略回调可能重新分配的消息身份。"""
    digest = observation_digest()
    for message in messages:
        serialized_size([message.type, message.content, getattr(message, "tool_calls", []),
                         getattr(message, "tool_call_id", None)], digest)
    return digest.digest()


def _measure(value, counter):
    """沿用已有本地计数器估算独立片段，失败不伪造零值。"""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    try:
        tokens = counter([HumanMessage(content=text)])
        tokens = tokens if type(tokens) is int and tokens >= 0 else None
    except Exception:
        tokens = None
    return {"bytes": len(text.encode("utf-8")), "estimated_tokens": tokens}


def _payload(request):
    """用同一 Agent JSON 结构计量前后视图，区别于供应商 SDK 协议。"""
    return {"system": request.system_message.content if request.system_message else None,
            "messages": [{"role": m.type, "content": m.content,
                          "tool_calls": getattr(m, "tool_calls", []),
                          "tool_call_id": getattr(m, "tool_call_id", None)} for m in request.messages],
            "tools": [convert_to_openai_tool(tool) for tool in (request.tools or [])]}


def _tool_source(message, scope):
    """按真实回执及正式路径区分读取来源，未知归属不猜成当前页源码。"""
    if message.status == "error":
        return "tool_error"
    receipt = scope.request_history.receipts.get(message.tool_call_id)
    if receipt is None:
        return "other_tool_result"
    name, path = receipt["name"], receipt["path"]
    if name in {"grep", "code_graph_context"}:
        return "grep" if name == "grep" else "code_graph"
    if name != "read_file":
        return "other_tool_result"
    task = next((p for p in scope.packets if p["id"] == receipt["task"]), {})
    if path == task.get("implementation_contract", {}).get("confirmed_design"):
        return "confirmed_design"
    if path in task.get("target_files", []):
        return "target_source"
    return "dependency_source"


def snapshot(request, scope, counter, *, before_request=None, projection=None):
    """只在启用观测的最终门禁之后计量，每个序列化片段恰归入一类。"""
    buckets = {name: [] for name in CATEGORIES}
    sources = {}
    parents = {}
    system_sources = {}
    system = request.system_message
    for block in (system.content_blocks if system else []):
        category = {"frontend-build-static-context": "core_documents",
                    "frontend-build-platform-context": "platform_state"}.get(block.get("id"), "system_instructions")
        buckets[category].append(block)
        if category == "system_instructions":
            from app.agents.frontend.request_history import fingerprint

            source = getattr(scope, "system_source_hashes", {}).get(fingerprint(block.get("text")), "unknown")
            system_sources.setdefault(source, []).append(block)
        if category == "core_documents":
            documents = json.loads(block["text"].split("\n", 1)[1])["core_documents"]
            for path, body in documents.items():
                source = "template_agents" if path == "/frontend/AGENTS.md" else "engineering_standards"
                sources[source] = [body]
                parents[source] = category
    for message in request.messages:
        if message.id == "frontend-build-initial-tasks":
            category = "task_contract"
        elif isinstance(message, AIMessage):
            category = "history_assistant"
        elif isinstance(message, ToolMessage):
            category = "history_tool_result"
        else:
            # 无可靠来源标记的摘要、Memory、Skills 不能按文字猜测归属。
            category = "history_other"
        buckets[category].append({"role": message.type, "content": message.content,
                                  "tool_calls": getattr(message, "tool_calls", []),
                                  "tool_call_id": getattr(message, "tool_call_id", None)})
        if isinstance(message, AIMessage):
            sources.setdefault("assistant_content", []).append(message.content)
            parents["assistant_content"] = category
            for call in message.tool_calls:
                source = "write_arguments" if call["name"] in {"write_file", "edit_file"} else "tool_arguments"
                sources.setdefault(source, []).append(call)
                parents[source] = category
        elif isinstance(message, ToolMessage):
            source = _tool_source(message, scope)
            sources.setdefault(source, []).append(message.content)
            parents[source] = category
    buckets["tool_schema"] = [convert_to_openai_tool(tool) for tool in (request.tools or [])]
    tool_sources = []
    for schema in buckets["tool_schema"]:
        name = schema.get("function", schema).get("name")
        source = ("filesystem" if name in {"read_file", "write_file", "edit_file", "grep"} else
                  "frontend_control" if name in {"advance_frontend_step", "complete_frontend_task"} else
                  "frontend_graph" if name == "code_graph_context" else
                  "frontend_delete" if name == "delete_file" else "unknown")
        tool_sources.append({"name": name if source != "unknown" else "unknown", "source": source,
                             **_measure(schema, counter)})
    categories = {name: _measure(values, counter) if values else {"bytes": 0, "estimated_tokens": 0}
                  for name, values in buckets.items()}
    whole = _measure(_payload(request), counter)["estimated_tokens"]
    before = _measure(_payload(before_request), counter)["estimated_tokens"] if before_request is not None else None
    values = [value["estimated_tokens"] for value in categories.values()]
    classified = sum(values) if all(value is not None for value in values) else None
    stats = scope.request_history.stats
    return {
        "version": 1, "boundary": "agent_final_request", "measurement": "estimated",
        "counter_method": "existing_local_counter_json_fragments", "coverage_status": "partial",
        "estimated_total_input_tokens": whole, "classified_estimated_tokens": classified,
        "unclassified_estimated_tokens": None,
        "estimation_difference": whole - classified if whole is not None and classified is not None else None,
        "categories": categories,
        "tool_sources": tool_sources, "tool_count": len(tool_sources),
        "system_sources": {key: _measure(value, counter) for key, value in system_sources.items()},
        "sources": {key: {**_measure(value, counter), "parent": parents[key]} for key, value in sources.items()},
        "projection": {"profile": "history", "before_estimated_tokens": before,
                       "after_estimated_tokens": whole, "removed_groups": stats["removed_groups"],
                       "reason_counts": {key: stats[key] for key in ("completed_page", "same_source_duplicate")},
                       "conservative_fallback_count": stats["conservative_fallback"],
                       "restore_reads": stats["restore_reads"], "reused_reads": stats["reused_reads"],
                       "expected_missing_count": scope.retry.expected_missing_count,
                       "expected_missing_resolved_count": scope.retry.expected_missing_resolved_count,
                       "isolated_failure_count": stats.get("isolated_failure_count", 0),
                       "candidates": stats.get("candidates"),
                       "removed_kind_counts": stats.get("removed_kind_counts"),
                       "blocked_reason_counts": stats.get("blocked_reason_counts"),
                       "blocked_estimated_tokens": stats.get("blocked_estimated_tokens"),
                       "elapsed_ms": stats.get("elapsed_ms"),
                       **(projection or {})},
    }


@contextmanager
def bind_frontend_context(request, scope, counter, **measurements):
    """按调用隔离数值快照，异常、取消及异步调用均在 finally 撤销绑定。"""
    value = None
    if telemetry.enabled():
        try:
            value = {"signature": _signature(([request.system_message] if request.system_message else []) + request.messages),
                     "context": snapshot(request, scope, counter, **measurements),
                     "task": (scope.current or {}).get("id"),
                     "step": f"step_{scope.step}" if scope.step else None,
                     "claimed": False, "lock": Lock()}
        except Exception:
            pass  # 统计或工具 Schema 不可识别时缺失，不影响业务调用。
    token = _active.set(value)
    try:
        yield
    finally:
        _active.reset(token)


def claim_frontend_context(messages):
    """只允许匹配真实最终消息的一个主回调领取，绝不按时间绑定摘要调用。"""
    value = _active.get()
    if value is None or len(messages) != 1:
        return None
    with value["lock"]:
        if value["claimed"] or value["signature"] != _signature(messages[0]):
            return None
        value["claimed"] = True
        return value["context"], value["task"], value["step"]

"""实际模型请求的安全配置和上下文量，只保存数值及进程密钥摘要。"""

import hashlib
import hmac
import json
import math
import re
import secrets
from functools import lru_cache


@lru_cache(maxsize=1)
def _key():
    """首次启用时生成进程密钥，摘要仅用于比较同进程的请求。"""
    return secrets.token_bytes(32)


def observation_digest():
    """构造同进程可比较的安全摘要状态。"""
    return hmac.new(_key(), digestmod=hashlib.sha256)


def serialized_size(value, digest=None):
    """计算紧凑 UTF-8 JSON 体积，按段输入摘要，无需拼接一份完整正文。"""
    size = 0
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
    for part in encoder.iterencode(value):
        encoded = part.encode("utf-8", errors="replace")
        size += len(encoded)
        if digest is not None:
            digest.update(encoded)
    return size


def safe_tool_id(value):
    """只接受协议生成的短工具身份，拒绝控制字符和任意对象。"""
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", value) else None


def request_facts(payload):
    """读取已装配的供应商请求，按互斥来源分类，忽略无法识别的内容。"""
    fields = {}
    extra = payload.get("extra_body")
    config = {**payload, **extra} if isinstance(extra, dict) else payload
    limit = next((config[key] for key in ("max_completion_tokens", "max_output_tokens", "max_tokens")
                  if type(config.get(key)) is int and config[key] >= 0), None)
    thinking = config.get("thinking")
    mode = thinking.get("type") if isinstance(thinking, dict) else None
    reasoning = config.get("reasoning")
    effort = config.get("reasoning_effort")
    if effort is None and isinstance(reasoning, dict):
        effort = reasoning.get("effort")
    temperature = config.get("temperature")
    fields.update(
        requested_temperature=temperature if type(temperature) in (int, float) and math.isfinite(temperature)
        and 0 <= temperature <= 2 else None,
        requested_max_output_tokens=limit,
        requested_thinking_mode=mode if mode in ("enabled", "disabled", "adaptive") else None,
        requested_reasoning_effort=effort if effort in (
            "none", "minimal", "low", "medium", "high", "xhigh", "max"
        ) else None,
    )
    try:
        messages = config.get("messages", config.get("input"))
        system = config.get("system", config.get("instructions"))
        tools = config.get("tools")
        digest = observation_digest()
        digest.update(b"tools\0")
        fields["request_tool_schema_bytes"] = serialized_size(tools, digest) if tools is not None else 0
        digest.update(b"system\0")
        fields["request_system_bytes"] = serialized_size(system, digest) if system is not None else 0
        if not isinstance(messages, list):
            return fields, None
        prefix_digest = digest.copy()
        prefix = True
        blocks = []
        injected = {}
        dynamic_bytes = tool_bytes = 0
        message_bytes = 2 + max(0, len(messages) - 1)
        for message in messages:
            entry_digest = observation_digest()
            size = serialized_size(message, entry_digest)
            signature = entry_digest.digest()
            digest.update(signature)
            if len(messages) <= 256:
                blocks.append(signature)
            message_bytes += size
            role = message.get("role") if isinstance(message, dict) else None
            nested_tool_bytes = 0
            if isinstance(message, dict):
                if role == "tool" or message.get("type") == "function_call_output":
                    tool_id = safe_tool_id(message.get("tool_call_id") or message.get("call_id"))
                    if tool_id is not None and len(injected) < 16:
                        injected[tool_id] = size
                body = message.get("content")
                for part in body if isinstance(body, list) else ():
                    if isinstance(part, dict) and part.get("type") == "tool_result":
                        tool_id = safe_tool_id(part.get("tool_use_id"))
                        part_bytes = serialized_size(part)
                        nested_tool_bytes += part_bytes
                        if tool_id is not None and len(injected) < 16:
                            injected[tool_id] = part_bytes
            if role in ("system", "developer"):
                fields["request_system_bytes"] += size
            elif role == "tool" or isinstance(message, dict) and message.get("type") == "function_call_output":
                tool_bytes += size
            else:
                tool_bytes += nested_tool_bytes
                dynamic_bytes += size - nested_tool_bytes
            if prefix and role in ("system", "developer"):
                prefix_digest = digest.copy()
            else:
                prefix = False
        fields.update(
            request_message_count=len(messages), request_message_bytes=message_bytes,
            request_history_bytes=dynamic_bytes, request_tool_message_bytes=tool_bytes,
            request_prefix_fingerprint=prefix_digest.hexdigest(),
            request_tool_results=[{"tool_call_id": identifier, "bytes": size}
                                  for identifier, size in injected.items()],
        )
        return fields, tuple(blocks) if len(messages) <= 256 else None
    except Exception:
        # 非 JSON SDK 对象保持未知，仍保留可确认的配置值。
        return fields, None

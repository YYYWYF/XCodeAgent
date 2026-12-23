"""仅为当前模型请求整理工具历史，原始消息和工具配对由 Agent 保留。"""

from collections import defaultdict
from itertools import groupby
import json
from pathlib import Path

from deepagents.backends.utils import format_content_with_line_numbers
from langchain_core.messages import ToolMessage

from .files import CodingFiles
from .reading import Observation


def _size(text: str) -> int:
    """按 UTF-8 字节估算消耗，中文说明与 ASCII 源码使用同一预算单位。"""
    return len(text.encode("utf-8", errors="replace"))


def tool_budget(request) -> int:
    """优先使用模型的输入容量，未知网关按 48K 估算，预留回答、系统说明、工具定义和对话空间。"""
    profile = getattr(request.model, "profile", None) or {}
    window = profile.get("max_input_tokens") or 49152
    reserve = min(window // 4, getattr(request.model, "max_tokens", None) or 4096)
    # 代码、行号和标点通常比普通英文更密集，按每个 token 约三字节保守分配。
    available = (window - reserve) * 3
    if request.system_message:
        available -= _size(str(request.system_message.content))
    for tool in request.tools:
        if isinstance(tool, dict):
            available -= _size(str(tool))
        else:
            available -= _size(tool.description or "") + _size(json.dumps(tool.args, ensure_ascii=False))
    for msg in request.messages:
        available -= 48
        if not isinstance(msg, ToolMessage):
            available -= _size(str(msg.content)) + _size(str(getattr(msg, "tool_calls", "")))
    return max(0, available)


def _ranges(numbers: set[int]) -> list[tuple[int, int]]:
    """把重叠或连续的源码行归并成左闭右开的零基区间。"""
    ranges = []
    for _, pairs in groupby(enumerate(sorted(numbers)), key=lambda pair: pair[1] - pair[0]):
        group = [line for _, line in pairs]
        ranges.append((group[0], group[-1] + 1))
    return ranges


def _shorten(text: str, budget: int) -> str:
    """长诊断同时保留开头与结尾，避免丢失最后的失败原因。"""
    if _size(text) <= budget:
        return text
    raw = text.encode("utf-8", errors="replace")
    half = max(0, (budget - 60) // 2)
    if not half:
        return "历史结果已收起，可重新查询。"
    return raw[:half].decode("utf-8", "ignore") + "\n…中间已省略…\n" + raw[-half:].decode("utf-8", "ignore")


def _source_view(name: str, source: str, views: list[Observation], hits: set[int],
                 budget: int) -> tuple[str, set[int]]:
    """完整保留能放下的源码，否则优先展示最新请求和搜索命中附近的完整行。"""
    lines = source.splitlines()
    if not lines:
        return f"{name} 文件为空。", set()
    # 按读取请求由新到旧追加，同版本同一行只展示一次。命中绝不扩大已读取的范围。
    selected: set[int] = set()
    requested: set[int] = set()
    remaining = budget - _size(name) - 120
    focus = {i for n in hits for i in range(n - 7, n + 6)}
    for view in views:
        indexes = set(range(view.offset, min(len(lines), view.offset + view.limit))) - requested
        requested.update(indexes)
        # 搜索命中和刚请求的区间优先。容量不足时从行边界截断，不能跳过长行拼凑零散短行。
        for region in (indexes & focus, indexes - focus):
            for start, end in _ranges(region):
                for i in range(start, end):
                    cost = _size(lines[i]) + 8
                    if remaining < cost:
                        break
                    remaining -= cost
                    selected.add(i)
    spans = _ranges(selected)
    label = "、".join(f"{start + 1}–{end}" for start, end in spans)
    header = f"{name} 最新版本共 {len(lines)} 行，本轮可见 {label or '无完整行'}。"
    if len(selected) < len(lines):
        missing = next(i for i in range(len(lines)) if i not in selected)
        header += f"仅在缺少必要信息时补读，首个缺口 offset={missing}，长行可 grep 定位。"
    body = [format_content_with_line_numbers(lines[a:b], start_line=a + 1) for a, b in spans]
    return "\n".join([header, *body]), selected


def project_history(request, files: CodingFiles, observations: dict[str, Observation]):
    """优先保留最新诊断和可编辑源码，按文件分配预算，压缩较早的查找结果。"""
    messages = list(request.messages)
    sources = defaultdict(list)
    hits = defaultdict(set)
    important, other = [], []
    remaining = tool_budget(request)
    visible: dict[Path, set[int]] = {}

    def replace(index: int, content: str) -> None:
        """只更改送入本轮模型的副本，保留原始工具身份和结果。"""
        nonlocal remaining
        messages[index] = messages[index].model_copy(update={"content": content})
        remaining -= _size(content)

    for i in reversed(range(len(messages))):
        msg = messages[i]
        if not isinstance(msg, ToolMessage) or not isinstance(msg.content, str):
            continue
        view = observations.get(msg.tool_call_id)
        if view and view.edit_version:
            path, version = view.edit_version
            if files.edit_versions.get(path, 0) != version:
                # 只收起过时的回执，保留原工具调用配对、状态和真实执行记录。
                replace(i, "文件已更新，旧编辑回执已失效。")
                continue
        if view and view.invalidated:
            replace(i, "所查文件已修改，旧搜索结果已失效。")
            continue
        if view and view.source:
            if files.seen.get(view.source) != view.version:
                replace(i, "该读取版本已失效。")
                continue
            entries = sources[view.source]
            if entries:
                replace(i, "同文件读取已合并至后续结果。")
            entries.append((i, view))
        elif msg.status == "error" or msg.name in {"edit_file", "edit_file_batch", "write_file", "delete_file", "run_check"}:
            important.append(i)
        else:
            if view:
                for path, numbers in view.hits.items():
                    hits[path].update(numbers)
            other.append(i)

    for i in important:
        replace(i, _shorten(messages[i].content, max(0, remaining // 3)))
    # 预留部分空间给技能和工程规范，短文件用不完的预算留给其他文件。
    reserve = min(max(0, remaining // 3), sum(_size(messages[i].content) for i in other))
    pending = sorted(sources, key=lambda path: len(files.documents[path]))
    for index, path in enumerate(pending):
        budget = max(0, (remaining - reserve) // (len(pending) - index))
        entries = sources[path]
        content, visible[path] = _source_view(
            "/" + path.relative_to(files.root).as_posix(), files.documents[path],
            [view for _, view in entries], hits[path], budget,
        )
        if messages[entries[0][0]].content.startswith("重复读取，"):
            content = "本次读取已覆盖，直接利用下列代码。\n" + content
        replace(entries[0][0], content)
    for i in other:
        replace(i, _shorten(messages[i].content, max(0, remaining)))
    return messages, visible

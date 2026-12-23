"""离线性能报告的关联、时间边界和数据完整性。"""

from collections import Counter, defaultdict
from graphlib import CycleError, TopologicalSorter
from math import ceil
from statistics import median

from app.observability.build_baseline_report import _metric, _ratio, _sum, _token
from app.observability.build_model_timing_report import timing_pair


def extra(row):
    """读取标准上下文，与历史缺项共用同一入口。"""
    return (row.get("context") or {}).get("extra") or {}


def model(row):
    """读取可选模型字段。"""
    return row["data"].get("model") or {}


def group_key(row):
    """以真实项目和工作流 Run 分组，未知 Run 退到独立 Trace。"""
    identity = row.get("identity") or {}
    metadata = extra(row)
    return (
        identity.get("project_id"), identity.get("run_id") or row["data"]["trace_id"],
        metadata.get("planning_run_id"), metadata.get("build_run_id"),
        (row.get("context") or {}).get("business_stage"),
    )


def integrity(rows):
    """核对终态、父链及根保存的片段计数，未写诊断无法从文件反推。"""
    parents = {row["data"]["span_id"]: row["data"] for row in rows}
    groups = defaultdict(list)
    missing_status = missing_parent = 0
    for data in parents.values():
        groups[data["trace_id"]].append(data)
        missing_status += data.get("status") is None
        parent_id = data.get("parent_span_id")
        if parent_id:
            parent = parents.get(parent_id, {})
            missing_parent += parent.get("trace_id") != data["trace_id"]
    invalid_trace = 0
    for members in groups.values():
        roots = [data for data in members if not data.get("parent_span_id")]
        if len(roots) != 1:
            invalid_trace += 1
            continue
        by_span = {data["span_id"]: data for data in members}
        resolved = {roots[0]["span_id"]}
        cyclic = False
        for span in by_span:
            chain = set()
            while span in by_span and span not in resolved:
                if span in chain:
                    cyclic = True
                    break
                chain.add(span)
                span = by_span[span].get("parent_span_id")
            resolved.update(chain)
        expected = roots[0].get("metrics") or {}
        counts = Counter(data.get("span_kind") for data in members if data.get("parent_span_id"))
        invalid_trace += cyclic or any(expected[f"{key}_spans"] != counts[key] for key in ("node", "model", "tool")
                             if expected.get(f"{key}_spans") is not None)
    return missing_status, missing_parent, invalid_trace


def model_metrics(row):
    """仅用同类且边界完整的可见时间窗计算耗时和吞吐。"""
    fields = model(row)
    pair = timing_pair(row)
    comparable = fields.get("stream_observation_status") not in {
        "multiple_client_attempts", "raw_protocol_unavailable"
    }

    def delta(start, end):
        """检查边界顺序和尝试可比性。"""
        a, b = fields.get(start), fields.get(end)
        return b - a if comparable and type(a) is int and type(b) is int and b >= a else None

    business = [fields[key] for key in ("raw_first_content_delta_ms", "raw_first_tool_call_delta_ms")
                if fields.get(key) is not None]
    raw_output = delta("raw_first_effective_delta_ms", "raw_last_effective_delta_ms")
    output = fields.get("output_tokens")
    # 完整输出窗口含 reasoning、正文和工具三类，整体供应商用量不用于单类 TPS。
    # SDK/供应商是否把额外生成 Token 计入用量属于边界证据，因此只给客户端观测速率。
    tps = (output * 1000 / raw_output if raw_output and output is not None
           and row["data"].get("status") == "completed" and fields.get("usage_status") == "complete"
           and (fields.get("raw_effective_chunk_count") or 0) > 1
           and (fields.get("reasoning_tokens") == 0 or fields.get("requested_thinking_mode") == "disabled")
           and fields.get("raw_reasoning_chunk_count") == 0
           and fields.get("finish_reason") in {"stop", "tool_calls", "tool_use", "end_turn"} else None)
    duration, transport_end = row["data"].get("duration_ms"), fields.get("transport_end_ms")
    return {
        "Callback TTFT": pair[1] if pair else None,
        "Raw TTFT": fields.get("raw_first_effective_delta_ms") if comparable else None,
        "Business TTFT": min(business) if comparable and business else None,
        "传输至首协议帧": delta("transport_start_ms", "raw_first_chunk_ms"),
        "响应头等待": delta("transport_start_ms", "transport_headers_received_ms"),
        "思考跨度": delta("raw_first_reasoning_delta_ms", "raw_last_reasoning_delta_ms"),
        "正文跨度": delta("raw_first_content_delta_ms", "raw_last_content_delta_ms"),
        "工具跨度": delta("raw_first_tool_call_delta_ms", "raw_last_tool_call_delta_ms"),
        "参数跨度": delta("raw_first_tool_arguments_delta_ms", "raw_last_tool_arguments_delta_ms"),
        "传输收尾": delta("raw_last_effective_delta_ms", "transport_end_ms"),
        "SDK 收尾": (duration - transport_end if comparable and type(duration) is int
                    and type(transport_end) is int and duration >= transport_end else None),
        "客户端输出 Token/s": tps,
    }


def percentiles(values):
    """报告有效样本数、P50、nearest-rank P95 及最大值。"""
    known = sorted(value for value in values if value is not None)
    return (len(known), median(known), known[ceil(len(known) * .95) - 1], known[-1]) if known else (0, None, None, None)


def cache_rate(row):
    """只以已规范化的真实输入 Token 为分母。"""
    read, total = _token(row, "cached_input_tokens"), _token(row, "input_tokens")
    return _ratio(read, total) if read is not None and total is not None and read <= total else None


def active_time(rows):
    """计算一个单调时钟域内任务区间并集，缺失和跨暂停保留未知。"""
    traces = {row["data"]["trace_id"] for row in rows}
    ends = [(row["data"].get("start_offset_ms"), row["data"].get("end_offset_ms")) for row in rows]
    if len(traces) != 1 or any(a is None or b is None or b < a for a, b in ends):
        return None
    total = right = 0
    for start, end in sorted(ends):
        total += max(0, end - max(start, right))
        right = max(right, end)
    return total


def critical_path(attempts, roots):
    """对同一完整 DAG 的单次有效任务尝试计算最长依赖链执行耗时。"""
    if len(roots) != 1 or roots[0]["data"].get("status") != "completed" or not attempts:
        return None
    by_id = {extra(row).get("task_id"): row for row in attempts}
    if None in by_id or len(by_id) != len(attempts) or _metric(roots[0], "planned_tasks") != len(attempts):
        return None
    dag = {task: extra(row).get("task_dependency_ids") for task, row in by_id.items()}
    if any(deps is None or not set(deps) <= by_id.keys() for deps in dag.values()):
        return None
    try:
        path = {}
        for task in TopologicalSorter(dag).static_order():
            data = by_id[task]["data"]
            if data.get("duration_ms") is None or data.get("end_offset_ms") is None or data.get("status") != "completed":
                return None
            path[task] = data["duration_ms"] + max((path[dep] for dep in dag[task]), default=0)
        return max(path.values())
    except CycleError:
        return None


def tool_links(rows):
    """使用同一 Trace 和工具调用身份关联模型完成与后续工具注入。"""
    generated, injected = defaultdict(list), defaultdict(list)
    for row in rows:
        fields = model(row)
        trace_id = row["data"]["trace_id"]
        for identity in fields.get("tool_call_ids") or ():
            generated[trace_id, identity].append(row["data"]["span_id"])
        for result in fields.get("request_tool_results") or ():
            injected[trace_id, result["tool_call_id"]].append((row["data"]["span_id"], result["bytes"]))
    return generated, injected


def task_cost(rows):
    """按唯一模型片段累计用量，Retry 和 Repair 子集可重叠。"""
    models = [row for row in rows if row["data"]["span_kind"] == "model"]
    tools = [row for row in rows if row["data"]["span_kind"] == "tool"]
    return (
        len(models), len(tools), _sum(_token(row, "total_tokens") for row in models),
        _sum(_token(row, "total_tokens") for row in models if extra(row).get("retry")),
        _sum(_token(row, "total_tokens") for row in models if extra(row).get("repair")),
    )


def step_costs(rows, timeline):
    """从相邻真实步骤切换计算时间，未关闭的步骤保留未知。"""
    starts, ends, members = {}, {}, defaultdict(list)
    for row in rows:
        metadata, data = extra(row), row["data"]
        prefix = data["trace_id"], metadata.get("attempt_id"), metadata.get("task_id")
        if (step := metadata.get("step_id")) is not None:
            members[(*prefix, step)].append(row)
    for row in timeline:
        metadata, data = extra(row), row["data"]
        prefix = data["trace_id"], metadata.get("attempt_id"), metadata.get("task_id")
        if data.get("run_name") != "frontend_step_transition":
            continue
        previous, current = _metric(row, "from_step"), _metric(row, "to_step")
        if previous:
            ends[(*prefix, f"step_{previous}")] = data.get("start_offset_ms")
        if current:
            starts[(*prefix, f"step_{current}")] = data.get("start_offset_ms")
    for key in sorted(members, key=str):
        start, end = starts.get(key), ends.get(key)
        elapsed = end - start if start is not None and end is not None and end >= start else None
        yield key[2], key[1], key[3], elapsed, *task_cost(members[key])

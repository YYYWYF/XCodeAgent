"""按运行身份渲染五维性能报告的 Markdown 明细。"""

from collections import defaultdict
from app.observability.frontend_context_report import frontend_context_section

from app.observability.build_baseline_report import _metric, _ratio, _sum, _token
from app.observability.performance_metrics import (
    active_time, cache_rate, critical_path, extra, group_key, integrity, model,
    model_metrics, percentiles, step_costs, task_cost, tool_links,
)

REPORTS = ("performance-summary", "model-calls", "context-analysis", "cache-analysis", "tool-analysis", "task-analysis")
PROMPT_KEYS = ("initial_prompt_bytes", "project_plan_bytes", "workspace_context_bytes", "task_context_bytes",
               "system_prompt_bytes", "skills_prompt_bytes", "engineering_prompt_bytes", "prompt_source_injections")
MODEL_CONFIG = ("provider", "name", "model_transport", "stream_observation_source", "stream_observation_status",
                "requested_max_output_tokens", "requested_temperature", "requested_thinking_mode", "requested_reasoning_effort")
REQUEST_SIZES = ("request_message_count", "request_message_bytes", "request_system_bytes",
                 "request_history_bytes", "request_tool_message_bytes", "request_tool_schema_bytes")



def _cell(value):
    """安全展示标识与数值，避免外部导出记录破坏 Markdown 表格。"""
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace(
        "|", "&#124;"
    ).replace("\r", " ").replace("\n", " ")


def _table(headers, rows):
    """生成统一的 Markdown 数据表。"""
    lines = [headers, ("---",) * len(headers), *rows]
    return "\n".join("| " + " | ".join(map(_cell, row)) + " |" for row in lines)


def _matches(row, filters, allowed_attempts):
    """使用真实当前身份筛选，模型筛选可包含同一尝试的任务和工具。"""
    metadata = extra(row)
    fields = {
        "run": (row.get("identity") or {}).get("run_id"), "build_run": metadata.get("build_run_id"),
        "stage": (row.get("context") or {}).get("business_stage"), "owner": metadata.get("task_owner"),
        "task_kind": metadata.get("task_kind"), "step": metadata.get("step_id"),
    }
    if any(key != "model" and fields.get(key) != value for key, value in filters.items()):
        return False
    selected = filters.get("model")
    if selected is None:
        return True
    if row["data"]["span_kind"] == "model":
        return model(row).get("name") == selected
    return (row["data"]["trace_id"], metadata.get("attempt_id")) in allowed_attempts


def _identity(row):
    """呈现 Task、Attempt、Step、Span 和详细 Trace 的可信定位字段。"""
    metadata = extra(row)
    return (metadata.get("task_id"), metadata.get("attempt_id"), metadata.get("step_id"),
            row["data"]["span_id"], metadata.get("agent_trace_file"), metadata.get("callback_run_id"))


IDENTITY = ("Task", "Attempt", "Step", "Span", "详细 Trace 相对路径", "Callback Run")


def _model_sections(rows):
    """输出时间分布及逐次调用，保留每项证据的样本数。"""
    times = [model_metrics(row) for row in rows]
    statistics = [(key, *percentiles(item[key] for item in times)) for key in times[0]] if times else []
    timings = tuple(times[0]) if times else ()
    columns = (
        "input_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "finish_reason",
        "streaming", "transport_attempt_count", "raw_chunk_count", "raw_effective_chunk_count",
        "raw_max_tool_arguments_delta_bytes", "callback_first_chunk_ms", "callback_effective_chunk_count",
    )
    detail = [(*_identity(row), *(model(row).get(key) for key in (*MODEL_CONFIG, *columns)), *measures.values())
              for row, measures in sorted(zip(rows, times), key=lambda pair: pair[1]["Raw TTFT"]
                                          or pair[1]["Callback TTFT"] or 0, reverse=True)]
    return "\n\n".join((
        "时间以 ms 计。Callback TTFT 沿用现有口径。各输出跨度可重叠。客户端时钟无法分离服务端排队、"
        "Prefill、计算和网关缓冲。吞吐仅在完整输出用量和首末有效帧可配对、无已知推理用量且至少两帧时展示。",
        _table(("指标", "样本", "P50", "P95", "最大值"), statistics),
        _table((*IDENTITY, *MODEL_CONFIG, *columns, *timings), detail),
    ))


def _context_section(models, prompts):
    """显示注入来源、实际请求体积及有证据的前缀重复候选。"""
    previous = set()
    calls = []
    for row in sorted(models, key=lambda item: (item["data"]["trace_id"], item["data"].get("start_offset_ms") or 0)):
        fields = model(row)
        fingerprint = fields.get("request_prefix_fingerprint")
        signature = (row["data"]["trace_id"], fingerprint)
        calls.append((*_identity(row), extra(row).get("model_round"), *(fields.get(key) for key in REQUEST_SIZES),
                      fields.get("context_change"), signature in previous if fingerprint else None))
        if fingerprint:
            previous.add(signature)
    return "\n\n".join((
        "Prompt 来源在实际拼装边界采集，任务包等分项包含于初始 Prompt。供应商请求统计按紧凑 UTF-8 JSON，"
        "请求字节不含 HTTP 封装。技术规划、工程设计及 Repair 片段嵌入任务包时，独立体积为 N/A。",
        _table((*IDENTITY, *PROMPT_KEYS), [(*_identity(row), *(_metric(row, key) for key in PROMPT_KEYS))
                                           for row in prompts]),
        _table((*IDENTITY, "轮次", *REQUEST_SIZES, "消息序列变化", "同 Trace 重复前缀候选"), calls),
        frontend_context_section(models, _table),
    ))


def _cache_section(models):
    """同时呈现缓存用量、前缀与本次观测耗时，便于按样本核对。"""
    keys = ("input_tokens", "cached_input_tokens", "cached_write_input_tokens", "uncached_input_tokens",
            "cache_usage_status", "request_prefix_fingerprint")
    return "\n\n".join((
        "缓存读取率为读缓存 Token 除以规范化输入 Token。指纹可在同一进程内核对前缀。耗时与缓存数据并排"
        "显示，关联受请求大小、模型、网关和运行条件影响。",
        _table((*IDENTITY, *keys, "读取率", "客户端 TTFT ms"), [
            (*_identity(row), *(model(row).get(key) for key in keys), cache_rate(row), _token(row, "ttft_ms"))
            for row in models
        ]),
    ))


def _tool_section(tools, full_rows):
    """按真实工具 ID 映射生成和注入，关联歧义单独保留。"""
    generated, injected = tool_links(full_rows)
    metrics = ("tool_argument_bytes", "tool_result_bytes", "tool_permission_denied", "duplicate_read", "duplicate_read_kind",
               "frontend_read_repeated_covered_count")
    calls = []
    grouped = defaultdict(list)
    for row in tools:
        metadata, data = extra(row), row["data"]
        grouped[data.get("run_name")].append(row)
        key = data["trace_id"], metadata.get("tool_call_id")
        origins = generated.get(key, [])
        uses = injected.get(key, [])
        calls.append((data.get("run_name"), data.get("status"), data.get("duration_ms"), *_identity(row),
                      metadata.get("tool_call_id"), origins[0] if len(origins) == 1 else None,
                      metadata.get("tool_argument_fingerprint"), *(_metric(row, item) for item in metrics),
                      ", ".join(f"{span} ({size} B)" for span, size in uses) or None))
    counts = [(name, len(records), sum(row["data"].get("status") in {"denied", "failed", "cancelled"} for row in records),
               _sum(row["data"].get("duration_ms") for row in records),
               sum(_metric(row, "duplicate_read") is True for row in records)
               if any(_metric(row, "duplicate_read") is not None for row in records) else None)
              for name, records in sorted(grouped.items(), key=lambda entry: str(entry[0]))]
    return "\n\n".join((
        "工具结果返回字节和实际后续请求字节使用不同边界。未发现可匹配的注入证据时显示 N/A。"
        "重复调用和读取仅供定位，文件版本变化后可以有必要再次操作。",
        _table(("工具", "次数", "失败、拒绝与取消", "累计 ms", "精确重复读取"), counts),
        _table(("工具", "终态", "ms", *IDENTITY, "Tool Call ID", "来源模型 Span", "参数指纹",
                *metrics, "观测到的注入 Span 与字节"), calls),
    ))


def _task_section(rows, attempts, roots, timeline):
    """对实际任务及阶段计算开销、时间和质量分母。"""
    by_attempt = defaultdict(list)
    for row in rows:
        if key := extra(row).get("attempt_id"):
            by_attempt[key].append(row)
    keys = ("frontend_step_edit_count", "frontend_step_no_change_edit_count", "frontend_step_revert_count",
            "frontend_step_repeated_edit_count")
    calls = []
    for row in rows:
        name = row["data"].get("run_name")
        if name not in {"task_attempt", "frontend_step_transition", "frontend_file_mutation", "repair_planning"}:
            continue
        metadata = extra(row)
        costs = task_cost(by_attempt[metadata.get("attempt_id")]) if name == "task_attempt" else (None,) * 5
        calls.append((*_identity(row), name, row["data"].get("status"), row["data"].get("duration_ms"),
                      _metric(row, "dependency_ready_offset_ms"), _metric(row, "dependency_wait_ms"),
                      _metric(row, "ready_wait_ms"), *costs,
                      metadata.get("repair_close_reason") or metadata.get("failure_category"),
                      *(_metric(row, key) for key in keys)))
    coverage = []
    for row in roots:
        planned = _metric(row, "planned_tasks")
        passed, failed = _metric(row, "acceptance_passed"), _metric(row, "acceptance_failed")
        coverage.append((row["data"].get("run_name"), row["data"].get("status"), row["data"].get("duration_ms"),
                         planned, _ratio(_metric(row, "first_completed_tasks"), planned),
                         _ratio(_metric(row, "completed_tasks"), planned), _ratio(passed, planned),
                         _ratio(_sum((passed, failed)), planned)))
    return "\n\n".join((
        f"任务尝试累计 {_cell(_sum(row['data'].get('duration_ms') for row in attempts))} ms。"
        f"任务活跃区间并集 {_cell(active_time(attempts))} ms。"
        f"DAG 关键路径 {_cell(critical_path(attempts, roots))} ms（仅执行耗时，完整单次 DAG）。"
        "依赖就绪偏移从本次调度调用的单调时钟起点计，Ready 等待截至任务实际开始。",
        _table(("阶段", "终态", "ms", "原 DAG 任务数", "首轮完成率", "最终完成率", "验收通过率", "验收覆盖率"),
               coverage),
        _table((*IDENTITY, "记录", "终态", "ms", "依赖就绪偏移 ms", "依赖等待 ms", "Ready 等待 ms", "模型轮次", "工具数",
                "Token", "Retry Token", "Repair Token", "修复或失败分类", *keys), calls),
        _table(("Task", "Attempt", "Step", "步骤耗时 ms", "模型轮次", "工具数",
                "Token", "Retry Token", "Repair Token"), step_costs(rows, timeline)),
    ))


def render_summary(rows, problems, filters):
    """先校验输入完整性，再按可追溯运行身份输出六份报告。"""
    documents = {name: [f"# {name}"] for name in REPORTS}
    missing = integrity(rows)
    available = {(row["data"]["trace_id"], extra(row).get("attempt_id")) for row in rows
                 if filters.get("model") and model(row).get("name") == filters["model"] and extra(row).get("attempt_id")}
    groups, timelines = defaultdict(list), defaultdict(list)
    for row in rows:
        key = group_key(row)
        if row["data"].get("run_name") == "frontend_step_transition":
            timelines[key].append(row)
        if _matches(row, filters, available):
            groups[key].append(row)
    documents[REPORTS[0]] += [
        f"全量检查 {len(rows)} 条 Span。坏行、重复或读取问题 {len(problems)} 个。"
        f"缺终态 {missing[0]}，缺父链 {missing[1]}，根或计数异常 {missing[2]}。"
        "进程队列丢弃和写入失败在实验文件中不可得，需有对应进程的 diagnostics 才能独立核对。",
        *problems, f"筛选后 {len(groups)} 组样本。",
    ]
    for key, group in sorted(groups.items(), key=lambda entry: tuple(map(str, entry[0]))):
        models = [row for row in group if row["data"]["span_kind"] == "model"]
        tools = [row for row in group if row["data"]["span_kind"] == "tool"]
        prompts = [row for row in group if row["data"].get("run_name") in {"initial_prompt", "system_prompt", "core_document_injection"}]
        roots = [row for row in group if row["data"]["span_kind"] == "workflow" and not row["data"].get("parent_span_id")]
        attempts = [row for row in group if row["data"]["run_name"] == "task_attempt"]
        coverage = sum(model(row).get("usage_status") == "complete" for row in models)
        measured = [total for row in models if (total := _token(row, "total_tokens")) is not None]
        header = "## " + " / ".join(map(_cell, key))
        summary = (
            f"模型 {len(models)} 次，用量完整 {coverage} 次，已知 Total Token 小计 "
            f"{_cell(sum(measured) if measured else None)}。工具 {len(tools)} 次，"
            f"任务尝试 {len(attempts)} 次，阶段墙钟 {_cell(active_time(roots))} ms，"
            f"任务区间并集 {_cell(active_time(attempts))} ms，DAG 关键路径 "
            f"{_cell(critical_path(attempts, roots))} ms。"
        )
        dimensions = _table(("维度", "观测", "P50", "P95", "最大值"), [
            (label, *percentiles(values)) for label, values in (
                ("模型响应 Raw TTFT ms", [model_metrics(row)["Raw TTFT"] for row in models]),
                ("上下文请求字节", [model(row).get("request_message_bytes") for row in models]),
                ("缓存读取率", [cache_rate(row) for row in models]),
                ("工具耗时 ms", [row["data"].get("duration_ms") for row in tools]),
                ("任务耗时 ms", [row["data"].get("duration_ms") for row in attempts]),
            )
        ])
        sections = (summary + "\n\n" + dimensions, _model_sections(models), _context_section(models, prompts),
                    _cache_section(models), _tool_section(tools, rows), _task_section(group, attempts, roots, timelines[key]))
        for name, section in zip(REPORTS, sections):
            documents[name].extend((header, section))
    return {name: "\n\n".join(parts) + "\n" for name, parts in documents.items()}


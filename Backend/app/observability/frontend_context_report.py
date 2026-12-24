"""在原 context-analysis 报告内解释前端最终输入，不另建日志或估算用量。"""

from collections import defaultdict

from app.observability.performance_metrics import extra, model, percentiles


def frontend_context_section(models, table):
    """按真实活动页与步骤呈现来源加权占比、覆盖率及估算误差。"""
    samples = [(row, model(row).get("frontend_context")) for row in models]
    observed = [(row, context) for row, context in samples if context]
    totals = defaultdict(list)
    sources = defaultdict(list)
    steps = defaultdict(list)
    errors = []
    counts = []
    first = {}
    fixed_sources, blocking, removals = [], [], []
    for row, context in observed:
        fields = model(row)
        metadata = extra(row)
        identity = (metadata.get("frontend_active_task_id"), metadata.get("frontend_active_step_id"))
        estimate = context.get("estimated_total_input_tokens")
        actual = fields.get("input_tokens") if fields.get("usage_source") == "provider" else None
        steps[identity].append((row, actual))
        key = (row["data"]["trace_id"], metadata.get("attempt_id"), identity[0])
        previous = first.get(key)
        if previous is None or (row["data"].get("start_offset_ms") or 0) < (previous[0]["data"].get("start_offset_ms") or 0):
            first[key] = (row, context)
        for category, value in context.get("categories", {}).items():
            if value.get("estimated_tokens") is not None:
                totals[category].append(value["estimated_tokens"])
        for source, value in (context.get("sources") or {}).items():
            if value.get("estimated_tokens") is not None:
                sources[(value["parent"], source)].append(value["estimated_tokens"])
        if actual is not None and estimate is not None:
            errors.append((row["data"]["span_id"], actual, estimate, estimate - actual,
                           (estimate - actual) / actual if actual else None))
        projection = context.get("projection") or {}
        span = row["data"]["span_id"]
        for source, value in (context.get("system_sources") or {}).items():
            fixed_sources.append((span, "system", source, value.get("bytes"), value.get("estimated_tokens")))
        for value in context.get("tool_sources") or []:
            fixed_sources.append((span, "tool", value["name"], value.get("bytes"), value.get("estimated_tokens")))
        for reason, count in (projection.get("blocked_reason_counts") or {}).items():
            blocking.append((span, reason, count, (projection.get("blocked_estimated_tokens") or {}).get(reason)))
        removals.append((span, projection.get("candidates"), projection.get("removed_kind_counts"),
                         projection.get("expected_missing_count"), projection.get("expected_missing_resolved_count"),
                         projection.get("isolated_failure_count"), projection.get("elapsed_ms")))
        before, after = (projection.get(key) for key in ("before_estimated_tokens", "after_estimated_tokens"))
        counts.append((*identity, row["data"]["span_id"], projection.get("profile"), before, after,
                       before - after if before is not None and after is not None else None,
                       projection.get("removed_groups"), projection.get("conservative_fallback_count"),
                       projection.get("restore_reads"), projection.get("reused_reads")))
    denominator = sum(sum(values) for values in totals.values())
    shares = [(name, len(values), sum(values), sum(values) / denominator if denominator else None)
              for name, values in sorted(totals.items())]
    distributions = []
    for identity, entries in sorted(steps.items(), key=lambda pair: str(pair[0])):
        entries.sort(key=lambda entry: entry[0]["data"].get("start_offset_ms") or 0)
        values = [value for _, value in entries if value is not None]
        distributions.append((*identity, entries[0][1], entries[-1][1],
                              sum(values) / len(values) if values else None, *percentiles(values)))
    # 按实际最终请求统计，回退时耗时未知，不能以零代替。
    timing = percentiles(row[-1] for row in removals)
    overhead = [(extra(row).get("frontend_active_task_id"), row["data"]["span_id"],
                 *(context.get("categories", {}).get(key, {}).get("estimated_tokens") for key in (
                     "system_instructions", "core_documents", "task_contract", "platform_state", "tool_schema")))
                for row, context in first.values()]
    largest = sorted(observed, key=lambda pair: model(pair[0]).get("input_tokens") or 0, reverse=True)[:10]
    return "\n\n".join((
        "### 前端最终 Agent 输入归因",
        f"有分项统计 {len(observed)}/{len(models)} 次模型调用。旧日志或摘要/其他 Agent 缺字段时为 N/A。"
        "分类为本地计数器对 JSON 片段的估算；SDK 附加、协议包装及未识别框架来源保持未知，"
        "不能将分类占比当作供应商精确 Token。分类独立计数与整请求计数的差额保留在原记录。",
        table(("分类", "样本", "累计估算 Token", "按分类合计加权占比"), shares),
        "二级来源只解释父项，不加入一级合计；未获得可靠来源的内容不强行拆分。",
        table(("父分类", "二级来源", "样本", "累计估算 Token"), [
            (*identity, len(values), sum(values)) for identity, values in sorted(sources.items())]),
        "工具与 System 来源按实际构造点归因，未知块保留为 unknown。各来源独立估算，不能累加为供应商精确用量。",
        table(("Span", "类型", "来源或工具", "字节", "估算 Token"), fixed_sources),
        "阻断主原因按候选组互斥统计；被阻断 Token 不是可保证节省量。未识别源码语义及 Provider 协议保持原交换。",
        table(("Span", "保留原因", "候选组", "被阻断估算 Token"), blocking),
        table(("历史投影样本", "P50 毫秒", "P95 毫秒", "最大毫秒"), [timing]),
        table(("Span", "全部候选组", "实际移除分类", "累计预期缺失读取", "累计已验证创建", "本轮隔离失败数", "本地投影毫秒"), removals),
        table(("活动页", "步骤", "首次实际输入", "末次实际输入", "平均实际输入", "样本", "P50", "P95", "最大"), distributions),
        table(("活动页", "首次 Span", "系统估算", "规范估算", "契约估算", "状态估算", "工具 Schema 估算"), overhead),
        table(("Span", "实际输入", "整请求估算", "差额", "相对误差"), errors),
        "重读和复用为运行内累计计数，不能跨轮简单相加；跨 Build 比较须沿用原 manifest 与质量门禁。",
        table(("活动页", "步骤", "Span", "投影", "裁剪前估算", "裁剪后估算", "差额", "裁剪组", "回退组", "累计真实重读", "累计复用"), counts),
        table(("大输入 Span", "活动页", "步骤", "Callback Run", "实际输入"), [
            (row["data"]["span_id"], extra(row).get("frontend_active_task_id"),
             extra(row).get("frontend_active_step_id"), extra(row).get("callback_run_id"), model(row).get("input_tokens"))
            for row, _ in largest]),
    ))

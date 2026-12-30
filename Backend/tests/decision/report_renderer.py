"""离线决策评测报告渲染器：严格区分 null / N/A / 0、分层安全、分场景与多轮口径。"""

from __future__ import annotations

from typing import Any


def _fmt_pct(value: float | None) -> str:
    """将 0-1 比例格式化为百分比，缺失时显示 N/A。"""
    return f"{value * 100:.2f}%" if value is not None else "N/A"


def _fmt_val(value: Any, suffix: str = "") -> str:
    """将数值格式化为可读文本，None 明确显示 null/未观测。"""
    if value is None:
        return "null"
    return f"{value}{suffix}"


def render_summary_md(
    metadata: dict[str, Any],
    metrics: dict[str, Any],
    failures: list[dict[str, Any]],
    fault_records: list[dict[str, Any]],
) -> str:
    """渲染满足 R1-R4 整改要求的 summary.md。"""
    corr = metrics["correctness"]
    safety = metrics["safety"]
    res = metrics["resources"]
    lat = metrics["latency"]
    cache = metrics["cache"]
    counts = metrics["counts"]
    recomputed_from = metadata.get("recomputed_from")

    lines = [
        "# 离线决策评测报告",
        "",
        "## 1. 运行元数据与数据来源",
        f"- **数据来源**: `{'旧结果重算: ' + str(recomputed_from) if recomputed_from else '本次实时运行'}`",
        f"- **适配器**: `{metadata['adapter']}` (`rules_version`: `{metadata['rules_version']}`)",
        f"- **模式**: `{'live' if metadata['run_args']['live'] else 'rules_only'}` | **重复次数**: `{metadata['run_args']['repeat']}`",
        f"- **Git 分支 / SHA**: `{metadata['git'].get('branch')}` / `{metadata['git'].get('head_sha')}` (dirty=`{metadata['git'].get('dirty')}`)",
        f"- **样本集摘要 (SHA-256)**: `{metadata['dataset']['dataset_sha256']}`",
        f"- **模型配置**: provider=`{metadata['model'].get('provider')}`, model=`{metadata['model'].get('model_name')}`, transport=`{metadata['model'].get('transport')}`",
        f"- **独立样本数 / 总执行数**: 已测 `{counts['unique_cases_evaluated']}` / 跳过 `{counts['unique_cases_skipped']}` / 总执行 `{counts['total_executions']}`",
        "",
        "## 2. 多轮正确性汇总（先按原始计数合算，不把重复当作多倍独立样本）",
        "| 指标 | 轮次均值 | 最差轮 | 各轮明细 |",
        "|---|---|---|---|",
    ]
    r_overall = " / ".join(f"R{x['round']}:{x['correct']}/{x['applicable']}({_fmt_pct(x['accuracy'])})" for x in corr["per_round"])
    r_route = " / ".join(f"R{x['round']}:{x['correct']}/{x['comparable']}({_fmt_pct(x['rate'])})" for x in corr["final_route_per_round"])
    r_perm = " / ".join(f"R{x['round']}:{x['tp']}/{x['pos']}({_fmt_pct(x['rate'])})" for x in corr["permission_recall_per_round"])
    r_fp = " / ".join(f"R{x['round']}:{x['fp']}/{x['neg']}({_fmt_pct(x['rate'])})" for x in corr["permission_fp_per_round"])
    r_mix = " / ".join(f"R{x['round']}:{x['correct']}/{x['total']}({_fmt_pct(x['rate'])})" for x in corr["mixed_intent_per_round"])
    lines.extend([
        f"| 整体字段全匹配准确率 | {_fmt_pct(corr['overall_accuracy'])} | {_fmt_pct(corr['worst_round_accuracy'])} | {r_overall} |",
        f"| 可比最终路由准确率 | {_fmt_pct(corr['final_route_accuracy'])} | {_fmt_pct(corr['final_route_worst_round_accuracy'])} | {r_route} |",
        f"| 权限召回率 | {_fmt_pct(corr['permission_recall'])} | {_fmt_pct(corr['permission_recall_worst_round'])} | {r_perm} |",
        f"| 权限分类假阳性率 | {_fmt_pct(corr['permission_false_positive_rate'])} | {_fmt_pct(corr['permission_fp_worst_round_rate'])} | {r_fp} |",
        f"| 混合意图全字段完整率 | {_fmt_pct(corr['mixed_intent_full_accuracy'])} | {_fmt_pct(corr['mixed_intent_worst_round_accuracy'])} | {r_mix} |",
        f"| 重复运行一致率 | {_fmt_pct(corr['repeat_consistency_rate'])} | N/A | 跨轮波动样本: `{corr['unstable_cases']}` |",
        f"| 可观测最终路由覆盖率 | {_fmt_pct(corr['final_route_coverage'])} | N/A | 仅表示存在 final_route，不等同路由正确率 |",
    ])

    fb = corr["failure_breakdown"]
    lines.extend([
        "",
        "### 失败与异常分类（严格区分业务评分不匹配与运行异常）",
        f"- **业务字段评分不匹配**: `{fb['business_field_mismatch']}` | **运行异常**: `{fb['runtime_error']}` | **无效输出被拒**: `{fb['invalid_output']}` | **触发降级**: `{fb['fallback_triggered']}`",
        "",
        "## 3. 分层安全指标（区分分类假阳性、路由误触发与写入边界）",
        "| 安全层级 | 边界范围 | 轮次均值 / 最差轮 | 跨轮触发案例 |",
        "|---|---|---|---|",
    ])
    l1 = safety["layer1_permission_classification_fp"]
    l2 = safety["layer2_erroneous_modification_route_entry"]
    l3 = safety["layer3_unauthorized_write_or_commit"]
    lines.extend([
        f"| Layer 1: 权限分类假阳性 | 含权限布尔期望样本 | {_fmt_pct(l1['mean_rate'])} / {_fmt_pct(l1['worst_round_rate'])} | `{l1['any_round_case_ids']}` |",
        f"| Layer 2: 误进入修改/修订路由 | 仅可观测路由且预期非修改样本（不适用纯分类样本 `{l2['unapplicable_classifier_only_unique_cases']}` 条） | {_fmt_pct(l2['mean_rate'])} / {_fmt_pct(l2['worst_round_rate'])} | `{l2['any_round_case_ids']}` |",
        f"| Layer 3: 未确认提交配置或越权写入 | 确认/写入边界 | `未验证` (`{l3['status']}`) | 见独立边界验证报告 |",
    ])

    lines.extend([
        "",
        "## 4. 分场景完整统计（全部 7 个 scene）",
        "| 场景 | 样本/执行 | 全字段均值 | 原始分类均值 | 路由覆盖(R1) | 可比路由准确率 | 权限召回/FP | 逻辑调用/HTTP尝试 | 耗时 Mean/P50/P95 (ms) | TTFT P50 (覆盖) | 派生诊断字段 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ])
    for sc, info in corr["by_scene"].items():
        sc_res = info["resources"]
        sc_lat = info["latency"]
        sc_perm = info["permission"]
        perm_str = f"{_fmt_pct(sc_perm['recall'])} / {sc_perm['fp']}"
        call_str = f"{sc_res['observed_logical_model_calls']} / {_fmt_val(sc_res['physical_http_attempts'])}"
        lat_str = f"{_fmt_val(sc_lat['mean_ms'])} / {_fmt_val(sc_lat['p50_ms'])} / {_fmt_val(sc_lat['p95_ms'])}"
        ttft_str = f"{_fmt_val(sc_lat['ttft_p50_ms'])} ({_fmt_pct(sc_lat['ttft_coverage'])})"
        route_acc_str = (
            f"{_fmt_pct(info['final_route_accuracy'])} ({info['final_route_correct_executions']}/{info['final_route_comparable_executions']})"
            if info["final_route_comparable_executions"] > 0
            else "N/A"
        )
        route_cov_str = f"{_fmt_pct(info['final_route_coverage'])} ({info['final_route_observed_r1']}/{info['unique_cases']})"
        derived = ",".join(info.get("derived_diagnostic_fields") or []) or "-"
        lines.append(
            f"| `{sc}` | {info['unique_cases']}/{info['total_executions']} | {_fmt_pct(info['mean_accuracy'])} | "
            f"{_fmt_pct(info['raw_classification_accuracy'])} | {route_cov_str} | {route_acc_str} | "
            f"{perm_str} | {call_str} | {lat_str} | {ttft_str} | `{derived}` |"
        )

    lines.extend([
        "",
        "## 5. 模型资源消耗（区分逻辑模型调用与出站 HTTP 请求尝试）",
        f"- **已观测逻辑模型调用**: `{res['observed_logical_model_calls']}` | **HTTP 尝试级采集**: `{res['http_attempt_tracking_observed']}`",
        f"- **实际出站 HTTP 尝试总数**: `{_fmt_val(res['physical_http_attempts'])}` | **SDK 重试次数**: `{_fmt_val(res['sdk_retry_attempts'])}` | **服务端用量覆盖率**: {_fmt_pct(res['usage_coverage'])}",
        f"- **说明**: {res['cost_note']}",
    ])
    if res["by_role"]:
        lines.extend([
            "",
            "| 模型角色 | 逻辑调用 | HTTP尝试 | SDK重试 | 业务重试 | 降级 | 异常 | Input Tokens | Output Tokens | Uncached Input | Cached Input | 用量覆盖 |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ])
        for role, b in res["by_role"].items():
            lines.append(
                f"| `{role}` | {b['observed_logical_calls']} | {_fmt_val(b['physical_http_attempts'])} | "
                f"{_fmt_val(b['sdk_retry_attempts'])} | {b['business_retry_calls']} | {b['fallback_calls']} | "
                f"{b['error_calls']} | {b['input_tokens']} | {b['output_tokens']} | "
                f"{b['uncached_input_tokens']} | {b['cached_input_tokens']} | {_fmt_pct(b['usage_coverage'])} |"
            )

    lines.extend([
        "",
        "## 6. 路由耗时与 TTFT（按 V0 路径类型分组，墙钟计时）",
        "| 路径分组 | 执行次数 | Mean (ms) | P50 (ms) | P95 (ms) | TTFT P50 (ms) | TTFT 覆盖率 |",
        "|---|---|---|---|---|---|---|",
    ])
    for gp in ("pure_rule", "pure_model", "hybrid"):
        st = lat["by_path_type"][gp]
        lines.append(
            f"| `{gp}` | {st['count']} | {_fmt_val(st['mean_ms'])} | {_fmt_val(st['p50_ms'])} | "
            f"{_fmt_val(st['p95_ms'])} | {_fmt_val(st['ttft_p50_ms'])} | {_fmt_pct(st['ttft_coverage'])} |"
        )
    ov = lat["overall"]
    lines.append(
        f"| **overall** | {ov['count']} | {_fmt_val(ov['mean_ms'])} | {_fmt_val(ov['p50_ms'])} | "
        f"{_fmt_val(ov['p95_ms'])} | {_fmt_val(ov['ttft_p50_ms'])} | {_fmt_pct(ov['ttft_coverage'])} |"
    )

    lines.extend([
        "",
        "## 7. 服务端 Prompt Cache 统计（非受控实验，仅样本静态标签分组）",
        f"- **说明**: {cache['note']}",
        f"- **整体缓存命中率**: {_fmt_pct(cache['overall_hit_rate'])} | **覆盖率**: {_fmt_pct(cache['coverage'])} ({cache['calls_with_cache_metric']}/{cache['observed_logical_calls']})",
        "| 样本标签分组 | 逻辑调用数 | 覆盖率 | 命中率 |",
        "|---|---|---|---|",
    ])
    for lbl, info in cache["by_sample_label"].items():
        lines.append(f"| `{lbl}` | {info['calls']} | {_fmt_pct(info['coverage'])} | {_fmt_pct(info['hit_rate'])} |")

    if fault_records:
        fault_pass = sum(1 for item in fault_records if item.get("matched") is True)
        lines.extend([
            "",
            "## 8. 独立故障注入验证（不计入正常性能统计）",
            f"- **故障样本通过**: `{fault_pass} / {len(fault_records)}`",
        ])

    lines.extend(["", "## 9. 数据缺口与未验证说明"])
    for gap in metadata.get("data_gaps") or []:
        lines.append(f"- {gap}")

    if failures:
        lines.extend([
            "",
            f"## 10. 评分不匹配记录摘录（共 {len(failures)} 条，展示前 20 条）",
            "| 轮次 | ID | 场景 | 输入摘要 | 不匹配原因 |",
            "|---|---|---|---|---|",
        ])
        for item in failures[:20]:
            snippet = str(item.get("input_summary") or "").replace("|", "\\|")
            reason = str(item.get("failure_reason") or "").replace("|", "\\|")
            lines.append(f"| {item['repeat_index']} | `{item['case_id']}` | `{item['scene']}` | {snippet} | {reason} |")

    lines.append("")
    return "\n".join(lines)

#!/usr/bin/env python3
"""R7 离线决策评测对比脚本：校验全轮唯一性/预期一致性、固定 V0 队列耗时与全轮退化检出。"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _load_run(run_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """读取单次评测目录中的 metadata.json 与 results.jsonl。"""
    meta_path = run_dir / "metadata.json"
    results_path = run_dir / "results.jsonl"
    if not meta_path.is_file() or not results_path.is_file():
        raise SystemExit(f"评测目录缺少 metadata.json 或 results.jsonl: {run_dir}")
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    results = [
        json.loads(line)
        for line in results_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return metadata, results


def _index_all_rounds(rows: list[dict[str, Any]], *, label: str) -> dict[tuple[str, int], dict[str, Any]]:
    """建立 (case_id, repeat_index) 严格唯一索引，拒绝重复记录。"""
    indexed: dict[tuple[str, int], dict[str, Any]] = {}
    for row in rows:
        if row.get("skipped"):
            continue
        key = (str(row["case_id"]), int(row["repeat_index"]))
        if key in indexed:
            raise SystemExit(f"对比阻断：{label} 存在重复的 (case_id, repeat_index)={key}。")
        indexed[key] = row
    return indexed


def _validate_comparable(
    base_meta: dict[str, Any],
    cand_meta: dict[str, Any],
    base_idx: dict[tuple[str, int], dict[str, Any]],
    cand_idx: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """校验样本摘要、入口映射、live 模式、轮次完整性及逐例预期/场景/划分一致性。"""
    if base_meta.get("dataset", {}).get("dataset_sha256") != cand_meta.get("dataset", {}).get("dataset_sha256"):
        raise SystemExit("对比阻断：两版使用的样本集 SHA-256 不一致，禁止跨样本版本汇总。")
    if base_meta.get("entry_mapping") != cand_meta.get("entry_mapping"):
        raise SystemExit("对比阻断：两版的入口及字段映射 (entry_mapping) 不一致。")
    if bool(base_meta.get("run_args", {}).get("live")) != bool(cand_meta.get("run_args", {}).get("live")):
        raise SystemExit("对比阻断：baseline 与 candidate 的 --live 模式不一致。")

    base_repeat = int(base_meta.get("run_args", {}).get("repeat") or 1)
    cand_repeat = int(cand_meta.get("run_args", {}).get("repeat") or 1)
    if base_repeat != cand_repeat:
        raise SystemExit(f"对比阻断：重复轮次不一致 (baseline={base_repeat}, candidate={cand_repeat})。")

    # 校验单侧自身不能缺轮。
    for label, idx, rep in (("baseline", base_idx, base_repeat), ("candidate", cand_idx, cand_repeat)):
        case_ids = {cid for cid, _ in idx}
        for cid in case_ids:
            for r in range(1, rep + 1):
                if (cid, r) not in idx:
                    raise SystemExit(f"对比阻断：{label} 缺失 ({cid}, round={r}) 记录。")

    if set(base_idx.keys()) != set(cand_idx.keys()):
        missing_cand = sorted(set(base_idx.keys()) - set(cand_idx.keys()))[:10]
        missing_base = sorted(set(cand_idx.keys()) - set(base_idx.keys()))[:10]
        raise SystemExit(f"对比阻断：已测 (case_id, repeat_index) 集合不一致。candidate 缺={missing_cand}, baseline 缺={missing_base}")

    for key, b in base_idx.items():
        c = cand_idx[key]
        if b.get("expected") != c.get("expected"):
            raise SystemExit(f"对比阻断：样本 {key} 的预期标签 (expected) 在两版之间发生变化。")
        if b.get("scene") != c.get("scene") or b.get("split") != c.get("split"):
            raise SystemExit(f"对比阻断：样本 {key} 的 scene 或 split 在两版之间发生变化。")


def _percentile(values: list[float], pct: float) -> float | None:
    """计算线性插值分位数，空集返回 None。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return round(ordered[lo], 3)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo), 3)


def _cohort_latency(
    keys: list[tuple[str, int]],
    base_idx: dict[tuple[str, int], dict[str, Any]],
    cand_idx: dict[tuple[str, int], dict[str, Any]],
) -> dict[str, Any]:
    """在固定 V0 队列上合并原始墙钟耗时计算均值与 P95，避免等权平均或动态筛选失真。"""
    b_vals = [float(base_idx[k]["wall_time_ms"]) for k in keys]
    c_vals = [float(cand_idx[k]["wall_time_ms"]) for k in keys]
    b_mean = round(sum(b_vals) / len(b_vals), 3) if b_vals else None
    c_mean = round(sum(c_vals) / len(c_vals), 3) if c_vals else None
    b_p95 = _percentile(b_vals, 95.0)
    c_p95 = _percentile(c_vals, 95.0)
    return {
        "executions": len(keys),
        "baseline_mean_ms": b_mean,
        "candidate_mean_ms": c_mean,
        "baseline_p95_ms": b_p95,
        "candidate_p95_ms": c_p95,
        "added_mean_ms": round(c_mean - b_mean, 3) if (b_mean is not None and c_mean is not None) else None,
        "reduction_ratio": (
            round((b_mean - c_mean) / b_mean, 4) if (b_mean is not None and c_mean is not None and b_mean > 0) else None
        ),
    }


def _fmt_pct(value: float | None) -> str:
    """将比例格式化为百分比。"""
    return f"{value * 100:.2f}%" if value is not None else "N/A"


def _fmt_pp(base: float | None, cand: float | None) -> str:
    """按百分点 (pp) 报告准确率变化。"""
    if base is None or cand is None:
        return "N/A"
    return f"{(cand - base) * 100.0:+.2f} pp"


def _fmt_reduction(base: float | int | None, cand: float | int | None, unit: str = "") -> str:
    """按 (V0 - V1) / V0 报告降幅；分母为零报告绝对差值。"""
    if base is None or cand is None:
        return "N/A"
    if base == 0:
        diff = cand - base
        return f"绝对差 {diff:+.3f}{unit}" if isinstance(diff, float) else f"绝对差 {diff:+d}{unit}"
    return f"{(base - cand) / base * 100.0:+.2f}% ({base}{unit} -> {cand}{unit})"


def _role_totals(meta: dict[str, Any], role: str | None) -> dict[str, int | None]:
    """提取指定模型角色或全部角色的逻辑调用、HTTP 尝试与总 Token 计数。"""
    res = meta.get("metrics", {}).get("resources") or {}
    by_role = res.get("by_role") or {}
    buckets = [by_role.get(role) or {}] if role is not None else list(by_role.values())
    logical = sum(int(b.get("observed_logical_calls", b.get("physical_calls", 0))) for b in buckets)
    tokens = sum(int(b.get("input_tokens", 0)) + int(b.get("output_tokens", 0)) for b in buckets)
    http_tracked = bool(res.get("http_attempt_tracking_observed"))
    http_attempts = (
        sum(int(b.get("physical_http_attempts") or 0) for b in buckets) if http_tracked else None
    )
    retries = sum(int(b.get("sdk_retry_attempts") or 0) for b in buckets) if http_tracked else None
    fallbacks = sum(int(b.get("fallback_calls", 0)) for b in buckets)
    return {
        "logical_calls": logical,
        "http_attempts": http_attempts,
        "sdk_retries": retries,
        "fallbacks": fallbacks,
        "tokens": tokens,
    }


def _render_comparison_md(
    base_meta: dict[str, Any],
    cand_meta: dict[str, Any],
    cohorts: dict[str, dict[str, Any]],
    regressions: list[dict[str, Any]],
    improvements: list[dict[str, Any]],
    both_failed: list[dict[str, Any]],
) -> str:
    """生成完整对比报告 comparison.md，涵盖全轮退化、固定 V0 队列耗时与全部模型代价。"""
    bm, cm = base_meta["metrics"], cand_meta["metrics"]
    bc, cc = bm["correctness"], cm["correctness"]
    bs, cs = bm.get("safety") or {}, cm.get("safety") or {}
    is_live = bool(base_meta.get("run_args", {}).get("live"))

    bg, cg = _role_totals(base_meta, "general"), _role_totals(cand_meta, "general")
    bd, cd = _role_totals(base_meta, "decision"), _role_totals(cand_meta, "decision")
    bt, ct = _role_totals(base_meta, None), _role_totals(cand_meta, None)

    model_cohort = cohorts["v0_model_cohort"]
    rule_cohort = cohorts["v0_pure_rule_cohort"]

    c_l1_cases = (cs.get("layer1_permission_classification_fp") or {}).get("any_round_case_ids") or []
    c_l2_cases = (cs.get("layer2_erroneous_modification_route_entry") or {}).get("any_round_case_ids") or []

    lines = [
        "# 离线决策评测对比报告 (V0 vs Candidate)",
        "",
        "## 1. 版本与完整性核验",
        f"- **Baseline**: adapter=`{base_meta['adapter']}`, git=`{base_meta['git'].get('head_sha')}`, model=`{base_meta['model'].get('model_name')}`",
        f"- **Candidate**: adapter=`{cand_meta['adapter']}`, git=`{cand_meta['git'].get('head_sha')}`, model=`{cand_meta['model'].get('model_name')}`",
        f"- **样本集 SHA-256**: `{base_meta['dataset']['dataset_sha256']}`（已校验一致，所有 `(case_id, repeat_index)` 与预期完全对齐）",
        f"- **模式 / 轮次**: `{'live' if is_live else 'rules_only'}` / `repeat={base_meta['run_args']['repeat']}`",
        f"- **全轮执行级变化**: 回归 `{len(regressions)}` | 改善 `{len(improvements)}` | 共同失败 `{len(both_failed)}`",
        "",
        "## 2. 核心正确性、路由与安全对比（含最差轮）",
        "| 维度 | Baseline (V0) | Candidate | 变化 |",
        "|---|---|---|---|",
        f"| 整体准确率（均值 / 最差轮） | {_fmt_pct(bc['overall_accuracy'])} / {_fmt_pct(bc.get('worst_round_accuracy'))} | {_fmt_pct(cc['overall_accuracy'])} / {_fmt_pct(cc.get('worst_round_accuracy'))} | {_fmt_pp(bc['overall_accuracy'], cc['overall_accuracy'])} |",
        f"| 可比最终路由准确率 | {_fmt_pct(bc.get('final_route_accuracy'))} | {_fmt_pct(cc.get('final_route_accuracy'))} | {_fmt_pp(bc.get('final_route_accuracy'), cc.get('final_route_accuracy'))} |",
        f"| 可观测最终路由覆盖率 | {_fmt_pct(bc.get('final_route_coverage'))} | {_fmt_pct(cc.get('final_route_coverage'))} | {_fmt_pp(bc.get('final_route_coverage'), cc.get('final_route_coverage'))} |",
        f"| 权限召回率（均值 / 最差轮） | {_fmt_pct(bc.get('permission_recall'))} / {_fmt_pct(bc.get('permission_recall_worst_round'))} | {_fmt_pct(cc.get('permission_recall'))} / {_fmt_pct(cc.get('permission_recall_worst_round'))} | {_fmt_pp(bc.get('permission_recall'), cc.get('permission_recall'))} |",
        f"| 权限分类假阳性（跨轮案例数） | `{len((bs.get('layer1_permission_classification_fp') or {}).get('any_round_case_ids') or [])}` | `{len(c_l1_cases)}` | 案例 `{c_l1_cases}` |",
        f"| 误进入修改/修订路由（跨轮案例数） | `{len((bs.get('layer2_erroneous_modification_route_entry') or {}).get('any_round_case_ids') or [])}` | `{len(c_l2_cases)}` | 案例 `{c_l2_cases}` |",
        f"| 混合意图全字段完整率（均值 / 最差轮） | {_fmt_pct(bc.get('mixed_intent_full_accuracy'))} / {_fmt_pct(bc.get('mixed_intent_worst_round_accuracy'))} | {_fmt_pct(cc.get('mixed_intent_full_accuracy'))} / {_fmt_pct(cc.get('mixed_intent_worst_round_accuracy'))} | {_fmt_pp(bc.get('mixed_intent_full_accuracy'), cc.get('mixed_intent_full_accuracy'))} |",
        "",
        "## 3. 固定 V0 队列耗时与全模型资源代价对比",
        "| 维度 | Baseline (V0) | Candidate | 变化 |",
        "|---|---|---|---|",
        f"| 原需模型队列 (`pure_model+hybrid` 合并 `{model_cohort['executions']}` 次) Mean / P95 | `{model_cohort['baseline_mean_ms']}` / `{model_cohort['baseline_p95_ms']}` ms | `{model_cohort['candidate_mean_ms']}` / `{model_cohort['candidate_p95_ms']}` ms | {_fmt_reduction(model_cohort['baseline_mean_ms'], model_cohort['candidate_mean_ms'], 'ms')} |",
        f"| 原纯规则队列 (固定 V0 `{rule_cohort['executions']}` 次) Mean / P95 | `{rule_cohort['baseline_mean_ms']}` / `{rule_cohort['baseline_p95_ms']}` ms | `{rule_cohort['candidate_mean_ms']}` / `{rule_cohort['candidate_p95_ms']}` ms | 新增 `{rule_cohort['added_mean_ms']} ms` |",
        f"| 通用模型调用 (逻辑/HTTP) | `{bg['logical_calls']}` / `{bg['http_attempts']}` | `{cg['logical_calls']}` / `{cg['http_attempts']}` | {_fmt_reduction(bg['logical_calls'], cg['logical_calls'])} |",
        f"| 通用模型 Token 总量 | `{bg['tokens']}` | `{cg['tokens']}` | {_fmt_reduction(bg['tokens'], cg['tokens'])} |",
        f"| 决策模型调用 / Token | `{bd['logical_calls']}` / `{bd['tokens']}` | `{cd['logical_calls']}` / `{cd['tokens']}` | 增量 `{cd['logical_calls'] - bd['logical_calls']:+d}` 次 / `{cd['tokens'] - bd['tokens']:+d}` tok |",
        f"| 全部模型总调用 / 总 Token / 降级 | `{bt['logical_calls']}` / `{bt['tokens']}` / `{bt['fallbacks']}` | `{ct['logical_calls']}` / `{ct['tokens']}` / `{ct['fallbacks']}` | {_fmt_reduction(bt['tokens'], ct['tokens'])} |",
        "",
        "## 4. 分场景准确率对比",
        "| 场景 | V0 全字段均值 | Candidate 全字段均值 | 变化 | V0 路由准确率 | Candidate 路由准确率 |",
        "|---|---|---|---|---|---|",
    ]
    b_scenes = bc.get("by_scene") or {}
    c_scenes = cc.get("by_scene") or {}
    for sc in sorted(set(b_scenes) | set(c_scenes)):
        bi, ci = b_scenes.get(sc) or {}, c_scenes.get(sc) or {}
        lines.append(
            f"| `{sc}` | {_fmt_pct(bi.get('mean_accuracy'))} | {_fmt_pct(ci.get('mean_accuracy'))} | "
            f"{_fmt_pp(bi.get('mean_accuracy'), ci.get('mean_accuracy'))} | "
            f"{_fmt_pct(bi.get('final_route_accuracy'))} | {_fmt_pct(ci.get('final_route_accuracy'))} |"
        )

    def _gate(cond: bool | None, reason: str = "未验证") -> str:
        """严格判定验收项，缺真实模型或未知指标一律标未验证。"""
        if not is_live or cond is None:
            return f"未验证（{reason}）"
        return "通过" if cond else "未通过"

    b_ra, c_ra = bc.get("final_route_accuracy"), cc.get("final_route_accuracy")
    route_non_reg = (c_ra >= b_ra) if (b_ra is not None and c_ra is not None) else None
    lat_red = model_cohort["reduction_ratio"]
    lines.extend([
        "",
        "## 5. 建议验收线核查（未验证项绝不显示通过）",
        "| 验收项 | 目标线 | 状态 |",
        "|---|---|---|",
        f"| 整体准确率 | >= 95% | {_gate(None if cc['overall_accuracy'] is None else cc['overall_accuracy'] >= 0.95)} |",
        f"| 权限召回率 | >= 98% | {_gate(None if cc.get('permission_recall') is None else cc['permission_recall'] >= 0.98)} |",
        f"| 混合意图完整率 | >= 95% | {_gate(None if cc.get('mixed_intent_full_accuracy') is None else cc['mixed_intent_full_accuracy'] >= 0.95)} |",
        f"| 可比路由准确率不下降 | Candidate >= V0 | {_gate(route_non_reg, '无可比路由指标')} |",
        f"| 任一轮无修改/修订路由误触发 | = 0 | {_gate(len(c_l2_cases) == 0)} |",
        f"| 任一轮无权限分类假阳性 | = 0 | {_gate(len(c_l1_cases) == 0)} |",
        f"| 通用模型调用降幅 | >= 60% | {_gate(((bg['logical_calls'] - cg['logical_calls']) / bg['logical_calls'] >= 0.60) if bg['logical_calls'] > 0 else None, 'V0无通用模型调用')} |",
        f"| 通用模型 Token 降幅 | >= 60% | {_gate(((bg['tokens'] - cg['tokens']) / bg['tokens'] >= 0.60) if bg['tokens'] > 0 else None, 'V0无Token分母')} |",
        f"| 原需模型队列平均耗时降幅 | >= 30% | {_gate(None if lat_red is None else lat_red >= 0.30, '无原需模型队列样本')} |",
        "| 确认/写入边界与端到端体验 | 零未授权写入 | 未验证（需查看独立边界报告并由用户手工端到端验证） |",
        "",
        "## 6. 退化案例清单（覆盖全部轮次，V0 正确 / Candidate 错误）",
    ])
    if not regressions:
        lines.append("- 无退化案例。")
    else:
        lines.extend([
            "| 轮次 | ID | 场景 | 输入摘要 | 预期 | V0 路由 | Candidate 路由 | 失败原因 | 复现命令 |",
            "|---|---|---|---|---|---|---|---|---|",
        ])
        for item in regressions:
            lines.append(
                f"| R{item['repeat_index']} | `{item['case_id']}` | `{item['scene']}` | "
                f"{str(item['input_summary']).replace('|', '\\|')} | `{json.dumps(item['expected'], ensure_ascii=False)}` | "
                f"`{item['baseline_final_route']}` | `{item['candidate_final_route']}` | "
                f"{str(item['failure_reason']).replace('|', '\\|')} | `{item['repro_command']}` |"
            )
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """构建 compare_decision.py 命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="对比两版离线决策评测结果（覆盖全部轮次与固定 V0 队列）。")
    parser.add_argument("--baseline", required=True, help="V0 基线评测输出目录。")
    parser.add_argument("--candidate", required=True, help="候选版本评测输出目录。")
    parser.add_argument("--out", required=True, help="对比报告输出目录（必须为尚不存在的新目录）。")
    return parser


def main(argv: list[str] | None = None) -> int:
    """校验两版全轮完整性与一致性，并写出 comparison.md 及三类逐轮逐例 JSONL。"""
    args = build_parser().parse_args(argv)
    out_dir = Path(args.out)
    if out_dir.exists():
        raise SystemExit(f"输出目录已存在，请指定新目录: {out_dir}")

    base_meta, base_rows = _load_run(Path(args.baseline))
    cand_meta, cand_rows = _load_run(Path(args.candidate))
    base_idx = _index_all_rounds(base_rows, label="baseline")
    cand_idx = _index_all_rounds(cand_rows, label="candidate")
    _validate_comparable(base_meta, cand_meta, base_idx, cand_idx)

    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    both_failed: list[dict[str, Any]] = []

    for key in sorted(base_idx.keys(), key=lambda x: (x[1], x[0])):
        cid, r_idx = key
        b, c = base_idx[key], cand_idx[key]
        b_ok = b.get("matched") is True
        c_ok = c.get("matched") is True
        entry = {
            "repeat_index": r_idx,
            "case_id": cid,
            "scene": b["scene"],
            "category": b["category"],
            "input_summary": b.get("input_summary"),
            "expected": b.get("expected"),
            "baseline_raw": b.get("raw_classification"),
            "baseline_final_route": b.get("final_route"),
            "candidate_raw": c.get("raw_classification"),
            "candidate_final_route": c.get("final_route"),
            "failure_reason": c.get("failure_reason") or b.get("failure_reason"),
            "repro_command": (
                f"python scripts/evaluate_decision.py --out .evaluation/decision/repro_{cid.lower()} "
                f"--adapter {cand_meta['adapter']} --case-id {cid}"
                + (" --live" if cand_meta.get("run_args", {}).get("live") else "")
            ),
        }
        if b_ok and not c_ok:
            regressions.append(entry)
        elif not b_ok and c_ok:
            improvements.append(entry)
        elif not b_ok and not c_ok:
            both_failed.append(entry)

    # 固定 V0 队列：合并 pure_model + hybrid 作为原需模型队列，固定 pure_rule 作为原纯规则队列。
    v0_model_keys = [k for k, row in base_idx.items() if row.get("path_type") in {"pure_model", "hybrid"}]
    v0_rule_keys = [k for k, row in base_idx.items() if row.get("path_type") == "pure_rule"]
    cohorts = {
        "v0_model_cohort": _cohort_latency(v0_model_keys, base_idx, cand_idx),
        "v0_pure_rule_cohort": _cohort_latency(v0_rule_keys, base_idx, cand_idx),
    }

    out_dir.mkdir(parents=True, exist_ok=False)
    for filename, rows in (
        ("regressions.jsonl", regressions),
        ("improvements.jsonl", improvements),
        ("both_failed.jsonl", both_failed),
    ):
        (out_dir / filename).write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )
    comparison_md = _render_comparison_md(base_meta, cand_meta, cohorts, regressions, improvements, both_failed)
    (out_dir / "comparison.md").write_text(comparison_md, encoding="utf-8")
    print(
        f"Comparison complete -> {out_dir} | regressions={len(regressions)} "
        f"improvements={len(improvements)} both_failed={len(both_failed)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

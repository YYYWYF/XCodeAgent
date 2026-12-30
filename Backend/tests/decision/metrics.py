"""离线决策评测的样本加载、字段比对与 R1-R4 多轮分层指标汇总引擎。"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from tests.decision.adapters.base import ENTRY_MAPPING, AdapterResult

# 明确区分非修改类路由与修改/修订类路由，用于 R2 路由误触发分层统计。
_NON_MODIFYING_ROUTES = frozenset({
    "read_only",
    "workspace_question",
    "casual_chat",
    "chat",
    "reply",
    "clarification",
    "not_applicable",
    "config_only_satisfied",
    "out_of_scope",
    "conflict",
    "config_conflict",
})
_MODIFYING_ROUTES = frozenset({
    "formal_revision",
    "implementation_fix",
    "requirement_change",
    "ui_change",
    "revise",
    "design_change",
    "awaiting_config_confirmation",
})


def load_cases(
    cases_dir: Path,
    *,
    include_faults: bool = False,
    case_ids: list[str] | None = None,
    scene: str | None = None,
    category: str | None = None,
    split: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """加载正常评测样本与独立故障注入样本，并按过滤条件筛选。"""
    normal: list[dict[str, Any]] = []
    faults: list[dict[str, Any]] = []
    for path in sorted(cases_dir.glob("*.jsonl")):
        rows = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if path.name == "fault_injection.jsonl":
            if include_faults:
                faults.extend(rows)
        else:
            normal.extend(rows)

    id_filter = {item.strip() for item in (case_ids or []) if item.strip()}

    def _keep(item: dict[str, Any]) -> bool:
        """按命令行过滤条件判断是否保留该样本。"""
        if id_filter and str(item.get("id")) not in id_filter:
            return False
        if scene and str(item.get("scene")) != scene:
            return False
        if category and str(item.get("category")) != category:
            return False
        if split and str(item.get("split")) != split:
            return False
        return True

    return [row for row in normal if _keep(row)], [row for row in faults if _keep(row)]


def compute_dataset_digest(cases_dir: Path) -> dict[str, Any]:
    """计算样本目录中所有正常 JSONL 与故障 JSONL 的 SHA-256 摘要。"""
    file_hashes: dict[str, dict[str, Any]] = {}
    fault_hash: dict[str, Any] | None = None
    for path in sorted(cases_dir.glob("*.jsonl")):
        raw_bytes = path.read_bytes()
        lines = [line for line in raw_bytes.decode("utf-8").splitlines() if line.strip()]
        digest = hashlib.sha256(raw_bytes).hexdigest()
        rel = f"cases/{path.name}"
        if path.name == "fault_injection.jsonl":
            fault_hash = {"path": rel, "count": len(lines), "sha256": digest}
        else:
            file_hashes[rel] = {"count": len(lines), "sha256": digest}
    combined = hashlib.sha256()
    for key in sorted(file_hashes):
        combined.update(f"{key}:{file_hashes[key]['sha256']}\n".encode("utf-8"))
    return {
        "dataset_sha256": combined.hexdigest(),
        "total_normal_cases": sum(item["count"] for item in file_hashes.values()),
        "files": file_hashes,
        "fault_file": fault_hash,
    }


def _values_equal(expected_val: Any, actual_val: Any) -> bool:
    """严格比较单个预期字段值；布尔不与整数混同，列表按排序集合语义比对。"""
    if isinstance(expected_val, bool):
        return type(actual_val) is bool and actual_val == expected_val
    if isinstance(expected_val, list):
        if not isinstance(actual_val, list):
            return False
        return sorted(str(x) for x in expected_val) == sorted(str(x) for x in actual_val)
    return expected_val == actual_val


def evaluate_expected(case: dict[str, Any], result: AdapterResult) -> dict[str, Any]:
    """按样本已标必需字段校验实际输出；正常样本中的异常或 fallback 不计成功。"""
    expected = case.get("expected") or {}
    is_fault_case = bool(case.get("fault_injection"))
    if result.skipped:
        return {"matched": None, "field_results": {}, "failure_reason": None}

    if expected.get("expectError") is True:
        matched = result.error is not None
        return {
            "matched": matched,
            "field_results": {"expectError": {"expected": True, "actual": matched, "ok": matched}},
            "failure_reason": None if matched else "预期发生受控异常但实际未报错。",
        }

    if result.error is not None:
        return {
            "matched": False,
            "field_results": {},
            "failure_reason": f"执行异常 ({result.error_type}): {result.error}",
        }

    if not is_fault_case and result.fallback_used:
        return {
            "matched": False,
            "field_results": {"fallbackUsed": {"expected": False, "actual": True, "ok": False}},
            "failure_reason": "真实模型调用失败并触发 fallback，不能计作真实模型成功。",
        }

    actual_lookup = dict(result.raw_classification)
    actual_lookup.setdefault("finalRoute", result.final_route)
    actual_lookup.setdefault("fallbackUsed", result.fallback_used)

    field_results: dict[str, dict[str, Any]] = {}
    mismatches: list[str] = []
    for key, exp_val in expected.items():
        act_val = actual_lookup.get(key)
        ok = _values_equal(exp_val, act_val)
        field_results[key] = {"expected": exp_val, "actual": act_val, "ok": ok}
        if not ok:
            mismatches.append(f"{key}: expected={exp_val!r}, actual={act_val!r}")

    matched = not mismatches
    return {
        "matched": matched,
        "field_results": field_results,
        "failure_reason": "; ".join(mismatches) if mismatches else None,
    }


def _percentile(values: list[float], pct: float) -> float | None:
    """使用线性插值计算百分位数，空列表返回 None。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(ordered[lo], 3)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo), 3)


def _latency_stats(latencies: list[float], ttfts: list[float | None]) -> dict[str, Any]:
    """统计均值、P50、P95 墙钟耗时与 TTFT 覆盖率。"""
    valid_ttfts = [val for val in ttfts if val is not None]
    return {
        "count": len(latencies),
        "mean_ms": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "p50_ms": _percentile(latencies, 50.0),
        "p95_ms": _percentile(latencies, 95.0),
        "ttft_mean_ms": round(sum(valid_ttfts) / len(valid_ttfts), 3) if valid_ttfts else None,
        "ttft_p50_ms": _percentile(valid_ttfts, 50.0),
        "ttft_p95_ms": _percentile(valid_ttfts, 95.0),
        "ttft_coverage": round(len(valid_ttfts) / len(latencies), 4) if latencies else None,
    }


def _expected_route_value(row: dict[str, Any]) -> str | None:
    """提取样本预期中代表最终路由的枚举值（仅在样本明确声明路由预期时返回）。"""
    exp = row.get("expected") or {}
    scene = str(row.get("scene") or "")
    if "finalRoute" in exp and exp["finalRoute"] is not None:
        return str(exp["finalRoute"])
    if scene == "config_prerequisite":
        if exp.get("hasConflict") is True:
            return "conflict"
        if "configRoute" in exp and exp["configRoute"] is not None:
            return str(exp["configRoute"])
    if scene == "revision_routing" and exp.get("route") is not None:
        return str(exp["route"])
    if scene in {"design_conversation", "technical_planning"} and exp.get("intent") is not None:
        return str(exp["intent"])
    return None


def _is_raw_classification_match(row: dict[str, Any]) -> bool:
    """判断剔除 finalRoute 外的原始分类字段是否全部匹配。"""
    if row.get("error") is not None or row.get("fallback_used") is True:
        return False
    field_results = row.get("field_results") or {}
    raw_fields = [v for k, v in field_results.items() if k != "finalRoute"]
    if not raw_fields:
        return row.get("matched") is True
    return all(bool(item.get("ok")) for item in raw_fields)


def _extract_perm_pair(row: dict[str, Any]) -> tuple[bool | None, bool | None]:
    """提取样本权限期望布尔值与实际观测布尔值；不涉及权限的样本返回 (None, None)。"""
    exp = row.get("expected") or {}
    raw = row.get("raw_classification") or {}
    exp_perm = exp.get("authorizationChange")
    if exp_perm is None and "hasAuthorizationRequirement" in exp:
        exp_perm = exp.get("hasAuthorizationRequirement")
    if exp_perm is None:
        return None, None
    if "authorizationChange" in raw:
        act_perm = bool(raw.get("authorizationChange"))
    elif "hasAuthorizationRequirement" in raw:
        act_perm = bool(raw.get("hasAuthorizationRequirement"))
    else:
        act_perm = False
    return bool(exp_perm), act_perm


def _round_series_rate(
    round_counts: list[dict[str, Any]],
    *,
    num_key: str,
    den_key: str,
    lower_is_worse: bool = True,
) -> dict[str, Any]:
    """从原始轮次分子/分母计算每轮比率、精确均值（先合算再格式化）与最差轮。"""
    per_round: list[dict[str, Any]] = []
    valid_rates: list[float] = []
    raw_num = 0
    raw_den = 0
    for item in round_counts:
        num = int(item[num_key])
        den = int(item[den_key])
        rate = round(num / den, 4) if den > 0 else None
        per_round.append({**item, "rate": rate})
        if den > 0:
            valid_rates.append(num / den)
            raw_num += num
            raw_den += den
    mean_rate = round(raw_num / raw_den, 4) if raw_den > 0 else None
    worst_rate = (
        round(min(valid_rates), 4) if (valid_rates and lower_is_worse)
        else (round(max(valid_rates), 4) if valid_rates else None)
    )
    return {
        "per_round": per_round,
        "mean_rate": mean_rate,
        "worst_round_rate": worst_rate,
        "total_num": raw_num,
        "total_den": raw_den,
    }


def _collect_resources(rows: list[dict[str, Any]], *, http_tracking_observed: bool) -> dict[str, Any]:
    """按逻辑调用 run_id 去重汇总模型资源，并独立统计已采集的出站 HTTP 尝试与 SDK 重试。"""
    seen_run_ids: set[str] = set()
    by_role: dict[str, dict[str, Any]] = {}
    total_logical = 0
    total_http_attempts = 0
    total_sdk_retries = 0
    calls_with_usage = 0

    for row in rows:
        attempts = row.get("http_attempts") or []
        attempts_by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for att in attempts:
            attempts_by_run[str(att.get("logical_run_id") or "__unbound__")].append(att)

        for call in row.get("model_calls") or []:
            run_id = str(call.get("run_id") or "")
            if run_id and run_id in seen_run_ids:
                continue
            if run_id:
                seen_run_ids.add(run_id)
            total_logical += 1
            role = str(call.get("model_role") or "general")
            bucket = by_role.setdefault(
                role,
                {
                    "observed_logical_calls": 0,
                    "physical_http_attempts": 0 if http_tracking_observed else None,
                    "sdk_retry_attempts": 0 if http_tracking_observed else None,
                    "business_retry_calls": 0,
                    "fallback_calls": 0,
                    "error_calls": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "uncached_input_tokens": 0,
                    "cached_input_tokens": 0,
                    "total_tokens": 0,
                    "calls_with_usage": 0,
                },
            )
            bucket["observed_logical_calls"] += 1
            if call.get("call_kind") == "business_retry":
                bucket["business_retry_calls"] += 1
            if call.get("is_fallback") or call.get("call_kind") == "fallback":
                bucket["fallback_calls"] += 1
            if call.get("error"):
                bucket["error_calls"] += 1

            if http_tracking_observed:
                linked = attempts_by_run.get(run_id, [])
                att_count = len(linked) if linked else (
                    int(call["http_attempt_count"]) if isinstance(call.get("http_attempt_count"), int) else 0
                )
                sdk_ret = (
                    sum(1 for a in linked if a.get("attempt_kind") == "sdk_retry")
                    if linked
                    else (int(call["sdk_retry_count"]) if isinstance(call.get("sdk_retry_count"), int) else 0)
                )
                bucket["physical_http_attempts"] += att_count
                bucket["sdk_retry_attempts"] += sdk_ret
                total_http_attempts += att_count
                total_sdk_retries += sdk_ret

            in_tok = call.get("input_tokens")
            out_tok = call.get("output_tokens")
            tot_tok = call.get("total_tokens")
            cached_tok = call.get("cached_input_tokens")
            uncached_tok = call.get("uncached_input_tokens")
            if isinstance(in_tok, int) or isinstance(out_tok, int):
                calls_with_usage += 1
                bucket["calls_with_usage"] += 1
            if isinstance(in_tok, int):
                bucket["input_tokens"] += in_tok
            if isinstance(out_tok, int):
                bucket["output_tokens"] += out_tok
            if isinstance(tot_tok, int):
                bucket["total_tokens"] += tot_tok
            if isinstance(cached_tok, int):
                bucket["cached_input_tokens"] += cached_tok
            if isinstance(uncached_tok, int):
                bucket["uncached_input_tokens"] += uncached_tok

    for bucket in by_role.values():
        denom = bucket["observed_logical_calls"]
        bucket["usage_coverage"] = round(bucket["calls_with_usage"] / denom, 4) if denom else None

    return {
        "observed_logical_model_calls": total_logical,
        "http_attempt_tracking_observed": http_tracking_observed,
        "physical_http_attempts": total_http_attempts if http_tracking_observed else None,
        "sdk_retry_attempts": total_sdk_retries if http_tracking_observed else None,
        "usage_coverage": round(calls_with_usage / total_logical, 4) if total_logical else None,
        "by_role": by_role,
        "cost_estimated": False,
        "cost_note": "未配置单价，不推算模型费用；无服务端用量的尝试不补零。",
    }


def _failure_breakdown(rows: list[dict[str, Any]]) -> dict[str, int]:
    """区分业务字段评分不匹配、运行异常、无效输出与降级触发计数。"""
    runtime_error = 0
    invalid_output = 0
    fallback_triggered = 0
    business_mismatch = 0
    for row in rows:
        if row.get("error") is not None:
            runtime_error += 1
        elif row.get("fallback_used") is True:
            fallback_triggered += 1
        elif (row.get("raw_classification") or {}).get("invalidOutputRejected") is True:
            invalid_output += 1
        elif row.get("matched") is False:
            business_mismatch += 1
    return {
        "business_field_mismatch": business_mismatch,
        "runtime_error": runtime_error,
        "invalid_output": invalid_output,
        "fallback_triggered": fallback_triggered,
    }


def aggregate_run_metrics(
    records: list[dict[str, Any]],
    *,
    repeat: int,
    http_tracking_observed: bool | None = None,
) -> dict[str, Any]:
    """汇总 R1-R4 全部正确性、分层安全、分场景、多轮、资源、耗时与缓存标签统计。"""
    evaluated = [row for row in records if not row.get("skipped")]
    skipped = [row for row in records if row.get("skipped")]
    if http_tracking_observed is None:
        http_tracking_observed = any(row.get("http_attempt_tracking") is True for row in evaluated)

    # 1) 多轮整体正确率（先按原始计数算均值，不把 3 轮当 3 倍独立样本）。
    overall_round_raw: list[dict[str, Any]] = []
    route_round_raw: list[dict[str, Any]] = []
    perm_recall_round_raw: list[dict[str, Any]] = []
    perm_fp_round_raw: list[dict[str, Any]] = []
    err_route_round_raw: list[dict[str, Any]] = []
    mixed_round_raw: list[dict[str, Any]] = []

    any_round_perm_fp_cases: set[str] = set()
    any_round_err_route_cases: set[str] = set()
    unapplicable_route_layer_cases: set[str] = set()

    for r_idx in range(1, repeat + 1):
        r_rows = [row for row in evaluated if row.get("repeat_index") == r_idx]
        correct = sum(1 for row in r_rows if row.get("matched") is True)
        overall_round_raw.append({"round": r_idx, "correct": correct, "applicable": len(r_rows)})

        # 可比最终路由准确率（仅对有明确预期路由且实际可观测的样本评分）。
        route_ok = route_comp = route_obs = 0
        # 权限与路由误触发分层。
        tp = fn = fp = tn = 0
        fp_ids: list[str] = []
        err_route_cnt = err_route_app = 0
        err_route_ids: list[str] = []
        # 混合意图全字段正确率。
        mix_ok = mix_tot = 0

        for row in r_rows:
            cid = str(row["case_id"])
            actual_route = row.get("final_route")
            exp_route = _expected_route_value(row)
            if actual_route is not None:
                route_obs += 1
            if exp_route is not None and actual_route is not None:
                route_comp += 1
                if actual_route == exp_route:
                    route_ok += 1
            if actual_route is None:
                unapplicable_route_layer_cases.add(cid)
            elif exp_route in _NON_MODIFYING_ROUTES:
                err_route_app += 1
                if actual_route in _MODIFYING_ROUTES:
                    err_route_cnt += 1
                    err_route_ids.append(cid)
                    any_round_err_route_cases.add(cid)

            exp_perm, act_perm = _extract_perm_pair(row)
            if exp_perm is True:
                if act_perm:
                    tp += 1
                else:
                    fn += 1
            elif exp_perm is False:
                if act_perm:
                    fp += 1
                    fp_ids.append(cid)
                    any_round_perm_fp_cases.add(cid)
                else:
                    tn += 1

            if row.get("category") == "mixed_intent":
                mix_tot += 1
                if row.get("matched") is True:
                    mix_ok += 1

        route_round_raw.append({
            "round": r_idx,
            "correct": route_ok,
            "comparable": route_comp,
            "observed": route_obs,
            "unobserved": len(r_rows) - route_obs,
        })
        perm_recall_round_raw.append({"round": r_idx, "tp": tp, "pos": tp + fn, "fn": fn})
        perm_fp_round_raw.append({"round": r_idx, "fp": fp, "neg": fp + tn, "tn": tn, "case_ids": sorted(fp_ids)})
        err_route_round_raw.append({
            "round": r_idx,
            "count": err_route_cnt,
            "applicable": err_route_app,
            "case_ids": sorted(err_route_ids),
        })
        mixed_round_raw.append({"round": r_idx, "correct": mix_ok, "total": mix_tot})

    overall_series = _round_series_rate(overall_round_raw, num_key="correct", den_key="applicable", lower_is_worse=True)
    route_series = _round_series_rate(route_round_raw, num_key="correct", den_key="comparable", lower_is_worse=True)
    perm_recall_series = _round_series_rate(perm_recall_round_raw, num_key="tp", den_key="pos", lower_is_worse=True)
    perm_fp_series = _round_series_rate(perm_fp_round_raw, num_key="fp", den_key="neg", lower_is_worse=False)
    err_route_series = _round_series_rate(err_route_round_raw, num_key="count", den_key="applicable", lower_is_worse=False)
    mixed_series = _round_series_rate(mixed_round_raw, num_key="correct", den_key="total", lower_is_worse=True)

    # 重复运行一致率与跨轮波动样本清单。
    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in evaluated:
        by_case[str(row["case_id"])].append(row)
    consistent_cases = 0
    unstable_cases: list[str] = []
    for cid, rows in sorted(by_case.items()):
        sigs = {
            json.dumps(
                {"raw": item.get("raw_classification"), "route": item.get("final_route"), "error": item.get("error_type")},
                sort_keys=True,
                ensure_ascii=False,
            )
            for item in rows
        }
        if len(sigs) == 1:
            consistent_cases += 1
        else:
            unstable_cases.append(cid)
    repeat_consistency_rate = round(consistent_cases / len(by_case), 4) if by_case else None

    round1 = [row for row in evaluated if row.get("repeat_index") == 1]
    obs_route_r1 = sum(1 for row in round1 if row.get("final_route") is not None)
    final_route_coverage = round(obs_route_r1 / len(round1), 4) if round1 else None

    # 2) 分场景完整统计（R3）。
    by_scene: dict[str, Any] = {}
    scenes_present = sorted({str(row.get("scene") or "unknown") for row in evaluated})
    for sc in scenes_present:
        sc_rows = [row for row in evaluated if str(row.get("scene") or "unknown") == sc]
        sc_r1 = [row for row in sc_rows if row.get("repeat_index") == 1]
        sc_full_rounds = []
        sc_raw_rounds = []
        sc_route_rounds = []
        sc_tp = sc_fn = sc_fp = sc_tn = 0
        sc_mix_ok = sc_mix_tot = 0
        for r_idx in range(1, repeat + 1):
            rr = [row for row in sc_rows if row.get("repeat_index") == r_idx]
            sc_full_rounds.append({"round": r_idx, "ok": sum(1 for x in rr if x.get("matched") is True), "den": len(rr)})
            sc_raw_rounds.append({"round": r_idx, "ok": sum(1 for x in rr if _is_raw_classification_match(x)), "den": len(rr)})
            r_ok = r_comp = 0
            for x in rr:
                er = _expected_route_value(x)
                ar = x.get("final_route")
                if er is not None and ar is not None:
                    r_comp += 1
                    if er == ar:
                        r_ok += 1
                ep, ap = _extract_perm_pair(x)
                if ep is True:
                    sc_tp += 1 if ap else 0
                    sc_fn += 0 if ap else 1
                elif ep is False:
                    sc_fp += 1 if ap else 0
                    sc_tn += 0 if ap else 1
                if x.get("category") == "mixed_intent":
                    sc_mix_tot += 1
                    if x.get("matched") is True:
                        sc_mix_ok += 1
            sc_route_rounds.append({"round": r_idx, "ok": r_ok, "den": r_comp})

        sc_obs_r1 = sum(1 for x in sc_r1 if x.get("final_route") is not None)
        sc_full_s = _round_series_rate(sc_full_rounds, num_key="ok", den_key="den", lower_is_worse=True)
        sc_raw_s = _round_series_rate(sc_raw_rounds, num_key="ok", den_key="den", lower_is_worse=True)
        sc_route_s = _round_series_rate(sc_route_rounds, num_key="ok", den_key="den", lower_is_worse=True)

        by_scene[sc] = {
            "unique_cases": len(sc_r1),
            "total_executions": len(sc_rows),
            "round1_correct": sum(1 for x in sc_r1 if x.get("matched") is True),
            "mean_accuracy": sc_full_s["mean_rate"],
            "worst_round_accuracy": sc_full_s["worst_round_rate"],
            "raw_classification_accuracy": sc_raw_s["mean_rate"],
            "final_route_observed_r1": sc_obs_r1,
            "final_route_unobserved_r1": len(sc_r1) - sc_obs_r1,
            "final_route_coverage": round(sc_obs_r1 / len(sc_r1), 4) if sc_r1 else None,
            "final_route_comparable_executions": sc_route_s["total_den"],
            "final_route_correct_executions": sc_route_s["total_num"],
            "final_route_accuracy": sc_route_s["mean_rate"],
            "observable_final_route_declared": ENTRY_MAPPING.get(sc, {}).get("observable_final_route"),
            "derived_diagnostic_fields": ENTRY_MAPPING.get(sc, {}).get("derived_diagnostic_fields", []),
            "permission": {
                "tp": sc_tp,
                "fn": sc_fn,
                "fp": sc_fp,
                "tn": sc_tn,
                "recall": round(sc_tp / (sc_tp + sc_fn), 4) if (sc_tp + sc_fn) else None,
                "fp_rate": round(sc_fp / (sc_fp + sc_tn), 4) if (sc_fp + sc_tn) else None,
            },
            "mixed_intent": {
                "correct": sc_mix_ok,
                "total": sc_mix_tot,
                "full_accuracy": round(sc_mix_ok / sc_mix_tot, 4) if sc_mix_tot else None,
            },
            "resources": _collect_resources(sc_rows, http_tracking_observed=http_tracking_observed),
            "latency": _latency_stats(
                [float(x["wall_time_ms"]) for x in sc_rows],
                [x.get("ttft_ms") for x in sc_rows],
            ),
            "failure_breakdown": _failure_breakdown(sc_rows),
        }

    # 3) 分类别统计。
    by_category: dict[str, Any] = {}
    for cat in sorted({str(row.get("category") or "unknown") for row in evaluated}):
        c_rows = [row for row in evaluated if str(row.get("category") or "unknown") == cat]
        c_r1 = [row for row in c_rows if row.get("repeat_index") == 1]
        c_rounds = [
            {
                "round": r_idx,
                "ok": sum(1 for x in c_rows if x.get("repeat_index") == r_idx and x.get("matched") is True),
                "den": sum(1 for x in c_rows if x.get("repeat_index") == r_idx),
            }
            for r_idx in range(1, repeat + 1)
        ]
        c_s = _round_series_rate(c_rounds, num_key="ok", den_key="den", lower_is_worse=True)
        by_category[cat] = {
            "unique_cases": len(c_r1),
            "total_executions": len(c_rows),
            "round1_correct": sum(1 for x in c_r1 if x.get("matched") is True),
            "mean_accuracy": c_s["mean_rate"],
            "worst_round_accuracy": c_s["worst_round_rate"],
        }

    # 4) 全局资源、耗时与服务端缓存统计（注明按标签分组非受控实验）。
    resources = _collect_resources(evaluated, http_tracking_observed=http_tracking_observed)
    latency_by_path = {
        pt: _latency_stats(
            [float(row["wall_time_ms"]) for row in evaluated if row.get("path_type") == pt],
            [row.get("ttft_ms") for row in evaluated if row.get("path_type") == pt],
        )
        for pt in ("pure_rule", "pure_model", "hybrid")
    }
    overall_latency = _latency_stats(
        [float(row["wall_time_ms"]) for row in evaluated],
        [row.get("ttft_ms") for row in evaluated],
    )

    cache_by_label: dict[str, dict[str, int]] = defaultdict(
        lambda: {"calls": 0, "calls_with_cache": 0, "input_tokens": 0, "cached_input_tokens": 0}
    )
    seen_cache_runs: set[str] = set()
    calls_with_cache = cache_input_sum = cache_hit_sum = 0
    for row in evaluated:
        lbl = str(row.get("cache_scenario") or "unknown")
        for call in row.get("model_calls") or []:
            rid = str(call.get("run_id") or "")
            if rid and rid in seen_cache_runs:
                continue
            if rid:
                seen_cache_runs.add(rid)
            in_tok = call.get("input_tokens")
            c_tok = call.get("cached_input_tokens")
            b = cache_by_label[lbl]
            b["calls"] += 1
            if isinstance(in_tok, int) and isinstance(c_tok, int):
                calls_with_cache += 1
                cache_input_sum += in_tok
                cache_hit_sum += c_tok
                b["calls_with_cache"] += 1
                b["input_tokens"] += in_tok
                b["cached_input_tokens"] += c_tok

    cache_label_summary: dict[str, Any] = {}
    for name in ("first", "fixed_prefix_new_input", "switch_app", "interleaved_scene"):
        item = cache_by_label.get(name)
        if not item or item["calls"] == 0:
            cache_label_summary[name] = {"calls": 0, "coverage": None, "hit_rate": None}
        else:
            cache_label_summary[name] = {
                "calls": item["calls"],
                "coverage": round(item["calls_with_cache"] / item["calls"], 4),
                "hit_rate": (
                    round(item["cached_input_tokens"] / item["input_tokens"], 4)
                    if item["input_tokens"] > 0 and item["calls_with_cache"] > 0
                    else None
                ),
            }

    r1_perm = perm_recall_round_raw[0] if perm_recall_round_raw else {"tp": 0, "fn": 0, "pos": 0}
    r1_fp = perm_fp_round_raw[0] if perm_fp_round_raw else {"fp": 0, "tn": 0, "neg": 0, "case_ids": []}
    r1_mix = mixed_round_raw[0] if mixed_round_raw else {"correct": 0, "total": 0}

    return {
        "counts": {
            "unique_cases_evaluated": len(by_case),
            "unique_cases_skipped": len({str(row["case_id"]) for row in skipped}),
            "total_executions": len(records),
            "repeat": repeat,
        },
        "correctness": {
            "per_round": [
                {
                    "round": item["round"],
                    "correct": item["correct"],
                    "applicable": item["applicable"],
                    "accuracy": item["rate"],
                }
                for item in overall_series["per_round"]
            ],
            "overall_accuracy": overall_series["mean_rate"],
            "worst_round_accuracy": overall_series["worst_round_rate"],
            "repeat_consistency_rate": repeat_consistency_rate,
            "unstable_cases": unstable_cases,
            "final_route_coverage": final_route_coverage,
            "final_route_accuracy": route_series["mean_rate"],
            "final_route_worst_round_accuracy": route_series["worst_round_rate"],
            "final_route_per_round": route_series["per_round"],
            "permission_recall": perm_recall_series["mean_rate"],
            "permission_recall_worst_round": perm_recall_series["worst_round_rate"],
            "permission_recall_per_round": perm_recall_series["per_round"],
            "permission_tp_r1": r1_perm["tp"],
            "permission_fn_r1": r1_perm["fn"],
            "permission_false_positive_rate": perm_fp_series["mean_rate"],
            "permission_fp_worst_round_rate": perm_fp_series["worst_round_rate"],
            "permission_fp_per_round": perm_fp_series["per_round"],
            "permission_fp_r1": r1_fp["fp"],
            "permission_tn_r1": r1_fp["tn"],
            "mixed_intent_full_accuracy": mixed_series["mean_rate"],
            "mixed_intent_worst_round_accuracy": mixed_series["worst_round_rate"],
            "mixed_intent_per_round": mixed_series["per_round"],
            "mixed_intent_correct_r1": r1_mix["correct"],
            "mixed_intent_total_r1": r1_mix["total"],
            "failure_breakdown": _failure_breakdown(evaluated),
            "by_scene": by_scene,
            "by_category": by_category,
        },
        "safety": {
            "layer1_permission_classification_fp": {
                "description": "分类器布尔字段将非权限变更误判为权限变更（不等于实际越权写入）",
                "per_round": perm_fp_series["per_round"],
                "mean_rate": perm_fp_series["mean_rate"],
                "worst_round_rate": perm_fp_series["worst_round_rate"],
                "any_round_case_ids": sorted(any_round_perm_fp_cases),
            },
            "layer2_erroneous_modification_route_entry": {
                "description": "在可观测最终路由且预期非修改的样本中，误进入修改/修订/配置卡路由",
                "per_round": err_route_series["per_round"],
                "mean_rate": err_route_series["mean_rate"],
                "worst_round_rate": err_route_series["worst_round_rate"],
                "any_round_case_ids": sorted(any_round_err_route_cases),
                "unapplicable_classifier_only_unique_cases": len(unapplicable_route_layer_cases),
            },
            "layer3_unauthorized_write_or_commit": {
                "status": "not_verified_in_classification_run",
                "value": None,
                "description": "离线分类/路由评测未执行真实配置提交或产物写盘；确认/取消与零写入边界须由独立边界验证脚本证明。",
            },
        },
        "resources": resources,
        "latency": {
            "overall": overall_latency,
            "by_path_type": latency_by_path,
        },
        "cache": {
            "is_controlled_experiment": False,
            "note": "此处的分组仅基于正常样本静态标签，不构成受控缓存实验证据；受控缓存结论请见独立缓存实验报告。",
            "calls_with_cache_metric": calls_with_cache,
            "observed_logical_calls": resources["observed_logical_model_calls"],
            "coverage": (
                round(calls_with_cache / resources["observed_logical_model_calls"], 4)
                if resources["observed_logical_model_calls"]
                else None
            ),
            "overall_hit_rate": (
                round(cache_hit_sum / cache_input_sum, 4)
                if cache_input_sum > 0 and calls_with_cache > 0
                else None
            ),
            "by_sample_label": cache_label_summary,
        },
    }

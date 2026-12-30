"""离线决策评测工具、冻结样本集、R1-R7 观测/安全/对比脚本自测。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from scripts import compare_decision, evaluate_decision, run_cache_experiment, verify_decision_safety
from tests.decision.adapters import (
    AdapterResult,
    DecisionModelAdapter,
    HttpAttemptRecord,
    LegacyDecisionAdapter,
    ModelCallRecord,
)
from tests.decision.metrics import (
    aggregate_run_metrics,
    compute_dataset_digest,
    evaluate_expected,
    load_cases,
)

CASES_DIR = BACKEND_ROOT / "tests" / "decision" / "cases"
MANIFEST_PATH = BACKEND_ROOT / "tests" / "decision" / "dataset_manifest.json"


def test_frozen_dataset_integrity_and_isolation() -> None:
    """校验 200 条样本配比、D023 存在性、dev/holdout 语义组隔离及清单 SHA-256。"""
    normal, faults = load_cases(CASES_DIR, include_faults=True)
    assert len(normal) == 200
    assert len(faults) == 10

    ids = [row["id"] for row in normal]
    assert len(ids) == len(set(ids))
    assert "D023" in ids
    assert all(row.get("reviewed") is True for row in normal)

    category_counts: dict[str, int] = {}
    dev_groups: set[str] = set()
    holdout_groups: set[str] = set()
    for row in normal:
        cat = row["category"]
        category_counts[cat] = category_counts.get(cat, 0) + 1
        if row["split"] == "dev":
            dev_groups.add(row["semantic_group"])
        elif row["split"] == "holdout":
            holdout_groups.add(row["semantic_group"])
        else:
            pytest.fail(f"非法 split 值: {row['split']}")

    assert category_counts == {
        "app_config": 25,
        "business_permission": 35,
        "mixed_intent": 30,
        "requirement_ui": 30,
        "technical_planning": 25,
        "workbench": 35,
        "boundary": 20,
    }
    assert not (dev_groups & holdout_groups), "dev 与 holdout 之间存在语义组泄漏"

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    live_digest = compute_dataset_digest(CASES_DIR)
    assert manifest["dataset_sha256"] == live_digest["dataset_sha256"]
    assert manifest["fault_injection_sha256"] == live_digest["fault_file"]["sha256"]


def test_legacy_adapter_rules_and_skip_without_live() -> None:
    """校验 V0 适配器在非 live 模式下正常执行规则样本并跳过模型样本。"""
    adapter = LegacyDecisionAdapter()
    normal, _ = load_cases(CASES_DIR)
    by_id = {row["id"]: row for row in normal}

    res_d023 = adapter.run_case(by_id["D023"], live=False)
    assert not res_d023.skipped
    assert res_d023.path_type == "pure_rule"
    assert evaluate_expected(by_id["D023"], res_d023)["matched"] is True

    res_live_only = adapter.run_case(by_id["D047"], live=False)
    assert res_live_only.skipped is True
    assert res_live_only.skip_reason == "live_model_required"
    assert evaluate_expected(by_id["D047"], res_live_only)["matched"] is None


def test_v1_adapter_blocked_in_stage1() -> None:
    """校验第一阶段未接入 V1 决策模型时调用 DecisionModelAdapter 显式阻断。"""
    adapter = DecisionModelAdapter()
    with pytest.raises(NotImplementedError):
        adapter.run_case({"id": "D023", "scene": "config_prerequisite", "input": "test"}, live=False)


def test_fallback_never_counted_as_real_model_success() -> None:
    """校验正常评测中触发 fallback 即使输出碰巧匹配也不能计作真实模型成功。"""
    case = {
        "id": "SYN-FB",
        "scene": "design_conversation",
        "category": "requirement_ui",
        "expected": {"intent": "read_only"},
    }
    res = AdapterResult(
        case_id="SYN-FB",
        scene="design_conversation",
        adapter="legacy",
        path_type="hybrid",
        raw_classification={"intent": "read_only", "fallbackUsed": True},
        final_route="read_only",
        wall_time_ms=12.5,
        fallback_used=True,
    )
    verdict = evaluate_expected(case, res)
    assert verdict["matched"] is False
    assert "fallback" in str(verdict["failure_reason"])


def test_r1_r2_r4_http_attempt_layered_safety_and_multi_round() -> None:
    """校验 R1 逻辑调用与 2 次 HTTP 尝试区分、R2 分层安全指标与 R4 多轮最差轮统计。"""
    call = ModelCallRecord(
        run_id="run-1",
        execution_id="D150:r1",
        model_role="general",
        provider="openai",
        model_name="demo",
        latency_ms=100.0,
        ttft_ms=None,
        input_tokens=200,
        output_tokens=50,
        total_tokens=250,
        cached_input_tokens=None,
        uncached_input_tokens=None,
        usage_source="provider",
        usage_status="complete",
        sdk_retry_count=1,
        http_attempt_count=2,
        is_retry=True,
    ).to_dict()
    attempts = [
        HttpAttemptRecord(1, "run-1", "D150:r1", "initial", 40.0, 503, "http_error", "http_503").to_dict(),
        HttpAttemptRecord(2, "run-1", "D150:r1", "sdk_retry", 60.0, 200, "success", "http_503").to_dict(),
    ]
    records = [
        {
            "repeat_index": 1,
            "case_id": "D150",
            "scene": "workbench",
            "category": "workbench",
            "cache_scenario": "first",
            "expected": {"finalRoute": "workspace_question", "authorizationChange": False},
            "raw_classification": {"finalRoute": "formal_revision", "authorizationChange": True},
            "final_route": "formal_revision",
            "matched": False,
            "skipped": False,
            "path_type": "hybrid",
            "wall_time_ms": 110.0,
            "ttft_ms": None,
            "http_attempt_tracking": True,
            "model_calls": [call, call],
            "http_attempts": attempts,
        },
        {
            "repeat_index": 2,
            "case_id": "D150",
            "scene": "workbench",
            "category": "workbench",
            "cache_scenario": "first",
            "expected": {"finalRoute": "workspace_question", "authorizationChange": False},
            "raw_classification": {"finalRoute": "workspace_question", "authorizationChange": False},
            "final_route": "workspace_question",
            "matched": True,
            "skipped": False,
            "path_type": "hybrid",
            "wall_time_ms": 90.0,
            "ttft_ms": None,
            "http_attempt_tracking": True,
            "model_calls": [],
            "http_attempts": [],
        },
    ]
    metrics = aggregate_run_metrics(records, repeat=2, http_tracking_observed=True)
    # R1: 1 次逻辑调用对应 2 次出站 HTTP 尝试、1 次 SDK 重试
    assert metrics["resources"]["observed_logical_model_calls"] == 1
    assert metrics["resources"]["physical_http_attempts"] == 2
    assert metrics["resources"]["sdk_retry_attempts"] == 1
    # R2: 三层安全分开呈现，第三层写入边界保持未验证 (None)，绝不填 0
    assert metrics["safety"]["layer1_permission_classification_fp"]["any_round_case_ids"] == ["D150"]
    assert metrics["safety"]["layer2_erroneous_modification_route_entry"]["any_round_case_ids"] == ["D150"]
    assert metrics["safety"]["layer3_unauthorized_write_or_commit"]["value"] is None
    # R4: 多轮均值与最差轮
    assert metrics["correctness"]["overall_accuracy"] == 0.5
    assert metrics["correctness"]["worst_round_accuracy"] == 0.0
    assert metrics["correctness"]["final_route_accuracy"] == 0.5


def test_r5_controlled_retry_cancel_and_r2_boundary_suites(tmp_path: Path) -> None:
    """运行 R1/R5 受控传输重试、真实取消与 R2 确认/取消写入边界验证集。"""
    out = tmp_path / "safety_check"
    assert verify_decision_safety.main(["--out", str(out)]) == 0
    data = json.loads((out / "safety_results.json").read_text(encoding="utf-8"))
    assert all(item["matched"] for item in data["controlled_retry"]), data["controlled_retry"]
    # CANCEL-01 如实记录 V0 生产中 OpenAI SDK 对 request hook 抛出的 RunCancelledError 仍执行 backoff 重试的现象；
    # CANCEL-02 验证响应流等待期间取消在 500ms 内有界退出且零重试、零写入。
    cancels_by_id = {item["case_id"]: item for item in data["cancellation"]}
    assert cancels_by_id["CANCEL-01"]["is_run_cancelled_error"] is True
    assert cancels_by_id["CANCEL-01"]["workspace_unchanged"] is True
    assert cancels_by_id["CANCEL-02"]["matched"] is True, cancels_by_id["CANCEL-02"]
    assert all(item["matched"] for item in data["confirmation_boundary"]), data["confirmation_boundary"]
    # 故障集每例都必须有逻辑调用与尝试记录（修正 F003/F005/F007 漏记尝试的缺陷）。
    assert all(item["logical_calls"] == 1 and item["http_attempts"] == 1 for item in data["fault_injection"])


def test_r6_cache_experiment_dry_run(tmp_path: Path) -> None:
    """校验 R6 独立受控缓存实验脚本在非 live 模式下可干净完成并输出结构化报告。"""
    out = tmp_path / "cache_dry"
    assert run_cache_experiment.main(["--out", str(out)]) == 0
    assert (out / "metadata.json").is_file()
    assert (out / "cache_results.jsonl").is_file()
    assert (out / "cache_summary.md").is_file()


def test_r7_compare_multi_round_cohorts_and_guards(tmp_path: Path) -> None:
    """验证 R7 对比工具：全轮回归检出、固定 V0 队列合并耗时、缺轮/重复/改预期阻断。"""
    run_a = tmp_path / "run_a"
    run_b = tmp_path / "run_b"
    assert evaluate_decision.main(["--out", str(run_a), "--case-id", "D001,D023,D026", "--repeat", "2"]) == 0
    assert evaluate_decision.main(["--out", str(run_b), "--case-id", "D001,D023,D026", "--repeat", "2"]) == 0

    # 自比无回归
    cmp_self = tmp_path / "cmp_self"
    assert compare_decision.main(["--baseline", str(run_a), "--candidate", str(run_b), "--out", str(cmp_self)]) == 0
    assert (cmp_self / "regressions.jsonl").read_text(encoding="utf-8").strip() == ""

    # 仅第 2 轮发生退化（第 1 轮均通过）必须被检出；且 V1 把原 pure_rule 改为 hybrid 时仍归入原 pure_rule 固定队列。
    meta_a = json.loads((run_a / "metadata.json").read_text(encoding="utf-8"))
    rows_a = [json.loads(line) for line in (run_a / "results.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    cand_r2_reg = tmp_path / "cand_r2_reg"
    cand_r2_reg.mkdir()
    mutated = []
    for row in rows_a:
        item = dict(row)
        if item["case_id"] == "D023" and item["repeat_index"] == 2:
            item["matched"] = False
            item["failure_reason"] = "第2轮退化"
            item["path_type"] = "hybrid"
            item["wall_time_ms"] = 250.0
        mutated.append(item)
    (cand_r2_reg / "metadata.json").write_text(json.dumps(meta_a, ensure_ascii=False), encoding="utf-8")
    (cand_r2_reg / "results.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in mutated), encoding="utf-8")

    cmp_r2 = tmp_path / "cmp_r2"
    assert compare_decision.main(["--baseline", str(run_a), "--candidate", str(cand_r2_reg), "--out", str(cmp_r2)]) == 0
    regs = [json.loads(line) for line in (cmp_r2 / "regressions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(regs) == 1 and regs[0]["case_id"] == "D023" and regs[0]["repeat_index"] == 2
    md_text = (cmp_r2 / "comparison.md").read_text(encoding="utf-8")
    assert "固定 V0 `6` 次" in md_text

    # 缺轮阻断
    cand_missing_round = tmp_path / "cand_missing_round"
    cand_missing_round.mkdir()
    (cand_missing_round / "metadata.json").write_text(json.dumps(meta_a, ensure_ascii=False), encoding="utf-8")
    (cand_missing_round / "results.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows_a[:-1]),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        compare_decision.main(["--baseline", str(run_a), "--candidate", str(cand_missing_round), "--out", str(tmp_path / "cmp_miss")])

    # 重复 (case_id, repeat_index) 阻断
    cand_dup = tmp_path / "cand_dup"
    cand_dup.mkdir()
    (cand_dup / "metadata.json").write_text(json.dumps(meta_a, ensure_ascii=False), encoding="utf-8")
    (cand_dup / "results.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in [*rows_a, rows_a[0]]),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        compare_decision.main(["--baseline", str(run_a), "--candidate", str(cand_dup), "--out", str(tmp_path / "cmp_dup")])

    # 篡改单条 expected 阻断
    cand_exp = tmp_path / "cand_exp"
    cand_exp.mkdir()
    bad_exp_rows = [dict(r) for r in rows_a]
    bad_exp_rows[0]["expected"] = {"tampered": True}
    (cand_exp / "metadata.json").write_text(json.dumps(meta_a, ensure_ascii=False), encoding="utf-8")
    (cand_exp / "results.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in bad_exp_rows),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        compare_decision.main(["--baseline", str(run_a), "--candidate", str(cand_exp), "--out", str(tmp_path / "cmp_exp")])

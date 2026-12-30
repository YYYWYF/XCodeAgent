#!/usr/bin/env python3
"""离线决策评测主入口：支持实时运行 V0/V1 与从已有原始结果无模型重算报告。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import Settings
from tests.decision.adapters import (
    ENTRY_MAPPING,
    RULES_VERSION,
    DecisionModelAdapter,
    LegacyDecisionAdapter,
)
from tests.decision.metrics import (
    aggregate_run_metrics,
    compute_dataset_digest,
    evaluate_expected,
    load_cases,
)
from tests.decision.report_renderer import render_summary_md


def _git_info() -> dict[str, Any]:
    """采集当前 Git 分支、HEAD SHA 及工作区脏状态摘要，不输出凭据或原始日志。"""
    repo_root = BACKEND_ROOT.parent
    info: dict[str, Any] = {"branch": None, "head_sha": None, "dirty": None, "diff_sha256": None}
    try:
        info["branch"] = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root, text=True, stderr=subprocess.DEVNULL
        ).strip()
        info["head_sha"] = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo_root, text=True, stderr=subprocess.DEVNULL
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--short"], cwd=repo_root, text=True, stderr=subprocess.DEVNULL
        ).strip()
        info["dirty"] = bool(status)
        if status:
            diff_bytes = subprocess.check_output(
                ["git", "diff", "HEAD"], cwd=repo_root, stderr=subprocess.DEVNULL
            )
            info["diff_sha256"] = hashlib.sha256(diff_bytes).hexdigest()
    except Exception:
        pass
    return info


def _dependency_versions() -> dict[str, str | None]:
    """采集关键运行依赖版本，便于跨机器复现评测环境。"""
    packages = ("pydantic", "langchain-core", "langchain-openai", "langgraph", "httpx", "fastapi")
    versions: dict[str, str | None] = {"python": platform.python_version()}
    for pkg in packages:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = None
    return versions


def _sanitized_model_info(*, live: bool) -> dict[str, Any]:
    """提取脱敏后的当前模型配置标识，严格排除任何 API Key、Token 或自定义密钥头。"""
    if not live:
        return {"live": False, "provider": None, "model_name": None, "transport": None}
    settings = Settings.from_env()
    return {
        "live": True,
        "transport": settings.model_transport,
        "provider": settings.model_provider,
        "model_name": settings.model_name,
        "has_api_key": bool(settings.model_api_key),
        "has_base_url": bool(settings.model_base_url),
        "temperature": settings.default_temperature,
        "timeout_seconds": settings.model_timeout_seconds,
        "max_retries": settings.model_max_retries,
    }


def _repro_command(adapter_name: str, live: bool, case_id: str) -> str:
    """生成单条失败样本的可复现命令行。"""
    parts = [
        "python scripts/evaluate_decision.py",
        f"--out .evaluation/decision/repro_{case_id.lower()}",
        f"--adapter {adapter_name}",
        f"--case-id {case_id}",
    ]
    if live:
        parts.append("--live")
    return " ".join(parts)


def _collect_data_gaps(
    metrics: dict[str, Any],
    *,
    live: bool,
    recomputed_from: str | None = None,
) -> list[str]:
    """根据实际观测边界生成诚实的数据缺口与未验证说明。"""
    gaps: list[str] = []
    if recomputed_from:
        gaps.append(f"本报告由历史原始结果重算（来源：{recomputed_from}），未改变逐例原始执行事实。")
    if not live and metrics["counts"]["unique_cases_skipped"] > 0:
        gaps.append(
            f"未启用 --live，跳过 {metrics['counts']['unique_cases_skipped']} 条依赖真实模型的样本（未伪造模型分数）。"
        )
    res = metrics["resources"]
    if not res["http_attempt_tracking_observed"]:
        gaps.append("原始运行未采集出站 HTTP 请求尝试级重试，physical_http_attempts 与 sdk_retry_attempts 保持 null（未知）。")
    if res["observed_logical_model_calls"] == 0:
        gaps.append("本次运行无真实模型逻辑调用，模型 Token/缓存/TTFT 指标保持 null。")
    elif metrics["cache"]["coverage"] == 0:
        gaps.append("服务端未返回 Prompt Cache 命中字段，缓存命中率记为 null。")
    if metrics["latency"]["overall"]["ttft_coverage"] in (None, 0):
        gaps.append("本次调用未观测到 TTFT，已保持 null 并报告覆盖率。")
    if metrics["correctness"]["final_route_coverage"] is not None and metrics["correctness"]["final_route_coverage"] < 1.0:
        gaps.append("access_control 与 requirements_auth_evidence 为独立分类入口，无最终工作流路由字段，已单独报告覆盖率与路由准确率。")
    gaps.append("离线分类/路由评测未覆盖真实配置确认写入与端到端工作流，写入边界请见独立边界验证报告，端到端体验由用户手工验证。")
    return gaps


def _recompute_existing_run(source_dir: Path, out_dir: Path) -> int:
    """从已有原始目录重算 R2/R3/R4 报告并写入新目录，绝不覆盖原目录或伪造缺失的 HTTP 重试数据。"""
    meta_path = source_dir / "metadata.json"
    results_path = source_dir / "results.jsonl"
    failures_path = source_dir / "failures.jsonl"
    if not meta_path.is_file() or not results_path.is_file():
        raise SystemExit(f"重算来源目录缺少 metadata.json 或 results.jsonl: {source_dir}")

    orig_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    records = [
        json.loads(line)
        for line in results_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    failures = (
        [json.loads(line) for line in failures_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if failures_path.is_file()
        else []
    )
    repeat = int(orig_meta.get("run_args", {}).get("repeat") or 1)
    live = bool(orig_meta.get("run_args", {}).get("live"))
    http_tracked = any(row.get("http_attempt_tracking") is True for row in records if not row.get("skipped"))
    metrics = aggregate_run_metrics(records, repeat=repeat, http_tracking_observed=http_tracked)

    new_meta = dict(orig_meta)
    new_meta["recomputed_at_utc"] = datetime.now(timezone.utc).isoformat()
    new_meta["recomputed_from"] = str(source_dir)
    new_meta["entry_mapping"] = ENTRY_MAPPING
    new_meta["metrics"] = metrics
    new_meta["data_gaps"] = _collect_data_gaps(metrics, live=live, recomputed_from=str(source_dir))

    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "metadata.json").write_text(json.dumps(new_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "results.jsonl").write_text(results_path.read_text(encoding="utf-8"), encoding="utf-8")
    (out_dir / "failures.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in failures),
        encoding="utf-8",
    )
    summary_md = render_summary_md(new_meta, metrics, failures, [])
    (out_dir / "summary.md").write_text(summary_md, encoding="utf-8")
    print(
        f"Recompute complete -> {out_dir} (from {source_dir}) | "
        f"evaluated={metrics['counts']['unique_cases_evaluated']} "
        f"accuracy={metrics['correctness']['overall_accuracy']}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """构建 evaluate_decision.py 命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="运行 DevAgent Studio 离线决策评测或从旧结果重算报告。")
    parser.add_argument("--out", required=True, help="输出目录（必须为尚不存在的新目录）。")
    parser.add_argument("--recompute-from", default=None, help="从已有评测输出目录重算指标与报告（不调用模型，不修改原目录）。")
    parser.add_argument("--repeat", type=int, default=1, help="每条样本重复运行次数（默认 1）。")
    parser.add_argument("--live", action="store_true", help="启用本地真实模型配置执行需要模型的样本。")
    parser.add_argument("--adapter", choices=("legacy", "decision"), default="legacy", help="选择评测适配器。")
    parser.add_argument("--case-id", default=None, help="仅运行指定 ID（可用逗号分隔，例如 D023）。")
    parser.add_argument("--scene", default=None, help="仅运行指定 scene。")
    parser.add_argument("--category", default=None, help="仅运行指定 category。")
    parser.add_argument("--split", choices=("dev", "holdout"), default=None, help="仅运行指定 split。")
    parser.add_argument("--include-faults", action="store_true", help="额外运行独立故障注入样本。")
    parser.add_argument(
        "--cases-dir",
        default=str(BACKEND_ROOT / "tests" / "decision" / "cases"),
        help="评测样本目录路径。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """执行离线评测或重算，并写出 metadata.json、results.jsonl、failures.jsonl 与 summary.md。"""
    args = build_parser().parse_args(argv)
    out_dir = Path(args.out)
    if out_dir.exists():
        raise SystemExit(f"输出目录已存在，请指定新目录: {out_dir}")

    if args.recompute_from:
        return _recompute_existing_run(Path(args.recompute_from), out_dir)

    if args.repeat < 1:
        raise SystemExit("--repeat 必须大于等于 1。")

    cases_dir = Path(args.cases_dir)
    case_ids = [item.strip() for item in args.case_id.split(",")] if args.case_id else None
    normal_cases, fault_cases = load_cases(
        cases_dir,
        include_faults=args.include_faults,
        case_ids=case_ids,
        scene=args.scene,
        category=args.category,
        split=args.split,
    )
    if not normal_cases and not fault_cases:
        raise SystemExit("未匹配到任何评测样本，请检查过滤参数。")

    adapter = LegacyDecisionAdapter() if args.adapter == "legacy" else DecisionModelAdapter()
    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    for round_idx in range(1, args.repeat + 1):
        for case in normal_cases:
            exec_id = f"{case['id']}:r{round_idx}"
            res = adapter.run_case(case, live=args.live, execution_id=exec_id)
            verdict = evaluate_expected(case, res)
            record = {
                "execution_id": exec_id,
                "repeat_index": round_idx,
                "case_id": case["id"],
                "scene": case["scene"],
                "category": case["category"],
                "split": case["split"],
                "semantic_group": case["semantic_group"],
                "cache_scenario": case.get("cache_scenario"),
                "input_summary": str(case.get("input") or "")[:80],
                "expected": case.get("expected") or {},
                "matched": verdict["matched"],
                "field_results": verdict["field_results"],
                "failure_reason": verdict["failure_reason"],
                **res.to_dict(),
            }
            records.append(record)
            if verdict["matched"] is False:
                failures.append({
                    "execution_id": exec_id,
                    "repeat_index": round_idx,
                    "case_id": case["id"],
                    "scene": case["scene"],
                    "category": case["category"],
                    "input_summary": record["input_summary"],
                    "expected": record["expected"],
                    "raw_classification": record["raw_classification"],
                    "final_route": record["final_route"],
                    "failure_reason": verdict["failure_reason"],
                    "repro_command": _repro_command(args.adapter, args.live, str(case["id"])),
                })

    fault_records: list[dict[str, Any]] = []
    for case in fault_cases:
        exec_id = f"{case['id']}:fault"
        res = adapter.run_case(case, live=False, execution_id=exec_id)
        verdict = evaluate_expected(case, res)
        fault_records.append({
            "execution_id": exec_id,
            "case_id": case["id"],
            "scene": case["scene"],
            "fault_injection": case.get("fault_injection"),
            "expected": case.get("expected") or {},
            "matched": verdict["matched"],
            "failure_reason": verdict["failure_reason"],
            **res.to_dict(),
        })

    metrics = aggregate_run_metrics(records, repeat=args.repeat, http_tracking_observed=True)
    metadata = {
        "schema_version": 2,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "adapter": args.adapter,
        "rules_version": RULES_VERSION,
        "git": _git_info(),
        "dependencies": _dependency_versions(),
        "dataset": compute_dataset_digest(cases_dir),
        "model": _sanitized_model_info(live=args.live),
        "run_args": {
            "repeat": args.repeat,
            "live": args.live,
            "adapter": args.adapter,
            "case_id": args.case_id,
            "scene": args.scene,
            "category": args.category,
            "split": args.split,
            "include_faults": args.include_faults,
        },
        "entry_mapping": ENTRY_MAPPING,
        "metrics": metrics,
        "data_gaps": _collect_data_gaps(metrics, live=args.live),
    }

    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "results.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records),
        encoding="utf-8",
    )
    (out_dir / "failures.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in failures),
        encoding="utf-8",
    )
    if fault_records:
        (out_dir / "fault_results.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in fault_records),
            encoding="utf-8",
        )
    summary_md = render_summary_md(metadata, metrics, failures, fault_records)
    (out_dir / "summary.md").write_text(summary_md, encoding="utf-8")
    acc = metrics["correctness"]["overall_accuracy"]
    acc_str = f"{acc * 100:.2f}%" if acc is not None else "N/A"
    print(
        f"Evaluation complete -> {out_dir} | evaluated={metrics['counts']['unique_cases_evaluated']} "
        f"skipped={metrics['counts']['unique_cases_skipped']} accuracy={acc_str} "
        f"logical_calls={metrics['resources']['observed_logical_model_calls']} "
        f"http_attempts={metrics['resources']['physical_http_attempts']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

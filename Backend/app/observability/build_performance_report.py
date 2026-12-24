"""从显式提供的 Telemetry JSONL 按需生成五维性能报告。"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from pydantic import ValidationError

from app.observability.build_baseline_report import (
    _load_manifest, _metric, _ratio, render_report,
)
from app.observability.performance_metrics import extra, integrity, model
from app.observability.performance_report_sections import REPORTS, _cell, _table, render_summary
from app.observability.telemetry_models import ExecutionTraceRecord, TelemetryBatch, TelemetryEventRecord

FILTERS = ("run", "build_run", "stage", "owner", "task_kind", "model", "step")


def _snake(value):
    """将现有 HTTP camelCase 批次还原到 Local schema，保留显式 null。"""
    if isinstance(value, dict):
        return {re.sub(r"([A-Z])", r"_\1", key).lower(): _snake(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_snake(item) for item in value]
    return value


def read_records(source):
    """接受 Local 实验目录、JSONL 文件或显式导出的 HTTP JSON 批次。"""
    rows, problems, seen = [], [], set()
    paths = sorted(source.glob("*.jsonl")) if source.is_dir() else [source]
    if not paths:
        problems.append("缺少 JSONL 样本。")
    for path in paths:
        try:
            with path.open("rb") as stream:
                if path.suffix == ".json":
                    batch = TelemetryBatch.model_validate(_snake(json.load(stream)))
                    entries = enumerate(batch.records or (), 1)
                else:
                    entries = enumerate(stream, 1)
                for number, value in entries:
                    try:
                        item = json.loads(value) if isinstance(value, bytes) else value.model_dump(exclude_unset=True)
                        schema = ExecutionTraceRecord if item.get("type") == "execution_trace" else TelemetryEventRecord
                        row = schema.model_validate(item).model_dump(exclude_unset=True)
                        if schema is TelemetryEventRecord:
                            continue
                        data = row.get("data") or {}
                        key = data["trace_id"], data["span_id"]
                        if not all(key) or key in seen or not data.get("span_kind"):
                            raise ValueError("Span 身份缺失或重复")
                        seen.add(key)
                        rows.append(row)
                    except (ValueError, AttributeError, KeyError, TypeError, ValidationError):
                        problems.append(f"{path.name}:{number} 无法读取有效的唯一 Span。")
        except (OSError, ValueError, ValidationError):
            problems.append(f"无法读取 {path.name}。")
    return rows, problems


def _model_condition(row, entry):
    """用实际 SDK 字段核对清单中有对应证据的模型配置。"""
    configured = entry["model"]
    fields = model(row)
    identifiers = (("name", "name"), ("provider", "provider"), ("model_transport", "transport"))
    parameters = (("requested_max_output_tokens", "max_tokens"), ("requested_temperature", "temperature"),
                  ("requested_thinking_mode", "thinking_mode"), ("requested_reasoning_effort", "reasoning_effort"))
    return all(fields.get(observed) in (None, configured.get(expected)) for observed, expected in identifiers) and all(
        expected not in configured["parameters"] or fields.get(observed) in (None, configured["parameters"][expected])
        for observed, expected in parameters
    )


def render_comparison(before, after, filters):
    """先核对清单和实际样本，再选择固定 DAG 或跨 DAG 口径。"""
    from app.observability.build_baseline_report import _CONDITIONS

    manifests = [_load_manifest(path if path.is_dir() else path.parent) for path in (before, after)]
    legacy = None
    if not filters and before.is_dir() and after.is_dir():
        plans = [{item["task_plan_sha256"] for item in entries.values()} for entries, _ in manifests]
        if plans[0] and plans[0] == plans[1]:
            legacy = render_report(before, after)
    readings = [read_records(path) for path in (before, after)]
    lines = ["# 性能实验对比", "跨 DAG 使用相同交付质量门禁。汇总是本次样本描述，相关性与因果结论需要独立实验。"]
    scenarios = sorted({key[0] for entries, _ in manifests for key in entries})
    conditions = [key for key in _CONDITIONS if key != "task_plan_sha256"]
    for scenario in scenarios:
        lines.append(f"## {_cell(scenario)}")
        samples = []
        signatures = []
        for (entries, issues), (rows, problems) in zip(manifests, readings):
            sample_entries = {run: item for (scope, run), item in entries.items() if scope == scenario}
            scoped = [row for row in rows if extra(row).get("build_run_id") in sample_entries]
            whole = [row for row in scoped if row["data"].get("run_name") == "build"]
            bindings = {extra(row).get("build_run_id") for row in whole}
            conditions_found = [{key: item[key] for key in conditions} for item in sample_entries.values()]
            matches = all(
                (row.get("identity") or {}).get("project_id") == sample_entries[extra(row)["build_run_id"]]["project_id"]
                and extra(row).get("task_plan_sha256") == sample_entries[extra(row)["build_run_id"]]["task_plan_sha256"]
                and extra(row).get("experiment_tag") == sample_entries[extra(row)["build_run_id"]]["experiment_tag"]
                for row in whole
            )
            enough = conditions_found and conditions_found[0]["repetitions"] == len(bindings)
            consistent = enough and all(signature == conditions_found[0] for signature in conditions_found)
            model_rows = [row for row in scoped if row["data"].get("span_kind") == "model"]
            models_match = all(_model_condition(row, sample_entries[extra(row)["build_run_id"]]) for row in model_rows)
            complete = bindings == sample_entries.keys() and not any(integrity(scoped)) and matches and models_match
            signatures.append(conditions_found[0] if complete and consistent and not (issues or problems) else None)
            samples.append((scoped, whole))
        comparable = bool(signatures[0] and signatures[0] == signatures[1] and not filters)
        lines.append("清单条件与完整性检查通过。" if comparable else "当前样本无法确认同条件对比。")
        for label, (scope, roots) in zip(("Baseline", "After"), samples):
            lines.append(f"### {label}")
            gate = signatures[0]["quality_gate"] if comparable else None
            rates = []
            for row in roots:
                total = _metric(row, "planned_tasks")
                final = _ratio(_metric(row, "completed_tasks"), total)
                acceptance = _ratio(_metric(row, "acceptance_passed"), total)
                passes = (final is not None and acceptance is not None and final >= gate["minimum_final_rate"]
                          and acceptance >= gate["minimum_acceptance_rate"]) if gate is not None else None
                rates.append((extra(row).get("build_run_id"), final, acceptance, passes))
            lines.append(_table(("BuildRun", "完成率", "验收通过率", "清单质量门禁"), rates))
            rendered = render_summary(scope, [], filters)
            lines.extend((rendered[REPORTS[0]], rendered["context-analysis"]))
    if not scenarios:
        lines.append("缺少可核对的实验清单。以下汇总供定位原始样本。")
        for label, (rows, problems) in zip(("Baseline", "After"), readings):
            lines.append(f"## {label}")
            rendered = render_summary(rows, problems, filters)
            lines.extend((rendered[REPORTS[0]], rendered["context-analysis"]))
    for (_, manifest_errors), (_, read_errors) in zip(manifests, readings):
        lines.extend(manifest_errors + read_errors)
    if legacy is not None:
        lines.extend(("## 固定 DAG 的原 Baseline 质量与成本判定", legacy))
    return "\n\n".join(lines) + "\n"


def _destination(source, filters):
    """根据真实筛选条件建立稳定子目录，与默认完整报告隔离。"""
    parent = source if source.is_dir() else source.parent
    result = parent / "reports"
    if not source.is_dir() or filters:
        key = json.dumps([source.name, filters], ensure_ascii=True, sort_keys=True)
        result /= sha256(key.encode("ascii")).hexdigest()[:16]
    return result


def _write(path, content):
    """拒绝覆盖已存在的报告，防止同名报告来自不同过滤条件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write(content)


def main():
    """按需生成报告，原 Baseline CLI 可独立使用。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    summary = commands.add_parser("summary")
    summary.add_argument("--input", type=Path, required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("--baseline", type=Path, required=True)
    compare.add_argument("--after", type=Path, required=True)
    for command, kind in ((summary, "报告目录"), (compare, "Markdown 文件")):
        command.add_argument("--output", type=Path, help=kind)
        for name in FILTERS:
            command.add_argument("--" + name.replace("_", "-"))
    args = parser.parse_args()
    filters = {key: getattr(args, key) for key in FILTERS if getattr(args, key) is not None}
    try:
        if args.command == "summary":
            if not args.input.exists():
                parser.error("输入路径不存在")
            rows, issues = read_records(args.input)
            reports = render_summary(rows, issues, filters)
            output = args.output or _destination(args.input, filters)
            for name in reports:
                if (output / f"{name}.md").exists():
                    parser.error("报告已存在，请选择新的 --output 目录")
            for name, report in reports.items():
                _write(output / f"{name}.md", report)
        else:
            baseline, after = args.baseline.resolve(), args.after.resolve()
            output = args.output
            if not baseline.exists() or not after.exists():
                parser.error("实验输入路径不存在")
            if output is None:
                if not (baseline.is_dir() and after.is_dir() and baseline.parent == after.parent
                        and baseline.parent.name == "observability"):
                    parser.error("跨项目对比或导出文件需明确指定 --output 文件")
                output = baseline.parent / "comparisons" / f"{baseline.name}-vs-{after.name}.md"
                if filters:
                    key = sha256(json.dumps(filters, sort_keys=True).encode("ascii")).hexdigest()[:16]
                    output = output.with_stem(f"{output.stem}-{key}")
            _write(output, render_comparison(baseline, after, filters))
    except OSError as error:
        parser.error(str(error))
    print(output)


if __name__ == "__main__":
    main()

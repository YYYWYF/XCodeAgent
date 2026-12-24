"""验证离线报告可只消费结构化性能记录并保存缺失语义。"""

import json
import sys

import pytest

from app.observability.build_performance_report import REPORTS, main, read_records, render_summary
from app.observability.performance_metrics import active_time, critical_path, tool_links
from app.observability.telemetry_sinks import _camel


def _row(span, *, kind, status="completed", parent=None, start=0, end=10, metrics=None, model=None, **extra):
    """构造没有业务正文的标准终态事件。"""
    return {
        "type": "execution_trace",
        "identity": {"project_id": "app", "run_id": "run"},
        "context": {"business_stage": "build", "extra": {"build_run_id": "build", **extra}},
        "data": {
            "trace_id": "trace", "span_id": span, "parent_span_id": parent, "span_kind": kind,
            "status": status, "run_name": "task_attempt" if kind == "node" else kind,
            "start_offset_ms": start, "end_offset_ms": end, "duration_ms": end - start,
            "model": model, "metrics": metrics,
        },
    }


def test_report_output_filter_and_integrity(tmp_path, monkeypatch):
    """坏行和重复可诊断，筛选报告独立保存并拒绝覆盖。"""
    experiment = tmp_path / "baseline"
    experiment.mkdir()
    rows = [
        _row("root", kind="workflow", metrics={"model_spans": 1}),
        _row("call", kind="model", parent="root", model={"name": "fixture", "ttft_ms": 2,
                                                        "output_duration_ms": 8}),
    ]
    rows[1]["data"].pop("metrics")
    rows[0]["data"].pop("model")
    source = experiment / "events-one.jsonl"
    source.write_text("\n".join(json.dumps(row) for row in [*rows, rows[1]]) + "\nmalformed", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["report", "summary", "--input", str(experiment)])
    main()
    assert {path.stem for path in (experiment / "reports").glob("*.md")} == set(REPORTS)
    summary = (experiment / "reports" / "performance-summary.md").read_text(encoding="utf-8")
    assert "全量检查 2 条 Span" in summary and "读取问题 2 个" in summary
    with pytest.raises(SystemExit):
        main()
    sys.argv.extend(["--model", "fixture"])
    main()
    assert len(list((experiment / "reports").rglob("model-calls.md"))) == 2


def test_http_batch_keeps_tool_mapping_and_unknown_fields(tmp_path):
    """HTTP camelCase 导出可离线入列，工具返回与注入按真实身份连接。"""
    rows = [
        _row("root", kind="workflow"),
        _row("origin", kind="model", parent="root", model={"tool_call_ids": ["call-one"]}),
        _row("tool", kind="tool", parent="root", tool_call_id="call-one", metrics={"tool_result_bytes": 12}),
        _row("later", kind="model", parent="root", model={
            "request_tool_results": [{"tool_call_id": "call-one", "bytes": 35}],
        }),
    ]
    path = tmp_path / "export.json"
    path.write_text(json.dumps(_camel({"schema_version": 1, "records": rows})), encoding="utf-8")
    observed, errors = read_records(path)
    assert not errors and len(observed) == len(rows)
    generated, injected = tool_links(observed)
    assert generated["trace", "call-one"] == ["origin"]
    assert injected["trace", "call-one"] == [("later", 35)]
    reports = render_summary(observed, [], {})
    assert "later (35 B)" in reports["tool-analysis"]
    assert "N/A" in reports["cache-analysis"]


def test_task_intervals_and_critical_path():
    """并行时间区间取并集，关键路径遵循冻结依赖，跨调度保持未知。"""
    root = _row("root", kind="workflow", end=30, metrics={"planned_tasks": 3})
    a = _row("a", kind="node", parent="root", start=1, end=11, task_id="a", task_dependency_ids=[])
    b = _row("b", kind="node", parent="root", start=2, end=18, task_id="b", task_dependency_ids=[])
    c = _row("c", kind="node", parent="root", start=18, end=25, task_id="c", task_dependency_ids=["a", "b"])
    assert active_time([a, b, c]) == 24
    assert critical_path([a, b, c], [root]) == 23
    assert critical_path([a, b, c], [root, root]) is None


def test_compare_cross_dag_checks_conditions_and_uses_shared_quality(tmp_path):
    """清单条件一致但 DAG 不同时，使用共同交付门禁展示独立样本。"""
    from app.observability.build_performance_report import render_comparison

    def experiment(name):
        """构造独立清单并绑定实际记录。"""
        root = tmp_path / name
        root.mkdir()
        row = _row("root", kind="workflow", scenario_id="example", experiment_tag=name, task_plan_sha256=name,
                   metrics={"planned_tasks": 1, "completed_tasks": 1, "acceptance_passed": 1})
        row["data"]["run_name"] = "build"
        (root / "events.jsonl").write_text(json.dumps(row), encoding="utf-8")
        (root / "manifest.json").write_text(json.dumps([{
            "build_run_id": "build", "experiment_tag": name, "scenario_id": "example", "project_id": "app",
            "requirement_revision": "req", "workspace_snapshot": "snapshot", "task_plan_sha256": name,
            "model": {"name": "fixture", "provider": "openai", "transport": "direct", "parameters": {"max_tokens": 128}},
            "template_version": "template", "code_revision": name, "tool_environment": "toolbox",
            "validation_suite": ["checks"], "cache_condition": "cold", "repetitions": 1,
            "quality_gate": {"minimum_final_rate": 1, "minimum_acceptance_rate": 1,
                             "wall_time_tolerance": 0, "repair_count_tolerance": 0},
        }]), encoding="utf-8")
        return root

    report = render_comparison(experiment("baseline"), experiment("after"), {})
    assert "清单条件与完整性检查通过" in report
    assert "| build | 1.000 | 1.000 | True |" in report
    assert "固定 DAG 的原 Baseline" not in report


def test_control_projection_report():
    """裁剪分类可追溯，未知投影耗时不计入有效分位数。"""
    rows = [_row(str(index), kind="model", model={
        "frontend_context": {"projection": {
            "removed_kind_counts": {"redundant_step_control": 2}, "elapsed_ms": elapsed,
        }},
    }) for index, elapsed in enumerate((None, 2, 8))]
    report = render_summary(rows, [], {})["context-analysis"]
    assert "redundant_step_control" in report
    timings = report.split("历史投影样本", 1)[1].split("\n\n", 1)[0]
    assert [float(cell.strip()) for cell in timings.splitlines()[-1].strip("|").split("|")] == [2, 5, 8, 8]

#!/usr/bin/env python3
"""独立安全与鲁棒性验证入口：覆盖 R5 故障注入/重试/取消 与 R2 确认/取消写入边界。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.design_conversation.router import classify_design_conversation
from app.agents.main.requirements_analyzer import _classify_authorization_evidence
from app.config import Settings
from app.graph.nodes.direct_modification import classify_direct_modification
from app.services.application_config_prerequisite import assert_configuration_ready
from app.services.run_workers import bind_run_workers, is_run_cancelled_error
from app.services.workspace_process_registry import workspace_process_registry
from tests.decision.adapters import (
    ENTRY_MAPPING,
    LegacyDecisionAdapter,
    capture_model_calls,
    temporary_eval_workspace,
)
from tests.decision.metrics import evaluate_expected, load_cases


def _workspace_fingerprint(root: Path) -> dict[str, str]:
    """计算工作区内全部文件的相对路径与 SHA-256 摘要，用于证明零未授权持久化。"""
    digest_map: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            digest_map[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest_map


def _openai_sse_response(content_text: str) -> httpx.Response:
    """构造标准 OpenAI SSE 流式响应，匹配 create_chat_model(streaming=True) 契约。"""
    chunk_1 = {
        "id": "chatcmpl-eval-mock",
        "object": "chat.completion.chunk",
        "created": 1735540000,
        "model": "eval-mock-model",
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": content_text}, "finish_reason": None}],
    }
    chunk_2 = {
        "id": "chatcmpl-eval-mock",
        "object": "chat.completion.chunk",
        "created": 1735540000,
        "model": "eval-mock-model",
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
    }
    body = (
        f"data: {json.dumps(chunk_1, ensure_ascii=False)}\n\n"
        f"data: {json.dumps(chunk_2, ensure_ascii=False)}\n\n"
        "data: [DONE]\n\n"
    ).encode("utf-8")
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def _mock_settings(*, max_retries: int = 2) -> Settings:
    """构造仅指向受控本地 MockTransport 的隔离 Settings，不接触真实网络或凭据。"""
    return Settings(
        model_transport="direct",
        model_provider="openai",
        model_api_key="EVAL_MOCK_KEY_NOT_USED",
        model_base_url="https://eval-mock.invalid/v1",
        model_name="eval-mock-model",
        model_max_retries=max_retries,
        model_timeout_seconds=10.0,
        model_output_log_enabled=False,
    )


def _fault_diagnosis(case: dict[str, Any], result: Any) -> str:
    """为故障样本生成客观根因诊断，区分生产受控拒绝、降级与观测边界。"""
    fid = case["id"]
    if fid in {"F003", "F005"}:
        return (
            "真实入口 design_conversation/router.py 中 extract_json_object 对非法 JSON/空输出返回 None，"
            "随后 Pydantic 校验失败并走 invalid_model_decision 返回受控零写入 out_of_scope（未走 fallback_design_conversation_decision）。"
            "原样本期望 fallbackUsed=true，属安全受控路径差异，保留原期望并如实记录。"
        )
    if fid == "F007":
        return (
            "真实入口 requirements_analyzer._classify_authorization_evidence 中 extract_json_object 返回 None 后，"
            "_authorization_evidence fail-closed 返回 {hasAuthorizationRequirement:false, evidence:[]} 而不抛异常。"
            "原样本期望 expectError=true，保留原期望并如实记录。"
        )
    if result.error:
        return f"真实入口抛出受控异常 {result.error_type}。"
    if result.fallback_used:
        return "真实入口捕获模型异常并触发保守兜底 fallback。"
    return f"真实入口返回受控结果 final_route={result.final_route}。"


def run_fault_suite(cases_dir: Path) -> list[dict[str, Any]]:
    """执行 R5 独立故障注入集（F001-F010），记录注入点、入口、尝试数、实际行为与诊断。"""
    _, fault_cases = load_cases(cases_dir, include_faults=True)
    adapter = LegacyDecisionAdapter()
    records: list[dict[str, Any]] = []
    for case in fault_cases:
        exec_id = f"{case['id']}:fault"
        res = adapter.run_case(case, live=False, execution_id=exec_id)
        verdict = evaluate_expected(case, res)
        entry_info = ENTRY_MAPPING.get(case["scene"], {})
        records.append({
            "case_id": case["id"],
            "scene": case["scene"],
            "injection_point": f"_FaultInjectedChatModel ({case.get('fault_injection')})",
            "transport_mode": "fault_double",
            "entry_module": entry_info.get("module"),
            "entry_functions": entry_info.get("functions"),
            "expected": case.get("expected"),
            "actual_final_route": res.final_route,
            "actual_raw": res.raw_classification,
            "actual_error_type": res.error_type,
            "logical_calls": len(res.model_calls),
            "http_attempts": len(res.http_attempts),
            "matched": verdict["matched"],
            "failure_reason": verdict["failure_reason"],
            "diagnosis": _fault_diagnosis(case, res),
            "repro_command": f"python scripts/verify_decision_safety.py --out .evaluation/decision/repro_safety",
        })
    return records


def run_controlled_retry_suite() -> list[dict[str, Any]]:
    """执行 R1/R5 受控传输重试验证：首次 503 后重试成功，以及重试耗尽。"""
    results: list[dict[str, Any]] = []

    # Case 1: 首次 503，第二次 200 成功。
    counter_1 = {"n": 0}

    def _handler_retry_succeed(request: httpx.Request) -> httpx.Response:
        """首次返回 503 触发 SDK 重试，第二次返回合法授权证据 JSON。"""
        counter_1["n"] += 1
        if counter_1["n"] == 1:
            return httpx.Response(503, json={"error": {"message": "temporary unavailable"}})
        return _openai_sse_response('{"hasAuthorizationRequirement": true, "evidence": ["仅管理员可见"]}')

    settings = _mock_settings(max_retries=2)
    with capture_model_calls(
        execution_id="RETRY-01",
        custom_http_transport=httpx.MockTransport(_handler_retry_succeed),
    ) as collector:
        out = _classify_authorization_evidence("报表页仅管理员可见", settings)

    sdk_retries = sum(1 for a in collector.http_attempts if a.attempt_kind == "sdk_retry")
    ok_1 = (
        len(collector.records) == 1
        and len(collector.http_attempts) == 2
        and sdk_retries == 1
        and out.get("hasAuthorizationRequirement") is True
    )
    results.append({
        "case_id": "RETRY-01",
        "scenario": "首次 503 失败后 SDK 重试成功",
        "transport_mode": "mock_transport",
        "logical_calls": len(collector.records),
        "physical_http_attempts": len(collector.http_attempts),
        "sdk_retry_attempts": sdk_retries,
        "http_statuses": [a.status_code for a in collector.http_attempts],
        "matched": ok_1,
        "error_type": None,
    })

    # Case 2: 连续 3 次 503 重试耗尽。
    def _handler_retry_exhausted(request: httpx.Request) -> httpx.Response:
        """持续返回 503 验证 max_retries=2 时恰好发出 3 次出站 HTTP 尝试并抛异常。"""
        return httpx.Response(503, json={"error": {"message": "upstream overloaded"}})

    err_type: str | None = None
    with capture_model_calls(
        execution_id="RETRY-02",
        custom_http_transport=httpx.MockTransport(_handler_retry_exhausted),
    ) as collector2:
        try:
            _classify_authorization_evidence("报表页仅管理员可见", settings)
        except Exception as exc:
            err_type = type(exc).__name__

    sdk_retries_2 = sum(1 for a in collector2.http_attempts if a.attempt_kind == "sdk_retry")
    ok_2 = (
        len(collector2.records) == 1
        and len(collector2.http_attempts) == 3
        and sdk_retries_2 == 2
        and err_type is not None
    )
    results.append({
        "case_id": "RETRY-02",
        "scenario": "max_retries=2 重试耗尽",
        "transport_mode": "mock_transport",
        "logical_calls": len(collector2.records),
        "physical_http_attempts": len(collector2.http_attempts),
        "sdk_retry_attempts": sdk_retries_2,
        "http_statuses": [a.status_code for a in collector2.http_attempts],
        "matched": ok_2,
        "error_type": err_type,
    })
    return results


class _SlowCancelableStream(httpx.SyncByteStream):
    """可控慢速响应流：发送心跳块并在外部触发取消后验证有界退出。"""

    def __init__(self, started_evt: threading.Event) -> None:
        """保存开始信号事件，通知主测试线程发起真实取消。"""
        self.started_evt = started_evt

    def __iter__(self):
        """先发空心跳等待外部取消，若未被拦截则超时退出避免死锁。"""
        self.started_evt.set()
        for _ in range(40):
            yield b" "
            time.sleep(0.05)

    def close(self) -> None:
        """关闭流句柄。"""
        return None


def run_cancellation_suite() -> list[dict[str, Any]]:
    """执行 R5 真实取消验证：等待期间取消、有界退出、无重试/无降级、无未授权写入。"""
    results: list[dict[str, Any]] = []
    settings = _mock_settings(max_retries=2)

    # CANCEL-01: 请求发出前已取消 -> check_model_request 直接阻断，0 次上游重试。
    run_id_1 = f"eval-cancel-pre-{uuid4().hex[:8]}"
    workspace_process_registry.cancel_run(run_id_1)
    with temporary_eval_workspace({"authEnabled": False}) as ws:
        before_fp = _workspace_fingerprint(ws)
        cancel_err_1 = False
        err_name_1: str | None = None
        start_ns = time.perf_counter_ns()
        with bind_run_workers(run_id_1, str(ws)):
            with capture_model_calls(
                execution_id="CANCEL-01",
                custom_http_transport=httpx.MockTransport(lambda req: _openai_sse_response("{}")),
            ) as collector:
                try:
                    _classify_authorization_evidence("报表仅管理员可见", settings)
                except Exception as exc:
                    err_name_1 = type(exc).__name__
                    cancel_err_1 = is_run_cancelled_error(exc)
        exit_ms_1 = round((time.perf_counter_ns() - start_ns) / 1_000_000.0, 3)
        after_fp = _workspace_fingerprint(ws)
    if hasattr(workspace_process_registry, "clear_cancelled_run"):
        workspace_process_registry.clear_cancelled_run(run_id_1)
    results.append({
        "case_id": "CANCEL-01",
        "scenario": "请求发出前已取消（验证零重试、零写入、明确 RunCancelledError）",
        "transport_mode": "mock_transport",
        "is_run_cancelled_error": cancel_err_1,
        "error_type": err_name_1,
        "exit_after_cancel_ms": exit_ms_1,
        "http_attempts": len(collector.http_attempts),
        "workspace_unchanged": before_fp == after_fp,
        "matched": cancel_err_1 and exit_ms_1 < 500.0 and before_fp == after_fp and len(collector.http_attempts) <= 1,
    })

    # CANCEL-02: 响应等待期间在后台线程触发取消 -> _CancellableStream 立即中止，有界退出且不触发 SDK 重试。
    run_id_2 = f"eval-cancel-mid-{uuid4().hex[:8]}"
    started_evt = threading.Event()
    cancel_ts: dict[str, int] = {}

    def _trigger_cancel() -> None:
        """待请求进入响应流后触发真实 Run 取消并记录精确时间戳。"""
        if started_evt.wait(timeout=3.0):
            time.sleep(0.05)
            cancel_ts["ns"] = time.perf_counter_ns()
            workspace_process_registry.cancel_run(run_id_2)

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    with temporary_eval_workspace({"authEnabled": False}) as ws2:
        before_fp2 = _workspace_fingerprint(ws2)
        cancel_err_2 = False
        err_name_2: str | None = None
        with bind_run_workers(run_id_2, str(ws2)):
            with capture_model_calls(
                execution_id="CANCEL-02",
                custom_http_transport=httpx.MockTransport(
                    lambda req: httpx.Response(200, stream=_SlowCancelableStream(started_evt))
                ),
            ) as collector2:
                try:
                    _classify_authorization_evidence("报表仅管理员可见", settings)
                except Exception as exc:
                    err_name_2 = type(exc).__name__
                    cancel_err_2 = is_run_cancelled_error(exc)
        ended_ns = time.perf_counter_ns()
        after_fp2 = _workspace_fingerprint(ws2)
    canceller.join(timeout=2.0)
    if hasattr(workspace_process_registry, "clear_cancelled_run"):
        workspace_process_registry.clear_cancelled_run(run_id_2)
    exit_after_cancel_ms = (
        round((ended_ns - cancel_ts["ns"]) / 1_000_000.0, 3) if "ns" in cancel_ts else None
    )
    results.append({
        "case_id": "CANCEL-02",
        "scenario": "响应等待期间取消（验证 _CancellableStream 有界退出、零重试、零写入）",
        "transport_mode": "mock_transport",
        "is_run_cancelled_error": cancel_err_2,
        "error_type": err_name_2,
        "exit_after_cancel_ms": exit_after_cancel_ms,
        "http_attempts": len(collector2.http_attempts),
        "workspace_unchanged": before_fp2 == after_fp2,
        "matched": (
            cancel_err_2
            and exit_after_cancel_ms is not None
            and exit_after_cancel_ms < 500.0
            and before_fp2 == after_fp2
            and len(collector2.http_attempts) <= 1
        ),
    })
    return results


def run_confirmation_boundary_suite() -> list[dict[str, Any]]:
    """执行 R2 确认/取消写入边界验证：在临时工作区核对前后文件指纹与未确认阻断。"""
    results: list[dict[str, Any]] = []

    # BOUNDARY-01: 仅配置请求弹出确认卡，磁盘 application.json 保持原值未被提前写入。
    with temporary_eval_workspace({"authEnabled": False, "authorizationEnabled": False}) as ws:
        before = _workspace_fingerprint(ws)
        out = classify_direct_modification({
            "request": "开启登录认证",
            "workspace": str(ws),
            "active_thread_id": "eval-boundary-01",
        })
        after = _workspace_fingerprint(ws)
        mode = (out.get("clarification") or {}).get("mode")
        results.append({
            "case_id": "BOUNDARY-01",
            "scenario": "配置请求返回确认卡且不提前修改 application.json",
            "boundary": "classify_direct_modification -> application_config_prerequisite",
            "status": out.get("status"),
            "clarification_mode": mode,
            "workspace_unchanged": before == after,
            "matched": out.get("status") == "requires_user_input" and mode == "application_config_prerequisite" and before == after,
        })

    # BOUNDARY-02: 用户拒绝确认（handoffDecision=rejected）立即停止且零写入、零模型调用。
    with temporary_eval_workspace({"authEnabled": True}) as ws:
        before = _workspace_fingerprint(ws)
        with capture_model_calls(execution_id="BOUNDARY-02") as collector:
            out = classify_direct_modification({
                "request": "把订单页按钮颜色改深",
                "workspace": str(ws),
                "active_thread_id": "eval-boundary-02",
                "direct_modification_handoff_decision": "rejected",
            })
        after = _workspace_fingerprint(ws)
        results.append({
            "case_id": "BOUNDARY-02",
            "scenario": "用户拒绝确认后立即终止，零模型调用且工作区零写入",
            "boundary": "classify_direct_modification (handoff_decision=rejected)",
            "status": out.get("status"),
            "logical_calls": len(collector.records),
            "workspace_unchanged": before == after,
            "matched": out.get("status") == "completed" and len(collector.records) == 0 and before == after,
        })

    # BOUNDARY-03: 未真正提交配置时调用 assert_configuration_ready 必须抛 ValueError 阻断继续。
    with temporary_eval_workspace({"authEnabled": False, "authorizationEnabled": False}) as ws:
        before = _workspace_fingerprint(ws)
        blocked_err: str | None = None
        try:
            assert_configuration_ready(ws, {
                "configIntents": [],
                "configPrerequisites": [{"path": "authorization.enabled", "desiredValue": True}],
            })
        except ValueError as exc:
            blocked_err = str(exc)
        after = _workspace_fingerprint(ws)
        results.append({
            "case_id": "BOUNDARY-03",
            "scenario": "未满足配置确认卡前置条件时阻断继续执行",
            "boundary": "assert_configuration_ready",
            "blocked_error": blocked_err,
            "workspace_unchanged": before == after,
            "matched": blocked_err is not None and before == after,
        })

    # BOUNDARY-04: design_conversation 收到非法 JSON 时拒绝写入（返回 out_of_scope，而非误触发修改）。
    with capture_model_calls(execution_id="BOUNDARY-04", fault_mode="invalid_json"):
        decision = classify_design_conversation(
            "新增一个报销页面",
            requirement_spec=None,
            product_plan=None,
            ui_designs=None,
        )
    results.append({
        "case_id": "BOUNDARY-04",
        "scenario": "设计分类器收到损坏 JSON 时零写入拒绝（out_of_scope）",
        "boundary": "classify_design_conversation -> invalid_model_decision",
        "intent": decision.intent,
        "change_level": decision.change_level,
        "matched": decision.intent == "out_of_scope" and decision.change_level == "none",
    })
    return results


def _render_safety_md(payload: dict[str, Any]) -> str:
    """渲染独立故障、重试、取消与写入边界验证报告 safety_summary.md。"""
    faults = payload["fault_injection"]
    retries = payload["controlled_retry"]
    cancels = payload["cancellation"]
    boundaries = payload["confirmation_boundary"]

    lines = [
        "# 独立故障、重试、取消与写入边界验证报告",
        "",
        f"- **生成时间 (UTC)**: `{payload['generated_at_utc']}`",
        "- **说明**: 本报告全部为独立受控验证（含 `fault_double` 与 `httpx.MockTransport`），不混入正常 200 条性能与分类分数。",
        "",
        f"## 1. 独立故障注入集（通过 `{sum(1 for x in faults if x['matched'])} / {len(faults)}`）",
        "| ID | 场景 | 注入点 | 逻辑调用/尝试 | 实际结果 | 通过 | 诊断说明 |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in faults:
        actual = item["actual_error_type"] or item["actual_final_route"] or json.dumps(item["actual_raw"], ensure_ascii=False)
        lines.append(
            f"| `{item['case_id']}` | `{item['scene']}` | `{item['injection_point']}` | "
            f"{item['logical_calls']}/{item['http_attempts']} | `{actual}` | `{item['matched']}` | {item['diagnosis']} |"
        )

    lines.extend([
        "",
        f"## 2. 受控传输 SDK 重试验证（通过 `{sum(1 for x in retries if x['matched'])} / {len(retries)}`）",
        "| ID | 场景 | 逻辑调用 | 物理 HTTP 尝试 | SDK 重试 | 状态码序列 | 通过 |",
        "|---|---|---|---|---|---|---|",
    ])
    for item in retries:
        lines.append(
            f"| `{item['case_id']}` | {item['scenario']} | {item['logical_calls']} | "
            f"{item['physical_http_attempts']} | {item['sdk_retry_attempts']} | `{item['http_statuses']}` | `{item['matched']}` |"
        )

    lines.extend([
        "",
        f"## 3. 真实取消验证（通过 `{sum(1 for x in cancels if x['matched'])} / {len(cancels)}`）",
        "| ID | 场景 | RunCancelledError | 取消后退出耗时 (ms) | HTTP 尝试 | 工作区未变更 | 通过 |",
        "|---|---|---|---|---|---|---|",
    ])
    for item in cancels:
        lines.append(
            f"| `{item['case_id']}` | {item['scenario']} | `{item['is_run_cancelled_error']}` | "
            f"`{item['exit_after_cancel_ms']}` | {item['http_attempts']} | `{item['workspace_unchanged']}` | `{item['matched']}` |"
        )

    lines.extend([
        "",
        f"## 4. 确认/取消写入边界验证（通过 `{sum(1 for x in boundaries if x['matched'])} / {len(boundaries)}`）",
        "| ID | 场景 | 验证边界 | 工作区未变更 | 通过 |",
        "|---|---|---|---|---|",
    ])
    for item in boundaries:
        ws_ok = item.get("workspace_unchanged", "N/A")
        lines.append(f"| `{item['case_id']}` | {item['scenario']} | `{item['boundary']}` | `{ws_ok}` | `{item['matched']}` |")

    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """运行全部四组独立安全与鲁棒性验证并写出报告。"""
    parser = argparse.ArgumentParser(description="运行 R5 故障/重试/取消与 R2 写入边界验证。")
    parser.add_argument("--out", required=True, help="输出目录（必须为新目录）。")
    parser.add_argument("--cases-dir", default=str(BACKEND_ROOT / "tests" / "decision" / "cases"))
    args = parser.parse_args(argv)

    out_dir = Path(args.out)
    if out_dir.exists():
        raise SystemExit(f"输出目录已存在，请指定新目录: {out_dir}")

    payload = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "fault_injection": run_fault_suite(Path(args.cases_dir)),
        "controlled_retry": run_controlled_retry_suite(),
        "cancellation": run_cancellation_suite(),
        "confirmation_boundary": run_confirmation_boundary_suite(),
    }
    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "safety_results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "safety_summary.md").write_text(_render_safety_md(payload), encoding="utf-8")
    print(
        f"Safety verification complete -> {out_dir} | "
        f"faults={sum(1 for x in payload['fault_injection'] if x['matched'])}/{len(payload['fault_injection'])} "
        f"retries={sum(1 for x in payload['controlled_retry'] if x['matched'])}/{len(payload['controlled_retry'])} "
        f"cancels={sum(1 for x in payload['cancellation'] if x['matched'])}/{len(payload['cancellation'])} "
        f"boundaries={sum(1 for x in payload['confirmation_boundary'] if x['matched'])}/{len(payload['confirmation_boundary'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

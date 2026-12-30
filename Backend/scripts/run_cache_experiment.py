#!/usr/bin/env python3
"""R6 独立受控 Prompt Cache 实验脚本：不修改 200 条正常集，核验真实前缀摘要与服务端缓存命中率。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import Settings
from tests.decision.adapters import LegacyDecisionAdapter


def _build_app_context(app_id: str, app_name: str, pages: list[tuple[str, str]]) -> dict[str, Any]:
    """为不同应用构造真实不同的业务上下文（页面、角色、模块），不向 Prompt 注入无关 appId。"""
    req_spec = {
        "app_info": {"name": app_name},
        "confirmation_status": "confirmed",
        "user_roles": [
            {"id": "admin", "name": "管理员"},
            {"id": "operator", "name": f"{app_name}操作员"},
        ],
        "feature_modules": [{"id": f"mod_{app_id}", "name": f"{app_name}核心模块"}],
        "pages": [{"pageId": pid, "name": pname} for pid, pname in pages],
        "business_flows": [{"id": f"flow_{app_id}", "name": f"{app_name}审批流"}],
    }
    product_plan = {
        "confirmation_status": "confirmed",
        "pages": [
            {
                "pageId": pid,
                "name": pname,
                "actions": [{"actionId": f"act_{pid}_view", "name": f"查询{pname}"}],
                "information_items": [{"itemId": f"info_{pid}_title", "name": f"{pname}摘要"}],
            }
            for pid, pname in pages
        ],
    }
    ui_designs = {
        "confirmation_status": "confirmed",
        "pages": [{"pageId": pid, "status": "confirmed"} for pid, _ in pages],
    }
    return {
        "appId": app_id,
        "appName": app_name,
        "requirementSpec": req_spec,
        "productPlan": product_plan,
        "uiDesigns": ui_designs,
        "technical_plan_exists": True,
        "requirement_spec": req_spec,
        "product_plan": product_plan,
        "endpoints": [{"endpointId": f"ep_{app_id}_list", "method": "GET", "path": f"/api/{app_id}/items", "name": f"{app_name}列表"}],
        "stage": "development",
        "authEnabled": True,
        "authorizationEnabled": True,
        "installedCapabilities": ["login", "authorization"],
        "existingPages": [pname for _, pname in pages],
    }


def build_controlled_cache_sequence() -> list[dict[str, Any]]:
    """构造严格受控的四组缓存实验序列（共 12 步，不混入 200 条正常基线）。"""
    app_a = _build_app_context("app_hr", "人事考勤系统", [("p_emp", "员工花名册"), ("p_leave", "请假单列表")])
    app_b = _build_app_context("app_wms", "智慧仓储系统", [("p_sku", "库存台账"), ("p_in", "入库单列表"), ("p_out", "出库单列表")])
    app_c = _build_app_context("app_crm", "客户关系平台", [("p_cust", "客户档案"), ("p_opp", "商机看板")])

    return [
        # 1) first：本实验序列首次请求（不宣称服务端冷缓存）
        {"id": "CACHE-01", "group": "first", "scene": "design_conversation", "app_id": "app_hr",
         "input": "把员工花名册的表头背景改成浅灰色", "context": app_a},
        # 2) fixed_prefix_new_input：连续使用同一应用上下文（预期请求固定前缀 SHA-256 一致），仅变换动态输入
        {"id": "CACHE-02", "group": "fixed_prefix_new_input", "scene": "design_conversation", "app_id": "app_hr",
         "input": "把请假单列表卡片圆角调大到 12px", "context": app_a},
        {"id": "CACHE-03", "group": "fixed_prefix_new_input", "scene": "design_conversation", "app_id": "app_hr",
         "input": "当前产品规划里有哪些页面？", "context": app_a},
        {"id": "CACHE-04", "group": "fixed_prefix_new_input", "scene": "design_conversation", "app_id": "app_hr",
         "input": "员工花名册增加按入职日期导出 Excel 操作", "context": app_a},
        # 3) switch_app：真实切换应用身份与完整业务上下文（App A -> App B -> App C）
        {"id": "CACHE-05", "group": "switch_app", "scene": "design_conversation", "app_id": "app_wms",
         "input": "把库存台账表格间距调宽一点", "context": app_b},
        {"id": "CACHE-06", "group": "switch_app", "scene": "design_conversation", "app_id": "app_crm",
         "input": "商机看板增加按预计成交金额排序", "context": app_c},
        {"id": "CACHE-07", "group": "switch_app", "scene": "design_conversation", "app_id": "app_hr",
         "input": "请假单列表增加撤销申请按钮", "context": app_a},
        # 4) interleaved_scene：同一应用下真实交替不同入口场景（design -> tp -> workbench -> design -> tp）
        {"id": "CACHE-08", "group": "interleaved_scene", "scene": "technical_planning", "app_id": "app_hr",
         "input": "给 /api/app_hr/items 增加 pageSize 参数", "context": app_a},
        {"id": "CACHE-09", "group": "interleaved_scene", "scene": "workbench", "app_id": "app_hr",
         "input": "修复员工花名册搜索框回车不触发查询的问题", "context": app_a},
        {"id": "CACHE-10", "group": "interleaved_scene", "scene": "design_conversation", "app_id": "app_hr",
         "input": "把员工花名册改成双列卡片", "context": app_a},
        {"id": "CACHE-11", "group": "interleaved_scene", "scene": "technical_planning", "app_id": "app_hr",
         "input": "当前技术规划有哪些接口？", "context": app_a},
        {"id": "CACHE-12", "group": "interleaved_scene", "scene": "workbench", "app_id": "app_hr",
         "input": "请假单列表在哪个前端文件里？", "context": app_a},
    ]


def _fmt_pct(val: float | None) -> str:
    """格式化百分比，缺失显示 N/A。"""
    return f"{val * 100:.2f}%" if val is not None else "N/A"


def main(argv: list[str] | None = None) -> int:
    """执行受控缓存补充实验并输出 cache_results.jsonl、metadata.json 与 cache_summary.md。"""
    parser = argparse.ArgumentParser(description="运行 R6 受控 Prompt Cache 补充实验。")
    parser.add_argument("--out", required=True, help="输出目录（必须为新目录）。")
    parser.add_argument("--live", action="store_true", help="使用本地真实模型配置执行实验。")
    args = parser.parse_args(argv)

    out_dir = Path(args.out)
    if out_dir.exists():
        raise SystemExit(f"输出目录已存在，请指定新目录: {out_dir}")

    sequence = build_controlled_cache_sequence()
    seq_digest = hashlib.sha256(
        json.dumps([{"id": x["id"], "group": x["group"], "scene": x["scene"], "app_id": x["app_id"], "input": x["input"]} for x in sequence], ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    adapter = LegacyDecisionAdapter()
    records: list[dict[str, Any]] = []
    for order_idx, step in enumerate(sequence, 1):
        exec_id = f"cache:{order_idx:02d}:{step['id']}"
        res = adapter.run_case(step, live=args.live, execution_id=exec_id)
        prefix_hashes = [a.request_prefix_sha256 for a in res.http_attempts if a.request_prefix_sha256]
        in_tok = sum(c.input_tokens for c in res.model_calls if isinstance(c.input_tokens, int))
        cached_tok = sum(c.cached_input_tokens for c in res.model_calls if isinstance(c.cached_input_tokens, int))
        has_cache_metric = any(
            isinstance(c.input_tokens, int) and isinstance(c.cached_input_tokens, int) for c in res.model_calls
        )
        records.append({
            "order": order_idx,
            "execution_id": exec_id,
            "case_id": step["id"],
            "group": step["group"],
            "scene": step["scene"],
            "app_id": step["app_id"],
            "skipped": res.skipped,
            "error": res.error,
            "wall_time_ms": res.wall_time_ms,
            "ttft_ms": res.ttft_ms,
            "logical_calls": len(res.model_calls),
            "http_attempts": len(res.http_attempts),
            "request_prefix_sha256": prefix_hashes[0] if prefix_hashes else None,
            "has_cache_metric": has_cache_metric,
            "input_tokens": in_tok if has_cache_metric else None,
            "cached_input_tokens": cached_tok if has_cache_metric else None,
            "hit_rate": round(cached_tok / in_tok, 4) if (has_cache_metric and in_tok > 0) else None,
        })

    # 核对固定前缀一致性与换应用前缀差异性。
    fixed_hashes = {r["request_prefix_sha256"] for r in records if r["group"] in {"first", "fixed_prefix_new_input"} and r["request_prefix_sha256"]}
    switch_hashes = {r["request_prefix_sha256"] for r in records if r["group"] == "switch_app" and r["request_prefix_sha256"]}
    prefix_verified = len(fixed_hashes) == 1 if fixed_hashes else False
    app_switch_prefix_distinct = len(switch_hashes) >= 2 if switch_hashes else False

    by_group: dict[str, dict[str, Any]] = {}
    for gname in ("first", "fixed_prefix_new_input", "switch_app", "interleaved_scene"):
        grows = [r for r in records if r["group"] == gname and not r["skipped"]]
        with_metric = [r for r in grows if r["has_cache_metric"]]
        sum_in = sum(int(r["input_tokens"]) for r in with_metric)
        sum_cached = sum(int(r["cached_input_tokens"]) for r in with_metric)
        by_group[gname] = {
            "steps": len(grows),
            "steps_with_cache_metric": len(with_metric),
            "coverage": round(len(with_metric) / len(grows), 4) if grows else None,
            "input_tokens": sum_in if with_metric else None,
            "cached_input_tokens": sum_cached if with_metric else None,
            "hit_rate": round(sum_cached / sum_in, 4) if (with_metric and sum_in > 0) else None,
        }

    settings = Settings.from_env() if args.live else None
    meta = {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "experiment_digest_sha256": seq_digest,
        "live": args.live,
        "model": {
            "provider": settings.model_provider if settings else None,
            "model_name": settings.model_name if settings else None,
            "transport": settings.model_transport if settings else None,
        },
        "controls_verified": {
            "fixed_prefix_identical": prefix_verified,
            "switch_app_prefix_distinct": app_switch_prefix_distinct,
            "first_note": "first 指本实验序列首次请求，不宣称服务端冷缓存或跨用户缓存隔离。",
        },
        "by_group": by_group,
    }

    lines = [
        "# R6 受控 Prompt Cache 补充实验报告",
        "",
        f"- **实验序列摘要 (SHA-256)**: `{seq_digest}` | **模式**: `{'live' if args.live else 'dry_skip'}`",
        f"- **固定前缀一致核验 (`first` + `fixed_prefix_new_input`)**: `{prefix_verified}`",
        f"- **换应用前缀差异核验 (`switch_app`)**: `{app_switch_prefix_distinct}`",
        "- **结论边界**: `first` 仅代表本实验序列首次请求，不宣称服务端冷缓存，也不主张跨用户命中或隔离结论。",
        "",
        "## 分组汇总（Σ缓存命中输入 Token ÷ Σ输入 Token）",
        "| 实验分组 | 样本数 | 服务端缓存覆盖率 | Input Tokens | Cached Input Tokens | 命中率 |",
        "|---|---|---|---|---|---|",
    ]
    for gname in ("first", "fixed_prefix_new_input", "switch_app", "interleaved_scene"):
        g = by_group[gname]
        lines.append(
            f"| `{gname}` | {g['steps']} | {_fmt_pct(g['coverage'])} | "
            f"{g['input_tokens']} | {g['cached_input_tokens']} | {_fmt_pct(g['hit_rate'])} |"
        )

    lines.extend([
        "",
        "## 逐序执行记录（仅记录前缀摘要，不保存敏感 Prompt 正文）",
        "| 序号 | ID | 分组 | 场景 | 应用 | 前缀摘要 (前12位) | Input | Cached | 命中率 | 耗时 (ms) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ])
    for r in records:
        ph = str(r["request_prefix_sha256"])[:12] if r["request_prefix_sha256"] else "null"
        lines.append(
            f"| {r['order']} | `{r['case_id']}` | `{r['group']}` | `{r['scene']}` | `{r['app_id']}` | "
            f"`{ph}` | {r['input_tokens']} | {r['cached_input_tokens']} | {_fmt_pct(r['hit_rate'])} | {r['wall_time_ms']} |"
        )
    lines.append("")

    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "cache_results.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )
    (out_dir / "cache_summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"Cache experiment complete -> {out_dir} | prefix_verified={prefix_verified} switch_distinct={app_switch_prefix_distinct}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

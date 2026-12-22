"""只通过 AG-UI 发送开发现场，不把展示记录写入 Graph 或任何持久化状态。"""

from __future__ import annotations

from typing import Any

from ag_ui.core import CustomEvent
from ag_ui.encoder import EventEncoder

DEVELOPMENT_PROCESS_EVENT = "development-process"
PROCESS_NODES = frozenset({"prepare_build_tasks", "build", "feature_verification"})


def development_process_frame(
    encoder: EventEncoder, *, run_id: str, node_name: str, attempt: int,
    state: dict[str, Any], progress: dict[str, Any] | None = None,
) -> str:
    """裁剪当前真实进度为临时事件；没有 progress 表示该次节点执行已退出。"""

    scope = state.get("build_execution_scope") or {}
    rows: list[dict[str, Any]] = []
    timing: dict[str, int] = {}
    summary = ""
    design = progress is not None and progress.get("type") == "frontend_implementation_design.progress"
    if design:
        rows = progress["rows"]
        summary = progress["summary"]
    elif progress is not None and node_name == "prepare_build_tasks":
        snapshot = progress.get("dag_generation") or {}
        counts = snapshot.get("summary") or {}
        summary = (
            f"DAG 已开始 · 生成进度：{counts.get('readyUnitCount', 0)} / {counts.get('unitCount', 0)} 组已就绪"
            f" · 已生成 {counts.get('candidateTaskCount', 0)} 项候选任务"
        )
        for unit in snapshot.get("units", [])[:200]:
            rows.append({
                "id": str(unit.get("id") or ""),
                "title": str(unit.get("displayName") or {
                    "frontend": "前端任务", "backend": "后端任务",
                    "database": "数据库任务", "authorization": "权限任务",
                }.get(unit.get("kind"), "开发任务"))[:300],
                "status": str(unit.get("status") or "pending"),
                "detail": f"已生成 {unit.get('candidateTaskCount', 0)} 项候选任务",
            })
    elif progress is not None and node_name == "feature_verification":
        # 只取内部核验节点生成的清单投影，不透传工具消息。
        report = progress["report"]
        rows = report["rows"]
        timing.update(elapsedMs=report["elapsedMs"], repairRound=report["repairRound"])
        done = sum(r["status"] in {"passed", "failed", "review", "conflict"} for r in rows)
        summary = f"已检查 {done} / {len(rows)} 项"
        if any(r["status"] == "repairing" for r in rows):
            summary = f"第 {report['repairRound']} 轮自动修复"
    elif progress is not None:
        tasks = (state.get("build_execution_slice") or {}).get("tasks", [])
        completed = sum(task.get("status") == "completed" for task in tasks)
        satisfied = sum(task.get("status") == "already_satisfied" for task in tasks)
        running = sum(task.get("status") == "running" for task in tasks)
        failed = sum(task.get("status") == "failed" for task in tasks)
        summary = f"已完成 {completed} / {len(tasks)} 项 · 执行中 {running} · 失败 {failed}"
        if satisfied:
            summary += f" · 已满足 {satisfied}"
        # 只发送执行中任务的安全工具活动，不附带源码、入参、工具结果或恢复材料。
        for task in tasks[:200]:
            activity = task.get("activeToolActivity") or {}
            rows.append({
                "id": str(task.get("id") or ""),
                "title": str(task.get("title") or task.get("description") or "开发任务")[:300],
                "owner": str(task.get("owner") or "")[:80],
                "unit_id": str(task.get("unit_id") or "")[:300],
                "status": str(task.get("status") or "pending"),
                "detail": str(activity.get("message") or "")[:500],
                "path": str(activity.get("path") or "")[:500],
            })
    return encoder.encode(CustomEvent(name=DEVELOPMENT_PROCESS_EVENT, value={
        "runId": run_id, "nodeName": node_name, "attempt": attempt,
        "status": "running" if progress is not None else "cleared",
        "scope": {key: scope[key] for key in ("type", "targetId", "apiContractId") if key in scope},
        "message": str((progress or {}).get("message") or "")[:500],
        "summary": summary, "rows": rows, **timing,
        **({"planningPhase": "frontend_design" if design else "dag"} if progress is not None and node_name == "prepare_build_tasks" else {}),
    }))

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
import hashlib
import hmac
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from threading import Lock, RLock

from app.services.build_task_plan_lifecycle import DraftIdentity
from app.services.planning_frozen import plain_json
from app.workspace.json_documents import write_json_atomic as _write_json_atomic
from app.workspace.spec_documents import workflow_artifact_root, workspace_root
from app.workspace.content_artifacts import pack_materials, expand_materials
from app.branding import WORKSPACE_ARTIFACT_DIR


def _artifact_workspace(path: Path) -> Path:
    """从当前正式资料路径确定其工作区，不允许引用解析越过产物根目录。"""
    return next(parent.parent for parent in path.resolve().parents if parent.name == str(WORKSPACE_ARTIFACT_DIR))


def write_json_atomic(path: Path, payload: Any) -> None:
    """DAG、Pending 和 Build Run 使用同一内容引用存储，并保持原子发布边界。"""
    _write_json_atomic(path, pack_materials(_artifact_workspace(path), payload))


_TASK_RUNTIME_FIELDS = {
    "status",
    "last_result_status",
    "failure_category",
    "failure_reason",
    "failure_detail",
    "acceptance_status",
    "acceptance_evidence",
    "business_acceptance_evidence",
    "business_acceptance_summary",
    # Markdown 同步结果由执行器产生，不属于用户确认的任务合同。
    "implementation_document",
    "scheduler",
    # 重试与修复关闭是执行审计，不应使已确认的计划摘要发生变化。
    "retry_count",
    "completed_by_repair",
    "repair_closed_at",
    "updated_by",
    "updated_at",
}
_SUMMARY_RUNTIME_FIELDS = {
    "pending",
    "running",
    "completed",
    "already_satisfied",
    "failed",
    "results",
}
PLANNING_PROVENANCE_SCHEMA_VERSION = "planning-provenance.v2"

# 同一后端进程内按规范化工作区隔离 Pending 写入与 Confirm 的读验写删，避免不同应用互相阻塞。
_PENDING_LIFECYCLE_LOCKS: dict[str, RLock] = {}
_PENDING_LIFECYCLE_LOCKS_GUARD = Lock()


def build_task_plan_lifecycle_lock(workspace: str | Path) -> RLock:
    """返回指定工作区共享的 Pending 生命周期可重入锁。"""

    key = _pending_lifecycle_workspace_key(workspace)
    with _PENDING_LIFECYCLE_LOCKS_GUARD:
        lock = _PENDING_LIFECYCLE_LOCKS.get(key)
        if lock is None:
            lock = RLock()
            _PENDING_LIFECYCLE_LOCKS[key] = lock
        return lock


def _pending_lifecycle_workspace_key(workspace: str | Path) -> str:
    """生成 Pending 生命周期锁使用的规范化绝对工作区键。"""

    return os.path.normcase(str(Path(workspace).expanduser().resolve(strict=False)))


def build_task_plan_json_path(state: dict[str, Any]) -> Path:
    """返回当前工作区唯一的 Build Task Plan JSON 路径，不接受旧 checkpoint 路径覆盖。"""

    return workflow_artifact_root(state) / "plans" / "build-task-plan.json"


def build_task_plan_pending_json_path(state: dict[str, Any]) -> Path:
    """返回当前工作区唯一的 Pending Build Task Plan JSON 路径。"""

    return (
        workflow_artifact_root(state)
        / "drafts"
        / "plans"
        / "build-task-plan.pending.json"
    )


def build_task_plan_sha256(build_task_plan: dict[str, Any]) -> str:
    """计算 Build DAG 的规划内容摘要，运行状态变化不视为计划漂移。"""

    return hashlib.sha256(
        json.dumps(
            _build_task_planning_projection(build_task_plan),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _build_task_planning_projection(
    build_task_plan: dict[str, Any],
) -> dict[str, Any]:
    """移除调度器运行字段，只保留 Build Run 必须锁定的规划合同。"""

    projected = deepcopy(build_task_plan)
    registry = projected.get("task_registry")
    if isinstance(registry, dict):
        projected["task_registry"] = {
            task_id: {
                key: value
                for key, value in task.items()
                if key not in _TASK_RUNTIME_FIELDS
            }
            if isinstance(task, dict)
            else task
            for task_id, task in registry.items()
        }
    summary = projected.get("summary")
    if isinstance(summary, dict):
        projected["summary"] = {
            key: value
            for key, value in summary.items()
            if key not in _SUMMARY_RUNTIME_FIELDS
        }
    projected.pop("last_update", None)
    return projected


def build_task_plan_draft_sha256(pending_plan: Mapping[str, Any]) -> str:
    """计算 PendingPlan 的 canonical SHA-256，并排除 draft_digest 自身字段。"""

    if not isinstance(pending_plan, Mapping):
        raise ValueError("PendingPlan 必须是 JSON object。")
    canonical = deepcopy(dict(pending_plan))
    identity = canonical.get("draft_identity")
    if isinstance(identity, Mapping):
        identity_without_self = deepcopy(dict(identity))
        identity_without_self.pop("draft_digest", None)
        canonical["draft_identity"] = identity_without_self
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _stable_task_registry_order(build_task_plan: Mapping[str, Any]) -> list[str]:
    """按 DAG 拓扑顺序返回完整 registry ID，并用 registry 顺序补齐防御性缺口。"""

    registry = build_task_plan.get("task_registry")
    if not isinstance(registry, Mapping):
        return []
    task_ids = {str(task_id) for task_id in registry}
    task_graph = build_task_plan.get("task_graph")
    topology = task_graph.get("topological_order") if isinstance(task_graph, Mapping) else None
    ordered: list[str] = []
    seen: set[str] = set()
    for raw_task_id in [
        *(topology if isinstance(topology, (list, tuple)) else []),
        *registry.keys(),
    ]:
        task_id = str(raw_task_id).strip()
        if task_id in task_ids and task_id not in seen:
            ordered.append(task_id)
            seen.add(task_id)
    return ordered


def _provenance_id_list(
    value: Any,
    field_name: str,
    *,
    require_json_array: bool = False,
) -> list[str]:
    """校验 provenance 的 Task ID 数组，拒绝字符串迭代和重复来源。"""

    if require_json_array and not isinstance(value, list):
        raise ValueError(f"PendingPlan 的 planning_provenance.{field_name} 必须是数组。")
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError(f"PendingPlan 的 planning_provenance.{field_name} 必须是数组。")
    values = list(value)
    if any(not isinstance(task_id, str) or not task_id.strip() for task_id in values):
        raise ValueError(
            f"PendingPlan 的 planning_provenance.{field_name} 必须是非空字符串。"
        )
    if len(set(values)) != len(values):
        raise ValueError(f"PendingPlan 的 planning_provenance.{field_name} 不能重复。")
    return values


def _ordered_subset(ordered_ids: Iterable[str], selected_ids: Iterable[str]) -> list[str]:
    """按照最终 DAG 顺序投影 provenance 子集，保证生成结果可复现。"""

    selected = set(selected_ids)
    return [task_id for task_id in ordered_ids if task_id in selected]


def build_planning_provenance(
    build_task_plan: Mapping[str, Any],
    retained_task_ids: Iterable[str],
    review_task_ids: Iterable[str],
    reused_task_ids: Iterable[str],
    platform_task_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """把 Assembly 已确定的用户与平台范围编译为 Pending provenance v2。"""

    ordered_task_ids = _stable_task_registry_order(build_task_plan)
    registry = build_task_plan.get("task_registry")
    registry_ids = {str(task_id) for task_id in registry} if isinstance(registry, Mapping) else set()
    if set(ordered_task_ids) != registry_ids:
        raise ValueError("BuildTaskPlan 的 task_graph.topological_order 与 task_registry 不一致。")
    retained_ids = set(_provenance_id_list(retained_task_ids, "retained_task_ids"))
    if not retained_ids <= registry_ids:
        missing = sorted(retained_ids - registry_ids)
        raise ValueError(
            "PendingPlan 的 planning_provenance retained_task_ids 包含不存在的 Task ID："
            + "、".join(missing)
            + "。"
        )
    new_task_ids = [task_id for task_id in ordered_task_ids if task_id not in retained_ids]
    review_ids = _provenance_id_list(review_task_ids, "review_task_ids")
    reused_ids = _provenance_id_list(reused_task_ids, "reused_task_ids")
    platform_ids = _provenance_id_list(platform_task_ids, "platform_task_ids")
    if not set(review_ids) <= registry_ids or not set(reused_ids) <= registry_ids or not set(platform_ids) <= registry_ids:
        missing = sorted((set(review_ids) | set(reused_ids) | set(platform_ids)) - registry_ids)
        raise ValueError(
            "PendingPlan 的 planning_provenance 包含不存在的 Task ID："
            + "、".join(missing)
            + "。"
        )
    if not set(reused_ids) <= retained_ids:
        raise ValueError("PendingPlan 的 planning_provenance.reused_task_ids 必须来自 retained Task。")
    if set(new_task_ids) & set(reused_ids):
        raise ValueError("PendingPlan 的 planning_provenance.new_task_ids 与 reused_task_ids 不能重叠。")
    if set(reused_ids) & set(platform_ids):
        raise ValueError("PendingPlan 的 planning_provenance.reused_task_ids 与 platform_task_ids 不能重叠。")
    if set(review_ids) & set(platform_ids):
        raise ValueError("PendingPlan 的 planning_provenance.review_task_ids 与 platform_task_ids 不能重叠。")
    pending_task_ids = set(new_task_ids) | set(reused_ids)
    if set(review_ids) | set(platform_ids) != pending_task_ids:
        raise ValueError(
            "PendingPlan 的 review_task_ids 与 platform_task_ids 必须准确覆盖全部 pending Task。"
        )
    return {
        "schema_version": PLANNING_PROVENANCE_SCHEMA_VERSION,
        "review_task_ids": _ordered_subset(ordered_task_ids, review_ids),
        "platform_task_ids": _ordered_subset(ordered_task_ids, platform_ids),
        "new_task_ids": new_task_ids,
        "reused_task_ids": _ordered_subset(ordered_task_ids, reused_ids),
    }


def validate_pending_planning_provenance(
    build_task_plan: Mapping[str, Any],
    planning_provenance: Any,
) -> dict[str, Any]:
    """校验 Pending-only provenance v2，并确保用户与平台两类范围覆盖全部 pending Task。"""

    if not isinstance(planning_provenance, Mapping):
        raise ValueError("PendingPlan 的 planning_provenance 必须是 JSON object。")
    unexpected = sorted(
        str(key)
        for key in planning_provenance
        if key not in {
            "schema_version",
            "review_task_ids",
            "platform_task_ids",
            "new_task_ids",
            "reused_task_ids",
        }
    )
    if unexpected:
        raise ValueError(
            "PendingPlan 的 planning_provenance 不允许额外来源字段："
            + "、".join(unexpected)
            + "。"
        )
    if planning_provenance.get("schema_version") != PLANNING_PROVENANCE_SCHEMA_VERSION:
        raise ValueError("PendingPlan 的 planning_provenance schema_version 无效。")
    review_task_ids = _provenance_id_list(
        planning_provenance.get("review_task_ids"),
        "review_task_ids",
        require_json_array=True,
    )
    new_task_ids = _provenance_id_list(
        planning_provenance.get("new_task_ids"),
        "new_task_ids",
        require_json_array=True,
    )
    reused_task_ids = _provenance_id_list(
        planning_provenance.get("reused_task_ids"),
        "reused_task_ids",
        require_json_array=True,
    )
    platform_task_ids = _provenance_id_list(
        planning_provenance.get("platform_task_ids"),
        "platform_task_ids",
        require_json_array=True,
    )
    registry = build_task_plan.get("task_registry")
    registry_ids = {str(task_id) for task_id in registry} if isinstance(registry, Mapping) else set()
    source_ids = set(review_task_ids) | set(platform_task_ids) | set(new_task_ids) | set(reused_task_ids)
    missing = sorted(source_ids - registry_ids)
    if missing:
        raise ValueError(
            "PendingPlan 的 planning_provenance 包含不存在的 Task ID："
            + "、".join(missing)
            + "。"
        )
    if set(new_task_ids) & set(reused_task_ids):
        raise ValueError("PendingPlan 的 planning_provenance.new_task_ids 与 reused_task_ids 不能重叠。")
    if set(platform_task_ids) & set(reused_task_ids):
        raise ValueError("PendingPlan 的 planning_provenance.platform_task_ids 必须来自 new_task_ids。")
    if not set(platform_task_ids) <= set(new_task_ids):
        raise ValueError("PendingPlan 的 planning_provenance.platform_task_ids 必须来自 new_task_ids。")
    if set(review_task_ids) & set(platform_task_ids):
        raise ValueError("PendingPlan 的 review_task_ids 与 platform_task_ids 不能重叠。")
    pending_task_ids = set(new_task_ids) | set(reused_task_ids)
    if set(review_task_ids) | set(platform_task_ids) != pending_task_ids:
        raise ValueError(
            "PendingPlan 的 review_task_ids 与 platform_task_ids 必须准确覆盖全部 pending Task。"
        )
    ordered_task_ids = _stable_task_registry_order(build_task_plan)
    return {
        "schema_version": PLANNING_PROVENANCE_SCHEMA_VERSION,
        "review_task_ids": _ordered_subset(ordered_task_ids, review_task_ids),
        "platform_task_ids": _ordered_subset(ordered_task_ids, platform_task_ids),
        "new_task_ids": _ordered_subset(ordered_task_ids, new_task_ids),
        "reused_task_ids": _ordered_subset(ordered_task_ids, reused_task_ids),
    }


def validate_pending_self_digest(pending_plan: Mapping[str, Any]) -> DraftIdentity:
    """验证 PendingPlan 的 DraftIdentity schema 与服务端重算摘要完全一致。"""

    if not isinstance(pending_plan, Mapping):
        raise ValueError("PendingPlan 必须是 JSON object。")
    identity = DraftIdentity.model_validate(pending_plan.get("draft_identity"))
    actual_digest = build_task_plan_draft_sha256(pending_plan)
    if not hmac.compare_digest(identity.draft_digest, actual_digest):
        raise ValueError("PendingPlan 的 draft_digest 与当前内容不匹配。")
    return identity


def build_run_task_plan_json_path(state: dict[str, Any], build_run_id: str) -> Path:
    """返回指定 Build Run 的只读任务计划副本路径。"""

    normalized_id = str(build_run_id or "").strip()
    if not re.fullmatch(r"build-[a-f0-9]{32}", normalized_id):
        raise ValueError("Build Run 标识无效，不能创建任务计划副本。")
    return workflow_artifact_root(state) / "plans" / "build-runs" / f"{normalized_id}.json"


def build_execution_record_path(state: dict[str, Any], execution_run_id: str) -> Path:
    """按 Workflow execution 身份定位 Build Run 绑定与内部进度记录。"""

    run_id = str(execution_run_id or "").strip()
    if not run_id:
        raise ValueError("Build execution 缺少 Run 身份。")
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
    return workflow_artifact_root(state) / "plans" / "build-runs" / f"execution-{digest}.json"


def load_build_execution_record(state: dict[str, Any], execution_run_id: str) -> dict[str, Any] | None:
    """读取指定 Workflow execution 的绑定；缺失与损坏分别处理。"""

    path = build_execution_record_path(state, execution_run_id)
    try:
        record = load_build_task_plan_json(path)
    except FileNotFoundError:
        return None
    if not isinstance(record, dict):
        raise ValueError("Build execution 绑定记录格式无效。")
    return record


def write_build_execution_record(state: dict[str, Any], record: dict[str, Any]) -> None:
    """在任务派发前原子提交绑定，随后原子更新同一记录中的调度进度。"""

    path = build_execution_record_path(state, str(record.get("execution_run_id") or ""))
    write_json_atomic(path, record)




def write_build_run_task_plan_json(
    state: dict[str, Any],
    *,
    build_run_id: str,
    build_task_plan: dict[str, Any],
) -> str:
    """持久化一次 Build Run 唯一使用的只读计划副本。"""

    path = build_run_task_plan_json_path(state, build_run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, build_task_plan)
    return str(path)


def repair_task_plan_json_path(state: dict[str, Any]) -> Path:
    existing_path = state.get("repair_task_plan_path")
    return (
        Path(existing_path)
        if existing_path
        else workflow_artifact_root(state) / "plans" / "repair-task-plan.json"
    )


def write_build_task_plan_json(
    state: dict[str, Any],
    build_task_plan: dict[str, Any],
) -> str:
    path = build_task_plan_json_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, build_task_plan)
    return str(path)


def write_build_task_plan_execution_state(
    state: dict[str, Any],
    runtime_build_task_plan: dict[str, Any],
) -> str:
    """把同一规划合同的任务运行状态回写到工作区权威 DAG。"""

    # 与 Pending 确认共用互斥锁，避免运行状态覆盖刚提升的正式计划。
    with build_task_plan_lifecycle_lock(workspace_root(state)):
        path = build_task_plan_json_path(state)
        persisted = load_build_task_plan_json(path)
        expected_sha256 = str(state.get("build_run_plan_sha256") or "").strip()
        if not expected_sha256:
            raise ValueError("当前 Build Run 缺少任务计划摘要，不能回写执行状态。")
        if build_task_plan_sha256(persisted) != expected_sha256:
            from app.services.build_plan_content import same_build_plan
            snapshot_path = build_run_task_plan_json_path(state, str(state.get("build_run_id") or ""))
            snapshot = load_build_task_plan_json(snapshot_path)
            if build_task_plan_sha256(snapshot) != expected_sha256 or not same_build_plan(snapshot, persisted):
                raise ValueError("工作区 Build Task Plan 已变化，不能覆盖新的规划内容。")

        persisted_registry = persisted.get("task_registry")
        runtime_registry = runtime_build_task_plan.get("task_registry")
        if not isinstance(persisted_registry, dict) or not isinstance(runtime_registry, dict):
            raise ValueError("Build Task Plan 缺少有效 task_registry，不能回写执行状态。")

        next_registry: dict[str, Any] = {}
        for task_id, persisted_task in persisted_registry.items():
            runtime_task = runtime_registry.get(task_id)
            if not isinstance(persisted_task, dict) or not isinstance(runtime_task, dict):
                next_registry[task_id] = persisted_task
                continue
            next_task = deepcopy(persisted_task)
            for field in _TASK_RUNTIME_FIELDS:
                if field in runtime_task:
                    next_task[field] = deepcopy(runtime_task[field])
                else:
                    next_task.pop(field, None)
            next_registry[task_id] = next_task

        statuses = [
            str(task.get("status") or "pending")
            for task in next_registry.values()
            if isinstance(task, dict)
        ]
        summary = (
            deepcopy(persisted.get("summary"))
            if isinstance(persisted.get("summary"), dict)
            else {}
        )
        summary.update(
            {
                "pending": statuses.count("pending"),
                "running": statuses.count("running"),
                "completed": statuses.count("completed")
                + statuses.count("already_satisfied"),
                "already_satisfied": statuses.count("already_satisfied"),
                "failed": statuses.count("failed"),
            }
        )
        runtime_results = runtime_build_task_plan.get("summary")
        if isinstance(runtime_results, dict) and "results" in runtime_results:
            summary["results"] = runtime_results["results"]

        persisted["task_registry"] = next_registry
        persisted["summary"] = summary
        persisted["last_update"] = {
            "stage": "build_scheduler",
            "updated_by": "build-scheduler",
            "build_run_id": str(state["build_run_id"]),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        write_json_atomic(path, persisted)
        return str(path)


def load_build_task_plan_json(path: str | Path) -> dict[str, Any]:
    """读取指定路径中的 Build Task Plan JSON。"""

    return expand_materials(_artifact_workspace(Path(path)), json.loads(Path(path).read_text(encoding="utf-8")))


def load_pending_build_task_plan(state: dict[str, Any]) -> dict[str, Any] | None:
    """读取独立 PendingPlan；文件不存在时返回空，损坏内容直接报错。"""

    path = build_task_plan_pending_json_path(state)
    try:
        plan = load_build_task_plan_json(path)
    except FileNotFoundError:
        return None
    if not isinstance(plan, dict):
        raise ValueError("build-task-plan.pending.json 必须是 JSON object。")
    return plan


def write_pending_build_task_plan_atomic(
    state: dict[str, Any],
    build_task_plan: dict[str, Any],
    *,
    owner_session_id: str | None,
    planning_run_id: str,
    workflow_run_id: str,
    base_confirmed_plan_digest: str | None,
    input_fingerprint: str,
    build_execution_scope: Mapping[str, Any],
    created_at: str,
    planning_provenance: Mapping[str, Any],
    frontend_design_markdown: str | None = None,
    frontend_design_binding: dict | None = None,
) -> str:
    """由后端元数据构造 DraftIdentity，并原子写入已验证的 PendingPlan。

    Root Scope 缺失时由服务端补齐；若 assembled Scope 与当前权威 Scope 不同则
    fail closed，保证 PendingPlan、DraftIdentity 和 PlanningRun 绑定同一 Scope。
    """

    if not isinstance(build_task_plan, dict):
        raise ValueError("PendingPlan 必须是 JSON object。")
    if "draft_identity" in build_task_plan:
        raise ValueError("assembled BuildTaskPlan 不得预置 draft_identity。")
    if "planning_provenance" in build_task_plan:
        raise ValueError("assembled BuildTaskPlan 不得预置 planning_provenance。")
    validated_provenance = validate_pending_planning_provenance(
        build_task_plan,
        planning_provenance,
    )
    task_graph = build_task_plan.get("task_graph")
    validation = task_graph.get("validation") if isinstance(task_graph, dict) else None
    if (
        build_task_plan.get("status") == "failed"
        or not isinstance(validation, dict)
        or validation.get("is_valid") is not True
    ):
        raise ValueError("只有通过 task_graph validation 的 BuildTaskPlan 才能写入 PendingPlan。")

    if not isinstance(build_execution_scope, Mapping):
        raise ValueError("服务端 authoritative build_execution_scope 必须是 JSON object。")
    authoritative_scope = deepcopy(plain_json(build_execution_scope))
    if "build_execution_scope" in build_task_plan:
        assembled_scope = build_task_plan["build_execution_scope"]
        if (
            not isinstance(assembled_scope, Mapping)
            or plain_json(assembled_scope) != authoritative_scope
        ):
            raise ValueError(
                "assembled BuildTaskPlan 的 build_execution_scope 与当前 PlanningRun 不一致，拒绝写入。"
            )

    pending_plan = deepcopy(build_task_plan)
    if frontend_design_binding is not None:
        pending_plan["frontend_design_binding"] = frontend_design_binding
    # 新 Pending 不携带旧 Formal lifecycle 或 Build runtime 的 root metadata。
    pending_plan.pop("confirmed_from", None)
    pending_plan.pop("last_update", None)
    pending_plan["build_execution_scope"] = authoritative_scope
    pending_plan["confirmation_status"] = "pending"
    pending_plan["confirmed_at"] = None
    # provenance 属于 Pending-only 的本轮来源事实，必须先写入再计算 Draft digest。
    pending_plan["planning_provenance"] = validated_provenance
    identity = DraftIdentity(
        owner_session_id=owner_session_id,
        planning_run_id=planning_run_id,
        workflow_run_id=workflow_run_id,
        draft_digest="0" * 64,
        base_confirmed_plan_digest=base_confirmed_plan_digest,
        input_fingerprint=input_fingerprint,
        build_execution_scope=authoritative_scope,
        created_at=created_at,
    )
    pending_plan["draft_identity"] = identity.model_dump(mode="json")
    identity = identity.model_copy(
        update={"draft_digest": build_task_plan_draft_sha256(pending_plan)}
    )
    pending_plan["draft_identity"] = identity.model_dump(mode="json")
    validate_pending_self_digest(pending_plan)

    path = build_task_plan_pending_json_path(state)
    from app.workspace.frontend_design_documents import (
        checked_pending_design, design_digest, read_design, write_pending_design_candidate,
    )

    root = workspace_root(state)
    with build_task_plan_lifecycle_lock(root):
        binding = pending_plan.get("frontend_design_binding")
        if frontend_design_markdown is not None:
            formal = read_design(root)
            if (not binding or binding.get("digest") != design_digest(frontend_design_markdown)
                    or binding.get("base_digest") != (design_digest(formal) if formal is not None else None)):
                raise ValueError("前端设计候选与待确认任务不匹配。")
            if binding.get("storage") == "content_addressed":
                write_pending_design_candidate(root, frontend_design_markdown, binding)
            # 已发布的固定路径草稿可继续审阅或重新生成，原文必须仍匹配其绑定。
            checked_pending_design(root, binding)
        elif binding:
            checked_pending_design(root, binding)
        write_json_atomic(path, pending_plan)
    return str(path)


def load_confirmed_build_task_plan(workspace_root: str | Path) -> dict[str, Any] | None:
    """只读正式路径中已确认且有效的当前 v4 DAG，缺失或不合格时返回空基线。"""

    path = build_task_plan_json_path({"workspace": str(workspace_root)})
    try:
        plan = load_build_task_plan_json(path)
    except FileNotFoundError:
        return None

    # 不读取 checkpoint 或 pending 文件，也不补齐状态；损坏 JSON 和其他读取错误直接上抛。
    if (
        not isinstance(plan, dict)
        or plan.get("confirmation_status") != "confirmed"
        or plan.get("schema_version") != "build-dag.v4"
        or plan.get("status") == "failed"
    ):
        return None
    unit_graph = plan.get("unit_graph")
    unit_validation = unit_graph.get("validation") if isinstance(unit_graph, dict) else None
    if (
        not isinstance(unit_validation, dict)
        or unit_validation.get("is_valid") is not True
        or unit_validation.get("errors")
    ):
        return None
    task_graph = plan.get("task_graph")
    validation = task_graph.get("validation") if isinstance(task_graph, dict) else None
    if not isinstance(validation, dict) or validation.get("is_valid") is not True:
        return None
    return plan


def write_repair_task_plan_json(
    state: dict[str, Any],
    repair_task_plan: dict[str, Any],
) -> str:
    path = repair_task_plan_json_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, repair_task_plan)
    return str(path)


def load_repair_task_plan_json(path: str | Path) -> dict[str, Any]:
    """读取当前修复计划并在后端解析所需的执行材料。"""
    return expand_materials(_artifact_workspace(Path(path)), json.loads(Path(path).read_text(encoding="utf-8")))

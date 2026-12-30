"""把产物节点的稳定结论写入现有 Lifecycle，不保存会话或执行绑定。"""

from pathlib import Path
from typing import Any, Literal

from app.domain.application_lifecycle import utc_now
from app.domain.development_artifacts import DevelopmentArtifactProgress, DevelopmentArtifactTarget
from app.services.application_lifecycle import (
    _application_lifecycle_lock, application_lifecycle_path, load_application_lifecycle,
    write_application_lifecycle,
)
from app.services.development_artifacts import artifact_progress, _target_from_execution_scope


def update_development_stage_status(
    workspace: str | Path, target: DevelopmentArtifactTarget | None, *,
    prerequisite_status: Literal["pending", "passed", "blocked", "failed"] | None = None,
    unit_test_status: Literal["pending", "completed", "skipped", "failed"] | None = None,
) -> None:
    """沿原原子写入器更新指定产物状态，其他产物和原完成证据全部保留。"""
    if target is None or target.type == "entity":
        return
    with _application_lifecycle_lock(application_lifecycle_path(workspace)):
        lifecycle = load_application_lifecycle(workspace)
        if lifecycle is None:
            return
        progress = artifact_progress(lifecycle.development_artifacts, target)
        if not isinstance(progress, DevelopmentArtifactProgress):
            return
        # 旧页面和接口未记录的步骤在读取时也会得到 pending，首次实际开始时需显式保存本轮的值。
        values = {key: value for key, value in (
            ("prerequisite_status", prerequisite_status), ("unit_test_status", unit_test_status),
        ) if value is not None and (getattr(progress, key) != value or key not in progress.model_fields_set)}
        # 旧接口首次独立重做时固定原完成来源。即使两项旧状态本来就是 pending，
        # 也不能在下一次打开详情时再次推断它仍随页面处于已完成状态。
        if (target.type == "endpoint" and unit_test_status == "pending"
                and progress.initial_development_status == "completed" and not progress.last_completed_build):
            from app.services.endpoint_completion import shared_endpoint_build
            try:
                previous = shared_endpoint_build(Path(workspace).resolve(), lifecycle.development_artifacts,
                                                 target.api_contract_id, target.endpoint_id, restarting=True)
            except (OSError, ValueError, KeyError, TypeError):
                previous = None
            if previous:
                values["last_completed_build"] = previous.progress.last_completed_build
        if not values:
            return
        if (target.type == "page" and unit_test_status == "pending" and not progress.last_completed_build
                and progress.initial_development_status == "completed" and progress.unit_test_status in {"completed", "skipped"}):
            from app.services.endpoint_completion import preserve_shared_endpoint_builds
            from app.services.legacy_page_restart import page_restart
            root = Path(workspace).resolve()
            if page_restart(root, target.page_id):
                preserve_shared_endpoint_builds(root, lifecycle.development_artifacts, target.page_id)
        for key, value in values.items():
            setattr(progress, key, value)
        updated = lifecycle.model_copy(update={"revision": lifecycle.revision + 1, "updated_at": utc_now()})
        write_application_lifecycle(workspace, updated, expected_revision=lifecycle.revision)


def reset_development_unit_test(workspace: str | Path, scope: dict[str, Any]) -> None:
    """用户明确重新生成任务时重置本产物单测，保留前置检查及首次完成事实。"""
    update_development_stage_status(workspace, _target_from_execution_scope(scope), unit_test_status="pending")


def record_development_node_status(
    workspace: str | Path, node_name: str, update: dict[str, Any], *,
    target: DevelopmentArtifactTarget | None = None,
) -> None:
    """复用真实节点结果记录通过、阻断、失败和跳过，绝不根据步骤位置补造完成。"""
    target = _target_from_execution_scope(update.get("build_execution_scope")) or target
    prerequisite_status = None
    unit_test_status = None
    status = update.get("status")
    if node_name in {"api_design_readiness_gate", "development_readiness_gate"}:
        readiness = update.get("api_design_readiness") or {}
        if status == "completed" and readiness.get("ready") is True:
            prerequisite_status = "passed"
        elif status == "requires_user_input" and readiness.get("ready") is False:
            prerequisite_status = "blocked"
        elif status == "failed":
            prerequisite_status = "failed"
    elif node_name in {"unit_test", "unit_test_repair"}:
        if status == "completed" and update.get("unit_test_gate_passed") is True:
            unit_test_status = "skipped" if update.get("unit_test_decision") == "skip" else "completed"
        elif status == "failed" or (update.get("unit_test_report") or {}).get("passed") is False:
            # 失败导致子检查自动跳过时，整体仍然是未通过，不能冒充正常跳过。
            unit_test_status = "failed"
    elif (node_name == "prepare_build_tasks" and status == "requires_user_input"
          and (update.get("clarification") or {}).get("mode") == "build_task_plan_confirmation"):
        unit_test_status = "pending"
    if prerequisite_status is not None or unit_test_status is not None:
        update_development_stage_status(workspace, target,
            prerequisite_status=prerequisite_status, unit_test_status=unit_test_status)

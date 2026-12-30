"""核实随页面完成的接口。共享执行记录不能作为接口独立重试的来源。"""

from dataclasses import dataclass
from pathlib import Path

from app.domain.development_artifacts import CompletedBuildReference, DevelopmentArtifactProgress, DevelopmentArtifacts
from app.services.build_scheduler import resolve_execution_slice
from app.services.development_completion_evidence import completed_endpoint_tasks
from app.services.legacy_page_restart import page_restart
from app.services.page_development_files import (
    OutlineFiles, _bound_build_plan, page_build_record, page_generation_candidates, page_pending_plan, page_scope,
)
from app.workspace.task_documents import (
    build_execution_record_path, build_run_task_plan_json_path, load_build_execution_record,
    load_confirmed_build_task_plan,
)


@dataclass(frozen=True)
class SharedEndpointBuild:
    """只给概览提供该接口实际完成的任务，不向调度器提供整页执行入口。"""

    record: dict
    plan: dict
    task_ids: set[str]
    progress: DevelopmentArtifactProgress


def _legacy_page(
    workspace: Path, artifacts: DevelopmentArtifacts, endpoint: DevelopmentArtifactProgress,
    contract_id: str, endpoint_id: str, outline: OutlineFiles | None,
) -> tuple[str, DevelopmentArtifactProgress] | None:
    """旧档案必须同时匹配最近完成的运行与线程，独立开发已有进度时不推断。"""
    identity = (endpoint.last_completed_run_id, endpoint.last_completed_thread_id)
    if (not all(identity) or endpoint.prerequisite_status != "pending" or endpoint.unit_test_status != "pending"
            or endpoint.change_status != "unchanged"):
        return None
    matches = [(key, item) for key, item in artifacts.pages.items()
               if (item.last_completed_run_id, item.last_completed_thread_id) == identity
               and item.initial_development_status == "completed" and item.last_completed_build is None
               and item.prerequisite_status == "passed" and item.unit_test_status in {"completed", "skipped"}]
    if len(matches) != 1:
        return None
    if (page_pending_plan(workspace, endpoint_id, contract_id, outline=outline)
            or page_generation_candidates(workspace, endpoint_id, contract_id, outline=outline)):
        return None
    formal = outline.formal if outline else load_confirmed_build_task_plan(workspace)
    if ((formal or {}).get("build_execution_scope") == page_scope(endpoint_id, contract_id)
            or page_build_record(workspace, endpoint_id, contract_id, outline=outline)):
        return None
    return matches[0]


def _verified_tasks(record: dict, plan: dict, page_id: str, contract_id: str, endpoint_id: str) -> set[str]:
    """必须是同一页面、同份计划、真实结束的 Build，且该接口的每项交付都已成功。"""
    scope = page_scope(page_id)
    progress = record.get("progress") or {}
    if (record.get("execution_stage") != "finalized" or not isinstance(progress, dict)
            or not isinstance(progress.get("build_summary"), dict)
            or progress["build_summary"].get("status") != "completed"
            or plan.get("confirmation_status") != "confirmed" or plan.get("build_execution_scope") != scope
            or record.get("build_execution_scope") != scope or progress.get("build_execution_scope") != scope
            or progress.get("build_run_id") != record.get("build_run_id")
            or progress.get("build_run_plan_sha256") != record.get("build_run_plan_sha256")):
        return set()
    tasks = progress.get("tasks") or []
    if (not isinstance(tasks, list) or not all(isinstance(task, dict) and task.get("id") for task in tasks)
            or len({task["id"] for task in tasks}) != len(tasks)):
        return set()
    selected = resolve_execution_slice(build_task_plan=plan, tasks=tasks, build_execution_scope=scope)
    return completed_endpoint_tasks(plan, tasks, selected["task_ids"]).get((contract_id, endpoint_id), set())


def shared_endpoint_build(workspace: Path, artifacts: DevelopmentArtifacts, contract_id: str,
                          endpoint_id: str, *, outline: OutlineFiles | None = None,
                          restarting: bool = False) -> SharedEndpointBuild | None:
    """优先按登记的执行身份读原计划；旧版只在证据充分时生成内存视图。"""
    endpoint = artifacts.endpoints.get(contract_id, {}).get(endpoint_id)
    if not endpoint or endpoint.initial_development_status != "completed":
        return None
    ref = endpoint.last_completed_build
    state = {"workspace": str(workspace)}
    if ref:
        if not ref.source_page_id or endpoint.unit_test_status not in {"skipped", "completed"}:
            return None
        page_id = ref.source_page_id
        for path in (build_execution_record_path(state, ref.execution_run_id),
                     build_run_task_plan_json_path(state, ref.build_run_id)):
            if path.resolve() != path or not path.is_file():
                raise ValueError("关联页面的构建记录缺失或路径无效。")
        record = load_build_execution_record(state, ref.execution_run_id)
        if (not record or record.get("execution_run_id") != ref.execution_run_id
                or record.get("build_run_id") != ref.build_run_id
                or record.get("build_run_plan_sha256") != ref.plan_sha256):
            raise ValueError("关联页面的执行记录与接口完成记录不一致。")
        plan = _bound_build_plan(workspace, record)
    else:
        # 接口明确独立重做后，即使旧页面记录后来恢复可读，也不再认领它的任务。
        if not restarting and page_restart(workspace, endpoint_id, contract_id):
            return None
        match = _legacy_page(workspace, artifacts, endpoint, contract_id, endpoint_id, outline)
        if not match:
            return None
        page_id, page = match
        saved = page_build_record(workspace, page_id, outline=outline)
        if not saved:
            return None
        record, plan = saved
        if not record.get("execution_run_id"):
            return None
        ref = CompletedBuildReference(
            buildRunId=record["build_run_id"], executionRunId=record["execution_run_id"],
            planSha256=record["build_run_plan_sha256"], sourcePageId=page_id,
        )
        endpoint = endpoint.model_copy(update={
            "last_completed_build": ref, "prerequisite_status": page.prerequisite_status,
            "unit_test_status": page.unit_test_status,
        })
    ids = _verified_tasks(record, plan, page_id, contract_id, endpoint_id)
    if not ids:
        raise ValueError("关联页面的构建记录无法证明此接口已完成。")
    return SharedEndpointBuild(record, plan, ids, endpoint)


def preserve_shared_endpoint_builds(workspace: Path, artifacts: DevelopmentArtifacts, page_id: str) -> None:
    """旧页面重做前，在同一次生命周期写入中保留已核验的接口任务归属和原单测结论。"""
    page = artifacts.pages[page_id]
    identity = (page.last_completed_run_id, page.last_completed_thread_id)
    if not all(identity):
        return
    targets = {(contract, key) for contract, items in artifacts.endpoints.items() for key, item in items.items()
               if not item.last_completed_build and (item.last_completed_run_id, item.last_completed_thread_id) == identity}
    files = OutlineFiles(workspace, {(None, page_id), *targets}, current_only=False)
    for contract, key in targets:
        try:
            shared = shared_endpoint_build(workspace, artifacts, contract, key, outline=files)
        except (OSError, ValueError, KeyError, TypeError):
            # 没有可靠的原执行时维持接口原状，不凭页面完成事实补写接口完成。
            continue
        ref = shared.progress.last_completed_build if shared else None
        if shared and ref and ref.source_page_id == page_id:
            artifacts.endpoints[contract][key] = shared.progress

"""旧页面或接口从头开发时隔离上一轮文件，保留正式计划基线、历史执行和共享接口凭据。"""

from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.development_artifacts import DevelopmentArtifacts
from app.services.stage_execution_artifacts import _read_result_object, _result_candidates
from app.workspace.endpoint_design_documents import endpoint_design_stem
from app.workspace.json_documents import write_json_atomic
from app.workspace.legacy_planning import legacy_product
from app.workspace.task_documents import build_task_plan_sha256


class PageRestart(BaseModel):
    """保存本目标替换的文件身份。接口沿用目标 ID 字段，另用分组区分同名接口。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    page_id: str = Field(min_length=1)
    api_contract_id: str | None = Field(default=None, min_length=1)
    build_run_ids: frozenset[str]
    plan_sha256: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    planning_run_id: str | None

    def replaces(self, plan: dict) -> bool:
        """只认新确认的本目标计划，同一份计划的执行字段更新不代表重新确认。"""
        from app.services.page_development_files import page_scope
        return (plan.get("build_execution_scope") != page_scope(self.page_id, self.api_contract_id)
                or build_task_plan_sha256(plan) == self.plan_sha256)


def untouched_page_steps(root: Path, artifacts: DevelopmentArtifacts) -> dict | None:
    """重存整个应用时，不把其他旧页面或接口缺失的步骤写成主动重置的 pending。"""
    steps = {"prerequisite_status", "unit_test_status"}
    absent = {key: steps - item.model_fields_set for key, item in artifacts.pages.items()
              if item.initial_development_status == "completed" and not steps <= item.model_fields_set}
    endpoints = {}
    for contract, items in artifacts.endpoints.items():
        missing = {key: steps - item.model_fields_set for key, item in items.items()
                   if item.initial_development_status == "completed" and not steps <= item.model_fields_set}
        if missing:
            endpoints[contract] = missing
    if not (absent or endpoints) or not legacy_product(root):
        return None
    return {"development_artifacts": {"pages": absent, "endpoints": endpoints}}


def _path(root: Path, page_id: str, api_contract_id: str | None) -> Path:
    """页面与接口分开存放，接口沿用正式映射的分组和接口复合摘要。"""
    name = (endpoint_design_stem(api_contract_id, page_id) + "-restart.json" if api_contract_id
            else "page-restart-" + sha256(page_id.encode("utf-8")).hexdigest() + ".json")
    path = root.resolve() / WORKSPACE_ARTIFACT_DIR / "plans/build-runs" / name
    if path.resolve() != path:
        raise ValueError("重新开发记录路径无效。")
    return path


def page_restart(root: Path, page_id: str, api_contract_id: str | None = None) -> PageRestart | None:
    """只有该页面或该分组下的接口明确发起新一轮时才排除旧成果。"""
    try:
        raw = _path(root, page_id, api_contract_id).read_bytes()
    except FileNotFoundError:
        return None
    saved = PageRestart.model_validate_json(raw)
    if saved.page_id != page_id or saved.api_contract_id != api_contract_id:
        raise ValueError("重新开发记录与当前开发目标不一致。")
    return saved


def start_legacy_page_round(root: Path, page_id: str, api_contract_id: str | None = None) -> None:
    """在已校验的重新生成入口记下旧文件身份，草稿和新执行仍使用原来的生命周期。"""
    from app.services.page_development_files import OutlineFiles, page_scope

    key = (api_contract_id, page_id)
    files = OutlineFiles(root, {key})
    if key not in files.legacy_targets:
        return
    formal = files.formal
    planning = files.planning or {}
    scope = page_scope(page_id, api_contract_id)
    # 复制工程后文件时间可能重新排序，不能只排除重开当时最新的那次 Build。
    path = _path(root, page_id, api_contract_id)
    previous = set()
    for source in _result_candidates(path.parent):
        if source.is_symlink():
            continue
        record = _read_result_object(source)
        if record and record.get("build_execution_scope") == scope and isinstance(record.get("build_run_id"), str):
            previous.add(record["build_run_id"])
    saved = PageRestart(
        page_id=page_id, api_contract_id=api_contract_id, build_run_ids=frozenset(previous),
        plan_sha256=build_task_plan_sha256(formal) if formal and formal.get("build_execution_scope") == scope else None,
        planning_run_id=planning.get("planning_run_id") if planning.get("build_execution_scope") == scope else None,
    )
    write_json_atomic(path, {**saved.model_dump(mode="json", exclude_defaults=True), "build_run_ids": sorted(previous)})

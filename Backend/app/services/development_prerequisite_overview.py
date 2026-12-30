"""按当前产物重读前置映射缺项，不读取会话或恢复执行。"""

from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.services.api_design import ApiDesignError, api_design_readiness
from app.services.managed_database_metadata import ManagedMetadataResourceBusyError
from app.services.template_reconcile.desired import is_frontend_only_workspace
from app.workspace.endpoint_design_documents import technical_plan_path
from app.workspace.plan_documents import load_project_plan_json

if TYPE_CHECKING:
    from app.services.page_development_files import OutlineFiles


def development_flow_overview(
    workspace: Path, overview: dict[str, Any], target_id: str, lifecycle: Any,
    api_contract_id: str | None = None, *, outline: "OutlineFiles | None" = None,
) -> dict[str, Any]:
    """将确定的映射缺项归回前置步骤，真实读取异常仍交给概览原错误区域。"""
    from app.services.legacy_page_flow import legacy_page_flow
    from app.services.page_development_files import OutlineFiles, page_development_flow

    readiness = None
    try:
        flow = page_development_flow(workspace, target_id, overview["progress"], lifecycle, api_contract_id,
                                    outline=outline)
    except ApiDesignError:
        readiness = _read_readiness(workspace, target_id, api_contract_id)
        if readiness["ready"]:
            raise
        # 这里只调整视图，不改写已有检查、任务、代码或完成事实。
        flow = {"stage": "prerequisites", "status": "blocked", "action": "generate"}
    if lifecycle:
        artifacts = lifecycle.development_artifacts
        progress = (artifacts.endpoints.get(api_contract_id, {}).get(target_id) if api_contract_id
                    else artifacts.pages.get(target_id))
        files = outline or OutlineFiles(workspace, {(api_contract_id, target_id)})
        flow = legacy_page_flow(files, target_id, progress, flow, api_contract_id)
    if readiness and flow["stage"] == "prerequisites":
        overview["prerequisites"] = {"designs": readiness["api_designs"]}
    return flow


def _read_readiness(workspace: Path, target_id: str, api_contract_id: str | None) -> dict[str, Any]:
    """按完整产物身份读取当前正式映射，不从错误文案推测业务状态。"""
    if is_frontend_only_workspace(workspace):
        # 纯前端模式不存在后端字段映射；禁止接口目标检查，页面目标直接视为就绪。
        if api_contract_id:
            raise ValueError("纯前端模式不支持后端接口前置检查。")
        return {"ready": True, "api_designs": [], "missing_api_designs": []}
    plan = load_project_plan_json(technical_plan_path(workspace))
    if not isinstance(plan, dict):
        raise ValueError("technical-plan.json 必须是对象。")
    return api_design_readiness(workspace, plan, target_type="endpoint" if api_contract_id else "page",
                                target_id=target_id, api_contract_id=api_contract_id)


def check_artifact_prerequisites(workspace_root: str, target_id: str, api_contract_id: str | None = None) -> None:
    """用户明确重新检测时只保存本次检查结论，不生成任务、不恢复或执行代码。"""
    from app.domain.development_artifacts import DevelopmentArtifactTarget
    from app.protocols.workflow.run_control import workflow_run_registry
    from app.services.development_stage_status import update_development_stage_status
    from app.services.page_artifact_overview import _document, _records

    workspace = Path(workspace_root).expanduser().resolve()
    if workflow_run_registry.workspace_active_runs(str(workspace)):
        raise ValueError("当前应用正在执行任务，请等待停止或完成后重新检测。")
    from app.services.development_change_snapshot import read_change_snapshot
    from app.services.development_deletion import is_deletion
    if is_deletion(read_change_snapshot(workspace) or {}, target_id, api_contract_id):
        raise ValueError("删除目标无需检查字段映射，请刷新应用产物。")
    if api_contract_id:
        from app.services.endpoint_artifact_overview import current_endpoint
        current_endpoint(workspace, api_contract_id, target_id)
    elif sum(page.get("pageId") == target_id
             for page in _records(_document(workspace, "specs/product.json").get("pages"), "pages")) != 1:
        raise ValueError("当前产品规划中没有唯一对应的页面。")
    readiness = _read_readiness(workspace, target_id, api_contract_id)
    target = (DevelopmentArtifactTarget(type="endpoint", apiContractId=api_contract_id, endpointId=target_id)
              if api_contract_id else DevelopmentArtifactTarget(type="page", pageId=target_id))
    update_development_stage_status(workspace, target,
                                   prerequisite_status="passed" if readiness["ready"] else "blocked")


def add_prerequisite_overview(
    workspace: Path, overview: dict[str, Any], target_id: str,
    api_contract_id: str | None = None,
) -> None:
    """为受阻的前置步骤重读当前映射，失败仅标记本区域且绝不改写检查结论。"""
    flow = overview.get("flow") or {}
    if flow.get("stage") != "prerequisites" or flow.get("status") not in {"blocked", "failed"}:
        return
    if "prerequisites" in overview:
        return
    try:
        readiness = _read_readiness(workspace, target_id, api_contract_id)
        # 这里只提供当前清单；即使映射已齐全，也必须等用户明确检测后才能继续开发。
        overview["prerequisites"] = {"designs": readiness["api_designs"]}
    except (OSError, ValueError, KeyError, TypeError, ManagedMetadataResourceBusyError) as exc:
        overview["issues"]["prerequisites"] = str(exc)

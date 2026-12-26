"""API 概览沿用页面开发的文件成果投影，不生成任务或恢复旧执行。"""

from pathlib import Path
from typing import Literal

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_lifecycle import load_application_lifecycle
from app.services.development_change_details import add_change_details
from app.services.page_artifact_overview import _document, _records
from app.services.page_artifact_tasks import page_tasks
from app.services.endpoint_completion import shared_endpoint_build
from app.services.development_prerequisite_overview import add_prerequisite_overview, development_flow_overview


def current_endpoint(workspace: Path, contract_id: str, endpoint_id: str, *,
                     contract_view: Literal["summary", "fields"] | None = None) -> dict:
    """仅从当前技术规划按完整分组与接口身份定位，拒绝不存在或重复的对象。"""
    plan = _document(workspace, "plans/technical-plan.json")
    matches = [(contract, endpoint)
               for contract in _records(plan.get("api_contracts"), "api_contracts")
               if contract.get("id") == contract_id
               for endpoint in _records(contract.get("endpoints"), "endpoints")
               if endpoint.get("id") == endpoint_id]
    if len(matches) != 1:
        raise ValueError("当前技术规划中没有唯一对应的接口，请刷新应用产物目录。")
    contract, endpoint = matches[0]
    result = {"apiContractId": contract_id, "endpointId": endpoint_id,
              "contractName": str(contract.get("name") or contract_id),
              "name": str(endpoint.get("name") or endpoint.get("summary") or endpoint_id),
              "method": str(endpoint.get("method") or ""), "path": str(endpoint.get("path") or ""),
              "summary": str(endpoint.get("summary") or "")}
    # 开发校验只核对接口身份，概览与契约对话则共用正式规划中的参数和叶子字段。
    if not contract_view:
        return result
    if plan.get("confirmation_status") != "confirmed":
        if contract_view == "fields":
            raise ValueError("技术规划尚未确认。")
        return {**result, "contractSummary": None}
    from app.services.api_design import endpoint_api_fields

    fields = endpoint_api_fields(contract, endpoint)
    authentication = endpoint.get("authentication") or contract.get("authentication")
    error_codes = endpoint.get("error_codes") or []
    if contract_view == "summary":
        result["contractSummary"] = {
            "authentication": authentication,
            "requestFieldCount": sum(field["side"] == "request" for field in fields),
            "responseFieldCount": sum(field["side"] == "response" for field in fields),
            "errorCodeCount": len(error_codes),
        }
    else:
        result.update({
            "authentication": authentication,
            "errorCodes": error_codes,
            "fields": [{key: field[key] for key in ("location", "path", "type", "required", "description")}
                       for field in fields],
        })
    return result


def endpoint_artifact_overview(workspace_root: str, contract_id: str, endpoint_id: str) -> dict:
    """独立读取接口定义、生命周期与文件成果，区域失败明确报告且保留其他内容。"""
    from app.services.template_reconcile.desired import is_frontend_only_workspace

    workspace = Path(workspace_root).expanduser().resolve()
    if not workspace.is_dir() or not (workspace / WORKSPACE_ARTIFACT_DIR).is_dir():
        raise ValueError("当前应用工作区不存在。")
    if is_frontend_only_workspace(workspace):
        raise ValueError("纯前端模式不支持独立后端接口开发概览，请在页面概览中查看关联外部 API 契约。")
    from app.services.development_deletion import deletion_overview
    if deletion := deletion_overview(workspace, endpoint_id, contract_id):
        return deletion
    overview = {"endpoint": current_endpoint(workspace, contract_id, endpoint_id, contract_view="summary"),
                "progress": None, "tasks": [], "files": [], "taskPlanAvailable": False, "issues": {}}
    lifecycle = None
    try:
        lifecycle = load_application_lifecycle(workspace)
        if lifecycle:
            progress = lifecycle.development_artifacts.endpoints.get(contract_id, {}).get(endpoint_id)
            overview["progress"] = progress.model_dump(by_alias=True, mode="json") if progress else None
            if lifecycle.development_artifacts.catalog_error:
                overview["issues"]["progress"] = lifecycle.development_artifacts.catalog_error
        else:
            overview["issues"]["progress"] = "尚无应用开发状态记录。"
    except (OSError, ValueError) as exc:
        overview["issues"]["progress"] = str(exc)
    try:
        shared = shared_endpoint_build(workspace, lifecycle.development_artifacts, contract_id, endpoint_id) if lifecycle else None
        if shared:
            overview["progress"] = shared.progress.model_dump(by_alias=True, mode="json")
        overview.update(page_tasks(workspace, endpoint_id, contract_id, shared=shared))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        overview["issues"]["tasks"] = str(exc)
    try:
        overview["flow"] = development_flow_overview(workspace, overview, endpoint_id, lifecycle, contract_id)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        overview["issues"]["flow"] = str(exc)
        overview["flow"] = {"stage": "planning", "status": "unavailable", "action": None}
    add_prerequisite_overview(workspace, overview, endpoint_id, contract_id)
    add_change_details(workspace, overview, endpoint_id, contract_id)
    return overview

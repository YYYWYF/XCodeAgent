"""按开发目录的完整产物身份批量读取步骤，不依赖当前浏览项。"""

from pathlib import Path

from app.services.application_lifecycle import load_application_lifecycle
from app.services.development_change_snapshot import read_change_snapshot
from app.services.development_deletion import deletion_flow, is_deletion
from app.services.development_prerequisite_overview import development_flow_overview
from app.services.endpoint_completion import shared_endpoint_build
from app.services.managed_database_metadata import ManagedMetadataResourceBusyError
from app.services.page_development_files import OutlineFiles
from app.services.template_reconcile.desired import is_frontend_only_workspace


def development_outline(workspace_root: str) -> list[dict]:
    """复用详情的步骤判定，只返回目录需要的字段，不读取会话或生成确认卡片。"""
    workspace = Path(workspace_root).expanduser().resolve()
    lifecycle = load_application_lifecycle(workspace)
    if not lifecycle:
        return []
    artifacts = lifecycle.development_artifacts
    targets = {(None, key): progress for key, progress in artifacts.pages.items()}
    if not is_frontend_only_workspace(workspace):
        targets.update({(contract, key): progress for contract, endpoints in artifacts.endpoints.items()
                        for key, progress in endpoints.items()})
    snapshot = read_change_snapshot(workspace) or {}
    normal = {pair for pair in targets if not is_deletion(snapshot, pair[1], pair[0])}
    files = OutlineFiles(workspace, normal) if normal else None
    items = []
    for (contract, key), progress in targets.items():
        target = {"apiContractId": contract, "endpointId": key} if contract else {"pageId": key}
        if (contract, key) not in normal:
            items.append({"target": target, "flow": deletion_flow(snapshot, progress)})
            continue
        overview = {"progress": progress.model_dump(by_alias=True, mode="json")}
        # 旧接口未单独记录步骤时，目录与详情使用同一套页面执行及接口任务验证。
        if (contract and progress.initial_development_status == "completed" and not progress.last_completed_build
                and progress.prerequisite_status == progress.unit_test_status == "pending"):
            try:
                shared = shared_endpoint_build(workspace, artifacts, contract, key, outline=files)
            except (OSError, ValueError, KeyError, TypeError):
                # 与详情一致，共享来源不可核实时仍展示该接口自己的当前步骤。
                shared = None
            if shared:
                overview["progress"] = shared.progress.model_dump(by_alias=True, mode="json")
        try:
            flow = development_flow_overview(workspace, overview, key, lifecycle, contract, outline=files)
        except (OSError, ValueError, KeyError, TypeError, ManagedMetadataResourceBusyError):
            # 与详情一致，单个产物的文件错误不应清空其他行的进度。
            flow = {"stage": "planning", "status": "unavailable", "action": None}
        items.append({"target": target, "flow": {field: flow[field] for field in
                      ("stage", "status", "action", "failureOrigin", "legacyProgress") if field in flow}})
    return items

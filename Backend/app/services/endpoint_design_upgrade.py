"""仅在实际开发通过前置检查、或新迭代技术规划确认后升级已确认的旧接口映射。"""

from collections.abc import Iterable
import logging
from pathlib import Path

from app.domain.api_design import EndpointApiDesign
from app.services.api_design import load_confirmed_endpoint_designs
from app.services.endpoint_design_carryover import read_endpoint_design_carryover
from app.services.managed_database_metadata import ManagedMetadataResourceBusyError
from app.workspace.endpoint_design_documents import endpoint_design_path, write_endpoint_design
from app.workspace.legacy_endpoint_designs import legacy_name, mapping_read_path
from app.workspace.technical_plan_documents import LOCK


def upgrade_endpoint_designs(workspace: str | Path, plan: dict, targets: Iterable[tuple[str, str]]) -> None:
    """逐项复核当前契约、来源和映射。只改存储表示，保留原确认时间、版本和依赖凭据。"""
    for contract, endpoint in set(targets):
        try:
            with LOCK:
                current = endpoint_design_path(workspace, contract, endpoint)
                source = mapping_read_path(current, contract, endpoint)
                if source == current:
                    continue
                original = source.read_bytes()
                # 使用开发门禁的全套校验，不凭旧文件的 confirmed 标志升级。
                designs = load_confirmed_endpoint_designs(
                    workspace, plan, endpoint_ids=[endpoint], api_contract_id=contract,
                )
                if len(designs) == 1:
                    write_endpoint_design(workspace, EndpointApiDesign.model_validate(designs[0]), upgrading=original)
        except (ValueError, OSError, ManagedMetadataResourceBusyError):
            # 旧文件仍可供重新检测或手动配置，单个接口不能使已确认的规划保存失败。
            logging.getLogger("uvicorn.error").info("保留旧版接口映射 %s/%s", contract, endpoint, exc_info=True)


def upgrade_inherited_designs(workspace: Path, plan: dict) -> None:
    """只处理新规划仍保留的交接接口，待删除项及已被新版替换的设计不再迁移。"""
    inherited = read_endpoint_design_carryover(workspace)
    if not inherited:
        return
    targets = ((group["id"], item["id"]) for group in plan.get("api_contracts", [])
               for item in group.get("endpoints", []) if item.get("_change_status") != "deleted"
               and group.get("_change_status") != "deleted" and legacy_name(group["id"], item["id"]) in inherited)
    upgrade_endpoint_designs(workspace, plan, targets)

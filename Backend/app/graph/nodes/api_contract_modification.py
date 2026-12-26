"""仅为开发阶段的接口契约对话补齐已确认的单接口上下文。"""

from pathlib import Path
from typing import Any

from app.graph.state import ProjectState


def is_api_contract_target(target: object) -> bool:
    """以服务端校验后的入口标记区分契约和接口实现。"""
    return isinstance(target, dict) and target.get("type") == "endpoint" and target.get("artifact") == "api-contract"


def api_contract_context(state: ProjectState) -> dict[str, Any]:
    """每次按会话的完整接口身份重读正式规划，不信任客户端提交的字段或名称。"""
    from app.services.endpoint_artifact_overview import current_endpoint

    target = state["change_target"]
    endpoint = current_endpoint(Path(state["workspace"]), target["apiContractId"], target["endpointId"],
                                contract_view="fields")
    return {**target, **endpoint}

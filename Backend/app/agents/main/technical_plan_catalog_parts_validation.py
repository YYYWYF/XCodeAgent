"""验证全局轻量身份、逐实体字段、逐 Contract 目录及逐页动作映射。"""

from copy import deepcopy
import re

from pydantic import Field

from app.agents.main.technical_plan_catalog_conflict import CatalogContractConflict
from app.agents.main.technical_plan_catalog_repair import CatalogBinding, validate_catalog_coverage
from app.agents.main.technical_plan_page_bindings import compile_page_bindings
from app.agents.main.technical_plan_generation_validation import (
    _StrictFragment, _Entity, _Endpoint, _check, _unique, validate_catalog, validate_page,
)
from app.agents.main.technical_plan_line_errors import RowIssue
from app.agents.main.technical_plan_language import validate_technical_plan_chinese_prose
from app.services.technical_plan_backend_scope import validate_backend_entity_scope


class EntityIdentity(_StrictFragment):
    """保存全局阶段确定的实体身份和直接从属实体。"""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    owned_entity_ids: list[str] = Field(default_factory=list)


class ContractIdentity(_StrictFragment):
    """固定业务能力、实体及页面归属，不在全局请求展开接口。"""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    entity_ids: list[str]
    base_path: str = Field(pattern=r"^/")
    page_ids: list[str] = Field(min_length=1)


class _Registry(_StrictFragment):
    """目录阶段只接收业务 Contract 分组。"""

    contracts: list[ContractIdentity]


class _BackendRegistry(_Registry):
    """同一模型响应共同确定建表实体、从属关系与业务 API 分组。"""

    entities: list[EntityIdentity]


class _Endpoints(_StrictFragment):
    """每个业务 Contract 只生成自己的精简接口条目。"""

    endpoints: list[_Endpoint] = Field(min_length=1)


def catalog_registry(catalog: dict) -> dict:
    """从已组装目录投射轻量身份，修复时不回灌全应用完整字段与映射。"""

    return {"entities": [EntityIdentity.model_validate({key: entity[key] for key in ("id", "name", "description")}).model_dump(exclude_unset=True)
        for entity in catalog["entities"]],
        "contracts": [{key: deepcopy(contract[key]) for key in ("id", "name", "entity_ids", "base_path", "page_ids")}
            for contract in catalog["contracts"]]}


def validate_backend_registry(value: dict, product: dict) -> dict:
    """在字段生成前拒绝孤立实体，并为原有分组联合修正保留完整目录身份。"""

    registry = _BackendRegistry.model_validate(value).model_dump()
    entities = registry["entities"]
    _unique([entity["id"] for entity in entities], "实体 ID")
    _check(validate_technical_plan_chinese_prose({"entities": entities}))
    _check(validate_backend_entity_scope(entities, registry["contracts"]))
    try:
        validate_registry({"contracts": registry["contracts"]}, product, entities=entities)
    except CatalogContractConflict as exc:
        raise CatalogContractConflict(str(exc), list(exc.contract_ids), exc.contracts, entities=entities) from exc
    return registry


def validate_registry(value: dict, product: dict, *, entities: list[dict]) -> dict:
    """检查已声明 Contract 的实体和页面引用，允许业务页面不使用接口。"""

    registry = _Registry.model_validate(value).model_dump()
    _unique([contract["id"] for contract in registry["contracts"]], "Contract ID")
    entity_ids = {entity["id"] for entity in entities}
    pages = {page["pageId"] for page in product.get("pages", [])}
    groups = {}
    for contract in registry["contracts"]:
        _unique(contract["entity_ids"], "Contract 实体引用")
        _unique(contract["page_ids"], "Contract 页面引用")
        if set(contract["entity_ids"]) - entity_ids or set(contract["page_ids"]) - pages:
            raise RowIssue("全局身份目录引用了未知实体或页面。", {"标识": contract["id"]}, title="接口分组")
        # 同一实体集合及同一路径边界不能仅因页面或读写用途拆为多个分组。
        signature = (tuple(sorted(contract["entity_ids"])), _route(contract["base_path"]))
        groups.setdefault(signature, []).append(contract)
    _check(validate_technical_plan_chinese_prose({"api_contracts": registry["contracts"]}))
    # 先完成整个响应的基础检查，避免无关名称错误阻塞只允许修改冲突组的联合片段。
    if any(not re.search(r"[\u3400-\u9fff]", contract["name"]) for contract in registry["contracts"]):
        raise ValueError("Contract 名称必须包含中文。")
    overlaps = [items for items in groups.values() if len(items) > 1]
    if overlaps:
        # 一次包含当前目录中所有确定重叠的分组，避免另一对只读冲突阻止本次联合修正。
        reasons = ["、".join(f"{item['name']}（{item['id']}）" for item in items)
            + f"使用相同实体及路径边界 {items[0]['base_path']}" for items in overlaps]
        raise CatalogContractConflict(
            "技术规划分组冲突：" + "；".join(reasons) + "。请合并同一业务主体；确属不同业务聚合时明确各自路径边界。",
            [item["id"] for items in overlaps for item in items], registry["contracts"],
        )
    return registry


def validate_entity_fields(value: dict, identity: dict) -> dict:
    """只允许补充指定实体的语义字段，枚举与中文说明沿用现有校验。"""

    if set(value) != {"fields"}:
        raise ValueError("实体字段阶段只能返回当前实体的字段表。")
    entity = _Entity.model_validate({**identity, "fields": value["fields"]}).model_dump(exclude_unset=True)
    validate_catalog({"entities": [entity], "contracts": [], "action_bindings": []}, {"pages": []})
    return {"fields": entity["fields"]}


def _route(path: str) -> str:
    """统一路径参数名称和末尾斜杠，按路由段判断接口归属与冲突。"""

    return re.sub(r"\{[^}]+\}", "{}", path).rstrip("/") or "/"


def _under_path(path: str, base: str) -> bool:
    """根路径包含全部接口，其他前缀必须在完整路径段边界匹配。"""

    return base == "/" or path == base or path.startswith(base + "/")


def _validate_endpoint_ownership(endpoints: list, identity: dict, registry: dict) -> None:
    """拒绝占用其他已冻结能力的接口命名空间或更具体的路由范围。"""

    current_id, base = identity["id"], _route(identity["base_path"])
    for endpoint in endpoints:
        endpoint_id, path = endpoint["id"], _route(endpoint["path"])
        named = [item for item in registry["contracts"] if endpoint_id.startswith(item["id"] + ".")]
        named_owner = max(named, key=lambda item: len(item["id"]), default=identity)
        routed = [item for item in registry["contracts"] if _under_path(path, _route(item["base_path"]))]
        route_depth = max((len(_route(item["base_path"])) for item in routed), default=0)
        route_owners = [item["id"] for item in routed if len(_route(item["base_path"])) == route_depth]
        if named_owner["id"] != current_id or not _under_path(path, base) or (
                route_owners and current_id not in route_owners):
            owners = list(dict.fromkeys([*([named_owner["id"]] if named_owner["id"] != current_id else []), *route_owners]))
            raise RowIssue(
                f"Contract {current_id} 接口目录越界：Endpoint {endpoint_id}（{endpoint['method']} {endpoint['path']}）"
                f"不属于当前能力；匹配的 Contract 为 {owners}。本次只生成 {current_id}、路径范围 {identity['base_path']} 的接口，"
                "其他能力的接口由对应 Contract 单独生成，不得复制或改名占用。", {"接口": endpoint_id, "方法": endpoint["method"]}, duplicate=len(endpoints) > 1 and named_owner["id"] != current_id,
            )


def _validate_endpoint_conflicts(endpoints: list, identity: dict, completed: list) -> None:
    """反馈具体冲突接口及双方归属，避免模型只收到无法定位的重复值提示。"""

    ids, routes = {}, {}
    contracts = [*completed, {**identity, "endpoints": endpoints}]
    for contract in contracts:
        for endpoint in contract["endpoints"]:
            endpoint_id = endpoint["id"]
            route = (endpoint["method"], _route(endpoint["path"]))
            owner = f"{contract['id']} 的 {endpoint_id}"
            if endpoint_id in ids:
                previous, label, previous_id = ids[endpoint_id]
                reason = f"技术规划 Endpoint ID 存在重复值：{endpoint_id} 同时出现在 {label} 和 {owner}；复用已有接口，不得重复声明。"
                if previous != contract["id"]:
                    raise CatalogContractConflict(reason, [previous, contract["id"]], contracts, endpoint_ids=(previous_id, endpoint_id))
                raise RowIssue(reason, {"接口": endpoint_id}, title="接口目录", duplicate=True)
            if route in routes:
                previous, label, previous_id = routes[route]
                reason = f"技术规划 Endpoint method/path 存在重复值：{route[0]} {route[1]} 同时出现在 {label} 和 {owner}；复用已有接口，不得通过改 ID 重复创建。"
                if previous != contract["id"]:
                    raise CatalogContractConflict(reason, [previous, contract["id"]], contracts, endpoint_ids=(previous_id, endpoint_id))
                raise CatalogContractConflict(reason, [contract["id"]], contracts, endpoint_ids=(previous_id, endpoint_id))
            ids[endpoint_id] = routes[route] = (contract["id"], owner, endpoint_id)


def validate_endpoint_directory(value: dict, *, identity: dict, entities: list, completed: list, product: dict, registry: dict) -> dict:
    """接口目录在缓存或复用前检查能力归属、跨 Contract 身份及规范化路由。"""

    part = _Endpoints.model_validate(value).model_dump()
    _validate_endpoint_conflicts(part["endpoints"], identity, completed)
    _validate_endpoint_ownership(part["endpoints"], identity, registry)
    candidate = {"entities": entities, "contracts": [*completed, {**identity, **part}], "action_bindings": []}
    # 此阶段尚未生成动作映射，只检查全部已完成接口的全局身份和引用。
    validate_catalog(candidate, {"pages": [{"pageId": page["pageId"], "actions": []} for page in product.get("pages", [])]})
    return part


def validate_page_bindings(value: dict, *, page: dict, catalog: dict) -> dict:
    """逐页校验已填写业务槽位及接口引用，允许省略本地实现的动作。"""

    if set(value) != {"action_bindings"} or not isinstance(value["action_bindings"], list):
        raise ValueError("页面映射阶段只能返回当前页面的接口映射表。")
    bindings = [CatalogBinding.model_validate(binding).model_dump() for binding in value["action_bindings"]]
    # 普通业务动作不能在技术规划阶段扩展成产品未确认的步骤；给下一轮可执行的修复路径。
    direct = {action["actionId"]: action for action in page.get("actions", [])
        if action.get("behavior", {}).get("type") == "business"}
    for binding in bindings:
        action = direct.get(binding["actionId"]) if binding["pageId"] == page["pageId"] else None
        if action and binding["stepId"] is not None:
            raise RowIssue(
                f"目录业务覆盖包含未知或重复 action/step：{(binding['pageId'], binding['actionId'], binding['stepId'])}。"
                f"已确认动作 {binding['actionId']} 是普通 business，步骤列必须留空，不得虚构步骤。"
                f"完整业务结果为：{action['behavior'].get('expectedResult', action.get('description', ''))}。"
                "如只是刷新多个已有读取，选择主体的主要接口，其余读取另起一行，操作和步骤留空，写明刷新时机。"
                "只修正当前动作映射，不能丢弃部分业务结果或修改产品动作。",
                {"操作": binding["actionId"], "步骤": binding["stepId"]},
            )
    validate_catalog_coverage({**catalog, "action_bindings": bindings}, {"pages": [page]})
    # 在映射片段的重试预算内发现不合法的调用时机，避免错误进入目录缓存。
    endpoints = {ep["id"]: ep for contract in catalog["contracts"] for ep in contract["endpoints"]}
    compiled = compile_page_bindings(page, bindings, endpoints)
    validate_page({"pages": [compiled]}, page, catalog["contracts"])
    return {"action_bindings": bindings}

"""分段生成并校验全局目录，成功后原子发布完整目录。"""

from copy import deepcopy
from graphlib import CycleError, TopologicalSorter

from app.agents.main.technical_plan_catalog_conflict import CatalogContractConflict
from app.agents.main.technical_plan_catalog_markdown import parse_endpoints, parse_fields, parse_registry
from app.agents.main.technical_plan_catalog_joint_repair import endpoint_fragment_key, repair_contract_conflict
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_page_bindings import parse_page_bindings
from app.agents.main.technical_plan_contract_budget import fragment_digest
from app.agents.main.technical_plan_catalog_parts_prompts import (
    bindings_prompt, endpoints_prompt, entity_prompt, registry_prompt,
)
from app.agents.main.technical_plan_catalog_parts_validation import (
    validate_backend_registry, validate_endpoint_directory, validate_entity_fields, validate_page_bindings,
)
from app.agents.main.technical_plan_generation_validation import validate_catalog


def _entity_generation_order(entities_by_id: dict[str, dict]) -> list[str]:
    """按从属实体先于主体的顺序生成字段，保留环路外的依赖。"""

    dependencies = {
        entity_id: [owned_id for owned_id in dict.fromkeys(entity["owned_entity_ids"]) if owned_id in entities_by_id]
        for entity_id, entity in entities_by_id.items()
    }
    while True:
        try:
            return list(TopologicalSorter(dependencies).static_order())
        except CycleError as exc:
            # 模型给出环路时，只解除环内的一条等待关系，其他依赖继续参与排序。
            cycle = exc.args[1]
            dependencies[cycle[-1]].remove(cycle[-2])


def generate_catalog(requirement: dict, *, cache: dict, fragment, publish) -> dict:
    """联合决定后端实体和 API 范围，其余按实体、Contract 和页面局部生成并复用。"""

    if "catalog" in cache:
        return deepcopy(cache["catalog"])
    product = requirement["confirmed_product_plan"]
    prefix = "catalog-part:" + fragment_digest({"initial": True}) + ":"
    frozen = deepcopy(requirement)
    registry_key = prefix + "registry"
    try:
        # 当前候选也须执行分组校验，不能因先前已保存就跳过本轮冲突处理。
        if registry_key in cache:
            validate_backend_registry({k: v for k, v in cache[registry_key].items() if k != "_source"}, product)
        registry = fragment(registry_key, registry_prompt(frozen),
            lambda value: validate_backend_registry(value, product), label="后端实体与 API 联合目录", parse=parse_registry, context={"directory": True})
    except CatalogContractConflict as exc:
        registry = repair_contract_conflict(frozen, {"entities": exc.entities, "contracts": exc.contracts}, exc,
            entities=exc.entities, completed=[], prefix=prefix, registry_key=registry_key,
            cache=cache, fragment=fragment, publish=publish, with_endpoints=False)
    entity_identities = registry["entities"]
    entity_registry_digest = fragment_digest(entity_identities)
    entities_by_id = {entity["id"]: entity for entity in entity_identities}
    generated_entities = {}
    for entity_id in _entity_generation_order(entities_by_id):
        registered_entity = entities_by_id[entity_id]
        # 从属关系仅用于字段生成上下文，完整目录使用正式实体身份。
        identity = {key: registered_entity[key] for key in ("id", "name", "description")}
        owned_entities = [
            generated_entities[owned_id]
            for owned_id in dict.fromkeys(registered_entity["owned_entity_ids"])
            if owned_id in generated_entities
        ]
        fragment_inputs = {"identity": identity, "registry": entity_registry_digest}
        if owned_entities:
            fragment_inputs["owned_fields"] = fragment_digest(owned_entities)
        key = prefix + "entity:" + fragment_digest(fragment_inputs)
        fields = fragment(key, entity_prompt(frozen, registry, registered_entity, owned_entities=owned_entities),
            lambda value, identity=identity: validate_entity_fields(value, identity), label=f"「{identity['name']}」实体字段", parse=parse_fields)
        generated_entities[entity_id] = {**identity, **fields}
    # 对外目录沿用 registry 顺序，生成顺序只用于准备当前实体的上下文。
    entities = [generated_entities[entity_id] for entity_id in entities_by_id]
    contracts, repair_counts = [], {}
    index = 0
    while index < len(registry["contracts"]):
        identity = registry["contracts"][index]
        key = endpoint_fragment_key(prefix, identity, entities, contracts)
        original = ""
        try:
            if key in cache:
                try:
                    # fragment 命中缓存不会再调校验器，必须先复验当前候选。
                    validate_endpoint_directory({"endpoints": cache[key]["endpoints"]}, identity=identity, entities=entities, completed=contracts, product=product, registry=registry)
                except CatalogContractConflict:
                    # 跨分组冲突保留双方候选，交给联合处理，不能仅删除当前一侧。
                    raise
                except ValueError as exc:
                    # 重新校验仍然只允许修正原稿中的错误行，不向模型重新索取接口目录。
                    original = cache[key].get("_source")
                    if not original:
                        raise PlanningFragmentFailed(key, 0, f"缺少接口目录原稿，无法定位。{exc}") from exc
            endpoints = fragment(key, endpoints_prompt(frozen, identity, entities, contracts, registry=registry),
                lambda value, identity=identity: validate_endpoint_directory(value, identity=identity, entities=entities, completed=contracts, product=product, registry=registry),
                label=f"「{identity['name']}」接口目录", parse=parse_endpoints, context={"directory": True, "original": original})
        except CatalogContractConflict as exc:
            exc.source = getattr(exc, "source", "") or cache.get(key, {}).get("_source", "")
            pair = tuple(sorted(exc.contract_ids))
            repair_counts[pair] = repair_counts.get(pair, 0) + 1
            if repair_counts[pair] > 3:
                raise PlanningFragmentFailed(key, 3, f"冲突分组联合修正后再次冲突：{exc}") from exc
            registry = repair_contract_conflict(frozen, registry, exc, entities=entities, completed=contracts,
                prefix=prefix, registry_key=registry_key, cache=cache, fragment=fragment, publish=publish, with_endpoints=True)
            # 原子更新已重算已完成接口的缓存键，重读目录只会复验，不重放有效模型调用。
            contracts, index = [], 0
            continue
        contracts.append({**identity, **endpoints})
        index += 1
    catalog = {"entities": entities, "contracts": contracts, "action_bindings": []}
    # 无按钮的页面也可能有首屏查询。仅在本页没有候选接口时直接保留空依赖。
    mapped_pages = {pid for contract in contracts for pid in contract["page_ids"]}
    for page in product.get("pages", []):
        if page["pageId"] not in mapped_pages:
            continue
        key = prefix + "bindings:" + fragment_digest({"page": page, "contracts": contracts})
        bindings = fragment(key, bindings_prompt(frozen, page, catalog),
            lambda value, page=page: validate_page_bindings(value, page=page, catalog=catalog),
            label=f"「{page['name']}」页面接口与调用时机",
            context={"page_id": page["pageId"], "endpoints": [
                (ep["id"], ep["name"]) for group in contracts for ep in group["endpoints"]
                if page["pageId"] in group["page_ids"] or ep["method"] == "GET"]},
            parse=lambda text, page=page: parse_page_bindings(text, page["pageId"]))
        catalog["action_bindings"].extend(bindings["action_bindings"])
    validated = validate_catalog(catalog, product)
    published = {**cache, "catalog": validated}
    publish({key: value for key, value in published.items() if not key.startswith("catalog-part:")})
    return deepcopy(validated)

"""校验技术规划的建表实体与业务 API 是否属于同一后端范围。"""


def validate_backend_entity_scope(entities: list[dict], contracts: list[dict]) -> list[str]:
    """拒绝没有 API 使用的建表实体，不替模型补接口或静默删除实体。"""

    entity_ids = {
        identity for entity in entities
        if isinstance(identity := entity.get("id"), str) and identity
    }
    referenced: set[str] = set()
    for contract in contracts:
        ids = contract.get("entity_ids")
        # 联合目录还未展开 Endpoint；完整候选中的空接口壳不能证明实体被实际使用。
        if isinstance(ids, list) and ("endpoints" not in contract or contract["endpoints"]):
            referenced.update(entity_id for entity_id in ids if isinstance(entity_id, str))
    orphaned = sorted(entity_ids - referenced)
    if not orphaned:
        return []
    return [
        "TechnicalPlan 存在没有业务 API 使用的建表实体：" + "、".join(orphaned)
        + "。请根据已确认需求联合决定实体与 API；纯前端功能不生成实体，"
        "没有后端需求时 entities 和 api_contracts 必须同时为空，禁止为保留实体补造 CRUD。"
    ]

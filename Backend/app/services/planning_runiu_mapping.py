"""将计划阶段的孺牛接口契约转换为开发阶段共用的字段映射。"""

import re

from app.services.api_design import _endpoint_field_snapshot, endpoint_field_nodes


def requires_runiu(product: dict, items: list[dict]) -> bool:
    """根据已确认的孺牛动作和清单的页面操作绑定确定所需来源。"""
    marked = {(item["pageId"], item["actionId"]) for item in product.get("external_integrations", [])
              if item.get("system") == "runiu" and item.get("required") is True}
    # 组合操作只在唯一业务步骤时自动限定来源，多步骤由用户或选源模型按用途选择。
    single_step = {(page["pageId"], action["actionId"]) for page in product.get("pages", [])
                   for action in page.get("actions", []) if
                   sum(step.get("type") == "business" for step in (action.get("behavior") or {}).get("steps", [])) == 1}
    return any((item["pageId"], binding["actionId"]) in marked
               and (not binding.get("stepId") or (item["pageId"], binding["actionId"]) in single_step)
               for item in items for binding in item.get("bindings", []))


def _field_key(path: str) -> str:
    """比较原始字段名与应用小驼峰名，保留路径层级。"""
    return re.sub(r"[_-]", "", path).casefold()


def _matching_field(path: str, fields: list[dict]) -> dict:
    """只接受唯一同义命名字段，遇到缺项或歧义时交回契约审阅。"""
    matches = [field for field in fields if _field_key(field["path"]) == _field_key(path)]
    if len(matches) != 1:
        raise ValueError(f"孺牛字段「{path}」缺少唯一对应字段，请返回 API 契约调整字段名。")
    return matches[0]


def runiu_mapping_draft(group: dict, endpoint: dict, resource: dict) -> dict:
    """按真实来源字段推导一一绑定，保留孺牛原始 Key 和正式接口类型。"""
    nodes = endpoint_field_nodes(group, endpoint)
    request = [field for field in nodes if field["side"] == "request"]
    response = [field for field in nodes if field["side"] == "response"]
    binding = {"sourceType": "external_api", **{
        key: resource[key] for key in ("sourceId", "directoryId", "operationId")
    }}
    source_fields = resource["fields"]

    def external(field: dict) -> dict:
        """生成现有字段映射校验器使用的上游引用。"""
        return {**binding, **{key: field[key] for key in ("section", "path", "type")}}

    inputs = [
        {"externalField": external(field), "right": {
            "kind": "endpoint", "endpointField": _endpoint_field_snapshot(_matching_field(field["path"], request)),
        }}
        for field in source_fields if field["section"] == "request_body"
    ]
    keys = {(field["right"]["endpointField"]["location"], field["right"]["endpointField"]["path"]) for field in inputs}
    if not inputs or len(keys) != len(inputs):
        raise ValueError("孺牛请求字段必须与不同的应用入参一一对应，请检查接口契约。")
    upstream_response = [field for field in source_fields if field["section"] == "response_body"]
    outputs = [
        {"endpointField": _endpoint_field_snapshot(field), "mappingType": "source_mapping",
         "processingType": "direct", "sourceFields": [external(_matching_field(field["path"], upstream_response))]}
        for field in response
    ]
    return {"sourceBinding": binding, "externalApiBindings": inputs, "fieldMappings": outputs}


def planning_runiu_drafts(plan: dict, inputs: dict, resources: list[dict]) -> list[tuple[dict, dict, dict]]:
    """只为直接选择孺牛 API 的正式候选生成映射，跨页面复用同一接口。"""
    if not any(resource.get("runiuRelatedKey") for resource in resources):
        return []
    selected = {item["name"] for item, source in zip(inputs["items"], inputs["sources"], strict=True)
                if source["kind"] == "external"}
    by_name = {name: resource for resource in resources if resource.get("runiuRelatedKey")
               for name in resource["apis"] if name in selected}
    return [(group, endpoint, runiu_mapping_draft(group, endpoint, by_name[endpoint["name"]]))
            for group in plan["api_contracts"] if group.get("_change_status") != "deleted"
            for endpoint in group["endpoints"]
            if endpoint.get("_change_status") != "deleted" and endpoint["name"] in by_name]


def validated_runiu_designs(workspace: str, plan: dict, inputs: dict, resources: list[dict]) -> list[dict]:
    """正式发布前沿用开发阶段的来源、类型及完整性校验。"""
    from app.services.api_design import _validate_design

    return [{"apiContractId": group["id"], "endpointId": endpoint["id"], "endpointContract": endpoint, **_validate_design(
        workspace, plan, group, endpoint, endpoint_field_nodes(group, endpoint), draft,
    )} for group, endpoint, draft in planning_runiu_drafts(plan, inputs, resources)]

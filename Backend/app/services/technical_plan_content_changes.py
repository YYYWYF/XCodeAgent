"""技术规划变更后的全局结构与引用不变量，不解析自然语言或执行内容合并。"""

from __future__ import annotations

from typing import Any

from app.services.technical_plan_changeset import revision_document
from app.services.technical_plan_backend_scope import validate_backend_entity_scope
from app.services.technical_plan_logical_patch import item_identity


def technical_plan_revision_binding_errors(before: dict, after: dict, product: dict, *,
                                           generation_repair: bool = False) -> list[str]:
    """保留接口合并后仍在产品范围内的后端业务动作，禁止隐式降为本地实现。"""

    from app.services.page_implementation_contract import expected_business_action_implementations

    errors = []
    # 用户主动修订可以整体移除后端。自动纠错没有删除所有已有业务调用的授权。
    if not generation_repair and not after.get("api_contracts"):
        return errors
    for page in product.get("pages") or []:
        if page.get("_change_status") == "deleted":
            continue
        page_id = page.get("pageId")
        expected = expected_business_action_implementations(page)

        def implementations(plan: dict) -> dict:
            """只读取当前存活页面的业务接口映射，不把展示墓碑作为有效实现。"""

            source = next((item for item in plan.get("pages", []) if item.get("pageId") == page_id), {})
            return {item.get("actionId"): item for item in (source.get("references") or {}).get("action_implementations", [])}

        old, new = implementations(before), implementations(after)
        for action_id, required_steps in expected.items():
            previous, current = old.get(action_id, {}), new.get(action_id, {})
            if required_steps is None and previous.get("endpointId") and not current.get("endpointId"):
                errors.append(f"页面 {page_id} 的业务动作 {action_id} 原先调用后端接口，不能删除其实现后降为本地操作；请改绑存活接口。")
            previous_steps = {step.get("stepId") for step in previous.get("stepBindings", []) if step.get("endpointId")}
            current_steps = {step.get("stepId") for step in current.get("stepBindings", []) if step.get("endpointId")}
            missing_steps = (previous_steps & (required_steps or set())) - current_steps
            if missing_steps:
                errors.append(f"页面 {page_id} 的业务动作 {action_id} 不能丢失已有后端业务步骤：{'、'.join(sorted(missing_steps))}。")
    return errors


def technical_plan_content_errors(
    plan: dict[str, Any],
    product_plan: dict[str, Any] | None = None,
    *,
    frontend_only: bool = False,
) -> list[str]:
    """统一检查所有技术节点的身份、数组结构及引用闭合，失败不补回删除内容。"""

    errors: list[str] = []
    try:
        document = revision_document(plan)
    except KeyError as exc:
        return [f"TechnicalPlan 缺少必需段：{exc.args[0]}。"]
    architecture = document["architecture"]
    expected_keys = {"frontend"} if frontend_only else {"frontend", "backend", "data"}
    if not isinstance(architecture, dict) or set(architecture) != expected_keys:
        if frontend_only:
            errors.append("纯前端模式 TechnicalPlan architecture 必须且只能包含 frontend。")
        else:
            errors.append("TechnicalPlan architecture 必须且只能包含 frontend/backend/data。")
    elif any(not isinstance(value, str) or not value.strip() for value in architecture.values()):
        errors.append("TechnicalPlan architecture 说明必须是非空字符串。")

    def rows(value: Any, owner: str, identity: str | None = None) -> list[dict[str, Any]]:
        """校验对象数组及稳定身份唯一性，避免归一化过滤隐藏非法输入。"""

        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            errors.append(f"{owner} 必须是对象数组。")
            return []
        identities = [item.get(identity) if identity else item_identity(item) for item in value]
        if any(not isinstance(key, str) or not key.strip() for key in identities):
            errors.append(f"{owner} 的稳定身份必须为非空字符串。")
        elif len(set(identities)) != len(identities):
            errors.append(f"{owner} 的稳定身份重复。")
        return value

    entities = rows(document["entities"], "entities", "id")
    fields = {}
    for entity in entities:
        identity = entity.get("id")
        entity_fields = rows(entity.get("fields"), f"entities/{identity}/fields", "name")
        fields[str(identity)] = {str(field.get("name")) for field in entity_fields}
    contracts = rows(document["api_contracts"], "api_contracts", "id")
    if frontend_only:
        # 纯前端模式无本地后端与数据库，禁止在修订或生成时引入数据库实体或关联实体引用。
        if entities:
            errors.append("纯前端模式 TechnicalPlan 不得包含实体定义（entities 必须为空）。")
        for contract in contracts:
            if contract.get("entity_ids"):
                errors.append(
                    f"纯前端模式接口分组「{contract.get('id') or 'unknown'}」不得关联实体（entity_ids 必须为空）。"
                )
    # 首次生成、正式修订及确认统一检查后端范围，不补接口或静默清理孤立实体。
    errors.extend(validate_backend_entity_scope(entities, contracts))
    endpoints: set[str] = set()
    routes: set[tuple[str, str]] = set()

    def schema_references(value: Any, definitions: dict, owner: str) -> None:
        """只遍历实际 Schema 子节点，示例和默认值不被误当作引用或平台字段。"""

        if not isinstance(value, dict):
            return
        ref = value.get("$ref")
        if ref is not None and (not isinstance(ref, str) or ref.split("/")[-1] not in definitions):
            errors.append(f"{owner} 引用了未知 Schema：{ref}。")
        field_ref = value.get("entity_field_ref")
        if field_ref is not None:
            target = str(field_ref).split(".", 1)
            if len(target) != 2 or target[1] not in fields.get(target[0], set()):
                errors.append(f"{owner} 引用了不存在的实体字段：{field_ref}。请显式清理或解除该引用。")
        properties = value.get("properties")
        required = value.get("required")
        if isinstance(properties, dict) and isinstance(required, list) and set(required) - properties.keys():
            errors.append(f"{owner} 的 required 引用了不存在的属性。")
        for key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
            children = value.get(key)
            if isinstance(children, dict):
                for name, child in children.items():
                    schema_references(child, definitions, owner + "/" + name)
        for key in ("items", "allOf", "anyOf", "oneOf", "prefixItems", "not", "if", "then", "else", "additionalProperties", "contains"):
            child = value.get(key)
            for node in child if isinstance(child, list) else [child]:
                schema_references(node, definitions, owner + "/" + key)

    for contract in contracts:
        owner = f"api_contracts/{contract.get('id')}"
        definitions = contract.get("schemas")
        if not isinstance(definitions, dict) or any(not isinstance(value, dict) for value in definitions.values()):
            errors.append(f"{owner}/schemas 必须是 Schema 对象表。")
            definitions = {}
        for name, schema in definitions.items():
            schema_references(schema, definitions, owner + "/schemas/" + name)
        for endpoint in rows(contract.get("endpoints"), owner + "/endpoints", "id"):
            endpoint_id = str(endpoint.get("id"))
            if endpoint_id in endpoints:
                errors.append(f"Endpoint ID 重复：{endpoint_id}。")
            endpoints.add(endpoint_id)
            route = (str(endpoint.get("method")), str(endpoint.get("path")))
            if route in routes:
                errors.append(f"Endpoint 方法与路径重复：{route[0]} {route[1]}。")
            routes.add(route)
            if "parameters" in endpoint:
                for parameter in rows(endpoint["parameters"], owner + "/endpoints/" + endpoint_id + "/parameters"):
                    schema_references(parameter.get("schema"), definitions, owner + "/parameters")

    pages = rows(document["pages"], "pages", "pageId")
    if isinstance(product_plan, dict):
        confirmed_ids = {page.get("pageId") for page in product_plan.get("pages") or []
                         if isinstance(page, dict) and page.get("_change_status") != "deleted"}
        if {page.get("pageId") for page in pages} != confirmed_ids:
            errors.append("技术页面范围必须与已确认 ProductPlan 一致；页面增删或产品动作变更请进入上游正式修订。")
    for page in pages:
        owner = f"pages/{page.get('pageId')}"
        references = page.get("references")
        if not isinstance(references, dict):
            errors.append(f"{owner}/references 必须是对象。")
            continue
        for key in ("endpoint_dependencies", "action_implementations"):
            if key not in references:
                continue
            for binding in rows(references[key], owner + "/references/" + key):
                targets = [binding.get("endpoint_id"), binding.get("endpointId")]
                if "stepBindings" in binding:
                    targets += [step.get("endpointId") for step in rows(binding["stepBindings"], owner + "/stepBindings", "stepId")]
                for target in targets:
                    if target and target not in endpoints:
                        errors.append(f"{owner} 引用了不存在的 Endpoint：{target}。请显式清理或替换该引用。")
    return errors

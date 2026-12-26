"""基于 Java/XML AST 的后端分层业务契约检查。"""

from __future__ import annotations

import re
from typing import Any

from app.services.business_acceptance_verifiers.common import verification_result
from app.services.business_acceptance_verifiers.java_inspection_support import (
    _dict_items,
    _dict_value,
    _external_api_implemented,
    _controller_routes,
    _has_annotation,
    _inspect_or_block,
    _method_matches_operation,
    _name_has_suffix,
    _operation_present,
    _type_has_suffix,
)


def _java_name_candidates(value: Any) -> set[str]:
    """把外部参数名转换为 Java 中常见的原名与 lowerCamelCase 候选。"""

    text = str(value or "").strip()
    if not text:
        return set()
    parts = [part for part in re.split(r"[^A-Za-z0-9_$]+", text) if part]
    camel = parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])
    return {text, camel}


def _contract_name_present(model: Any, value: Any) -> bool:
    """判断请求参数名是否真实出现在 Java 标识符或字符串字面量中。"""

    candidates = _java_name_candidates(value)
    return bool(candidates & (model.identifiers | model.literals))


def _configuration_key_present(model: Any, value: Any) -> bool:
    """识别配置键原文及 Spring ${配置键} 占位符字面量。"""

    key = str(value or "").strip()
    if not key:
        return False
    return key in model.identifiers or any(
        literal == key or f"${{{key}}}" in literal
        for literal in model.literals
    )


def _source_path_segments(value: Any) -> set[str]:
    """提取响应路径中的可执行 Java 标识符，并过滤根数组产生的空段。"""

    return {
        cleaned
        for segment in str(value or "").split(".")
        if (cleaned := segment.replace("[]", "").strip())
    }


def verify_repository_source(files: dict[str, str], expected: dict[str, Any]) -> dict[str, Any]:
    """通过 AST 验证 Repository/Mapper 类型、操作方法和列绑定。"""

    model = _inspect_or_block(files)
    if isinstance(model, dict):
        return model
    repositories = [item for item in model.types if _type_has_suffix(item, "Repository", "Mapper")]
    if not repositories and "mapper" not in model.xml_tags:
        return verification_result("failed", "未找到 Repository 或 Mapper 类型。")
    methods = [method for item in repositories for method in item.methods]
    available = (
        model.identifiers
        | model.literals
        | {field.name for item in repositories for field in item.fields}
        | {identifier for method in methods for identifier in method.identifiers}
    )
    errors: list[str] = []
    operations = _dict_items(expected.get("operations"))
    for operation in operations:
        endpoint_id = str(operation.get("endpoint_id") or "")
        for field in _dict_value(operation.get("selector")).get("fields") or []:
            if str(field) not in available:
                errors.append(f"Repository 缺少 selector 字段 {field}（{endpoint_id}）。")
        operation_kind = str(operation.get("operation_kind") or "").casefold()
        if operation_kind == "composition":
            if not methods:
                errors.append(f"编排缺少数据库访问方法（{endpoint_id}）。")
        elif operation_kind and not _operation_present(methods, model, operation_kind):
            errors.append(f"Repository 缺少 {operation_kind} 操作方法（{endpoint_id}）。")
    for entity in _dict_items(expected.get("entities")):
        for binding in _dict_items(entity.get("database_bindings")):
            column = str(binding.get("table_column") or "")
            if column and column not in available:
                errors.append(f"Repository 缺少表列引用 {column}。")
    if errors:
        return verification_result("failed", "；".join(errors), facts={"operation_count": len(operations)})
    return verification_result(
        "passed",
        "已通过 AST 验证 Repository/Mapper 方法和数据库绑定。",
        facts={"operation_count": len(operations)},
    )


def _composition_dependencies(service, names: set[str]) -> set[str]:
    """沿本接口入口和类内辅助方法追踪依赖，不借用同模块其他接口的调用证据。"""
    pending = set(names)
    visited = set()
    fields = {field.name: field.type_name for field in service.fields}
    dependencies = set()
    while pending:
        name = pending.pop()
        visited.add(name)
        for method in service.methods:
            if method.name != name:
                continue
            for call in method.calls:
                if call.object_name in {"", "this"} and call.method not in visited:
                    pending.add(call.method)
                elif (target := call.object_name.removeprefix("this.")) in fields:
                    dependencies.add(fields[target])
    return dependencies


def verify_application_service_source(files: dict[str, str], expected: dict[str, Any]) -> dict[str, Any]:
    """通过 AST 验证 ApplicationService 的 Repository 委托和事务入口。"""

    model = _inspect_or_block(files)
    if isinstance(model, dict):
        return model
    services = [item for item in model.types if _type_has_suffix(item, "Service", "ServiceImpl")]
    if not services:
        return verification_result("failed", "未找到 ApplicationService 类型。")
    operations = _dict_items(expected.get("operations"))
    errors: list[str] = []
    # 编排入口使用获批文件计划的签名，允许 Service 内部委托辅助方法执行不同分支。
    for operation in operations:
        if operation.get("operation_kind") != "composition":
            continue
        names = set(operation.get("service_methods", ()))
        entries = [service for service in services if any(method.name in names for method in service.methods)]
        if not entries:
            errors.append(f"未找到计划中的业务编排入口（{operation.get('endpoint_id')}）。")
            continue
        dependencies = set().union(*(_composition_dependencies(service, names) for service in entries))
        for required, suffixes in (("requires_repository", ("Repository", "Mapper")),
                                   ("requires_upstream", ("Client", "Gateway", "Adapter"))):
            if operation.get(required) and not any(_name_has_suffix(name, *suffixes) for name in dependencies):
                errors.append(f"业务编排缺少 {'/'.join(suffixes)} 调用（{operation.get('endpoint_id')}）。")
    mapped_operations = [item for item in operations if item.get("operation_kind") != "composition"]
    for service in services:
        repository_fields = {
            field.name for field in service.fields if _name_has_suffix(field.type_name, "Repository", "Mapper")
        }
        requires_repository = any(operation.get("requires_repository") is True for operation in mapped_operations)
        if requires_repository and not repository_fields:
            errors.append(f"ApplicationService {service.name} 未声明 Repository/Mapper 依赖。")
            continue
        for operation in mapped_operations:
            operation_kind = str(operation.get("operation_kind") or "").casefold()
            candidates = [method for method in service.methods if _method_matches_operation(method.name, operation_kind)]
            if not candidates:
                errors.append(f"ApplicationService 缺少 {operation_kind} 操作入口（{operation.get('endpoint_id')}）。")
                continue
            method = candidates[0]
            if operation.get("transaction_required") is True and not _has_annotation(method.annotations, "Transactional"):
                errors.append(f"操作 {operation.get('endpoint_id')} 缺少 @Transactional。")
            for field in _dict_value(operation.get("selector")).get("fields") or []:
                if str(field) not in method.identifiers:
                    errors.append(f"操作 {operation.get('endpoint_id')} 缺少 selector 字段 {field}。")
            if repository_fields and not any(call.object_name in repository_fields for call in method.calls):
                errors.append(f"操作 {operation.get('endpoint_id')} 未调用 Repository/Mapper。")
        for description in _dict_items(expected.get("business_descriptions")):
            description_methods = [
                method
                for method in service.methods
                if _behavior_token_present(method.identifiers, description.get("path"))
            ]
            if not description_methods:
                errors.append(
                    f"ApplicationService 未体现业务说明字段 {description.get('path') or description.get('mapping_id')}。"
                )
                continue
    if errors:
        return verification_result("failed", "；".join(errors), facts={"operation_count": len(operations)})
    return verification_result(
        "passed",
        "已通过 AST 验证 ApplicationService 的 Repository 委托和操作语义。",
        facts={"operation_count": len(operations)},
    )


def verify_endpoint_source(
    files: dict[str, str], expected: dict[str, Any], *, context_path: str = "", routes_only: bool = False,
) -> dict[str, Any]:
    """总是核对 Controller 完整路由，按需再检查 DTO、返回值和 Service 委托。"""

    model = _inspect_or_block(files)
    if isinstance(model, dict):
        return model
    controllers = [item for item in model.types
                   if _type_has_suffix(item, "Controller", "Resource", "Endpoint", "Handler")
                   or any(a.name in {"RestController", "Controller"} for a in item.annotations)]
    if not controllers:
        return verification_result("failed", "未找到 Controller/Resource 类型。")
    routes = _controller_routes(controllers, context_path)
    actual = [f"{method} {path}" for method, path in routes]
    endpoints = _dict_items(expected.get("endpoints"))
    if not endpoints:
        return verification_result("blocked", "缺少待核对的后端接口方法和路径。")
    route_errors: list[str] = []
    errors: list[str] = []
    checked: list[dict[str, str]] = []
    for endpoint in endpoints:
        method = str(endpoint.get("method") or "GET").upper()
        path = str(endpoint.get("path") or "")
        matched = routes.get((method, path), [])
        if len(matched) != 1:
            route_errors.append(f"Controller {'缺少' if not matched else '重复声明'} {method} {path} 的 Spring Mapping")
            continue
        checked.append({"endpoint_id": str(endpoint.get("endpoint_id") or ""), "method": method, "path": path})
        if routes_only:
            continue
        controller, handler = matched[0]
        request_ref = str(endpoint.get("request_schema_ref") or "")
        if request_ref and not any(parameter.annotations for parameter in handler.parameters):
            errors.append(f"Controller 缺少请求 DTO/参数绑定（{endpoint.get('endpoint_id')}）。")
        response_name = str(endpoint.get("response_schema_ref") or "").rsplit("/", 1)[-1]
        if response_name and response_name not in handler.return_type and "ResponseEntity" not in handler.return_type:
            errors.append(f"Controller 缺少响应 DTO（{endpoint.get('endpoint_id')}）。")
        service_fields = {
            field.name for field in controller.fields if _name_has_suffix(field.type_name, "Service", "ServiceImpl")
        }
        repository_fields = [
            field for field in controller.fields if _name_has_suffix(field.type_name, "Repository", "Mapper")
        ]
        if not service_fields or not any(call.object_name in service_fields for call in handler.calls):
            errors.append(f"Controller 未委托 ApplicationService（{endpoint.get('endpoint_id')}）。")
        if repository_fields:
            errors.append("Controller 直接访问 Repository/Mapper，越过 ApplicationService。")
        for description in _dict_items(expected.get("business_descriptions")):
            if str(description.get("endpoint_id") or "") != str(endpoint.get("endpoint_id") or ""):
                continue
            if not _behavior_token_present(handler.identifiers, description.get("path")):
                errors.append(
                    f"Controller 未绑定业务说明字段 {description.get('path') or description.get('mapping_id')}。"
                )
    facts = {"endpoints": checked, "context_path": context_path, "actual_routes": actual}
    if route_errors:
        route_errors.append("实际路由：" + ("、".join(actual) or "未识别到静态映射"))
        return verification_result("failed", "。".join(route_errors), facts=facts, observations=errors)
    if errors:
        return verification_result("failed", "；".join(errors), facts=facts)
    return verification_result(
        "passed",
        "已核对 Controller 请求方法和完整路径。" if routes_only else "已通过 AST 验证 Controller method/path、DTO 和 Service 委托。",
        facts=facts,
    )


def _behavior_token_present(identifiers: set[str], value: Any) -> bool:
    """判断业务处理字段路径的末级标识是否出现在 Java 方法证据中。"""

    token = str(value or "").strip().replace("[]", "").split(".")[-1]
    return bool(token and token in identifiers)


def verify_external_client_source(files: dict[str, str], expected: dict[str, Any]) -> dict[str, Any]:
    """通过 AST 验证外部 API Client 的连接配置、method/path 和调用事实。"""

    model = _inspect_or_block({path: text for path, text in files.items() if path.endswith(".java")})
    if isinstance(model, dict):
        return model
    clients = [item for item in model.types if _type_has_suffix(item, "Client", "Gateway", "Adapter")]
    errors: list[str] = []
    for api in _dict_items(expected.get("external_apis")):
        info = _dict_value(api.get("api_info"))
        method = str(info.get("method") or "GET").upper()
        path = str(info.get("path") or "")
        matched = any(_external_api_implemented(client, method, path) for client in clients)
        if not matched:
            errors.append(f"外部 API Client 缺少 {method} {path} 的 HTTP 调用声明。")
        config_key = str(info.get("base_url_config_key") or "").strip()
        if config_key and not _configuration_key_present(model, config_key):
            errors.append(f"外部 API Client 未读取 Base URL 配置键 {config_key}。")
        for parameter in _dict_items(info.get("parameters")):
            parameter_name = str(parameter.get("name") or "").strip()
            if parameter_name and not _contract_name_present(model, parameter_name):
                errors.append(f"外部 API Client 未实现请求参数 {parameter_name}。")
    if any(_name_has_suffix(field.type_name, "Repository", "Mapper") for item in clients for field in item.fields):
        errors.append("外部 API Client 不得引入持久化 Repository/Mapper。")
    if errors:
        return verification_result("failed", "；".join(errors))
    return verification_result(
        "passed",
        "已通过 AST 验证外部 API Client method/path，且未引入持久化层。",
        facts={"api_count": len(_dict_items(expected.get("external_apis")))},
    )


def verify_external_mapping_source(files: dict[str, str], expected: dict[str, Any]) -> dict[str, Any]:
    """通过 AST 验证 API 设计中外部字段到内部语义字段的同方法映射。"""

    model = _inspect_or_block({path: text for path, text in files.items() if path.endswith(".java")})
    if isinstance(model, dict):
        return model
    mapping_methods = [
        method
        for item in model.types
        if _type_has_suffix(item, "Service", "ServiceImpl", "Converter", "Assembler", "Adapter")
        for method in item.methods
    ]
    all_methods = [method for item in model.types for method in item.methods]
    errors: list[str] = []
    mappings = 0
    entity_payload_apis = 0
    for api in _dict_items(expected.get("external_apis")):
        response_handling = _dict_value(api.get("response_handling"))
        field_mappings = _dict_items(api.get("field_mappings"))
        if response_handling.get("entity_payload") is not True and not field_mappings:
            continue
        entity_payload_apis += 1
        payload_path = str(response_handling.get("payload_path") or "").strip()
        payload_segments = _source_path_segments(payload_path)
        if response_handling.get("entity_payload") is True and payload_segments and not any(
            payload_segments.issubset(method.identifiers)
            for method in mapping_methods
        ):
            errors.append(f"缺少外部 API 实体载荷路径解析：{payload_path}。")
        # 没有场景实体时，直连映射可能落在 Controller 或 Client 方法中，
        # 因此使用全部方法作为证据范围；有实体时仍限定在转换层，避免误借业务方法。
        candidate_methods = mapping_methods if response_handling.get("entity_payload") is True else all_methods
        for mapping in field_mappings:
            source_field = str(mapping.get("source_field") or "")
            semantic_field = str(mapping.get("endpoint_field") or mapping.get("entity_field") or "")
            if not source_field or not semantic_field:
                return verification_result("blocked", "Endpoint API 设计缺少外部字段或内部语义字段。")
            required = _source_path_segments(source_field)
            # Endpoint 直连时 endpoint_field 也是路径（如 items[].status），必须拆成
            # Java AST 可识别的逐级标识符，不能把整条路径当作一个变量名。
            required.update(_source_path_segments(semantic_field))
            if not any(required.issubset(method.identifiers) for method in candidate_methods):
                errors.append(f"缺少外部字段到 Endpoint 字段的同方法映射 {source_field} -> {semantic_field}。")
            mappings += 1
    if errors:
        return verification_result("failed", "；".join(errors), facts={"mapping_count": mappings})
    if entity_payload_apis == 0:
        return verification_result("passed", "上游操作均为非实体响应，无需字段映射。", facts={"mapping_count": 0})
    if not mappings:
        return verification_result("blocked", "正式输入没有可执行的外部 API 字段映射。")
    return verification_result("passed", f"已通过 AST 验证 {mappings} 条外部 API 字段映射。", facts={"mapping_count": mappings})

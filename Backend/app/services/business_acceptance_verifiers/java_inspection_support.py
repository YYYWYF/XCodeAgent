"""Java/XML 业务 verifier 的共享 AST 匹配辅助函数。"""

from __future__ import annotations

import re
from typing import Any

from app.services.business_acceptance_verifiers.common import verification_result
from app.services.business_acceptance_verifiers.java_ast import (
    JavaAnnotation,
    JavaAstError,
    JavaAstModel,
    JavaMethod,
    JavaType,
    inspect_java_sources,
)


def _inspect_or_block(files: dict[str, str]) -> JavaAstModel | dict[str, Any]:
    """统一解析 Java/XML，并把 grammar 不支持收敛为 blocked。"""

    try:
        return inspect_java_sources(files)
    except JavaAstError as exc:
        return verification_result(
            "blocked",
            f"当前 Java/XML AST 无法安全解析目标源码：{exc}。",
            facts={"reason_code": "verifier_unsupported_syntax"},
        )


def _controller_routes(
    controllers: list[JavaType], context_path: str = "",
) -> dict[tuple[str, str], list[tuple[JavaType, JavaMethod]]]:
    """按 Servlet 前缀、类和方法的 Mapping 建立路由表，保留重复映射供验收拒绝。"""
    routes: dict[tuple[str, str], list[tuple[JavaType, JavaMethod]]] = {}
    for controller in controllers:
        base_paths = _mapping_paths(controller.annotations)
        for handler in controller.methods:
            methods = _mapping_http_methods(handler.annotations)
            if not methods:
                continue
            paths = {_join_paths(context_path, base, leaf)
                     for base in base_paths for leaf in _mapping_paths(handler.annotations)}
            for method in methods:
                for path in sorted(paths):
                    routes.setdefault((method, path), []).append((controller, handler))
    return routes


def _mapping_http_methods(annotations: list[JavaAnnotation]) -> list[str]:
    """从 Spring Mapping 注解读取 HTTP method。"""

    names = {
        "GetMapping": "GET",
        "PostMapping": "POST",
        "PutMapping": "PUT",
        "PatchMapping": "PATCH",
        "DeleteMapping": "DELETE",
    }
    for annotation in annotations:
        if annotation.name in names:
            return [names[annotation.name]]
        if annotation.name == "RequestMapping":
            return re.findall(r"RequestMethod\.(GET|POST|PUT|PATCH|DELETE)\b", annotation.arguments.get("method", ""))
    return []


def _mapping_paths(annotations: list[JavaAnnotation]) -> list[str]:
    """读取 Spring Mapping 注解中的静态路径。"""

    mapping_names = {"RequestMapping", "GetMapping", "PostMapping", "PutMapping", "PatchMapping", "DeleteMapping"}
    return list(next((item.mapping_paths for item in annotations if item.name in mapping_names), ("",)))


def _join_paths(*segments: str) -> str:
    """拼接各级路径，保留重复声明的前缀以识别实际错配。"""

    parts = [part.strip("/") for part in segments if part.strip("/")]
    return "/" + "/".join(parts) if parts else "/"


def _external_api_implemented(client: JavaType, method: str, path: str) -> bool:
    """验证 Feign 或项目 HTTP Client 的同方法 method/path 事实。"""

    if len(_controller_routes([client]).get((method, path), [])) == 1:
        return True
    for handler in client.methods:
        method_matches = any(
            method.casefold() in call.method.casefold()
            or f"HttpMethod.{method}" in call.arguments
            for call in handler.calls
        )
        path_matches = any(path in call.strings for call in handler.calls)
        client_call = any(
            "client" in call.object_name.casefold()
            or "template" in call.object_name.casefold()
            or "webclient" in call.object_name.casefold()
            for call in handler.calls
        )
        if method_matches and path_matches and client_call:
            return True
    return False


def service_call_facts(service: JavaType, entry: JavaMethod) -> tuple[set[tuple[str, str]], set[str]]:
    """只沿当前入口可达的类内方法收集被调用的字段类型、方法和业务标识符。"""
    fields = {field.name: field.type_name for field in service.fields}
    pending = [entry]
    visited = {entry.name}
    dependencies = set()
    identifiers = set()
    while pending:
        method = pending.pop()
        identifiers.update(method.identifiers)
        for call in method.calls:
            if call.object_name in {"", "this"}:
                if call.method not in visited:
                    visited.add(call.method)
                    pending.extend(candidate for candidate in service.methods if candidate.name == call.method)
            elif (target := call.object_name.removeprefix("this.")) in fields:
                dependencies.add((fields[target], call.method))
    return dependencies, identifiers


def _operation_present(methods: list[JavaMethod], model: JavaAstModel, operation_kind: str) -> bool:
    """检查 Java 方法或 XML Mapper 操作是否承载指定操作语义。"""

    if any(_method_matches_operation(method.name, operation_kind) for method in methods):
        return True
    xml_tag = {
        "list": "select",
        "query": "select",
        "get": "select",
        "read": "select",
        "create": "insert",
        "update": "update",
        "delete": "delete",
    }.get(operation_kind, "")
    return bool(xml_tag and model.xml_operation_ids.get(xml_tag))


def _method_matches_operation(name: str, operation_kind: str) -> bool:
    """按方法名前缀把领域操作映射到 Java 分层入口。"""

    prefixes = {
        "list": ("find", "select", "query", "list", "page"),
        "query": ("find", "select", "query", "list", "page"),
        "get": ("find", "get", "select", "query"),
        "read": ("read", "find", "get", "select", "query", "count", "exists"),
        "create": ("save", "insert", "create"),
        "update": ("save", "update", "modify"),
        "delete": ("delete", "remove"),
    }.get(operation_kind, (operation_kind,))
    return name.casefold().startswith(prefixes)


def _has_annotation(annotations: list[JavaAnnotation], name: str) -> bool:
    """判断声明是否携带指定简单注解名。"""

    return any(annotation.name == name for annotation in annotations)


def _type_has_suffix(java_type: JavaType, *suffixes: str) -> bool:
    """判断 Java 类型名是否属于指定分层角色。"""

    return _name_has_suffix(java_type.name, *suffixes)


def _name_has_suffix(name: str, *suffixes: str) -> bool:
    """忽略泛型和包名前缀判断 Java 类型后缀。"""

    simple = re.sub(r"<.*>", "", str(name or "")).rsplit(".", 1)[-1]
    return simple.endswith(suffixes)


def _java_type_matches(expected: Any, actual: str) -> bool:
    """按跨语言标量类别比较 EntityDesign 类型与 Java 类型。"""

    expected_name = str(expected or "").strip().casefold()
    actual_name = str(actual or "").strip().casefold()
    if not expected_name or not actual_name:
        return True
    if expected_name in {"string", "text", "varchar"}:
        return any(token in actual_name for token in ("string", "char"))
    if expected_name in {"number", "integer", "int", "long", "decimal"}:
        return any(token in actual_name for token in ("int", "long", "double", "float", "decimal", "bigdecimal"))
    if expected_name in {"boolean", "bool"}:
        return "bool" in actual_name
    if expected_name in {"array", "list"}:
        return "list" in actual_name or "[]" in actual_name or "collection" in actual_name
    return True


def _dict_items(value: Any) -> list[dict[str, Any]]:
    """读取结构化对象列表。"""

    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _dict_value(value: Any) -> dict[str, Any]:
    """读取结构化对象。"""

    return dict(value) if isinstance(value, dict) else {}

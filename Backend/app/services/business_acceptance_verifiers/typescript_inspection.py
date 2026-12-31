"""基于 TypeScript AST 的前端 API 与页面业务契约检查。"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from itertools import chain
from typing import Any

from app.services.business_acceptance_verifiers.common import shape_matches, verification_result
from app.services.business_acceptance_verifiers.typescript_api_bindings import (
    UnsupportedBinding, request_contract_errors,
)
from app.services.business_acceptance_verifiers.typescript_ast import (
    TypeScriptAstError,
    TypeScriptAstModel,
    TypeScriptCall,
    TypeScriptFunction,
    inspect_typescript_sources,
)


_HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def service_imports(model: TypeScriptAstModel, path: str, service_path: str) -> set[str]:
    """增量保护与契约验收使用相同的模板 service 路径和默认导入绑定。"""
    return {
        item.local for item in model.imports_by_path[path]
        if item.imported == "default"
        and _resolve_import_path(path, item.module, {service_path: ""}) == service_path
    }


def verify_api_contract_source(
    files: dict[str, str],
    expected: dict[str, Any],
    *,
    service_path: str | None = None,
) -> dict[str, Any]:
    """通过 AST 验证 API 导出、公共 client 调用和请求响应类型。"""

    model = _inspect_or_block(files, include_default_imports=service_path is not None)
    if isinstance(model, dict):
        return model
    direct_calls = _direct_http_calls(model, set(files))
    if direct_calls:
        return verification_result(
            "failed",
            "业务 API 模块直接调用 axios/fetch，未通过公共 service。",
            facts={"direct_http_calls": direct_calls},
        )
    client_call = _is_public_client_call
    if service_path is not None:
        if len(files) != 1:
            return verification_result("blocked", "无法绑定单个 API 模块的模板 service 导入。")
        path, = files
        clients = service_imports(model, path, service_path)
        if not clients:
            return verification_result("failed", "API 模块缺少模板 service 的默认值导入。")

        def client_call(call: TypeScriptCall) -> bool:
            """待核验 Endpoint 必须通过模板 service 的实际导入调用。"""
            return call.object_name in clients and not call.object_shadowed

    required_endpoints = _dict_items(expected.get("required_endpoints"))
    if not required_endpoints:
        # 兼容当前已编译的旧检查：旧 expected.endpoints 的语义就是 required。
        required_endpoints = _dict_items(expected.get("endpoints"))
    allowed_existing_endpoints = _dict_items(expected.get("allowed_existing_endpoints"))
    accepted_endpoints = [*required_endpoints, *allowed_existing_endpoints]
    if not required_endpoints:
        return verification_result("blocked", "缺少待核对的前端接口方法和路径。")
    facts: list[dict[str, Any]] = []
    route_errors: list[str] = []
    # 计算路径、动态方法或间接调用只能解释与已知部分一致的接口，不能掩盖其他缺失和错配。
    direct = ((call, False) for function in model.functions for call in function.calls)
    indirect = ((call, True) for call in model.delegated_calls)
    uncertain: list[tuple[str, str | None]] = []
    unexpected_paths: list[str] = []
    for call, delegated in chain(direct, indirect):
        if call.method and call.method.casefold() not in _HTTP_METHODS:
            continue
        bound = client_call(call)
        if not bound and not _is_public_client_call(call):
            continue
        method = call.method.upper()
        template = call.url.get("template") if call.url.get("supported") else None
        # 路径开头的插值可能是整个地址或公共前缀，不能把变量名当成实际路径。
        if template and template.startswith("{") and call.url.get("bindings"):
            template = None
        if not call.arguments or not any(
            (not method or method == str(endpoint.get("method") or "GET").upper())
            and (template is None or template == endpoint.get("path"))
            for endpoint in accepted_endpoints
        ):
            unexpected_paths.append(f"{method or '?'} {template if template is not None else '?'}")
        elif bound and (not method or template is None or delegated):
            uncertain.append((method, template))
    if service_path and (before := expected.get("preserve_api")):
        from app.services.frontend_api_preservation import api_surface, preservation_error

        after = api_surface(path, files[path], allowed_existing_endpoints, service_path, model=model)
        if error := preservation_error(before, after):
            route_errors.append(error)
    errors: list[str] = []
    unsupported_binding = ""
    for endpoint in required_endpoints:
        endpoint_id = str(endpoint.get("endpoint_id") or "")
        method = str(endpoint.get("method") or "GET").upper()
        path = str(endpoint.get("path") or "")
        matched = _find_endpoint_function(model.functions, method, path, client_call=client_call)
        if matched is None:
            if any((not verb or verb == method) and (url is None or url == path) for verb, url in uncertain):
                continue
            route_errors.append(f"未找到通过公共 service 调用 {method} {path} 的导出函数（{endpoint_id}）")
            continue
        function, call = matched
        try:
            errors.extend(request_contract_errors(endpoint, function, call))
        except UnsupportedBinding as exc:
            # 参数无法推断时仍要检查后续路由，不能让类型告警掩盖路径错误。
            unsupported_binding = str(exc)
        if endpoint.get("response_schema") and (
            not function.response_type
            or not shape_matches(endpoint.get("response_schema"), function.response_shape)
        ):
            errors.append(f"{function.export_symbol} 的响应类型不匹配 {endpoint_id}。")
        facts.append(
            {
                "endpoint_id": endpoint_id,
                "method": method,
                "path": path,
                "export_symbol": function.export_symbol,
                "request_type": function.request_type,
                "response_type": function.response_type,
            }
        )
    if unexpected_paths:
        route_errors.append("业务 API 模块实现了契约外路径：" + "、".join(dict.fromkeys(unexpected_paths)))
    evidence = {"endpoint_exports": facts, "routes_verified": not route_errors and not uncertain}
    if route_errors:
        return verification_result("failed", "。".join(route_errors), facts=evidence, observations=errors)
    if uncertain:
        routes = "、".join(dict.fromkeys(f"{verb or '?'} {url or '?'}" for verb, url in uncertain))
        return verification_result(
            "blocked", f"AST 无法确认动态或间接接口调用：{routes}，请在联调时核实。",
            facts={**evidence, "reason_code": "verifier_unsupported_syntax"}, observations=errors,
        )
    if unsupported_binding:
        return verification_result(
            "blocked", unsupported_binding,
            facts={**evidence, "reason_code": "verifier_unsupported_syntax"},
        )
    if errors:
        return verification_result("failed", "；".join(errors), facts=evidence)
    return verification_result(
        "passed",
        f"已通过 AST 验证 {len(facts)} 个前端业务 API endpoint。",
        facts=evidence,
    )


def verify_page_endpoint_usage_source(
    files: dict[str, str],
    expected: dict[str, Any],
    dependency_evidence: list[dict[str, Any]] | None = None,
    *,
    entry: str | None = None,
) -> dict[str, Any]:
    """通过 AST 验证页面可达代码对依赖 API 导出的真实调用。"""

    model = _inspect_or_block(files, include_default_imports=entry is not None)
    if isinstance(model, dict):
        return model
    if entry:
        from app.services.frontend_design_verification import reachable_design_sources

        reachable_paths = reachable_design_sources(files, entry)
    else:
        reachable_paths = _reachable_source_paths(files, model)
    direct_calls = _direct_http_calls(model, reachable_paths)
    if direct_calls:
        return verification_result(
            "failed",
            "页面或其任务内组件直接调用 axios/fetch。",
            facts={"direct_http_calls": direct_calls},
        )
    endpoint_paths = [
        str(endpoint.get("path") or "")
        for endpoint in _dict_items(expected.get("endpoints"))
        if str(endpoint.get("path") or "")
    ]
    hardcoded = [
        literal
        for path in reachable_paths
        for literal in model.string_literals_by_path.get(path, [])
        if any(_literal_contains_path(literal, endpoint_path) for endpoint_path in endpoint_paths)
    ]
    if hardcoded:
        return verification_result(
            "failed",
            "页面或其任务内组件硬编码业务 API URL。",
            facts={"hardcoded_paths": list(dict.fromkeys(hardcoded))},
        )
    exports = _dependency_exports(dependency_evidence or [])
    required = [str(item) for item in expected.get("required_endpoint_ids") or [] if str(item).strip()]
    if required and not exports:
        return verification_result(
            "blocked",
            "缺少已完成依赖 API 任务的结构化业务验收证据，无法确认页面调用归属。",
            facts={"reason_code": "dependency_evidence_unavailable"},
        )
    missing: list[str] = []
    used: list[dict[str, str]] = []
    for endpoint_id in required:
        symbol = exports.get(endpoint_id, "")
        binding = _called_import_binding(model, reachable_paths, symbol) if symbol else None
        if binding is None:
            missing.append(endpoint_id)
            continue
        used.append(
            {
                "endpoint_id": endpoint_id,
                "export_symbol": symbol,
                "local_symbol": binding,
            }
        )
    if missing:
        return verification_result(
            "failed",
            "页面未实际调用 required endpoint：" + "、".join(missing),
            facts={"endpoint_usage": used},
        )
    return verification_result(
        "passed",
        f"已通过 AST 确认页面调用 {len(used)} 个 required endpoint。",
        facts={"endpoint_usage": used, "reachable_files": sorted(reachable_paths)},
    )


def _inspect_or_block(
    files: dict[str, str], *, include_default_imports: bool = False,
) -> TypeScriptAstModel | dict[str, Any]:
    """统一解析 TypeScript，并把 grammar 不支持收敛为 blocked。"""

    try:
        return inspect_typescript_sources(files, include_default_imports=include_default_imports)
    except TypeScriptAstError as exc:
        return verification_result(
            "blocked",
            f"当前 TypeScript AST 无法安全解析目标源码：{exc}。",
            facts={"reason_code": "verifier_unsupported_syntax"},
        )


def _find_endpoint_function(
    functions: list[TypeScriptFunction],
    method: str,
    path: str,
    *,
    client_call: Callable[[TypeScriptCall], bool],
) -> tuple[TypeScriptFunction, TypeScriptCall] | None:
    """在导出函数 AST 内按公共 client、method 和 path 精确匹配 endpoint。"""

    expected_method = method.casefold()
    for function in functions:
        for call in function.calls:
            if (
                client_call(call)
                and call.method.casefold() == expected_method
                and call.url.get("supported") and call.url.get("template") == path
            ):
                return function, call
    return None


def _is_public_client_call(call: TypeScriptCall) -> bool:
    """判断调用对象是否属于项目允许的公共 HTTP client 命名。"""

    name = call.object_name.rsplit(".", 1)[-1]
    return name in {"service", "client", "apiClient", "httpClient"} or name.endswith("Service")


def _paths_match(actual: str, expected: str) -> bool:
    """保留页面查询识别所用的原文本匹配接口；API 契约只消费结构化 URL。"""
    if not actual or not expected:
        return actual == expected
    actual_path = re.sub(
        r"\$\{[^}]*?([A-Za-z_$][\w$]*)\s*\}",
        lambda match: "{" + match.group(1) + "}", actual,
    )
    return actual_path == expected


def _dependency_exports(evidence: list[dict[str, Any]]) -> dict[str, str]:
    """从已通过的依赖证据读取 endpoint 到导出符号映射。"""

    return {
        str(item.get("endpoint_id")): str(item.get("export_symbol") or "")
        for result in evidence
        for item in _dict_items(result.get("facts", {}).get("endpoint_exports"))
        if result.get("status") == "passed" and item.get("endpoint_id")
    }


def _called_import_binding(
    model: TypeScriptAstModel,
    reachable_paths: set[str],
    export_symbol: str,
) -> str | None:
    """确认 API 导出经 import 绑定后在同一可达文件中作为调用目标出现。"""

    for path in reachable_paths:
        calls = set(model.calls_by_path.get(path, []))
        for imported in model.imports_by_path.get(path, []):
            if imported.namespace:
                local_call = f"{imported.local}.{export_symbol}"
                if local_call in calls:
                    return local_call
            elif imported.imported == export_symbol and imported.local in calls:
                return imported.local
    return None


def _direct_http_calls(model: TypeScriptAstModel, paths: set[str]) -> list[str]:
    """提取指定文件中绕过公共 service 的 axios/fetch 调用。"""

    return list(
        dict.fromkeys(
            call
            for path in paths
            for call in model.calls_by_path.get(path, [])
            if call == "fetch" or call == "axios" or call.startswith("axios.")
        )
    )


def _literal_contains_path(literal: str, path: str) -> bool:
    """判断字符串字面量是否直接承载正式业务 API 路径。"""

    return bool(path) and (
        literal == path
        or literal.startswith(f"{path}?")
        or literal.startswith(f"{path}#")
    )


def _reachable_source_paths(files: dict[str, str], model: TypeScriptAstModel) -> set[str]:
    """从页面入口沿 AST import 边建立任务内源码可达集合。"""

    if not files:
        return set()
    entry = next(
        (path for path in files if path.casefold().endswith("/index.tsx")),
        next(iter(files)),
    )
    reachable: set[str] = set()
    pending = [entry]
    while pending and len(reachable) < 40:
        current = pending.pop()
        if current in reachable or current not in files:
            continue
        reachable.add(current)
        for imported in model.imports_by_path.get(current, []):
            target = _resolve_import_path(current, imported.module, files)
            if target and target not in reachable:
                pending.append(target)
    return reachable


def _resolve_import_path(current_path: str, module_name: str, files: dict[str, str]) -> str:
    """按当前文件和有限别名解析任务内 TypeScript import 目标。"""

    module = module_name.replace("\\", "/")
    if module.startswith("."):
        candidate = posixpath.normpath(posixpath.join(posixpath.dirname(current_path), module))
    elif module.startswith("@/"):
        candidate = posixpath.normpath(posixpath.join("frontend/src", module[2:]))
    elif module.startswith("src/"):
        candidate = module
    else:
        return ""
    candidates = [
        candidate,
        *(f"{candidate}{extension}" for extension in (".ts", ".tsx", ".js", ".jsx")),
        f"{candidate}/index.tsx",
        f"{candidate}/index.ts",
    ]
    for item in candidates:
        if item in files:
            return item
        matching = [path for path in files if path.casefold() == item.casefold()]
        if len(matching) == 1:
            return matching[0]
    return ""


def _dict_items(value: Any) -> list[dict[str, Any]]:
    """读取结构化事实列表。"""

    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []

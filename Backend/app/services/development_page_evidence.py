"""从受控页面入口和 API 模块核对已绑定请求，不执行项目源码。"""

from functools import lru_cache
from pathlib import Path

from app.services.business_acceptance import canonical_frontend_api_module_path
from app.services.business_acceptance_verifiers.typescript_ast import _node_text, _parse_source, _walk
from app.services.business_acceptance_verifiers.typescript_inspection import _resolve_import_path
from app.services.frontend_design_verification import read_design_source
from app.services.frontend_request_acceptance import (
    _aliases, _bindings, _runtime_imports, _shadowed_names, query_exports,
)
from app.services.page_identity import canonical_page_entry_path


def _auto_request(call, source, *, conditional):
    """仅接受页面顶层的自动请求，手动、动态选项和嵌套事件均不能证明首屏加载。"""
    parent = call.parent
    if parent.type != "variable_declarator" or parent.parent.parent.type != "statement_block":
        return False
    component = parent.parent.parent.parent
    if component.type not in {"arrow_function", "function_declaration"}:
        return False
    args = call.child_by_field_name("arguments").named_children
    if len(args) == 1:
        return True
    if len(args) != 2 or args[1].type != "object":
        return False
    for pair in args[1].named_children:
        if pair.type != "pair" or pair.child_by_field_name("key").type == "computed_property_name":
            return False
        key = _node_text(pair.child_by_field_name("key"), source).strip("'\"")
        value = pair.child_by_field_name("value")
        if key == "manual" and value.type != "false":
            return False
        if key == "ready" and value.type != "true":
            # 带路径入参的条件查询还须使用同一输入，不能把任意开关当作首屏条件。
            if not conditional or value.type != "binary_expression":
                return False
            params = {_node_text(n, source) for n in _walk(args[0]) if n.type in {"identifier", "member_expression"}}
            if any(n.type == "false" or (n.type == "binary_expression"
                   and _node_text(n.child_by_field_name("operator"), source) == "||") for n in _walk(value)):
                return False
            if not any(n.type == "binary_expression" and _node_text(n.child_by_field_name("left"), source) in params
                       and _node_text(n.child_by_field_name("operator"), source) in {"!=", "!=="}
                       and n.child_by_field_name("right").type in {"null", "undefined"} for n in _walk(value)):
                return False
    return True


def _component(item):
    """仅检查入口默认导出的组件，文件中未使用的其他函数不能为页面提供证据。"""
    for statement in item.root.named_children:
        if statement.type != "export_statement" or not any(c.type == "default" for c in statement.children):
            continue
        value = statement.child_by_field_name("value") or statement.child_by_field_name("declaration")
        if value is not None and value.type == "identifier":
            for node in item.root.named_children:
                for declaration in (node.named_children if node.type == "lexical_declaration" else [node]):
                    name = declaration.child_by_field_name("name")
                    if name and _node_text(name, item.source) == _node_text(value, item.source):
                        return declaration.child_by_field_name("value") or declaration
        return value
    return None


def page_evidence(workspace, technical):
    """只为本次比较按需读取源码，不跨工作区或跨确认缓存。"""
    root = Path(workspace).resolve(strict=True)
    endpoints = {(group["id"], ep["id"]): ep for group in technical.get("api_contracts", [])
                 for ep in group["endpoints"]}

    @lru_cache(maxsize=64)
    def read(path):
        """一个比较周期内复用经过路径与版本校验的文件。"""
        return read_design_source(root, path)

    @lru_cache(maxsize=8)
    def page_source(path):
        """多个依赖共同使用入口解析结果。"""
        item = _parse_source(path, read(path))
        component = _component(item)
        if component is None:
            raise ValueError("未定位页面默认组件。")
        nodes = list(_walk(component))
        return item, nodes, _runtime_imports(item), _shadowed_names(item, nodes)

    @lru_cache(maxsize=128)
    def client_exports(contract_id, endpoint_id):
        """仅在首次遇到该接口时按方法和路径检查客户端导出。"""
        endpoint = endpoints[contract_id, endpoint_id]
        module = canonical_frontend_api_module_path(contract_id)
        return module, query_exports({module: read(module)}, [endpoint], method=endpoint["method"]).get(module)

    def covers(page_id, contract_id, endpoint_id, initial):
        """验证实际客户端、导入和调用，无法稳定解析时保留待检查。"""
        try:
            endpoint = endpoints[contract_id, endpoint_id]
            path = canonical_page_entry_path(page_id)
            module, symbols = client_exports(contract_id, endpoint_id)
            if not symbols:
                return False
            item, nodes, imports, shadowed = page_source(path)
            names = {name for binding in imports if binding.local not in shadowed
                     and _resolve_import_path(path, binding.module, {module: ""}) == module
                     for name in _aliases([binding], binding.module, symbols)}
            hooks = _aliases(imports, "ahooks", {"useRequest"}) - shadowed
            related = _bindings(item, nodes)
            for node in nodes:
                if node.type != "call_expression":
                    continue
                target = _node_text(node.child_by_field_name("function"), item.source)
                if not initial and target in names:
                    return True
                if (initial and target in hooks and endpoint["method"].upper() == "GET"
                        and node.parent.parent.parent == nodes[0].child_by_field_name("body")):
                    args = node.child_by_field_name("arguments").named_children
                    if args and related(args[0], names) and _auto_request(
                        node, item.source, conditional=any(p["in"] == "path" for p in endpoint["parameters"])
                    ):
                        return True
        except (KeyError, OSError, ValueError, TypeError):
            return False
        return False

    return covers

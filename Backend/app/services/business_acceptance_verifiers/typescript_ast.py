"""基于 tree-sitter 的 TypeScript/TSX 有界结构提取。"""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from tree_sitter_language_pack import get_parser
from app.services.business_acceptance_verifiers.typescript_ast_bindings import (
    declared_names, expression, function_parameters, static_url_constants, url_binding,
)

from app.services.business_acceptance_verifiers.typescript_ast_types import (
    annotation_value as _annotation_value,
    type_shape as _type_shape,
)


class TypeScriptAstError(ValueError):
    """表示源码无法被当前平台 AST 安全解析。"""


@dataclass
class TypeScriptCall:
    """记录函数体内一个可定位的调用表达式。"""

    callee: str
    object_name: str
    method: str
    arguments: list[str]
    path: str
    argument_bindings: list[dict[str, Any]] = field(default_factory=list)
    url: dict[str, Any] = field(default_factory=dict)
    object_shadowed: bool = False
    result_shape: dict[str, Any] | None = None


@dataclass
class TypeScriptFunction:
    """记录导出函数的符号、签名、调用和类型结构。"""

    local_name: str
    export_symbol: str
    parameter_name: str = ""
    request_type: str = ""
    response_type: str = ""
    request_shape: dict[str, Any] | None = None
    response_shape: dict[str, Any] | None = None
    calls: list[TypeScriptCall] = field(default_factory=list)
    parameters: list[dict[str, Any]] = field(default_factory=list)
    source_digest: str = ""


@dataclass
class TypeScriptImport:
    """记录具名或命名空间 import 的本地绑定。"""

    module: str
    imported: str
    local: str
    namespace: bool = False


@dataclass
class TypeScriptAstModel:
    """汇总业务 verifier 所需的 TypeScript AST 事实。"""

    functions: list[TypeScriptFunction]
    imports_by_path: dict[str, list[TypeScriptImport]]
    calls_by_path: dict[str, list[str]]
    string_literals_by_path: dict[str, list[str]]
    identifiers: set[str]
    object_keys: set[str]
    literal_values: set[str]
    delegated_calls: list[TypeScriptCall] = field(default_factory=list)


@dataclass
class _ParsedSource:
    """保存单文件 AST 与原始字节，保证节点文本可稳定读取。"""

    path: str
    source: bytes
    root: Any


def inspect_typescript_sources(
    files: dict[str, str], *, include_default_imports: bool = False,
) -> TypeScriptAstModel:
    """解析一组任务内 TypeScript 文件并提取可验证事实。"""

    parsed = [_parse_source(path, source) for path, source in files.items()]
    declarations = _type_declarations(parsed)
    string_constants = _string_constants(parsed)
    local_functions: dict[tuple[str, str], TypeScriptFunction] = {}
    export_aliases: dict[tuple[str, str], str] = {}
    imports_by_path: dict[str, list[TypeScriptImport]] = {}
    calls_by_path: dict[str, list[str]] = {}
    strings_by_path: dict[str, list[str]] = {}
    identifiers: set[str] = set()
    object_keys: set[str] = set()
    literal_values: set[str] = set()

    for item in parsed:
        imports_by_path[item.path] = _imports(item, include_default=include_default_imports)
        calls_by_path[item.path] = []
        strings_by_path[item.path] = []
        for node in _walk(item.root):
            if node.type in {"identifier", "property_identifier", "type_identifier"}:
                identifiers.add(_node_text(node, item.source))
            if node.type in {"pair", "property_signature"}:
                key = node.child_by_field_name("key")
                if key is None:
                    key = node.child_by_field_name("name")
                if key is not None:
                    object_keys.add(_strip_literal(_node_text(key, item.source)))
            if node.type in {"string", "template_string", "number", "true", "false", "null"}:
                value = _literal_value(node, item.source)
                literal_values.add(value)
                if node.type in {"string", "template_string"}:
                    strings_by_path[item.path].append(value)
            if node.type == "call_expression":
                function = node.child_by_field_name("function")
                if function is not None:
                    calls_by_path[item.path].append(_node_text(function, item.source))
        for name, function in _local_functions(item, declarations, string_constants).items():
            local_functions[(item.path, name)] = function
        export_aliases.update({(item.path, local): alias for local, alias in _exports(item).items()})

    functions: list[TypeScriptFunction] = []
    for key, function in local_functions.items():
        export_symbol = export_aliases.get(key)
        if not export_symbol:
            continue
        function.export_symbol = export_symbol
        functions.append(function)
    # 仅记录导出函数实际调用的文件内辅助函数。不能把未导出的函数当作已验证的接口。
    delegated_calls = []
    if include_default_imports:
        pending = [key for key in export_aliases if key in local_functions]
        seen = set(pending)
        while pending:
            key = pending.pop()
            for call in local_functions[key].calls:
                helper = (key[0], call.callee)
                if helper in local_functions and helper not in seen:
                    seen.add(helper)
                    pending.append(helper)
                    delegated_calls.extend(local_functions[helper].calls)
    return TypeScriptAstModel(
        functions=functions,
        imports_by_path=imports_by_path,
        calls_by_path=calls_by_path,
        string_literals_by_path=strings_by_path,
        identifiers=identifiers,
        object_keys=object_keys,
        literal_values=literal_values,
        delegated_calls=delegated_calls,
    )


def _parse_source(path: str, source: str) -> _ParsedSource:
    """按扩展名选择 TypeScript 或 TSX grammar，并拒绝错误语法树。"""

    encoded = source.encode("utf-8")
    language = "tsx" if path.casefold().endswith(".tsx") else "typescript"
    root = get_parser(language).parse(encoded).root_node
    if root.has_error:
        raise TypeScriptAstError(f"TypeScript AST parse failed: {path}")
    return _ParsedSource(path=path, source=encoded, root=root)


def _walk(node: Any):
    """深度优先遍历具名 AST 节点。"""

    yield node
    for child in node.named_children:
        yield from _walk(child)


def _node_text(node: Any, source: bytes) -> str:
    """读取节点对应的 UTF-8 源码。"""

    return source[node.start_byte : node.end_byte].decode("utf-8")


def _strip_literal(value: str) -> str:
    """移除简单字符串或模板字面量的外层引号。"""

    text = str(value or "").strip()
    return text[1:-1] if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'", "`"} else text


def _literal_value(node: Any, source: bytes) -> str:
    """把 AST 字面量转换为稳定文本。"""

    return _strip_literal(_node_text(node, source))


def _type_declarations(parsed: list[_ParsedSource]) -> dict[str, tuple[Any, bytes]]:
    """收集任务文件内可解析的 interface 和 type 声明。"""

    result: dict[str, tuple[Any, bytes]] = {}
    for item in parsed:
        for node in _walk(item.root):
            if node.type not in {"interface_declaration", "type_alias_declaration"}:
                continue
            name = node.child_by_field_name("name")
            if name is not None:
                result[_node_text(name, item.source)] = (node, item.source)
    return result


def _string_constants(parsed: list[_ParsedSource]) -> dict[str, str]:
    """收集简单字符串常量，支持 API path 通过常量引用。"""

    result: dict[str, str] = {}
    for item in parsed:
        for node in _walk(item.root):
            if node.type != "variable_declarator":
                continue
            name = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if name is None or value is None or value.type not in {"string", "template_string"}:
                continue
            result[_node_text(name, item.source)] = _literal_value(value, item.source)
    return result


def _exports(item: _ParsedSource) -> dict[str, str]:
    """提取本地符号到实际导出符号的映射。"""

    result: dict[str, str] = {}
    for statement in item.root.named_children:
        if statement.type != "export_statement":
            continue
        declaration = statement.child_by_field_name("declaration")
        if declaration is not None:
            if declaration.type == "function_declaration":
                name = declaration.child_by_field_name("name")
                if name is not None:
                    local = _node_text(name, item.source)
                    result[local] = local
            elif declaration.type in {"lexical_declaration", "variable_declaration"}:
                for child in declaration.named_children:
                    if child.type == "variable_declarator":
                        name = child.child_by_field_name("name")
                        if name is not None:
                            local = _node_text(name, item.source)
                            result[local] = local
        for specifier in (node for node in _walk(statement) if node.type == "export_specifier"):
            name = specifier.child_by_field_name("name")
            alias = specifier.child_by_field_name("alias")
            if name is not None:
                local = _node_text(name, item.source)
                result[local] = _node_text(alias, item.source) if alias is not None else local
    return result


def _local_functions(
    item: _ParsedSource,
    declarations: dict[str, tuple[Any, bytes]],
    string_constants: dict[str, str],
) -> dict[str, TypeScriptFunction]:
    """提取函数声明和函数型变量，并关联签名与调用。"""

    result: dict[str, TypeScriptFunction] = {}
    encoding_shadowed = "encodeURIComponent" in declared_names(item.root, item.source) or any(
        binding.local == "encodeURIComponent" for binding in _imports(item, include_default=True)
    )
    for node in _walk(item.root):
        function_node = None
        name_node = None
        if node.type == "function_declaration":
            function_node = node
            name_node = node.child_by_field_name("name")
        elif node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            if value is not None and value.type in {"arrow_function", "function_expression"}:
                function_node = value
                name_node = node.child_by_field_name("name")
        if function_node is None or name_node is None:
            continue
        name = _node_text(name_node, item.source)
        parameters = function_parameters(function_node, item.source, declarations)
        first = parameters[0] if parameters else {}
        response_type, response_shape = _function_response(
            function_node, item.source, declarations
        )
        result[name] = TypeScriptFunction(
            local_name=name,
            export_symbol=name,
            parameter_name=first.get("name", ""),
            request_type=first.get("type", ""),
            response_type=response_type,
            request_shape=first.get("shape"),
            response_shape=response_shape,
            calls=_function_calls(
                function_node, item.source, string_constants, declarations,
                url_constants=static_url_constants(item.root, function_node, item.source),
                encoding_shadowed=encoding_shadowed,
            ),
            parameters=parameters,
            source_digest=sha256(function_node.text).hexdigest(),
        )
    return result


def _function_response(
    node: Any,
    source: bytes,
    declarations: dict[str, tuple[Any, bytes]],
) -> tuple[str, dict[str, Any] | None]:
    """读取函数返回类型，并展开 Promise 的结果类型。"""

    type_node = _annotation_value(node.child_by_field_name("return_type"))
    if type_node is not None and type_node.type == "generic_type":
        name = type_node.child_by_field_name("name")
        if name is not None and _node_text(name, source) == "Promise":
            arguments = type_node.child_by_field_name("type_arguments")
            type_node = arguments.named_children[0] if arguments is not None and arguments.named_children else None
    type_name = _node_text(type_node, source) if type_node is not None else ""
    return type_name, _type_shape(type_node, source, declarations, set())


def _function_calls(
    node: Any,
    source: bytes,
    string_constants: dict[str, str],
    declarations: dict,
    *, url_constants: dict[str, str], encoding_shadowed: bool = False,
) -> list[TypeScriptCall]:
    """提取函数体内的调用对象、method、参数和静态路径。"""

    calls: list[TypeScriptCall] = []
    local_names = declared_names(node, source)
    for call in (item for item in _walk(node) if item.type == "call_expression"):
        function = call.child_by_field_name("function")
        arguments = call.child_by_field_name("arguments")
        if function is None or arguments is None:
            continue
        object_name = method = ""
        if function.type == "member_expression":
            object_node = function.child_by_field_name("object")
            property_node = function.child_by_field_name("property")
            object_name = _node_text(object_node, source) if object_node is not None else ""
            method = _node_text(property_node, source) if property_node is not None else ""
        elif function.type == "subscript_expression":
            # service['post'] 的方法已知，service[verb] 则只保留调用对象。
            obj = function.child_by_field_name("object")
            index = function.child_by_field_name("index")
            object_name = _node_text(obj, source) if obj is not None else ""
            if index is not None and index.type == "string":
                method = _literal_value(index, source)
        argument_nodes = [child for child in arguments.named_children if child.type != "comment"]
        argument_texts = [_node_text(argument, source) for argument in argument_nodes]
        path = ""
        if argument_nodes:
            first = argument_nodes[0]
            if first.type in {"string", "template_string"}:
                path = _literal_value(first, source)
            elif first.type == "identifier":
                path = string_constants.get(_node_text(first, source), "")
        url = url_binding(argument_nodes[0] if argument_nodes else None, source, url_constants)
        if encoding_shadowed and any(binding["expression"].get("kind") == "encoded"
                                     for binding in url.get("bindings", [])):
            url = {"supported": False}
        generics = call.child_by_field_name("type_arguments")
        result_type = generics.named_children[0] if generics and generics.named_children else None
        calls.append(
            TypeScriptCall(
                callee=_node_text(function, source),
                object_name=object_name,
                method=method,
                arguments=argument_texts,
                path=path,
                argument_bindings=[expression(argument, source) for argument in argument_nodes],
                url=url,
                object_shadowed=object_name.partition(".")[0] in local_names,
                result_shape=_type_shape(result_type, source, declarations, set()),
            )
        )
    return calls


def _imports(item: _ParsedSource, *, include_default: bool = False) -> list[TypeScriptImport]:
    """提取具名、别名、命名空间及按需读取的默认值导入。"""

    result: list[TypeScriptImport] = []
    for statement in item.root.named_children:
        if statement.type != "import_statement":
            continue
        source_node = statement.child_by_field_name("source")
        module = _literal_value(source_node, item.source) if source_node is not None else ""
        if include_default:
            if any(child.type == "type" for child in statement.children):
                continue
            clause = next((child for child in statement.named_children if child.type == "import_clause"), None)
            default = next((child for child in clause.named_children if child.type == "identifier"), None) if clause else None
            if default is not None:
                result.append(TypeScriptImport(module, "default", _node_text(default, item.source)))
        for specifier in _walk(statement):
            if specifier.type == "import_specifier":
                if include_default and any(child.type == "type" for child in specifier.children):
                    continue
                name = specifier.child_by_field_name("name")
                alias = specifier.child_by_field_name("alias")
                if name is not None:
                    imported = _node_text(name, item.source)
                    result.append(
                        TypeScriptImport(
                            module=module,
                            imported=imported,
                            local=_node_text(alias, item.source) if alias is not None else imported,
                        )
                    )
            elif specifier.type == "namespace_import":
                identifier = next((child for child in specifier.named_children if child.type == "identifier"), None)
                if identifier is not None:
                    local = _node_text(identifier, item.source)
                    result.append(TypeScriptImport(module=module, imported="*", local=local, namespace=True))
    return result

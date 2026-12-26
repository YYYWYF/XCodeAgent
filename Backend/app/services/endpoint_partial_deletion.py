"""从共享前端/后端文件中精确移除单个接口实现，保留同文件其它接口。"""

from __future__ import annotations

from typing import Any

from tree_sitter_language_pack import get_parser


def _trim_removal_span(content: str, start: int, end: int) -> tuple[int, int]:
    """把紧邻的 JSDoc/JavaDoc、行首缩进和尾部空行纳入删除范围。"""

    line_start = content.rfind("\n", 0, start) + 1
    if content[line_start:start].strip():
        # 同一行可能还有类声明或其它方法，绝不能连同行首一起截掉。
        return start, end
    comment_start = content.rfind("/*", 0, line_start)
    comment_end = content.rfind("*/", 0, line_start)
    if (
        comment_start >= 0
        and content.startswith("/**", comment_start)
        and comment_end > comment_start
        and not content[comment_end + 2:line_start].strip()
    ):
        prefix = content.rfind("\n", 0, comment_start) + 1
        start = comment_start if content[prefix:comment_start].strip() else prefix
    else:
        start = line_start
    cursor = end
    while cursor < len(content) and content[cursor] in " \t":
        cursor += 1
    if cursor < len(content) and content[cursor] == "\r":
        cursor += 1
    if cursor < len(content) and content[cursor] == "\n":
        cursor += 1
    # 再多吸收一个空行，避免删除后留下连续大段空白。
    blank_end = cursor
    while blank_end < len(content) and content[blank_end] in " \t":
        blank_end += 1
    if blank_end < len(content) and content[blank_end] in "\r\n":
        cursor = blank_end + 1
        if blank_end < len(content) and content[blank_end] == "\r" and cursor < len(content) and content[cursor] == "\n":
            cursor += 1
    return start, cursor


def _typescript_function_span(content: str, function_name: str) -> tuple[int, int] | None:
    """只移除顶层导出的唯一函数或单个箭头函数，不截断多变量声明与相邻代码。"""
    source = content.encode("utf-8")
    root = get_parser("typescript").parse(source).root_node
    if root.has_error:
        return None
    matches = []
    for statement in root.named_children:
        if statement.type != "export_statement":
            continue
        node = statement.child_by_field_name("declaration")
        if node is None:
            continue
        if node.type in {"lexical_declaration", "variable_declaration"}:
            variables = [v for v in node.named_children if v.type == "variable_declarator"]
            if len(variables) != 1:
                continue
            node = variables[0]
            value = node.child_by_field_name("value")
            if not value or value.type not in {"arrow_function", "function_expression"}:
                continue
        elif node.type != "function_declaration":
            continue
        name = node.child_by_field_name("name")
        if name and name.text.decode("utf-8") == function_name:
            matches.append(statement)
    if len(matches) != 1:
        return None
    start = len(source[:matches[0].start_byte].decode("utf-8"))
    end = len(source[:matches[0].end_byte].decode("utf-8"))
    return _trim_removal_span(content, start, end)


def remove_typescript_function(content: str, function_name: str) -> str | None:
    """移除一个 TypeScript 请求函数；未找到唯一且完整的函数时返回 None。"""

    span = _typescript_function_span(content, function_name)
    if span is None:
        return None
    start, end = span
    return content[:start] + content[end:]


def _java_method_span(content: str, function_name: str) -> tuple[int, int] | None:
    """用 Java AST 定位唯一同名方法，包含注解与紧邻 JavaDoc。"""

    source = content.encode("utf-8")
    root = get_parser("java").parse(source).root_node
    if root.has_error:
        return None
    matches: list[Any] = []

    def walk(node: Any) -> None:
        """递归查找目标方法声明。"""

        if node.type == "method_declaration":
            name = node.child_by_field_name("name")
            if name is not None and source[name.start_byte:name.end_byte].decode("utf-8") == function_name:
                matches.append(node)
        for child in node.children:
            walk(child)

    walk(root)
    if len(matches) != 1:
        return None
    method = matches[0]
    # tree-sitter 返回 UTF-8 字节偏移，Python 字符串切片使用字符索引；
    # 中文注释或文案存在时必须转换，否则会误删相邻方法。
    start = len(source[:method.start_byte].decode("utf-8"))
    end = len(source[:method.end_byte].decode("utf-8"))
    return _trim_removal_span(content, start, end)


def remove_java_function(content: str, function_name: str) -> str | None:
    """移除一个 Java 方法及其注解和注释；无法安全解析时返回 None。"""

    span = _java_method_span(content, function_name)
    if span is None:
        return None
    start, end = span
    return content[:start] + content[end:]

"""共享骨架只补缺失结构，不允许覆盖现有持久化映射或业务实现。"""

from pathlib import Path

from deepagents.backends.protocol import WriteResult
from tree_sitter_language_pack import get_parser

from app.agents.auto_dedup_backend import _blocked_script_extension, repair_write_policy
from app.agents.guarded_files import GuardedFilesystemBackend
from app.services.business_acceptance_verifiers.java_ast import _walk


def _tokens(node):
    """忽略注释和排版，保留运算符、注解、字面量与方法体。"""
    if node.type in {"line_comment", "block_comment"}:
        return
    if not node.child_count:
        yield node.text
    for child in node.children:
        yield from _tokens(child)


def _members(source: bytes) -> dict:
    """按声明所属类型和完整语法标记区分重载、嵌套类型及同名成员。"""
    root = get_parser("java").parse(source).root_node
    if root.has_error:
        raise ValueError("无法解析 Java 源码，不能核对已有字段和方法。")
    result = {}
    for node in _walk(root):
        if node.type not in {"method_declaration", "field_declaration", "annotation", "marker_annotation"}:
            continue
        name = node.child_by_field_name("name")
        if node.type in {"annotation", "marker_annotation"} and name.text.split(b".")[-1] != b"TableName":
            continue
        if node.type == "field_declaration":
            name = node.child_by_field_name("declarator").child_by_field_name("name")
        owners = []
        parent = node.parent
        while parent:
            if parent.type in {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}:
                owners.append(parent.child_by_field_name("name").text)
            parent = parent.parent
        result[tuple(owners), tuple(_tokens(node))] = name.text.decode("utf-8")
    return result


class FoundationFilesystemBackend(GuardedFilesystemBackend):
    """仅挂载到共享骨架阶段，整文件和局部编辑共用写前检查。"""

    def _edit_error(self, file_path: str, original: bytes, content: str) -> str:
        """允许补充声明，拒绝移除或重写存量成员。"""
        suffix = Path(file_path).suffix.casefold()
        if suffix == ".xml" and original.strip():
            return "骨架任务只可补充缺失的 Mapper XML，不能覆盖已有映射。"
        if suffix != ".java":
            return ""
        try:
            before, after = _members(original), _members(content.encode("utf-8"))
        except ValueError as exc:
            return str(exc)
        for key, name in before.items():
            if key not in after:
                return f"骨架任务须保留已有映射或方法 {name}，请仅补充缺失结构。"
        return ""

    def write(self, file_path: str, content: str) -> WriteResult:
        """保留脚本和修复权限限制，新增文件排他创建，已有文件先比较。"""
        path = self._resolve_path(file_path)
        if _blocked_script_extension(file_path) or repair_write_policy(self.cwd, file_path, path) != "normal":
            return super().write(file_path, content)
        if not path.exists():
            if error := self._edit_error(file_path, b"", content):
                return WriteResult(error=error)
            return self._create(file_path, path, content)
        result = self._update(file_path, path, content=content)
        return WriteResult(path=result.path, error=result.error)

"""验证设计声明的 TypeScript 导出和实际模块引用。"""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
from stat import S_ISREG

from app.services.business_acceptance_verifiers.typescript_ast import TypeScriptAstError, _node_text, _parse_source, _walk
from app.services.frontend_design_contracts import design_source_path
from app.services.frontend_request_acceptance import _workspace_module, page_request_errors


def read_design_source(root: Path, path: str) -> str:
    """有界读取精确普通文件，并分别核对 Windows 路径和句柄文件版本。"""
    from app.agents.guarded_files import file_revision, file_views_match

    physical = design_source_path(root, path)
    original = physical.lstat()
    if not S_ISREG(original.st_mode) or original.st_nlink != 1:
        raise ValueError(f"设计源码不是授权的普通文件：{path}。")
    descriptor = os.open(physical, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not file_views_match(original, opened):
            raise ValueError(f"设计源码打开时已变化：{path}。")
        source = handle.read(512_001)
        if file_revision(opened) != file_revision(os.fstat(handle.fileno())):
            raise ValueError(f"设计源码读取期间已变化：{path}。")
    if file_revision(physical.lstat()) != file_revision(original) or len(source) > 512_000:
        raise ValueError(f"设计源码读取不完整：{path}。")
    return source.decode("utf-8")


def verified_shared_sources(root, shared):
    """消费只读模块前，按冻结范围重新核对源码，拒绝摘要不符和越界文件。"""
    from app.agents.frontend.task_packet import SHARED, _business_path
    from app.workspace.frontend_design_documents import design_digest

    digests = shared["source_proof"]["digests"]
    if not digests or set(shared["paths"]) - digests.keys():
        raise ValueError(f"公共模块 {shared['module_id']} 缺少源码证据。")
    sources = {}
    for path, digest in digests.items():
        if not _business_path("/" + path, SHARED):
            raise ValueError(f"公共模块源码越界：{path}。")
        sources[path] = read_design_source(root, path)
        if design_digest(sources[path]) != digest:
            raise ValueError(f"复用的公共模块源码已变化：{path}，请重新生成任务。")
    return sources


def read_page_dependency_sources(workspace, task, plan, files, *, max_files):
    """为业务验收读取页面及冻结闭包中已完成的共享源码，继承原读取上限。"""
    from app.services.frontend_design_compilation import SHARED_UNIT_PREFIX

    root = Path(workspace).resolve(strict=True)
    registry = (plan or {}).get("task_registry", {})
    paths = {item["path"] for item in task["frontend_design"]["files"]}
    proofs = []
    visited = set()
    pending = [task]
    while pending:
        current = pending.pop()
        parent = registry.get(current.get("repairs", {}).get("task_id"), {})
        dependencies = {*current.get("dependencies", ()), *parent.get("dependencies", ())}
        for shared in current["frontend_design"]["shared_dependencies"]:
            identity = f"{SHARED_UNIT_PREFIX}{shared['module_id']}::implementation"
            if shared.get("source_proof") and identity not in registry:
                paths.update(shared["source_proof"]["digests"])
                proofs.append(shared)
                continue
            provider = registry.get(identity, {})
            frozen = provider.get("frontend_design", {})
            provider_paths = {item["path"] for item in frozen.get("files", ())}
            if (identity not in dependencies or provider.get("status") not in {"completed", "already_satisfied"}
                    or frozen.get("exports") != shared["exports"] or provider_paths != set(shared["paths"])):
                raise ValueError(f"页面 API 验收缺少已完成的冻结公共模块：{shared['module_id']}。")
            if identity not in visited:
                visited.add(identity)
                pending.append(provider)
                paths.update(provider_paths)
    files = {path: source for path, source in files.items() if path.endswith((".ts", ".tsx"))}
    paths = {path for path in paths if path.endswith((".ts", ".tsx"))}
    if len(paths | files.keys()) > max_files:
        raise ValueError(f"页面及公共模块源码超过业务验收文件上限：{max_files}。")
    for shared in proofs:
        files.update({path: source for path, source in verified_shared_sources(root, shared).items() if path in paths})
    return {**files, **{path: read_design_source(root, path) for path in sorted(paths - files.keys())}}


def reachable_design_sources(files, entry):
    """从准确页面入口沿实际使用的导入及重导出遍历已授权源码。"""
    allowed = set(files)
    reachable = set()
    pending = [entry]
    while pending:
        path = pending.pop()
        if path in reachable or path not in allowed:
            continue
        reachable.add(path)
        if path.endswith((".ts", ".tsx")):
            pending.extend(_facts(path, files[path], allowed, runtime_only=True)[0] - reachable)
    return reachable


def module_candidates(name: str) -> tuple[str, ...]:
    """设计预检和源码验收按相同的模块后缀及目录入口查找文件。"""
    return name, name + ".ts", name + ".tsx", name + "/index.ts", name + "/index.tsx"


def _resolved_import(source: str, module: str, allowed: set[str]) -> str | None:
    """按模板别名与相对路径解析已声明文件，不搜索授权之外的路径。"""
    if not module.startswith(("./", "../", "@/")):
        return None
    name = _workspace_module(source, module)
    for target in module_candidates(name):
        if target in allowed:
            return target
    return None


def _facts(path: str, source: str, allowed: set[str], *, runtime_only: bool = False):
    """提取静态 import、type import、export from 及导出声明对应的真实符号。"""
    item = _parse_source(path, source)
    imports, exports, forwarded, unbound, imported_symbols = set(), set(), [], set(), []
    referenced = {
        _node_text(node, item.source) for statement in item.root.named_children
        if statement.type != "import_statement" for node in _walk(statement)
        if node.type in {"identifier", "type_identifier", "shorthand_property_identifier"}
    }
    for statement in item.root.named_children:
        if statement.type not in {"import_statement", "export_statement"}:
            continue
        if runtime_only and any(child.type == "type" for child in statement.children):
            continue
        module = statement.child_by_field_name("source")
        reference = _node_text(module, item.source)[1:-1] if module else ""
        target = _resolved_import(path, reference, allowed)
        if reference.startswith(("./", "../", "@/")) and target is None:
            unbound.add(_workspace_module(path, reference))
        if statement.type == "import_statement":
            if target:
                clause = next((child for child in statement.named_children if child.type == "import_clause"), None)
                bindings = _import_bindings(clause, item.source, runtime_only=runtime_only) if clause is not None else []
                if clause is None or any(local in referenced for _, local in bindings):
                    imports.add(target)
                imported_symbols.extend((target, symbol) for symbol, _ in bindings if symbol != "*")
            continue
        specifiers = [node for node in _walk(statement) if node.type == "export_specifier"]
        if target and (not runtime_only or not specifiers
                       or any(not any(child.type == "type" for child in node.children) for node in specifiers)):
            imports.add(target)
        if any(child.type == "default" for child in statement.children):
            exports.add("default")
            continue
        declaration = statement.child_by_field_name("declaration")
        if declaration is not None:
            declarations = ([node for node in declaration.named_children if node.type == "variable_declarator"]
                            if declaration.type in {"lexical_declaration", "variable_declaration"} else [declaration])
            for node in declarations:
                name = node.child_by_field_name("name")
                if name is not None:
                    exports.add(_node_text(name, item.source))
        for specifier in specifiers:
            name = specifier.child_by_field_name("name")
            alias = specifier.child_by_field_name("alias") or name
            if name is None:
                continue
            exported = _node_text(alias, item.source)
            if target:
                forwarded.append((target, _node_text(name, item.source), exported))
            elif module is None:
                exports.add(exported)
        if target and any(child.type == "*" for child in statement.children):
            forwarded.append((target, "*", "*"))
    return imports, exports, forwarded, unbound, imported_symbols


def _import_bindings(clause, source: bytes, *, runtime_only: bool = False) -> list[tuple[str, str]]:
    """提取具名、默认、命名空间及类型导入的原始符号与本地绑定。"""
    bindings = [("default", _node_text(child, source)) for child in clause.named_children
                if child.type == "identifier"]
    for node in _walk(clause):
        if node.type == "import_specifier":
            if runtime_only and any(child.type == "type" for child in node.children):
                continue
            name = node.child_by_field_name("name")
            alias = node.child_by_field_name("alias") or name
            if name is not None:
                bindings.append((_node_text(name, source), _node_text(alias, source)))
        elif node.type == "namespace_import":
            names = [child for child in node.named_children if child.type == "identifier"]
            if names:
                bindings.append(("*", _node_text(names[0], source)))
    return bindings


def _resolved_exports(facts: dict) -> dict[str, set[str]]:
    """在授权文件集合内迭代传播重导出，循环不生成虚假符号。"""
    result = {path: set(value[1]) for path, value in facts.items()}
    while True:
        additions = {
            path: {name for target, original, exported in value[2]
                   for name in (result.get(target, set()) - {"default"} if original == "*"
                                else {exported} if original in result.get(target, set()) else set())}
            for path, value in facts.items()
        }
        if all(symbols <= result[path] for path, symbols in additions.items()):
            return result
        for path, symbols in additions.items():
            result[path].update(symbols)


def module_exports(root: Path, path: str, allowed_paths: set[str] | None = None) -> set[str]:
    """按精确文件集合核对模块当前真正能导出的符号。"""
    allowed = (allowed_paths or set()) | {path}
    try:
        facts = {file: _facts(file, read_design_source(root, file), allowed)
                 for file in allowed if file.endswith((".ts", ".tsx"))}
        return _resolved_exports(facts).get(path, set())
    except (OSError, ValueError):
        return set()


def verify_frontend_design(design: dict, read: Callable[[str], str], api_paths: tuple[str, ...] = ()) -> list[str]:
    """验证实际文件、冻结导出、真实引用边及共享模块 HTTP 边界。"""
    own = {file["path"] for file in design["files"]}
    exported = [*design["exports"], *(item for module in design["shared_dependencies"] for item in module["exports"])]
    importable = own | set(api_paths) | {item["path"] for item in design["api_dependencies"]}
    importable.update(item["path"] for item in exported)
    visible = importable | {path for module in design["shared_dependencies"] for path in module["paths"]}
    facts, sources, errors = {}, {}, []
    for path in sorted(visible):
        try:
            source = read(path)
            if path.endswith((".ts", ".tsx")):
                # 可以读取依赖内部文件以核对重导出，但自身只可引用冻结的公开入口。
                facts[path] = _facts(path, source, importable if path in own else visible)
                if path in own:
                    sources[path] = source
        except TypeScriptAstError:
            hint = " .ts 不支持 JSX，可将渲染函数放入已授权的 .tsx 并传入回调。" if path.endswith(".ts") else ""
            errors.append(f"设计文件语法无效：{path}。{hint}")
        except (OSError, ValueError):
            errors.append(f"设计文件不存在、不可读或语法无效：{path}。")
    symbols = _resolved_exports(facts)
    for item in exported:
        if item["symbol"] not in symbols.get(item["path"], ()):
            errors.append(f"设计导出缺失：{item['path']}::{item['symbol']}。")
    from app.agents.frontend.task_packet import API, PAGE, PROTECTED, SHARED, _business_path

    for path in sorted(own & facts.keys()):
        for reference in sorted(facts[path][3]):
            candidates = module_candidates(reference)
            if any(name.removeprefix("frontend/src/").casefold() in PROTECTED for name in candidates):
                continue
            if any(_business_path("/" + name, kind) for name in candidates for kind in (API, PAGE, SHARED)):
                errors.append(f"设计未声明业务模块引用：{path} → {reference}。")
        for target, symbol in facts[path][4]:
            if target in symbols and symbol not in symbols[target]:
                errors.append(f"引用的模块导出缺失：{path} → {target}::{symbol}。")
    for edge in design["required_imports"]:
        target = edge["to"]
        if target not in facts.get(edge["from"], (set(),))[0]:
            errors.append(f"设计要求的引用缺失：{edge['from']} → {target}。")
    if design.get("design_version") == 2:
        errors.extend(_reachability_errors(design, own, facts))
    if sources and not design.get("entry"):
        errors.extend(item for item in page_request_errors(sources, {}) if "FE-NO-DIRECT-HTTP" in item)
    return errors


def _reachability_errors(design, own, facts):
    """从正式入口或公共导出走真实源码，阻断孤立私有文件和未消费的依赖。"""
    reachable = {design["entry"]} if design["entry"] else {item["path"] for item in design["exports"]}
    stack = list(reachable)
    while stack:
        path = stack.pop()
        for target in facts.get(path, (set(),))[0] - reachable:
            reachable.add(target)
            if target in own:
                stack.append(target)
    missing = sorted(own - reachable)
    missing.extend(sorted({item["path"] for item in design["api_dependencies"]} - reachable))
    missing.extend(module["module_id"] for module in design["shared_dependencies"]
                   if not any(item["path"] in reachable for item in module["exports"]))
    return [f"设计要求的引用缺失：{target} 无法从页面入口或公共导出到达。" for target in missing]

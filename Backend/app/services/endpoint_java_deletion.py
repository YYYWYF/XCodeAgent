"""按 Spring 路由确认归属，预演 Java、Mapper XML 和独占 DTO 的改动。"""

import re
from pathlib import Path
from typing import Any

from tree_sitter_language_pack import get_parser

from app.services.business_acceptance_verifiers.java_ast import inspect_java_sources
from app.services.business_acceptance_verifiers.java_inspection_support import _controller_routes, _mapping_paths
from app.services.development_deletion import checked_path
from app.services.endpoint_partial_deletion import remove_java_function

JAVA = Path("backend/src/main/java")
_IMPORT = re.compile(r"(?m)^[ \t]*import\s+(?:static\s+)?[\w.]+\.([\w$]+);[ \t]*(?:\r?\n|$)")


def _module(controller: Path, root: Path) -> Path:
    """只认模板规定的业务模块边界，绝不将整个后端作为模块。"""
    parts = controller.relative_to(root / JAVA).parts
    if "modules" in parts and parts.index("modules") + 2 < len(parts):
        return root / JAVA / Path(*parts[:parts.index("modules") + 2])
    if "adapter" in parts and parts.index("adapter") > 0:
        return root / JAVA / Path(*parts[:parts.index("adapter")])
    raise ValueError(f"无法确定控制器模块，请核对 {controller.name}")


def _read(root: Path, path: Path) -> str:
    """读取 UTF-8 原文并保留 CRLF。"""
    return checked_path(root, path).read_bytes().decode("utf-8")


def _attribute(tag: Any, key: bytes) -> str:
    """只读取当前开始标签的属性，忽略子节点、注释及 SQL 文本。"""
    for child in tag.named_children:
        if child.type == "Attribute" and child.named_children[0].text == key:
            return child.named_children[-1].text[1:-1].decode("utf-8")
    return ""


def _mapper_change(text: str, operations: dict[str, set[str]], whole: bool) -> str | None:
    """按全限定 Mapper 名和语句 ID 定位顶层 SQL，保留共享片段和其它操作。"""
    source = text.encode("utf-8")
    tree = get_parser("xml").parse(source).root_node
    mapper = tree.child_by_field_name("root")
    if tree.has_error or not mapper:
        raise ValueError("无法安全解析关联的 Mapper XML。")
    tag = mapper.named_children[0]
    names = operations.get(_attribute(tag, b"namespace"))
    if names is None:
        return text
    if whole:
        return None
    edits = []
    for content in mapper.named_children:
        if content.type != "content":
            continue
        for item in content.named_children:
            if item.type != "element":
                continue
            opening = item.named_children[0]
            if (opening.named_children[0].text in {b"select", b"update", b"insert", b"delete"}
                    and _attribute(opening, b"id") in names):
                edits.append((item.start_byte, item.end_byte))
    for start, end in reversed(edits):
        source = source[:start] + source[end:]
    return source.decode("utf-8")


def _without_unused_imports(content: str, original: str, removed_types: set[str]) -> str:
    """只清理由本次删方法造成的无用导入，不整理无关代码。"""
    before = _IMPORT.sub("", original)
    after = _IMPORT.sub("", content)

    def keep(match: re.Match) -> str:
        """保留仍然使用的符号和用户原有的无关导入。"""
        symbol = match[1]
        word = rf"\b{re.escape(symbol)}\b"
        if not re.search(word, after) and (symbol in removed_types or re.search(word, before)):
            return ""
        return match[0]

    return _IMPORT.sub(keep, content)


def _routes(endpoint: dict) -> tuple[str, str]:
    """路由以 HTTP 方法和完整路径为准，路径参数名差异不改变路由。"""
    return str(endpoint.get("method") or "").upper(), _path(str(endpoint.get("path") or ""))


def _path(path: str) -> str:
    """规范化 Spring 路由的参数占位符，保留全部固定路径段。"""
    return re.sub(r"\{[^/}]+\}", "{}", path.rstrip("/"))


def _method_owners(sources: dict[Path, str], controller: Path, symbol: str) -> dict[Path, set[str]]:
    """从路由追踪真实调用。其它方法能到达的实现及其下游均保留。"""
    from collections import defaultdict

    model = inspect_java_sources({p.as_posix(): text for p, text in sources.items()})
    types = {cls.name: cls for cls in model.types if cls.name == Path(cls.source_path).stem}
    if len({p.stem for p in sources}) != len(sources):
        raise ValueError("同一模块包含同名 Java 类型，请先核对归属。")
    edges = defaultdict(set)
    ambiguous = set()
    declared = {(cls.name, method.name) for cls in types.values() for method in cls.methods}
    for cls in types.values():
        fields = {field.name: field.type_name for field in cls.fields}
        for method in cls.methods:
            origin = (cls.name, method.name)
            bindings = {**fields, **{p.name: p.type_name for p in method.parameters}, **method.local_variables}
            for call in method.calls:
                receiver = call.object_name.removeprefix("this.")
                if receiver in ("", "this"):
                    owner = cls.name
                else:
                    scope = fields if call.object_name.startswith("this.") else bindings
                    owner = scope.get(receiver, receiver).split("<")[0].split(".")[-1]
                dest = (owner, call.method)
                if dest in declared:
                    edges[origin].add(dest)
                elif (receiver in bindings and owner.endswith(("Service", "Repository", "Mapper"))
                      and not (owner in types and "extends BaseMapper" in sources[Path(types[owner].source_path)])):
                    ambiguous.add(origin)
            if cls.kind == "interface":
                implementations = [(name, method.name) for name, entry in types.items()
                                   if (name, method.name) in declared and re.search(
                                       rf"\bimplements\s+{re.escape(cls.name)}\b", sources[Path(entry.source_path)])]
                if len(implementations) > 1:
                    ambiguous.add(origin)
                for impl in implementations:
                    edges[origin].add(impl)
                    edges[impl].add(origin)

    def reachable(start):
        """用集合处理递归方法、接口及实现之间的双向依赖。"""
        seen, pending = set(), list(start)
        while pending:
            key = pending.pop()
            if key not in seen:
                seen.add(key)
                pending.extend(edges[key] - seen)
        return seen

    entry = (controller.stem, symbol)
    if entry not in declared:
        raise ValueError(f"无法唯一定位 {controller.name} 的路由方法。")
    candidates = reachable({entry})
    # 从保留的业务方法反向确认共享边界，接口和实现必须同时保留。
    shared = reachable(declared - candidates)
    if entry in shared or (candidates - shared) & ambiguous:
        raise ValueError("目标路由仍被调用，或下游实现无法唯一定位，请先核对。")
    owners = defaultdict(set)
    for name, method in candidates - shared:
        owners[Path(types[name].source_path)].add(method)
    return owners


def java_deletion(root: Path, endpoints: dict[str, dict], target: str, name: str,
                  whole: bool) -> tuple[dict[Path, str | None], Path | None, set[Path]]:
    """返回待写入的精确内容、可整体清理的模块以及无法安全清理的引用。"""
    backend = checked_path(root, root / JAVA)
    route = _routes(endpoints.get(target, {}))
    group = {_routes(entry) for entry in endpoints.values()}
    controllers = {path: _read(root, path) for path in backend.rglob("*Controller.java")}
    routes = {}
    candidates = set()
    matched_controllers = set()
    for path, source in controllers.items():
        model = inspect_java_sources({path.as_posix(): source})
        routes[path] = _controller_routes(model.types)
        # 精确路径优先。目标已被移除时，仍能通过同组其它路由复查 Mapper 和 DTO。
        keys = {(verb, _path(url)) for verb, url in routes[path]}
        bases = {_path(base) for cls in model.types for base in _mapping_paths(cls.annotations) if base}
        if keys & group or (not keys and any(url in bases for _, url in group)):
            matched_controllers.add(path)
            candidates.add(_module(path, root))
    if not candidates:
        return {}, None, set()
    if len(candidates) != 1:
        raise ValueError("多个后端模块匹配当前接口分组，请先核对控制器归属。")
    module = checked_path(root, candidates.pop())
    local = {p: table for p, table in routes.items() if p.is_relative_to(module)}
    bound = [(path, method.name) for path, table in local.items()
             for (verb, url), pairs in table.items() if (verb, _path(url)) == route for _, method in pairs]
    if len(bound) > 1:
        raise ValueError("存在多个相同的后端路由，请先核对控制器。")
    mapped = {(verb, _path(url)) for table in local.values() for verb, url in table}
    sources = {path: _read(root, path) for path in module.rglob("*.java")}
    # 只有能从控制器追踪到整个目录时才整包删除，旁支文件、启动类均应保留。
    entire_module = (whole and mapped <= group and set(local) <= matched_controllers
                     and not any(module.rglob("*Application.java"))
                     and all(p in sources for p in module.rglob("*") if not p.is_dir()))
    if entire_module:
        owned = set(local)
        while owned != sources.keys():
            symbols = set(re.findall(r"\b\w+\b", "\n".join(_IMPORT.sub("", sources[p]) for p in owned)))
            additional = {p for p in sources.keys() - owned if p.stem in symbols}
            if not additional:
                entire_module = False
                break
            owned.update(additional)
    if bound and any(method.name == bound[0][1] and path == bound[0][0]
                     for path, table in local.items() for (verb, url), pairs in table.items()
                     if (verb, _path(url)) != route for _, method in pairs):
        raise ValueError("该方法还提供其它路由，无法单独删除。")
    symbol = bound[0][1] if bound else name
    owners = _method_owners(sources, bound[0][0], symbol) if bound and not entire_module else {}
    calls = re.compile(rf"\b{re.escape(symbol)}\s*\(")
    # 只清理明确归属的语句，不能把 A Mapper 的方法名套到 B Mapper 上。
    namespaces = {".".join(p.relative_to(backend).with_suffix("").parts): p for p in sources
                  if p.stem.endswith("Mapper") and (entire_module or p in owners
                                                    or (not bound and not calls.search(sources[p])))}
    operations = {ns: owners.get(path, {symbol}) for ns, path in namespaces.items()}
    resources = checked_path(root, root / "backend/src/main/resources")
    resources_xml = {p: _read(root, p) for p in resources.rglob("*.xml")}
    xml = {p: text for p, text in resources_xml.items() if any(ns in text for ns in namespaces)}
    edits: dict[Path, str | None] = {}
    blockers: set[Path] = set()
    external_java = {p: _read(root, p) for p in backend.rglob("*.java") if p not in sources}
    for path, methods in owners.items():
        updated = sources[path]
        for method in sorted(methods):
            updated = remove_java_function(updated, method)
            if updated is None:
                raise ValueError(f"{path.name} 无法唯一定位方法 {method}，请核对重载或语法。")
        edits[path] = updated
    if owners:
        # 有方法引用、未解析的间接调用或模块外调用时，宁可停止也不删除共享实现。
        for path, methods in owners.items():
            qualified = ".".join(path.relative_to(backend).with_suffix("").parts)
            for method in methods:
                usage = re.compile(rf"(?:\.\s*{re.escape(method)}\s*\(|::\s*{re.escape(method)}\b)")
                for other, text in sources.items():
                    remainder = edits.get(other, text)
                    if (other == path or path.stem in remainder) and usage.search(remainder):
                        # 不同接收者可有同名方法；已解析的普通调用由上面的调用图处理。
                        if re.search(rf"::\s*{re.escape(method)}\b", remainder) or re.search(
                                rf"\b{re.escape(path.stem[:1].lower() + path.stem[1:])}\s*\.\s*{re.escape(method)}\(", remainder):
                            blockers.add(other)
                blockers.update(other for other, text in external_java.items() if qualified in text and usage.search(text))
        if blockers:
            return {}, None, blockers
    for path, text in xml.items():
        updated = _mapper_change(text, operations, entire_module)
        if updated != text:
            edits[path] = updated
    removed_sql = [p for p in xml if p in edits]
    if not entire_module and not bound and len(removed_sql) > 1:
        raise ValueError("多个 Mapper XML 命中同一操作，请先核对归属。")
    if entire_module:
        # 其它模块仍导入该包时禁止整目录删除。
        package = ".".join(module.relative_to(backend).parts) + "."
        external = [p for p, text in {**external_java, **resources_xml}.items()
                    if package in text and p not in edits]
        if external:
            raise ValueError("其它模块仍在使用此接口模块，请先核对 " + "、".join(p.name for p in external))
        return edits, module, blockers

    # 只有刚刚移除的方法直接引用，且全工程没有其它使用者的 DTO 才属于目标。
    removed_types = set()
    dto_files = [p for p in sources if "dto" in p.relative_to(module).parts]
    for dto in dto_files:
        word = rf"\b{re.escape(dto.stem)}\b"
        used_by_removed = any(p in edits and re.search(word, _IMPORT.sub("", text))
                              and not re.search(word, _IMPORT.sub("", edits[p] or ""))
                              for p, text in sources.items())
        # 上次清理只完成了一部分时，用残留 SQL、同名专用类型和完整导入共同证明归属。
        imported = "import " + ".".join(dto.relative_to(backend).with_suffix("").parts) + ";"
        owned_orphan = (not bound and removed_sql and dto.stem in {symbol[:1].upper() + symbol[1:] + suffix
                                                   for suffix in ("Request", "Response", "DTO")}
                        and any(imported in text for text in sources.values()))
        if not used_by_removed and not owned_orphan:
            continue
        if any(re.search(word, _IMPORT.sub("", edits.get(p, text) or ""))
               for p, text in {**sources, **xml}.items() if p != dto):
            continue
        if any(re.search(word, text) for text in external_java.values()):
            continue
        if any(re.search(word, text) for p, text in resources_xml.items() if p not in xml):
            continue
        edits[dto] = None
        removed_types.add(dto.stem)
    if not bound and removed_sql and not removed_types:
        raise ValueError("找不到对应路由，无法确认残留 SQL 的归属，请先核对。")
    for path, original in sources.items():
        content = edits.get(path, original)
        if content is not None:
            affected = removed_types.copy()
            if removed_sql and path in local and {(_verb, _path(url)) for _verb, url in local[path]} & group:
                affected.add(route[0].title() + "Mapping")
            if any(namespaces[ns] == path and ns in xml[p] for ns in namespaces for p in removed_sql):
                affected.add("Param")
            final = _without_unused_imports(content, original, affected)
            if final != original:
                edits[path] = final
    return edits, None, blockers

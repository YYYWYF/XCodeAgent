"""把前端设计 Markdown 编译为经边界校验的任务切片。"""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path, PurePosixPath
import re

from app.services.business_acceptance import canonical_frontend_api_module_path
from app.services.page_identity import canonical_page_entry_path
from app.workspace.frontend_design_documents import design_digest

_SHARED_DIRS = {"components", "constants", "typings", "hooks", "utils"}
_UNSAFE_SEGMENT = re.compile(r'[<>:"\\|?*\[\]{}\x00-\x1f]')
_SYMBOL = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_PUBLIC_INTERFACE = re.compile(r"^\s*-\s*(?:公开接口|Public interface)\s*[:：]\s*`([^`]+)`\s*→\s*`([^`]+)`(?:\s+.*)?$", re.I)
_RESERVED = re.compile(r"(?i)(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])(?:\..*)?")
_SOURCE_SUFFIXES = {".ts", ".tsx", ".css", ".less", ".scss"}


def api_dependency_paths(api_keys):
    """为模型输入和设计校验提供同源的正式 API 身份到虚拟文件路径映射。"""
    return {f"api:{contract}:{endpoint}": canonical_frontend_api_module_path(contract)
            for contract, endpoint in sorted(api_keys)}


def design_api_keys(design):
    """读取冻结切片中由当前任务直接消费的正式 API 身份。"""
    return {tuple(item["identity"].split(":", 2)[1:]) for item in design["api_dependencies"]}


def table_rows(value: str, width: int) -> list[tuple[str, ...]]:
    """读取固定列数的 Markdown 数据行，不推断自由文本中的工程事实。"""
    if value == "none":
        return []
    rows = []
    for line in value.splitlines():
        if not line.startswith("|") or not line.endswith("|"):
            raise ValueError("前端详细设计列表必须使用约定的 Markdown 表格行。")
        row = tuple(item.strip() for item in line[1:-1].split("|"))
        if len(row) != width or not all(row) or row in rows:
            raise ValueError("前端详细设计表格包含无效或重复行。")
        rows.append(row)
    if len(rows) > 32:
        raise ValueError("前端详细设计单项列表超过上限。")
    return rows


def design_source_path(root: Path, relative: str, *, label: str = "前端设计路径") -> Path:
    """验证虚拟路径并逐层拒绝大小写别名、链接、junction 和保留文件名。"""
    parts = relative.split("/")
    if not all(part and not part.startswith(".") and not _UNSAFE_SEGMENT.search(part)
               and part == part.strip() and not part.endswith(".")
               and not _RESERVED.fullmatch(part) and part.casefold() != "node_modules" for part in parts):
        raise ValueError(f"{label}不规范：{relative}。")
    path = root
    for part in parts:
        if path.is_dir() and any(item.name.casefold() == part.casefold() and item.name != part for item in path.iterdir()):
            raise ValueError(f"{label}存在大小写冲突：{relative}。")
        path = path / part
        if path.is_symlink() or getattr(path, "is_junction", _no_junction)():
            raise ValueError(f"{label}含链接或 junction：{relative}。")
    if path.resolve() != path or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError(f"{label}必须是普通工程文件：{relative}。")
    return path


def _no_junction() -> bool:
    """旧 Python 仍由最终 resolve 检查目录重定向。"""
    return False


def public_exports(fields):
    """从历史导出表或共享契约中的公开接口定位文件与符号，不猜自由正文。"""
    if "Exports" in fields:
        return table_rows(fields["Exports"], 2)
    rows = [match.groups() for line in fields.get("Contract", "").splitlines()
            if (match := _PUBLIC_INTERFACE.fullmatch(line))]
    if len(rows) > 32 or len(set(rows)) != len(rows):
        raise ValueError("公共模块公开接口包含重复声明或超过上限。")
    return rows


def public_contract_body(contract):
    """比较公共模块正文时忽略接口清单的排版迁移，符号另作精确比较。"""
    return "\n".join(line for line in contract.splitlines() if not _PUBLIC_INTERFACE.fullmatch(line)).strip()


def _record(root, kind, identity, fields, managed):
    """按页面和共享模块各自的根目录解析文件和声明。"""
    is_page = kind == "Page"
    required = ("Technical Decisions", "State and Data Flow", "Verification") if is_page else ("Contract",)
    for name in required:
        if fields.get(name, "").strip().casefold() in {"", "none", "无", "暂无", "无变更", "无变化", "不适用", "n/a", "-", "—"}:
            raise ValueError(f"前端详细设计缺少必需设计内容：{identity} / {name}。")
    if not is_page and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", identity):
        raise ValueError(f"无效的前端公共模块 ID：{identity}。")
    entry = canonical_page_entry_path(identity) if is_page else None
    files = []
    for path, action, responsibility in table_rows(fields.get("Files", "none"), 3):
        parts = path.split("/")
        if (action not in {"add", "modify", "reuse"} or path.casefold() in managed
                or not path.startswith("frontend/src/") or PurePosixPath(path).suffix not in _SOURCE_SUFFIXES
                or len(parts) < 4
                or (is_page and not path.startswith(entry.rsplit("/", 1)[0] + "/"))
                or (not is_page and parts[2] not in _SHARED_DIRS)):
            raise ValueError(f"前端设计文件超出职责或受模板管理：{path}。")
        design_source_path(root, path)
        files.append({"path": path, "operation": action, "responsibility": responsibility})
    paths = {item["path"]: item["operation"] for item in files}
    if not files or len(paths) != len(files) or (is_page and paths.get(entry) not in {"add", "modify"}):
        raise ValueError(f"{identity} 缺少有效的设计文件或 canonical 页面入口。")
    legacy = "Imports" in fields or "Exports" in fields
    symbols = [(entry, "default")] if is_page and not legacy else public_exports(fields)
    exports = [{"path": path, "symbol": symbol} for path, symbol in symbols]
    if (not is_page and not exports) or any(e["path"] not in paths or not _SYMBOL.fullmatch(e["symbol"]) for e in exports):
        raise ValueError(f"{identity} 缺少与 Files 匹配的公开接口：在 Contract 写明“公开接口：`文件路径` → `导出符号`”。")
    return {
        "id": identity, "entry": entry, "files": files,
        "exports": exports, "dependencies": [row[0] for row in table_rows(fields.get("Dependencies", "none"), 1)],
        "required_imports": [{"from": source, "to": target}
                             for source, target in table_rows(fields.get("Imports", "none"), 2)],
        "design_version": 1 if legacy else 2,
        "technical_decisions": fields.get("Technical Decisions", fields.get("Contract")),
        "state_and_data_flow": fields.get("State and Data Flow"),
        "verification": fields.get("Verification"),
    }


def compile_design(workspace, sections, *, page_ids, api_keys, page_api_keys, managed_paths=()):
    """校验完整设计和正式 API 归属，冻结当前页面及其共享闭包的切片。"""
    root = Path(workspace).resolve(strict=True)
    managed = {str(item).casefold() for item in managed_paths}
    records = {key: _record(root, *key, value, managed) for key, value in sections.items()}
    pages = {identity: value for (kind, identity), value in records.items() if kind == "Page"}
    modules = {identity: value for (kind, identity), value in records.items() if kind == "Shared Module"}
    owners = {}
    spellings = {}
    for key, record in records.items():
        for file in record["files"]:
            path = file["path"].casefold()
            if path in owners:
                raise ValueError(f"前端设计文件重复归属：{file['path']}。")
            owners[path] = key
            # 尚未创建的文件也要阻止 Windows 目录大小写别名。
            parts = file["path"].split("/")
            for length in range(1, len(parts) + 1):
                spelling = "/".join(parts[:length])
                if spellings.setdefault(spelling.casefold(), spelling) != spelling:
                    raise ValueError(f"前端设计路径大小写不一致：{spelling}。")
    missing = set(page_ids) - pages.keys()
    if missing:
        raise ValueError(f"缺少当前页面的详细设计：{', '.join(sorted(missing))}。")
    graph = {identity: [item for item in record["dependencies"] if not item.startswith("api:")]
             for identity, record in modules.items()}
    if any(set(deps) - modules.keys() for deps in graph.values()):
        raise ValueError("前端公共模块引用了未知模块。")
    try:
        order = list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise ValueError("前端公共模块存在循环依赖。") from exc
    api_paths = api_dependency_paths(api_keys)
    module_slices = {key: _slice(modules[key], modules, api_paths) for key in order}
    selected = set()
    page_slices = {}
    for page_id, page in pages.items():
        page_modules = _include_dependencies(page["dependencies"], graph)
        _compile_page_apis(page, page_modules, module_slices, page_api_keys, api_paths)
        page_slices[page_id] = _slice(page, modules, api_paths)
        if page_id in page_ids:
            selected.update(page_modules)
    return {
        **{f"frontend:shared:{key}": module_slices[key] for key in order if key in selected},
        **{f"page:{key}": page_slices[key] for key in page_ids},
    }


def _include_dependencies(dependencies, graph):
    """遍历公共模块闭包；独立的拓扑校验负责拒绝环。"""
    selected = set()
    pending = list(dependencies)
    while pending:
        identity = pending.pop()
        if identity.startswith("api:") or identity in selected:
            continue
        if identity not in graph:
            raise ValueError(f"未知前端公共模块：{identity}。")
        selected.add(identity)
        pending.extend(graph[identity])
    return selected


def design_dependency_closures(sections):
    """从完整 Markdown 设计计算每个页面经直接依赖或公共模块可达的模块。"""
    dependencies = {key: [row[0] for row in table_rows(fields.get("Dependencies", "none"), 1)]
                    for key, fields in sections.items()}
    graph = {key: values for (kind, key), values in dependencies.items() if kind == "Shared Module"}
    return {key: _include_dependencies(values, graph)
            for (kind, key), values in dependencies.items() if kind == "Page"}


def _compile_page_apis(page, page_modules, module_slices, page_api_keys, api_paths):
    """页面直接 API 只从正式集合扣除公共模块闭包已承接的部分。"""
    page_id = page["id"]
    if page_id not in page_api_keys:
        raise ValueError(f"正式页面 API 映射缺失：{page_id}。")
    formal = {f"api:{contract}:{endpoint}" for contract, endpoint in page_api_keys[page_id]}
    if missing := formal - api_paths.keys():
        raise ValueError(f"{page_id} 的正式 API 契约冲突，引用的 API 不存在：{', '.join(sorted(missing))}。")
    if direct := [key for key in page["dependencies"] if key.startswith("api:")]:
        raise ValueError(f"{page_id} 的 Dependencies 仅可声明公共模块；页面 API 由正式契约确定：{', '.join(direct)}。")
    delegated = {api["identity"] for key in page_modules for api in module_slices[key]["api_dependencies"]}
    if outside := delegated - formal:
        raise ValueError(f"{page_id} 的公共模块使用了当前正式页面契约以外的 API：{', '.join(sorted(outside))}。")
    page["dependencies"].extend(sorted(formal - delegated))


def _slice(record, modules, api_paths):
    """冻结公开接口及精确直接依赖；历史设计额外保留原引用边。"""
    shared = [modules[key] for key in record["dependencies"] if not key.startswith("api:")]
    apis = [key for key in record["dependencies"] if key.startswith("api:")]
    unknown_apis = sorted(set(apis) - api_paths.keys())
    if unknown_apis:
        raise ValueError(f"{record['id']} 使用了当前正式范围以外的 API：{', '.join(unknown_apis)}。"
                         f"当前可用 API：{json.dumps(api_paths, ensure_ascii=False, sort_keys=True)}。")
    if record["design_version"] == 1:
        _validate_legacy_imports(record, shared, apis, api_paths)
    result = {
        **record,
        "shared_dependencies": [{"module_id": module["id"], "exports": module["exports"],
                                 "paths": [item["path"] for item in module["files"]]} for module in shared],
        "api_dependencies": [{"identity": key, "path": api_paths[key]} for key in apis],
    }
    result["slice_digest"] = slice_digest(result)
    return result


def slice_digest(result):
    """文件操作随工程状态变化，切片身份只绑定职责、设计和依赖证据。"""
    semantic = {key: value for key, value in result.items() if key not in {"files", "slice_digest"}}
    semantic["files"] = [{"path": item["path"], "responsibility": item["responsibility"]} for item in result["files"]]
    return design_digest(json.dumps(semantic, ensure_ascii=False, sort_keys=True))


def _validate_legacy_imports(record, shared, apis, api_paths):
    """用原规则验证历史文档明确冻结的直接引用及可达性。"""
    owned = {item["path"] for item in record["files"]}
    shared_paths = [{e["path"] for e in module["exports"]} for module in shared]
    allowed = owned | set().union(*shared_paths) | {api_paths[key] for key in apis}
    imports = record["required_imports"]
    for edge in imports:
        reason = ("来源未在本节 Files 声明" if edge["from"] not in owned else
                  "不允许文件自引用" if edge["from"] == edge["to"] else
                  "目标不属于本节文件或已声明直接依赖的允许文件" if edge["to"] not in allowed else None)
        if reason:
            raise ValueError(f"{record['id']} 声明了跨越工程权限的引用：{edge['from']} -> {edge['to']}；{reason}。"
                             f"允许来源：{json.dumps(sorted(owned), ensure_ascii=False)}；"
                             f"允许目标：{json.dumps(sorted(allowed), ensure_ascii=False)}；"
                             "Imports 仅声明工作区文件路径，不包含 react、ahooks、antd 等第三方包；"
                             "引用 API 或公共模块前须在 Dependencies 声明直接依赖。")
    reachable = {record["entry"]} if record["entry"] else {e["path"] for e in record["exports"]}
    for _ in range(len(owned)):
        updated = reachable | {edge["to"] for edge in imports if edge["from"] in reachable}
        if updated == reachable:
            break
        reachable = updated
    missing_files = sorted(owned - reachable)
    missing_modules = [module["id"] for module, paths in zip(shared, shared_paths) if not paths & reachable]
    missing_apis = {key: api_paths[key] for key in apis if api_paths[key] not in reachable}
    if missing_files or missing_modules or missing_apis:
        raise ValueError(f"{record['id']} 的私有文件或声明依赖无法从入口/导出到达。"
                         f"未连通文件：{json.dumps(missing_files, ensure_ascii=False)}；"
                         f"未连通公共模块：{json.dumps(missing_modules, ensure_ascii=False)}；"
                         f"未连通 API：{json.dumps(missing_apis, ensure_ascii=False, sort_keys=True)}。"
                         "请在 Imports 声明从页面入口或模块导出可达的实际直接文件引用，不要删除真实依赖以绕过校验。")

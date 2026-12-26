"""按本轮快照和实际路由清理接口，预览与执行共用同一份变更计划。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.development_change_snapshot import read_change_snapshot
from app.services.business_acceptance_verifiers.typescript_ast import inspect_typescript_sources
from app.services.development_deletion import checked_path
from app.services.endpoint_java_deletion import java_deletion
from app.services.endpoint_partial_deletion import remove_typescript_function

APIS_DIR_RELATIVE = Path("frontend/src/apis")


@dataclass
class EndpointDeletionPreview:
    """描述一次接口（或整个契约）删除将影响哪些文件，供确认与结果展示。"""

    contract_id: str
    endpoint_id: str
    endpoint_label: str
    files: list[str] = field(default_factory=list)
    contract_removed: bool = False
    backend_module: str = ""
    referenced_by: list[str] = field(default_factory=list)
    edits: dict[Path, str | None] = field(default_factory=dict, repr=False)

    @property
    def removable(self) -> bool:
        """至少命中一个可删除目标时才允许执行，避免空操作被当成成功。"""

        return bool(self.files or self.backend_module)

    def to_payload(self) -> dict[str, Any]:
        """转换为 AG-UI 状态的 camelCase 载荷。"""

        return {
            "apiContractId": self.contract_id,
            "endpointId": self.endpoint_id,
            "endpointLabel": self.endpoint_label,
            "files": list(self.files),
            "contractRemoved": self.contract_removed,
            "backendModule": self.backend_module,
            "referencedBy": list(self.referenced_by),
            "removable": self.removable,
        }


def _camel(value: str) -> str:
    """把契约 id 转换成前端 API 文件名使用的驼峰形式。

    契约 id 的命名是 `access_card_contract` 这类下划线风格，前端产物文件名为
    `accessCardContractApi.ts`，需要保持同一条转换规则才能精确定位。
    """

    segments = [segment for segment in str(value or "").split("_") if segment]
    if not segments:
        return ""
    return segments[0] + "".join(segment[0].upper() + segment[1:] for segment in segments[1:])


def _snapshot_endpoints(workspace: str | Path) -> dict[str, dict[str, str]]:
    """读取本轮变更快照里的接口变更类型（contractId → endpointId → status）。"""

    snapshot = read_change_snapshot(workspace) or {}
    raw = snapshot.get("endpoints")
    if not isinstance(raw, dict):
        return {}
    return {
        str(contract_id): {
            str(endpoint_id): str(status)
            for endpoint_id, status in (endpoints or {}).items()
            if isinstance(endpoints, dict)
        }
        for contract_id, endpoints in raw.items()
        if isinstance(endpoints, dict)
    }


def _technical_endpoints(workspace: str | Path) -> dict[str, dict[str, dict[str, Any]]]:
    """读取正式技术规划里的接口定义，用于取展示名称与 HTTP 身份。"""

    path = Path(workspace).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR / "plans/technical-plan.json"
    if not path.is_file():
        return {}
    try:
        from app.workspace.technical_plan_documents import read_technical
        plan = read_technical(path).plan
    except (OSError, UnicodeError, ValueError):
        return {}
    result = _endpoint_index(plan)
    # 本轮快照也可能记录已经移出正式清单的接口。只从迭代交接基线取这些目标的路由。
    deleted = {(contract, key) for contract, entries in _snapshot_endpoints(workspace).items()
               for key, status in entries.items() if status == "deleted" and key not in result.get(contract, {})}
    if deleted:
        from app.services.technical_plan_carryover import read_technical_plan_carryover
        baseline = _endpoint_index(read_technical_plan_carryover(workspace) or {})
        for contract, key in deleted:
            if key in baseline.get(contract, {}):
                result.setdefault(contract, {})[key] = baseline[contract][key]
    return result


def _endpoint_index(plan: dict) -> dict[str, dict[str, dict[str, Any]]]:
    """按稳定分组和接口 ID 索引，重复身份不能用后一项覆盖前一项。"""
    result = {}
    for contract in plan.get("api_contracts") or []:
        key = contract["id"]
        entries = contract.get("endpoints") or []
        endpoints = {item["id"]: {**item, "contractName": contract.get("name") or key} for item in entries}
        if key in result or len(endpoints) != len(entries):
            raise ValueError("接口分组或接口身份重复，无法安全确认删除范围。")
        result[key] = endpoints
    return result


def deleted_endpoint_targets(workspace: str | Path) -> dict[str, str]:
    """仅列出本轮快照指定、可查到正式身份的待删除接口。"""

    snapshot = _snapshot_endpoints(workspace)
    technical = _technical_endpoints(workspace)
    targets: dict[str, str] = {}
    for contract_id, endpoints in snapshot.items():
        contract_endpoints = technical.get(contract_id)
        if not contract_endpoints:
            continue
        for endpoint_id, status in endpoints.items():
            if status != "deleted":
                continue
            endpoint = contract_endpoints.get(endpoint_id) or {}
            label = (
                str(endpoint.get("summary") or "").strip()
                or f"{endpoint.get('method') or ''} {endpoint.get('path') or ''}".strip()
                or endpoint_id
            )
            targets[f"{contract_id}::{endpoint_id}"] = label
    return targets


def _endpoint_function_name(endpoint_id: str) -> str:
    """从接口 id 取出请求函数名，并把 snake_case 统一为生成代码的 lowerCamelCase。"""

    _, _, function = str(endpoint_id or "").rpartition(".")
    return _camel(function.strip())


def _api_client_file(root: Path, contract_id: str) -> Path:
    """按契约 id 推导前端 API 客户端文件路径。

    契约 id 本身已带 `..._contract` 后缀，转驼峰后文件名形如
    `greetingContractApi.ts`，因此这里只追加 `Api.ts`，不能再拼一次 `Contract`。
    """

    return root / APIS_DIR_RELATIVE / f"{_camel(contract_id)}Api.ts"


def _client_edits(root: Path, contract: str, targets: dict[str, dict],
                  whole: bool) -> tuple[dict[Path, str | None], set[Path]]:
    """按 HTTP 方法和路径定位请求函数，检查移除后的调用方，保留共享导出。"""
    from tree_sitter_language_pack import get_parser

    api = checked_path(root, _api_client_file(root, contract))
    edits: dict[Path, str | None] = {}
    routes = {(item["method"].upper(), re.sub(r"\{[^}]+\}", "{}", item["path"])): _endpoint_function_name(key)
              for key, item in targets.items()}
    if len(routes) != len(targets):
        raise ValueError("存在重复的接口路由，请核对归属。")
    names = set()
    matched = set()
    if api.is_file():
        text = api.read_bytes().decode("utf-8")
        updated = text
        for function in inspect_typescript_sources({api.as_posix(): text}).functions:
            http = [(call.method.upper(), re.sub(r"\$?\{[^}]+\}", "{}", call.path.split("?")[0]))
                    for call in function.calls if call.method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}]
            hits = set(http) & routes.keys()
            if not hits:
                if function.export_symbol in routes.values():
                    raise ValueError(f"{api.name} 内同名函数无法匹配待删接口，请先核对。")
                continue
            if len(http) != 1 or hits & matched:
                raise ValueError(f"{api.name} 内请求归属不唯一，请先核对。")
            matched.update(hits)
            names.add(function.export_symbol)
            remaining = remove_typescript_function(updated, function.export_symbol)
            if remaining is None:
                raise ValueError(f"{api.name} 无法安全移除请求函数，请先核对。")
            updated = remaining
        if updated != text:
            tree = get_parser("typescript").parse(updated.encode()).root_node
            if tree.has_error:
                raise ValueError(f"{api.name} 清理后语法不完整。")
            imports_only = all(node.type in {"import_statement", "comment"} for node in tree.named_children)
            edits[api] = None if whole and imports_only else updated

    names.update(routes[route] for route in routes.keys() - matched)
    refs: set[Path] = set()
    word = re.compile(r"(?<![\w$])(?:" + "|".join(map(re.escape, names)) + r")(?![\w$])")
    for path in checked_path(root, root / "frontend/src").rglob("*"):
        if path.suffix not in {".ts", ".tsx", ".js", ".jsx"}:
            continue
        content = edits[path] if path in edits else checked_path(root, path).read_bytes().decode("utf-8")
        if not content:
            continue
        if ((path == api or api.stem in content) and word.search(content)
                or (whole and edits.get(api) is None and (api in edits or not api.exists()) and api.stem in content)):
            refs.add(path)
        # 直接请求绕过客户端时也要报告，HTTP 方法不同的共用 URL 互不影响。
        for verb, expected in routes:
            if verb.lower() not in content or expected.split("{")[0] not in content:
                continue
            paths = re.findall(r"\." + re.escape(verb.lower()) +
                               r"(?:<[^;()]+>)?\s*\(\s*['\x60\"]([^'\x60\"]+)", content)
            if any(re.sub(r"\$?\{[^}]+\}", "{}", url.split("?")[0]) == expected for url in paths):
                refs.add(path)
    return edits, refs


def has_endpoint_code(root: Path, plan: dict, contract: str, target: str) -> bool:
    """首轮发布前只查真实开发痕迹，不能依赖尚未写入的正式规划或删除快照。"""
    endpoints = _endpoint_index(plan).get(contract, {})
    endpoint = endpoints.get(target, {})
    name = _endpoint_function_name(target)
    client = checked_path(root, _api_client_file(root, contract))
    # 导出符号能证明开发过，但不足以授权删除。执行时仍需验证 HTTP 身份。
    if client.is_file() and remove_typescript_function(client.read_bytes().decode("utf-8"), name) is not None:
        return True
    if not endpoint.get("method") or not endpoint.get("path"):
        return False
    edits, refs = _client_edits(root, contract, {target: endpoint}, False)
    if edits or refs:
        return True
    backend, _, blockers = java_deletion(root, endpoints, target, name, False)
    return bool(backend or blockers)


def preview_endpoint_deletion(
    workspace: str | Path, contract_id: str, endpoint_id: str
) -> EndpointDeletionPreview:
    """只读预演：列出该接口删除会触及的文件，不做任何修改。"""

    root = Path(workspace).expanduser().resolve()
    technical = _technical_endpoints(root).get(contract_id) or {}
    endpoint = technical.get(endpoint_id) or {}
    label = (
        str(endpoint.get("summary") or "").strip()
        or f"{endpoint.get('method') or ''} {endpoint.get('path') or ''}".strip()
        or endpoint_id
    )
    preview = EndpointDeletionPreview(
        contract_id=contract_id, endpoint_id=endpoint_id, endpoint_label=label,
    )
    name = _endpoint_function_name(endpoint_id)
    if not name or not re.fullmatch(r"[\w$]+", name) or not re.fullmatch(r"[\w.-]+", contract_id):
        raise ValueError("接口标识不能安全定位代码。")
    if not endpoint or not endpoint.get("path") or not endpoint.get("method"):
        raise ValueError("缺少接口的正式方法或路径，无法安全判断代码归属。")
    statuses = _snapshot_endpoints(root).get(contract_id, {})
    preview.contract_removed = (technical.keys() == statuses.keys()
                                and all(value == "deleted" for value in statuses.values()))
    backend, module, remaining = java_deletion(root, technical, endpoint_id, name, preview.contract_removed)
    # 后端只移除单个方法时，不能连带登记整个分组。
    if not module and len(technical) > 1:
        preview.contract_removed = False
    targets = technical if preview.contract_removed else {endpoint_id: endpoint}
    if any(not item.get("method") or not item.get("path") for item in targets.values()):
        raise ValueError("缺少分组接口的正式方法或路径，无法安全判断代码归属。")
    frontend, refs = _client_edits(root, contract_id, targets, preview.contract_removed)
    preview.edits = {**frontend, **backend}
    preview.files = sorted(path.relative_to(root).as_posix() for path in preview.edits)
    if module:
        preview.backend_module = module.relative_to(root).as_posix()
    preview.referenced_by = sorted(path.relative_to(root).as_posix() for path in refs | remaining)
    return preview

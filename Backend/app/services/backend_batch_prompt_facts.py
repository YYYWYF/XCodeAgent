"""把后端各批次已授权的预读结果整理成首轮模型输入。"""

from collections import defaultdict
import json

from app.services.backend_endpoint_facts import endpoint_fact_lines
from app.services.backend_business_schema import schema_lines
from app.services.frozen_contract_catalog import ContractCatalogEntry
from app.services.frozen_contract_reader_contracts import FrozenContractFragment


def backend_prefetch_catalog(catalog, controller: bool) -> tuple[ContractCatalogEntry, ...]:
    """路由批只预读正式接口和权限，业务与骨架按各自授权的设计片段预读。"""

    selected = []
    for entry in catalog:
        if controller and entry.kind == "authorization_slice":
            selected.append(entry)
        elif entry.kind == "api_contract":
            prefix = ("/endpoints/", "/schemas/") if controller else "/schemas/"
            routes = tuple(selector for selector in entry.selectors if selector.startswith(prefix))
            if routes:
                selected.append(entry.model_copy(update={"selectors": routes}))
        elif not controller and entry.kind == "endpoint_api_design":
            selected.append(entry)
    return tuple(selected)


def backend_preload_text(fragments: tuple[FrozenContractFragment, ...], catalog, endpoint_ids) -> str:
    """合并同一授权片段的分页，按事实类别展示当前批次已读到的内容。"""
    kinds = {entry.ref_id: entry.kind for entry in catalog}
    groups = defaultdict(list)
    for page in fragments:
        groups[page.source_ref, page.selector].append(page)

    lines = ["# 冻结的规划事实（只读）"]
    designs = {}
    snapshot_parts = defaultdict(dict)
    routes = []
    schemas = []
    permissions = []
    partial = []
    for (ref, selector), pages in groups.items():
        content = "".join(page.content for page in pages)
        if not pages[-1].complete:
            partial.extend([f"{ref} {selector}", content, f"nextCursor：{pages[-1].next_cursor}"])
            continue
        value = json.loads(content)
        if kinds[ref] == "endpoint_api_design":
            if selector == "/":
                designs[ref] = value
            elif selector.startswith("/sourceSnapshots/"):
                _, _, index, *field = selector.split("/")
                if field:
                    snapshot_parts[ref, index][field[-1]] = value
                else:
                    designs.setdefault(ref, {}).setdefault("sourceSnapshots", []).append(value)
            else:
                # Foundation 只获授权端点身份和数据源；按合同引用组合，避免混用不同接口的表。
                designs.setdefault(ref, {})[selector.removeprefix("/")] = value
        elif selector.startswith("/endpoints/"):
            routes.append(value)
        elif selector.startswith("/schemas/"):
            name = selector[len("/schemas/"):].replace("~1", "/").replace("~0", "~")
            schemas.extend([f"### {name}", *schema_lines(value)])
        elif kinds[ref] == "authorization_slice":
            for binding in value.get("endpoints", []):
                if binding.get("endpointId") in endpoint_ids and binding not in permissions:
                    permissions.append(binding)
    connections = defaultdict(list)
    for (ref, index), snapshot in snapshot_parts.items():
        endpoint_id = designs.get(ref, {}).get("endpointId") or ref
        source = snapshot.get("sourceId") or f"{ref}/sourceSnapshots/{index}"
        connection = (json.dumps(snapshot["connection"], ensure_ascii=False, separators=(",", ":"))
                      if "connection" in snapshot else "")
        connections[source, snapshot.get("name", ""), connection].append(endpoint_id)
    for (source, name, connection), ids in connections.items():
        lines.extend([f"## 共享 Client {name}（{source}）", "关联接口：" + "、".join(dict.fromkeys(ids))])
        if connection:
            lines.append("连接配置：" + connection)
    for ref, design in designs.items():
        if set(design) == {"endpointId"} and any(key[0] == ref for key in snapshot_parts):
            continue
        if not design.get("endpointId"):
            lines.append("合同引用：" + ref)
        lines.extend(endpoint_fact_lines(design))
    for endpoint in routes:
        lines.extend(endpoint_fact_lines({"endpointContract": endpoint}, route=True))
    if schemas:
        lines.extend(["## 请求与响应字段", *schemas])
    if permissions:
        lines.append("## 接口资源权限")
        lines.extend(json.dumps(binding, ensure_ascii=False, separators=(",", ":")) for binding in permissions)
    if partial:
        lines.extend(["## 尚未读完的合同片段", *partial])
    return "\n".join(lines)

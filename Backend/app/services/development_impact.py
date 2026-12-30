"""只比较目标实际承担的开发要求，页面只接收对外接口的影响。"""

import json

from app.domain.api_design import EndpointApiDesign
from app.services.api_design_fingerprint import api_design_content
from app.services.development_plan_comparison import _digest, endpoint_content, page_dependencies, plan_content
from app.services.endpoint_design_carryover import read_endpoint_design_carryover
from app.workspace.endpoint_design_documents import endpoint_design_path, read_endpoint_design
from app.workspace.legacy_endpoint_designs import legacy_name, legacy_payload, mapping_read_path


def _mapping(workspace, plan, group, endpoint, carried):
    """只采信身份相符、仍能通过正式映射校验的设计，快照不存储连接信息。"""
    from app.services.api_design import _validate_persisted_design

    pair = group["id"], endpoint["id"]
    path = endpoint_design_path(workspace, *pair)
    try:
        if carried is not None:
            if path.name in carried:
                model = EndpointApiDesign.model_validate_json(carried[path.name])
            else:
                name = legacy_name(*pair)
                if not name or name not in carried:
                    return None
                model = EndpointApiDesign.model_validate(legacy_payload(json.loads(carried[name]), *pair))
            design = model.model_dump(mode="json", by_alias=True, exclude_none=True)
        else:
            if not mapping_read_path(path, *pair).is_file():
                return None
            design = read_endpoint_design(workspace, *pair, require_current=False)
        if not design or (design["apiContractId"], design["endpointId"]) != pair:
            return "invalid"
        _validate_persisted_design(plan, group, endpoint, design)
        content = api_design_content(design)
        # 对外契约由 endpoint_content 独立比较，映射只承担实际读写行为。
        content.pop("endpointContract", None)
        return _digest(content)
    except (ValueError, OSError, KeyError, TypeError):
        return "invalid"


def _surface(content, permission):
    """提取页面依赖的契约。可选参数与响应属性单独索引，只允许单向兼容的扩充。"""
    endpoint = dict(content["endpoint"])
    endpoint.pop("summary", None)
    params = endpoint.pop("parameters", [])
    optional = [p for p in params if p.get("in") == "query" and p.get("required") is False]
    endpoint["parameters"] = [p for p in params if p not in optional]
    extra = {f"query:{p['name']}": _digest(p) for p in optional}
    # 请求和响应可能共用类型。仅对响应独占的对象放宽新增属性，原字段约束一律保留。
    request = endpoint_content({**content["contract"], "schemas": content["schemas"]},
                               {**content["endpoint"], "response_schema_ref": None})["schemas"]
    schemas = dict(content["schemas"])
    for name, schema in schemas.items():
        if name in request or not isinstance(schema.get("properties"), dict):
            continue
        required = set(schema.get("required", []))
        for prop, field in schema["properties"].items():
            extra[_digest([name, prop])] = _digest([field, prop in required])
        schemas[name] = {k: v for k, v in schema.items() if k not in {"properties", "required"}}
    return {"core": _digest([content["contract"], endpoint, schemas, permission]), "extra": extra}


def comparison_inputs(workspace, technical, products, *, previous=False):
    """跨迭代和同轮重确认使用同一份按目标拆分的证据，不保存源码或映射原文。"""
    carried = read_endpoint_design_carryover(workspace) if previous else None
    bindings = (technical.get("authorization_manifest") or {}).get("bindings", {})
    result, public = {}, {}
    shapes = {row["id"]: _digest(plan_content(row)) for row in technical.get("entities", [])
              if row.get("_change_status") != "deleted"}
    for group in technical.get("api_contracts", []):
        if group.get("_change_status") == "deleted":
            continue
        for endpoint in group.get("endpoints", []):
            if endpoint.get("_change_status") == "deleted":
                continue
            eid = endpoint["id"]
            content = endpoint_content(group, endpoint)
            shell = content["contract"]
            entities = shell.pop("entity_ids", [])
            permission = [row for row in bindings.get("endpoints", []) if row["endpointId"] == eid]
            public.setdefault(eid, {})[group["id"]] = _surface(content, permission)
            result[f"endpoint:{group['id']}:{eid}"] = {
                "core": _digest([content, permission]), "entities": {key: shapes.get(key) for key in entities},
                "mapping": _mapping(workspace, technical, group, endpoint, carried),
            }
    pages = {page["pageId"]: page for page in technical.get("pages", [])}
    for pid, product in products.items():
        page = pages.get(pid, {})
        if page.get("_change_status") == "deleted" or product.get("_change_status") == "deleted":
            continue
        refs = dict(page.get("references") or {})
        dependencies = {eid: public.get(eid, {}) for eid in page_dependencies(refs)}
        rows = refs.pop("endpoint_dependencies", [])
        notes = {row["endpoint_id"]: {"initial": row.get("required_for_initial_load", False),
                                       "text": _digest([row.get("usage"), row.get("trigger")])} for row in rows}
        refs["endpoint_dependencies"] = [{k: v for k, v in row.items()
                                         if k not in {"required_for_initial_load", "usage", "trigger"}} for row in rows]
        permission = [row for kind in ("pages", "actions") for row in bindings.get(kind, []) if row["pageId"] == pid]
        result[f"page:{pid}"] = {
            "core": _digest(plan_content([product, {**page, "references": refs}, permission])),
            "dependencies": dependencies, "notes": notes,
        }
    return result


def _compatible(before, after):
    """已有调用契约必须完整保留，新增可选输入或额外返回值不要求调用方改写。"""
    return (before["core"] == after["core"]
            and before["extra"].items() <= after["extra"].items())


def compare_target(key, before, after, covers):
    """分别返回是否要改和暂不能判断的原因；未证实的变化不放过测试门禁。"""
    if before["core"] != after["core"]:
        return "modified", ""
    if key.startswith("endpoint:"):
        old, new = before["mapping"], after["mapping"]
        if new == "invalid" or (old and not new):
            return "modified", "接口映射缺失或失效，请重新检查数据来源和字段映射。"
        if old != new:
            return "modified", ""
        original, current = before["entities"], after["entities"]
        if any(original[k] != current[k] for k in original.keys() & current.keys()):
            return "modified", ""
        if original != current and not new:
            return "modified", "关联实体已变化，缺少可核验的接口映射。"
        return "unchanged", ""

    if before["dependencies"].keys() != after["dependencies"].keys():
        return "modified", ""
    for eid, groups in after["dependencies"].items():
        prior = before["dependencies"].get(eid, {})
        if groups.keys() != prior.keys() or any(not _compatible(prior[g], groups[g]) for g in groups):
            return "modified", ""
    for eid, note in after["notes"].items():
        old = before["notes"].get(eid)
        if old == note:
            continue
        groups = after["dependencies"][eid]
        if old and old["initial"] and not note["initial"]:
            return "modified", ""
        # 只有新增首屏要求能由自动请求证明。调用本身不能证明新的用途或触发语义。
        if (not old or old["text"] != note["text"] or not note["initial"] or len(groups) != 1
                or not covers(key.removeprefix("page:"), next(iter(groups)), eid)):
            return "modified", f"接口 {eid} 的调用要求有变化，无法从当前页面和客户端确认已满足。"
    return "unchanged", ""

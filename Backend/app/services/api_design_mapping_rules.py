"""当前 Endpoint 映射的来源遍历与身份校验。"""

from collections.abc import Mapping
from typing import Any


def database_query_leaves(query: Any) -> list[Mapping[str, Any]]:
    """按树顺序读取查询条件叶子，不丢失重复列或参数。"""

    if not isinstance(query, Mapping):
        return []
    leaves: list[Mapping[str, Any]] = []
    for item in query.get("items", ()) if isinstance(query.get("items"), (list, tuple)) else ():
        if not isinstance(item, Mapping):
            continue
        if item.get("kind") == "condition":
            leaves.append(item)
        elif item.get("kind") == "group":
            children = item.get("items")
            if isinstance(children, (list, tuple)):
                leaves.extend(child for child in children if isinstance(child, Mapping))
    return leaves


def _parameters(endpoint: dict) -> dict | None:
    """按位置和参数名比对请求参数，说明文案和排列顺序不影响映射。"""
    parameters = endpoint.get("parameters", [])
    if not isinstance(parameters, list):
        return None
    result = {}
    for param in parameters:
        if not isinstance(param, dict) or not isinstance(param.get("schema"), dict):
            return None
        key = (str(param.get("in", "")), str(param.get("name", "")))
        if key in result or not all(key):
            return None
        result[key] = {k: v for k, v in param.items() if k != "description"}
        result[key]["schema"] = {k: v for k, v in param["schema"].items() if k != "description"}
    return result


def endpoint_change_reason(previous: dict, current: dict) -> str:
    """就绪检查和构建共用同一接口比较，保留方法、路径、参数和其他执行约束。"""
    if not previous or previous.get("id") != current.get("id"):
        return "映射对应的接口标识已变化，请重新配置。"
    if previous == current:
        return ""
    old, new = _parameters(previous), _parameters(current)
    if old is None or new is None:
        return "接口参数定义无效，请检查技术规划。"
    changes = []
    for key in sorted(old.keys() | new.keys()):
        if old.get(key) == new.get(key):
            continue
        label = f"{key[0]} 参数 {key[1]}"
        if key not in old:
            changes.append(f"新增 {label}")
        elif key not in new:
            changes.append(f"已删除 {label}")
        else:
            changes.append(f"{label} 的类型或约束已变化")
    labels = {"method": "请求方法", "path": "接口路径", "request_schema_ref": "请求体",
              "response_schema_ref": "响应体", "authentication": "登录要求", "error_codes": "错误码"}
    for key in sorted((previous.keys() | current.keys()) - {"name", "summary", "description", "parameters"}):
        if previous.get(key) != current.get(key):
            changes.append(f"{labels.get(key, key)}已变化")
    return "，".join(changes) + "，请检查并重新确认映射。" if changes else ""


def mapping_field_changes(expected: dict, actual: dict, *, allow_unmapped_requests: bool) -> str:
    """按字段身份合并缺项、删除和约束变化，避免只报第一个问题或展示内部元组。"""
    changes = []
    for key in sorted(expected.keys() | actual.keys()):
        side, location, path = key
        label = {"response_body": "返回字段", "request_body": "请求字段"}.get(location, f"{location} 参数")
        field = f"{label} {path}"
        if key not in expected:
            changes.append(f"{field} 已删除，请移除原映射")
        elif key not in actual:
            if side != "request" or not allow_unmapped_requests:
                changes.append(f"{field} 缺少映射，请补充配置")
        elif actual[key]["type"] != expected[key]["type"]:
            changes.append(f"{field} 类型从 {actual[key]['type']} 变为 {expected[key]['type']}，请重新配置")
        elif actual[key]["required"] != expected[key]["required"]:
            changes.append(f"{field} 的必填要求已变化，请检查映射")
    return "。".join(changes) + "。" if changes else ""


def mapping_sources(mapping: dict[str, Any]) -> list[dict[str, Any]]:
    """读取当前格式的全部真实来源，不读取历史单来源字段。"""
    return [item for item in mapping.get("sourceFields", []) if isinstance(item, dict)]


def mapping_business_description(mapping: dict[str, Any]) -> str:
    """读取来源处理或纯业务说明，统一空值与首尾空白处理。"""
    if mapping.get("mappingType") == "value_mapping":
        from app.services.api_design_values import value_rule_summary
        return value_rule_summary(mapping.get("right"))
    if mapping.get("mappingType") == "source_mapping" and mapping.get("processingType") != "direct":
        from app.services.api_design_values import value_rule_summary
        return value_rule_summary({"kind": "business", **mapping})
    value = mapping.get("businessDescription")
    return value.strip() if isinstance(value, str) else ""


def mapping_processing_type(mapping: dict[str, Any]) -> str:
    """读取当前来源映射的处理类型，避免消费者各自解释字段。"""
    return str(mapping.get("processingType") or "")


def source_identity(source: dict[str, Any]) -> tuple[str, ...]:
    """生成包含用途或 Operation 区段的稳定来源身份。"""
    keys = ("sourceType", "sourceId", "schema", "table", "column", "usage") if source.get("sourceType") == "database" else ("sourceType", "sourceId", "directoryId", "operationId", "section", "path")
    return tuple(str(source.get(key) or "") for key in keys)


def validate_unique_sources(sources: list[dict[str, Any]]) -> None:
    """拒绝同一映射内重复选择真实来源。"""
    identities = [source_identity(source) for source in sources]
    if len(set(identities)) != len(identities):
        raise ValueError("字段映射包含重复来源。")

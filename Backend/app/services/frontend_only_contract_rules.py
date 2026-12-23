"""纯前端模式单接口外部 API 契约的提示词构造与确定性对齐校验。"""

from __future__ import annotations

import re


def normalize_external_path(path: str) -> str:
    """规范化外部 API 路径的前导斜杠，保留原始大小写与路径片段。"""
    normalized = str(path or "").strip()
    if not normalized:
        return ""
    return normalized if normalized.startswith("/") else "/" + normalized


def default_frontend_base_path(expected_path: str) -> str:
    """从外部 API 路径提取前导静态路径段，避免多个单段接口共用根路径 / 冲突。"""
    normalized = normalize_external_path(expected_path)
    segments: list[str] = []
    for segment in normalized.strip("/").split("/"):
        part = segment.strip()
        if not part or "{" in part or "}" in part:
            break
        segments.append(part)
    return "/" + "/".join(segments) if segments else "/"


def _canonical_field_key(name: str) -> str:
    """折叠下划线与大小写，用于识别外部 API 原始字段被擅自改写为驼峰的情况。"""
    return re.sub(r"[_-]+", "", str(name or "")).casefold()


def _has_api_prefix(path: str) -> bool:
    """判断路径是否以 /api 作为顶层前缀。"""
    normalized = normalize_external_path(path).rstrip("/")
    return normalized == "/api" or normalized.startswith("/api/")


def expected_external_spec(
    resources: list[dict],
    source: dict | None,
    *,
    frontend_only: bool,
) -> dict | None:
    """纯前端模式下提取所选外部 API 的真实方法、路径与原始字段清单供硬校验使用。"""
    if not frontend_only or not isinstance(source, dict) or source.get("kind") != "external":
        return None
    resource = next((item for item in resources if item.get("kind") == "external"), None)
    if not isinstance(resource, dict):
        return None
    method = str(resource.get("method") or "").strip().upper()
    path = normalize_external_path(str(resource.get("path") or ""))
    if not method or not path:
        return None
    params_by_location: dict[str, set[str]] = {"path": set(), "query": set()}
    body_field_names: set[str] = set()
    for field in resource.get("fields") or []:
        if not isinstance(field, dict):
            continue
        section = str(field.get("section") or "").strip()
        raw_path = str(field.get("path") or field.get("name") or "").strip()
        if not raw_path:
            continue
        if section in params_by_location:
            params_by_location[section].add(raw_path)
        elif section in {"request_body", "response_body"}:
            # 拆解嵌套路径的每一层键名（去掉数组后缀），保留原始大小写和下划线。
            for segment in raw_path.split("."):
                clean = segment.removesuffix("[]").strip()
                if clean and clean != "[]":
                    body_field_names.add(clean)
    return {
        "method": method,
        "path": path,
        "operation_name": str(resource.get("operationName") or "").strip(),
        "parameters": params_by_location,
        "body_fields": body_field_names,
    }


def validate_frontend_only_external_contract(result: dict, expected_external: dict) -> None:
    """纯前端模式下硬校验契约方法、路径、分组前缀与原始字段名，杜绝 /api 前缀和 Java 驼峰改写。"""
    ep = result["endpoints"][0]
    expected_method = expected_external["method"]
    expected_path = expected_external["path"]
    if str(ep.get("method") or "").strip().upper() != expected_method:
        raise ValueError(f"纯前端模式接口方法必须与外部 API 一致（期望 {expected_method}，实际 {ep.get('method')}）。")
    actual_path = normalize_external_path(str(ep.get("path") or ""))
    if actual_path != expected_path:
        raise ValueError(
            f"纯前端模式接口路径必须与外部 API 保持一致（期望 {expected_path}，实际 {actual_path}），"
            "不得擅自添加 /api 前缀或改写为驼峰路径。"
        )
    if not _has_api_prefix(expected_path) and _has_api_prefix(str(result.get("base_path") or "")):
        raise ValueError(
            f"外部 API 路径 {expected_path} 不含 /api 前缀，分组路径前缀不能填写 {result.get('base_path')}。"
        )
    # 校验 path/query 参数名未被转换为 Java 驼峰。
    for param in ep.get("parameters") or []:
        location = str(param.get("in") or "")
        actual_name = str(param.get("name") or "")
        expected_names = expected_external["parameters"].get(location) or set()
        if not expected_names or actual_name in expected_names:
            continue
        canonical_map = {_canonical_field_key(name): name for name in expected_names}
        matched = canonical_map.get(_canonical_field_key(actual_name))
        if matched and matched != actual_name:
            raise ValueError(
                f"纯前端模式参数「{actual_name}」必须保留外部 API 原始命名「{matched}」，不得改为 Java 驼峰命名。"
            )
    # 校验请求体/响应体对象属性名未被转换为 Java 驼峰。
    expected_fields = expected_external.get("body_fields") or set()
    if expected_fields:
        canonical_fields: dict[str, set[str]] = {}
        for raw_name in expected_fields:
            canonical_fields.setdefault(_canonical_field_key(raw_name), set()).add(raw_name)
        for definition in (result.get("schemas") or {}).values():
            props = definition.get("properties") if isinstance(definition, dict) else None
            if not isinstance(props, dict):
                continue
            for prop_name in props:
                if prop_name in expected_fields:
                    continue
                candidates = canonical_fields.get(_canonical_field_key(prop_name))
                if candidates and len(candidates) == 1:
                    expected_name = next(iter(candidates))
                    raise ValueError(
                        f"纯前端模式字段「{prop_name}」必须保留外部 API 原始命名「{expected_name}」，不得改为 Java 驼峰命名。"
                    )

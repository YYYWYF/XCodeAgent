"""选源、契约定义和开发编排共用的脱敏资源投影。"""

import re

from pydantic.alias_generators import to_camel


def _prompt_field(field: dict) -> dict:
    """保留原始列名或嵌套路径，仅按叶子名给出应用层小驼峰建议。"""
    result = {key: value for key, value in field.items() if key != "section"}
    leaf = (field.get("path") or field.get("name") or "").rsplit(".", 1)[-1].rstrip("[]")
    if re.fullmatch(r"[a-z][A-Za-z0-9]*", leaf):
        result["suggestedName"] = leaf
        return result
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", leaf):
        # 区分连续大写缩写与下一个单词，避免将 SKUCode 转为 sKUCode。
        words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", leaf)
        words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words)
        suggested = to_camel(re.sub(r"[_-]+", "_", words).strip("_").lower())
        result["suggestedName"] = suggested
    return result


def composition_resources(rows: list[dict]) -> list[dict]:
    """各阶段共用本接口的脱敏结构，分开呈现数据库列和上游请求、响应。"""
    resources = []
    for row in rows:
        if row["kind"] not in {"table", "external"}:
            continue
        entry = {key: row[key] for key in ("kind", "name", "schema", "table", "operationName", "method", "path")
                 if row.get(key)}
        for field in row.get("fields", []):
            section = "columns" if row["kind"] == "table" else field.get("section")
            if section in {"columns", "path", "query", "request_body", "response_body"}:
                entry.setdefault("structure", {}).setdefault(section, []).append(_prompt_field(field))
        resources.append(entry)
    return resources

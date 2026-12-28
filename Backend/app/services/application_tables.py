"""正式规划和开发编排共用的应用表目录，表归属、接口引用与核验记录分开管理。"""

import json
from hashlib import sha256

from app.services.planning_tables import ReviewedTable, merge_delivery, validated_columns, target_fields
from app.workspace.endpoint_design_documents import read_endpoint_design, technical_plan_path, technical_plan_sha256
from app.workspace.technical_plan_documents import LOCK, _validate_paths


def registry_path(root):
    """与正式技术规划同目录，拒绝链接和目录联接。"""
    path = technical_plan_path(root).with_name("application-tables.json")
    _validate_paths(path)
    return path


def encoded(value):
    """以规范 UTF-8 字节生成并发检查依据。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2).encode("utf-8")


def _empty():
    """没有数据库来源的规划无需任何表。"""
    return {"operations": [], "sources": {}, "tables": {}, "pending": {}, "columns": {}, "binding": None}


def read_registry(root):
    """读取正式版本，缺件或损坏时不能退回草稿或空脚本。"""
    with LOCK:
        path = registry_path(root)
        if not path.exists():
            from app.workspace.technical_plan_documents import read_technical
            document = read_technical(technical_plan_path(root))
            if document.appendix or document.plan.get("entities") or document.plan.get("api_contracts"):
                raise ValueError("缺少已确认的应用表目录，请重新确认技术规划。")
            return _empty()
        try:
            data = json.loads(path.read_bytes())
            if (data["planHash"] != technical_plan_sha256(root) or not isinstance(data["operations"], list)
                    or any(not isinstance(data[key], dict) for key in ("sources", "tables", "pending", "columns"))):
                raise ValueError()
            for name, plan in data["tables"].items():
                validate_table(name, plan, data["binding"])
        except (KeyError, TypeError, OSError, ValueError, AttributeError):
            raise ValueError("应用表目录与正式规划或数据库绑定不一致，请核对后重新确认。") from None
        return data


def validate_table(name, plan, binding):
    """正式 DDL 只允许当前内置库下、与字段设计一致的物理表。"""
    ReviewedTable.model_validate(plan)
    if (not binding or not name or not plan["builtin"] or plan["sourceId"] != "application-database" or plan["schema"]
            or plan["table"] != name or not name.startswith(binding["key"] + "_")):
        raise ValueError("表与当前应用的数据库不一致。")
    validated_columns(plan)


def database_binding(config):
    """从当前配置取得受管库身份，不持久化连接信息。"""
    if not ((config.get("datasource") or {}).get("db") or {}).get("useBuiltin"):
        return None
    from app.domain.managed_database import ManagedDatabaseRegistration
    binding = ManagedDatabaseRegistration.model_validate(config.get("managedDatabase") or {})
    if binding.status != "REGISTERED":
        raise ValueError("请先注册模拟数据库。")
    return {"key": binding.datasource_key, "id": binding.datasource_id}


def add_verified(data, plan):
    """合并同表的追加列，重复核验同一批列不重复升级。"""
    name = plan["table"]
    validate_table(name, plan, data["binding"])
    old = data["tables"].get(name)
    if old and old != plan:
        if plan["operation"] == "create":
            if all(col in target_fields(old) for col in target_fields(plan)) and old["operation"] == "create":
                return
            raise ValueError(f"{name} 已有建表记录，不能覆盖已确认 SQL。")
        before = {c["name"]: c for c in target_fields(old)}
        if all(before.get(c["name"]) == c for c in target_fields(plan)):
            return
        plan = merge_delivery(old, plan)
    data["tables"][name] = plan


def planning_registry(root, plan, inputs, digest):
    """正式确认时冻结逐接口来源与真实列，重审规划不删除已执行的建表记录。"""
    from app.services.application_config.repository import ApplicationConfigRepository
    from app.workspace.planning_input_documents import _source_fields
    from app.services.technical_planning_inputs import Resource

    binding = database_binding(ApplicationConfigRepository(root).load()) if inputs.get("builtin") else None
    data = _empty()
    if registry_path(root).exists():
        old = read_registry(root)
        if old["pending"]:
            raise ValueError("请先核验开发阶段已提交的表变更。")
        if binding and binding == old["binding"]:
            data["tables"] = old["tables"]
            data["operations"] = old["operations"]
    data.update(planHash=digest, binding=binding)
    sources = {}
    for item, source in zip(inputs["items"], inputs.get("sources", []), strict=True):
        ref = _source_fields(Resource.model_validate(source).model_dump())
        if sources.setdefault(item["name"], ref) != ref:
            raise ValueError("共享接口的来源不一致。")
    for group in plan["api_contracts"]:
        for ep in group["endpoints"]:
            if ep.get("_change_status") != "deleted" and group.get("_change_status") != "deleted":
                data["sources"].setdefault(group["id"], {})[ep["id"]] = {
                    "name": ep["name"], "source": sources[ep["name"]]}
    if binding:
        data["columns"] = {row["table"]: row["fields"] for row in inputs["verifiedResources"] if row["kind"] == "table"}
        for design in inputs.get("tablePlans", []):
            add_verified(data, design)
            fingerprint = sha256(design["sql"].encode("utf-8")).hexdigest()
            if not any(op["sqlHash"] == fingerprint for op in data["operations"]):
                data["operations"].append({"table": design["table"], "operation": design["operation"],
                                           "sqlHash": fingerprint, "verified": True})
    return encoded(data)


def current_tables(root, config, plan):
    """汇总当前真实依赖。只有具备正式 CREATE 的表才交给 SaaS 全量比对和建库交付。"""
    data = read_registry(root)
    if data["binding"] != database_binding(config) and (data["sources"] or data["tables"]):
        raise ValueError("数据库绑定已变化，请重新确认技术规划。")
    if data["pending"]:
        raise ValueError("请先在业务编排中核验已提交的表变更。")
    dependencies = {}
    for group in plan["api_contracts"]:
        for ep in group["endpoints"]:
            if "deleted" in (group.get("_change_status"), ep.get("_change_status")):
                continue
            saved = read_endpoint_design(root, group["id"], ep["id"])
            if saved:
                for ref in saved.get("sourceSnapshots", []):
                    if ref.get("sourceType") == "database" and ref.get("sourceId") == "application-database":
                        ref = ref["details"]
                        if ref.get("managedDatasourceKey") != data["binding"]["key"]:
                            raise ValueError("接口依赖的数据库已变化，请重新确认映射。")
                        dependencies.setdefault(ref["table"], []).extend(ref.get("columns", []))
                continue
            row = data["sources"].get(group["id"], {}).get(ep["id"], {})
            for ref in row.get("source", {}).get("tables", []):
                name = ref["table"]
                dependencies.setdefault(name, []).extend(data["columns"].get(name, []))
    for name, design in data["tables"].items():
        if design["operation"] == "alter":
            dependencies.setdefault(name, []).extend(target_fields(design))
    return data["tables"], dependencies


def registry_digest(tables, dependencies):
    """启动前后比较实际表集合及映射引用，不能只比较技术规划版本。"""
    return sha256(encoded([tables, dependencies])).hexdigest()

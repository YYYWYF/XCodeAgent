"""为运行和交付测试写入真实的无实体规划、执行索引和表目录。"""

from app.services.application_tables import database_binding, encoded, registry_path
from app.workspace.endpoint_design_documents import technical_plan_path, technical_plan_sha256
from app.workspace.technical_plan_documents import persist_technical


def write_plan(root, config, spec):
    """每次生成独立版本，测试数据中的业务表不写到规划实体中。"""
    plan = {**spec, "entities": [], "architecture": {}, "api_contracts": [], "pages": []}
    persist_technical(technical_plan_path(root), plan)
    registry_path(root).write_bytes(encoded({
        "binding": database_binding(config), "sources": {}, "tables": {}, "columns": {}, "pending": {}, "operations": [],
        "planHash": technical_plan_sha256(root),
    }))


def save_fixture_ddl(root, entity, definitions, *, comment="订单"):
    """保存按真实表设计约束声明的 DDL，便于检查跨版本列增删和主键变更。"""
    from app.services.application_tables import add_verified, read_registry
    from app.services.planning_tables import ReviewedTable

    data = read_registry(root)
    if not data["binding"]:
        return ""
    name = entity["table_name"]
    primary = "code" if any(c["name"] == "code" for c in entity["fields"]) else "amount"
    if not any(row.startswith("PRIMARY KEY") for row in definitions):
        definitions.append(f"PRIMARY KEY (`{primary}`)")
    fields = [{**c, "label": c.get("label", c["name"]), "primaryKey": c["name"] == primary,
               "enumValues": ["A", "B"] if c["type"] == "enum" else []} for c in entity["fields"]]
    body = ",\n  ".join(definitions)
    sql = (f"CREATE TABLE `{name}` (\n  {body}\n) "
           f"ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='{comment}';")
    plan = ReviewedTable.model_validate({"table": name, "fields": fields, "description": entity["description"],
        "name": entity["name"], "sourceName": "平台内置数据库", "sourceId": "application-database",
        "builtin": True, "schema": "", "operation": "create", "sql": sql})
    add_verified(data, plan.model_dump(by_alias=True))
    registry_path(root).write_bytes(encoded(data))
    return sql

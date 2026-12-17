"""从已核验的技术规划推导资源引用和只读建表预览。"""
import re

from app.services.entity_ddl_validation import validate_entity_ddl

SQL_TYPES = {"number": "BIGINT", "decimal": "DECIMAL(18,2)", "text": "VARCHAR(255)",
             "long_text": "VARCHAR(512)", "enum": "VARCHAR(255)", "date": "TIMESTAMP",
             "datetime": "TIMESTAMP", "boolean": "TINYINT(1)"}


def _comment(value: str) -> str:
    """转义注释中特殊字符，防止说明内容改变语句结构。"""
    return value.replace("\x00", "").replace("\\", "\\\\").replace("'", "''")[:240]


def create_preview(table: str, entity: dict) -> str:
    """仅为用户已声明的表生成一条 CREATE TABLE，并用交付阶段相同规则复核。"""
    if not re.fullmatch(r"[A-Za-z_0-9]{1,64}", table):
        raise ValueError("新表名不符合规则。")
    lines, keys = [], []
    for field in entity["fields"]:
        name = field["name"]
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name) or field["type"] not in SQL_TYPES:
            raise ValueError(f"请检查 {table} 的列名或类型。")
        label = field.get("label") or name
        if "唯一标识" in label or "唯一标识" in field.get("description", ""):
            keys.append(name)
        null = "NOT NULL" if field["required"] else "NULL"
        lines.append(f"  `{name}` {SQL_TYPES[field['type']]} {null} COMMENT '{_comment(label)}'")
    if len(keys) != 1:
        raise ValueError(f"{table} 需要一个明确的非空唯一标识。")
    lines.append(f"  PRIMARY KEY (`{keys[0]}`)")
    sql = (f"CREATE TABLE `{table}` (\n" + ",\n".join(lines)
           + f"\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='{_comment(entity['name'])}';")
    validate_entity_ddl(sql, {**entity, "table_name": table})
    return sql


def build_review(plan: dict, data: dict, resources: list) -> dict:
    """核对共用接口、声明表与候选的一致性，未解决的关键问题阻止确认。"""
    from app.services.planning_contracts import merge_groups
    from app.services.project_plan import _technical_api_contracts
    from app.workspace.technical_plan_projection import business

    # 整体修订和自动修复也不允许修改已确认的接口正文。
    actual_groups = business(plan)["api_contracts"]
    for group in actual_groups:
        group["entity_ids"] = []
    if actual_groups != _technical_api_contracts(merge_groups(data.get("contracts", {}))):
        raise ValueError("规划改动了已确认的接口，请返回第三步修改并重新确认。")
    expected = {r["name"] for r in data["items"]}
    endpoints = [e for g in plan["api_contracts"] if g.get("_change_status") != "deleted"
                 for e in g["endpoints"] if e.get("_change_status") != "deleted"]
    names = {e["name"] for e in endpoints}
    if names != expected or len(names) != len(endpoints):
        raise ValueError("生成接口与确认清单不一致，请核对名称和重复项：" + "、".join(sorted(names ^ expected)))
    # 同一接口可能被多个页面共享，逐页核对实际绑定，不能只看全局名称。
    ids = {endpoint["name"]: endpoint["id"] for endpoint in endpoints}
    for page in plan.get("pages", []):
        if page.get("_change_status") == "deleted":
            continue
        wanted = {ids[row["name"]] for row in data["items"] if row["pageId"] == page["pageId"]}
        actual = {dep["endpoint_id"] for dep in page["references"]["endpoint_dependencies"]}
        if actual != wanted:
            raise ValueError(f"页面 {page['pageId']} 的接口绑定与已确认清单不一致，请核对调用范围。")
    for endpoint in endpoints:
        if "待核实" in endpoint.get("summary", ""):
            raise ValueError(f"「{endpoint['name']}」{endpoint['summary']}")
    entities = [e for e in plan["entities"] if e.get("_change_status") != "deleted"]
    from app.services.planning_tables import identity, render_sql

    ddl = {}
    for design in data.get("tablePlans", []):
        row = next((r for r in resources if r["kind"] == "table" and identity(r) == identity(design)), None)
        if not row or render_sql(design) != design["sql"]:
            raise ValueError("表设计与已确认 SQL 不一致，请返回契约步骤。")
        table_name = design["table"]
        sql = design["sql"]
        if design["builtin"] and design["operation"] == "create":
            match = next((e for e in entities if e.get("table_name") == design["table"]), None)
            if not match or create_preview(design["table"], match) != design["sql"]:
                raise ValueError("内置表与确认的结构不一致。")
            table_name = match["table_name"]
            sql = create_preview(table_name, match)
            row["table"] = table_name
            entities.remove(match)
        key = f"{design['sourceName']} ({design['sourceId']}) / {design['schema'] or '内置库'} / {table_name}"
        row.update(ddlKey=key, operation=design["operation"], description=design["description"])
        ddl[key] = sql
    if entities:
        raise ValueError("存在未确认的内置表。")
    return {
        "resources": resources,
        "ddl": ddl,
        "builtin": data["builtin"],
        "usage": data.get("usage", ""),
        "frontendOnly": bool(data.get("frontendOnly")),
    }

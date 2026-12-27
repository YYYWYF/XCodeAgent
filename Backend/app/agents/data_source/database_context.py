"""将本次已确认映射中的数据库身份绑定到生成 Agent。"""

from typing import Any

from app.agents.data_source.execution_config import task_endpoint_designs


def foundation_table(workspace: str | None, snapshot: dict, tables: dict) -> dict:
    """只向骨架提供已绑定表的完整列，不把接口引用列当作表定义。"""
    from app.services.api_design import load_database_columns

    saved = snapshot["details"]
    source, schema, table = snapshot["sourceId"], saved["schema"], saved["table"]
    if not workspace or not source or not table:
        raise ValueError("缺少工作区或数据库表绑定，无法核对共享骨架。")
    key = (source, schema, table)
    if key not in tables:
        current = load_database_columns(workspace, source, table)
        # 只投射目标表的列，不携带同库其他表的目录。
        tables[key] = {k: current[k] for k in ("sourceId", "schema", "table", "managedDatasourceKey", "columns")
                       if k in current}
    details = tables[key]
    if ((details.get("sourceId"), details.get("schema"), details.get("table")) != key
            or details.get("managedDatasourceKey") != saved.get("managedDatasourceKey")):
        raise ValueError(f"表 {table} 的数据库绑定已变化，请重新确认接口映射。")
    columns = {c["name"]: c for c in details["columns"]}
    if not columns or len(columns) != len(details["columns"]):
        raise ValueError(f"无法确认表 {table} 的完整列结构，请检查数据源。")
    for old in saved["columns"]:
        actual = columns.get(old["name"])
        if not actual or any(old.get(k) != actual.get(k) for k in
                             ("type", "required", "primaryKey", "autoIncrement", "defaultValue")):
            raise ValueError(f"表 {table} 的引用字段 {old['name']} 已变化，请重新确认接口映射。")
    return {**snapshot, "details": details}


def task_database_source_ids(tasks: list[dict[str, Any]]) -> tuple[str, ...]:
    """从已确认映射提取数据库身份，拒绝缺失或跨库任务以免生成时误绑连接。"""

    source_ids: set[str] = set()
    for task in tasks:
        for design in task_endpoint_designs(task):
            for snapshot in design.get("sourceSnapshots") or []:
                if not isinstance(snapshot, dict) or snapshot.get("sourceType") != "database":
                    continue
                source_id = str(snapshot.get("sourceId") or "").strip()
                if not source_id:
                    raise ValueError("后端任务的数据库映射缺少 sourceId，请重新确认接口映射。")
                source_ids.add(source_id)
    if len(source_ids) > 1:
        raise ValueError("后端任务引用多个数据库，请重新确认当前应用的接口映射。")
    return tuple(sorted(source_ids))

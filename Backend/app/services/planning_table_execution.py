"""技术规划第三步按表确认、执行和读回，禁止执行客户端提供的任意 SQL。"""
from app.config import Settings
from app.domain.entity_tables import OperationReceipt
from app.domain.managed_database_operations import parse_database_operations
from app.services.managed_database_client import ManagedDatabaseClient
from app.services.planning_tables import catalog, inspect_table, physical_name, reviewed_plans
from app.services.technical_planning_inputs import Resource


def run_table_action(state, request, config, *, before_submit=None, receipts=None):
    """每次明确确认只执行一张表。多表共用只读核验，遇到在途任务停止提交。"""
    workspace = state["workspace"]
    data = state["technical_planning_inputs"]
    if not any(item["name"] == request.target for item in data["items"]):
        raise ValueError("接口清单已更新，请重新选择。")
    source = Resource.model_validate(request.source)
    if source.kind != "table" or not source.sourceId:
        raise ValueError("请先选择数据库来源。")
    if not ((config.get("datasource") or {}).get("db") or {}).get("useBuiltin"):
        raise ValueError("外部数据库请自行执行 SQL 后导入实际表。")
    database = catalog(workspace, source.sourceId)
    db, names = database
    plans = reviewed_plans(request.proposal, database)
    selected = {ref.table for ref in source.tables if ref.sourceId == source.sourceId}
    executing = request.action == "executeTable"
    if executing and (not db["builtin"] or not request.confirmed or not request.table):
        raise ValueError("请明确确认要在模拟库执行的表和 SQL。")
    history = []
    if db["builtin"]:
        key = config["managedDatabase"]["datasourceKey"]
        remote = ManagedDatabaseClient(Settings.from_env())
        history = parse_database_operations(remote.list_table_operations(key))
    # 以每张表最新记录判断在途状态，已经被新操作覆盖的旧记录不阻塞执行。
    latest = {}
    for entry in history:
        for name in entry.tableNames or [entry.tableName]:
            latest.setdefault(name, entry)
    statuses = []
    for plan in plans:
        table = plan["table"]
        if plan["operation"] == "alter" and table not in selected:
            raise ValueError(f"请先选择待新增列的表 {table}。")
        if db["builtin"]:
            if not table.startswith(key + "_"):
                raise ValueError("表不属于当前应用。")
            if plan["operation"] == "create" and physical_name(config, table[len(key) + 1:]) != table:
                raise ValueError("表名与注册绑定不一致。")
        pending = next((op for op in history if op.targets_table(table)), None)
        if pending and pending.status in {"RUNNING", "UNKNOWN"}:
            statuses.append("执行中" if pending.status == "RUNNING" else "结果待核对")
            continue
        fields, ready = inspect_table(workspace, plan, database)
        if ready:
            statuses.append("结构已核验")
            continue
        # 历史里可能仍是上次失败的操作。仅本次回执明确失败才能解除防重限制。
        receipt = (receipts or {}).get(table)
        if receipt and (not pending or pending.operationId != receipt.get("operationId") or pending.status != "FAILED"):
            statuses.append("结果待核对")
            continue
        if not executing or request.table != table:
            if pending and pending.status == "FAILED":
                statuses.append("执行失败 · 可重试")
            else:
                statuses.append("待执行")
            continue
        if any(op.status in {"RUNNING", "UNKNOWN"} for op in latest.values()):
            raise ValueError("模拟库有在途操作，请核对操作记录后再执行。")
        sql = plan["sql"]
        if plan["operation"] == "create":
            if table in names:
                raise ValueError("同名表已存在，请重新读取结构。")
            if before_submit:
                before_submit(plan)
            receipt = remote.submit_table(key, mode="CREATE", sql=sql)
        else:
            existing = {c["name"].casefold() for c in fields}
            if any(c["name"].casefold() in existing for c in plan["fields"]):
                raise ValueError("新增列已存在，请重新设计。")
            if before_submit:
                before_submit(plan)
            receipt = remote.submit_table_alter(key, table, sql)
        operation = OperationReceipt.model_validate(receipt)
        return {"operationId": operation.operationId, "table": table}
    if executing and request.table not in {plan["table"] for plan in plans}:
        raise ValueError("当前表不在已审阅的方案内。")
    return {"statuses": statuses}

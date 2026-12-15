"""使用已确认的实体 DDL，代理 SaaS 单表创建与检查。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import Settings
from app.domain.entity_tables import ActualTableDdl, EntityTableRequest, OperationReceipt, TableDifference, TableReadiness
from app.agents.entity_ddl import generate_entity_alter
from app.domain.managed_database_operations import parse_database_operations
from app.domain.managed_database import ManagedDatabaseRegistration
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.authorization_table_projection import sql_tokens
from app.services.entity_ddl import require_confirmed_entity_ddl, run_entity_ddl_action
from app.services.entity_ddl_validation import format_actual_entity_ddl
from app.services.entity_table_binding import bind_plan_entity_tables
from app.services.entity_definitions import entity_database_table_name
from app.services.managed_database_client import ManagedDatabaseClient
from app.services.managed_table_client import ManagedTableError
from app.services.managed_database_metadata import read_managed_tables
from app.services.backend_process_registry import backend_launch_lock
from app.services.project_launcher import inspect_project_preview
from app.workspace.endpoint_design_documents import technical_plan_path


def prepare_entity_table(
    request: EntityTableRequest, *, allow_pending_ddl: bool = False, identity_only: bool = False,
) -> dict[str, Any]:
    """导入时读取实际表身份，执行时还需要已确认的 DDL 和指纹。"""

    application = ApplicationConfigRepository(request.workspace_root).load()
    datasource = application.get("datasource") or {}
    if datasource.get("type") != "database" or (datasource.get("db") or {}).get("useBuiltin") is not True:
        raise ValueError("当前实体建表入口仅用于模拟数据库。")
    binding = ManagedDatabaseRegistration.model_validate(application.get("managedDatabase") or {})
    if binding.status != "REGISTERED":
        raise ValueError("模拟数据库尚未注册成功。")
    workspace = Path(request.workspace_root).expanduser().resolve()
    plan_path = technical_plan_path(workspace).resolve()
    if not plan_path.is_relative_to(workspace):
        raise ValueError("技术规划路径超出当前工作区。")
    try:
        from app.workspace.technical_plan_documents import read_technical
        plan = read_technical(plan_path).plan
    except (OSError, ValueError):
        raise ValueError("请先完成并确认技术规划，再使用实体建表 DDL。") from None
    if not isinstance(plan, dict) or plan.get("artifact_type") != "technical-plan" or plan.get("confirmation_status") != "confirmed":
        raise ValueError("技术规划尚未确认，不能执行实体建表。")
    # 只校验已确认产物的绑定，不能在这里给旧产物补前缀或静默迁移。
    bound = bind_plan_entity_tables(plan, application)
    if bound.get("entities") != plan.get("entities"):
        raise ValueError("实体尚未固定真实表名，请重新确认技术规划。")
    matches = [item for item in plan["entities"] if item["id"] == request.entity_id]
    if len(matches) != 1:
        raise ValueError("当前技术规划中不存在唯一的目标实体。")
    entity = matches[0]
    identity = {
        "entityId": request.entity_id, "entityName": entity.get("name") or request.entity_id,
        "datasourceKey": binding.datasource_key, "datasourceId": binding.datasource_id,
        "tableName": entity_database_table_name(entity),
    }
    if identity_only or request.action == "import_ddl_from_database":
        return identity
    try:
        ddl = require_confirmed_entity_ddl(workspace, entity, require_primary=True)
    except ValueError as exc:
        if not allow_pending_ddl:
            raise
        return {**identity, "ddlIssue": str(exc)}
    # 把应用绑定和正式实体 DDL 纳入指纹，变更后须重新预览并确认。
    fingerprint = json.dumps({"ddl": ddl.model_dump(), "binding": binding.model_dump()},
                             ensure_ascii=False, sort_keys=True).encode()
    return {
        **identity, "sql": ddl.sql,
        "previewHash": hashlib.sha256(fingerprint).hexdigest(),
    }


def _read_actual_create_sql(remote: ManagedDatabaseClient, preview: dict[str, Any]) -> str:
    """核对实际表身份，统一展示、导入和升级所用的建表语句格式。"""

    try:
        ddl = ActualTableDdl.model_validate(remote.get_table_ddl(preview["datasourceKey"], preview["tableName"]))
    except ValueError:
        raise ValueError("无法读取模拟数据库建表语句，请确认数据表已创建且数据库服务可用。") from None
    sql = ddl.sql.rstrip()
    if ddl.datasourceKey != preview["datasourceKey"] or ddl.tableName != preview["tableName"] or not sql:
        raise ValueError("模拟数据库返回的建表语句与当前数据表不匹配。")
    return format_actual_entity_ddl(sql if sql.endswith(";") else f"{sql};", ddl.tableName)


def _include_actual_create_sql(result: dict[str, Any], remote: ManagedDatabaseClient, preview: dict[str, Any]) -> None:
    """建表语句读取失败时仍返回字段和差异所需的表状态。"""

    try:
        result["actualCreateSql"] = _read_actual_create_sql(remote, preview)
    except ValueError as error:
        result["actualCreateSqlWarning"] = str(error)


def _check_column_removals(
    remote: ManagedDatabaseClient, preview: dict[str, Any], columns: list[str],
) -> list[TableDifference]:
    """核对勾选字段仍是实际表的多余字段，并返回需要同步的其他差异。"""
    readiness = TableReadiness.model_validate(remote.check_tables(preview["datasourceKey"], [preview["sql"]]))
    name = preview["tableName"]
    table = next((item for item in readiness.tables if item.tableName == name), None)
    if (readiness.datasourceId != preview["datasourceId"] or readiness.operationStatus in {"RUNNING", "UNKNOWN"}
            or table is None or table.status != "STRUCTURE_MISMATCH"):
        raise ValueError("无法核对当前数据表的多余字段，请刷新结果。")
    extra, changes = set(), []
    for item in table.differences:
        if item.category == "COLUMN" and item.expected == "不存在" and item.actual == "存在":
            extra.add(item.target)
        else:
            changes.append(item)
    if not set(columns) <= extra:
        raise ValueError("所选字段已变化，请刷新结果并重新选择。")
    return changes


def _column_removal_clauses(columns: list[str]) -> str:
    """按用户勾选顺序生成可追加到同一条 ALTER 的删列子句。"""
    return ",\n".join(f"  DROP COLUMN `{column}`" for column in columns)


def _structure_alter_body(sql: str, table_name: str, changes: list[TableDifference]) -> str:
    """检查与删列合并的 ALTER 指向同一张表、覆盖缺列，并取出不含末尾分号的 SQL。"""
    tokens = sql_tokens(sql)
    words = [word for word, _, _ in tokens]
    keywords = [word.upper() for word in words]
    if (len(words) < 6 or keywords[:2] != ["ALTER", "TABLE"] or words[2].strip("`") != table_name
            or keywords[3] not in {"ADD", "MODIFY"} or "DROP" in keywords or ";" in keywords[:-1]):
        raise ValueError("表结构变更语句无法与所选删列合并，请重新生成。")
    missing = {item.target.casefold() for item in changes
               if item.category == "COLUMN" and item.expected == "存在" and item.actual == "缺失"}
    added = {column.strip("`").casefold() for verb, kind, column in zip(keywords[3:], keywords[4:], words[5:])
             if verb == "ADD" and kind == "COLUMN"}
    if missing - added:
        raise ValueError("变更语句未包含缺少的字段 " + "、".join(sorted(missing - added)) + "，请重新生成。")
    end = tokens[-1][1] if words[-1] == ";" else tokens[-1][2]
    body = sql[:end].rstrip()
    if body.endswith(",") or sql[tokens[-1][2]:].strip():
        raise ValueError("表结构变更语句无法与所选删列合并，请重新生成。")
    return body


def _preview_column_removals(
    remote: ManagedDatabaseClient, preview: dict[str, Any], columns: list[str],
) -> dict[str, Any]:
    """有待同步结构时先生成普通变更，再追加用户明确选择的删列。"""
    changes = _check_column_removals(remote, preview, columns)
    name = preview["tableName"]
    clauses = _column_removal_clauses(columns)
    result: dict[str, Any] = {}
    if changes:
        current_sql = _read_actual_create_sql(remote, preview)
        structure_sql = generate_entity_alter(name, current_sql, preview["sql"])
        sql = f"{_structure_alter_body(structure_sql, name, changes)},\n{clauses};"
        result["actualCreateSql"] = current_sql
    else:
        sql = f"ALTER TABLE `{name}`\n{clauses};"
    if len(sql) > 65536:
        raise ValueError("本次变更语句过长，请减少所选字段数量。")
    return {**result, "upgradePreview": {"sql": sql, "removeColumns": columns}}


def _verify_column_removal_upgrade(
    remote: ManagedDatabaseClient, preview: dict[str, Any], columns: list[str], sql: str,
) -> None:
    """执行前核对所选字段及完整删列后缀，保留已审阅的普通变更原文。"""
    changes = _check_column_removals(remote, preview, columns)
    name = preview["tableName"]
    clauses = _column_removal_clauses(columns)
    if not changes and sql == f"ALTER TABLE `{name}`\n{clauses};":
        return
    suffix = f",\n{clauses};"
    if changes and sql.endswith(suffix):
        structure = sql.removesuffix(suffix)
        if structure == _structure_alter_body(structure, name, changes):
            return
    raise ValueError("待执行语句与当前差异或所选字段不一致，请重新预览。")


def run_entity_table_action(request: EntityTableRequest, *, client: ManagedDatabaseClient | None = None) -> dict[str, Any]:
    """执行一次明确动作；查询只读，不自动重试、轮询或创建远端资源。"""

    # DDL 审阅和保存是本地动作，不进入模拟数据库配置校验或执行。
    if request.action in {"read_ddl", "generate_ddl", "generate_ddl_from_current", "revise_ddl", "confirm_ddl"}:
        return {"action": request.action, "ddlPreview": run_entity_ddl_action(request)}
    if request.action == "import_ddl_from_database":
        preview = prepare_entity_table(request)
        remote = client or ManagedDatabaseClient(Settings.from_env())
        table_name = preview["tableName"]
        sql = _read_actual_create_sql(remote, preview)
        ddl = run_entity_ddl_action(request, imported_ddl=(table_name, sql))
        return {"action": request.action, "ddlPreview": ddl}
    preview = prepare_entity_table(request, allow_pending_ddl=request.action == "prepare",
                                   identity_only=request.action == "refresh")
    result: dict[str, Any] = {"action": request.action, "preview": preview}
    if request.action == "prepare":
        return result
    if request.action in {"execute", "rebuild"} and (not request.confirmed or request.preview_hash != preview["previewHash"]):
        raise ValueError("请先预览并明确确认当前 SQL；设计变化后需要重新加载和确认。")
    if request.action == "rebuild" and not request.allow_data_loss:
        raise ValueError("重建将清空该表全部数据，请明确确认允许丢弃数据后再提交。")
    remote = client or ManagedDatabaseClient(Settings.from_env())
    datasource_key = preview["datasourceKey"]
    if request.action == "preview_upgrade":
        if request.remove_columns:
            return {**result, **_preview_column_removals(remote, preview, request.remove_columns)}
        current_sql = _read_actual_create_sql(remote, preview)
        sql = generate_entity_alter(preview["tableName"], current_sql, preview["sql"])
        if any(word.upper() == "DROP" for word, _, _ in sql_tokens(sql)):
            raise ValueError("普通结构更新不包含删列操作，请选择要移除的多余字段。")
        return {**result, "actualCreateSql": current_sql, "upgradePreview": {"sql": sql}}
    if request.action in {"execute", "rebuild", "execute_upgrade"}:
        if request.action == "rebuild":
            # 与受控预览启动共用锁，检查已停止后再受理；不代替 SaaS 的应用占用。
            workspace = Path(request.workspace_root).expanduser()
            with backend_launch_lock(workspace.resolve()):
                if inspect_project_preview(request.workspace_root)["running"]:
                    raise ValueError("当前应用预览仍在运行，请先停止预览服务，再确认重建表。")
                # 等待启动锁期间设计可能变化，删除数据前再次核对用户确认的版本。
                if prepare_entity_table(request)["previewHash"] != request.preview_hash:
                    raise ValueError("等待期间实体设计已变化，请重新加载 SQL 后确认重建。")
                raw_receipt = remote.submit_table(datasource_key, mode="REBUILD", sql=preview["sql"], allow_data_loss=True)
        elif request.action == "execute_upgrade":
            sql = request.upgrade_sql or ""
            if request.remove_columns:
                _verify_column_removal_upgrade(remote, preview, request.remove_columns, sql)
                raw_receipt = remote.submit_table_alter(datasource_key, preview["tableName"], sql, allow_column_removal=True)
            else:
                raw_receipt = remote.submit_table_alter(datasource_key, preview["tableName"], sql)
        else:
            raw_receipt = remote.submit_table(datasource_key, mode="CREATE", sql=preview["sql"])
        try:
            receipt = OperationReceipt.model_validate(raw_receipt)
        except ValidationError:
            raise ValueError("SaaS 已响应，但受理结果无效；请先刷新原操作记录，不要重复提交。") from None
        result["receipt"] = receipt.model_dump()
        return result
    return _refresh_entity_table(request, remote, preview)


def _refresh_entity_table(
    request: EntityTableRequest, remote: ManagedDatabaseClient, identity: dict[str, Any],
) -> dict[str, Any]:
    """只读刷新按操作状态、实际表、目标语句的顺序核对，失败时不签发执行指纹。"""

    datasource_key = identity["datasourceKey"]
    result: dict[str, Any] = {"action": "refresh", "preview": identity}
    operations = remote.list_table_operations(datasource_key)
    history = parse_database_operations(operations)
    selected = next((item for item in history if item.targets_table(identity["tableName"])), None)
    result["operation"] = selected.model_dump() if selected else None
    operation_pending = selected is not None and selected.status in {"RUNNING", "UNKNOWN"}
    if operation_pending:
        return result
    # 先按正式绑定读取实际结构。目标语句无效时也能独立展示当前表和真实字段。
    listing = read_managed_tables(request.workspace_root, "application-database", client=remote)
    if listing["managedDatasourceKey"] != datasource_key:
        raise ValueError("查询期间内置数据库绑定已变化，请刷新结果。")
    exists = any(item["name"] == identity["tableName"] for item in listing["tables"])
    if exists:
        _include_actual_create_sql(result, remote, identity)
    preview = prepare_entity_table(request, allow_pending_ddl=True)
    if any(preview[key] != value for key, value in identity.items()):
        raise ValueError("读取期间实体设计或应用绑定已变化，请重新加载后检查。")
    result["preview"] = preview
    if "ddlIssue" in preview:
        result["tablePresence"] = "PRESENT" if exists else "NOT_LISTED"
        return result
    try:
        raw_readiness = remote.check_tables(datasource_key, [preview["sql"]])
    except ManagedTableError as exc:
        # 只读校验失败不代表写入结果未知。仅明确拒绝目标 SQL 时保留已核验的表目录。
        if exc.issue["code"] in {"PRIMARY_KEY_REQUIRED", "SQL_UNSUPPORTED", "INVALID_ARGUMENT"}:
            if prepare_entity_table(request) != preview:
                raise ValueError("结构检查期间实体设计或应用绑定已变化，请重新加载后检查。")
            result["preview"] = {**identity, "ddlIssue": str(exc)}
            result["tablePresence"] = "PRESENT" if exists else "NOT_LISTED"
            return result
        raise
    try:
        readiness = TableReadiness.model_validate(raw_readiness)
    except ValidationError:
        raise ValueError("SaaS 结构检查结果不符合当前合同。") from None
    if readiness.datasourceId != preview["datasourceId"]:
        raise ValueError("SaaS 检查结果的数据源与已注册绑定不一致。")
    if any(item.tableName != preview["tableName"] for item in readiness.tables):
        raise ValueError("SaaS 检查结果包含非目标表。")
    if readiness.ready and (len(readiness.tables) != 1 or readiness.tables[0].status != "SYNCED"):
        raise ValueError("SaaS 检查结果未完整确认当前实体表。")
    if readiness.operationStatus not in {"RUNNING", "UNKNOWN"} and any(
        item.status in {"SYNCED", "STRUCTURE_MISMATCH"} for item in readiness.tables
    ):
        if not exists:
            _include_actual_create_sql(result, remote, preview)
    else:
        # 比对期间若发生删除、归属冲突或新的在途操作，不展示先前快照。
        result.pop("actualCreateSql", None)
        result.pop("actualCreateSqlWarning", None)
    if prepare_entity_table(request)["previewHash"] != preview["previewHash"]:
        raise ValueError("结构检查期间实体设计或应用绑定已变化，请重新加载后检查。")
    result["readiness"] = readiness.model_dump()
    return result

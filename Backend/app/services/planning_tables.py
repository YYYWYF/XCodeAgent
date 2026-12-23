"""单接口按需设计数据库表。仅生成和核对目标结构，不执行 SQL。"""
import re
from typing import Literal

from pydantic import Field, model_validator

from app.services.api_design import load_database_columns, load_database_tables
from app.services.data_sources import public_catalog
from app.services.technical_planning_inputs import InputModel
from app.services.entity_ddl_validation import parse_entity_ddl, validate_entity_ddl, parse_planning_add_columns


class Column(InputModel):
    """新增字段仅使用受控类型，禁止传递 SQL 片段。"""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=120)
    type: Literal["text", "long_text", "number", "decimal", "date", "datetime", "enum", "boolean"]
    description: str = Field(default="", max_length=1000)
    enumValues: list[str] = Field(default_factory=list, max_length=256)
    required: bool
    primaryKey: bool = False

    @model_validator(mode="after")
    def check_enum(self):
        """仅枚举列接受非空且不重复的取值集合。"""
        if ((self.type == "enum") != bool(self.enumValues) or len(set(self.enumValues)) != len(self.enumValues)
                or any(not value.strip() for value in self.enumValues)):
            raise ValueError("请仅为枚举字段填写完整且不重复的枚举值。")
        return self


class Change(InputModel):
    """新建表提供完整字段，已有表只允许追加列。"""

    table: str = Field(pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=1000)
    fields: list[Column] = Field(min_length=1, max_length=150)


class ReviewedTable(Change):
    """接收物理表和 SQL 原文，服务端解析并核对声明。"""

    sourceId: str = Field(min_length=1, max_length=256)
    sourceName: str
    schema_name: str = Field(alias="schema")
    builtin: bool
    operation: Literal["create", "alter"]
    sql: str = Field(max_length=65536)


def catalog(workspace, sid):
    """核对目标库身份，仅使用已绑定的模拟库或实际外部库。"""
    from app.services.application_config.repository import ApplicationConfigRepository

    config = ApplicationConfigRepository(workspace).load()
    if ((config.get("datasource") or {}).get("db") or {}).get("useBuiltin"):
        if sid != "application-database":
            raise ValueError("请选择当前应用的内置数据库。")
        from app.services.managed_database_metadata import read_managed_tables

        # 数据源目录可能在用户开启内置库之前已初始化，直接根据当前应用挂载读取。
        if (config.get("managedDatabase") or {}).get("status") != "REGISTERED":
            raise ValueError("模拟数据库尚未注册，请返回「技术配置」核对并确认。")
        result = read_managed_tables(workspace, sid)
        name = "平台内置数据库"
        builtin = True
    else:
        source = next((s for s in public_catalog(workspace, source_id=sid).sources
                       if s.id == sid and s.type == "database" and s.mode != "builtin"), None)
        if not source:
            raise ValueError("目标数据库已失效，请重新选择。")
        result = load_database_tables(workspace, sid)
        name = source.name
        builtin = False
        if not result["schema"]:
            raise ValueError("无法确定目标数据库，请检查连接。")
    return {"sourceId": sid, "schema": result["schema"], "builtin": builtin,
            "sourceName": name}, {r["name"]: r["description"] for r in result["tables"]}


def read_columns(workspace, db, table):
    """读取规划目标的实际列，内置库通过应用挂载定位。"""
    if db["builtin"]:
        from app.services.managed_database_metadata import read_managed_columns

        return read_managed_columns(workspace, db["sourceId"], table)["columns"]
    return load_database_columns(workspace, db["sourceId"], table)["columns"]


def identity(row):
    """同一连接内按物理表名查找，另行核对目标库。"""
    return row["sourceId"], row["table"]


def entity_projection(plan):
    """仅在内置执行器与现有 DDL 校验器边界投影字段设计。"""
    fields = []
    for col in plan["fields"]:
        description = col.get("description") or col["label"]
        if col["primaryKey"]:
            description += "（唯一标识）"
        field = {"name": col["name"], "type": col["type"], "required": col["required"],
                 "label": col["label"], "description": description}
        if col.get("enumValues"):
            field["enum_values"] = col["enumValues"]
        fields.append(field)
    logical = plan["table"].partition("_")[2] if plan["builtin"] else plan["table"]
    return {"id": logical, "name": plan["name"], "fields": fields,
            "description": plan["table"] + " " + plan["description"]}


def validate_design(plan):
    """生成 SQL 前和接收客户端提案时均校验字段、标签及主键。"""
    design = Change.model_validate({k: plan[k] for k in Change.model_fields})
    if len({c.name for c in design.fields}) != len(design.fields):
        raise ValueError("表设计包含重复列。")
    if len({c.label for c in design.fields}) != len(design.fields):
        raise ValueError("请为每列提供不同的中文名称。")
    if plan["operation"] == "create":
        keys = [c for c in design.fields if c.primaryKey]
        if len(keys) != 1 or not keys[0].required:
            raise ValueError("新表必须有一个非空主键。")
    elif plan["operation"] != "alter" or any(c.primaryKey or c.required for c in design.fields):
        raise ValueError("存量表只允许新增可空列。")


def validated_columns(plan):
    """核对 AI 原文和逻辑设计，返回物理列声明供执行、读回和交付共用。"""
    validate_design(plan)
    sql = plan["sql"]
    if not sql.strip():
        raise ValueError(f"{plan['table']} 尚未生成 SQL。")
    entity = entity_projection(plan)
    if plan["operation"] == "alter":
        return parse_planning_add_columns(sql, plan["table"], entity["fields"])
    structure = parse_entity_ddl(sql, plan["table"])
    primary = next(c["name"] for c in plan["fields"] if c["primaryKey"])
    if structure.primary != primary or structure.columns.keys() != {c["name"] for c in plan["fields"]}:
        raise ValueError("SQL 的主键或字段清单与表设计不一致。")
    validate_entity_ddl(sql, {**entity, "table_name": plan["table"]}, require_primary=True)
    return structure.columns


def physical_type(value: str) -> str:
    """统一 MySQL 元数据的整数显示宽度和类型空格。"""
    return re.sub(r"^(INT|BIGINT)\(\d+\)$", r"\1", re.sub(r"\s+", "", value).upper())


def target_fields(plan):
    """按实际审阅 SQL 的长度和精度核验数据库。"""
    columns = validated_columns(plan)
    return [{"name": c["name"], "type": physical_type(columns[c["name"]]["type"]), "required": c["required"],
             "primaryKey": c["primaryKey"], "description": c["label"]} for c in plan["fields"]]


def merge_delivery(previous, addition):
    """同一张表再次扩列时仅合并已核验的原始列声明，保留既有类型、默认值和索引。"""
    before = validated_columns(previous)
    extra = validated_columns(addition)
    if before.keys() & extra.keys():
        raise ValueError("新增列和已确认表设计重复。")
    end = max(column.end("comment") for column in before.values())
    prefix = "ADD COLUMN " if previous["operation"] == "alter" else ""
    fragments = "".join(",\n  " + prefix + col.group().rstrip() for col in extra.values())
    sql = previous["sql"]
    result = {**previous, "fields": previous["fields"] + addition["fields"], "sql": sql[:end] + fragments + sql[end:]}
    validated_columns(result)
    return result


def physical_name(config, logical):
    """在设计阶段即绑定真实表名，执行前再次按当前挂载复核。"""
    from app.services.entity_table_binding import bind_plan_entity_tables

    if not re.fullmatch(r"[a-z][a-z0-9_]*", logical) or logical.endswith("_"):
        raise ValueError("请使用小写字母开头的逻辑表名。")
    bound = bind_plan_entity_tables({"entities": [{"id": logical}]}, config)
    return bound["entities"][0]["table_name"]


def inspect_table(workspace, plan, database):
    """外部执行后比对列和主键，已部分执行时阻止重复提交完整变更。"""
    db, names = database
    table = plan["table"]
    if any(plan[k] != db[k] for k in ("sourceId", "schema", "builtin")):
        raise ValueError(f"{table} 的目标库已变化，请重新设计。")
    actual = {}
    if table in names:
        actual = {c["name"]: c for c in read_columns(workspace, db, table)}
        if not actual:
            raise ValueError(f"无法读取 {table} 的实际结构。")
    elif plan["operation"] == "alter":
        raise ValueError(f"待变更表 {table} 已不存在。")
    expected = target_fields(plan)
    present = any(c["name"] in actual for c in expected)
    if present or (actual and plan["operation"] == "create"):
        for c in expected:
            found = actual.get(c["name"], {})
            actual_type = physical_type(found.get("type", ""))
            if actual_type != c["type"] or any(found.get(k) != c[k] for k in ("required", "primaryKey")):
                raise ValueError(f"{table}.{c['name']} 与目标结构不一致，请核对列类型、可空性及主键。")
        if plan["operation"] == "create" and {name for name, field in actual.items() if field.get("primaryKey")} != {
                c["name"] for c in expected if c["primaryKey"]}:
            raise ValueError(f"{table} 的实际主键不匹配。")
    return list(actual.values()), present


def design_changes(workspace, config, source, proposal):
    """根据实际目录区分 CREATE 与 ALTER，将内置新表名转换为物理名。"""
    db, names = catalog(workspace, source["sourceId"])
    selected = {identity(t) for t in source["tables"]}
    changes = []
    for change in proposal.changes:
        table = change.table
        operation = "alter" if table in names else "create"
        if operation == "alter":
            if (db["sourceId"], table) not in selected:
                raise ValueError(f"{table} 已存在，请先选择该表。")
            fields = read_columns(workspace, db, table)
            existing = {field["name"].casefold() for field in fields}
            if not fields or any(c.name.casefold() in existing for c in change.fields):
                raise ValueError(f"{table} 只能提交尚未定义的新增列。")
        else:
            if db["builtin"]:
                table = physical_name(config, table)
            if any(n.casefold() == table.casefold() for n in names):
                raise ValueError(f"{table} 已存在，请选择实际表。")
        if any(p["table"] == table for p in changes):
            raise ValueError("同一张表只能提供一份变更。")
        plan = {**change.model_dump(), **db, "table": table, "operation": operation}
        validate_design(plan)
        plan["sql"] = ""
        changes.append(plan)
    return changes


def reviewed_plans(raw, database, *, allow_pending=False):
    """仅设计和生成时允许尚无 SQL 的表，执行及确认必须全部通过校验。"""
    db, _ = database
    if not isinstance(raw, dict) or raw.get("sourceId") != db["sourceId"]:
        raise ValueError("变更目标库已改变。")
    changes = raw.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 12:
        raise ValueError("请先生成表方案。")
    plans = []
    for entry in changes:
        plan = ReviewedTable.model_validate(entry).model_dump(by_alias=True)
        if any(plan[key] != value for key, value in db.items()):
            raise ValueError("表结构、目标库或 SQL 已变化，请重新预览。")
        if allow_pending and not plan["sql"]:
            validate_design(plan)
        else:
            validated_columns(plan)
        if any(p["table"] == plan["table"] for p in plans):
            raise ValueError("表方案重复。")
        plans.append(plan)
    return plans


def verified_source(workspace, data, source, proposal):
    """预览、确认均重读数据库；把已执行的变更作为交付记录，字段一律取自真实表。"""
    db = catalog(workspace, source["sourceId"])
    changes = reviewed_plans(proposal, db)
    if not db[0]["builtin"]:
        source_entry = next(s for s in public_catalog(workspace, source_id=source["sourceId"]).sources
                            if s.id == source["sourceId"])
        registered = {item.table for item in source_entry.managed_tables}
        if any(p["table"] not in registered for p in changes):
            raise ValueError("请先核验并登记实际表。")
    plans = {identity(p): p for p in data.get("tablePlans", [])}
    selected = {identity(t) for t in source["tables"]}
    for plan in changes:
        if plan["builtin"] and plan["operation"] == "create":
            from app.services.application_config.repository import ApplicationConfigRepository

            if physical_name(ApplicationConfigRepository(workspace).load(), entity_projection(plan)["id"]) != plan["table"]:
                raise ValueError("模拟表与当前应用绑定不一致。")
        _, ready = inspect_table(workspace, plan, db)
        if not ready:
            raise ValueError(f"{plan['table']} 尚未完成变更，请执行后重新核验。")
        key = identity(plan)
        previous = plans.get(key)
        if previous and plan["operation"] == "alter" and previous != plan:
            # 同一轮新增表再次扩列，交付完整表定义，避免重复创建。
            plan = merge_delivery(previous, plan)
        plans[key] = plan
        selected.add(key)
    source["tables"] = [{"sourceId": s, "table": t} for s, t in sorted(selected)]
    return {**data, "tablePlans": list(plans.values())}, changes

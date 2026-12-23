"""解析并校验实体 CREATE TABLE 的受控 MySQL 语法，不改写模型 SQL。"""

import re
from dataclasses import dataclass
from typing import Any

from app.services.authorization_table_projection import sql_tokens


_IDENTIFIER = r"`(?:``|[^`\x00])+`"
_COMMENT = r"'(?:''|\\\\|[^'\\\x00])*'"
_TYPE = r"[A-Z]+(?:\s*\(\s*[0-9]+(?:\s*,\s*[0-9]+)?\s*\))?"
_CREATE = re.compile(rf"CREATE\s+TABLE\s+(?P<table>{_IDENTIFIER})\s*\(\s*", re.I)
# SHOW CREATE TABLE 可能显式输出列排序规则，并用 DEFAULT NULL 表示可空列。
_COLUMN = re.compile(
    rf"(?P<name>{_IDENTIFIER})\s+(?P<type>{_TYPE})"
    r"(?:\s+COLLATE\s+(?P<collation>utf8mb4_bin))?(?:\s+(?P<required>NOT\s+)?NULL)?"
    r"(?:(?P<default>\s+DEFAULT\s+CURRENT_TIMESTAMP(?:\(\))?"
    r"(?:\s+ON\s+UPDATE\s+CURRENT_TIMESTAMP(?:\(\))?)?)|(?P<default_null>\s+DEFAULT\s+NULL))?"
    rf"\s+COMMENT\s+(?P<comment>{_COMMENT})\s*",
    re.I,
)
_PRIMARY = re.compile(rf"PRIMARY\s+KEY\s*\(\s*(?P<column>{_IDENTIFIER})\s*\)\s*", re.I)
_INDEX = re.compile(
    rf"(?:KEY|INDEX)\s+(?P<index>{_IDENTIFIER})\s*\(\s*(?P<column>{_IDENTIFIER})\s*\)\s*", re.I
)
_OPTIONS = re.compile(
    r"\s*ENGINE\s*=\s*InnoDB\s+DEFAULT\s+(?:CHARSET|CHARACTER\s+SET)\s*=\s*utf8mb4"
    rf"\s+COLLATE\s*=\s*utf8mb4_bin\s+COMMENT\s*=\s*(?P<comment>{_COMMENT})\s*;?\s*",
    re.I,
)
_SEPARATOR = re.compile(r",\s*")
_FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_MARKED_IDENTITY = re.compile(r"^唯一标识(?:符)?[。.]?$|[（(「“]唯一标识(?:符)?[）)」”]")
_VARCHAR = re.compile(r"VARCHAR\(([1-9][0-9]{0,4})\)")
_DECIMAL = re.compile(r"DECIMAL\(([1-9][0-9]?),([0-9]{1,2})\)")
_TYPES = {
    "text": _VARCHAR.pattern,
    "long_text": r"VARCHAR\(512\)",
    "enum": _VARCHAR.pattern,
    "number": r"INT|BIGINT",
    "decimal": _DECIMAL.pattern,
    "date": r"TIMESTAMP",
    "datetime": r"TIMESTAMP",
    "boolean": r"TINYINT\(1\)",
}


@dataclass(frozen=True)
class EntityDdlStructure:
    """保留列声明与表注释的原始片段，供交付增量比较使用。"""

    columns: dict[str, re.Match[str]]
    primary: str | None
    indexes: set[str]
    table_comment: str


def _identifier(quoted: str) -> str:
    """解码反引号标识符并比较原始规划名称。"""

    return quoted[1:-1].replace("``", "`")


def _validate_column(match: re.Match, field: dict[str, Any] | None) -> str:
    """核对列身份、语义类型、可空性以及允许的时间默认值语法。"""

    name = _identifier(match["name"])
    sql_type = re.sub(r"\s+", "", match["type"]).upper()
    allowed_types = (_TYPES[field["type"]],) if field is not None else _TYPES.values()
    if not any(re.fullmatch(pattern, sql_type) for pattern in allowed_types):
        raise ValueError(f"字段 `{name}` 的类型不符合已确认设计或 DDL 规则。")
    if size := _VARCHAR.fullmatch(sql_type):
        length = int(size[1])
        if length > 16383:
            raise ValueError(f"字段 `{name}` 的字符长度超出 MySQL 限制。")
        if field is not None and field["type"] == "enum" and any(
            len(value) > length for value in field.get("enum_values", [])
        ):
            raise ValueError(f"字段 `{name}` 的 VARCHAR 长度不足以容纳已确认的枚举取值。")
    elif match["collation"]:
        raise ValueError(f"字段 `{name}` 的类型不支持 COLLATE。")
    if precision := _DECIMAL.fullmatch(sql_type):
        total, scale = int(precision[1]), int(precision[2])
        if total > 65 or scale > min(30, total):
            raise ValueError(f"字段 `{name}` 的小数精度超出 MySQL 限制。")
    if field is not None and bool(match["required"]) != field["required"]:
        raise ValueError(f"字段 `{name}` 的可空性与已确认设计不一致。")
    if match["required"] and match["default_null"]:
        raise ValueError(f"非空字段 `{name}` 不能使用 DEFAULT NULL。")
    if match["default"] and sql_type != "TIMESTAMP":
        raise ValueError(f"字段 `{name}` 不能使用审计时间默认值。")
    return sql_type


def parse_planning_add_columns(sql: str, table_name: str, fields: list[dict]) -> dict[str, re.Match]:
    """逐项消费单条 ALTER，仅允许计划中明确的 ADD COLUMN 可空列。"""
    header = re.match(rf"ALTER\s+TABLE\s+({_IDENTIFIER})\s+", sql, re.I)
    if not header or _identifier(header[1]) != table_name:
        raise ValueError("ALTER TABLE 目标表与设计不一致。")
    expected = {field["name"]: field for field in fields}
    columns = {}
    cursor = header.end()
    while True:
        add = re.compile(r"ADD\s+COLUMN\s+", re.I).match(sql, cursor)
        col = _COLUMN.match(sql, add.end()) if add else None
        if not col or col["required"] or col["default"] or col["collation"]:
            raise ValueError("仅允许 ADD COLUMN 新增可空列，禁止其他变更。")
        name = _identifier(col["name"])
        if name not in expected or name in columns:
            raise ValueError("新增列重复或超出表设计范围。")
        _validate_column(col, expected[name])
        columns[name] = col
        separator = _SEPARATOR.match(sql, col.end())
        if not separator:
            if not re.fullmatch(r";?\s*", sql[col.end():]) or columns.keys() != expected.keys():
                raise ValueError("新增列不完整或包含额外 SQL。")
            return columns
        cursor = separator.end()


def parse_entity_ddl(sql: str, table_name: str) -> EntityDdlStructure:
    """识别单条建表语句及其声明，不调整原始 SQL 的换行或注释。"""

    create = _CREATE.match(sql)
    if not create or _identifier(create["table"]) != table_name:
        raise ValueError("DDL 必须是当前目标表的一条 CREATE TABLE 语句。")

    columns: dict[str, re.Match[str]] = {}
    primary = None
    indexes: set[str] = set()
    cursor = create.end()
    # 按允许的声明消费 SQL，注释中的逗号、括号和分号不会被当作 SQL 分隔符。
    while True:
        if column := _COLUMN.match(sql, cursor):
            name = _identifier(column["name"])
            if not _FIELD_NAME.fullmatch(name) or name in columns:
                raise ValueError("DDL 包含无效或重复字段。")
            columns[name] = column
            cursor = column.end()
        elif key := _PRIMARY.match(sql, cursor):
            if primary is not None:
                raise ValueError("DDL 最多允许一个单列主键。")
            primary = _identifier(key["column"])
            cursor = key.end()
        elif index := _INDEX.match(sql, cursor):
            name = _identifier(index["index"])
            target = _identifier(index["column"])
            if name != f"idx_{target}" or len(name) > 64 or target in indexes:
                raise ValueError("普通索引名称无效或重复。")
            indexes.add(target)
            cursor = index.end()
        else:
            raise ValueError("DDL 含有不支持的列定义或约束。")

        if sql[cursor:cursor + 1] == ")":
            break
        separator = _SEPARATOR.match(sql, cursor)
        if separator is None:
            raise ValueError("DDL 建表定义不完整。")
        cursor = separator.end()

    options = _OPTIONS.fullmatch(sql, cursor + 1)
    if not options:
        raise ValueError("DDL 表选项无效，或包含额外 SQL 语句。")
    if not columns or not indexes <= columns.keys() or (primary is not None and primary not in columns):
        raise ValueError("DDL 缺少字段或键引用了不存在的字段。")
    return EntityDdlStructure(columns, primary, indexes, options["comment"])


def _omit_actual_column_collations(sql: str) -> str:
    """省略 CREATE 表体中直接声明的列排序规则，保留表选项及原始注释。"""
    create = _CREATE.match(sql)
    if not create:
        return sql

    body = sql[create.end():]
    try:
        tokens = sql_tokens(body)
    except ValueError:
        return sql

    parts = [sql[:create.end()]]
    cursor = depth = 0
    is_column = False
    for index, (word, start, _) in enumerate(tokens):
        if depth == 0:
            if word == ")":
                break
            # SHOW CREATE TABLE 为列名加反引号。顶层分隔符之后也可能是索引或约束。
            if index == 0 or tokens[index - 1][0] == ",":
                is_column = word.startswith("`")
            if is_column and word.upper() == "COLLATE" and index + 1 < len(tokens):
                collation, _, end = tokens[index + 1]
                if re.fullmatch(r"[a-zA-Z0-9_]+", collation.strip("`")):
                    parts.append(body[cursor:start].rstrip(" \t"))
                    cursor = end

        # 字段类型、表达式和索引字段内的逗号不分隔表定义。
        if word == "(":
            depth += 1
        elif word == ")":
            depth -= 1
    parts.append(body[cursor:])
    return "".join(parts)


def format_actual_entity_ddl(sql: str, table_name: str) -> str:
    """把数据库读回的列定义整理成目标建表语句的展示格式。"""
    sql = _omit_actual_column_collations(sql)
    try:
        structure = parse_entity_ddl(sql, table_name)
    except ValueError:
        # 完整列格式化失败时仍返回已移除列级排序规则的 SQL。
        return sql

    parts: list[str] = []
    cursor = 0
    for column in structure.columns.values():
        parts.append(sql[cursor:column.start()])
        nullable = "NOT NULL" if column["required"] else "NULL"
        default = (column["default"] or "").upper()
        parts.append(f"{column['name']} {column['type'].upper()} {nullable}{default} COMMENT {column['comment']}")
        cursor = column.end("comment")
    parts.append(sql[cursor:])
    return "".join(parts)


def validate_entity_ddl(sql: str, entity: dict[str, Any], *, require_primary: bool = False) -> None:
    """核对正式实体字段和键，允许存在额外列。"""

    structure = parse_entity_ddl(sql, entity["table_name"])
    # 模拟数据库要求显式主键，普通业务字段即使名为 id 也不能替代主键声明。
    if require_primary and structure.primary is None:
        raise ValueError("目标建表语句缺少主键（PRIMARY KEY）。请在字段设计中标明非空唯一标识，再更新建表语句。")
    fields = entity["fields"]
    by_name = {field["name"]: field for field in fields}
    if missing := "、".join(name for name in by_name if name not in structure.columns):
        raise ValueError(f"DDL 缺少已确认的字段 {missing}。")
    column_types = {name: _validate_column(column, by_name.get(name)) for name, column in structure.columns.items()}
    _validate_keys(fields, column_types, structure.primary, structure.indexes)


def _validate_keys(
    fields: list[dict[str, Any]], column_types: dict[str, str], primary: str | None, indexes: set[str],
) -> None:
    """核对主键依据、普通索引的目标区分度及字符索引长度。"""

    by_name = {field["name"]: field for field in fields}
    marked = {
        field["name"] for field in fields
        if any(_MARKED_IDENTITY.search(field.get(key, "")) for key in ("label", "description"))
    }
    if marked and {primary} != marked:
        raise ValueError("DDL 的单列主键必须对应正式设计中标注为唯一标识的字段。")
    if primary is not None:
        field = by_name.get(primary)
        if not field or not field["required"] or not any(
            "唯一标识" in field.get(key, "") for key in ("label", "description")
        ):
            raise ValueError("DDL 的单列主键缺少非空唯一标识依据。")
    if primary in indexes or len(indexes) > 64:
        raise ValueError("普通索引目标不存在、重复覆盖主键或超过数量限制。")
    # 布尔和二值枚举的取值范围可以从正式设计直接确定，其他字段由模型按业务语义判断。
    for field in fields:
        if field["name"] in indexes and (
            field["type"] == "boolean"
            or (field["type"] == "enum" and len(set(field.get("enum_values", []))) <= 2)
        ):
            raise ValueError(f"字段 `{field['name']}` 的取值区分度不足，不能创建普通索引。")
    for target in indexes | ({primary} if primary is not None else set()):
        if (size := _VARCHAR.fullmatch(column_types[target])) and int(size[1]) > 255:
            raise ValueError(f"字段 `{target}` 用作主键或普通索引时，VARCHAR 长度不得超过 255 个字符。")

"""把后端规划的已引用数据库列展示为紧凑字段表。"""

import json


def _cell(column, key):
    """格式化单元格，区分缺失、无默认值和字面值。"""
    if key not in column:
        return "未知"
    value = column[key]
    if key == "defaultValue":
        text = "无" if value is None else json.dumps(value, ensure_ascii=False)
    elif isinstance(value, bool):
        text = "是" if value else "否"
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\r", "\\r").replace("\n", "\\n")


def database_snapshot_table(snapshot):
    """仅展示快照已有列，将一致的自增及默认值属性提到表前。"""
    if not isinstance(snapshot, dict) or snapshot.get("sourceType") != "database":
        return None
    details = snapshot.get("details", {})
    columns = details.get("columns")
    if not isinstance(columns, list) or not all(isinstance(c, dict) for c in columns):
        return None
    table = ".".join(filter(None, [details.get("schema"), details.get("table")]))
    description = details.get("description")
    lines = [f"数据源：{snapshot.get('sourceId', '')}", "表：" + table + (f"（{description}）" if description else "")]
    if not columns:
        return "\n".join([*lines, "当前接口未引用具体列。"])
    fields = {"name": "列名", "type": "类型", "nullable": "可空", "primaryKey": "主键", "description": "含义"}
    notes = []
    for key, label in (("autoIncrement", "自增"), ("defaultValue", "默认值")):
        values = {_cell(col, key) for col in columns}
        if len(values) == 1:
            value = values.pop()
            if (key, value) in {("autoIncrement", "否"), ("defaultValue", "无")}:
                notes.append("无" + label)
            else:
                notes.append(label + "：" + value)
        else:
            fields[key] = label
    for col in columns:
        for key in col:
            if key in {"autoIncrement", "defaultValue"}:
                continue
            if key == "required" and "nullable" in col and col[key] is (not col["nullable"]):
                continue
            fields.setdefault(key, "必填" if key == "required" else key)
    note = "；共同属性：" + "、".join(notes) if notes else ""
    lines.extend(["当前接口引用的列" + note + "。", " | ".join(fields.values()), " | ".join("---" for _ in fields)])
    lines.extend(" | ".join(_cell(col, key) for key in fields) for col in columns)
    return "\n".join(lines)

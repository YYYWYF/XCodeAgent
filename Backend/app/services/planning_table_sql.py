"""按表传递设计原文，生成受限的 MySQL 预览，模型没有数据库写入工具。"""

import re

from app.agents.main.planning_table_prompt import SQL_RULES, table_structure
from app.services.planning_table_design import parse_design, read_questions
from app.services.planning_tables import physical_name, physical_type, reviewed_plans, validated_columns
from app.services.technical_planning_inputs import Resource, evidence
from app.workspace.technical_plan_tables import Tables, section_ranges, table


def _sql_context(workspace, data, database, config, request, source):
    """重新核对逻辑设计、物理表名和引用范围，只提取当前表的原始字段章节。"""
    raw = request.proposal
    plans = reviewed_plans(raw, database, allow_pending=True)
    markdown = raw.get("markdown")
    if not isinstance(markdown, str) or len(markdown) > 300000:
        raise ValueError("缺少表设计原文，请重新设计。")
    design = parse_design(markdown)
    if isinstance(design, list) or len(design.changes) != len(plans):
        raise ValueError("表设计范围已变化，请重新设计。")
    by_name = {}
    db, names = database
    selected = {ref["table"] for ref in source["tables"]}
    for change, plan in zip(design.changes, plans, strict=True):
        name = change.table
        creating = design.operations[name] == "新建表"
        physical = physical_name(config, name) if creating and db["builtin"] else name
        if (physical != plan["table"] or creating != (plan["operation"] == "create")
                or change.model_dump()["fields"] != plan["fields"] or change.name != plan["name"]
                or creating == (physical in names) or (not creating and physical not in selected)):
            raise ValueError(f"{name} 的设计或实际目录已变化，请重新设计。")
        by_name[name] = plan
    current = next((name for name, plan in by_name.items() if plan["table"] == request.table), None)
    if not current:
        raise ValueError("当前表不在设计范围内。")
    plan = by_name[current]
    start, end = section_ranges(markdown)["字段 " + current]
    operation = "新建表" if plan["operation"] == "create" else "新增字段"
    parts = [f"# 当前数据表\n物理表名：{plan['table']}\n操作：{operation}\n名称：{plan['name']}\n说明：{plan['description']}",
             markdown[start:end].strip()]
    # 只读本次涉及的已有表。引用已生成表时直接使用经过校验的物理类型。
    links = [r for r in design.relations if current in (r.fromTable, r.toTable)]
    related = {current} | {name for r in links for name in (r.fromTable, r.toTable)}
    existing = [name for name in related if name in names]
    columns = {}
    if existing:
        resource = Resource(kind="table", tables=[{"table": t, "sourceId": db["sourceId"]} for t in existing])
        records = evidence(workspace, {**data, "items": [{"name": request.target}], "sources": [resource.model_dump()]})
        for row in records:
            columns[row["table"]] = {c["name"]: physical_type(c["type"]) for c in row["fields"]}
            if row["table"] == current:
                parts.append(table_structure("已有字段", row["fields"]))
    for name in related:
        other = by_name.get(name)
        if other and name != current and other["sql"]:
            columns.setdefault(name, {}).update({key: physical_type(col["type"])
                                                 for key, col in validated_columns(other).items()})
    constraints = {}
    rows = []
    for link in links:
        col, name, target = link.fromColumn, link.toTable, link.toColumn
        if link.fromTable != current:
            col, name, target = link.toColumn, link.fromTable, link.fromColumn
        known = columns.get(name, {}).get(target)
        if known:
            if constraints.setdefault(col, known) != known:
                raise ValueError(f"{col} 的关联列类型冲突，请重新设计。")
        elif name not in by_name or not any(c["name"] == target for c in by_name[name]["fields"]):
            raise ValueError(f"无法核对 {name}.{target}，请重新设计。")
        rows.append({"当前字段": col, "关联表": name, "关联字段": target, "物理类型": known or "待生成",
                     "关系": f"{link.fromTable} → {link.toTable}（{link.cardinality}）"})
    if rows:
        parts.append(table("关联字段", rows))
    purposes = {r["name"]: r["purpose"] for r in data["items"]}
    uses = [row["target"] for row in design.usage if current in row["tables"]]
    if not uses or any(name not in purposes for name in uses):
        raise ValueError("接口使用范围已变化，请重新设计。")
    parts.append(table("接口用途", [{"接口": name, "用途": purposes[name]} for name in uses]))
    if plan["sql"]:
        parts.append("## 上一版 SQL\n" + plan["sql"])
    if request.feedback:
        parts.append("## 用户补充意见\n" + request.feedback)
    return plan, "\n\n".join(parts), constraints, columns.get(current, {}), links


def generate_table_sql(workspace, data, database, config, request, source):
    """单表独立生成；一次格式修正仍失败则交由用户重试，业务问题直接返回。"""
    from app.agents.main.planning_source_agent import run_structure_agent

    plan, prompt, constraints, existing, links = _sql_context(workspace, data, database, config, request, source)
    original = prompt
    for attempt in range(2):
        raw = run_structure_agent("planning-table-sql", SQL_RULES, prompt)
        try:
            if raw.startswith("## 待确认问题"):
                return {"tableQuestions": read_questions(Tables(raw, prefix="# 技术规划\n"))}
            block = re.fullmatch(r"```sql[ \t]*\r?\n([\s\S]+?)\r?\n```", raw, re.I)
            if not block or len(block[1]) > 65536:
                raise ValueError("请仅返回一个完整的 sql 代码块。")
            sql = block[1].strip().replace("\r\n", "\n")
            parsed = validated_columns({**plan, "sql": sql})
            types = {**existing, **{name: physical_type(col["type"]) for name, col in parsed.items()}}
            for col, expected in constraints.items():
                if types.get(col) != expected:
                    raise ValueError(f"关联列 {col} 必须使用 {expected}。")
            for link in links:
                if link.fromTable == link.toTable and types.get(link.fromColumn) != types.get(link.toColumn):
                    raise ValueError("自关联字段类型不一致。")
            return {"sql": sql}
        except ValueError as exc:
            if attempt:
                raise
            prompt = f"{original}\n\n## 请修正本次 SQL\n{exc}\n{raw[:65536]}"

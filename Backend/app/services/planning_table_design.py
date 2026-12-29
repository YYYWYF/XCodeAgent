"""建表 Agent 的只读目录、模型结果约束及关联字段核对。"""

from threading import Lock
from typing import Literal

from pydantic import Field

from app.agents.main.planning_table_prompt import DESIGN_CONSTRAINTS, DESIGN_RULES, design_prompt, table_structure
from app.agents.main.technical_plan_line_errors import RowIssue, TableIssue, at_row, unique_rows
from app.services.planning_source_matching import _Candidate, _resource_copy, _shortlist
from app.services.data_sources import public_catalog
from app.services.planning_tables import Change, Column, physical_type, validate_design
from app.services.technical_planning_inputs import InputModel, Resource, SourceUnavailable, evidence
from app.services.markdown_fence import unwrap_markdown
from app.workspace.technical_plan_tables import Tables, flag


class Relation(InputModel):
    """关联只用于审阅，不授权执行外键变更。"""

    fromTable: str
    fromColumn: str
    toTable: str
    toColumn: str
    cardinality: Literal["一对一", "一对多", "多对一"]


class Proposal(InputModel):
    """允许所有接口直接复用已核实的表。"""

    changes: list[Change] = Field(max_length=12)
    operations: dict[str, str]
    markdown: str = Field(max_length=300000)
    usage: list[dict] = Field(min_length=1, max_length=24)
    relations: list[Relation] = Field(default_factory=list, max_length=64)


def read_questions(doc: Tables) -> list[dict[str, str]]:
    """只接受独立的问题表，避免把不完整提案交付给下一阶段。"""
    rows = doc.rows("待确认问题", "问题 原因 建议", required=True)
    doc.finish()
    if not rows or len(rows) > 10 or any(not row["问题"] for row in rows):
        raise ValueError("请提供一至十个具体的待确认问题。")
    if any(len(value) > 1000 for row in rows for value in row.values()):
        raise ValueError("问题、原因和建议每项请限制在 1000 字以内。")
    return [{"question": row["问题"], "reason": row["原因"], "suggestion": row["建议"]} for row in rows]


def parse_design(markdown: str) -> Proposal | list[dict[str, str]]:
    """从表设计原文派生校验对象，字段章节原文留给 SQL Agent。"""
    doc = Tables(markdown, prefix="# 技术规划\n")
    if "待确认问题" in doc.pending:
        return read_questions(doc)
    entries = doc.rows("数据表", "表名 名称 操作 说明", required=True)
    operations = {}
    changes = []
    for row in unique_rows(entries, "表名"):
        name, action = row["表名"], row["操作"]
        if action not in {"新建表", "新增字段", "复用表"}:
            raise RowIssue("操作限新建表、新增字段或复用表。", {"表名": name}, title="数据表")
        operations[name] = action
        if action == "复用表":
            continue
        fields = []
        columns = doc.rows("字段 " + name, "字段 名称 类型 非空 主键 说明", required=True)
        for col in unique_rows(columns, "字段"):
            with at_row(col):
                enum = col["类型"] == "enum"
                values = [value.strip() for value in col["说明"].split("、")] if enum else []
                fields.append(Column(name=col["字段"], label=col["名称"], type=col["类型"],
                                     required=flag(col["非空"], "非空"), primaryKey=flag(col["主键"], "主键"),
                                     enumValues=values, description="" if enum else col["说明"]))
        with at_row(row):
            changes.append(Change(table=name, name=row["名称"], description=row["说明"], fields=fields))
    relations = []
    for r in doc.rows("表关联关系", "来源表 来源字段 关联表 关联字段 关系"):
        with at_row(r):
            relations.append(Relation(fromTable=r["来源表"], fromColumn=r["来源字段"], toTable=r["关联表"],
                                      toColumn=r["关联字段"], cardinality=r["关系"]))
    usage = [{"target": r["接口"], "tables": [v.strip() for v in r["使用表"].replace("，", ",").split(",")]}
             for r in doc.rows("接口使用关系", "接口 使用表", required=True)]
    doc.finish()
    if {name for row in usage for name in row["tables"]} != set(operations):
        raise TableIssue(f"接口使用关系与数据表清单不一致。所用表应为 {'、'.join(operations)}。", "接口使用关系")
    return Proposal(changes=changes, usage=usage, relations=relations, operations=operations, markdown=markdown)


def _catalog_choices(workspace, database, selected, targets, items, feedback):
    """仅在目标库内挑选未展示结构的候选，外部库限制为已登记且仍存在的表。"""
    db, names = database
    if not db["sourceId"]:
        return {}
    if not db["builtin"]:
        registered = {t.table for entry in public_catalog(workspace, source_id=db["sourceId"]).sources
                      if entry.type == "database" and entry.id == db["sourceId"]
                      for t in entry.managed_tables}
        names = {name: desc for name, desc in names.items() if name in registered}
    choices = [_Candidate(name, (desc or "")[:120], {"sourceId": db["sourceId"], "table": name})
               for name, desc in names.items() if name not in selected]
    purpose = " ".join(row["purpose"] for row in items if row["name"] in targets)
    candidates = _shortlist(choices, " ".join(targets), purpose + " " + feedback)
    return {f"T{i}": entry for i, entry in enumerate(candidates, 1)}


def _validate_relations(proposal, inspected):
    """先核对逻辑列是否存在，物理类型等 SQL 生成后再比对。"""
    columns = {name: {c["name"]: physical_type(c["type"]) for c in fields} for name, fields in inspected.items()}
    for change in proposal.changes:
        columns.setdefault(change.table, {}).update({c.name: None for c in change.fields})
    for link in proposal.relations:
        identity = {"来源表": link.fromTable, "来源字段": link.fromColumn, "关联表": link.toTable, "关联字段": link.toColumn}
        if (link.fromColumn not in columns.get(link.fromTable, ())
                or link.toColumn not in columns.get(link.toTable, ())):
            raise RowIssue("表关联引用了未核对的列，请重新设计。", identity, title="表关联关系")
        left, right = columns[link.fromTable][link.fromColumn], columns[link.toTable][link.toColumn]
        if left and right and left != right:
            raise RowIssue("已有表的关联字段类型不一致，请核对关联。", identity, title="表关联关系")


def propose_tables(workspace, data, database, item, targets, resources, sections, feedback):
    """在本轮只读目录内按需查询字段，只有已读资源可以进入接口用表清单。"""
    from app.agents.main.planning_output_repair import generate_checked
    from app.agents.main.planning_source_agent import run_structure_agent

    inspected = {row["table"]: row["fields"] for row in resources}
    selected = set(inspected)
    choices = _catalog_choices(workspace, database, inspected, targets, data["items"], feedback)
    results = {}
    lock = Lock()

    def read_table_structure(ref: str) -> str:
        """按候选目录的编号读取当前库表结构。ref 只填一个编号，例如 T1。"""
        if ref not in choices:
            return "请使用本轮目录中的表编号。"
        # 并行工具调用共用一次预算，重复读取返回同一份脱敏结构。
        with lock:
            if ref in results:
                return results[ref]
            if len(results) >= 16:
                return "已达到读取上限，请依据已核对的结构设计或向用户提问。"
            resource = Resource(kind="table", tables=[choices[ref].ref])
            try:
                row, = evidence(workspace, {**data, "items": [item], "sources": [resource.model_dump()]})
            except SourceUnavailable as exc:
                results[ref] = str(exc)
            else:
                inspected[row["table"]] = row["fields"]
                results[ref] = table_structure(f"已有表 {row['table']}", row["fields"])
            return results[ref]

    def invoke(prompt: str) -> str:
        """首次设计使用完整方案协议。"""
        return run_structure_agent("planning-table-design", DESIGN_RULES, prompt, read_table_structure)

    def repair_invoke(prompt: str) -> str:
        """纠错共享只读目录、缓存和额度，输出范围由本次诊断限定。"""
        return run_structure_agent("planning-table-design", DESIGN_CONSTRAINTS, prompt, read_table_structure)

    def check(raw: str, _retry: bool) -> tuple:
        """只复核模型提案，实际库表检查和 SQL 执行留在原步骤。"""
        answer = parse_design(unwrap_markdown(raw)[0].strip())
        if isinstance(answer, list):
            return None, [], [
                {key: _resource_copy(value, choices) for key, value in row.items()} for row in answer
            ]
        _validate_relations(answer, inspected)
        for name, action in answer.operations.items():
            if action == "复用表" and name not in inspected:
                raise RowIssue(f"未核对 {name} 的实际结构，请重新设计。", {"表名": name}, title="数据表")
            if (action == "新建表") == (name in database[1]):
                raise RowIssue(f"{name} 的操作与当前数据库目录不一致，请重新设计。", {"表名": name}, title="数据表")
        for change in answer.changes:
            if change.table in database[1] and change.table not in selected:
                return None, [], f"需要为 {change.table} 新增字段，请返回选源并选中该表后重新设计。"
            change.description = _resource_copy(change.description, choices)
            operation = "alter" if change.table in database[1] else "create"
            try:
                validate_design({**change.model_dump(), "operation": operation})
            except ValueError as exc:
                # 单个主键或新增列的非空约束可定位到行，缺主键等跨行约束只在当前表内处理。
                title = "字段 " + change.table
                affected = [col for col in change.fields if col.primaryKey or (operation == "alter" and col.required)]
                if len(affected) == 1 and len({col.label for col in change.fields}) == len(change.fields):
                    raise RowIssue(str(exc), {"字段": affected[0].name}, title=title) from exc
                raise TableIssue(str(exc), title, columns="字段 名称 类型 非空 主键 说明") from exc
        if sorted(row["target"] for row in answer.usage) != sorted(targets):
            reason = "接口使用关系须按原名覆盖所有已选接口，各出现一次。"
            unknown = [r["target"] for r in answer.usage if r["target"] not in targets]
            missing = set(targets) - {r["target"] for r in answer.usage}
            if len(unknown) == len(missing) == 1 and len(answer.usage) == len(targets):
                raise RowIssue(reason + f"本行应为「{missing.pop()}」，保留原使用表。",
                               {"接口": unknown[0]}, title="接口使用关系")
            raise TableIssue(reason + "、".join(targets), "接口使用关系")
        return answer, [{"table": name} for name in inspected], []

    prompt = design_prompt(item, sections, choices, feedback)
    return generate_checked(prompt, check, context=prompt, invoke=invoke, repair_invoke=repair_invoke)

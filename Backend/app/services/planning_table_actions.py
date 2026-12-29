"""按需选择候选表、生成变更预览和核对实际结构。"""
from app.agents.main.planning_table_prompt import table_structure
from app.services.planning_tables import catalog, design_changes, inspect_table, reviewed_plans, verified_source
from app.services.technical_planning_inputs import Resource, evidence
from app.workspace.technical_plan_tables import table


def _design_context(data, item, source, database, resources, previous, covered=()):
    """按当前表、共享需求和上次提案分段，限制跨页信息量，省略数据库连接和 SQL。"""
    db, _ = database
    sections = ["# " + ("模拟数据库" if db["builtin"] else "外部数据库")]
    for resource in resources:
        sections.append(table_structure("已选表 " + resource["table"], resource["fields"]))
    planned = [{"表名": p["table"], "名称": p["name"], "设计说明": p["description"][:300]} for p in data.get("tablePlans", [])
               if p["sourceId"] == source["sourceId"]]
    if planned:
        sections.append(table("已规划表", planned))

    # 优先保留共用表的接口用途，其次保留同页接口。其余接口只列名称，避免重复。
    shared = {row["name"] for row, ref in zip(data["items"], data["sources"])
              if ref and any(t in source["tables"] for t in ref.get("tables", []))}
    same_page = {row["name"] for row in data["items"] if row["pageId"] == item["pageId"]}
    others = {row["name"]: row["purpose"] for row in data["items"] if row["name"] != item["name"]}
    related = [name for name in others if name in shared]
    related.extend(name for name in others if name in same_page and name not in shared)
    related = related[:24]
    sections.append("## 本次覆盖范围\n" + "、".join(covered or [item["name"]]))
    if len(covered) > 1:
        sections.append(table("同时覆盖的接口", [
            {"接口": name, "用途": others[name][:1200]} for name in covered if name != item["name"]
        ]))
    elif not covered and related:
        sections.append(table("相关接口", [
            {"接口": name, "关系": "共用表" if name in shared else "同页", "用途摘要": others[name][:250]}
            for name in related
        ]))
    names = [name for name in others if name not in related]
    if names and not covered:
        sections.append("## 其他接口\n" + "、".join(names))

    if previous:
        reviewed_plans(previous, database, allow_pending=True)
        markdown = previous.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip() or len(markdown) > 300000:
            raise ValueError("请重新生成本次表设计。")
        sections.extend(["# 上一版表设计提案", markdown])
    return sections


def _table_usage(raw, covered, proposed, changes, selected):
    """校验矩阵只引用用户勾选的接口与已知表，并映射到实际物理表名。"""
    if not isinstance(raw, list) or len(raw) != len(covered):
        raise ValueError("方案没有覆盖所有已选接口，请重新生成。")
    physical = {ref["table"]: ref["table"] for ref in selected}
    physical.update({change.table: plan["table"] for change, plan in zip(proposed, changes, strict=True)})
    by_target = {}
    for row in raw:
        if not isinstance(row, dict):
            raise ValueError("接口与表的使用关系无效。")
        target, refs = row.get("target"), row.get("tables")
        if (set(row) != {"target", "tables"} or not isinstance(target, str) or target not in covered or target in by_target
                or not isinstance(refs, list) or not refs
                or any(not isinstance(ref, str) or ref not in physical for ref in refs)):
            raise ValueError("接口与表的使用关系无效，请重新生成。")
        by_target[target] = list(dict.fromkeys(physical[ref] for ref in refs))
    used = {ref for refs in by_target.values() for ref in refs}
    if any(plan["table"] not in used for plan in changes):
        raise ValueError("方案包含未被任何已选接口使用的表，请重新生成。")
    return [{"target": target, "tables": by_target[target]} for target in covered]


def prepare_source(state, request, source, frontend_only):
    """只选库时复用选源 Agent，仅对相关候选按需读取列。"""
    data = state["technical_planning_inputs"]
    proposal = getattr(request, "proposal", None)
    if source["kind"] != "table" or frontend_only:
        if proposal:
            raise ValueError("当前来源不允许提交表设计。")
        return source, data, [], ""
    items = [item for item in data["items"] if item["name"] == request.target]
    if not items:
        raise ValueError("接口已变化。")
    sid = source["sourceId"]
    changes = []
    if sid and any(t["sourceId"] != sid for t in source["tables"]):
        raise ValueError("表引用与变更目标库不一致。")
    if proposal:
        data, changes = verified_source(state["workspace"], data, source, proposal)
    elif not source["tables"]:
        from app.services.planning_source_matching import match_source

        result = match_source(state["workspace"], {**data, "frontendOnly": frontend_only}, items, source, request.feedback)
        if result.get("question"):
            return source, data, [], result["question"]
        source = result["source"]
    source["sourceId"] = ""
    return source, data, changes, ""


def table_action(state, request, config):
    """在第三步门内生成可放弃的方案，检查时只读取已确认设计。"""
    if (config.get("engineering") or {}).get("type") == "frontend":
        raise ValueError("纯前端工程仅支持外部 API。")
    data = state["technical_planning_inputs"]
    workspace = state["workspace"]
    plans = data.get("tablePlans", [])
    if request.action in {"executeTable", "verifyTables"}:
        from app.services.planning_table_execution import run_table_action

        return run_table_action(state, request, config)
    if request.action == "inspectTables" and request.source:
        if request.source != {"kind": "table", "sourceId": "application-database"} or not (
                (config.get("datasource") or {}).get("db") or {}).get("useBuiltin"):
            raise ValueError("当前应用未启用内置库。")
        status = (config.get("managedDatabase") or {}).get("status")
        if status != "REGISTERED":
            return {"statuses": [], "availableTables": [], "registration": status or "PENDING"}
        _, names = catalog(workspace, "application-database")
        return {"statuses": [], "availableTables": list(names), "registration": status}
    if request.action == "inspectTables":
        statuses = []
        for plan in plans:
            try:
                _, ready = inspect_table(workspace, plan, catalog(workspace, plan["sourceId"]))
                statuses.append("结构已核验" if ready else ("待创建或更新模拟表" if plan["builtin"] else "待外部执行"))
            except ValueError as exc:
                statuses.append(str(exc))
        return {"statuses": statuses}

    source = Resource.model_validate(request.source).model_dump()
    sid = source["sourceId"]
    # 外部库未选存量表时只生成独立建表脚本，空标识不能成为可绑定的表引用。
    builtin = bool(((config.get("datasource") or {}).get("db") or {}).get("useBuiltin"))
    offline = not builtin and not sid and not source["tables"]
    if source["kind"] != "table" or (not sid and not offline):
        raise ValueError("请选择变更目标库。")
    if any(t["sourceId"] != sid for t in source["tables"]):
        raise ValueError("请只选择目标数据库下的表。")
    if offline:
        database = ({"builtin": False, "sourceId": "", "schema": "", "sourceName": "外部数据库"}, {})
    else:
        database = catalog(workspace, sid)
    data = {**data, "builtin": database[0]["builtin"]}
    item = next((r for r in data["items"] if r["name"] == request.target), None)
    if not item:
        raise ValueError("请重新选择接口。")
    if request.action == "generateTableSql":
        from app.services.planning_table_sql import generate_table_sql

        return generate_table_sql(workspace, data, database, config, request, source)
    resources = [] if offline else evidence(workspace, {**data, "items": [item], "sources": [source]})
    covered = getattr(request, "coveredTargets", [])
    known = {row["name"] for row in data["items"]}
    if covered and (request.target not in covered or len(set(covered)) != len(covered) or not set(covered) <= known):
        raise ValueError("覆盖接口已变化，请重新勾选，并包含当前接口。")
    sections = _design_context(data, item, source, database, resources, request.proposal, covered)
    if offline:
        sections.append("本次为独立的 MySQL 建表脚本设计。请根据接口需求设计新表，不依赖已有表或数据库连接。")
    from app.services.planning_table_design import propose_tables

    targets = covered or [item["name"]]
    proposal, inspected, question = propose_tables(
        workspace, data, database, item, targets, resources, sections, request.feedback,
    )
    if isinstance(question, list) and question:
        return {"tableQuestions": question}
    if question:
        # 需要重新选表的操作提示不能通过文字回答解决。
        return {"question": question}
    # 复用已有表时不创建空的 SQL 提案，仍须由用户确认采用接口用表关系。
    changes = design_changes(workspace, config, source, proposal, database) if proposal.changes else []
    usage = _table_usage(proposal.usage, targets, proposal.changes, changes, inspected)
    names = {change.table: plan["table"] for change, plan in zip(proposal.changes, changes, strict=True)}
    used = {name for row in usage for name in row["tables"]}
    relations = []
    for link in proposal.relations:
        row = link.model_dump()
        for key in ("fromTable", "toTable"):
            row[key] = names.get(row[key], row[key])
            if row[key] not in used:
                raise ValueError("关联涉及本次接口未使用的表，请重新设计。")
        relations.append(row)
    response = {"tableUsage": usage, "tableRelations": relations}
    if changes:
        response.update(proposal={"sourceId": sid, "changes": changes, "markdown": proposal.markdown}, changes=changes)
    return response

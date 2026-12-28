"""仅根据已确认需求生成业务编排接口，开发阶段再确定资源与规则。"""

from app.services.technical_planning_inputs import page_items
from app.workspace.technical_plan_tables import schema_row, table


REQUIREMENT_RULES = """## 仅根据需求生成契约，开发时配置编排
- 以当前接口的用途和用户补充意见界定职责。根据关联需求、验收要求和绑定动作确定输入、筛选、排序及业务结果。
- 页面展示内容只用于核对相关输出，不要把整页或其他接口的字段一并返回。保留后续操作明确需要的业务标识。
- 按业务语义定义小驼峰字段名、类型、必填和可空。计算与统计字段说明结果口径。相同业务含义参考已有接口命名和类型。
- 不虚构业务约束，不生成控件状态、样式、数据库设计、物理映射、编排步骤或代码。"""


def feasibility_requirements(state: dict, items: list[dict], *, revision: bool) -> str:
    """为来源分析和契约生成补充绑定动作，修订及延后配置时附上引用页面的正式约束。"""
    pages = {item["pageId"] for item in items}
    bindings = {(item["pageId"], b["actionId"], b.get("stepId"))
                for item in items for b in item.get("bindings", [])}
    purposes = {item["purpose"].strip() for item in items}
    facts = []
    for page in page_items(state):
        for action in page["actions"]:
            if (page["pageId"], action["actionId"], action["stepId"]) in bindings:
                result = action["purpose"].strip()
                if result and result not in purposes:
                    facts.append(f"{page['name']} · {action['name']}：{result}")
    # 功能按页面关联，不能把同页其他接口的验收项当作本接口首次选源的要求。
    if revision:
        for feature in (state.get("requirement_spec") or {}).get("features", []):
            if feature.get("_change_status") == "deleted" or not any(
                link.get("pageId") in pages and link.get("_change_status") != "deleted"
                for link in feature.get("links", [])
            ):
                continue
            details = [feature.get("description", ""), *(a["text"] for a in feature.get("acceptance", [])
                                                        if a.get("_change_status") != "deleted")]
            unique = dict.fromkeys(text.strip() for text in details if text and text.strip() not in purposes)
            if unique:
                facts.append(feature["name"] + "：" + "；".join(unique))
    return "## 补充业务约束\n" + "\n".join(dict.fromkeys(facts)) if facts else ""


def requirement_context(state: dict, items: list[dict]) -> str:
    """按调用页面筛选需求和展示项，组合动作精确匹配到当前接口绑定的业务步骤。"""
    bindings = {item["pageId"]: {(b["actionId"], b.get("stepId")) for b in item.get("bindings", [])}
                for item in items}
    sections = []
    features = []
    for feature in (state.get("requirement_spec") or {}).get("features", []):
        if feature.get("_change_status") == "deleted":
            continue
        if not any(link.get("pageId") in bindings and link.get("_change_status") != "deleted"
                   for link in feature.get("links", [])):
            continue
        features.append({"功能": feature["name"], "说明": feature.get("description", ""),
                         "验收要求": [a["text"] for a in feature.get("acceptance", [])
                                      if a.get("_change_status") != "deleted"]})
    if features:
        sections.append(table("相关业务需求", features))
    plans = {p["pageId"]: p for p in (state.get("product_plan") or {}).get("pages", [])}
    for page in page_items(state):
        pid = page["pageId"]
        if pid not in bindings or pid not in plans:
            continue
        plan = plans[pid]
        sections.append("## 关联页面 " + page["name"])
        if goal := plan.get("goal") or plan.get("description"):
            sections.append("页面目标：" + goal)
        if plan.get("acceptance_criteria"):
            sections.append("页面验收条件：\n" + "\n".join(plan["acceptance_criteria"]))
        display = [" · ".join(dict.fromkeys(filter(None, (row.get("label"), row.get("description")))))
                   for row in plan.get("information_items", []) if row.get("_change_status") != "deleted"]
        if any(display):
            sections.append("展示内容：\n" + "\n".join("- " + value for value in display if value))
        actions = [{"动作": a["name"], "预期结果": a["purpose"]} for a in page["actions"]
                   if (a["actionId"], a["stepId"]) in bindings[pid]]
        if actions:
            sections.append(table("当前接口绑定动作", actions))
    return "\n\n".join(sections)


def related_fields(data: dict, items: list[dict]) -> str:
    """同页其他接口仅提供字段摘要作为命名参考，限制上下文大小并排除当前接口。"""
    pages = {item["pageId"] for item in items}
    names = dict.fromkeys(row["name"] for row in data["items"]
                          if row["pageId"] in pages and row["name"] != items[0]["name"])
    fields = []
    for name in names:
        record = data.get("contracts", {}).get(name)
        if not record:
            continue
        group = record["group"]
        parameters = [(p["in"], p["name"], p["schema"]) for p in group["endpoints"][0].get("parameters", [])]
        properties = [(owner, key, prop) for owner, schema in group["schemas"].items()
                      for key, prop in schema.get("properties", {}).items()]
        for owner, key, prop in parameters + properties:
            fields.append({"接口": name, "对象": owner, "字段": key, "类型": schema_row(prop, None)["类型"],
                           "说明": (prop.get("description") or "")[:100]})
            if len(fields) >= 60:
                return table("同页接口字段参考", fields)
    return table("同页接口字段参考", fields) if fields else ""

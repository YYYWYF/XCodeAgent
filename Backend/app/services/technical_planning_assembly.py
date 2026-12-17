"""将已确认的清单、契约及新表设计编译为技术规划。"""

from app.services.project_plan import create_technical_plan


def assemble_plan(requirement: dict, inputs: dict, groups: list, resources: list) -> dict:
    """按确认清单装配页面和数据设计，沿用正式规划的结构及权限校验。"""
    endpoints = {ep["name"]: ep for group in groups for ep in group["endpoints"]}
    entities = []
    from app.services.planning_tables import entity_projection, identity

    # 内置新表沿用受管建表执行器，外部变更仅交付 SQL。
    for design in inputs.get("tablePlans", []):
        if not design["builtin"] or design["operation"] != "create":
            continue
        resource = next(r for r in resources if r["kind"] == "table" and identity(r) == identity(design))
        entities.append(entity_projection(design))
        for group in groups:
            if any(ep["name"] in resource["apis"] for ep in group["endpoints"]):
                group["entity_ids"].append(entities[-1]["id"])

    pages = []
    for page in requirement["confirmed_product_plan"]["pages"]:
        if page.get("_change_status") == "deleted":
            continue
        dependencies, actions = [], {}
        for row in inputs["items"]:
            if row["pageId"] != page["pageId"]:
                continue
            endpoint = endpoints[row["name"]]
            if row["initialLoad"] and endpoint["method"] != "GET":
                raise ValueError(f"「{row['name']}」首屏加载仅支持 GET，请修改清单或契约。")
            dependencies.append({
                "endpoint_id": endpoint["id"], "required_for_initial_load": row["initialLoad"],
                "usage": row["purpose"], "trigger": row["trigger"],
            })
            for binding in row["bindings"]:
                aid = binding["actionId"]
                action = actions.setdefault(aid, {"actionId": aid})
                if binding["stepId"]:
                    action.setdefault("stepBindings", []).append({
                        "stepId": binding["stepId"], "endpointId": endpoint["id"],
                    })
                else:
                    action["endpointId"] = endpoint["id"]
        for action in page.get("actions", []):
            if action["actionId"] in actions and "stepBindings" in actions[action["actionId"]]:
                order = {step["stepId"]: i for i, step in enumerate(action["behavior"]["steps"])}
                actions[action["actionId"]]["stepBindings"].sort(key=lambda step: order[step["stepId"]])
        pages.append({"pageId": page["pageId"], "references": {
            "endpoint_dependencies": dependencies, "action_implementations": list(actions.values()),
        }})
    return create_technical_plan(requirement, agent_plan={
        "architecture": {}, "entities": entities, "api_contracts": groups, "pages": pages,
    })

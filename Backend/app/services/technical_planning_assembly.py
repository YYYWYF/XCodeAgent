"""将已确认的清单、契约及新表设计编译为技术规划。"""

from app.services.project_plan import create_technical_plan


def assemble_plan(requirement: dict, inputs: dict, groups: list, resources: list) -> dict:
    """按确认清单装配页面和数据设计，沿用正式规划的结构及权限校验。"""
    endpoints = {ep["name"]: ep for group in groups for ep in group["endpoints"]}
    # 物理表归应用管理，契约只描述接口，不派生业务实体。
    for group in groups:
        group["entity_ids"] = []
    pages = []
    for page in requirement["confirmed_product_plan"]["pages"]:
        if page.get("_change_status") == "deleted":
            continue
        dependencies, actions = [], {}
        for row in inputs["items"]:
            if row["pageId"] != page["pageId"]:
                continue
            endpoint = endpoints[row["name"]]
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
        "architecture": {}, "entities": [], "api_contracts": groups, "pages": pages,
    })

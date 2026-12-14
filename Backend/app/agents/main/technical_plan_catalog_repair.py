"""校验接口目录中已填写的业务动作引用。"""

from pydantic import BaseModel, ConfigDict, Field


from app.agents.main.technical_plan_line_errors import RowIssue


class CatalogBinding(BaseModel):
    """保存单页接口调用事实，独立读取不虚构动作或步骤。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    pageId: str = Field(min_length=1)
    actionId: str | None = Field(min_length=1)
    stepId: str | None
    endpointId: str = Field(min_length=1)
    required_for_initial_load: bool
    trigger: str


def business_slots(product: dict) -> set[tuple[str, str, str | None]]:
    """只提取已确认产品中的业务动作及组合内业务步骤，不推断接口语义。"""

    slots = set()
    for page in product.get("pages", []):
        for action in page.get("actions", []):
            behavior = action.get("behavior", {})
            if behavior.get("type") == "business":
                slots.add((page["pageId"], action["actionId"], None))
            elif behavior.get("type") == "sequence":
                slots.update((page["pageId"], action["actionId"], step["stepId"])
                    for step in behavior.get("steps", []) if step.get("type") == "business")
    return slots


def validate_catalog_coverage(catalog: dict, product: dict) -> None:
    """允许省略业务槽位，拒绝已填写映射的重复、未知引用及错误页面归属。"""

    expected, actual = business_slots(product), set()
    page_ids = {page["pageId"] for page in product.get("pages", [])}
    endpoints = {endpoint["id"]: (endpoint["method"], contract["page_ids"])
        for contract in catalog["contracts"] for endpoint in contract["endpoints"]}
    for binding in catalog["action_bindings"]:
        slot = (binding["pageId"], binding["actionId"], binding["stepId"])
        endpoint = binding["endpointId"]
        identity = {"操作": slot[1] or "", "步骤": slot[2] or "", "接口": endpoint}
        if binding["pageId"] not in page_ids or endpoint not in endpoints:
            raise RowIssue(f"目录业务覆盖 {slot} 引用了未知接口或未声明所属页面。", identity)
        method, owners = endpoints[endpoint]
        if binding["required_for_initial_load"] and method != "GET":
            raise RowIssue(f"首屏只可自动读取数据，请检查接口 {endpoint} 的操作和调用时机。", identity)
        # 跨模块关联查询可以作为额外依赖，但业务动作仍只能选择所属页面的接口。
        if binding["actionId"] is None:
            if binding["stepId"] is not None or method != "GET":
                raise RowIssue(f"独立读取 {endpoint} 的操作和步骤都应留空，写入接口必须绑定业务动作。", identity)
            continue
        if binding["pageId"] not in owners:
            raise RowIssue(f"目录业务覆盖 {slot} 引用了未知接口或未声明所属页面。", identity)
        if slot not in expected or slot in actual:
            raise RowIssue(f"目录业务覆盖包含未知或重复 action/step：{slot}。",
                           {"操作": slot[1], "步骤": slot[2] or ""}, duplicate=slot in actual)
        actual.add(slot)

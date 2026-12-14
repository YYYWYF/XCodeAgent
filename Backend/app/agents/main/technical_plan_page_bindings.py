"""读取单页接口映射表，按产品动作和调用时机编译页面技术引用。"""

from app.agents.main.technical_plan_line_errors import at_row
from app.agents.main.technical_plan_markdown_fields import flag, markdown_blocks, table_rows


BINDING_RULES = (
    "只输出当前页面的一张 Markdown 表，首行直接写表头。页面完全不调用接口时只写「无」。\n"
    "| 操作 | 步骤 | 接口 | 首屏加载 | 其他调用时机 |\n"
    "| --- | --- | --- | --- | --- |\n"
    "按本页目标、信息项和操作选择实际使用的接口。接口列填写 endpoints 中的 id。"
    "操作和步骤逐字使用 business_slots 中的 actionId、stepId，不要求全部填写。"
    "普通操作步骤留空，组合操作每个需要接口的业务步骤一行，按执行顺序写。"
    "纯前端操作和本地步骤省略，导航、界面和外部动作不绑定接口。\n"
    "每个需要接口的业务操作或步骤填写一行，选一个主要接口。该查询也用于首屏时保留操作，"
    "在同一行写首屏加载「是」。仅额外的独立查询可留空操作和步骤，按需复用 related_reads 中的关联查询。\n"
    "首屏加载写是或否。只标记本页打开就要调用的查询，不要把其他页面的数据提前加载。"
    "其他调用时机描述何时调用本行接口。筛选变化或操作成功后需要刷新的查询，在查询那一行注明，"
    "不要写在提交接口上。仅首屏或由本行操作直接触发时可留空。不同动作复用同一接口时分别填写。\n"
)


def parse_page_bindings(text: str, page_id: str) -> dict:
    """只从当前页面的表格读取映射，页面身份由调用方固定。"""
    nodes, lines = markdown_blocks(text)
    if nodes[0].type == "heading":
        nodes = nodes[1:]
    if len(nodes) != 1:
        raise ValueError("当前页面只需一张接口映射表，完全不调用接口时只写「无」。")
    if nodes[0].type == "paragraph" and nodes[0].children[0].content.strip() == "无":
        return {"action_bindings": []}
    rows = table_rows(nodes[0], lines, {"操作", "步骤", "接口", "首屏加载", "其他调用时机"})
    bindings = []
    for row in rows:
        with at_row(row):
            initial = flag(row["首屏加载"], "首屏加载")
            trigger = row["其他调用时机"]
            if not initial and not trigger and not row["操作"]:
                raise ValueError(f"独立读取 {row['接口']} 必须声明首屏加载或其他调用时机。")
            bindings.append({
                "pageId": page_id, "actionId": row["操作"] or None, "stepId": row["步骤"] or None,
                "endpointId": row["接口"], "required_for_initial_load": initial, "trigger": trigger,
            })
    return {"action_bindings": bindings}


def compile_page_bindings(page: dict, bindings: list[dict], endpoints: dict[str, dict]) -> dict:
    """合并同页重复依赖，按已确认的业务步骤顺序组装动作，不让模型重写嵌套结构。"""
    triggers, initial_ids, choices = {}, set(), {}
    action_names = {action["actionId"]: action.get("name") or action["actionId"] for action in page.get("actions", [])}
    for binding in bindings:
        endpoint_id = binding["endpointId"]
        times = triggers.setdefault(endpoint_id, [])
        if binding["required_for_initial_load"]:
            initial_ids.add(endpoint_id)
        # 首屏和动作可能分行引用同一接口，操作行不需要重复首屏行已说明的时机。
        trigger = binding["trigger"]
        if not trigger and not binding["required_for_initial_load"] and binding["actionId"]:
            trigger = f"执行「{action_names[binding['actionId']]}」时"
        if trigger and trigger not in times:
            times.append(trigger)
        if binding["actionId"] is not None:
            choices[binding["actionId"], binding["stepId"]] = endpoint_id

    dependencies = []
    for endpoint_id, times in triggers.items():
        initial = endpoint_id in initial_ids
        if initial:
            times.insert(0, "进入页面时")
        dependencies.append({
            "endpoint_id": endpoint_id, "usage": endpoints[endpoint_id]["name"],
            "trigger": "；".join(times), "required_for_initial_load": initial,
        })

    actions = []
    for action in page.get("actions", []):
        action_id = action["actionId"]
        if (action_id, None) in choices:
            actions.append({"actionId": action_id, "endpointId": choices[action_id, None]})
            continue
        steps = [
            {"stepId": step["stepId"], "endpointId": choices[action_id, step["stepId"]]}
            for step in action.get("behavior", {}).get("steps", [])
            if step.get("type") == "business" and (action_id, step["stepId"]) in choices
        ]
        if steps:
            actions.append({"actionId": action_id, "stepBindings": steps})
    return {"pageId": page["pageId"], "references": {
        "endpoint_dependencies": dependencies, "action_implementations": actions,
    }}

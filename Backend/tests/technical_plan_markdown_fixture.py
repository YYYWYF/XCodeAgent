"""把技术规划受控模型的已知测试数据写成实际要求的 Markdown。"""

from copy import deepcopy
import json

from app.workspace.technical_plan_tables import table


def formal_contracts(contracts):
    """正式产物规范化时给无必填约束的对象补空列表，原始生成片段省略该键。"""
    result = deepcopy(contracts)
    for contract in result:
        for schema in contract["schemas"].values():
            if schema["type"] == "object":
                schema.setdefault("required", [])
    return result


def _type(schema):
    """生成夹具中的标量、具名引用及数组类型。"""
    if "items" in schema:
        return _type(schema["items"]) + "[]"
    return schema["$ref"] if "$ref" in schema else schema["type"]


def fields_text(owner, properties):
    """生成当前测试对象的字段表。"""
    rows = ["| 所属对象 | 字段 | 类型 | 说明 | 格式 |", "| --- | --- | --- | --- | --- |"]
    for key, item in properties.items():
        rows.append(f"| {owner} | {key} | {_type(item)} | {item.get('description', '')} | {item.get('format', '')} |")
    return "\n".join(rows)


def plan_text(plan):
    """按测试目录生成两张冻结表。"""
    rows = ["#### 类型目录", "", "| 类型名 | 类型 | 字段 | 必填字段 | 引用 |", "| --- | --- | --- | --- | --- |"]
    for schema in plan["schemas"]:
        values = [", ".join(schema[key]) or "无" for key in ("fields", "required", "references")]
        rows.append(f"| {schema['name']} | {_type(schema['base'])} | {' | '.join(values)} |")
    rows.extend(["", "#### 接口引用", "", "| 接口 | 请求体 | 响应体 |", "| --- | --- | --- |"])
    for ref in plan["endpoint_refs"]:
        rows.append(f"| {ref['endpointId']} | {ref['request_schema_ref'] or '无'} | {ref['response_schema_ref'] or '无'} |")
    return "\n".join(rows)


def endpoints_text(endpoints, schemas=None):
    """普通契约附带共享类型表，分批接口只写路由、参数并沿用冻结引用。"""
    blocks, seen = [], set()
    for endpoint in endpoints:
        blocks.extend([f"### 接口 `{endpoint['id']}` {endpoint['name']}", f"{endpoint['method']} {endpoint['path']}"])
        if endpoint["parameters"]:
            blocks.extend(["#### 请求参数", "| 参数 | 位置 | 类型 | 必填 |\n| --- | --- | --- | --- |\n" +
                "\n".join(f"| {item['name']} | {item['in']} | {_type(item['schema'])} | {'是' if item['required'] else '否'} |"
                    for item in endpoint["parameters"])])
        if schemas is not None:
            name = endpoint["response_schema_ref"]
            blocks.append(f"#### 响应体 `{name}`")
            if name not in seen and name in schemas:
                blocks.append(fields_text(name, schemas[name]["properties"]))
                seen.add(name)
    return "\n\n".join(blocks)


def _endpoint_directory(title, endpoints):
    """常规目录和联合修正共用精简的接口定义。"""
    return table(title, [{"接口": e["id"], "名称": e["name"], "方法": e["method"],
                          "路径": e["path"], "说明": e["summary"]} for e in endpoints])


def model_text(value):
    """按各生成阶段实际需要的 Markdown 表格构造模型响应。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "action_bindings" in value:
        if not value["action_bindings"]:
            return "无"
        rows = ["| 操作 | 步骤 | 接口 | 首屏加载 | 其他调用时机 |", "| --- | --- | --- | --- | --- |"]
        for item in value["action_bindings"]:
            cells = [item["actionId"] or "", item["stepId"] or "", item["endpointId"],
                "是" if item["required_for_initial_load"] else "否", item["trigger"]]
            rows.append("| " + " | ".join(cells) + " |")
        return "\n".join(rows)
    if isinstance(value, dict) and "api_contracts" in value:
        contract, = value["api_contracts"]
        return endpoints_text(contract["endpoints"], contract["schemas"])
    if "contracts" in value:
        sections = []
        if "entities" in value:
            sections.append(table("实体", [{"标识": e["id"], "名称": e["name"], "说明": e["description"],
                                            "从属实体": e.get("owned_entity_ids", [])} for e in value["entities"]]))
        sections.append(table("接口分组", [{"标识": g["id"], "名称": g["name"], "路径前缀": g["base_path"],
                                         "关联实体": g["entity_ids"], "关联页面": g["page_ids"]} for g in value["contracts"]]))
        sections.extend(_endpoint_directory("接口目录 " + g["id"], g["endpoints"])
                        for g in value["contracts"] if "endpoints" in g)
        return "\n\n".join(sections)
    if "fields" in value:
        return table("实体字段", [{"字段": f["name"], "名称": f["label"], "类型": f["type"],
                                 "必填": "是" if f["required"] else "否", "枚举值": f.get("enum_values", []),
                                 "说明": f["description"]} for f in value["fields"]])
    if "endpoints" in value:
        return _endpoint_directory("接口目录", value["endpoints"])
    # 非法响应夹具原样交给 Markdown 解析器，验证拒绝和重试。
    return json.dumps(value, ensure_ascii=False)

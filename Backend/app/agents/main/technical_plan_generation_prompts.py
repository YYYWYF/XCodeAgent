"""按单个接口契约和单个页面裁剪技术规划生成上下文，共享阶段规则供目录复用。"""

import json
from typing import Any

from app.agents.main.technical_plan_feedback import technical_plan_feedback_prompt


ENTITY_DESCRIPTION_RULE = "实体 description 用一句简洁的话说明实体是什么、用于什么，避免列举或复述字段。\n"

RECORD_IDENTITY_RULE = (
    "1）先为当前实体选择合适的单字段业务标识。已有业务标识时直接沿用。需求未明确指定时，"
    "可以根据字段的业务用途选定一个稳定、每条记录都有值且适合在当前实体内保持唯一的字段，设为必填，并在 label 末尾加「（唯一标识）」。\n"
    "2）没有合适的单字段业务标识时，补充一个整数记录标识id。"
    "字段使用 name=id、label=记录ID（唯一标识）、type=number、required=true，description 写明它是整数记录标识。\n"
)

COMMON_RULES = (
    "所有用户可见名称、说明和 trigger 使用简体中文；ID、字段名、路径和类型保留技术标识。"
    "只实现已确认 ProductPlan 的业务事实，不新增业务需求。"
    "business 表达业务结果，由模型根据已确认需求判断是否需要接口；纯前端动作可以没有接口绑定，不为绑定补造接口。"
    "后端固定 Java8 + Springboot，数据库 MySQL8，缓存 Redis。"
    "实体只定义业务语义，不输出 data_source、data_sources、物理来源、字段映射或 SQL。"
    "不输出 authorization_manifest、角色、资源键、策略或权限绑定，平台稍后统一编译。"
    "页面布局、导航、本地交互和产品状态由上游决定，不在技术规划重复设计。\n"
)

MARKDOWN_RULES = "只输出本阶段的 Markdown，省略文档总标题。表格用标准分隔行，每行列数一致，不输出 JSON 或额外解释。\n" + COMMON_RULES

FIELD_RULES = (
    "类型写 string、integer、number、boolean 或本契约的类型名，数组加 []，可多层嵌套。"
    "请求和响应的每层字段都要落实页面需求。类型和约束列优先于「说明」，能用结构化列表达的规则必须填入对应列。\n"
    "需求明确列出允许值时，必须先将全部取值写入「枚举值」列，用逗号分隔。「说明」可省略，只补充业务含义，不能代替「枚举值」。\n"
    "按需增加列：可空、枚举值、最小值、最大值、最小长度、最大长度、最少项、最多项、默认值、格式、说明。"
    "数组至少一项写「最少项」1，日期时间写「格式」date-time。"
    "布尔值用 true/false。没有约束时留空，不补造限制。\n"
    "必填表示必须提交，可空表示允许 null，分别写是或否。可省略但传入不能为 null 时两列都写否，"
    "必须提交但允许 null 时两列都写是。仅在明确允许 null 时写可空是，省略可空列表示否。\n"
    "互斥分支写 oneOf(Courier, Pickup)，任一匹配写 anyOf(string, integer)，不要用竖线分隔。"
    "当请求对象按某个字段互斥选择、各自有必填项时，必须用 oneOf 分成独立对象。"
    "每个分支将区分字段设为必填并填单值枚举，将该分支要求的字段设为必填。\n"
)

LOGIN_RULE = "首行写「分组登录：是」或「分组登录：否」，空一行后"

CONTRACT_RULES = (
    "每个接口从「### 接口 + 目录 ID + 名称」开始，下一段原样写方法和路径。摘要、需要登录、错误码可省略，"
    "分别默认沿用目录摘要、分组登录和无错误码。登录例外另起一行写「需要登录：是」或「需要登录：否」。错误码用逗号分隔，只写标识。"
    "有参数时才写请求参数表，位置为 path、query 或 header，路径占位参数必须声明且必填。\n"
    "以下示例仅展示格式，按实际目录填写。\n\n### 接口 `orders.preview` 预览订单\n\nPOST /orders/{code}/preview\n\n试算订单。\n\n"
    "错误码：NOT_FOUND, INVALID_STATE\n\n"
    "#### 请求参数\n\n| 参数 | 位置 | 类型 | 必填 |\n| --- | --- | --- | --- |\n| code | path | string | 是 |\n\n"
)

API_RECORD_IDENTITY_RULE = (
    "操作单条实体记录时，使用该实体已声明的唯一标识，也就是 label 标注「（唯一标识）」的字段；"
    "只有业务明确使用外部标识时才使用对应的外部字段。路径参数、请求和响应中传递同一标识时，"
    "沿用其实际字段名（按 API 的 lowerCamelCase 转换）和一致的 JSON 类型，文本用 string，整数用 integer。"
    "例如唯一标识是文本 code，路径占位符用 {code}，需要返回记录标识时返回 code，并引用实际的实体 code 字段。"
    "实体未声明 id 时，不得用 id 代称已有的唯一标识，不得在路径、参数或 Schema 中补造该实体的 id。\n"
)

COMMON_SCHEMA_RULES = (
    "接口表只描述实际接收或返回的数据及约束。字段名统一使用 lowerCamelCase。\n"
    "明确的数值上下限写在最小值、最大值列，每格只填数字。没有范围限制时可省略这两列。"
    "业务明确为正整数时用 integer 并写最小值 1，非负时写最小值 0，未明确的范围不补造。\n"
    "必填只约束请求参数和请求体。"
    "同一对象用于请求和响应时，只在请求体定义一次，以请求的必填约束为准。\n"
)

API_SCHEMA_RULES = COMMON_SCHEMA_RULES + "响应字段表省略必填列，包括嵌套对象和数组元素。\n"

LIST_QUERY_RULE = (
    "【列表查询】\n"
    "用户没有明确要求不分页时，列表查询默认分页。\n"
    "  - 分页查询参数为 current 和 pageSize，默认值分别为 1 和 20。\n"
    "  - 分页响应采用通用泛型 PageResult<T>。响应 Schema 名称和 response_schema_ref 均使用 PageResult，list.items.$ref 指向 T\n"
    "  - PageResult 只包含 total、current、pageSize 和 list 四个同级字段。total、current 和 pageSize 为 integer，list 为数组。\n"
    "  - 列表项类型 T 由 list.items 指定，需要包含页面展示、后续操作或用户明确要求的字段，保留操作所需的记录标识。"
    "    先查找本 Contract 中已有的响应 Schema，满足条件时直接复用。如果没有符合条件的，新建以 ListItem 结尾的 Schema。\n"
    "明确不分页时，按已确认的要求定义响应。\n"
)

WRITE_RESPONSE_RULE = (
    "【新增、更新与删除响应】\n"
    "新增、更新和删除未明确要求返回业务数据时，默认使用同一 Contract 内共享的 OperationResult 响应 Schema。"
    "它只包含 success 一个字段，类型为 boolean。\n"
    "业务错误沿用接口的错误码和错误响应。明确要求返回记录标识或其他业务数据时，按业务要求定义所需字段。\n"
)


def _json(value: Any) -> str:
    """将当前阶段允许读取的业务上下文序列化为紧凑中文 JSON。"""

    return json.dumps(value, ensure_ascii=False)


def markdown_opening(endpoint: dict | None = None, *, group_login: bool = False) -> str:
    """根据本次任务给出确切的起始内容，避免模型从格式例子猜测整篇文档的结构。"""
    start = LOGIN_RULE if group_login else "从第一行直接"
    if endpoint is None:
        return f"\n{start}写「#### 类型目录」，紧跟类型表，再写「#### 接口引用」和接口表。不要添加总标题或导语。\n"
    header = f"### 接口 `{endpoint['id']}` {endpoint['name']}"
    route = f"{endpoint['method']} {endpoint['path']}"
    return f"\n{start}写「{header}」，空一行写「{route}」。不要添加总标题或导语。\n"


def contract_prompt(requirement: dict, catalog: dict, spec: dict) -> str:
    """只提供目标 Contract 关联实体和页面，生成自包含的接口及 Schema。"""

    pages = [
        {key: page[key] for key in ("pageId", "goal", "information_items", "actions") if key in page}
        for page in requirement["confirmed_product_plan"].get("pages", [])
        if page["pageId"] in spec["page_ids"]
    ]
    entities = [entity for entity in catalog["entities"] if entity["id"] in spec["entity_ids"]]
    auth = (requirement.get("application_config") or {}).get("auth", {})
    integrations = scoped_runiu_integrations(requirement, pages)
    return (
        "生成阶段：contract（单个 API Contract）。\n" + MARKDOWN_RULES + API_SCHEMA_RULES
        + FIELD_RULES + CONTRACT_RULES
        + "#### 请求体 `OrderInput`\n\n| 所属对象 | 字段 | 类型 | 必填 | 最小值 | 最少项 | 枚举值 |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n| OrderInput | quantity | integer | 是 | 1 | | |\n"
        "| OrderInput | codes | string[] | 是 | | 1 | |\n"
        "| OrderInput | delivery | oneOf(Courier, Pickup) | 是 | | | |\n"
        "| Courier | mode | string | 是 | | | COURIER |\n| Courier | recipient | string | 是 | | | |\n"
        "| Pickup | mode | string | 是 | | | PICKUP |\n| Pickup | siteId | string | 是 | | | |\n\n"
        "#### 响应体 `OrderOutput`\n\n| 所属对象 | 字段 | 类型 | 可空 | 枚举值 | 说明 |\n"
        "| --- | --- | --- | --- | --- | --- |\n| OrderOutput | status | string | 否 | READY, CLOSED | 订单状态 |\n"
        "| OrderOutput | items | Item[] | 否 | | |\n| Item | code | string | 否 | | |\n\n"
        "每个接口按需依次写请求参数、请求体、响应体。POST/PUT/PATCH 没有请求体写「#### 请求体 无」。\n"
        "以上仅示范写法。必须完整且仅覆盖固定目录中的所有接口。每个请求体、响应体各一张扁平表，"
        "嵌套对象在同表换所属对象继续写。共享类型仅定义一次，复用时只写标题。数组根写「#### 响应体 `Items` = Item[]」。"
        "非 DELETE 必须定义响应，DELETE 按下文写操作规则生成。读取响应必须覆盖页面 information_items，"
        "提供关联记录名称等只读展示字段，列表项保留操作需要的记录标识。\n"
        + API_RECORD_IDENTITY_RULE
        + LIST_QUERY_RULE
        + WRITE_RESPONSE_RULE
        + (f"{RUNIU_API_RULE}\nexternal_integrations：{_json(integrations)}\n" if integrations else "")
        + f"当前应用登录能力：{_json({'enabled': bool(auth.get('enable'))})}\n"
        f"固定 Contract 目录：{_json(spec)}\n"
        f"只读实体字段：{_json(entities)}\n"
        f"本模块页面需求：{_json(pages)}\n"
        + technical_plan_feedback_prompt(requirement)
        + markdown_opening(spec["endpoints"][0], group_login=bool(auth.get("enable")))
    )

def scoped_runiu_integrations(requirement: dict, pages: list[dict]) -> list[dict]:
    """投影当前批次实际覆盖的已确认孺牛动作，并以应用配置判定是否启用。"""
    if (requirement.get("application_config") or {}).get("runiu", {}).get("enabled") is not True:
        return []
    actions = {(page["pageId"], action["actionId"])
               for page in pages for action in page.get("actions", [])}
    product = requirement["confirmed_product_plan"]
    return [item for item in product.get("external_integrations", [])
            if item.get("system") == "runiu" and item.get("required") is True
            and (item["pageId"], item["actionId"]) in actions]

RUNIU_API_RULE = (
    "external_integrations 记录已确认的孺牛动作。为这些动作绑定或定义应用自身的业务 API，"
    "保留已确认的输入值及类型和明确要求的返回数据。孺牛模板已负责工单持久化，runiu_task 是模板自带的表。"
    "发起孺牛及展示返回结果本身不创建业务实体、建表或新增 CRUD；接口分组的关联实体留空。"
    "只有需求明确要求应用独立保存和管理其他业务数据时，才为这些数据设计实体。"
    "沿用后续字段映射，不自行推断关联 Key、孺牛字段名或直连配置。\n"
)

"""整份技术规划的共享文档规则和首版生成指令。"""

import json

from app.agents.main.technical_plan_first_draft import (
    SERVICE_EXAMPLE, explicitly_local, local_body, mentions_text_length, page_rules, reference_example,
)
from app.agents.main.technical_plan_generation_prompts import (
    COMMON_RULES, FIELD_RULES, RUNIU_API_RULE, WRITE_RESPONSE_RULE, scoped_runiu_integrations,
)
from app.services.template_reconcile.desired import is_frontend_only_application


_TITLES = """【技术规划正文规则】
每个完整的二级标题在全文只能出现一次。{layout}表头下一行是分隔行，每行列数相同。空清单按下列规则处理。
业务清单的固定标题为「## 实体」「## 接口分组」。下列明细标题由 ##、固定前缀和实际标识用空格连接，区分大小写。
「实体字段」取「实体」表的标识。「接口」「请求参数」「数据类型」都取「接口分组」表同一行的标识。「页面依赖」「页面操作」取产品页面的 pageId。
"""

_TITLE_EXAMPLES = """例如实体标识为 Order 时只有一个「## 实体字段 Order」，所有字段都在这一节。多个接口或页面使用同一实体也不重复定义。
分组标识为 orders 时，标题为「## 接口 orders」「## 请求参数 orders」「## 数据类型 orders」，同组所有接口共用这组表，接口标识可为 orders.create。
"""

_EMPTY = """不要照抄示例值或把实体ID、分组ID、页面ID、中文名称、完整接口标识当作标题后缀。新标识以英文字母开头。

【空值与省略】
实体、接口分组和每个页面的页面依赖都必须保留标题。没有条目时标题下一行单独写无，不写表头、分隔行或占位行。
无实体时省略全部实体字段节，仍可有接口。无分组时省略全部接口、请求参数和数据类型节。
有分组就必须有对应的接口节。没有请求参数或类型定义时分别省略对应整节。没有操作调用接口时省略本页的页面操作整节。
表中可选单元格没有值就留空。无和 — 都不能作为标识。单元格内的多个标识用逗号分隔。
"""

_SECTIONS = _TITLES.format(layout="每节只放一张表，") + _TITLE_EXAMPLES + _EMPTY + """
【实体与实体字段】
只为实际持久化的数据建实体，纯前端固定数据、本地操作不建表，不补造 CRUD。表单入参和提交结果用请求和响应类型表示。
实体表
| 标识 | 名称 | 说明 |
| --- | --- | --- |
每个实体用一句中文描述用途。每个实体对应一张实体字段表。

实体字段表
| 字段 | 名称 | 类型 | 必填 | 枚举值 | 说明 |
| --- | --- | --- | --- | --- | --- |
字段用小写 snake_case。名称、说明均须填写中文。必填写是或否。
实体类型仅 text、long_text、number、decimal、date、datetime、enum、boolean，枚举才填枚举值。
实体整数用 number 并在说明中标注整数。主体与从属明细都需要独立唯一标识，明确关联字段。
优先沿用稳定、必填且唯一的单字段业务标识，名称末尾加「（唯一标识）」。没有合适标识时使用以下字段行。
| id | 记录ID（唯一标识） | number | 是 | | 整数记录标识。 |

【接口分组与接口】
接口分组表
| 标识 | 名称 | 路径前缀 | 关联实体 | 需要登录 |
| --- | --- | --- | --- | --- |
每组按业务主体划分，每个实体至少关联一个组。每个组都有页面调用，关联实体填实体标识，没有关联实体时留空。

接口表
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
接口标识由分组标识、英文句点和操作名组成，全局唯一。路径含分组前缀，方法路径全局唯一。请求体和响应体只填本组类型名，无则留空。
登录按应用能力填是或否。错误码用逗号分隔。说明写中文业务摘要，含数据来源、处理规则、限制和失败结果。

【仅适用于请求参数和数据类型】
请求参数表
| 接口 | 位置 | 参数 | 类型 | 必填 | 可空 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
接口填本组完整接口标识。位置用 path、query 或 header，路径占位符必须声明且必填。

数据类型表
| 所属对象 | 字段 | 类型 | 必填 | 可空 | 说明 |
| --- | --- | --- | --- | --- | --- |
每组仅一张表，所有请求和响应类型按所属对象分行。嵌套对象另取类型名并在本表定义，不跨组引用。
有字段的对象只逐行写字段，不另加 object 声明行。请求与响应共用对象只定义一次，按请求填写必填列。
标量或数组根的字段名写 —，必填写否。根为 oneOf 或 anyOf 时也只写一行 —，必填写否，分支对象分别逐行写字段和各自的必填值。
接口字段名用 lowerCamelCase。操作单条记录时沿用实体唯一标识，路径、参数、请求和响应中名称与类型一致，文本用 string，整数用 integer。
除非明确使用外部标识，否则不得用 id 替代其他唯一标识。
下列约束列仅适用于这两张表。按验收条件增加实际需要的列，表头、分隔行和每行数据同步加列，说明不能替代约束。
字符串长度上限写最大长度，正则写正则表达式。数值上下限只填数字，正整数最小值为 1，非负数为 0。
"""

_API_RULES = """{required}只表示请求是否必须提交。仅用于响应的字段，包含嵌套字段和列表项，即使总会返回也一律填否。

【列表查询】
除非产品明确要求不分页，列表接口默认分页，复用为选项的列表也遵循同一规则。
请求参数表中 current 和 pageSize 的位置为 query，在该表的「默认值」列分别填 1 和 20。请求默认值不能只写在说明里，也不能移到响应字段上。
分页响应体名为 PageResult，{location}该对象只有 total、current、pageSize、list 四个字段，前三个类型为 integer。
list 的类型为列表项类型名加 []，例如 OrderListItem[]。优先复用本组已有类型，否则新建以 ListItem 结尾的类型。
列表项包含展示字段和后续操作所需的记录标识。明确不分页时按产品要求定义响应。
"""

_PAGES = """【页面依赖与页面操作】
页面依赖表
| 接口 | 首屏加载 | 用途 | 调用时机 |
| --- | --- | --- | --- |
按产品页面顺序排列。同页每个接口只有一行，首屏是或否，仅 GET 可首屏。用途与调用时机都写中文。
同一查询的进入页面、交互和成功刷新等调用时机合在同一行。

页面操作表
| 操作 | 步骤 | 接口 |
| --- | --- | --- |
只写实际调用接口的业务操作或业务步骤。纯前端校验、页面跳转、界面交互和外部动作整行省略。即使标为 business，不调用接口也不写行。
操作填原 actionId，接口填本页依赖中的完整 ID，两列都不能为空。普通业务操作写一行，步骤留空。
组合操作只保留调用接口的业务步骤，按执行顺序每步一行，即使只剩一步也必须填原 stepId。
例如，若两个步骤分别是确认后执行删除、重新查询列表，则前者绑定删除接口，后者绑定查询接口。
示例（仅说明写法）：组合操作 save_flow 依次执行本地校验 validate、提交 persist、返回列表 back，只有提交调用 records.create，表中只写这一行：
| save_flow | persist | records.create |
"""


def _frontend_only_plan_markdown_rules() -> str:
    """提供纯前端模式整稿生成与修订使用的 Markdown 表格规则，排除后端栈、建表实体与 Java 命名约束。"""
    return (
        "【纯前端技术规划约束】当前应用为纯前端工程（无本地后端与数据库），所有接口均直接调用用户绑定的外部 API。\n"
        "1. 禁止定义任何数据库实体：「## 实体」标题下一行必须单独写「无」，不得输出任何「## 实体字段」章节；接口分组的「关联实体」列必须留空。\n"
        "2. 严格保留外部 API 的原始方法、路径与参数/字段命名（含下划线和大小写），严禁擅自添加 /api 前缀或改写为 Java lowerCamelCase。\n"
        "3. 按外部 API 实际入参和返回结构建模，禁止套用后端默认的 PageResult、OperationResult 或 current/pageSize 包装。\n"
        "4. 仅展示和修改前端页面依赖与页面操作绑定。\n\n"
        + _TITLES.format(layout="每节只放一张表，")
        + _EMPTY
        + "【接口分组表】\n"
        "| 标识 | 名称 | 路径前缀 | 关联实体 | 需要登录 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "分组标识用简洁小写英文，路径前缀取外部 API 的真实路径前缀，关联实体留空，需要登录填否。\n\n"
        + contract_table_markdown_rules(frontend_only=True)
        + FIELD_RULES
        + _PAGES
    )


def plan_markdown_rules(requirement: dict) -> str:
    """整稿纠错和用户修订沿用完整表格规则，纯前端模式切换到无实体/外部 API 约束。"""
    if is_frontend_only_application(requirement.get("application_config")):
        return _frontend_only_plan_markdown_rules()
    pages = (requirement.get("confirmed_product_plan") or {}).get("pages", [])
    integrations = scoped_runiu_integrations(requirement, pages)
    return (COMMON_RULES + _SECTIONS + FIELD_RULES + _API_RULES.format(required="必填列", location="数据类型表中")
            + WRITE_RESPONSE_RULE
            + (RUNIU_API_RULE if integrations else "") + _PAGES)


def entity_table_markdown_rules() -> str:
    """提供单接口新建表预览使用的实体与实体字段表格式规则。"""
    body = _SECTIONS[_SECTIONS.index("实体表"):_SECTIONS.index("【接口分组与接口】")]
    return "标题为「## 实体」和「## 实体字段 <实体标识>」，区分大小写。\n" + body


def contract_table_markdown_rules(*, frontend_only: bool = False) -> str:
    """提供单接口契约预览使用的接口、请求参数和数据类型表格式规则。"""
    if frontend_only:
        # 纯前端模式直接对接用户配置的外部 API，不能注入 Java lowerCamelCase、实体标识或 /api 路径约定。
        return (
            "明细标题由 ##、固定前缀和分组标识用空格连接，区分大小写："
            "「## 接口 <分组标识>」「## 请求参数 <分组标识>」「## 数据类型 <分组标识>」。"
            "没有请求参数或类型定义时分别省略对应整节。\n"
            "接口表\n"
            "| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "接口标识由分组标识、英文句点和操作标识组成，全局唯一，优先使用简洁小写路径语义，禁止生成 Java 动词驼峰名。"
            "方法与路径必须与所选外部 API 的 method、path 完全一致，严禁擅自添加 /api 前缀或改写路径。"
            "请求体和响应体只填本组类型名或数组表达式 Item[]，无则留空。登录按应用能力填是或否。"
            "错误码用逗号分隔。说明写中文业务摘要。\n\n"
            "【仅适用于请求参数和数据类型】\n"
            "请求参数表\n"
            "| 接口 | 位置 | 参数 | 类型 | 必填 | 可空 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "接口填本组完整接口标识。位置用 path、query 或 header，路径占位符必须声明且必填。\n\n"
            "数据类型表\n"
            "| 所属对象 | 字段 | 类型 | 必填 | 可空 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "每组仅一张表，所有请求和响应类型按所属对象分行。嵌套对象另取类型名并在本表定义，不跨组引用。"
            "有字段的对象只逐行写字段，不另加 object 声明行。请求与响应共用对象只定义一次，按请求填写必填列。"
            "标量根的字段名写 —，必填写否。根为 oneOf 或 anyOf 时也只写一行 —，必填写否，分支对象分别逐行写字段和各自的必填值。\n"
            "参数名与字段名必须严格保留外部 API 的原始命名、大小写和下划线，严禁转换为 Java lowerCamelCase。\n"
            "仅在外部 API 明确存在约束时追加约束列，表头、分隔行和每行数据同步加列，禁止臆造或套用后端默认包装字段。\n"
        )
    body = _SECTIONS[_SECTIONS.index("接口表"):]
    return (
        "明细标题由 ##、固定前缀和分组标识用空格连接，区分大小写："
        "「## 接口 <分组标识>」「## 请求参数 <分组标识>」「## 数据类型 <分组标识>」。"
        "没有请求参数或类型定义时分别省略对应整节。\n"
        + body
    )


_FIRST_PASS = """【生成顺序】核对验收条件和数据来源 → 持久化实体 → 接口 → 参数和类型 → 各页依赖 → 操作绑定。只输出最终正文。
只为实际持久化数据建实体，每个实体至少关联一个接口分组。实体字段表只写字段、名称、类型、必填、枚举值、说明。字段用 snake_case，名称和说明用中文，必填用是或否。
实体类型限 text、long_text、number、decimal、date、datetime、enum、boolean，仅枚举填枚举值。整数用 number 并注明整数。
主体和明细各有唯一标识并明确关联。优先用已有稳定唯一业务字段，必填，名称末尾加「（唯一标识）」。没有才用整数 id。
按业务主体分组，没有关联实体时留空。接口标识为分组标识加英文句点和操作名，路径含分组前缀，标识、方法路径组合全局唯一。
登录按应用能力填是或否。错误码用逗号分隔。接口说明含来源、处理、限制和失败结果。每组都要有页面调用。
【请求与响应写在哪里】
请求体、响应体填本组类型名，无则留空。只有响应体列可用以下两种简写：
列表默认填「分页(列表项类型名)」，在数据类型节只定义列表项及其嵌套类型，保留展示字段和操作需要的标识。不同结构用不同列表项类型。
程序生成 PageResult 和 query 参数 current、pageSize（默认 1、20），不要重复写。其他筛选条件照常写入请求参数表。明确不分页或有自定义结构时填实际响应类型名并完整定义。
新增、更新、删除只需返回成功与否时填「标准回执」，程序生成 OperationResult。需要返回编号、金额等业务数据时填实际类型名并定义字段。
请求参数表只收 path、query、header，位置不能为空。路径占位符逐个声明为必填。接口列用完整接口标识。
请求体字段只写入数据类型列表，绝不重复写入请求参数表，不填 body 也不用空位置代替。整组只有请求体时省略请求参数整节。
请求参数表从「接口 | 位置 | 参数 | 类型 | 必填」开始。每个限制单独用属性名作表头，「最小值」列只填需求规定的数字。不能添加名为「约束」的列或在表格中写「属性=值」。
【数据类型】本组所有类型共用一节 Markdown 列表。每个类型只写一次「- 所属对象=类型名」，下面并列写多个「  - 字段=字段名」。
每个字段下缩进四格逐行写「- 类型=类型表达式」及有值的属性。同一属性只写一次，不加 object 声明。嵌套对象独立命名。
请求字段必须写「- 必填=是」或「- 必填=否」，请求与响应共用的类型按请求填写。仅用于响应的字段（含列表项、嵌套对象）省略必填，程序补否。
标量、数组、oneOf 或 anyOf 根类型只写一项，字段=—，请求根必填=否。分支对象与根类型分别命名。
【接口字段】请求参数和数据类型用 lowerCamelCase，单条记录的路径、参数、请求和响应沿用同一唯一标识和类型。
基础类型只有 string、integer、number、boolean。整数用 integer，金额和小数用 number，不能照搬实体的 decimal。引用本组类型写类型名，数组加 []，可多层嵌套。
可选属性为可空、枚举值、最小值、最大值、最小长度、最大长度、最少项、最多项、默认值、格式、正则表达式、说明。
按验收条件填写约束，说明不能代替约束。正整数最小值为 1，非负数为 0。数组至少一项写最少项=1，日期时间写格式=date-time。
布尔值用 true/false。必填与可空独立，只有明确允许 null 时写可空=是，省略表示否。枚举值用逗号分隔，列全允许值。
互斥分支写 oneOf(Courier, Pickup)，任一匹配写 anyOf(string, integer)。请求按字段互斥且必填项不同时，用 oneOf 分成独立对象。
每个分支将区分字段设为必填并填单值枚举，将该分支要求的字段设为必填。
"""


def _first_draft_rules(context: dict) -> str:
    """根据确认事实选择示例；分页示例的选择不替代对各接口实际要求的判断。"""
    pages = context["pages"]
    sequence = any(a.get("behavior", {}).get("type") == "sequence" for p in pages for a in p.get("actions", []))
    facts = json.dumps(context, ensure_ascii=False)
    # 表格的数值界限都是闭区间。仅对含边界条件的需求补充严格不等式的表达方式。
    bounds = ""
    if any(op in facts for op in ("大于", "小于", "高于", "低于", "不含", ">", "<")):
        bounds = (
            "最小值、最大值只填数字，均包含端点。整数严格界限换算为等价的含端点范围。"
            "小数严格大于或小于某值且精度未指定时，该侧界限留空，在字段说明和接口说明中写明严格条件及不满足时拒绝。"
            "不得臆造精度或把严格条件写成含端点的数值约束。\n"
        )
    paged = not any(word in facts for word in ("不分页", "无需分页", "禁止分页"))
    length = mentions_text_length(facts)
    field_hint = ""
    if length:
        field_hint = (
            "只有 string 用最小长度、最大长度。数组只在明确限制条数时填最少项、最多项，分页列表可为空。"
            "长度上限仅按本次验收条件填写，不能照抄示例中的数值。\n"
        )
    summary = (context.get("app") or {}).get("summary") or ""
    service = any(word in summary for word in ("不保存记录", "不落库", "无需保存", "不存储"))
    if service and not sequence and not any(word in facts for word in ("列表", "分页")):
        example = SERVICE_EXAMPLE
        legend = "服务端换算不持久化，只有请求体，无请求参数节"
    else:
        example = reference_example(paged=paged, sequence=sequence, show_length=length)
        mode = "分页" if paged else "明确不分页"
        action = "组合操作 save_flow 中只有 persist 请求保存" if sequence else "普通操作 save 提交后刷新"
        legend = f"{mode}的便签列表，{action}"
    return (
        COMMON_RULES + _TITLES.format(layout="仅数据类型节用列表，其他非空章节各写一张表。")
        + _EMPTY + _FIRST_PASS + bounds
        + field_hint + (RUNIU_API_RULE if context.get("external_integrations") else "")
        + f"【独立格式示例】{legend}。只参考表间引用，不复制示例业务、名称或登录设置。\n"
        + example + "\n【示例结束】\n" + page_rules(pages)
        + "数据类型列表结束后继续写每页的页面依赖表和必要的页面操作表。逐页核对，操作引用的每个接口都在同页依赖中。禁止空数据行，没内容的可选章节连标题一起省略。\n"
    )


def _context(requirement: dict) -> dict:
    """从同版需求提取功能原文和验收，省略重复页面、原始配置与工作区路径。"""
    product = requirement["confirmed_product_plan"]
    config = requirement.get("application_config") or {}
    integrations = scoped_runiu_integrations(requirement, product["pages"])
    context = {
        "app": product.get("app"),
        "roles": requirement.get("user_roles", []),
        "features": [{**{k: feature[k] for k in ("id", "name", "description", "acceptance")},
                      "pageIds": [link["pageId"] for link in feature["links"]]}
                     for feature in requirement.get("features", [])],
        "business_flows": product.get("business_flows", []),
        "pages": [{k: page[k] for k in ("pageId", "name", "goal", "information_items", "actions") if k in page}
                  for page in product["pages"]],
        "authentication_enabled": bool((config.get("auth") or {}).get("enable")),
        "authorization_enabled": bool((config.get("authorization") or {}).get("enabled")),
        "authorizationTargets": product.get("authorizationTargets", {}),
    }
    if integrations:
        context["external_integrations"] = integrations
    return context


def local_draft(requirement: dict) -> str:
    """仅在整应用明确本地且不存在相反事实时直接组装，不由页面操作数量推断。"""
    context = _context(requirement)
    return local_body(context["pages"]) if explicitly_local(context, requirement) else ""


def whole_prompt(requirement: dict) -> str:
    """为需要技术设计的整稿生成模型指令。"""
    context = _context(requirement)
    request = requirement.get("planning_adjustment_request")
    feedback = requirement.get("technical_plan_validation_feedback")
    task = (
        "生成阶段：whole_plan（完整技术规划）。\n"
        "根据已确认的功能、验收条件、跨页流程和页面操作设计完整应用，生成整份技术规划 Markdown 正文。\n"
        + str(requirement.get("legacy_technical_context") or "")
        + (f"用户原始要求：{request}\n" if request else "")
        + (f"本轮校验反馈仅补充待修问题，不覆盖用户原始要求：{feedback}\n" if feedback else "")
        + "已确认产品事实与能力：\n" + json.dumps(context, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    rules = (
        _frontend_only_plan_markdown_rules()
        if is_frontend_only_application(requirement.get("application_config"))
        else _first_draft_rules(context)
    )
    return (
        task + rules
        + "只输出 Markdown 正文，首行直接写 ## 实体。按实体、接口分组、页面的顺序编排，每个标题和对应内容只写一次。"
          "省略文档总标题和平台架构，不输出示例、额外解释、JSON 或代码围栏。"
    )

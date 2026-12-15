"""首版技术规划的整份 Markdown 输入，只传产品事实和公开能力。"""

import json

from app.agents.main.technical_plan_feedback import technical_plan_feedback_prompt
from app.agents.main.technical_plan_generation_prompts import (
    API_RECORD_IDENTITY_RULE, COMMON_SCHEMA_RULES, FIELD_RULES, LIST_QUERY_RULE, MARKDOWN_RULES,
    RECORD_IDENTITY_RULE, RUNIU_API_RULE, WRITE_RESPONSE_RULE, scoped_runiu_integrations,
)


WHOLE_OUTPUT = "首行直接写 ## 实体。不要输出示例、额外章节或代码围栏。"
FORMAT = """一次规划完整应用。先统筹后端实体、接口及调用关系，再按以下格式直接写出所有章节。
二级标题严格使用下方名称，标识用英文字母开头的技术 ID，清单用逗号分隔，空值留空。
结合功能说明、验收条件、页面操作和跨页流程，不得遗漏仅见于验收的限制。每条业务规则在对应实体、接口说明或字段约束中落实。
只为实际持久化的数据建实体，纯前端固定数据、本地操作不建表，不补造 CRUD。没有实体或分组时相应章节只写无。
表单入参和提交结果只定义请求和响应类型。由孺牛模板维护的工单不设计应用实体，只有已确认需求明确要求应用独立持久化的业务数据才建表。

## 实体
| 标识 | 名称 | 说明 |
| --- | --- | --- |
每个实体用一句中文描述用途。每个实体一张字段表，标题后填对应标识。

## 实体字段 实体ID
| 字段 | 名称 | 类型 | 必填 | 枚举值 | 说明 |
| --- | --- | --- | --- | --- | --- |
字段用小写 snake_case。名称、说明均须填写中文。必填写是或否。
实体类型仅 text、long_text、number、decimal、date、datetime、enum、boolean，枚举才填枚举值。
实体整数用 number 并在说明中标注整数。主体与从属明细都需要独立唯一标识，并明确关联字段。

## 接口分组
| 标识 | 名称 | 路径前缀 | 关联实体 | 需要登录 |
| --- | --- | --- | --- | --- |
每组按业务主体划分，每个实体至少关联一个组。每个组都有页面调用，关联实体用逗号分隔。以下三张表按组生成。

## 接口 分组ID
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
接口 ID 全局唯一，用分组ID.操作名。路径含分组前缀，方法路径全局唯一。请求体和响应体只填类型名，无则留空。
登录按应用能力填是或否。错误码用逗号分隔。说明写中文业务摘要，含数据来源、处理规则、限制和失败结果。

## 请求参数 分组ID
| 接口 | 位置 | 参数 | 类型 | 必填 | 可空 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
没有参数时省略整节。位置用 path、query 或 header，路径占位符必须声明且必填。

## 数据类型 分组ID
| 所属对象 | 字段 | 类型 | 必填 | 可空 | 说明 |
| --- | --- | --- | --- | --- | --- |
每组仅一张表，所有请求和响应类型按所属对象分行。嵌套对象另取类型名并在本表定义，不跨组引用。
标量或数组根的字段名写 —，必填写否。响应字段必填写否。请求参数表和数据类型表均可追加约束列，包括正则表达式。
所有接口、参数与类型表中的标识严格相符。没有类型定义时省略整节。

## 页面依赖 页面ID
| 接口 | 首屏加载 | 用途 | 调用时机 |
| --- | --- | --- | --- |
按产品页面顺序，每个产品页面必须有一节，无调用写无。同页每个接口只有一行，首屏是或否，仅 GET 可首屏。用途与调用时机都写中文。
同一查询的进入页面、交互和成功刷新等调用时机合在同一行。

## 页面操作 页面ID
| 操作 | 步骤 | 接口 |
| --- | --- | --- |
只写调用接口的业务操作。操作填 actionId，组合操作按顺序每个业务步骤一行填 stepId，普通操作步骤留空。
接口填页面依赖里出现的完整 ID。无操作绑定时省略本节。以多个页面重复最后两节。
"""


def whole_prompt(requirement: dict) -> str:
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
    return ("生成阶段：whole_plan（完整技术规划）。\n" + MARKDOWN_RULES + FORMAT
            + RECORD_IDENTITY_RULE + API_RECORD_IDENTITY_RULE + COMMON_SCHEMA_RULES + FIELD_RULES
            + (RUNIU_API_RULE if integrations else "")
            + LIST_QUERY_RULE + WRITE_RESPONSE_RULE + technical_plan_feedback_prompt(requirement)
            + "已确认产品事实与能力：\n" + json.dumps(context, ensure_ascii=False, separators=(",", ":"))
            + "\n输出前逐项检查每个列表。除非产品明确写了不分页，否则每个列表接口必须有 current、pageSize 两个查询参数，"
              "响应体名必须为 PageResult，禁止自定义 ListResult 或用 items 替代 list。"
              "被其他页面复用作选项的列表也必须遵循相同分页约定，不能据此改为全量返回。"
            + WHOLE_OUTPUT)

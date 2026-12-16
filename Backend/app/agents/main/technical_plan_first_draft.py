"""首稿专用的示范和当前页面可绑定的操作。只组织提示词，不替模型决定接口。"""

import json
import re

from app.agents.main.technical_plan_catalog_repair import business_slots


def explicitly_local(context: dict, requirement: dict) -> bool:
    """只在项目整体明确无需后端且没有相反信息时，省略后端示范与表格规则。"""
    if (context["authentication_enabled"] or context["authorization_enabled"] or context.get("external_integrations")
            or requirement.get("legacy_technical_context")
            or requirement.get("technical_plan_validation_feedback")):
        return False
    summary = (context.get("app") or {}).get("summary") or ""
    local = re.compile(
        r"(?:^|[，。；、\s])(?:全程|整个应用|本应用)?"
        r"(?:纯前端(?:应用|运行)?|(?:无需|不需要)(?:后端(?:接口)?|接口)(?:和|及|或|、)(?:数据库|持久化))"
        r"(?=[。；，\s]|$)"
    )
    if not local.search(summary):
        return False
    # 仅用整体声明缩短提示。局部否定、单页本地操作、无业务按钮都不足以判定纯前端。
    # 进入生成节点的通用请求也会写入 planning_adjustment_request，和产品事实一起查找冲突。
    request = requirement.get("planning_adjustment_request") or ""
    facts = local.sub("", json.dumps([context, request], ensure_ascii=False).replace('"', " "))
    return not re.search(
        r"服务器|服务端|后端|后台|远程|云端|联网|在线|接口|数据库|持久化|保存|同步|登录|上传|下载|请求|"
        r"https?://|\b(?:api|backend|server|database)\b", facts, re.I,
    )


def local_rules(pages: list[dict]) -> str:
    """按已确认页面直接示范空清单，无需模型猜测要保留的标题。"""
    titles = ["实体", "接口分组", *("页面依赖 " + page["pageId"] for page in pages)]
    return (
        "【本地功能】核对各页读写来源。本地内存操作不创建实体或接口。"
        "本次只有实体、接口分组、各页的页面依赖这三类二级标题。没有调用时省略全部页面操作节。"
        "禁止另写页面、页面目标、页面数据等章节，不加表格或小标题。\n"
        "以下是本应用完整的 Markdown 正文，首行直接写 ## 实体。原样输出以下各行，最后一个无之后立即停止。\n"
        + "\n\n".join(f"## {title}\n无" for title in titles) + "\n"
    )


def page_rules(pages: list[dict]) -> str:
    """用校验器认可的操作和步骤标识限定候选范围，实际调用与否由模型按产品事实判断。"""
    slots = business_slots({"pages": pages})
    rules = (
        "【页面依赖与页面操作】按产品页面顺序逐页核对。\n"
        "先列本页全部调用，包括查询、提交、修改、删除。每个接口一行，合并所有调用时机。首屏加载填是或否，仅 GET 可填是。\n"
        "再从同页依赖中选接口填页面操作。只有实际调用接口的业务操作或步骤才写行。"
        "本地校验、跳转、外部动作不占行。即使标为 business，不调用接口也不写行。\n"
        "普通操作每个 actionId 最多一行，步骤留空。保存后刷新只在查询依赖的调用时机注明，不能再给保存操作绑一次查询。\n"
    )
    if any(step is not None for _, _, step in slots):
        rules += (
            "组合操作按原顺序写调用接口的业务步骤，每步一行，即使只剩一步也必须填原 stepId。"
            "若重新查询是独立的业务步骤，该步骤单独绑定查询接口。\n"
        )
    # 清单只给出合法身份，不提供空白表格，避免把没有调用的业务动作也输出为占位行。
    allowed = {}
    for page in pages:
        pid = page["pageId"]
        allowed[pid] = []
        for action in page.get("actions", []):
            aid = action["actionId"]
            if (pid, aid, None) in slots:
                allowed[pid].append([aid])
            for step in action.get("behavior", {}).get("steps", []):
                sid = step["stepId"]
                if (pid, aid, sid) in slots:
                    allowed[pid].append([aid, sid])
    return (rules + "下面仅列允许绑定的 [操作] 或 [操作,步骤]。每项最多用一次，步骤按产品顺序。"
            "空数组表示省略该页操作整节，仍需判断首屏等依赖。\n"
            + json.dumps(allowed, ensure_ascii=False, separators=(",", ":")) + "\n")


def mentions_text_length(facts: str) -> bool:
    """识别需要演示字符串长度列的输入，示例不会为实际业务字段设定上限。"""
    return bool(re.search(r"字符数|字数|长度|[0-9一二三四五六七八九十百千]\s*个?\s*字|(?:max|min)Length", facts, re.I))


def _example_fields(paged: bool, show_length: bool) -> str:
    """让示范的列宽只取决于实际展示的约束，数组与字符串共表时保留空单元格。"""
    rows = [
        ("所属对象", "字段", "类型", "必填", "最大长度"),
        ("---", "---", "---", "---", "---"),
        ("NoteInput", "content", "string", "是", "80"),
        ("OperationResult", "success", "boolean", "否", ""),
    ]
    if paged:
        rows.extend(("PageResult", name, "integer", "否", "") for name in ("total", "current", "pageSize"))
    rows.append(("PageResult", "list", "NoteItem[]", "否", "") if paged else
                ("NoteList", "—", "NoteItem[]", "否", ""))
    rows.extend([("NoteItem", "id", "integer", "否", ""), ("NoteItem", "content", "string", "否", "80")])
    return "\n".join("| " + " | ".join(row if show_length else row[:-1]) + " |" for row in rows)


def reference_example(*, paged: bool, sequence: bool, show_length: bool = False) -> str:
    """用一份可编译的短稿展示跨表引用，区分普通刷新和有独立步骤的操作。"""
    if paged:
        result = "PageResult"
        params = """## 请求参数 notes
| 接口 | 位置 | 参数 | 类型 | 必填 | 默认值 |
| --- | --- | --- | --- | --- | --- |
| notes.list | query | current | integer | 否 | 1 |
| notes.list | query | pageSize | integer | 否 | 20 |

"""
    else:
        result = "NoteList"
        params = ""
    action = "| save_flow | persist | notes.create |" if sequence else "| save | | notes.create |"
    return f"""## 实体
| 标识 | 名称 | 说明 |
| --- | --- | --- |
| Note | 便签 | 持久保存便签。 |

## 实体字段 Note
| 字段 | 名称 | 类型 | 必填 | 枚举值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| id | 记录ID（唯一标识） | number | 是 | | 整数记录标识。 |
| content | 内容 | text | 是 | | 便签正文。 |

## 接口分组
| 标识 | 名称 | 路径前缀 | 关联实体 | 需要登录 |
| --- | --- | --- | --- | --- |
| notes | 便签 | /notes | Note | 否 |

## 接口 notes
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| notes.list | 查询 | GET | /notes | | {result} | 否 | | 查询已保存便签，失败返回错误。 |
| notes.create | 保存 | POST | /notes | NoteInput | OperationResult | 否 | | 保存正文，缺失时拒绝。 |

{params}## 数据类型 notes
{_example_fields(paged, show_length)}

## 页面依赖 board
| 接口 | 首屏加载 | 用途 | 调用时机 |
| --- | --- | --- | --- |
| notes.list | 是 | 查询便签 | 进入页面及保存后刷新 |
| notes.create | 否 | 新增便签 | 提交时 |

## 页面操作 board
| 操作 | 步骤 | 接口 |
| --- | --- | --- |
{action}"""


SERVICE_EXAMPLE = """## 实体
无

## 接口分组
| 标识 | 名称 | 路径前缀 | 关联实体 | 需要登录 |
| --- | --- | --- | --- | --- |
| measure | 换算 | /measure | | 否 |

## 接口 measure
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| measure.convert | 换算 | POST | /measure | MeasureInput | MeasureOutput | 否 | | 将米换算为厘米，缺少输入时拒绝。 |

## 数据类型 measure
| 所属对象 | 字段 | 类型 | 必填 |
| --- | --- | --- | --- |
| MeasureInput | meters | number | 是 |
| MeasureOutput | centimeters | number | 否 |

## 页面依赖 converter
| 接口 | 首屏加载 | 用途 | 调用时机 |
| --- | --- | --- | --- |
| measure.convert | 否 | 获取换算结果 | 点击换算 |

## 页面操作 converter
| 操作 | 步骤 | 接口 |
| --- | --- | --- |
| convert | | measure.convert |"""

"""分段技术规划的目录表格。常规生成和跨分组修正共用同一套列名与解析规则。"""

from app.agents.main.technical_plan_markdown_fields import names, optional_id, unwrap_markdown
from app.workspace.technical_plan_source import read_entity_fields
from app.workspace.technical_plan_tables import Tables


ENTITY_COLUMNS = "标识 名称 说明 从属实体"
GROUP_COLUMNS = "标识 名称 路径前缀 关联实体 关联页面"
ENDPOINT_COLUMNS = "接口 名称 方法 路径 说明"


def table_format(title: str, columns: str) -> str:
    """从解析器使用的列名生成提示词中的表头和分隔行。"""
    headers = columns.split()
    return f"## {title}\n| " + " | ".join(headers) + " |\n|" + " --- |" * len(headers) + "\n"


GROUP_FORMAT = table_format("接口分组", GROUP_COLUMNS)
REGISTRY_FORMAT = table_format("实体", ENTITY_COLUMNS) + "\n" + GROUP_FORMAT
FIELD_FORMAT = table_format("实体字段", "字段 名称 类型 必填 枚举值 说明")
ENDPOINT_FORMAT = table_format("接口目录", ENDPOINT_COLUMNS)
JOINT_ENDPOINT_FORMAT = table_format("接口目录 分组ID", ENDPOINT_COLUMNS)


def _tables(text: str) -> Tables:
    """分段只输出指定的二级标题，补入固定总标题后沿用正式文档的严格表格检查。"""
    body, offset = unwrap_markdown(text)
    return Tables("\n" * offset + body, prefix="# 技术规划\n\n")


def _groups(doc: Tables) -> list[dict]:
    """保留分组的实体与页面归属，交给原有全局目录校验。"""
    return [{"id": row["标识"], "name": row["名称"], "base_path": row["路径前缀"],
             "entity_ids": names(optional_id(row["关联实体"])), "page_ids": names(row["关联页面"])}
            for row in doc.rows("接口分组", GROUP_COLUMNS, required=True)]


def parse_registry(text: str) -> dict:
    """联合读取两张目录表，纯前端应用也须明确写出两个空章节。"""
    doc = _tables(text)
    entities = [{"id": row["标识"], "name": row["名称"], "description": row["说明"],
                 "owned_entity_ids": names(row["从属实体"])}
                for row in doc.rows("实体", ENTITY_COLUMNS, required=True)]
    groups = _groups(doc)
    doc.finish()
    return {"entities": entities, "contracts": groups}


def parse_fields(text: str) -> dict:
    """当前实体由本轮上下文确定，字段语法与整篇生成相同。"""
    doc = _tables(text)
    fields = read_entity_fields(doc, "实体字段")
    doc.finish()
    return {"fields": fields}


def _endpoints(doc: Tables, title: str) -> list[dict]:
    """读取精简接口信息，参数与数据类型由后续契约阶段补充。"""
    return [{"id": row["接口"], "name": row["名称"], "method": row["方法"],
             "path": row["路径"], "summary": row["说明"]}
            for row in doc.rows(title, ENDPOINT_COLUMNS, required=True)]


def parse_endpoints(text: str) -> dict:
    """单次仅允许声明当前分组的接口目录。"""
    doc = _tables(text)
    endpoints = _endpoints(doc, "接口目录")
    doc.finish()
    return {"endpoints": endpoints}


def parse_joint_repair(text: str, with_endpoints: bool) -> dict:
    """只在接口冲突时要求每个保留分组返回对应的完整接口目录。"""
    doc = _tables(text)
    groups = _groups(doc)
    if with_endpoints:
        for group in groups:
            group["endpoints"] = _endpoints(doc, "接口目录 " + group["id"])
    doc.finish()
    return {"contracts": groups}

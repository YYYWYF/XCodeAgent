"""统一已确认业务编排在规划与执行阶段的资源身份。"""

from collections.abc import Mapping


RULE_HEADINGS = {"【业务目标】", "【前置条件】", "【数据获取】", "【处理规则（执行顺序、条件与循环）】",
                 "【特殊情况】", "【异常处理】", "【业务结果】"}


def has_composition_rules(text: str) -> bool:
    """允许自然语言正文，只有模板标题时不能作为编排内容。"""
    return any(line.strip() and line.strip() not in RULE_HEADINGS for line in text.splitlines())


def composition_source_types(design: Mapping) -> tuple[str, ...]:
    """只从显式选择的资源派生物理类型，纯计算编排不产生基础设施职责。"""
    resources = design.get("composition") or {}
    return tuple(kind for key, kind in (("tables", "database"), ("operations", "external_api"))
                 if resources.get(key))


def validate_composition_inputs(design: Mapping) -> None:
    """确保计划选源和执行快照逐项一致，禁止同一连接下的其他表或操作混入。"""
    resources = design["composition"]
    rules = design.get("implementationDescription")
    if not isinstance(rules, str) or not rules.strip():
        raise ValueError("业务编排缺少已确认的编排规则。")
    expected = {("database", ref["sourceId"], ref["table"]) for ref in resources["tables"]}
    expected.update(("external_api", ref["sourceId"], ref["directoryId"], ref["operationId"])
                    for ref in resources["operations"])
    actual = set()
    for snapshot in design.get("sourceSnapshots", ()):
        details = snapshot.get("details") or {}
        identity = (snapshot.get("sourceType"), snapshot.get("sourceId"))
        if identity[0] == "database":
            actual.add((*identity, details.get("table")))
        else:
            actual.add((*identity, details.get("directoryId"), (details.get("operation") or {}).get("id")))
    if expected != actual or len(actual) != len(design.get("sourceSnapshots", ())):
        raise ValueError("业务编排选择的资源与来源快照不一致，请重新确认编排。")

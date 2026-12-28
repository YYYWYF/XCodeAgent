"""核对后端任务使用的映射与快照，不从示例、固定值或契约正文猜测来源。"""

from collections.abc import Mapping, Sequence

from app.services.api_design_mapping_rules import database_query_leaves
from app.services.endpoint_composition import validate_composition_inputs
from app.services.runiu_endpoint import is_runiu_snapshot, runiu_request, runiu_snapshot


def source_key(ref: Mapping) -> tuple[str, ...]:
    """使用表或 Operation 的完整身份，静态 JSON 只在当前接口内有意义。"""
    kind = ref["sourceType"]
    if kind == "static":
        return ("static",)
    if kind == "database":
        return kind, ref["sourceId"], ref["schema"], ref["table"]
    if kind == "external_api":
        return kind, ref["sourceId"], ref["directoryId"], ref["operationId"]
    raise ValueError(f"不支持的接口来源类型：{kind}。")


def snapshot_key(snapshot: Mapping) -> tuple[str, ...]:
    """从确认时的表结构或操作定义恢复身份，不按快照顺序推断主表。"""
    details = snapshot["details"]
    kind, source = snapshot["sourceType"], snapshot["sourceId"]
    if kind == "database":
        return kind, source, details["schema"], details["table"]
    if kind == "external_api":
        return kind, source, details["directoryId"], details["operation"]["id"]
    raise ValueError(f"不支持的接口快照类型：{kind}。")


def validate_mapping_sources(design: Mapping) -> None:
    """把不完整的来源身份报告为可重新确认的设计错误，避免在生成模型输入时抛出键错误。"""
    try:
        snapshots = design.get("sourceSnapshots", ())
        if design.get("composition") is not None:
            validate_composition_inputs(design)
        else:
            _validate_field_sources(design, snapshots)
        if any(is_runiu_snapshot(item) for item in snapshots):
            selected = runiu_snapshot(design)
            if selected is None:
                raise ValueError("孺牛模板操作必须绑定到对应的孺牛接口。")
            runiu_request(design, selected)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("接口映射或来源快照缺少完整的表或外部操作身份，请重新确认。") from exc


def _validate_field_sources(design: Mapping, snapshots: Sequence[Mapping]) -> None:
    """核对字段实际引用及快照，包含无字段引用的主表、关联表和无参操作。"""
    refs = [field for mapping in design.get("fieldMappings", ()) for field in mapping.get("sourceFields", ())]
    refs.extend(design.get("databaseWrites", ()))
    refs.extend(database_query_leaves(design.get("databaseQuery")))
    refs.extend(item["externalField"] for item in design.get("externalApiBindings", ()))
    expected = {source_key(ref) for ref in refs}
    binding = design.get("sourceBinding")
    if binding:
        selected = {source_key(binding)}
        selected.update(source_key({**binding, "table": join["table"]}) for join in design.get("databaseJoins") or ())
        if not expected <= selected:
            raise ValueError("映射引用了当前接口未选中的数据表或外部操作。")
        expected = selected
    if ("static",) in expected:
        if not binding or design.get("staticData") is None:
            raise ValueError("静态字段缺少当前接口的静态数据。")
        expected.remove(("static",))
    actual = {snapshot_key(item) for item in snapshots}
    if expected != actual or len(actual) != len(snapshots):
        raise ValueError("映射与来源快照不一致，请核对数据表、关联表或外部操作并重新确认。")

"""从当前已确认技术规划生成、修订及确认实体 DDL。"""

import json
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from app.agents.entity_ddl import generate_entity_ddl
from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.entity_tables import EntityDdlRecord, EntityTableRequest, PreviousEntityDdl
from app.services.entity_ddl_validation import parse_entity_ddl, validate_entity_ddl
from app.services.entity_definitions import ENTITY_FIELD_NAME_RE, ENTITY_FIELD_TYPES, entity_database_table_name
from app.workspace.endpoint_design_documents import technical_plan_path
from app.workspace.entity_ddl_documents import read_saved_entity_ddl, write_confirmed_ddl


_STATE_LOCK = Lock()
_ENTITY_LOCKS = WeakValueDictionary()


@dataclass(frozen=True)
class _EntityDdlDraft:
    """保留待确认的语句和导入标记，确认后只持久化语句记录。"""

    record: EntityDdlRecord
    imported: bool


_DRAFTS: OrderedDict[tuple[Path, str], _EntityDdlDraft] = OrderedDict()
_MAX_DRAFTS = 64


class EntityDdlRequiredError(ValueError):
    """当前规划下尚无正式 DDL，调用方可引导用户审阅确认。"""


def _model_entity(entity: dict[str, Any]) -> dict[str, Any]:
    """投影目标表与已确认字段，只把建表所需的业务信息传给模型。"""

    if not isinstance(entity.get("fields"), list) or not entity["fields"]:
        raise ValueError("当前实体尚未生成字段清单，请先完善并确认技术规划。")
    names: set[str] = set()
    fields = []
    for field in entity["fields"]:
        if not isinstance(field, dict):
            raise ValueError("实体字段定义无效，请修订并确认技术规划。")
        name = field.get("name")
        field_type = field.get("type")
        if (not isinstance(name, str) or not ENTITY_FIELD_NAME_RE.fullmatch(name) or name in names
                or not isinstance(field_type, str) or field_type not in ENTITY_FIELD_TYPES
                or not isinstance(field.get("required"), bool)):
            raise ValueError("实体包含无效或重复字段，请修订并确认技术规划。")
        names.add(name)
        projected = {"name": name, "type": field_type, "required": field["required"]}
        for key in ("label", "description"):
            if isinstance(field.get(key), str):
                projected[key] = field[key]
        if field_type == "enum" and isinstance(field.get("enum_values"), list):
            projected["enum_values"] = [value for value in field["enum_values"] if isinstance(value, str)]
        fields.append(projected)
    return {
        "name": entity.get("name") or entity["id"],
        "description": entity.get("description") or "",
        "table_name": entity_database_table_name(entity),
        "fields": fields,
    }


def _read_entity(path: Path, entity_id: str) -> dict[str, Any]:
    """从当前已确认技术规划读取实体输入。"""
    try:
        from app.workspace.technical_plan_documents import read_technical
        plan = read_technical(path).plan
    except (OSError, ValueError):
        raise ValueError("请先完成并确认技术规划，再查看建表 DDL。") from None
    if (not isinstance(plan, dict) or plan.get("artifact_type") != "technical-plan"
            or plan.get("confirmation_status") != "confirmed"):
        raise ValueError("请先确认当前技术规划，再查看建表 DDL。")
    entities = plan.get("entities")
    matches = [item for item in entities if isinstance(item, dict) and item.get("id") == entity_id] \
        if isinstance(entities, list) else []
    if len(matches) != 1:
        raise ValueError("当前技术规划中不存在唯一的目标实体。")
    return _model_entity(matches[0])


def _confirmed_requirements(workspace: Path, entity_id: str, entity_name: str) -> dict[str, Any]:
    """只投影已确认需求的摘要、原需求和匹配当前实体的定义。"""
    path = workspace / WORKSPACE_ARTIFACT_DIR / "specs" / "product.json"
    if not path.resolve().is_relative_to(workspace):
        raise ValueError("需求文档路径超出当前工作区。")
    try:
        from app.workspace.spec_documents import load_requirement_spec_json
        requirements = load_requirement_spec_json(path)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError("无法读取当前已确认需求。") from exc
    if not isinstance(requirements, dict) or requirements.get("confirmation_status") != "confirmed":
        return {}
    context = {key: value[:12000] for key in ("summary", "source_request")
               if isinstance(value := requirements.get(key), str)}
    entities = requirements.get("entities")
    if isinstance(entities, list):
        matches = [item for item in entities if isinstance(item, dict) and
                   (item.get("id") == entity_id or item.get("name") == entity_name)]
        if len(matches) == 1:
            context["entity_requirements"] = json.dumps(matches[0], ensure_ascii=False, sort_keys=True)[:12000]
    return context


def _read_draft(key: tuple[Path, str]) -> _EntityDdlDraft | None:
    """读取该实体最近一次待确认草稿及其导入标记。"""
    with _STATE_LOCK:
        draft = _DRAFTS.get(key)
        if draft is not None:
            _DRAFTS.move_to_end(key)
        return draft


def _stage_draft(key: tuple[Path, str], record: EntityDdlRecord, *, imported: bool = False) -> None:
    """保存待确认记录及导入标记，并限制进程内草稿数量。"""
    with _STATE_LOCK:
        _DRAFTS[key] = _EntityDdlDraft(record, imported=imported)
        _DRAFTS.move_to_end(key)
        if len(_DRAFTS) > _MAX_DRAFTS:
            _DRAFTS.popitem(last=False)


def _field_differences(saved: EntityDdlRecord | None, entity: dict[str, Any]) -> list[dict[str, str]]:
    """从当前建表 SQL 提取列名并与已确认实体字段比对。"""
    if saved is None:
        return []
    try:
        saved_columns = parse_entity_ddl(saved.sql, saved.table_name).columns
    except ValueError:
        # 无法提取字段时继续显示原 SQL，避免把所有字段误判为缺少。
        return []
    target_names = {field["name"] for field in entity["fields"]}
    return [
        *({"kind": "missing", "name": field["name"]} for field in entity["fields"] if field["name"] not in saved_columns),
        *({"kind": "extra", "name": name} for name in saved_columns if name not in target_names),
    ]


def _view(record: EntityDdlRecord, entity: dict[str, Any], *, confirmed: bool) -> dict[str, Any]:
    """投影前端展示以及确认当前版本所需的身份。"""
    return {
        "entityId": record.entity_id,
        "entityName": entity["name"],
        "tableName": record.table_name,
        "sql": record.sql,
        "draftId": record.draft_id,
        "confirmationStatus": "confirmed" if confirmed else "draft",
        "fieldDifferences": _field_differences(record, entity),
        **({"previous": record.previous.model_dump()} if record.previous else {}),
    }


def require_confirmed_entity_ddl(
    workspace: Path, entity: dict[str, Any], *, require_primary: bool = False,
) -> EntityDdlRecord:
    """按调用方读取的当前实体校验已保存的正式 SQL。"""
    model_entity = _model_entity(entity)
    record = read_saved_entity_ddl(workspace, entity["id"])
    review_message = f"请先在实体「{model_entity['name']}」的「建表 DDL」页签确认并保存当前版本。"
    if record is None:
        raise EntityDdlRequiredError(review_message)
    try:
        _validate_confirmed_record(record, model_entity, require_primary=require_primary)
    except ValueError as exc:
        if require_primary:
            raise EntityDdlRequiredError(f"{exc} {review_message}") from None
        raise EntityDdlRequiredError(review_message) from None
    return record


def _validate_confirmed_record(record: EntityDdlRecord, entity: dict[str, Any], *, require_primary: bool = False) -> None:
    """按正式规划校验建表 SQL 的表名、字段和约束。"""
    if record.table_name != entity["table_name"]:
        raise ValueError("已保存的建表 DDL 与当前表名不一致。")
    validate_entity_ddl(record.sql, entity, require_primary=require_primary)


def run_entity_ddl_action(
    request: EntityTableRequest, *, imported_ddl: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """对当前实体串行处理 DDL，数据库导入和模型生成均进入待确认稿。"""
    workspace = Path(request.workspace_root).expanduser().resolve()
    plan_path = technical_plan_path(workspace).resolve()
    if not plan_path.is_relative_to(workspace):
        raise ValueError("技术规划路径超出当前工作区。")
    key = (workspace, request.entity_id)
    with _STATE_LOCK:
        lock = _ENTITY_LOCKS.setdefault(key, Lock())
    with lock:
        return _apply_ddl_action(request, workspace, plan_path, key, imported_ddl=imported_ddl)


def _apply_ddl_action(
    request: EntityTableRequest, workspace: Path, plan_path: Path, key: tuple[Path, str],
    *, imported_ddl: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """读取、生成或修订 DDL，并在明确确认对应草稿后保存。"""
    entity = _read_entity(plan_path, request.entity_id)
    saved = read_saved_entity_ddl(workspace, request.entity_id)
    if (request.action == "confirm_ddl" and saved is not None and request.draft_id == saved.draft_id
            and saved.table_name == entity["table_name"]):
        return _view(saved, entity, confirmed=True)

    staged = _read_draft(key)
    draft = staged.record if staged is not None else None
    if request.action == "read_ddl":
        if draft is not None:
            return _view(draft, entity, confirmed=False)
        # 已保存的 SQL 直接展示，字段差异仅供阅读。
        if saved is not None:
            return _view(saved, entity, confirmed=True)
        return {
            "entityId": request.entity_id, "entityName": entity["name"], "tableName": entity["table_name"],
            "confirmationStatus": "empty", "fieldDifferences": [],
        }
    if request.action in {"revise_ddl", "confirm_ddl"} or (
        request.action == "generate_ddl_from_current" and request.draft_id is not None
    ):
        if draft is None or draft.draft_id != request.draft_id:
            raise ValueError("DDL 草稿已变化或失效，请重新读取后再操作。")
    if request.action == "confirm_ddl" and staged is not None:
        if staged.imported:
            if staged.record.table_name != entity["table_name"]:
                raise ValueError("当前实体表名已变化，请重新导入建表语句。")
        else:
            _validate_confirmed_record(staged.record, entity)
        confirmed = write_confirmed_ddl(workspace, staged.record)
        with _STATE_LOCK:
            _DRAFTS.pop(key, None)
        return _view(confirmed, entity, confirmed=True)

    previous = PreviousEntityDdl(table_name=saved.table_name, draft_id=saved.draft_id, sql=saved.sql) if saved else None
    if request.action == "import_ddl_from_database":
        if imported_ddl is None:
            raise ValueError("模拟数据库未返回建表语句。")
        table_name, sql = imported_ddl
        if table_name != entity["table_name"]:
            raise ValueError("模拟数据库返回的建表语句与当前数据表不匹配。")
        imported = EntityDdlRecord(
            entity_id=request.entity_id, table_name=table_name, draft_id=uuid4().hex,
            sql=sql, previous=previous,
        )
        _stage_draft(key, imported, imported=True)
        return _view(imported, entity, confirmed=False)

    model_baseline = None
    feedback = (request.feedback or "").strip()
    if request.action == "generate_ddl_from_current":
        # 已有草稿时按用户正在查看的版本同步，正式记录仅作为审阅时的上一版。
        model_baseline = draft if request.draft_id is not None else saved
        if model_baseline is None:
            raise ValueError("请先生成建表语句。")
    elif request.action == "revise_ddl":
        model_baseline = draft
    differences = _field_differences(model_baseline, entity)
    # 仅在缺少实体字段时发起同步。只有多余字段时仍可按意见调整。
    if request.action == "generate_ddl_from_current" and not feedback and not any(
        item["kind"] == "missing" for item in differences
    ):
        raise ValueError("未检测到需要同步的实体字段。")

    # 旧版原文用于审阅比对。按实体生成时，模型只读取当前实体和已确认需求。
    requirements = _confirmed_requirements(workspace, request.entity_id, entity["name"])
    sql = generate_entity_ddl(entity, previous_sql=model_baseline.sql if model_baseline else None,
                              feedback=feedback, requirements=requirements, field_differences=differences)
    validate_entity_ddl(sql, entity)
    revised = EntityDdlRecord(
        entity_id=request.entity_id, table_name=entity["table_name"], draft_id=uuid4().hex,
        sql=sql, previous=previous,
    )
    _stage_draft(key, revised)
    return _view(revised, entity, confirmed=False)

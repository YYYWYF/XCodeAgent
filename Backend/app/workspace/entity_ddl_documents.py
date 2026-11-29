"""工作区内已确认的实体 DDL，按实体身份读取并原子保存。"""

import re
from pathlib import Path, PureWindowsPath

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.entity_tables import EntityDdlRecord
from app.workspace.json_documents import write_json_atomic


def _contained_path(workspace: Path, *parts: str) -> Path:
    """限定正式记录位于当前工作区。"""
    path = workspace.joinpath(WORKSPACE_ARTIFACT_DIR, *parts)
    if not path.resolve().is_relative_to(workspace):
        raise ValueError("DDL 保存路径超出当前工作区。")
    return path


def _record_path(workspace: Path, entity_id: str) -> Path:
    """用实体 ID 定位正式 JSON 文件，拒绝文件名无法表达的 ID。"""
    name = f"{entity_id}_ddl.json"
    if not entity_id.strip() or re.search(r'[<>:"/\\|?*\x00-\x1f]', entity_id) or PureWindowsPath(name).is_reserved():
        raise ValueError("实体 ID 不能用作建表 DDL 文件名。")
    return _contained_path(workspace, "plans", "entity-ddl", name)


def read_saved_entity_ddl(workspace: Path, entity_id: str) -> EntityDdlRecord | None:
    """读取唯一已保存的记录，供当前验证及新一轮 DDL 草稿参考。"""
    path = _record_path(workspace, entity_id)
    try:
        record = EntityDdlRecord.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError("已保存的建表 DDL 无法读取。") from exc
    if record.entity_id != entity_id:
        raise ValueError("已保存的建表 DDL 不属于当前实体。")
    return record


def write_confirmed_ddl(workspace: Path, draft: EntityDdlRecord) -> EntityDdlRecord:
    """将已确认的 DDL 原子保存为当前实体的正式记录。"""
    confirmed = draft.model_copy(update={"previous": None})
    try:
        write_json_atomic(_record_path(workspace, draft.entity_id), confirmed.model_dump(exclude={"previous"}))
    except OSError as exc:
        raise ValueError("建表 DDL 保存失败，请重试。") from exc
    return confirmed

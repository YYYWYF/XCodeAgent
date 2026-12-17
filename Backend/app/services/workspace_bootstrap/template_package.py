"""校验 Template Engine V3 `/v1/generate` ZIP 的 Bootstrap 契约。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path, PurePosixPath

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.template_reconcile.protocol_v3 import TemplateStateV3
from app.services.workspace_bootstrap.archive_security import validate_archive_entries
from app.services.workspace_bootstrap.models import ArchiveLimits, TemplatePackageError, ValidatedTemplatePackage

_STATE_PATH = (WORKSPACE_ARTIFACT_DIR / "template-state.json").as_posix()
_TEMPLATE_CONTRACTS_DIR = (WORKSPACE_ARTIFACT_DIR / "template-contracts").as_posix()
_TEMPLATE_CONTRACTS_PREFIX = _TEMPLATE_CONTRACTS_DIR + "/"
_REQUIRED_ROOTS = frozenset({"frontend", "backend"})


def validate_template_package(
    archive_path: str | Path,
    limits: ArchiveLimits,
    *,
    frontend_only: bool = False,
) -> ValidatedTemplatePackage:
    """校验 ZIP 仅含当前模式允许的受管目录、路由契约和唯一 V3 TemplateState。"""

    path = Path(archive_path)
    try:
        with zipfile.ZipFile(path) as package:
            entries = validate_archive_entries(package, limits)
            _validate_required_roots(entries, frontend_only=frontend_only)

            try:
                state = json.loads(package.read(_STATE_PATH).decode("utf-8"))
            except (KeyError, OSError, UnicodeDecodeError, json.JSONDecodeError, RuntimeError) as exc:
                raise TemplatePackageError("模板 ZIP 中的 TemplateState 无法读取。") from exc

            try:
                return ValidatedTemplatePackage(path, TemplateStateV3.model_validate(state))
            except ValueError as exc:
                raise TemplatePackageError("TEMPLATE_STATE_SCHEMA_UNSUPPORTED：Bootstrap Package 未提供 V3 TemplateState。") from exc
    except zipfile.BadZipFile as exc:
        raise TemplatePackageError("模板 ZIP 已损坏或格式无效。") from exc


def _validate_required_roots(entries: list[zipfile.ZipInfo], *, frontend_only: bool = False) -> None:
    """允许当前模式对应的源码根、整个模板契约目录和唯一 State，拒绝其他路径。"""

    roots = {
        PurePosixPath(entry.filename).parts[0]
        for entry in entries
        if PurePosixPath(entry.filename).parts
    }
    required_roots = frozenset({"frontend"}) if frontend_only else _REQUIRED_ROOTS
    missing = required_roots - roots
    if missing:
        if frontend_only:
            raise TemplatePackageError("纯前端模板 ZIP 顶层必须包含 frontend 目录。")
        raise TemplatePackageError(
            "模板 ZIP 顶层必须包含 frontend 和 backend 目录，缺少："
            + "、".join(sorted(missing))
        )
    if frontend_only and "backend" in roots:
        raise TemplatePackageError("纯前端模板 ZIP 不应包含 backend 目录。")
    allowed_dir_names = (
        {"frontend", WORKSPACE_ARTIFACT_DIR.as_posix(), _TEMPLATE_CONTRACTS_DIR}
        if frontend_only
        else {"frontend", "backend", WORKSPACE_ARTIFACT_DIR.as_posix(), _TEMPLATE_CONTRACTS_DIR}
    )
    for entry in entries:
        name = entry.filename.rstrip("/")
        if name in allowed_dir_names and entry.is_dir():
            continue
        # 按带斜杠的目录前缀开放契约文件和子目录，避免放行同名前缀的相邻目录。
        if (
            name.startswith("frontend/")
            or (not frontend_only and name.startswith("backend/"))
            or name == _STATE_PATH
            or name.startswith(_TEMPLATE_CONTRACTS_PREFIX)
        ):
            continue
        raise TemplatePackageError("V3 Generate ZIP 包含未授权路径：" + entry.filename)
    if sum(entry.filename == _STATE_PATH for entry in entries if not entry.is_dir()) != 1:
        raise TemplatePackageError("V3 Generate ZIP 必须包含唯一 .devagentstudio/template-state.json。")

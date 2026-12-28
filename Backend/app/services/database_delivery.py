"""在验收完成时输出版本数据库脚本，升级基线只来自本地已交付结构。"""

import hashlib
import os
import tempfile
from pathlib import Path
from threading import RLock

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.database_delivery import AuthorizationDeliverySchema, DatabaseDeliveries, DeliveredDatabase, DeliveryTable
from app.domain.managed_database import ManagedDatabaseRegistration
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.database_delivery_sql import full_delivery_sql, incremental_delivery_sql, additional_columns_sql
from app.services.authorization_bootstrap import authorization_bootstrap_enabled
from app.services.authorization_manifest import SYSTEM_RESOURCE_KEY
from app.services.authorization_table_projection import compile_authorization_tables
from app.services.authorization_workspace_projector import RUNTIME, read_record, verify_projection
from app.services.builtin_authorization_state import builtin_binding, schema_ready
from app.services.application_tables import current_tables
from app.services.git_branch import validate_branch_name
from app.workspace.endpoint_design_documents import technical_plan_path

_lock = RLock()
_HISTORY_NAME = "database-deliveries.json"


def _safe_path(root: Path, *parts: str) -> Path:
    """约束全部输出和基线都在当前工作区内，拒绝通过软链或相对段越界。"""

    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root):
        raise ValueError("数据库交付路径超出当前工作区。")
    for path in (target, *target.parents):
        if path == root:
            break
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError("数据库交付路径不能使用软链接或目录联接。")
    return target


def _version_directory(root: Path, branch_name: str) -> Path:
    """以真实分支名组织版本目录，带斜杠的合法分支保留层级，不静默改名。"""

    if validate_branch_name(branch_name) != branch_name or any(part in {"", ".", ".."} for part in branch_name.split("/")):
        raise ValueError("数据库交付版本名不能包含首尾空白。")
    return _safe_path(root, "backend", "db", branch_name)


def _digest(content: bytes) -> str:
    """计算已交付文件摘要，识别手工修改，避免重试时覆盖用户脚本。"""

    return hashlib.sha256(content).hexdigest()


def _verify_files(root: Path, version: DeliveredDatabase) -> None:
    """核对基线结构和两个交付文件，缺失或被修改时明确停止。"""

    directory = _version_directory(root, version.branchName)
    for name, expected in (("create.sql", version.createHash), ("alter.sql", version.alterHash)):
        path = _safe_path(root, str(directory.relative_to(root)), name)
        if not path.is_file() or _digest(path.read_bytes()) != expected:
            raise ValueError(f"数据库交付文件 {path.relative_to(root)} 缺失或已被修改，未覆盖文件。")
    if _digest(full_delivery_sql(version.tables, version.authorizationSchema).encode("utf-8")) != version.createHash:
        raise ValueError("数据库交付结构快照与完整建表脚本不一致。")


def _stage_file(path: Path, content: bytes) -> Path:
    """在目标同目录暂存并落盘，替换时不会留下半个 SQL 或 JSON 文件。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".database-delivery-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _write_files(contents: dict[Path, bytes]) -> None:
    """先暂存全部文件，失败时恢复本次已替换内容；快照最后提交。"""

    before = {path: path.read_bytes() if path.exists() else None for path in contents}
    staged: dict[Path, Path] = {}
    committed: list[Path] = []
    try:
        for path, content in contents.items():
            if before[path] != content:
                staged[path] = _stage_file(path, content)
        for path, temporary in staged.items():
            os.replace(temporary, path)
            committed.append(path)
    except OSError:
        for path in reversed(committed):
            if before[path] is None:
                path.unlink(missing_ok=True)
            else:
                rollback = _stage_file(path, before[path])
                try:
                    os.replace(rollback, path)
                finally:
                    rollback.unlink(missing_ok=True)
        raise
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)


def _current_tables(root: Path, application: dict, plan: dict) -> tuple[list[DeliveryTable], list[dict]]:
    """交付已确认的完整建表语句，复用表不会被反向生成。"""
    if plan.get("artifact_type") != "technical-plan" or plan.get("confirmation_status") != "confirmed":
        raise ValueError("请先确认当前技术规划，再交付数据库脚本。")
    records, _ = current_tables(root, application, plan)
    creates = [DeliveryTable(name=name, sql=record["sql"]) for name, record in sorted(records.items())
               if record["operation"] == "create"]
    return creates, [record for _, record in sorted(records.items()) if record["operation"] == "alter"]


def _current_authorization_schema(root: Path, application: dict, plan: dict,
                                  tables: list[DeliveryTable]) -> AuthorizationDeliverySchema | None:
    """只从当前应用开关及既有四表投影编译交付结构，不执行任何数据库操作。"""

    if (application.get("authorization") or {}).get("enabled") is not True:
        return None
    manifest = plan.get("authorization_manifest") or {}
    system = manifest.get("systemAuthorization") if isinstance(manifest, dict) else None
    if (not authorization_bootstrap_enabled(plan, application_config=application)
            or not isinstance(system, dict) or system.get("managementResourceKey") != SYSTEM_RESOURCE_KEY):
        raise ValueError("当前权限配置与已确认技术规划不一致，请重新确认技术规划。")
    binding = builtin_binding(application)
    compiled = compile_authorization_tables(root, binding["datasourceKey"])
    schema = AuthorizationDeliverySchema(tableNames=compiled["tables"], sqls=compiled["sqls"],
                                        ddlFingerprint=compiled["ddlFingerprint"])
    if set(schema.tableNames) & {table.name for table in tables}:
        raise ValueError("权限表与业务表存在物理表名冲突，不能交付。")
    verify_projection(root, binding["datasourceKey"])
    return schema


def _verify_authorization_readiness(root: Path, application: dict, schema: AuthorizationDeliverySchema | None,
                                    delivered: list[DeliveredDatabase]) -> None:
    """核对现存运行事实；首次加入权限必须有成功证据，历史快照不依赖 runtime 发布。"""

    if schema is None:
        return
    binding = builtin_binding(application)
    record = read_record(root, "state.json")
    if record or _safe_path(root, str(RUNTIME), "state.json").exists():
        if (any(record.get(key) != value for key, value in binding.items())
                or record.get("ddlFingerprint") != schema.ddlFingerprint):
            raise ValueError("Builtin 权限初始化绑定或 DDL 与交付不一致，请人工核对。")
        if not schema_ready(root, application):
            raise ValueError("权限 Schema 尚未确认就绪，请刷新原权限初始化操作后再交付。")
    elif not any(version.authorizationSchema == schema for version in delivered):
        raise ValueError("首次交付权限 Schema 缺少本地成功证据，待核验；不会重新执行权限初始化。")


def export_database_scripts(workspace: str | Path) -> list[str]:
    """输出当前内置数据库版本的两个脚本；其他应用不改变既有交付流程。"""

    root = Path(workspace).expanduser().resolve()
    application_path = _safe_path(root, str(WORKSPACE_ARTIFACT_DIR), "application.json")
    if not application_path.is_file():
        return []
    with _lock:
        original_application = application_path.read_bytes()
        application = ApplicationConfigRepository(root).load()
        from app.services.template_reconcile.desired import is_frontend_only_application

        if is_frontend_only_application(application):
            return []
        datasource = application.get("datasource") or {}
        if datasource.get("type") != "database" or (datasource.get("db") or {}).get("useBuiltin") is not True:
            return []
        if not _safe_path(root, "backend").is_dir():
            raise ValueError("当前工程缺少 backend 目录，不能交付数据库脚本。")
        binding = ManagedDatabaseRegistration.model_validate(application.get("managedDatabase") or {})
        if binding.status != "REGISTERED":
            raise ValueError("内置数据库尚未注册成功，不能交付数据库脚本。")
        branch = application.get("branchName")
        if not isinstance(branch, str):
            raise ValueError("当前应用缺少 branchName，不能确定脚本版本目录。")
        directory = _version_directory(root, branch)
        plan_path = _safe_path(root, str(technical_plan_path(root).relative_to(root)))
        original_plan = plan_path.read_bytes()
        from app.workspace.technical_plan_documents import read_technical
        plan = read_technical(plan_path, index_bytes=original_plan).plan
        tables, additions = _current_tables(root, application, plan)
        authorization_schema = _current_authorization_schema(root, application, plan, tables)
        if authorization_schema and set(authorization_schema.tableNames) & {p["table"] for p in additions}:
            raise ValueError("存量表变更与权限表冲突。")
        history_path = _safe_path(root, str(WORKSPACE_ARTIFACT_DIR), _HISTORY_NAME)
        original_history = history_path.read_bytes() if history_path.exists() else None
        history = DatabaseDeliveries.model_validate_json(original_history) if original_history is not None else DatabaseDeliveries()
        # 版本由交付顺序决定，不按目录字典序或分支名大小猜测上一版。
        if not history.versions and _safe_path(root, "backend", "db").exists() \
                and any((root / "backend/db").rglob("create.sql")):
            raise ValueError("已有数据库交付脚本但缺少结构基线，不能按首版覆盖或生成空增量。")
        if any(version.datasourceKey != binding.datasource_key for version in history.versions):
            raise ValueError("数据库资源绑定与已交付版本不同，不能自动生成跨资源升级脚本。")
        existing = next((version for version in history.versions if version.branchName == branch), None)
        if existing is not None:
            _verify_files(root, existing)
            if existing != history.versions[-1]:
                if tables == existing.tables and additions == existing.additions and authorization_schema == existing.authorizationSchema:
                    _verify_authorization_readiness(root, application, authorization_schema, [existing])
                    return [(directory / name).relative_to(root).as_posix() for name in ("create.sql", "alter.sql")]
                raise ValueError("不能覆盖后续版本已依赖的旧版脚本，请在新版本中交付变更。")
            previous = history.versions[-2] if len(history.versions) > 1 else None
        else:
            previous = history.versions[-1] if history.versions else None
        if previous is not None:
            _verify_files(root, previous)
        # 同版已交付权限结构也不能静默改变或删除；首次从关闭改为开启仍允许重算。
        if existing and existing.authorizationSchema is not None and existing.authorizationSchema != authorization_schema:
            raise ValueError("同版权限 DDL 已变化或权限已关闭，需要明确迁移，未覆盖脚本。")
        create = full_delivery_sql(tables, authorization_schema)
        alter = incremental_delivery_sql(previous, tables, authorization_schema)
        alter += additional_columns_sql(previous, additions)
        _verify_authorization_readiness(root, application, authorization_schema,
                                        [version for version in (existing, previous) if version is not None])
        version = DeliveredDatabase(branchName=branch, baseBranchName=previous.branchName if previous else None,
                                    datasourceKey=binding.datasource_key, tables=tables, additions=additions,
                                    authorizationSchema=authorization_schema,
                                    createHash=_digest(create.encode("utf-8")), alterHash=_digest(alter.encode("utf-8")))
        if existing is not None:
            history.versions[-1] = version
        else:
            history.versions.append(version)
        DatabaseDeliveries.model_validate(history.model_dump())
        files = {_safe_path(root, str(directory.relative_to(root)), name): content.encode("utf-8")
                 for name, content in (("create.sql", create), ("alter.sql", alter))}
        if existing is None and any(path.exists() for path in files):
            raise ValueError("当前版本目录已有未登记的脚本，未覆盖用户文件。")
        if application_path.read_bytes() != original_application or plan_path.read_bytes() != original_plan \
                or (history_path.read_bytes() if history_path.exists() else None) != original_history:
            raise ValueError("交付期间应用配置、表设计或基线发生变化，请重新交付。")
        if _current_tables(root, application, plan) != (tables, additions):
            raise ValueError("交付期间已确认的业务表 DDL 发生变化，请重新交付。")
        if authorization_schema is not None:
            # SQL、受管文件或初始化状态在准备期间改变时，不能提交过期核验结果。
            if _current_authorization_schema(root, application, plan, tables) != authorization_schema:
                raise ValueError("交付期间权限 DDL 发生变化，请重新交付。")
            _verify_authorization_readiness(root, application, authorization_schema,
                                            [item for item in (existing, previous) if item is not None])
        files[history_path] = (history.model_dump_json(indent=2) + "\n").encode("utf-8")
        _write_files(files)
        return [path.relative_to(root).as_posix() for path in files if path != history_path]


def _prune_empty_db_parents(db_root: Path, directory: Path) -> None:
    """清理改名后留在 backend/db 内的空层级目录，绝不触及 backend/db 之外。"""

    current = directory.parent
    while current != db_root and db_root in current.parents:
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def validate_database_delivery_branch_rename(
    workspace: str | Path,
    old_branch: str,
    new_branch: str,
) -> bool:
    """核对内置数据库交付历史是否允许把当前版本从 old_branch 改名为 new_branch。

    返回值表示是否存在需要同步迁移目录与快照的末版交付记录。
    """

    root = Path(workspace).expanduser().resolve()
    history_path = _safe_path(root, str(WORKSPACE_ARTIFACT_DIR), _HISTORY_NAME)
    with _lock:
        if not history_path.is_file():
            return False
        history = DatabaseDeliveries.model_validate_json(history_path.read_bytes())
        if any(v.branchName == new_branch for v in history.versions):
            raise ValueError(f"数据库交付历史已存在版本 {new_branch}，请换一个分支名。")
        if any(v.baseBranchName == old_branch for v in history.versions):
            raise ValueError(f"数据库交付历史中已有后续版本依赖 {old_branch}，不允许改名。")
        if any(v.branchName == old_branch for v in history.versions[:-1]):
            raise ValueError(f"数据库交付历史中 {old_branch} 已成为历史基线，不允许改名。")
        if not history.versions or history.versions[-1].branchName != old_branch:
            return False
        old_dir = _version_directory(root, old_branch)
        new_dir = _version_directory(root, new_branch)
        if not old_dir.is_dir():
            raise ValueError(f"数据库交付目录 {old_dir.relative_to(root).as_posix()} 缺失，无法重命名分支。")
        if new_dir.exists():
            raise ValueError(f"目标数据库交付目录 {new_dir.relative_to(root).as_posix()} 已存在，未覆盖文件。")
        return True


def rename_database_delivery_branch(
    workspace: str | Path,
    old_branch: str,
    new_branch: str,
) -> bool:
    """把当前未发布末版的数据库交付目录与历史快照原子迁移到新分支名。"""

    root = Path(workspace).expanduser().resolve()
    history_path = _safe_path(root, str(WORKSPACE_ARTIFACT_DIR), _HISTORY_NAME)
    with _lock:
        if not validate_database_delivery_branch_rename(root, old_branch, new_branch):
            return False
        history = DatabaseDeliveries.model_validate_json(history_path.read_bytes())
        old_dir = _version_directory(root, old_branch)
        new_dir = _version_directory(root, new_branch)
        db_root = _safe_path(root, "backend", "db")
        new_dir.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old_dir, new_dir)
        try:
            updated_last = history.versions[-1].model_copy(update={"branchName": new_branch})
            history.versions[-1] = updated_last
            DatabaseDeliveries.model_validate(history.model_dump())
            staged = _stage_file(history_path, (history.model_dump_json(indent=2) + "\n").encode("utf-8"))
            try:
                os.replace(staged, history_path)
            except BaseException:
                staged.unlink(missing_ok=True)
                raise
        except BaseException:
            # 历史快照写入失败时把已移动目录原样移回，保持目录与快照一致。
            if new_dir.exists() and not old_dir.exists():
                old_dir.parent.mkdir(parents=True, exist_ok=True)
                os.replace(new_dir, old_dir)
                _prune_empty_db_parents(db_root, new_dir)
            raise
        _prune_empty_db_parents(db_root, old_dir)
        return True

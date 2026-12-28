"""内置数据库启动专用适配，不向通用 MySQL 工具或 DDL 执行器开放连接。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.config import Settings
from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.entity_tables import TableReadiness
from app.domain.managed_database import ManagedDatabaseRegistration
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.database_credentials import DatabaseCredentialError, load_application_json
from app.services.application_tables import current_tables, registry_digest
from app.services.planning_tables import physical_type
from app.services.managed_database_client import ManagedDatabaseClient, ManagedDatabaseStartupError
from app.services.managed_database_readiness import database_check_report
from app.workspace.endpoint_design_documents import technical_plan_path


class RuntimeConnection(BaseModel):
    """严格验证后端内部连接合同，密码默认表示始终脱敏。"""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    datasourceKey: str = Field(pattern=r"^[0-9a-f]{12}$")
    datasourceId: int = Field(gt=0)
    host: str = Field(pattern=r"^[A-Za-z0-9._:-]+$", min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=64)
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1)
    sslMode: Literal["DISABLED", "PREFERRED", "REQUIRED", "VERIFY_CA", "VERIFY_IDENTITY"]

    def jdbc_url(self) -> str:
        """用固定参数生成 JDBC URL，不接收服务端任意连接参数或拼接密码。"""

        host = f"[{self.host}]" if ":" in self.host else self.host
        return (f"jdbc:mysql://{host}:{self.port}/{quote(self.database, safe='')}"
                f"?useUnicode=true&characterEncoding=utf-8&sslMode={self.sslMode}"
                "&serverTimezone=Asia/Shanghai&connectTimeout=5000&socketTimeout=30000")


@dataclass(frozen=True)
class StartupSnapshot:
    """只保存本次检查依据，允许进程内传递，不包含任何连接凭据。"""

    datasource_key: str
    datasource_id: int
    digest: str
    table_names: tuple[str, ...]
    sqls: tuple[str, ...]
    tables: tuple[tuple[str, str], ...] = ()
    dependencies: tuple = ()
    registry_hash: str = ""


def _current_documents(root: Path) -> tuple[dict, dict, str]:
    """读取唯一应用配置和当前技术规划，计算不持久化的启动指纹。"""

    try:
        application = ApplicationConfigRepository(root).load()
        plan_path = technical_plan_path(root).resolve()
        if not plan_path.is_relative_to(root):
            raise ValueError("技术规划路径超出当前工作区。")
        plan_bytes = plan_path.read_bytes()
        from app.workspace.technical_plan_documents import read_technical
        plan = read_technical(plan_path, index_bytes=plan_bytes).plan
    except (OSError, ValueError, DatabaseCredentialError):
        raise ManagedDatabaseStartupError("请先完成应用配置并确认技术规划，再启动内置数据库应用。") from None
    if not isinstance(plan, dict) or plan.get("artifact_type") != "technical-plan" or plan.get("confirmation_status") != "confirmed":
        raise ManagedDatabaseStartupError("技术规划尚未确认，请先确认当前数据来源，再启动应用。")
    # 启动检查仍绑定完整规划和配置，DDL 单独校验当前数据来源。
    plan_digest = hashlib.sha256(plan_bytes).hexdigest()
    digest = hashlib.sha256(json.dumps([application, plan_digest], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return application, plan, digest


def _require_current(root: Path, snapshot: StartupSnapshot) -> None:
    """等待、构建或取密期间发生配置和设计变更时拒绝旧启动快照。"""

    application, plan, digest = _current_documents(root)
    if digest != snapshot.digest:
        raise ManagedDatabaseStartupError("应用配置或技术规划已变化，请重新启动。")
    try:
        if registry_digest(*current_tables(root, application, plan)) != snapshot.registry_hash:
            raise ValueError()
    except (ValueError, KeyError, TypeError, OSError):
        raise ManagedDatabaseStartupError("应用表或接口引用已变化，请核对后重新启动。") from None


def _check_reused(root, snapshot, remote, readiness):
    """复用表只对比真实列，不构造或执行 CREATE。"""
    from app.services.managed_database_metadata import read_managed_columns
    from app.domain.entity_tables import TableCheckEntry

    for name, expected in snapshot.dependencies:
        try:
            columns = read_managed_columns(root, "application-database", name, client=remote)["columns"]
        except (ValueError, RuntimeError):
            raise ManagedDatabaseStartupError(f"无法核验依赖表 {name}，请检查绑定和实际表结构。") from None
        actual = {c["name"]: c for c in columns}
        valid = all((col := actual.get(field["name"])) and physical_type(field["type"]) == physical_type(col["type"])
                    and all(field[k] == col.get(k) for k in ("primaryKey", "required", "autoIncrement", "defaultValue") if k in field)
                    for field in expected)
        readiness.tables.append(TableCheckEntry(tableName=name, status="SYNCED" if valid else "STRUCTURE_MISMATCH", differences=[]))


def _client(client: ManagedDatabaseClient | None) -> ManagedDatabaseClient:
    """把基础客户端缺配置错误转换为启动资源问题，不暴露底层异常。"""

    try:
        return client or ManagedDatabaseClient(Settings.from_env())
    except ValueError:
        raise ManagedDatabaseStartupError("请在 Studio 后端配置 SaaS 地址和 MANAGED_DATABASE_SERVICE_KEY 后重新启动。") from None


def _check(
    root: Path, snapshot: StartupSnapshot, remote: ManagedDatabaseClient | None,
    on_readiness: Callable[[dict], None] | None = None,
) -> ManagedDatabaseClient:
    """核对本次完整表集合、资源身份和真实结构，不执行 SQL 或自动重建。"""

    trusted = None
    if on_readiness:
        on_readiness(database_check_report(snapshot.tables, status="checking", message="正在检查当前应用全部业务表。"))
    try:
        _require_current(root, snapshot)
        remote = _client(remote)
        try:
            # 没有正式 CREATE 时不提交空 SQL 列表，复用表另读元数据，取密前仍核对挂载身份。
            readiness = (TableReadiness.model_validate(remote.check_runtime_tables(snapshot.datasource_key, snapshot.sqls))
                         if snapshot.sqls else TableReadiness(ready=True, datasourceId=snapshot.datasource_id, tables=[]))
        except ValidationError:
            raise ManagedDatabaseStartupError("SaaS 表结构检查响应无效，请核对服务后重新启动。") from None
        if readiness.datasourceId != snapshot.datasource_id:
            raise ManagedDatabaseStartupError("SaaS 数据源与当前应用注册绑定不一致，已停止启动。")
        if readiness.reason:
            raise ManagedDatabaseStartupError("内置数据库正在变更或存在未完成操作，请核对表变更执行结果后重新启动。")
        names = [entry.tableName for entry in readiness.tables]
        if len(names) != len(set(names)) or set(names) != set(snapshot.table_names):
            raise ManagedDatabaseStartupError("SaaS 未完整检查当前应用的全部业务表，已停止启动。")
        _check_reused(root, snapshot, remote, readiness)
        # 身份和完整范围校验通过后才能关联应用表；不展示部分或串应用的结构响应。
        _require_current(root, snapshot)
        trusted = readiness
        hints = {"NOT_CREATED": "尚未建表", "STRUCTURE_MISMATCH": "结构与当前设计不一致", "TABLE_CONFLICT": "表归属不可用"}
        failures = [f"{entry.tableName}：{hints.get(entry.status, '尚未就绪')}"
                    for entry in readiness.tables if entry.status != "SYNCED"]
        if not readiness.ready or failures:
            raise ManagedDatabaseStartupError("内置数据库尚未就绪，请查看业务表检查清单并处理异常项，再重新启动。")
    except ManagedDatabaseStartupError as exc:
        if on_readiness:
            on_readiness(database_check_report(snapshot.tables, status="blocked" if trusted else "error",
                                               message=str(exc), readiness=trusted))
        raise
    if on_readiness:
        on_readiness(database_check_report(snapshot.tables, status="ready", message="当前应用全部业务表结构一致。", readiness=trusted))
    return remote


def prepare_managed_startup(
    root: Path, *, client: ManagedDatabaseClient | None = None,
    on_readiness: Callable[[dict], None] | None = None,
) -> StartupSnapshot | None:
    """只对内置应用冻结完整设计并预检；外部模式保持原有连接解析路径。"""

    root = root.expanduser().resolve()
    if not (root / WORKSPACE_ARTIFACT_DIR / "application.json").is_file():
        return None
    try:
        application = load_application_json(root)
    except (OSError, ValueError, DatabaseCredentialError):
        # 配置尚不可读时无法认定为内置资源失败，交回通用配置错误路径。
        raise DatabaseCredentialError("当前应用配置无法读取，请修正配置后重新启动。") from None
    datasource = application.get("datasource") or {}
    if not isinstance(datasource, dict) or not isinstance(datasource.get("db"), dict) or datasource["db"].get("useBuiltin") is not True:
        return None
    application, plan, digest = _current_documents(root)
    try:
        binding = ManagedDatabaseRegistration.model_validate(application.get("managedDatabase") or {})
        current_datasource = application.get("datasource") or {}
        if (binding.status != "REGISTERED" or current_datasource.get("type") != "database"
                or (current_datasource.get("db") or {}).get("useBuiltin") is not True):
            raise ValueError()
        tables, dependencies = current_tables(root, application, plan)
        creates = {n: p for n, p in tables.items() if p["operation"] == "create"}
        names = tuple(sorted(creates))
        reused = tuple((name, dependencies[name]) for name in sorted(dependencies.keys() - creates.keys()))
        if len(names) + len(reused) > 200:
            raise ValueError("应用表数量超过上限。")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise ManagedDatabaseStartupError("请核对内置库绑定和应用表目录。" + (str(exc) if type(exc) is ValueError else "")) from None
    labels = tuple((tables.get(name, {}).get("name", name), name) for name in sorted(set(names) | dependencies.keys()))
    snapshot = StartupSnapshot(binding.datasource_key, binding.datasource_id, digest, names,
                               tuple(creates[n]["sql"] for n in names), labels, reused, registry_digest(tables, dependencies))
    _check(root, snapshot, client, on_readiness)
    return snapshot


def resolve_managed_runtime(
    root: Path, snapshot: StartupSnapshot, *, client: ManagedDatabaseClient | None = None,
    on_readiness: Callable[[dict], None] | None = None,
) -> RuntimeConnection:
    """Java 创建前复查真实结构、一次取密，并丢弃身份或设计不一致的响应。"""

    root = root.expanduser().resolve()
    remote = _check(root, snapshot, client, on_readiness)
    try:
        connection = RuntimeConnection.model_validate(remote.get_runtime_connection(snapshot.datasource_key))
    except ValidationError:
        raise ManagedDatabaseStartupError("SaaS 调试连接响应无效，已停止启动，请核对服务配置。") from None
    if connection.datasourceKey != snapshot.datasource_key or connection.datasourceId != snapshot.datasource_id:
        raise ManagedDatabaseStartupError("SaaS 调试连接与当前应用绑定不一致，已停止启动。")
    _require_current(root, snapshot)
    return connection

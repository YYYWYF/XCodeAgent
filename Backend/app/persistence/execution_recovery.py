"""Durable Execution Recovery 的独立 SQLite 持久化实现。"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AsyncIterator

import aiosqlite
from app.branding import WORKSPACE_ARTIFACT_DIR
from app.domain.workflow_recovery_boundary import failed_reentry_target

from app.domain.execution_recovery import (
    DurableExecutionRecord,
    DurableExecutionRunConflictError,
    DurableExecutionStatus,
    ExecutionFailureEvidence,
    execution_failure_sha256,
    ExecutionLease,
    ExecutionLeaseStatus,
    NodeEntryBoundary,
    RecoveryAttempt,
    RecoveryAttemptAlreadyClaimedError,
    RecoveryAttemptStatus,
    RecoveryExecutionError,
    RecoveryLifecycleOwnershipMode,
    RecoveryPlan,
    WorkflowReentryReason,
)


RECOVERY_DATABASE_RELATIVE_PATH = WORKSPACE_ARTIFACT_DIR / "recovery" / "execution-recovery.sqlite"
RECOVERY_SCHEMA_VERSION = "9"
EXECUTION_ROW_WIDTH = 15
EXECUTION_LEASE_ROW_WIDTH = 8
_RECOVERY_ATTEMPT_COLUMNS = (
    "new_run_id",
    "source_run_id",
    "thread_id",
    "source_checkpoint_id",
    "source_checkpoint_ns",
    "source_lifecycle_revision",
    "lifecycle_ownership_mode",
    "status",
    "created_at",
    "handed_off_at",
    "started_at",
    "failed_at",
    "failure_code",
    "source_status",
    "source_failure_sha256",
)


def _recovery_attempt_select_columns(table_alias: str | None = None) -> str:
    """生成统一 RecoveryAttempt SELECT 列表，避免 schema 演进后位置漂移。"""

    prefix = f"{table_alias}." if table_alias else ""
    return ", ".join(f"{prefix}{column}" for column in _RECOVERY_ATTEMPT_COLUMNS)


def execution_recovery_db_path(workspace: str | Path) -> Path:
    """返回指定工作区的独立恢复数据库路径。"""

    return Path(workspace).expanduser().resolve() / RECOVERY_DATABASE_RELATIVE_PATH


def _utc_iso(value: datetime) -> str:
    """将时间统一序列化为带时区的 ISO-8601 文本。"""

    normalized = value
    if normalized.tzinfo is None:
        normalized = normalized.replace(tzinfo=timezone.utc)
    return normalized.astimezone(timezone.utc).isoformat()


def _parse_datetime(value: str) -> datetime:
    """将数据库中的时间文本恢复为带时区的 datetime。"""

    parsed = datetime.fromisoformat(value)
    return (
        parsed.replace(tzinfo=timezone.utc)
        if parsed.tzinfo is None
        else parsed
    )


@asynccontextmanager
async def _connection(workspace: str | Path) -> AsyncIterator[aiosqlite.Connection]:
    """打开短生命周期连接并设置恢复库所需的 SQLite 参数。"""

    path = execution_recovery_db_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = await aiosqlite.connect(path)
    try:
        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute("PRAGMA foreign_keys=ON")
        await connection.execute("PRAGMA busy_timeout=5000")
        yield connection
        await connection.commit()
    except BaseException:
        await connection.rollback()
        raise
    finally:
        await connection.close()


@asynccontextmanager
async def _connection_after_initialize(
    workspace: str | Path,
) -> AsyncIterator[aiosqlite.Connection]:
    """初始化当前恢复库后返回一个可执行普通事务的短连接。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        yield connection


async def initialize_execution_recovery_store(workspace: str | Path) -> None:
    """创建恢复库表，并把旧 v8 RecoveryAttempt 原地收敛到 schema v9。"""

    async with _connection(workspace) as connection:
        await connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS recovery_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS execution_records (
                run_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                workspace TEXT NOT NULL,
                project_id TEXT,
                execution_kind TEXT NOT NULL,
                workflow_scope TEXT,
                first_node TEXT NOT NULL,
                current_node TEXT,
                status TEXT NOT NULL,
                last_recovery_point_id TEXT, -- legacy unused column
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                ended_at TEXT,
                owner_session_id TEXT,
                failure_json TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_execution_records_thread
                ON execution_records(thread_id);
            CREATE INDEX IF NOT EXISTS idx_execution_records_status
                ON execution_records(status);
            CREATE INDEX IF NOT EXISTS idx_execution_records_updated
                ON execution_records(updated_at);

            CREATE TABLE IF NOT EXISTS execution_leases (
                run_id TEXT PRIMARY KEY,
                owner_backend_instance_id TEXT NOT NULL,
                owner_pid INTEGER NOT NULL,
                status TEXT NOT NULL,
                acquired_at TEXT NOT NULL,
                heartbeat_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                released_at TEXT,
                FOREIGN KEY(run_id)
                    REFERENCES execution_records(run_id)
                    ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_execution_leases_status
                ON execution_leases(status);
            CREATE INDEX IF NOT EXISTS idx_execution_leases_expires
                ON execution_leases(expires_at);
            CREATE INDEX IF NOT EXISTS idx_execution_leases_owner
                ON execution_leases(owner_backend_instance_id);

            CREATE TABLE IF NOT EXISTS node_entry_boundaries (
                boundary_id TEXT PRIMARY KEY,
                source_run_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                target_node TEXT NOT NULL,
                checkpoint_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL DEFAULT '',
                lifecycle_revision INTEGER,
                workspace_revision TEXT,
                workspace_snapshot_hash TEXT,
                captured_at TEXT NOT NULL,
                UNIQUE(source_run_id, thread_id, target_node, checkpoint_id, checkpoint_ns)
            );

            CREATE INDEX IF NOT EXISTS idx_node_entry_boundaries_source_target
                ON node_entry_boundaries(source_run_id, target_node, captured_at);
            CREATE INDEX IF NOT EXISTS idx_node_entry_boundaries_checkpoint
                ON node_entry_boundaries(thread_id, checkpoint_ns, checkpoint_id);

            CREATE TABLE IF NOT EXISTS recovery_attempts (
                new_run_id TEXT PRIMARY KEY,
                source_run_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                source_checkpoint_id TEXT,
                source_checkpoint_ns TEXT NOT NULL DEFAULT '',
                source_lifecycle_revision INTEGER,
                lifecycle_ownership_mode TEXT NOT NULL DEFAULT 'source_owned',
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                handed_off_at TEXT,
                started_at TEXT,
                failed_at TEXT,
                failure_code TEXT,
                source_status TEXT NOT NULL,
                source_failure_sha256 TEXT,
                FOREIGN KEY(source_run_id)
                    REFERENCES execution_records(run_id),
                FOREIGN KEY(new_run_id)
                    REFERENCES execution_records(run_id)
            );

            CREATE INDEX IF NOT EXISTS idx_recovery_attempts_source
                ON recovery_attempts(source_run_id);
            CREATE INDEX IF NOT EXISTS idx_recovery_attempts_status
                ON recovery_attempts(status);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_recovery_attempts_active_source
                ON recovery_attempts(source_run_id)
                WHERE status IN ('preparing', 'handed_off', 'finalizing', 'started');
            """
        )
        columns_cursor = await connection.execute("PRAGMA table_info(execution_records)")
        columns = await columns_cursor.fetchall()
        if not any(str(column[1]) == "owner_session_id" for column in columns):
            await connection.execute(
                "ALTER TABLE execution_records ADD COLUMN owner_session_id TEXT"
            )
        if not any(str(column[1]) == "failure_json" for column in columns):
            await connection.execute(
                "ALTER TABLE execution_records ADD COLUMN failure_json TEXT"
            )
        attempts_columns_cursor = await connection.execute("PRAGMA table_info(recovery_attempts)")
        attempts_columns = await attempts_columns_cursor.fetchall()
        attempt_column_names = {str(column[1]) for column in attempts_columns}
        if attempt_column_names != set(_RECOVERY_ATTEMPT_COLUMNS):
            await _migrate_recovery_attempts_v9(
                connection,
                existing_columns=attempt_column_names,
            )
        await connection.execute("DROP TABLE IF EXISTS recovery_points")
        await connection.execute(
            """
            INSERT INTO recovery_meta(key, value)
            VALUES('schema_version', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (RECOVERY_SCHEMA_VERSION,),
        )


async def _migrate_recovery_attempts_v9(
    connection: aiosqlite.Connection,
    *,
    existing_columns: set[str],
) -> None:
    """把旧 attempt 策略行解释一次，并以 fail-closed 状态写入 v9 edge。"""

    def old_column(name: str, fallback: str, *, alias: str = "a") -> str:
        """为旧表生成安全的固定列表达式。"""

        return f"{alias}.{name}" if name in existing_columns else fallback

    strategy = old_column("strategy", "'unsupported'")
    authority_kind = old_column("source_authority_kind", "'unsupported'")
    checkpoint_id = old_column("source_checkpoint_id", "NULL")
    checkpoint_ns = old_column("source_checkpoint_ns", "''")
    compatible = (
        f"({strategy} = 'native_checkpoint' "
        f"AND {authority_kind} = 'checkpoint' "
        f"AND NULLIF({checkpoint_id}, '') IS NOT NULL "
        f"AND COALESCE({checkpoint_ns}, '') = '')"
    )
    active_incompatible = (
        f"(NOT {compatible} AND a.status IN "
        "('preparing', 'handed_off', 'finalizing'))"
    )
    migrated_at = _utc_iso(datetime.now(timezone.utc))

    await connection.execute("DROP INDEX IF EXISTS idx_recovery_attempts_source")
    await connection.execute("DROP INDEX IF EXISTS idx_recovery_attempts_status")
    await connection.execute("DROP INDEX IF EXISTS idx_recovery_attempts_active_source")
    await connection.execute("ALTER TABLE recovery_attempts RENAME TO recovery_attempts_v8")

    # 旧 active strategy 无法伪装成 checkpoint re-entry；按既有 prestart/finalization
    # 语义同步收口 child execution 与 lease，保证迁移后不会再触发 Graph 副作用。
    await connection.execute(
        f"""
        UPDATE execution_records
        SET status = CASE
                WHEN run_id IN (
                    SELECT new_run_id FROM recovery_attempts_v8 AS a
                    WHERE NOT {compatible} AND a.status = 'preparing'
                ) THEN 'failed'
                ELSE 'interrupted'
            END,
            updated_at = ?,
            ended_at = COALESCE(ended_at, ?),
            failure_json = CASE
                WHEN run_id IN (
                    SELECT new_run_id FROM recovery_attempts_v8 AS a
                    WHERE NOT {compatible} AND a.status = 'preparing'
                ) THEN NULL
                ELSE failure_json
            END
        WHERE status = 'running'
          AND run_id IN (
              SELECT new_run_id FROM recovery_attempts_v8 AS a
              WHERE {active_incompatible}
          )
        """,
        (migrated_at, migrated_at),
    )
    await connection.execute(
        f"""
        UPDATE execution_leases
        SET status = 'released', released_at = COALESCE(released_at, ?)
        WHERE status = 'active'
          AND run_id IN (
              SELECT new_run_id FROM recovery_attempts_v8 AS a
              WHERE {active_incompatible}
          )
        """,
        (migrated_at,),
    )
    await connection.execute(
        """
        CREATE TABLE recovery_attempts (
            new_run_id TEXT PRIMARY KEY,
            source_run_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            source_checkpoint_id TEXT,
            source_checkpoint_ns TEXT NOT NULL DEFAULT '',
            source_lifecycle_revision INTEGER,
            lifecycle_ownership_mode TEXT NOT NULL DEFAULT 'source_owned',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            handed_off_at TEXT,
            started_at TEXT,
            failed_at TEXT,
            failure_code TEXT,
            source_status TEXT NOT NULL,
            source_failure_sha256 TEXT,
            FOREIGN KEY(source_run_id)
                REFERENCES execution_records(run_id),
            FOREIGN KEY(new_run_id)
                REFERENCES execution_records(run_id)
        )
        """
    )
    await connection.execute(
        f"""
        INSERT INTO recovery_attempts({_recovery_attempt_select_columns()})
        SELECT
            a.new_run_id, a.source_run_id, a.thread_id,
            CASE
                WHEN COALESCE({checkpoint_ns}, '') = '' THEN {checkpoint_id}
                ELSE NULL
            END,
            '',
            {old_column('source_lifecycle_revision', 'NULL')},
            {old_column('lifecycle_ownership_mode', "'source_owned'")},
            CASE
                WHEN NOT {compatible} AND a.status = 'preparing'
                    THEN 'failed_prestart'
                WHEN NOT {compatible} AND a.status IN ('handed_off', 'finalizing')
                    THEN 'finalization_failed'
                ELSE a.status
            END,
            a.created_at,
            {old_column('handed_off_at', 'NULL')},
            {old_column('started_at', 'NULL')},
            CASE
                WHEN {active_incompatible} THEN COALESCE({old_column('failed_at', 'NULL')}, ?)
                ELSE {old_column('failed_at', 'NULL')}
            END,
            CASE
                WHEN {active_incompatible} THEN 'RECOVERY_STRATEGY_UNSUPPORTED'
                ELSE {old_column('failure_code', 'NULL')}
            END,
            COALESCE({old_column('source_status', 'NULL')}, source.status, 'interrupted'),
            {old_column('source_failure_sha256', 'NULL')}
        FROM recovery_attempts_v8 AS a
        LEFT JOIN execution_records AS source ON source.run_id = a.source_run_id
        """,
        (migrated_at,),
    )
    await connection.execute("DROP TABLE recovery_attempts_v8")
    await connection.execute(
        "CREATE INDEX idx_recovery_attempts_source ON recovery_attempts(source_run_id)"
    )
    await connection.execute(
        "CREATE INDEX idx_recovery_attempts_status ON recovery_attempts(status)"
    )
    await connection.execute(
        """
        CREATE UNIQUE INDEX idx_recovery_attempts_active_source
        ON recovery_attempts(source_run_id)
        WHERE status IN ('preparing', 'handed_off', 'finalizing', 'started')
        """
    )


async def insert_execution(
    record: DurableExecutionRecord,
) -> DurableExecutionRecord:
    """幂等插入一次执行记录，并保留已存在执行的运行现场。"""

    await initialize_execution_recovery_store(record.workspace)
    async with _connection(record.workspace) as connection:
        await connection.execute(
            """
            INSERT INTO execution_records(
                run_id, thread_id, workspace, project_id, execution_kind,
                workflow_scope, first_node, current_node, status,
                started_at, updated_at, ended_at, owner_session_id, failure_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id) DO NOTHING
            """,
            (
                record.run_id,
                record.thread_id,
                record.workspace,
                record.project_id,
                record.execution_kind,
                record.workflow_scope,
                record.first_node,
                record.current_node,
                record.status.value,
                _utc_iso(record.started_at),
                _utc_iso(record.updated_at),
                _utc_iso(record.ended_at) if record.ended_at else None,
                record.owner_session_id,
                _failure_json(record.failure),
            ),
        )
        row = await _fetch_execution_row(connection, record.run_id)
        if row is None:
            raise RuntimeError(f"无法读取刚写入的执行记录：{record.run_id}")
        return _execution_from_row(row)


async def claim_native_recovery_attempt(
    *,
    source: DurableExecutionRecord,
    plan: RecoveryPlan,
    new_run_id: str,
    owner_backend_instance_id: str,
    owner_pid: int,
    lease_ttl_seconds: float,
    created_at: datetime | None = None,
) -> tuple[DurableExecutionRecord, ExecutionLease, RecoveryAttempt]:
    """校验 checkpoint authority，并原子创建 Native Recovery child transaction。"""

    return await _claim_recovery_attempt(
        source=source,
        plan=plan,
        new_run_id=new_run_id,
        owner_backend_instance_id=owner_backend_instance_id,
        owner_pid=owner_pid,
        lease_ttl_seconds=lease_ttl_seconds,
        created_at=created_at,
    )


async def _claim_recovery_attempt(
    *,
    source: DurableExecutionRecord,
    plan: RecoveryPlan,
    new_run_id: str,
    owner_backend_instance_id: str,
    owner_pid: int,
    lease_ttl_seconds: float,
    created_at: datetime | None,
) -> tuple[DurableExecutionRecord, ExecutionLease, RecoveryAttempt]:
    """以 checkpoint authority 在一个 SQLite 写事务中统一 claim source、child、lease 和 attempt。"""

    from app.domain.execution_recovery import RecoveryExecutionError
    from app.services.execution_recovery_source_admission import assess_recovery_source

    if plan.source_run_id != source.run_id:
        raise RecoveryExecutionError(
            "RECOVERY_SOURCE_MISMATCH",
            "RecoveryPlan 与 source execution 不属于同一条运行记录。",
        )
    if (
        plan.thread_id != source.thread_id
        or not plan.checkpoint_id
        or plan.checkpoint_ns != ""
        or not plan.target_node
        or (
            source.status is DurableExecutionStatus.FAILED
            and plan.target_node != failed_reentry_target(source)
        )
    ):
        raise RecoveryExecutionError(
            "WORKFLOW_REENTRY_PLAN_INVALID",
            "RecoveryPlan 缺少合法的 root checkpoint transaction authority。",
        )
    if plan.reentry_reason is WorkflowReentryReason.BUSINESS_RETRY:
        from app.services.application_lifecycle import load_application_lifecycle

        lifecycle = load_application_lifecycle(source.workspace)
        execution = (
            lifecycle.active_executions.get(source.run_id)
            if lifecycle is not None
            else None
        )
        if (
            source.execution_kind != "workbench"
            or source.status is not DurableExecutionStatus.FAILED
            or source.failure is not None
            or execution is None
            or execution.status.value != "failed"
            or execution.thread_id != source.thread_id
            or execution.phase != source.current_node
            or execution.error is None
            or not execution.error.recoverable
        ):
            raise RecoveryExecutionError(
                "RECOVERY_SOURCE_NOT_ADMISSIBLE",
                "业务 FAILED 来源已失效，请刷新当前恢复状态。",
            )
    else:
        admission = assess_recovery_source(source)
        if not admission.admissible:
            raise RecoveryExecutionError(
                "RECOVERY_SOURCE_NOT_ADMISSIBLE",
                admission.reason_code,
            )
    now = created_at or datetime.now(timezone.utc)
    lease = ExecutionLease(
        run_id=new_run_id,
        owner_backend_instance_id=owner_backend_instance_id,
        owner_pid=owner_pid,
        status=ExecutionLeaseStatus.ACTIVE,
        acquired_at=now,
        heartbeat_at=now,
        expires_at=now + timedelta(seconds=lease_ttl_seconds),
    )
    record = DurableExecutionRecord(
        run_id=new_run_id,
        thread_id=source.thread_id,
        workspace=source.workspace,
        project_id=source.project_id,
        execution_kind=source.execution_kind,
        workflow_scope=source.workflow_scope,
        owner_session_id=source.owner_session_id,
        first_node=plan.target_node,
        current_node=plan.target_node,
        status=DurableExecutionStatus.RUNNING,
        started_at=now,
        updated_at=now,
    )
    attempt = RecoveryAttempt(
        source_run_id=source.run_id,
        new_run_id=new_run_id,
        thread_id=source.thread_id,
        source_lifecycle_revision=plan.lifecycle_revision,
        source_checkpoint_id=plan.checkpoint_id,
        source_checkpoint_ns=plan.checkpoint_ns,
        lifecycle_ownership_mode=plan.lifecycle_ownership_mode,
        status=RecoveryAttemptStatus.PREPARING,
        created_at=now,
        source_status=source.status,
        source_failure_sha256=execution_failure_sha256(source.failure),
    )
    await initialize_execution_recovery_store(source.workspace)
    async with _connection(source.workspace) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        source_row = await _fetch_execution_row(connection, source.run_id)
        if source_row is None:
            raise RecoveryExecutionError(
                "SOURCE_EXECUTION_NOT_FOUND",
                "source execution 不存在。",
            )
        if str(source_row[8]) != source.status.value:
            raise RecoveryExecutionError(
                "RECOVERY_SOURCE_CHANGED",
                "source execution 在 claim 前已经发生状态变化。",
            )
        persisted_source = _execution_from_row(source_row)
        if plan.reentry_reason is WorkflowReentryReason.BUSINESS_RETRY:
            if (
                persisted_source.execution_kind != "workbench"
                or persisted_source.status is not DurableExecutionStatus.FAILED
                or persisted_source.failure is not None
                # 多个内部节点可归到同一业务入口，但 claim 前真实失败位置仍不能漂移。
                or persisted_source.current_node != source.current_node
                or failed_reentry_target(persisted_source) != plan.target_node
            ):
                raise RecoveryExecutionError(
                    "RECOVERY_SOURCE_NOT_ADMISSIBLE",
                    "业务失败的持久化来源在 claim 前已变化。",
                )
        else:
            persisted_admission = assess_recovery_source(persisted_source)
            if not persisted_admission.admissible:
                raise RecoveryExecutionError(
                    "RECOVERY_SOURCE_NOT_ADMISSIBLE",
                    persisted_admission.reason_code,
                )
        if execution_failure_sha256(persisted_source.failure) != execution_failure_sha256(
            source.failure
        ):
            raise RecoveryExecutionError(
                "RECOVERY_SOURCE_CHANGED",
                "source execution 的 failure evidence 在 claim 前已经发生变化。",
            )
        existing_row = await _fetch_execution_row(connection, new_run_id)
        if existing_row is not None:
            raise _run_id_conflict_from_row(existing_row)
        try:
            await connection.execute(
                """
                INSERT INTO execution_records(
                    run_id, thread_id, workspace, project_id, execution_kind,
                    workflow_scope, first_node, current_node, status,
                    started_at, updated_at, ended_at, owner_session_id, failure_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_id,
                    record.thread_id,
                    record.workspace,
                    record.project_id,
                    record.execution_kind,
                    record.workflow_scope,
                    record.first_node,
                    record.current_node,
                    record.status.value,
                    _utc_iso(record.started_at),
                    _utc_iso(record.updated_at),
                    None,
                    record.owner_session_id,
                    _failure_json(record.failure),
                ),
            )
            await connection.execute(
                """
                INSERT INTO execution_leases(
                    run_id, owner_backend_instance_id, owner_pid, status,
                    acquired_at, heartbeat_at, expires_at, released_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lease.run_id,
                    lease.owner_backend_instance_id,
                    lease.owner_pid,
                    lease.status.value,
                    _utc_iso(lease.acquired_at),
                    _utc_iso(lease.heartbeat_at),
                    _utc_iso(lease.expires_at),
                    None,
                ),
            )
            await connection.execute(
                """
                INSERT INTO recovery_attempts(
                    new_run_id, source_run_id, thread_id,
                    source_checkpoint_id, source_checkpoint_ns,
                    source_lifecycle_revision, lifecycle_ownership_mode,
                    status, created_at, handed_off_at, started_at, failed_at,
                    failure_code, source_status, source_failure_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt.new_run_id,
                    attempt.source_run_id,
                    attempt.thread_id,
                    attempt.source_checkpoint_id,
                    attempt.source_checkpoint_ns,
                    attempt.source_lifecycle_revision,
                    attempt.lifecycle_ownership_mode.value,
                    attempt.status.value,
                    _utc_iso(attempt.created_at),
                    None,
                    None,
                    None,
                    None,
                    attempt.source_status.value,
                    attempt.source_failure_sha256,
                ),
            )
        except aiosqlite.IntegrityError as exc:
            active = await _fetch_active_attempt_row(connection, source.run_id)
            if active is not None:
                raise RecoveryAttemptAlreadyClaimedError(
                    source_run_id=source.run_id,
                    active_run_id=str(active[0]),
                ) from None
            existing_row = await _fetch_execution_row(connection, new_run_id)
            if existing_row is not None:
                raise _run_id_conflict_from_row(existing_row) from None
            raise exc
        return record, lease, attempt


async def get_recovery_attempt(
    workspace: str | Path,
    new_run_id: str,
) -> RecoveryAttempt | None:
    """读取一次恢复 child 对应的 lineage 记录。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        row = await _fetch_recovery_attempt_row(connection, new_run_id)
        return _recovery_attempt_from_row(row) if row is not None else None


async def list_recovery_attempts_from_source(
    workspace: str | Path,
    source_run_id: str,
) -> list[RecoveryAttempt]:
    """按创建时间读取 source execution 的全部恢复分支。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            f"""
            SELECT {_recovery_attempt_select_columns()}
            FROM recovery_attempts
            WHERE source_run_id = ?
            ORDER BY created_at ASC, new_run_id ASC
            """,
            (source_run_id,),
        )
        rows = await cursor.fetchall()
    return [_recovery_attempt_from_row(row) for row in rows]


async def update_recovery_attempt(
    *,
    workspace: str | Path,
    new_run_id: str,
    status: RecoveryAttemptStatus,
    failure_code: str | None = None,
    updated_at: datetime | None = None,
) -> RecoveryAttempt | None:
    """以持久化状态机约束更新 RecoveryAttempt，并返回最新 lineage。"""

    now = updated_at or datetime.now(timezone.utc)
    async with _connection_after_initialize(workspace) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        current = await _fetch_recovery_attempt_row(connection, new_run_id)
        if current is None:
            return None
        current_attempt = _recovery_attempt_from_row(current)
        if current_attempt.status is status:
            return current_attempt
        allowed_transitions = {
            RecoveryAttemptStatus.PREPARING: {
                RecoveryAttemptStatus.HANDED_OFF,
                RecoveryAttemptStatus.FAILED_PRESTART,
            },
            RecoveryAttemptStatus.HANDED_OFF: {
                RecoveryAttemptStatus.FINALIZING,
            },
            RecoveryAttemptStatus.FINALIZING: {
                RecoveryAttemptStatus.STARTED,
                RecoveryAttemptStatus.FINALIZATION_FAILED,
            },
            RecoveryAttemptStatus.STARTED: set(),
            RecoveryAttemptStatus.FAILED_PRESTART: set(),
            RecoveryAttemptStatus.FINALIZATION_FAILED: set(),
        }
        if status not in allowed_transitions[current_attempt.status]:
            raise RecoveryExecutionError(
                "RECOVERY_ATTEMPT_INVALID_TRANSITION",
                "RecoveryAttempt 状态不能倒退或跳过 finalization claim。",
            )
        updates = {
            "status": status.value,
            "handed_off_at": (
                _utc_iso(now)
                if status
                in {
                    RecoveryAttemptStatus.HANDED_OFF,
                    RecoveryAttemptStatus.FINALIZING,
                    RecoveryAttemptStatus.STARTED,
                    RecoveryAttemptStatus.FINALIZATION_FAILED,
                }
                else current_attempt.handed_off_at
            ),
            "started_at": (
                _utc_iso(now)
                if status is RecoveryAttemptStatus.STARTED
                else current_attempt.started_at
            ),
            "failed_at": (
                _utc_iso(now)
                if status
                in {
                    RecoveryAttemptStatus.FAILED_PRESTART,
                    RecoveryAttemptStatus.FINALIZATION_FAILED,
                }
                else current_attempt.failed_at
            ),
            "failure_code": failure_code or current_attempt.failure_code,
        }
        await connection.execute(
            """
            UPDATE recovery_attempts
            SET status = ?, handed_off_at = ?, started_at = ?, failed_at = ?,
                failure_code = ?
            WHERE new_run_id = ?
            """,
            (
                updates["status"], updates["handed_off_at"],
                updates["started_at"], updates["failed_at"],
                updates["failure_code"], new_run_id,
            ),
        )
        row = await _fetch_recovery_attempt_row(connection, new_run_id)
        return _recovery_attempt_from_row(row) if row is not None else None


async def claim_recovery_finalization(
    *,
    workspace: str | Path,
    new_run_id: str,
    new_owner_backend_instance_id: str,
    new_owner_pid: int,
    lease_ttl_seconds: float,
    claim_at: datetime | None = None,
) -> tuple[RecoveryAttempt, ExecutionLease]:
    """在同一 SQLite 写事务中独占 finalization 权并接管 child lease。"""

    moment = claim_at or datetime.now(timezone.utc)
    expires_at = moment + timedelta(seconds=lease_ttl_seconds)
    async with _connection_after_initialize(workspace) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        attempt_row = await _fetch_recovery_attempt_row(connection, new_run_id)
        if attempt_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_ATTEMPT_NOT_FOUND",
                "RecoveryAttempt 不存在。",
            )
        attempt = _recovery_attempt_from_row(attempt_row)
        if attempt.status is RecoveryAttemptStatus.STARTED:
            raise RecoveryExecutionError(
                "RECOVERY_ATTEMPT_ALREADY_STARTED",
                "RecoveryAttempt 已经进入 Graph replay，不能再次 finalization。",
            )
        if attempt.status is RecoveryAttemptStatus.FINALIZATION_FAILED:
            raise RecoveryExecutionError(
                "RECOVERY_FINALIZATION_FAILED",
                "RecoveryAttempt 的 finalization 已失败，不能回到 source 重放。",
            )
        if attempt.status not in {
            RecoveryAttemptStatus.HANDED_OFF,
            RecoveryAttemptStatus.FINALIZING,
        }:
            raise RecoveryExecutionError(
                "RECOVERY_ATTEMPT_STATUS_MISMATCH",
                "只有 HANDED_OFF 或可接管的 FINALIZING attempt 才能 finalization。",
            )

        execution_row = await _fetch_execution_row(connection, new_run_id)
        if execution_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_EXECUTION_NOT_FOUND",
                "finalization 的 child execution 不存在。",
            )
        if str(execution_row[8]) != DurableExecutionStatus.RUNNING.value:
            raise RecoveryExecutionError(
                "RECOVERY_EXECUTION_NOT_RUNNING",
                "只有 RUNNING child execution 才能 finalization。",
            )
        lease_row = await _fetch_execution_lease_row(connection, new_run_id)
        if lease_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_LEASE_MISSING",
                "finalization 的 child lease 不存在。",
            )
        lease = _execution_lease_from_row(lease_row)
        if (
            attempt.status is RecoveryAttemptStatus.FINALIZING
            and lease.status is ExecutionLeaseStatus.ACTIVE
            and lease.expires_at > moment
        ):
            raise RecoveryExecutionError(
                "RECOVERY_FINALIZATION_ALREADY_CLAIMED",
                "RecoveryAttempt 的 finalization 已由其他 Backend 独占。",
            )

        if attempt.status is RecoveryAttemptStatus.HANDED_OFF:
            status_cursor = await connection.execute(
                """
                UPDATE recovery_attempts
                SET status = ?, handed_off_at = COALESCE(handed_off_at, ?)
                WHERE new_run_id = ? AND status = ?
                """,
                (
                    RecoveryAttemptStatus.FINALIZING.value,
                    _utc_iso(moment),
                    new_run_id,
                    attempt.status.value,
                ),
            )
            if status_cursor.rowcount != 1:
                raise RecoveryExecutionError(
                    "RECOVERY_FINALIZATION_ALREADY_CLAIMED",
                    "RecoveryAttempt 的 finalization claim 已被其他请求获得。",
                )
        cursor = await connection.execute(
            f"""
            UPDATE execution_leases
            SET owner_backend_instance_id = ?, owner_pid = ?, status = ?,
                heartbeat_at = ?, expires_at = ?, released_at = NULL
            WHERE run_id = ?
            """,
            (
                new_owner_backend_instance_id,
                new_owner_pid,
                ExecutionLeaseStatus.ACTIVE.value,
                _utc_iso(moment),
                _utc_iso(expires_at),
                new_run_id,
            ),
        )
        if cursor.rowcount != 1:
            raise RecoveryExecutionError(
                "RECOVERY_LEASE_MISSING",
                "finalization 的 child lease 无法接管。",
            )
        updated_attempt_row = await _fetch_recovery_attempt_row(connection, new_run_id)
        updated_lease_row = await _fetch_execution_lease_row(connection, new_run_id)
        if updated_attempt_row is None or updated_lease_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_FINALIZATION_CLAIM_FAILED",
                "finalization claim 写入后无法读取完整 owner。",
            )
        return (
            _recovery_attempt_from_row(updated_attempt_row),
            _execution_lease_from_row(updated_lease_row),
        )


async def fail_recovery_attempt_prestart(
    *,
    workspace: str | Path,
    new_run_id: str,
    failure_code: str,
    failed_at: datetime | None = None,
) -> RecoveryAttempt | None:
    """把尚未 handoff 的 child 收口为 FAILED_PRESTART 并释放其 lease。"""

    attempt = await get_recovery_attempt(workspace, new_run_id)
    if attempt is None:
        return None
    if attempt.status is not RecoveryAttemptStatus.PREPARING:
        return attempt
    moment = failed_at or datetime.now(timezone.utc)
    execution = await get_execution(workspace, new_run_id)
    lease = await get_execution_lease(workspace, new_run_id)
    if execution is not None and lease is not None:
        await finish_execution_and_release_lease(
            workspace=workspace,
            run_id=new_run_id,
            status=DurableExecutionStatus.FAILED,
            owner_backend_instance_id=lease.owner_backend_instance_id,
            ended_at=moment,
        )
    return await update_recovery_attempt(
        workspace=workspace,
        new_run_id=new_run_id,
        status=RecoveryAttemptStatus.FAILED_PRESTART,
        failure_code=failure_code,
        updated_at=moment,
    )


async def insert_execution_with_lease(
    *,
    record: DurableExecutionRecord,
    lease: ExecutionLease,
) -> DurableExecutionRecord:
    """在一个 SQLite 事务中原子创建 ExecutionRecord 和 ACTIVE lease。"""

    if record.run_id != lease.run_id:
        raise ValueError("ExecutionRecord 与 ExecutionLease 的 runId 必须一致。")
    if record.status is not DurableExecutionStatus.RUNNING:
        raise ValueError("只能为 RUNNING Execution 创建 lease。")
    if lease.status is not ExecutionLeaseStatus.ACTIVE:
        raise ValueError("新建 Execution 的 lease 必须为 ACTIVE。")
    await initialize_execution_recovery_store(record.workspace)
    async with _connection(record.workspace) as connection:
        # 用写事务把冲突读取和两张表的创建锁在一起，避免 preflight 后的并发窗口。
        await connection.execute("BEGIN IMMEDIATE")
        existing_row = await _fetch_execution_row(connection, record.run_id)
        if existing_row is not None:
            raise _run_id_conflict_from_row(existing_row)
        try:
            await connection.execute(
                """
                INSERT INTO execution_records(
                    run_id, thread_id, workspace, project_id, execution_kind,
                    workflow_scope, first_node, current_node, status,
                    started_at, updated_at, ended_at, owner_session_id, failure_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.run_id,
                    record.thread_id,
                    record.workspace,
                    record.project_id,
                    record.execution_kind,
                    record.workflow_scope,
                    record.first_node,
                    record.current_node,
                    record.status.value,
                    _utc_iso(record.started_at),
                    _utc_iso(record.updated_at),
                    _utc_iso(record.ended_at) if record.ended_at else None,
                    record.owner_session_id,
                    _failure_json(record.failure),
                ),
            )
        except aiosqlite.IntegrityError:
            # 处理其他连接已经先提交的同一 runId，并把冲突统一提升为结构化异常。
            existing_row = await _fetch_execution_row(connection, record.run_id)
            if existing_row is not None:
                raise _run_id_conflict_from_row(existing_row) from None
            raise
        await connection.execute(
            """
            INSERT INTO execution_leases(
                run_id, owner_backend_instance_id, owner_pid, status,
                acquired_at, heartbeat_at, expires_at, released_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lease.run_id,
                lease.owner_backend_instance_id,
                lease.owner_pid,
                lease.status.value,
                _utc_iso(lease.acquired_at),
                _utc_iso(lease.heartbeat_at),
                _utc_iso(lease.expires_at),
                _utc_iso(lease.released_at) if lease.released_at else None,
            ),
        )
        row = await _fetch_execution_row(connection, record.run_id)
        if row is None:
            raise RuntimeError(f"无法读取刚写入的执行记录：{record.run_id}")
        return _execution_from_row(row)


def _run_id_conflict_from_row(
    row: tuple[object, ...],
) -> DurableExecutionRunConflictError:
    """把已存在的 execution 行转换为稳定的 runId 冲突异常。"""

    return DurableExecutionRunConflictError(
        run_id=str(row[0]),
        existing_status=str(row[8]),
        existing_thread_id=str(row[1]),
    )


async def get_execution_lease(
    workspace: str | Path,
    run_id: str,
) -> ExecutionLease | None:
    """读取指定执行的持久化租约。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        row = await _fetch_execution_lease_row(connection, run_id)
        return _execution_lease_from_row(row) if row is not None else None


async def takeover_pre_runtime_recovery_lease(
    *,
    workspace: str | Path,
    new_run_id: str,
    expected_attempt_status: set[RecoveryAttemptStatus],
    new_owner_backend_instance_id: str,
    new_owner_pid: int,
    lease_ttl_seconds: float,
    takeover_at: datetime | None = None,
) -> ExecutionLease:
    """在 Graph 启动前原子接管 PREPARING/HANDED_OFF child 的执行租约。"""

    moment = takeover_at or datetime.now(timezone.utc)
    expires_at = moment + timedelta(seconds=lease_ttl_seconds)
    expected_values = {status.value for status in expected_attempt_status}
    async with _connection_after_initialize(workspace) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        attempt_row = await _fetch_recovery_attempt_row(connection, new_run_id)
        if attempt_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_ATTEMPT_NOT_FOUND",
                "pre-runtime recovery attempt 不存在。",
            )
        attempt_status = _recovery_attempt_from_row(attempt_row).status
        if attempt_status is RecoveryAttemptStatus.STARTED:
            raise RecoveryExecutionError(
                "RECOVERY_ATTEMPT_ALREADY_STARTED",
                "RecoveryAttempt 已经进入 Graph replay，不能进行 pre-runtime takeover。",
            )
        if attempt_status.value not in expected_values:
            raise RecoveryExecutionError(
                "RECOVERY_ATTEMPT_STATUS_MISMATCH",
                "RecoveryAttempt 当前状态不允许进行 pre-runtime takeover。",
            )
        execution_row = await _fetch_execution_row(connection, new_run_id)
        if execution_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_EXECUTION_NOT_FOUND",
                "pre-runtime recovery 的 child execution 不存在。",
            )
        if str(execution_row[8]) != DurableExecutionStatus.RUNNING.value:
            raise RecoveryExecutionError(
                "RECOVERY_EXECUTION_NOT_RUNNING",
                "只有仍处于 RUNNING 的 pre-runtime child 才能被接管。",
            )
        lease_row = await _fetch_execution_lease_row(connection, new_run_id)
        if lease_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_LEASE_MISSING",
                "pre-runtime recovery 缺少 child lease。",
            )
        cursor = await connection.execute(
            """
            UPDATE execution_leases
            SET owner_backend_instance_id = ?, owner_pid = ?, status = ?,
                heartbeat_at = ?, expires_at = ?, released_at = NULL
            WHERE run_id = ?
            """,
            (
                new_owner_backend_instance_id,
                new_owner_pid,
                ExecutionLeaseStatus.ACTIVE.value,
                _utc_iso(moment),
                _utc_iso(expires_at),
                new_run_id,
            ),
        )
        if cursor.rowcount != 1:
            raise RecoveryExecutionError(
                "RECOVERY_LEASE_MISSING",
                "pre-runtime recovery 的 child lease 无法接管。",
            )
        updated_lease_row = await _fetch_execution_lease_row(connection, new_run_id)
        if updated_lease_row is None:
            raise RecoveryExecutionError(
                "RECOVERY_LEASE_MISSING",
                "pre-runtime recovery 的 child lease 无法读取。",
            )
        return _execution_lease_from_row(updated_lease_row)


async def renew_execution_lease(
    *,
    workspace: str | Path,
    run_id: str,
    owner_backend_instance_id: str,
    heartbeat_at: datetime,
    expires_at: datetime,
) -> bool:
    """仅为仍处于 RUNNING/ACTIVE 且属于当前 Backend 的执行续租。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            """
            UPDATE execution_leases
            SET heartbeat_at = ?, expires_at = ?
            WHERE run_id = ?
              AND owner_backend_instance_id = ?
              AND status = ?
              AND EXISTS (
                  SELECT 1 FROM execution_records
                  WHERE execution_records.run_id = execution_leases.run_id
                    AND execution_records.status = ?
              )
            """,
            (
                _utc_iso(heartbeat_at),
                _utc_iso(expires_at),
                run_id,
                owner_backend_instance_id,
                ExecutionLeaseStatus.ACTIVE.value,
                DurableExecutionStatus.RUNNING.value,
            ),
        )
        return cursor.rowcount == 1


async def finish_execution_and_release_lease(
    *,
    workspace: str | Path,
    run_id: str,
    status: DurableExecutionStatus,
    owner_backend_instance_id: str,
    ended_at: datetime,
    failure: ExecutionFailureEvidence | None = None,
) -> bool:
    """原子写入终态并释放当前 Backend 持有的 ACTIVE lease。"""

    await initialize_execution_recovery_store(workspace)
    ended_at_text = _utc_iso(ended_at)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            """
            UPDATE execution_records
            SET status = ?, updated_at = ?, ended_at = COALESCE(ended_at, ?),
                failure_json = ?
            WHERE run_id = ?
              AND status = ?
            """,
            (
                status.value,
                ended_at_text,
                ended_at_text,
                _failure_json(failure),
                run_id,
                DurableExecutionStatus.RUNNING.value,
            ),
        )
        if cursor.rowcount != 1:
            return False
        await connection.execute(
            """
            UPDATE execution_leases
            SET status = ?, released_at = COALESCE(released_at, ?)
            WHERE run_id = ?
              AND owner_backend_instance_id = ?
              AND status = ?
            """,
            (
                ExecutionLeaseStatus.RELEASED.value,
                ended_at_text,
                run_id,
                owner_backend_instance_id,
                ExecutionLeaseStatus.ACTIVE.value,
            ),
        )
        return True


async def list_running_executions_with_leases(
    workspace: str | Path,
) -> list[tuple[DurableExecutionRecord, ExecutionLease | None]]:
    """读取工作区全部 RUNNING 执行及其可选 lease，供恢复扫描器判断。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            f"""
            SELECT
                e.run_id, e.thread_id, e.workspace, e.project_id,
                e.execution_kind, e.workflow_scope, e.first_node,
                e.current_node, e.status, NULL AS last_recovery_point_id,
                e.started_at, e.updated_at, e.ended_at, e.owner_session_id,
                e.failure_json,
                l.run_id, l.owner_backend_instance_id, l.owner_pid,
                l.status, l.acquired_at, l.heartbeat_at, l.expires_at,
                l.released_at
            FROM execution_records AS e
            LEFT JOIN execution_leases AS l ON l.run_id = e.run_id
            WHERE e.status = ?
            ORDER BY e.started_at ASC, e.run_id ASC
            """,
            (DurableExecutionStatus.RUNNING.value,),
        )
        rows = await cursor.fetchall()
    return [
        (
            _execution_from_row(row[:EXECUTION_ROW_WIDTH]),
            _execution_lease_from_row(row[EXECUTION_ROW_WIDTH:])
            if row[EXECUTION_ROW_WIDTH] is not None
            else None,
        )
        for row in rows
    ]


async def mark_execution_interrupted(
    *,
    workspace: str | Path,
    run_id: str,
    interrupted_at: datetime,
) -> DurableExecutionRecord | None:
    """以 RUNNING 条件保护地将执行标记为 INTERRUPTED 并使 lease 过期。"""

    await initialize_execution_recovery_store(workspace)
    interrupted_at_text = _utc_iso(interrupted_at)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            """
            UPDATE execution_records
            SET status = ?, updated_at = ?, ended_at = COALESCE(ended_at, ?)
            WHERE run_id = ?
              AND status = ?
            """,
            (
                DurableExecutionStatus.INTERRUPTED.value,
                interrupted_at_text,
                interrupted_at_text,
                run_id,
                DurableExecutionStatus.RUNNING.value,
            ),
        )
        if cursor.rowcount != 1:
            return None
        await connection.execute(
            """
            UPDATE execution_leases
            SET status = ?
            WHERE run_id = ?
              AND status = ?
            """,
            (
                ExecutionLeaseStatus.EXPIRED.value,
                run_id,
                ExecutionLeaseStatus.ACTIVE.value,
            ),
        )
        row = await _fetch_execution_row(connection, run_id)
        return _execution_from_row(row) if row is not None else None


async def reconcile_interrupted_execution_status(
    *,
    workspace: str | Path,
    run_id: str,
    status: DurableExecutionStatus,
) -> DurableExecutionRecord | None:
    """按 Graph 已提交终态收敛 INTERRUPTED execution，并释放残留 lease。"""

    if status not in {
        DurableExecutionStatus.COMPLETED,
        DurableExecutionStatus.AWAITING_USER,
        DurableExecutionStatus.FAILED,
        DurableExecutionStatus.CANCELLED,
        DurableExecutionStatus.STOPPED,
    }:
        raise ValueError(
            "INTERRUPTED 只能对账为 COMPLETED、AWAITING_USER、FAILED、CANCELLED 或 STOPPED。"
        )
    await initialize_execution_recovery_store(workspace)
    now = datetime.now(timezone.utc)
    now_text = _utc_iso(now)
    ended_at_expression = (
        "COALESCE(ended_at, ?)"
        if status is not DurableExecutionStatus.AWAITING_USER
        else "NULL"
    )
    status_parameters = (
        (status.value, now_text, now_text, run_id, DurableExecutionStatus.INTERRUPTED.value)
        if status is not DurableExecutionStatus.AWAITING_USER
        else (status.value, now_text, run_id, DurableExecutionStatus.INTERRUPTED.value)
    )
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            f"""
            UPDATE execution_records
            SET status = ?, updated_at = ?, ended_at = {ended_at_expression}
            WHERE run_id = ? AND status = ?
            """,
            status_parameters,
        )
        if cursor.rowcount != 1:
            row = await _fetch_execution_row(connection, run_id)
            if row is None or str(row[8]) != status.value:
                return None
            return _execution_from_row(row)
        await connection.execute(
            """
            UPDATE execution_leases
            SET status = ?, released_at = COALESCE(released_at, ?)
            WHERE run_id = ? AND status = ?
            """,
            (
                ExecutionLeaseStatus.RELEASED.value,
                now_text,
                run_id,
                ExecutionLeaseStatus.ACTIVE.value,
            ),
        )
        row = await _fetch_execution_row(connection, run_id)
        if row is None or str(row[8]) != status.value:
            return None
        return _execution_from_row(row)


async def reconcile_orphaned_executions(
    *,
    workspace: str | Path,
    current_backend_instance_id: str,
    locally_active_run_ids: set[str],
    now: datetime,
    lease_ttl_seconds: float = 45.0,
) -> list[DurableExecutionRecord]:
    """按 lease 所有者、当前运行表和 TTL 修正孤儿执行，并返回新中断项。"""

    running = await _list_running_executions_with_leases_and_attempts(workspace)
    interrupted: list[DurableExecutionRecord] = []
    for record, lease, attempt_status in running:
        pre_runtime_recovery = (
            attempt_status in {
                RecoveryAttemptStatus.PREPARING,
                RecoveryAttemptStatus.HANDED_OFF,
                RecoveryAttemptStatus.FINALIZING,
            }
            and lease is not None
            and lease.status in {
                ExecutionLeaseStatus.ACTIVE,
                ExecutionLeaseStatus.EXPIRED,
            }
        )
        if pre_runtime_recovery:
            # PREPARING/HANDED_OFF/FINALIZING 是 P0.3B 的 durable pre-runtime transaction，
            # Graph 尚未 STARTED；必须留给 lineage reconciliation 做 takeover/fork，
            # 不能被普通 orphan scanner 提前改成 INTERRUPTED。
            continue
        should_interrupt = (
            lease is None
            or lease.status is not ExecutionLeaseStatus.ACTIVE
            or lease.owner_backend_instance_id != current_backend_instance_id
            or (
                record.run_id not in locally_active_run_ids
                and lease.expires_at <= now
            )
        )
        if should_interrupt:
            marked = await mark_execution_interrupted(
                workspace=workspace,
                run_id=record.run_id,
                interrupted_at=now,
            )
            if marked is not None:
                interrupted.append(marked)
            continue
        if record.run_id in locally_active_run_ids and lease is not None:
            await renew_execution_lease(
                workspace=workspace,
                run_id=record.run_id,
                owner_backend_instance_id=current_backend_instance_id,
                heartbeat_at=now,
                expires_at=now + timedelta(seconds=lease_ttl_seconds),
            )
    return interrupted


async def _list_running_executions_with_leases_and_attempts(
    workspace: str | Path,
) -> list[
    tuple[DurableExecutionRecord, ExecutionLease | None, RecoveryAttemptStatus | None]
]:
    """读取 RUNNING execution、lease 及其 lineage 阶段供 scanner 做有限豁免。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            f"""
            SELECT
                e.run_id, e.thread_id, e.workspace, e.project_id,
                e.execution_kind, e.workflow_scope, e.first_node,
                e.current_node, e.status, NULL AS last_recovery_point_id,
                e.started_at, e.updated_at, e.ended_at, e.owner_session_id,
                e.failure_json,
                l.run_id, l.owner_backend_instance_id, l.owner_pid,
                l.status, l.acquired_at, l.heartbeat_at, l.expires_at,
                l.released_at, {_recovery_attempt_select_columns('a')}
            FROM execution_records AS e
            LEFT JOIN execution_leases AS l ON l.run_id = e.run_id
            LEFT JOIN recovery_attempts AS a ON a.new_run_id = e.run_id
            WHERE e.status = ?
            ORDER BY e.started_at ASC, e.run_id ASC
            """,
            (DurableExecutionStatus.RUNNING.value,),
        )
        rows = await cursor.fetchall()
    return [
        (
            _execution_from_row(row[:EXECUTION_ROW_WIDTH]),
            _execution_lease_from_row(
                row[EXECUTION_ROW_WIDTH : EXECUTION_ROW_WIDTH + EXECUTION_LEASE_ROW_WIDTH]
            )
            if row[EXECUTION_ROW_WIDTH] is not None
            else None,
            _recovery_attempt_from_row(
                row[EXECUTION_ROW_WIDTH + EXECUTION_LEASE_ROW_WIDTH :]
            ).status
            if row[EXECUTION_ROW_WIDTH + EXECUTION_LEASE_ROW_WIDTH] is not None
            else None,
        )
        for row in rows
    ]


async def update_execution_node(
    *,
    workspace: str | Path,
    run_id: str,
    node_name: str,
) -> None:
    """更新执行当前节点，不改变业务生命周期状态。"""

    await initialize_execution_recovery_store(workspace)
    now = _utc_iso(datetime.now(timezone.utc))
    async with _connection(workspace) as connection:
        await connection.execute(
            """
            UPDATE execution_records
            SET current_node = ?, updated_at = ?
            WHERE run_id = ?
            """,
            (node_name, now, run_id),
        )


async def reconcile_execution_current_node(
    *,
    workspace: str | Path,
    run_id: str,
    authoritative_node: str,
) -> DurableExecutionRecord | None:
    """依据已验证的 Graph boundary 收敛仍在运行的 currentNode mirror。"""

    normalized_node = str(authoritative_node).strip()
    if not normalized_node:
        return None
    await initialize_execution_recovery_store(workspace)
    now = _utc_iso(datetime.now(timezone.utc))
    async with _connection(workspace) as connection:
        await connection.execute(
            """
            UPDATE execution_records
            SET current_node = ?, updated_at = ?
            WHERE run_id = ? AND status = ?
            """,
            (
                normalized_node,
                now,
                run_id,
                DurableExecutionStatus.RUNNING.value,
            ),
        )
        row = await _fetch_execution_row(connection, run_id)
        if row is None or str(row[0]) != run_id:
            return None
        if str(row[8]) != DurableExecutionStatus.RUNNING.value:
            return None
        return _execution_from_row(row)


async def update_execution_status(
    *,
    workspace: str | Path,
    run_id: str,
    status: DurableExecutionStatus,
    ended: bool = False,
) -> None:
    """更新恢复记录状态，离开失败态时清除失败证据，仅在明确结束时写入 ended_at。"""

    await initialize_execution_recovery_store(workspace)
    now = _utc_iso(datetime.now(timezone.utc))
    async with _connection(workspace) as connection:
        await connection.execute(
            """
            UPDATE execution_records
            SET status = ?, updated_at = ?, ended_at =
                CASE WHEN ? THEN COALESCE(ended_at, ?) ELSE ended_at END,
                failure_json = CASE WHEN ? = 'failed' THEN failure_json ELSE NULL END
            WHERE run_id = ?
            """,
            (status.value, now, int(ended), now if ended else None, status.value, run_id),
        )


async def insert_node_entry_boundary(
    *,
    workspace: str | Path,
    boundary: NodeEntryBoundary,
) -> NodeEntryBoundary:
    """幂等写入真实 Node Entry checkpoint 的轻量索引。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        await connection.execute(
            """
            INSERT INTO node_entry_boundaries(
                boundary_id, source_run_id, thread_id, target_node,
                checkpoint_id, checkpoint_ns, lifecycle_revision,
                workspace_revision, workspace_snapshot_hash, captured_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)
            ON CONFLICT(source_run_id, thread_id, target_node, checkpoint_id, checkpoint_ns)
            DO UPDATE SET
                boundary_id = excluded.boundary_id,
                captured_at = excluded.captured_at
            """,
            (
                boundary.boundary_id,
                boundary.source_run_id,
                boundary.thread_id,
                boundary.target_node,
                boundary.checkpoint_id,
                boundary.checkpoint_ns,
                _utc_iso(boundary.captured_at),
            ),
        )
        cursor = await connection.execute(
            """
            SELECT boundary_id, source_run_id, thread_id, target_node,
                   checkpoint_id, checkpoint_ns, captured_at
            FROM node_entry_boundaries
            WHERE source_run_id = ? AND thread_id = ? AND target_node = ?
              AND checkpoint_id = ? AND checkpoint_ns = ?
            """,
            (
                boundary.source_run_id,
                boundary.thread_id,
                boundary.target_node,
                boundary.checkpoint_id,
                boundary.checkpoint_ns,
            ),
        )
        row = await cursor.fetchone()
        if row is None:
            raise RuntimeError(f"无法读取刚写入的 Node Entry Boundary：{boundary.boundary_id}")
        return _node_entry_boundary_from_row(row)


async def get_node_entry_boundary(
    workspace: str | Path,
    *,
    source_run_id: str,
    thread_id: str,
    target_node: str,
) -> NodeEntryBoundary | None:
    """读取 source run 与 target Node 完全一致的最新 Entry Boundary。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            """
            SELECT boundary_id, source_run_id, thread_id, target_node,
                   checkpoint_id, checkpoint_ns, captured_at
            FROM node_entry_boundaries
            WHERE source_run_id = ? AND thread_id = ? AND target_node = ?
            ORDER BY captured_at DESC, boundary_id DESC
            LIMIT 1
            """,
            (source_run_id, thread_id, target_node),
        )
        row = await cursor.fetchone()
        return _node_entry_boundary_from_row(row) if row is not None else None


async def session_execution_threads(
    workspace: str, session_id: str, thread_ids: set[str],
) -> dict[str, str]:
    """按会话找到已退出生命周期的独立开发线程，并拒绝混用规划或其它会话的线程。"""

    if not execution_recovery_db_path(workspace).is_file():
        return {}
    async with _connection(workspace) as connection:
        runs: dict[str, str] = {}
        if session_id:
            async with connection.execute(
                """SELECT run_id, thread_id FROM execution_records
                   WHERE owner_session_id = ? AND execution_kind = 'workbench'""",
                (session_id,),
            ) as cursor:
                runs = dict(await cursor.fetchall())
        for thread_id in thread_ids | set(runs.values()):
            # 无会话的开发执行必须按线程精确查找，不能一次清空所有无归属运行。
            if not session_id:
                async with connection.execute(
                    """SELECT run_id, thread_id FROM execution_records
                       WHERE thread_id = ? AND execution_kind = 'workbench' AND owner_session_id IS NULL""",
                    (thread_id,),
                ) as cursor:
                    runs.update(await cursor.fetchall())
            async with connection.execute(
                """SELECT 1 FROM execution_records WHERE thread_id = ?
                   AND (execution_kind != 'workbench' OR
                        (owner_session_id IS NOT NULL AND owner_session_id != ?)) LIMIT 1""",
                (thread_id, session_id),
            ) as cursor:
                if await cursor.fetchone():
                    raise ValueError("该线程属于规划或其它会话，不能清理。")
    return runs


async def delete_session_execution_records(
    workspace: str, session_id: str, thread_ids: set[str],
) -> None:
    """仅在对应线程停止并清空 checkpoint 后，事务删除恢复入口、节点边界和执行记录。"""

    if not execution_recovery_db_path(workspace).is_file():
        return
    async with _connection(workspace) as connection:
        await connection.execute("BEGIN IMMEDIATE")
        for thread_id in thread_ids:
            # 恢复尝试同时引用源运行和新运行，须先移除；租约随运行记录级联删除。
            await connection.execute("DELETE FROM recovery_attempts WHERE thread_id = ?", (thread_id,))
            await connection.execute("DELETE FROM node_entry_boundaries WHERE thread_id = ?", (thread_id,))
            await connection.execute(
                """DELETE FROM execution_records WHERE thread_id = ? AND execution_kind = 'workbench'
                   AND (owner_session_id = ? OR owner_session_id IS NULL)""",
                (thread_id, session_id),
            )


async def get_execution(
    workspace: str | Path,
    run_id: str,
) -> DurableExecutionRecord | None:
    """读取指定执行记录，缺失时返回 None。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        row = await _fetch_execution_row(connection, run_id)
        return _execution_from_row(row) if row is not None else None


async def get_latest_execution_for_thread(
    workspace: str | Path,
    *,
    thread_id: str,
    execution_kind: str | None = None,
) -> DurableExecutionRecord | None:
    """按线程和可选执行类型读取最近一次 Durable Execution。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            """
            SELECT run_id, thread_id, workspace, project_id, execution_kind,
                   workflow_scope, first_node, current_node, status,
                   NULL AS last_recovery_point_id, started_at, updated_at, ended_at,
                   owner_session_id, failure_json
            FROM execution_records
            WHERE thread_id = ?
              AND (? IS NULL OR execution_kind = ?)
            ORDER BY started_at DESC, updated_at DESC, run_id DESC
            LIMIT 1
            """,
            (thread_id, execution_kind, execution_kind),
        )
        row = await cursor.fetchone()
        return _execution_from_row(row) if row is not None else None


async def list_executions_for_thread(
    workspace: str | Path,
    *,
    thread_id: str,
    execution_kind: str | None = None,
) -> list[DurableExecutionRecord]:
    """读取 thread 下全部 Durable Execution，供业务层计算 lineage。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            """
            SELECT run_id, thread_id, workspace, project_id, execution_kind,
                   workflow_scope, first_node, current_node, status,
                   NULL AS last_recovery_point_id, started_at, updated_at, ended_at,
                   owner_session_id, failure_json
            FROM execution_records
            WHERE thread_id = ?
              AND (? IS NULL OR execution_kind = ?)
            ORDER BY started_at ASC, updated_at ASC, run_id ASC
            """,
            (thread_id, execution_kind, execution_kind),
        )
        rows = await cursor.fetchall()
    return [_execution_from_row(row) for row in rows]


async def list_recovery_attempts_for_thread(
    workspace: str | Path,
    *,
    thread_id: str,
) -> list[RecoveryAttempt]:
    """读取 thread 下全部 RecoveryAttempt，保留分支事实交由 resolver 判断。"""

    await initialize_execution_recovery_store(workspace)
    async with _connection(workspace) as connection:
        cursor = await connection.execute(
            f"""
            SELECT {_recovery_attempt_select_columns()}
            FROM recovery_attempts
            WHERE thread_id = ?
            ORDER BY created_at ASC, new_run_id ASC
            """,
            (thread_id,),
        )
        rows = await cursor.fetchall()
    return [_recovery_attempt_from_row(row) for row in rows]


async def list_recovery_projection_candidates(
    workspace: str | Path,
    *,
    limit: int = 16,
    current_only: bool = False,
    owner_session_id: str | None = None,
    active_workbench_run_ids: set[str] | None = None,
) -> list[DurableExecutionRecord]:
    """入口先按会话和线程最新执行选取索引，再限制条数；显式恢复仍按原凭据定位。"""

    await initialize_execution_recovery_store(workspace)
    bounded_limit = max(1, min(int(limit), 128))
    # 已结束的其他工作台线程也不能挤占名额。仅拼接占位符，运行标识全部参数化。
    active_ids = tuple(active_workbench_run_ids or ())
    placeholders = ", ".join("?" for _ in active_ids) or "NULL"
    async with _connection(workspace) as connection:
        # 最新执行的排序和 get_latest_execution_for_thread 一致，完成或取消的新执行也能排除旧等待。
        # 无归属的独立规划由规划线程自己恢复，页面/API 工作台执行仍保留应用级占用校准。
        cursor = await connection.execute(
            f"""
            SELECT e.run_id, e.thread_id, e.workspace, e.project_id,
                   e.execution_kind, e.workflow_scope, e.first_node,
                   e.current_node, e.status, NULL AS last_recovery_point_id,
                   e.started_at, e.updated_at, e.ended_at, e.owner_session_id,
                   e.failure_json
            FROM execution_records AS e
            WHERE e.status IN (?, ?, ?, ?)
              AND (? IS NULL OR e.owner_session_id = ?)
              AND (? OR e.execution_kind != 'workbench' OR e.run_id IN ({placeholders}))
              AND (? = 0 OR (
                  (e.execution_kind = 'workbench' OR COALESCE(e.owner_session_id, '') != '')
                  AND e.run_id = (
                      SELECT latest.run_id FROM execution_records AS latest
                      WHERE latest.thread_id = e.thread_id
                        AND NOT EXISTS (
                            SELECT 1 FROM recovery_attempts AS child
                            WHERE child.new_run_id = latest.run_id AND child.status = ?
                        )
                      ORDER BY latest.started_at DESC, latest.updated_at DESC, latest.run_id DESC
                      LIMIT 1
                  )
              ))
              AND NOT EXISTS (
                  SELECT 1
                  FROM recovery_attempts AS a
                  WHERE a.source_run_id = e.run_id
                    AND a.status != ?
              )
            ORDER BY e.updated_at DESC, e.run_id DESC
            LIMIT ?
            """,
            (
                DurableExecutionStatus.INTERRUPTED.value,
                DurableExecutionStatus.FAILED.value,
                DurableExecutionStatus.RUNNING.value,
                DurableExecutionStatus.AWAITING_USER.value,
                owner_session_id,
                owner_session_id,
                active_workbench_run_ids is None,
                *active_ids,
                current_only,
                RecoveryAttemptStatus.FAILED_PRESTART.value,
                RecoveryAttemptStatus.FAILED_PRESTART.value,
                bounded_limit,
            ),
        )
        rows = await cursor.fetchall()
    return [_execution_from_row(row) for row in rows]


async def _fetch_execution_row(
    connection: aiosqlite.Connection,
    run_id: str,
) -> tuple[object, ...] | None:
    """读取执行表的一行原始数据。"""

    cursor = await connection.execute(
        """
        SELECT run_id, thread_id, workspace, project_id, execution_kind,
               workflow_scope, first_node, current_node, status,
               NULL AS last_recovery_point_id, started_at, updated_at, ended_at,
               owner_session_id, failure_json
        FROM execution_records
        WHERE run_id = ?
        """,
        (run_id,),
    )
    return await cursor.fetchone()


async def _fetch_active_attempt_row(
    connection: aiosqlite.Connection,
    source_run_id: str,
) -> tuple[object, ...] | None:
    """读取 source 当前仍占用唯一恢复分支的 child 行。"""

    cursor = await connection.execute(
        f"""
        SELECT {_recovery_attempt_select_columns()}
        FROM recovery_attempts
        WHERE source_run_id = ?
          AND status IN ('preparing', 'handed_off', 'finalizing', 'started')
        ORDER BY created_at ASC, new_run_id ASC
        LIMIT 1
        """,
        (source_run_id,),
    )
    return await cursor.fetchone()


async def _fetch_recovery_attempt_row(
    connection: aiosqlite.Connection,
    new_run_id: str,
) -> tuple[object, ...] | None:
    """按 child runId 读取恢复 lineage 原始行。"""

    cursor = await connection.execute(
        f"""
        SELECT {_recovery_attempt_select_columns()}
        FROM recovery_attempts
        WHERE new_run_id = ?
        """,
        (new_run_id,),
    )
    return await cursor.fetchone()


async def _fetch_execution_lease_row(
    connection: aiosqlite.Connection,
    run_id: str,
) -> tuple[object, ...] | None:
    """读取执行租约的一行原始数据。"""

    cursor = await connection.execute(
        """
        SELECT run_id, owner_backend_instance_id, owner_pid, status,
               acquired_at, heartbeat_at, expires_at, released_at
        FROM execution_leases
        WHERE run_id = ?
        """,
        (run_id,),
    )
    return await cursor.fetchone()


def _execution_from_row(row: tuple[object, ...]) -> DurableExecutionRecord:
    """将执行表行恢复为严格的领域模型。"""

    return DurableExecutionRecord(
        run_id=str(row[0]),
        thread_id=str(row[1]),
        workspace=str(row[2]),
        project_id=str(row[3]) if row[3] is not None else None,
        execution_kind=str(row[4]),
        workflow_scope=str(row[5]) if row[5] is not None else None,
        first_node=str(row[6]),
        current_node=str(row[7]) if row[7] is not None else None,
        status=DurableExecutionStatus(str(row[8])),
        started_at=_parse_datetime(str(row[10])),
        updated_at=_parse_datetime(str(row[11])),
        ended_at=_parse_datetime(str(row[12])) if row[12] is not None else None,
        owner_session_id=(
            str(row[13]) if len(row) >= EXECUTION_ROW_WIDTH and row[13] is not None else None
        ),
        failure=_failure_from_json(row[14] if len(row) > 14 else None),
    )


def _failure_json(failure: ExecutionFailureEvidence | None) -> str | None:
    """将失败证据编码为单列 JSON，避免扩展字段不断改变 SQLite 表结构。"""

    if failure is None:
        return None
    return json.dumps(failure.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)


def _failure_from_json(value: object) -> ExecutionFailureEvidence | None:
    """将历史失败证据安全解码，缺失或损坏时保持 fail-closed 的 None。"""

    if value is None:
        return None
    try:
        payload = json.loads(str(value))
        return ExecutionFailureEvidence.model_validate(payload)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _execution_lease_from_row(row: tuple[object, ...]) -> ExecutionLease:
    """将租约表行恢复为严格的领域模型。"""

    return ExecutionLease(
        run_id=str(row[0]),
        owner_backend_instance_id=str(row[1]),
        owner_pid=int(row[2]),
        status=ExecutionLeaseStatus(str(row[3])),
        acquired_at=_parse_datetime(str(row[4])),
        heartbeat_at=_parse_datetime(str(row[5])),
        expires_at=_parse_datetime(str(row[6])),
        released_at=_parse_datetime(str(row[7])) if row[7] is not None else None,
    )


def _recovery_attempt_from_row(row: tuple[object, ...]) -> RecoveryAttempt:
    """将 recovery_attempts 行恢复为严格的 lineage 模型。"""

    return RecoveryAttempt(
        new_run_id=str(row[0]),
        source_run_id=str(row[1]),
        thread_id=str(row[2]),
        source_checkpoint_id=str(row[3]) if row[3] is not None else None,
        source_checkpoint_ns=str(row[4] or ""),
        source_lifecycle_revision=(
            int(row[5]) if row[5] is not None else None
        ),
        lifecycle_ownership_mode=RecoveryLifecycleOwnershipMode(str(row[6])),
        status=RecoveryAttemptStatus(str(row[7])),
        created_at=_parse_datetime(str(row[8])),
        handed_off_at=_parse_datetime(str(row[9])) if row[9] is not None else None,
        started_at=_parse_datetime(str(row[10])) if row[10] is not None else None,
        failed_at=_parse_datetime(str(row[11])) if row[11] is not None else None,
        failure_code=str(row[12]) if row[12] is not None else None,
        source_status=DurableExecutionStatus(str(row[13])),
        source_failure_sha256=str(row[14]) if row[14] is not None else None,
    )


def _node_entry_boundary_from_row(row: tuple[object, ...]) -> NodeEntryBoundary:
    """将 Node Entry Boundary 表行恢复为严格领域模型。"""

    return NodeEntryBoundary(
        boundary_id=str(row[0]),
        source_run_id=str(row[1]),
        thread_id=str(row[2]),
        target_node=str(row[3]),
        checkpoint_id=str(row[4]),
        checkpoint_ns=str(row[5] or ""),
        captured_at=_parse_datetime(str(row[6])),
    )

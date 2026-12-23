from __future__ import annotations

import asyncio
import json
import os
import aiosqlite
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from collections.abc import Sequence
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.config import Settings
from app.workspace.spec_documents import workflow_artifact_root
from app.persistence.artifact_serializer import ArtifactCheckpointSerializer
from app.workspace.content_artifacts import PLANNING_ARTIFACT_FIELDS, pack_materials

_CHECKPOINT_EXIT_STACK = AsyncExitStack()
_CHECKPOINT_SAVERS: dict[str, AsyncSqliteSaver] = {}
_CHECKPOINT_IDENTITIES: dict[str, tuple[int, int]] = {}
_CHECKPOINT_LOCK = asyncio.Lock()


class WorkspaceCheckpointSaver(AsyncSqliteSaver):
    """待提交写入按通道保存规划产物引用，避免通道名称在序列化前丢失。"""

    async def aput_writes(
        self, config: dict, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = "",
    ) -> None:
        """规划产物先写入工作区，SQLite 中的中间写入只保存引用。"""
        pending = [(channel, pack_materials(self.serde.workspace, value, checkpoint=True, channel=channel)
                    if channel in PLANNING_ARTIFACT_FIELDS else value) for channel, value in writes]
        await super().aput_writes(config, pending, task_id, task_path)


def _checkpoint_file_identity(path: Path) -> tuple[int, int] | None:
    """读取 checkpoint 文件的设备与 inode，用于识别同路径文件被移动或替换。"""

    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino


def workflow_checkpoint_db_path(
    *,
    workspace: str | None = None,
    project_id: str | None = None,
) -> Path:
    """Resolve the SQLite checkpoint database for a workflow workspace."""

    settings = Settings.from_env()
    if settings.checkpoint_db_path:
        return Path(settings.checkpoint_db_path).expanduser()
    return workflow_artifact_root(
        {"workspace": workspace, "project_id": project_id}
    ) / "checkpoints" / "checkpoints.sqlite"


async def workflow_checkpointer(
    *,
    workspace: str | None = None,
    project_id: str | None = None,
) -> AsyncSqliteSaver:
    """返回工作区绑定的 SQLite checkpoint 与资料序列化器，隔离共享数据库的内容引用。"""

    db_path = workflow_checkpoint_db_path(workspace=workspace, project_id=project_id)
    artifact_workspace = str(workflow_artifact_root({"workspace": workspace, "project_id": project_id}).parent)
    cache_key = f"{db_path}|{artifact_workspace}"
    async with _CHECKPOINT_LOCK:
        saver = _CHECKPOINT_SAVERS.get(cache_key)
        current_identity = _checkpoint_file_identity(db_path)
        if saver is not None and _CHECKPOINT_IDENTITIES.get(cache_key) == current_identity:
            return saver
        if saver is not None:
            # 项目删除会把整个 .devagentstudio 移入废纸篓；旧连接仍可写旧 inode，必须主动关闭。
            await saver.conn.close()
            _CHECKPOINT_SAVERS.pop(cache_key, None)
            _CHECKPOINT_IDENTITIES.pop(cache_key, None)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = await _CHECKPOINT_EXIT_STACK.enter_async_context(aiosqlite.connect(str(db_path)))
        saver = WorkspaceCheckpointSaver(connection, serde=ArtifactCheckpointSerializer(artifact_workspace))
        await saver.setup()
        _CHECKPOINT_SAVERS[cache_key] = saver
        identity = _checkpoint_file_identity(db_path)
        if identity is None:
            raise RuntimeError(f"Checkpoint 数据库创建失败：{db_path}")
        _CHECKPOINT_IDENTITIES[cache_key] = identity
        return saver


async def cleanup_workflow_checkpoints(
    *,
    workspace: str | None = None,
    project_id: str | None = None,
    retention_days: int | None = None,
) -> int:
    """Remove old completed-thread checkpoints while preserving recovery points."""

    saver = await workflow_checkpointer(workspace=workspace, project_id=project_id)
    retention = (
        Settings.from_env().checkpoint_retention_days
        if retention_days is None
        else retention_days
    )
    cutoff = datetime.now(UTC) - timedelta(days=max(retention, 1))
    latest_by_thread: dict[tuple[str, str], Any] = {}
    checkpoints_by_thread: dict[tuple[str, str], list[Any]] = {}

    async for item in saver.alist(None):
        configurable = item.config.get("configurable", {})
        thread_key = (
            str(configurable.get("thread_id") or ""),
            str(configurable.get("checkpoint_ns") or ""),
        )
        if not thread_key[0]:
            continue
        checkpoints_by_thread.setdefault(thread_key, []).append(item)
        latest_by_thread.setdefault(thread_key, item)

    deletions: list[tuple[str, str, str]] = []
    for thread_key, items in checkpoints_by_thread.items():
        latest = latest_by_thread[thread_key]
        if _checkpoint_requires_user_input(latest):
            continue
        for item in items:
            configurable = item.config.get("configurable", {})
            checkpoint_id = str(configurable.get("checkpoint_id") or "")
            if item is latest or not checkpoint_id:
                continue
            if _checkpoint_timestamp(item) < cutoff:
                deletions.append((thread_key[0], thread_key[1], checkpoint_id))

    if not deletions:
        return 0

    async with saver.lock:
        await saver.conn.executemany(
            """
            DELETE FROM writes
            WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
            """,
            deletions,
        )
        await saver.conn.executemany(
            """
            DELETE FROM checkpoints
            WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
            """,
            deletions,
        )
        await saver.conn.commit()
    return len(deletions)


async def close_workflow_checkpointer() -> None:
    """Close SQLite connections held by process-wide checkpointers."""

    await _CHECKPOINT_EXIT_STACK.aclose()
    _CHECKPOINT_SAVERS.clear()
    _CHECKPOINT_IDENTITIES.clear()


async def delete_workflow_checkpoints_for_workspace(
    *,
    workspace: str,
    project_id: str | None = None,
    thread_ids: set[str] | None = None,
) -> dict[str, Any]:
    """按工作区正文、metadata 或已知线程删除目标应用的全部 checkpoint。"""

    normalized_workspace = os.path.normcase(
        str(Path(workspace).expanduser().resolve(strict=False))
    )
    saver = await workflow_checkpointer(workspace=workspace, project_id=project_id)
    thread_keys: set[tuple[str, str]] = set()
    async with saver.lock:
        cursor = await saver.conn.execute(
            "SELECT thread_id, checkpoint_ns, type, checkpoint, metadata FROM checkpoints"
        )
        rows = await cursor.fetchall()
        await cursor.close()
        known_thread_ids = {str(thread_id) for thread_id in (thread_ids or set())}
        for thread_id, checkpoint_ns, type_tag, checkpoint_blob, raw_metadata in rows:
            metadata = _checkpoint_metadata(raw_metadata)
            checkpoint = _deserialize_checkpoint(saver, type_tag, checkpoint_blob)
            channel_values = checkpoint.get("channel_values")
            channel_values = channel_values if isinstance(channel_values, dict) else {}
            candidate_workspace = str(
                metadata.get("workspace")
                or channel_values.get("workspace")
                or ""
            ).strip()
            candidate = (
                os.path.normcase(
                    str(Path(candidate_workspace).expanduser().resolve(strict=False))
                )
                if candidate_workspace
                else ""
            )
            if candidate == normalized_workspace or str(thread_id) in known_thread_ids:
                thread_keys.add((str(thread_id), str(checkpoint_ns or "")))
        if thread_keys:
            await saver.conn.executemany(
                "DELETE FROM writes WHERE thread_id = ? AND checkpoint_ns = ?",
                sorted(thread_keys),
            )
            await saver.conn.executemany(
                "DELETE FROM checkpoints WHERE thread_id = ? AND checkpoint_ns = ?",
                sorted(thread_keys),
            )
            await saver.conn.commit()
    return {
        "databasePath": str(
            workflow_checkpoint_db_path(workspace=workspace, project_id=project_id)
        ),
        "deletedThreadCount": len(thread_keys),
    }


async def delete_workflow_checkpoints_for_threads(
    *, workspace: str, thread_ids: set[str]
) -> int:
    """只删除指定会话 Graph 线程的 checkpoint 与 pending writes。"""

    ids = sorted(thread_id for thread_id in thread_ids if thread_id)
    if not ids:
        return 0
    saver = await workflow_checkpointer(workspace=workspace)
    async with saver.lock:
        normalized_workspace = os.path.normcase(
            str(Path(workspace).expanduser().resolve(strict=False))
        )
        for thread_id in ids:
            cursor = await saver.conn.execute(
                "SELECT type, checkpoint, metadata FROM checkpoints WHERE thread_id = ?",
                (thread_id,),
            )
            rows = await cursor.fetchall()
            await cursor.close()
            for type_tag, blob, raw_metadata in rows:
                values = _deserialize_checkpoint(saver, type_tag, blob).get("channel_values")
                values = values if isinstance(values, dict) else {}
                recorded_workspace = str(
                    _checkpoint_metadata(raw_metadata).get("workspace")
                    or values.get("workspace") or ""
                ).strip()
                if recorded_workspace and os.path.normcase(
                    str(Path(recorded_workspace).expanduser().resolve(strict=False))
                ) != normalized_workspace:
                    raise ValueError("目标 checkpoint 线程属于另一工作区。")
        await saver.conn.executemany(
            "DELETE FROM writes WHERE thread_id = ?", [(thread_id,) for thread_id in ids]
        )
        await saver.conn.executemany(
            "DELETE FROM checkpoints WHERE thread_id = ?", [(thread_id,) for thread_id in ids]
        )
        await saver.conn.commit()
    return len(ids)


async def close_workflow_checkpointer_for_workspace(
    *,
    workspace: str,
    project_id: str | None = None,
) -> bool:
    """关闭工作区本地 checkpoint 连接；共享数据库只删行而不影响其他应用。"""

    settings = Settings.from_env()
    if settings.checkpoint_db_path:
        return False
    db_path = workflow_checkpoint_db_path(workspace=workspace, project_id=project_id)
    artifact_workspace = str(workflow_artifact_root({"workspace": workspace, "project_id": project_id}).parent)
    cache_key = f"{db_path}|{artifact_workspace}"
    async with _CHECKPOINT_LOCK:
        saver = _CHECKPOINT_SAVERS.pop(cache_key, None)
        _CHECKPOINT_IDENTITIES.pop(cache_key, None)
        if saver is None:
            return False
        await saver.conn.close()
        return True


def _checkpoint_metadata(raw_metadata: Any) -> dict[str, Any]:
    """把 SQLite 中的 JSON metadata 安全转换为字典。"""

    if isinstance(raw_metadata, bytes):
        try:
            raw_metadata = raw_metadata.decode("utf-8")
        except UnicodeDecodeError:
            return {}
    if not isinstance(raw_metadata, str):
        return {}
    try:
        value = json.loads(raw_metadata)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _deserialize_checkpoint(
    saver: AsyncSqliteSaver,
    type_tag: Any,
    checkpoint_blob: Any,
) -> dict[str, Any]:
    """安全反序列化 checkpoint 正文，仅用于识别其 workspace channel。"""

    if not isinstance(type_tag, str) or not isinstance(
        checkpoint_blob,
        (bytes, bytearray, memoryview),
    ):
        return {}
    try:
        value = saver.serde.loads_typed((type_tag, bytes(checkpoint_blob)))
    except Exception:  # noqa: BLE001 - 损坏行不能阻断其余应用级清理
        return {}
    return value if isinstance(value, dict) else {}


def _checkpoint_timestamp(item: Any) -> datetime:
    ts = item.checkpoint.get("ts") if isinstance(item.checkpoint, dict) else None
    if isinstance(ts, str):
        try:
            parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def _checkpoint_requires_user_input(item: Any) -> bool:
    values = (
        item.checkpoint.get("channel_values", {})
        if isinstance(item.checkpoint, dict)
        else {}
    )
    if not isinstance(values, dict):
        return False
    clarification = values.get("clarification")
    return values.get("status") == "requires_user_input" or (
        isinstance(clarification, dict)
        and clarification.get("status") == "requires_user_input"
    )

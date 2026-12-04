"""版本耗时的本机持久队列，仅向模板服务提供发布成功后的耗时事实。"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

import portalocker
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_lifecycle import read_application_lifecycle_snapshot
from app.services.user_skills import user_skills_working_dir


_BEIJING = timezone(timedelta(hours=8))
_PERSON_DAYS = re.compile(r"[0-9]{1,9}(?:\.[05])?")
_RETRY_DELAYS = (5, 15, 30, 60, 120, 300)
EffortSyncState = Literal["pending", "recorded", "conflict", "rejected"]


class VersionEffortInput(BaseModel):
    """对数值原始文本做半人天校验，避免转换或舍入后放过非法输入。"""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    studio_person_days: str = Field(alias="studioPersonDays")
    baseline_person_days: str = Field(alias="baselinePersonDays")
    baseline_method: Literal["traditional", "low_code"] = Field(alias="baselineMethod")

    @field_validator("studio_person_days", "baseline_person_days")
    @classmethod
    def validate_person_days(cls, raw: str) -> str:
        """接受大于零、且数据库精度可存储的整人天和半人天。"""
        if not _PERSON_DAYS.fullmatch(raw) or Decimal(raw) <= 0:
            raise ValueError("请输入大于零、以 0.5 为单位的人天（例如 0.5、1、1.5）。")
        return format(Decimal(raw), ".1f")


@dataclass(frozen=True)
class ApplicationVersion:
    """从工作区读取的应用身份、分支和推送配置。"""

    application_id: str
    branch: str
    release_type: Literal["initial", "iteration"]
    repo_url: str
    published_sha: str

    @property
    def key(self) -> tuple[str, str]:
        """供本机记录与服务端唯一约束共同使用。"""
        return self.application_id, self.branch

    @property
    def remote_digest(self) -> str:
        """校验重启后配置仍指向同一个仓库，无需保存仓库地址。"""
        return hashlib.sha256(self.repo_url.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EffortEntry:
    """保存一次发布的本机恢复信息，工作区和 Git 数据不进入上报载荷。"""

    key: tuple[str, str]
    workspace_root: Path
    remote_digest: str
    release_type: str
    effort: VersionEffortInput
    state: str
    target_sha: str
    recoverable: bool
    published_at: str
    attempts: int

    @property
    def sync_state(self) -> EffortSyncState | None:
        """将提交前状态与推送后的同步状态分开。"""
        if self.state in ("pending", "recorded", "conflict", "rejected"):
            return self.state
        return None

    def remote_payload(self) -> dict:
        """仅发送模板服务写入所需的字段。"""
        return {
            "action": "record",
            "applicationId": self.key[0],
            "versionKey": self.key[1],
            "releaseType": self.release_type,
            **self.effort.model_dump(by_alias=True),
            "publishedAt": self.published_at,
        }


class VersionEffortBusyError(ValueError):
    """同一应用版本已有发布操作。"""


class VersionEffortPersistenceError(ValueError):
    """本机队列暂时无法访问。"""


def read_application_version(workspace: Path, branch: str, *, require_current: bool = True) -> ApplicationVersion:
    """按当前应用配置与生命周期取得版本身份，不信任来自页面的统计归属。"""
    configuration = ApplicationConfigRepository(workspace).load()
    current_branch = configuration.get("branchName")
    if require_current and current_branch != branch:
        raise ValueError("只能提交当前开发版本的耗时。")
    branches = configuration.get("branches", [])
    record = next((
        item for item in branches if isinstance(item, dict) and item.get("name") == branch
    ), None) if isinstance(branches, list) else None
    if record is None:
        # 新建应用先落盘 branchName；首版发布前，分支表可以尚未写入。
        if branch != current_branch or branches != []:
            raise ValueError("应用配置中的版本列表缺少该分支记录，无法确认发布版本。")
        record = {}
    lifecycle = read_application_lifecycle_snapshot(workspace)
    if lifecycle is None or not lifecycle.application.id or len(lifecycle.application.id) > 128:
        raise ValueError("当前工作区没有有效的应用标识。")
    git_ref = record.get("gitRef")
    return ApplicationVersion(
        lifecycle.application.id,
        branch,
        "iteration" if record.get("baseBranch") else "initial",
        str(configuration.get("repoUrl") or "").strip(),
        str(git_ref.get("commitSha") or "") if isinstance(git_ref, dict) else "",
    )


class VersionEffortStore:
    """通过本地 SQLite 持久化草稿、Git 推送证据和上报进度。"""

    def __init__(self, path: Path | None = None):
        """将队列放在按运行环境隔离的用户目录，独立于工作区和临时区。"""
        self.path = path if path is not None else (
            Path.home() / user_skills_working_dir() / "runtime" / "version-effort.sqlite3"
        )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """每次短事务关闭连接，避免 Windows 下保留文件句柄。"""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=5)) as connection, connection:
                connection.row_factory = sqlite3.Row
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS version_effort_outbox (
                        application_id TEXT NOT NULL, version_key TEXT NOT NULL,
                        workspace_root TEXT NOT NULL, remote_digest TEXT NOT NULL, release_type TEXT NOT NULL,
                        effort TEXT NOT NULL, state TEXT NOT NULL, target_sha TEXT NOT NULL DEFAULT '',
                        recoverable INTEGER NOT NULL DEFAULT 0, published_at TEXT NOT NULL DEFAULT '',
                        attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
                        PRIMARY KEY (application_id, version_key)
                    )
                """)
                yield connection
        except (OSError, sqlite3.Error) as exc:
            raise VersionEffortPersistenceError("无法访问本机版本耗时记录，请检查存储后重试。") from exc

    @contextmanager
    def publication_lock(self, key: tuple[str, str]) -> Iterator[None]:
        """串行处理同一应用版本的发布、远端核对和回执写入。"""
        lock_folder = self.path.parent / "version-effort-locks"
        digest = hashlib.sha256("\x00".join(key).encode("utf-8")).hexdigest()
        lock = portalocker.Lock(lock_folder / (digest + ".lock"), mode="a", timeout=0, fail_when_locked=True)
        try:
            lock_folder.mkdir(parents=True, exist_ok=True)
            lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise VersionEffortBusyError("当前版本正在提交或同步，请稍后再试。") from exc
        except OSError as exc:
            raise VersionEffortPersistenceError("无法锁定本机版本耗时记录，请检查存储后重试。") from exc
        try:
            yield
        finally:
            lock.release()

    @staticmethod
    def _entry(row: sqlite3.Row) -> EffortEntry:
        """从队列恢复本机事实并重新校验已保存的输入。"""
        return EffortEntry(
            (row["application_id"], row["version_key"]), Path(row["workspace_root"]), row["remote_digest"],
            row["release_type"], VersionEffortInput.model_validate_json(row["effort"]), row["state"],
            row["target_sha"], bool(row["recoverable"]), row["published_at"], row["attempts"],
        )

    def read(self, key: tuple[str, str]) -> EffortEntry | None:
        """查询指定版本的草稿或同步结果。"""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM version_effort_outbox WHERE application_id = ? AND version_key = ?", key
            ).fetchone()
        return self._entry(row) if row is not None else None

    def save_draft(self, version: ApplicationVersion, workspace: Path, effort: VersionEffortInput) -> None:
        """在 Git 产生副作用之前落盘，已进入推送的记录只能沿用。"""
        with self._connection() as connection:
            connection.execute("""
                INSERT INTO version_effort_outbox
                    (application_id, version_key, workspace_root, remote_digest, release_type, effort, state)
                VALUES (?, ?, ?, ?, ?, ?, 'draft')
                ON CONFLICT(application_id, version_key) DO UPDATE SET
                    workspace_root = excluded.workspace_root, remote_digest = excluded.remote_digest,
                    release_type = excluded.release_type, effort = excluded.effort
                WHERE version_effort_outbox.state = 'draft'
            """, (*version.key, str(workspace), version.remote_digest, version.release_type,
                  effort.model_dump_json(by_alias=True)))

    def prepare_push(self, key: tuple[str, str], sha: str, *, created_commit: bool) -> None:
        """在 Git 推送前保存目标 SHA，只用本次产生的新提交核对未知结果。"""
        with self._connection() as connection:
            connection.execute("""
                UPDATE version_effort_outbox SET state = 'pushing',
                    recoverable = CASE WHEN target_sha = ? AND recoverable = 1 THEN 1 ELSE ? END,
                    target_sha = ?, retry_at = ?
                WHERE application_id = ? AND version_key = ? AND state IN ('draft', 'pushing')
            """, (sha, int(created_commit), sha, time.time() + 15, *key))

    def reject_push(self, key: tuple[str, str]) -> None:
        """明确收到远端分叉拒绝时恢复草稿，保留填写内容。"""
        with self._connection() as connection:
            connection.execute("""
                UPDATE version_effort_outbox SET state = 'draft', target_sha = '', recoverable = 0, attempts = 0
                WHERE application_id = ? AND version_key = ? AND state = 'pushing'
            """, key)

    def confirm_push(self, key: tuple[str, str]) -> None:
        """以北京时间冻结首次确认推送的时刻，供每次补报沿用。"""
        published_at = datetime.now(_BEIJING).isoformat(timespec="milliseconds")
        with self._connection() as connection:
            connection.execute("""
                UPDATE version_effort_outbox SET state = 'pending', published_at = ?, attempts = 0, retry_at = 0
                WHERE application_id = ? AND version_key = ? AND state = 'pushing'
            """, (published_at, *key))

    def due(self, *, state: Literal["pushing", "pending"], limit: int) -> list[EffortEntry]:
        """限量读取到达重试时间的记录，避免一个工作区占用整个队列。"""
        with self._connection() as connection:
            rows = connection.execute("""
                SELECT * FROM version_effort_outbox WHERE state = ? AND retry_at <= ?
                ORDER BY retry_at LIMIT ?
            """, (state, time.time(), limit)).fetchall()
        return [self._entry(row) for row in rows]

    def defer(self, entry: EffortEntry) -> None:
        """为网络、远端核对或服务失败安排有上限的退避。"""
        delay = _RETRY_DELAYS[min(entry.attempts, len(_RETRY_DELAYS) - 1)]
        with self._connection() as connection:
            connection.execute("""
                UPDATE version_effort_outbox SET attempts = attempts + 1, retry_at = ?
                WHERE application_id = ? AND version_key = ? AND state = ? AND attempts = ?
            """, (time.time() + delay, *entry.key, entry.state, entry.attempts))

    def acknowledge(self, key: tuple[str, str], outcome: Literal["recorded", "conflict", "rejected"]) -> None:
        """记录模板服务的确定回执，保留版本发布事实用于后续补提。"""
        with self._connection() as connection:
            connection.execute("""
                UPDATE version_effort_outbox SET state = ?
                WHERE application_id = ? AND version_key = ? AND state = 'pending'
            """, (outcome, *key))

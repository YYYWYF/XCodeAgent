"""校验版本耗时，并在当前后端进程中暂存已推送的待上报记录。"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_lifecycle import read_application_lifecycle_snapshot


_BEIJING = timezone(timedelta(hours=8))
_PERSON_DAYS = re.compile(r"[0-9]{1,9}(?:\.[05])?")
_RETRY_DELAYS = (10, 30, 60, 300, 600)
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


@dataclass(frozen=True)
class EffortEntry:
    """首次推送确认时冻结上报内容，重试时只更新调度信息。"""

    key: tuple[str, str]
    release_type: Literal["initial", "iteration"]
    effort: VersionEffortInput
    published_at: str
    retry_at: float
    attempts: int = 0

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


def read_application_version(workspace: Path, branch: str) -> ApplicationVersion:
    """按当前应用配置与生命周期取得版本身份，不信任来自页面的统计归属。"""
    configuration = ApplicationConfigRepository(workspace).load()
    if configuration.get("branchName") != branch:
        raise ValueError("只能提交当前开发版本的耗时。")
    branches = configuration.get("branches", [])
    record = next((
        item for item in branches if isinstance(item, dict) and item.get("name") == branch
    ), None) if isinstance(branches, list) else None
    if record is None:
        # 新建应用先落盘 branchName；首版发布前，分支表可以尚未写入。
        if branches != []:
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
    """在 Git 工作线程与异步上报任务之间共享待上报记录。"""

    def __init__(self) -> None:
        """绑定当前后端事件循环，按应用和分支去重。"""
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._lock = Lock()
        self._pending: dict[tuple[str, str], EffortEntry] = {}

    def has_pending(self, key: tuple[str, str]) -> bool:
        """判断当前版本是否已经在等待上报。"""
        with self._lock:
            return key in self._pending

    def enqueue(self, version: ApplicationVersion, effort: VersionEffortInput) -> None:
        """在 Git 推送确认后入队，重复提交保留首次推送的北京时间和耗时。"""
        with self._lock:
            if version.key in self._pending:
                return
            self._pending[version.key] = EffortEntry(
                key=version.key,
                release_type=version.release_type,
                effort=effort,
                published_at=datetime.now(_BEIJING).isoformat(timespec="milliseconds"),
                retry_at=time.monotonic(),
            )
        # Git 发布在工作线程执行，唤醒操作必须交给上报任务所在的事件循环。
        self._loop.call_soon_threadsafe(self._wake.set)

    async def next_due(self) -> EffortEntry:
        """等待最早到期的记录，新发布的版本可唤醒正在等待重试的队列。"""
        while True:
            self._wake.clear()
            with self._lock:
                entry = min(self._pending.values(), key=lambda item: item.retry_at, default=None)
            if entry is None:
                await self._wake.wait()
                continue

            delay = entry.retry_at - time.monotonic()
            if delay <= 0:
                return entry
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except TimeoutError:
                continue

    def defer(self, entry: EffortEntry) -> int:
        """仅更新失败记录的重试时间，最长间隔为十分钟。"""
        delay = _RETRY_DELAYS[min(entry.attempts, len(_RETRY_DELAYS) - 1)]
        with self._lock:
            self._pending[entry.key] = replace(
                entry, attempts=entry.attempts + 1, retry_at=time.monotonic() + delay,
            )
        return delay

    def acknowledge(self, entry: EffortEntry) -> None:
        """收到明确的终态回执后移除记录。"""
        with self._lock:
            self._pending.pop(entry.key, None)

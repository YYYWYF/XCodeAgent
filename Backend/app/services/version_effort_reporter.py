"""通过模板服务的 AG-UI 入口交付已确认推送的版本耗时。"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal
from uuid import uuid4

import httpx
from ag_ui.core import CustomEvent, Event, RunAgentInput, RunErrorEvent, RunFinishedEvent, RunStartedEvent
from httpx_sse import aconnect_sse
from pydantic import TypeAdapter

from app.config import Settings
from app.services.version_effort_store import EffortEntry, VersionEffortStore
from app.services.version_publish import recover_version_effort_push

logger = logging.getLogger(__name__)
_AG_UI_EVENT = TypeAdapter(Event)
_EVENT_NAME = "studio-version-effort"
_POLL_SECONDS = 15
ReportOutcome = Literal["recorded", "conflict", "rejected"]


class VersionEffortReporter:
    """在后端进程存续期间尝试上报和恢复，下次启动继续处理原队列。"""

    def __init__(self, settings: Settings, store: VersionEffortStore | None = None):
        """复用模板服务地址，仅在 HTTP 本机地址或 HTTPS 上发送配置的服务密钥。"""
        self.store = store if store is not None else VersionEffortStore()
        self._service_key = settings.version_effort_service_key.strip()
        self._endpoint = _endpoint(settings.template_engine_base_url)
        self._wake: asyncio.Event | None = None

    def notify(self) -> None:
        """推送成功后唤醒队列，不等待模板服务结果。"""
        if self._wake is not None:
            self._wake.set()

    async def run(self) -> None:
        """使用一个工作循环限量恢复、发送与退避重试。"""
        wake = asyncio.Event()
        self._wake = wake
        if not self._endpoint or not self._service_key:
            logger.warning("版本耗时上报缺少模板服务安全地址或服务密钥，记录将保留在本机。")
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                while True:
                    wake.clear()
                    try:
                        await self.flush_once(client)
                    except (OSError, ValueError) as exc:
                        logger.warning("版本耗时队列暂无法读取或更新 (%s)。", type(exc).__name__)
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=_POLL_SECONDS)
                    except TimeoutError:
                        continue
        finally:
            self._wake = None

    async def flush_once(self, client: httpx.AsyncClient) -> None:
        """先发送已确认记录，再限量核对未收到 Git 回执的推送。"""
        if self._endpoint and self._service_key:
            for entry in await asyncio.to_thread(self.store.due, state="pending", limit=10):
                outcome = await self._report(client, entry)
                if outcome is None:
                    await asyncio.to_thread(self.store.defer, entry)
                else:
                    await asyncio.to_thread(self.store.acknowledge, entry.key, outcome)
                    if outcome != "recorded":
                        logger.warning("模板服务拒绝版本耗时写入 (%s)，已保留原始记录。", outcome)
        for entry in await asyncio.to_thread(self.store.due, state="pushing", limit=1):
            await asyncio.to_thread(recover_version_effort_push, self.store, entry)

    async def _report(self, client: httpx.AsyncClient, entry: EffortEntry) -> ReportOutcome | None:
        """使用官方 AG-UI 事件模型识别完整的写入回执，传输中断则保留原记录。"""
        run_id = str(uuid4())
        payload = RunAgentInput(
            thread_id=run_id, run_id=run_id, messages=[], tools=[], context=[], state={},
            forwarded_props={"studioVersionEffort": entry.remote_payload()},
        ).model_dump(by_alias=True, mode="json")
        headers = {"Accept": "text/event-stream", "Authorization": f"Bearer {self._service_key}"}
        started = False
        receipt = None
        try:
            # 包括流式读取在内的单次总预算，避免无结束帧的连接阻塞队列。
            async with asyncio.timeout(8), aconnect_sse(
                client, "POST", self._endpoint, headers=headers, json=payload,
            ) as source:
                if not source.response.is_success:
                    return None
                async for frame in source.aiter_sse():
                    if not frame.data:
                        continue
                    event = _AG_UI_EVENT.validate_json(frame.data)
                    if isinstance(event, RunStartedEvent):
                        if started or event.run_id != run_id or event.thread_id != run_id:
                            return None
                        started = True
                    elif not started or isinstance(event, RunErrorEvent):
                        return None
                    elif isinstance(event, CustomEvent) and event.name == _EVENT_NAME:
                        value = event.value
                        if receipt is not None or not isinstance(value, dict) or (
                            value.get("runId") != run_id or value.get("threadId") != run_id
                            or value.get("action") != "record"
                        ):
                            return None
                        receipt = value
                    elif isinstance(event, RunFinishedEvent):
                        if event.run_id != run_id or event.thread_id != run_id:
                            return None
                        return _outcome(receipt)
        except (httpx.HTTPError, ValueError, TimeoutError):
            return None
        return None


def _endpoint(base_url: str) -> str:
    """保留模板服务转发路径前缀，拒绝带凭据、查询或片段的基址。"""
    try:
        url = httpx.URL(base_url)
    except httpx.InvalidURL:
        return ""
    if not url.host or url.userinfo or url.query or url.fragment:
        return ""
    if url.scheme == "https" or url.scheme == "http" and url.host in ("localhost", "127.0.0.1", "::1"):
        return str(url).rstrip("/") + "/v1/studio-version-efforts/run"
    return ""


def _outcome(receipt: dict | None) -> ReportOutcome | None:
    """只有模板服务的确定结果才能结束重试。"""
    if receipt is None:
        return None
    if receipt.get("status") == "completed" and receipt.get("outcome") in ("created", "already_recorded"):
        return "recorded"
    if receipt.get("status") == "failed":
        if receipt.get("failureReason") == "conflict":
            return "conflict"
        if receipt.get("failureReason") == "invalid_input":
            return "rejected"
    return None

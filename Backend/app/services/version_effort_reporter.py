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

logger = logging.getLogger(__name__)
_AG_UI_EVENT = TypeAdapter(Event)
_EVENT_NAME = "studio-version-effort"
ReportOutcome = Literal["recorded", "conflict", "rejected"]


class VersionEffortReporter:
    """仅在当前后端进程存续期间发送并重试已推送的版本耗时。"""

    def __init__(self, settings: Settings) -> None:
        """只有配置了安全地址和服务密钥才接收待上报记录。"""
        self._service_key = settings.version_effort_service_key.strip()
        self._endpoint = _endpoint(settings.template_engine_base_url)
        self.store = VersionEffortStore() if self._endpoint and self._service_key else None

    async def run(self) -> None:
        """由单个后台任务处理所有应用的待上报记录。"""
        if self.store is None:
            logger.warning("版本耗时上报缺少模板服务安全地址或服务密钥，本次启动期间无法上报。")
            return

        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            while True:
                await self._deliver_next(client, self.store)

    async def _deliver_next(self, client: httpx.AsyncClient, store: VersionEffortStore) -> None:
        """收到确定回执后移除记录，其他情况按原推送时间重新上报。"""
        entry = await store.next_due()
        try:
            outcome = await self._report(client, entry)
        except Exception as exc:
            # 单条记录异常不能导致其他版本停止上报。
            logger.warning("版本耗时上报异常 (%s)。", type(exc).__name__)
            outcome = None

        if outcome is None:
            delay = store.defer(entry)
            logger.warning("版本耗时上报失败，applicationId=%s version=%s，%s 秒后重试。", *entry.key, delay)
            return

        store.acknowledge(entry)
        if outcome == "recorded":
            logger.info("版本耗时上报成功，applicationId=%s version=%s。", *entry.key)
        else:
            logger.warning("模板服务拒绝版本耗时写入 (%s)，applicationId=%s version=%s，停止重试。", outcome, *entry.key)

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
                    logger.warning("版本耗时统计接口返回 HTTP %s。", source.response.status_code)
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
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
            logger.warning("版本耗时统计接口调用异常 (%s)。", type(exc).__name__)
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

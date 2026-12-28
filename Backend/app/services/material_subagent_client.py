"""公司内部 dev-subagent 多模态网关的同步与异步客户端。

严格遵循多模态接口契约：
- 鉴权头仅通过 `cookie: x-aicode-token=<TOKEN>` 传递；
- 文件名统一使用 `input_{md5}.{ext}`，先查 `/file/exists`，缺失再经 `/file/upload` 上传；
- 图片理解调用 `/model/multi-modal/stream`（`scene_type=multi-modal`）；
- 文档理解调用 `/model/vqa/{pdf|docx|pptx}/stream`（data URL 前缀严格为 `data:{pdf|docx|pptx};base64,`）。
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import logging
from typing import Any, Awaitable, Callable

import httpx
from httpx_sse import SSEError, aconnect_sse, connect_sse

from app.config import Settings
from app.services.model_request_cancellation import (
    check_async_model_request,
    check_model_request,
    guard_async_model_response,
    guard_model_response,
)

IMAGE_SCENE_TYPE = "multi-modal"
VQA_DOC_TYPES = ("pdf", "docx", "pptx")
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504, 520, 522, 524, 529}
_AUTH_CODES = {"XCDAG02", "XCDAG03"}
_REJECTED_CODES = {"XCDZB90"}
_DOWNLOAD_CODES = {"XCDZB17"}
logger = logging.getLogger(__name__)

SubagentEventCallback = Callable[[str, Any], Awaitable[None] | None]


class MaterialSubagentCancelled(RuntimeError):
    """调用方主动取消了公司内部多模态网关请求。"""


class MaterialSubagentError(RuntimeError):
    """公司内部多模态网关异常；仅保留安全错误分类，不回显 Token、地址或上游原文。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MATERIAL_SUBAGENT_ERROR",
        status_code: int | None = None,
        retryable: bool = False,
        category: str = "unexpected",
    ) -> None:
        """保存标准化错误码、HTTP 状态、重试标记与安全展示文案。"""
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.category = category


def make_file_key(raw: bytes, ext: str) -> str:
    """按网关幂等去重约定生成 `input_{md5}.{ext}` 文件键。"""
    normalized = ext.strip().lstrip(".").lower()
    if not normalized or not normalized.isalnum():
        raise ValueError("材料文件扩展名无效。")
    digest = hashlib.md5(raw, usedforsecurity=False).hexdigest()
    return f"input_{digest}.{normalized}"


def _classify_return_code(return_code: str, *, status_code: int | None = None) -> MaterialSubagentError:
    """把网关业务返回码映射为面向用户的安全提示与精确重试策略。"""
    code = (return_code or "").strip()
    if code == "XCDAG02":
        return MaterialSubagentError(
            "内部多模态服务鉴权失败（Token 无效），请检查 MATERIAL_SUBAGENT_TOKEN 配置。",
            code=code, status_code=status_code, retryable=False, category="unauthorized",
        )
    if code == "XCDAG03":
        return MaterialSubagentError(
            "内部多模态服务 Token 已过期，请重新获取并更新 MATERIAL_SUBAGENT_TOKEN。",
            code=code, status_code=status_code, retryable=False, category="unauthorized",
        )
    if code in _REJECTED_CODES:
        return MaterialSubagentError(
            "内部多模态服务参数校验失败，请检查材料格式与 MATERIAL_SUBAGENT_* 配置。",
            code=code, status_code=status_code, retryable=False, category="request_rejected",
        )
    if code in _DOWNLOAD_CODES:
        return MaterialSubagentError(
            "内部多模态服务未能读取已上传材料，请稍后重试。",
            code=code, status_code=status_code, retryable=True, category="upstream_unavailable",
        )
    if status_code in {401, 403}:
        return MaterialSubagentError(
            "内部多模态服务鉴权失败，请检查 MATERIAL_SUBAGENT_TOKEN 配置。",
            code=code or f"HTTP_{status_code}", status_code=status_code, retryable=False, category="unauthorized",
        )
    if status_code in {400, 404, 413, 415, 422}:
        return MaterialSubagentError(
            "内部多模态服务拒绝了本次材料请求，请检查文件大小、格式或服务配置。",
            code=code or f"HTTP_{status_code}", status_code=status_code, retryable=False, category="request_rejected",
        )
    if status_code in _RETRYABLE_STATUS:
        return MaterialSubagentError(
            "内部多模态服务暂时不可用，请稍后重试。",
            code=code or f"HTTP_{status_code}", status_code=status_code, retryable=True, category="upstream_unavailable",
        )
    return MaterialSubagentError(
        "内部多模态服务返回异常，请检查配置或稍后重试。",
        code=code or "MATERIAL_SUBAGENT_ERROR", status_code=status_code, retryable=False, category="unexpected",
    )


def _parse_json_body(raw: bytes) -> dict[str, Any] | None:
    """安全解析响应体 JSON；非对象或非法 JSON 返回 None，避免泄露原始字节。"""
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _raise_for_http_or_envelope(response: httpx.Response, *, expect_json: bool) -> dict[str, Any] | None:
    """检查 HTTP 状态及网关通用返回体，异常时按错误码抛出安全异常。"""
    status = response.status_code
    content_type = response.headers.get("content-type", "").lower()
    if response.is_error:
        data = _parse_json_body(response.content)
        code = str(data.get("returnCode") or "") if data else ""
        logger.warning("内部多模态服务 HTTP 异常：status=%d returnCode=%s", status, code or "-")
        raise _classify_return_code(code, status_code=status)
    if expect_json or "application/json" in content_type:
        data = _parse_json_body(response.content)
        if data is None:
            logger.warning("内部多模态服务返回非法 JSON：status=%d", status)
            raise MaterialSubagentError(
                "内部多模态服务返回格式无效，请检查服务地址与网关配置。",
                code="INVALID_SUBAGENT_RESPONSE", status_code=status, retryable=False,
            )
        return_code = str(data.get("returnCode") or "")
        if return_code != "SUC0000":
            logger.warning("内部多模态服务业务失败：status=%d returnCode=%s", status, return_code or "-")
            raise _classify_return_code(return_code, status_code=status)
        return data
    return None


def _transport_error(exc: Exception, *, connected: bool = False) -> MaterialSubagentError:
    """将底层 httpx/SSE 异常归一为可观测的安全分类，不回显上游地址与载荷。"""
    if isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout)):
        return MaterialSubagentError(
            "连接内部多模态服务超时，请检查内网连通性后重试。",
            code="CONNECT_TIMEOUT", retryable=True, category="connect_timeout",
        )
    if isinstance(exc, httpx.TimeoutException):
        return MaterialSubagentError(
            "内部多模态服务响应超时，请稍后重试。",
            code="READ_TIMEOUT", retryable=True, category="read_timeout",
        )
    if isinstance(exc, SSEError):
        return MaterialSubagentError(
            "内部多模态服务未返回有效的流式响应，请检查网关配置。",
            code="INVALID_SSE_RESPONSE", retryable=False, category="unexpected",
        )
    if connected:
        return MaterialSubagentError(
            "内部多模态服务响应中途断开，请稍后重试。",
            code="STREAM_INTERRUPTED", retryable=True, category="stream_interrupted",
        )
    return MaterialSubagentError(
        "无法连接内部多模态服务，请检查内网连通性与 MATERIAL_SUBAGENT_URL。",
        code="CONNECTION_ERROR", retryable=True, category="connection_error",
    )


async def _notify_async(callback: SubagentEventCallback | None, kind: str, value: Any) -> None:
    """兼容同步与异步事件回调，向调用方实时透传连接、工具与增量进度。"""
    if callback is None:
        return
    result = callback(kind, value)
    if inspect.isawaitable(result):
        await result


def _parse_sse_frame(raw_data: str) -> dict[str, Any] | None:
    """解析单条 SSE `data:` JSON 帧；空白心跳帧返回 None，非法帧明确报错。"""
    stripped = raw_data.strip()
    if not stripped:
        return None
    try:
        frame = json.loads(stripped)
    except ValueError as exc:
        raise MaterialSubagentError(
            "内部多模态服务返回了无法解析的流式事件，请稍后重试。",
            code="INVALID_SSE_FRAME", retryable=True, category="stream_interrupted",
        ) from exc
    if not isinstance(frame, dict):
        raise MaterialSubagentError(
            "内部多模态服务返回了格式错误的流式事件，请稍后重试。",
            code="INVALID_SSE_FRAME", retryable=True, category="stream_interrupted",
        )
    return frame


class _StreamAccumulator:
    """统一收集图片与文档 SSE 流的增量文本和最终答案，并严格执行字符预算。"""

    def __init__(self, *, max_chars: int, mode: str) -> None:
        """初始化流式状态；mode 为 image 或 document。"""
        self.max_chars = max_chars
        self.mode = mode
        self.parts: list[str] = []
        self.token_chars = 0
        self.final_answer = ""
        self.done_answer = ""
        self.finished = False

    def consume(self, frame: dict[str, Any]) -> tuple[str, Any] | None:
        """消费一帧网关 JSON 事件，返回可供外部进度回调观察的事件类型与载荷。"""
        event_type = str(frame.get("type") or "").strip()
        if event_type == "error":
            code = str(frame.get("returnCode") or "")
            logger.warning("内部多模态流式推理错误：mode=%s returnCode=%s", self.mode, code or "-")
            raise _classify_return_code(code)
        if event_type == "token":
            content = frame.get("content")
            if isinstance(content, str) and content:
                self.token_chars += len(content)
                if self.token_chars > self.max_chars:
                    raise MaterialSubagentError(
                        "内部多模态服务返回内容过长，请精简材料后重试。",
                        code="OUTPUT_BUDGET_EXCEEDED", retryable=False, category="output_limit",
                    )
                self.parts.append(content)
                return "token", content
            return None
        if event_type == "tool" and self.mode == "document":
            return "tool", frame
        if event_type == "final":
            answer = frame.get("answer")
            if isinstance(answer, str) and answer.strip():
                self.final_answer = answer
            return "final", frame
        if event_type == "done":
            answer = frame.get("answer")
            if isinstance(answer, str) and answer.strip():
                self.done_answer = answer
            self.finished = True
            return "done", frame
        return None

    def finalize(self) -> str:
        """校验终帧已完整送达，并按 done.answer > final.answer > token 汇总文本。"""
        if not self.finished:
            raise MaterialSubagentError(
                "内部多模态服务响应未完整结束，请稍后重试。",
                code="INCOMPLETE_SSE_STREAM", retryable=True, category="stream_interrupted",
            )
        if self.done_answer:
            result = self.done_answer
        elif self.final_answer:
            result = self.final_answer
        else:
            result = "".join(self.parts)
        if len(result) > self.max_chars:
            raise MaterialSubagentError(
                "内部多模态服务返回内容过长，请精简材料后重试。",
                code="OUTPUT_BUDGET_EXCEEDED", retryable=False, category="output_limit",
            )
        return result


class MaterialSubagentClient:
    """封装公司内部 dev-subagent 多模态上传与 SSE 流式推理请求。"""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        sap_id: str = "public",
        vqa_scene_type: str = "vqa",
        timeout_seconds: float = 300.0,
        trust_env: bool = False,
        transport: Any = None,
    ) -> None:
        """初始化网关连接参数；transport 仅用于标准 HTTP 测试注入。"""
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.sap_id = sap_id or "public"
        self.vqa_scene_type = vqa_scene_type or "vqa"
        self.timeout_seconds = timeout_seconds
        self.trust_env = trust_env
        self.transport = transport

    @classmethod
    def from_settings(cls, settings: Settings) -> "MaterialSubagentClient":
        """从已校验的 Settings 构建客户端，避免散落读取环境变量。"""
        active = settings.for_material_model()
        if active.material_model_transport != "subagent":
            raise ValueError("当前材料模型模式不是 subagent。")
        return cls(
            base_url=active.material_subagent_url,
            token=active.material_subagent_token,
            sap_id=active.material_subagent_sap_id,
            vqa_scene_type=active.material_subagent_vqa_scene_type,
            timeout_seconds=active.material_model_timeout_seconds,
            trust_env=active.material_subagent_trust_env,
        )

    def _auth_headers(self) -> dict[str, str]:
        """构造网关唯一接受的 cookie 鉴权头。"""
        return {"cookie": f"x-aicode-token={self._token}"}

    def _client_options(self, *, async_mode: bool) -> dict[str, Any]:
        """统一超时、重定向禁用与取消钩子，确保 3xx 重定向不会泄漏 Cookie。"""
        timeout = httpx.Timeout(self.timeout_seconds, connect=10.0)
        hooks = (
            {"request": [check_async_model_request], "response": [guard_async_model_response]}
            if async_mode
            else {"request": [check_model_request], "response": [guard_model_response]}
        )
        options: dict[str, Any] = {
            "base_url": self.base_url,
            "headers": self._auth_headers(),
            "timeout": timeout,
            "trust_env": self.trust_env,
            "follow_redirects": False,
            "event_hooks": hooks,
        }
        if self.transport is not None:
            options["transport"] = self.transport
        return options

    @staticmethod
    def _vqa_payload(
        raw: bytes,
        doc_type: str,
        file_key: str,
        prompt: str,
        *,
        session_id: str,
        system_prompt: str = "",
    ) -> dict[str, Any]:
        """按文档契约拼装 VQA 请求，严格使用 `data:{pdf|docx|pptx};base64,` 前缀。"""
        encoded = base64.b64encode(raw).decode("ascii")
        payload: dict[str, Any] = {
            "session_id": session_id,
            "file_key": file_key,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:{doc_type};base64,{encoded}"}},
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }
        if system_prompt:
            payload["system_prompt"] = system_prompt
        return payload

    async def aensure_uploaded(
        self,
        client: httpx.AsyncClient,
        raw: bytes,
        ext: str,
        media_type: str,
        *,
        scene_type: str,
    ) -> str:
        """异步检查 OSS 对象是否已存在，仅在不存在时上传，返回幂等 `file_key`。"""
        file_key = make_file_key(raw, ext)
        try:
            exists_resp = await client.post(
                "/file/exists",
                json={"file_key": file_key, "scene_type": scene_type},
            )
            exists_data = _raise_for_http_or_envelope(exists_resp, expect_json=True) or {}
            body = exists_data.get("body")
            exist_status = body.get("exist_status") if isinstance(body, dict) else None
            if not isinstance(exist_status, bool):
                raise MaterialSubagentError(
                    "内部多模态服务文件检查返回格式无效，请检查网关配置。",
                    code="INVALID_EXISTS_BODY", retryable=False,
                )
            if exist_status:
                return file_key
            upload_resp = await client.post(
                "/file/upload",
                data={"custom_name": file_key, "scene_type": scene_type},
                files={"file": (file_key, raw, media_type)},
            )
            _raise_for_http_or_envelope(upload_resp, expect_json=True)
            return file_key
        except MaterialSubagentError:
            raise
        except httpx.HTTPError as exc:
            raise _transport_error(exc, connected=False) from exc

    def ensure_uploaded(
        self,
        client: httpx.Client,
        raw: bytes,
        ext: str,
        media_type: str,
        *,
        scene_type: str,
        should_cancel: Callable[[], bool] | None = None,
    ) -> str:
        """同步检查并按需上传文件至 OSS，供后台 UI 设计生成线程复用。"""
        if should_cancel and should_cancel():
            raise MaterialSubagentCancelled("用户已停止本次多模态材料分析。")
        file_key = make_file_key(raw, ext)
        try:
            exists_resp = client.post(
                "/file/exists",
                json={"file_key": file_key, "scene_type": scene_type},
            )
            exists_data = _raise_for_http_or_envelope(exists_resp, expect_json=True) or {}
            body = exists_data.get("body")
            exist_status = body.get("exist_status") if isinstance(body, dict) else None
            if not isinstance(exist_status, bool):
                raise MaterialSubagentError(
                    "内部多模态服务文件检查返回格式无效，请检查网关配置。",
                    code="INVALID_EXISTS_BODY", retryable=False,
                )
            if exist_status:
                return file_key
            if should_cancel and should_cancel():
                raise MaterialSubagentCancelled("用户已停止本次多模态材料分析。")
            upload_resp = client.post(
                "/file/upload",
                data={"custom_name": file_key, "scene_type": scene_type},
                files={"file": (file_key, raw, media_type)},
            )
            _raise_for_http_or_envelope(upload_resp, expect_json=True)
            return file_key
        except (MaterialSubagentError, MaterialSubagentCancelled):
            raise
        except httpx.HTTPError as exc:
            raise _transport_error(exc, connected=False) from exc

    async def astream_image(
        self,
        raw: bytes,
        ext: str,
        media_type: str,
        user_input: str,
        *,
        uuid: str = "public",
        on_event: SubagentEventCallback | None = None,
        max_chars: int = 60_000,
    ) -> str:
        """异步上传（幂等去重）并流式调用 `/model/multi-modal/stream` 识别单张图片。"""
        connected = False
        accumulator = _StreamAccumulator(max_chars=max_chars, mode="image")
        async with httpx.AsyncClient(**self._client_options(async_mode=True)) as client:
            file_key = await self.aensure_uploaded(
                client, raw, ext, media_type, scene_type=IMAGE_SCENE_TYPE,
            )
            payload = {
                "uuid": uuid or "public",
                "file_key": file_key,
                "user_input": user_input,
                "sap_id": self.sap_id,
            }
            try:
                async with aconnect_sse(client, "POST", "/model/multi-modal/stream", json=payload) as source:
                    content_type = source.response.headers.get("content-type", "").lower()
                    if source.response.is_error or "application/json" in content_type:
                        await source.response.aread()
                        _raise_for_http_or_envelope(source.response, expect_json=True)
                    connected = True
                    await _notify_async(on_event, "connected", None)
                    async for sse in source.aiter_sse():
                        frame = _parse_sse_frame(sse.data)
                        if frame is None:
                            continue
                        emitted = accumulator.consume(frame)
                        if emitted is not None:
                            await _notify_async(on_event, emitted[0], emitted[1])
                        if accumulator.finished:
                            break
            except MaterialSubagentError:
                raise
            except (httpx.HTTPError, SSEError) as exc:
                raise _transport_error(exc, connected=connected) from exc
        return accumulator.finalize()

    def stream_image(
        self,
        raw: bytes,
        ext: str,
        media_type: str,
        user_input: str,
        *,
        uuid: str = "public",
        should_cancel: Callable[[], bool] | None = None,
        on_token: Callable[[str], None] | None = None,
        max_chars: int = 60_000,
    ) -> str:
        """同步上传并流式调用 `/model/multi-modal/stream`，每帧检查取消信号。"""
        connected = False
        accumulator = _StreamAccumulator(max_chars=max_chars, mode="image")
        with httpx.Client(**self._client_options(async_mode=False)) as client:
            file_key = self.ensure_uploaded(
                client, raw, ext, media_type, scene_type=IMAGE_SCENE_TYPE, should_cancel=should_cancel,
            )
            if should_cancel and should_cancel():
                raise MaterialSubagentCancelled("用户已停止本次多模态材料分析。")
            payload = {
                "uuid": uuid or "public",
                "file_key": file_key,
                "user_input": user_input,
                "sap_id": self.sap_id,
            }
            try:
                with connect_sse(client, "POST", "/model/multi-modal/stream", json=payload) as source:
                    content_type = source.response.headers.get("content-type", "").lower()
                    if source.response.is_error or "application/json" in content_type:
                        source.response.read()
                        _raise_for_http_or_envelope(source.response, expect_json=True)
                    connected = True
                    for sse in source.iter_sse():
                        if should_cancel and should_cancel():
                            raise MaterialSubagentCancelled("用户已停止本次多模态材料分析。")
                        frame = _parse_sse_frame(sse.data)
                        if frame is None:
                            continue
                        emitted = accumulator.consume(frame)
                        if emitted is not None and emitted[0] == "token" and on_token is not None:
                            on_token(emitted[1])
                        if accumulator.finished:
                            break
            except (MaterialSubagentError, MaterialSubagentCancelled):
                raise
            except (httpx.HTTPError, SSEError) as exc:
                raise _transport_error(exc, connected=connected) from exc
        return accumulator.finalize()

    async def astream_document(
        self,
        raw: bytes,
        doc_type: str,
        media_type: str,
        prompt: str,
        *,
        session_id: str,
        system_prompt: str = "",
        on_event: SubagentEventCallback | None = None,
        max_chars: int = 50_000,
    ) -> str:
        """异步上传并流式调用 `/model/vqa/{pdf|docx|pptx}/stream` 理解文档。"""
        normalized_type = doc_type.strip().lstrip(".").lower()
        if normalized_type not in VQA_DOC_TYPES:
            raise ValueError(f"不支持的文档 VQA 类型：{doc_type}")
        connected = False
        accumulator = _StreamAccumulator(max_chars=max_chars, mode="document")
        async with httpx.AsyncClient(**self._client_options(async_mode=True)) as client:
            file_key = await self.aensure_uploaded(
                client, raw, normalized_type, media_type, scene_type=self.vqa_scene_type,
            )
            payload = self._vqa_payload(
                raw, normalized_type, file_key, prompt,
                session_id=session_id, system_prompt=system_prompt,
            )
            path = f"/model/vqa/{normalized_type}/stream"
            try:
                async with aconnect_sse(client, "POST", path, json=payload) as source:
                    content_type = source.response.headers.get("content-type", "").lower()
                    if source.response.is_error or "application/json" in content_type:
                        await source.response.aread()
                        _raise_for_http_or_envelope(source.response, expect_json=True)
                    connected = True
                    await _notify_async(on_event, "connected", None)
                    async for sse in source.aiter_sse():
                        frame = _parse_sse_frame(sse.data)
                        if frame is None:
                            continue
                        emitted = accumulator.consume(frame)
                        if emitted is not None:
                            await _notify_async(on_event, emitted[0], emitted[1])
                        if accumulator.finished:
                            break
            except MaterialSubagentError:
                raise
            except (httpx.HTTPError, SSEError) as exc:
                raise _transport_error(exc, connected=connected) from exc
        return accumulator.finalize()

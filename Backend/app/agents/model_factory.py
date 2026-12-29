import os
from typing import Any
from copy import deepcopy

import httpx
from langchain_openai import ChatOpenAI
from langchain_core.language_models.chat_models import BaseChatModel
from app.agents.transmit_chat_model import TransmitChatModel

from app.compat.provider_compat import require_chat_anthropic
from app.config import Settings
from app.agents.model_request_headers import OpenCodeGoChatAnthropic, OpenCodeGoChatOpenAI
from app.services.model_output_logger import ModelOutputLogHandler
from app.services.model_request_cancellation import (
    check_model_request, guard_model_response,
    check_async_model_request, guard_async_model_response,
)


def _model_callbacks(settings: Settings):
    """保留模型输出日志，按需附加终态 Usage 观察器。"""
    from app.observability.telemetry import enabled

    callbacks = [ModelOutputLogHandler()] if settings.model_output_log_enabled else []
    if enabled():
        try:
            from app.observability.model_usage_callback import BuildModelUsageCallback

            direct = settings.model_transport == "direct"
            callbacks.append(BuildModelUsageCallback(
                settings.model_provider if direct else None,
                settings.model_api_name if direct else None,
                transport=settings.model_transport,
            ))
        except Exception:
            pass
    return callbacks or None


def thinking_disabled_kwargs() -> dict[str, Any]:
    """按 MODEL_DISABLE_THINKING 开关返回关闭思考的 extra_model_kwargs。"""

    if os.getenv("MODEL_DISABLE_THINKING", "").strip().lower() in {"1", "true", "yes"}:
        return {"thinking": {"type": "disabled"}}
    return {}


def create_chat_model(
    settings: Settings,
    *,
    max_tokens_override: int | None = None,
    max_retries_override: int | None = None,
    timeout_seconds_override: float | None = None,
    extra_model_kwargs: dict | None = None,
) -> BaseChatModel:
    """根据 provider 和调用级覆盖创建聊天模型，不回写全局 Settings。

    MODEL_TRANSPORT 选择直连或 AG-UI 转发；直连支持 openai 与 anthropic。
    转发分支只使用服务连接，不读取直连凭据，也不在失败时回退直连。
    override 为 None 时沿用全局值；max_retries_override 直接作为 SDK 的
    max_retries，0 表示显式关闭 SDK retry。
    OpenAI 兼容协议的 timeout 同步作用于模型与两个 HTTP 客户端，连接超时仍
    保持原有的 30 秒。

    extra_model_kwargs 可传入额外的模型参数，通过 extra_body 包裹后随 HTTP 请求体
    发送。用于 UI 设计稿生成等场景关闭推理模型的 thinking（如 GLM-5.2 的
    {"thinking": {"type": "disabled"}, "reasoning_effort": "none"}）。
    model_kwargs 会被 SDK 解包为 create() 方法的 keyword arguments，非标准
    参数会 TypeError；extra_body 是 Anthropic 和 OpenAI SDK 都支持的标准参数，
    其内容会被合并进 HTTP 请求体，不被 SDK 方法签名校验。网关不认识时被忽略。
    """

    if settings.model_transport == "transmit":
        return TransmitChatModel(
            transmit_url=settings.model_transmit_url,
            transmit_token=settings.model_transmit_token,
            trust_env=settings.model_transmit_trust_env,
            spaid=settings.model_transmit_spaid,
            temperature=settings.default_temperature,
            max_tokens=settings.default_max_tokens if max_tokens_override is None else max_tokens_override,
            max_retries=settings.model_max_retries if max_retries_override is None else max_retries_override,
            timeout_seconds=settings.model_timeout_seconds if timeout_seconds_override is None else timeout_seconds_override,
            extra_body=deepcopy(extra_model_kwargs) if extra_model_kwargs else None,
            callbacks=_model_callbacks(settings),
        )
    if settings.model_transport != "direct":
        raise ValueError("MODEL_TRANSPORT must be direct or transmit")
    if settings.model_provider not in {"openai", "anthropic"}:
        raise ValueError("MODEL_PROVIDER must be openai or anthropic")
    if not settings.model_api_key:
        raise RuntimeError(
            "Missing model API key. Set MODEL_API_KEY, or OPENAI_API_KEY for compatibility."
        )

    # 不能用 `override or default`，因为 0 是关闭 SDK 重试的合法配置。
    max_tokens = (
        settings.default_max_tokens
        if max_tokens_override is None
        else max_tokens_override
    )
    max_retries = (
        settings.model_max_retries
        if max_retries_override is None
        else max_retries_override
    )
    timeout_seconds = (
        settings.model_timeout_seconds
        if timeout_seconds_override is None
        else timeout_seconds_override
    )
    timeout = httpx.Timeout(
        timeout=timeout_seconds,
        connect=30.0,
    )

    # 非标准参数（如 thinking/reasoning_effort）通过 extra_body 传递：
    # extra_body 的内容会直接合并进 HTTP 请求体，不被 SDK 方法签名校验，
    # 网关透传给 GLM 可关闭思考。ChatOpenAI/ChatAnthropic 都有顶层
    # extra_body 字段，直接传给构造函数；嵌在 model_kwargs 里会触发
    # UserWarning（Parameters {'extra_body'} should be specified explicitly）。
    extra_body = dict(extra_model_kwargs) if extra_model_kwargs else None

    callbacks = _model_callbacks(settings)
    from app.observability.telemetry import enabled

    openai_class = OpenCodeGoChatOpenAI if settings.model_opencode_go_headers_enabled else ChatOpenAI
    sync_hooks = {"request": [check_model_request], "response": [guard_model_response]}
    async_hooks = {"request": [check_async_model_request], "response": [guard_async_model_response]}
    telemetry_enabled = enabled()
    if telemetry_enabled:
        from app.agents.direct_model_observation import (
            ObservedChatOpenAI,
            ObservedOpenCodeGoChatOpenAI,
            async_direct_headers_received, async_direct_request_started,
            direct_headers_received, direct_request_started,
        )

        openai_class = ObservedOpenCodeGoChatOpenAI if settings.model_opencode_go_headers_enabled else ObservedChatOpenAI
        sync_hooks["request"].append(direct_request_started)
        sync_hooks["response"].append(direct_headers_received)
        async_hooks["request"].append(async_direct_request_started)
        async_hooks["response"].append(async_direct_headers_received)

    if settings.model_provider == "anthropic":
        # 仅在显式选择 Anthropic 原生协议时解析真实 ChatAnthropic，未安装时抛出清晰中文提示。
        base_chat_anthropic = require_chat_anthropic()
        anthropic_class = OpenCodeGoChatAnthropic if settings.model_opencode_go_headers_enabled else base_chat_anthropic
        if telemetry_enabled:
            from app.agents.direct_model_observation import (
                ObservedChatAnthropic,
                ObservedOpenCodeGoChatAnthropic,
            )

            anthropic_class = (
                ObservedOpenCodeGoChatAnthropic
                if settings.model_opencode_go_headers_enabled
                else ObservedChatAnthropic
            )
        if anthropic_class is None:
            anthropic_class = require_chat_anthropic()
        # Anthropic 原生协议：走 /v1/messages，使用 x-api-key + anthropic-version 鉴权
        # 注意 ChatAnthropic 的字段名与 ChatOpenAI 不同：anthropic_api_url / anthropic_api_key
        # 显式传 max_tokens：ChatAnthropic 默认 None 会让 Anthropic SDK 退回 1024，
        # 对需要输出代码 + 最终 task_results JSON 的 Deep Agent 远远不够，会被截断。
        # ChatAnthropic 有原生 thinking 字段，直接设置才能进入请求体 payload；
        # 通过 extra_body 传递时不会设置原生字段，thinking 不会被关闭。
        anthropic_extra: dict[str, Any] = {}
        if extra_model_kwargs and "thinking" in extra_model_kwargs:
            anthropic_extra["thinking"] = extra_model_kwargs["thinking"]
        headers = {"anthropic-version": settings.anthropic_api_version}
        headers.update(settings.model_custom_headers)
        return anthropic_class(
            model=settings.model_api_name,
            anthropic_api_url=settings.model_base_url,
            anthropic_api_key=settings.model_api_key,
            default_headers=headers,
            temperature=settings.default_temperature,
            max_tokens=max_tokens,
            default_request_timeout=timeout_seconds,
            max_retries=max_retries,
            # streaming 必须始终为 True：requirements_analyzer / planner /
            # product_planner 等用 runnable.stream() 迭代 AIMessageChunk；
            # streaming=False 时返回完整 AIMessage，isinstance(chunk, AIMessageChunk)
            # 不匹配，chunk 被丢弃，最终返回空 messages 误报"未返回完整 JSON"。
            # model_output_log_enabled 只控制是否打印日志，不再复用为 streaming 开关。
            streaming=True,
            callbacks=callbacks,
            **anthropic_extra,
        )

    # OpenAI 兼容协议：走 /v1/chat/completions
    return openai_class(
        model=settings.model_api_name,
        base_url=settings.model_base_url,
        api_key=settings.model_api_key,
        temperature=settings.default_temperature,
        max_tokens=max_tokens,
        timeout=timeout_seconds,
        max_retries=max_retries,
        http_client=httpx.Client(
            trust_env=settings.model_trust_env,
            timeout=timeout,
            event_hooks=sync_hooks,
        ),
        http_async_client=httpx.AsyncClient(
            trust_env=settings.model_trust_env,
            timeout=timeout,
            event_hooks=async_hooks,
        ),
        streaming=True,
        callbacks=callbacks,
        extra_body=extra_body,
    )

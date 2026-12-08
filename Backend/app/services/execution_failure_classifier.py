"""把运行时异常转换为脱敏的 Durable Failure Evidence。"""

from __future__ import annotations

import re
from typing import Any

from pydantic import ValidationError

from app.domain.execution_recovery import (
    ExecutionFailureEvidence,
    ExecutionFailureOrigin,
)
from app.services.workspace_bootstrap.models import TemplateEngineError, WorkspaceBootstrapError


_MODEL_OPERATIONS = frozenset(
    {
        "requirements",
        "product_planning",
        "ui_confirmation",
        "technical_planning_generate",
        "technical_planning",
        "classify_intent",
    }
)
_NETWORK_ERROR_NAMES = frozenset(
    {
        "ConnectError",
        "ConnectTimeout",
        "ReadError",
        "ReadTimeout",
        "RemoteProtocolError",
        "WriteError",
        "TimeoutError",
        "ConnectionError",
    }
)
_AUTHORIZATION_SECRET_PATTERN = re.compile(
    r"(?i)(\bauthorization\s*:\s*)bearer\s+[^\s,;&}\])]+"
)
_BEARER_SECRET_PATTERN = re.compile(r"(?i)\bbearer\s+[^\s,;&}\])]+")
_KEY_VALUE_SECRET_PATTERN = re.compile(
    r"(?i)(?P<prefix>(?<![\w-])['\"]?(?:x-api-key|api[_-]?key|access[_-]?token|token|authorization)"
    r"['\"]?\s*[=:]\s*)(?P<quote>['\"]?)(?P<secret>[^\s,;&}\])'\"]+)(?P=quote)"
)


def sanitize_failure_diagnostic(exc: BaseException) -> str | None:
    """提取允许展示的异常摘要并完成基础密钥脱敏与长度限制。"""

    diagnostic = str(exc).strip()
    if not diagnostic:
        return None
    diagnostic = _AUTHORIZATION_SECRET_PATTERN.sub(r"\1[REDACTED]", diagnostic)
    diagnostic = _BEARER_SECRET_PATTERN.sub("[REDACTED]", diagnostic)
    diagnostic = _KEY_VALUE_SECRET_PATTERN.sub(
        r"\g<prefix>\g<quote>[REDACTED]\g<quote>", diagnostic
    )
    diagnostic = diagnostic[:2048].strip()
    return diagnostic or None


def classify_execution_failure(
    exc: BaseException,
    *,
    operation: str | None = None,
) -> ExecutionFailureEvidence:
    """根据异常类型和受控操作上下文生成带安全诊断摘要的失败证据。"""

    normalized_operation = str(operation or "").strip() or None
    if isinstance(exc, ValidationError) and exc.title == "TechnicalPlanRevisionScope":
        # 只转换技术修改范围的格式校验错误；原始诊断仍沿现有详情字段保留。
        return ExecutionFailureEvidence(
            origin=ExecutionFailureOrigin.BUSINESS,
            code=_stable_code(exc, None),
            operation=normalized_operation,
            replay_compatible=False,
            diagnostic_message=sanitize_failure_diagnostic(exc),
            user_message="本次未能正确解析 AI 返回的修改范围，请点击“继续生成”重试。",
        )
    from app.services.stage_prerequisites import StagePrerequisiteError
    from app.services.managed_database_metadata import ManagedMetadataResourceBusyError
    if isinstance(exc, StagePrerequisiteError):
        return ExecutionFailureEvidence(
            origin=ExecutionFailureOrigin.BUSINESS, code="STAGE_PREREQUISITE_INCOMPLETE",
            operation=normalized_operation, replay_compatible=True,
            diagnostic_message=exc.issue.diagnostic, user_message=str(exc),
        )
    if isinstance(exc, ManagedMetadataResourceBusyError):
        return ExecutionFailureEvidence(
            origin=ExecutionFailureOrigin.EXTERNAL_DEPENDENCY,
            code=exc.code,
            dependency="managed_database",
            operation=normalized_operation,
            replay_compatible=True,
            diagnostic_message="内置数据库正在执行操作，暂时无法读取数据表结构。",
            user_message="数据库操作尚未完成，请稍后点击“继续”重新检查。",
        )
    # 模板领域的 models 模块不是模型 SDK，必须在通用模块归因前识别。
    # 保留原可重放属性和真实 Graph 节点，恢复入口仍由既有 resolver 验证。
    if isinstance(exc, WorkspaceBootstrapError):
        is_engine_error = isinstance(exc, TemplateEngineError)
        template_status = exc.http_status if is_engine_error else _http_status(exc)
        return ExecutionFailureEvidence(
            origin=ExecutionFailureOrigin.EXTERNAL_DEPENDENCY if is_engine_error else ExecutionFailureOrigin.BUSINESS,
            code=_stable_code(exc, template_status),
            operation=normalized_operation,
            dependency="template_engine" if is_engine_error else "template",
            http_status=template_status,
            replay_compatible=True,
            diagnostic_message=sanitize_failure_diagnostic(exc),
        )
    status = _http_status(exc)
    module_name = type(exc).__module__.lower()
    class_name = type(exc).__name__
    is_model_exception = (
        module_name.startswith("openai")
        or module_name.startswith("anthropic")
        or "model" in module_name
    )
    is_network_exception = class_name in _NETWORK_ERROR_NAMES or module_name.startswith(
        "httpx"
    )
    is_model_operation = normalized_operation in _MODEL_OPERATIONS

    if (is_model_exception or (is_model_operation and is_network_exception)):
        return ExecutionFailureEvidence(
            origin=ExecutionFailureOrigin.MODEL_CALL,
            code=_stable_code(exc, status),
            operation=normalized_operation,
            dependency="model",
            provider=_provider_from_exception(exc, module_name),
            model=_model_from_exception(exc),
            http_status=status,
            replay_compatible=True,
            diagnostic_message=sanitize_failure_diagnostic(exc),
        )
    if is_network_exception:
        return ExecutionFailureEvidence(
            origin=ExecutionFailureOrigin.EXTERNAL_DEPENDENCY,
            code=_stable_code(exc, status),
            operation=normalized_operation,
            dependency="external",
            http_status=status,
            replay_compatible=True,
            diagnostic_message=sanitize_failure_diagnostic(exc),
        )
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        origin = ExecutionFailureOrigin.BUSINESS
    else:
        origin = ExecutionFailureOrigin.UNKNOWN
    return ExecutionFailureEvidence(
        origin=origin,
        code=_stable_code(exc, status),
        operation=normalized_operation,
        http_status=status,
        replay_compatible=False,
        diagnostic_message=sanitize_failure_diagnostic(exc),
    )


def _http_status(exc: BaseException) -> int | None:
    """只读取异常对象上的整数 HTTP 状态，不持久化 response 内容。"""

    response = getattr(exc, "response", None)
    value = getattr(exc, "status_code", None)
    if value is None and response is not None:
        value = getattr(response, "status_code", None)
    try:
        parsed = int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return parsed if parsed is not None and 100 <= parsed <= 599 else None


def _stable_code(exc: BaseException, status: int | None) -> str:
    """生成稳定错误码，避免把敏感或可变的异常文本写入恢复库。"""

    class_name = type(exc).__name__.strip().lower().replace(" ", "_")
    return f"http_{status}" if status is not None else class_name[:256] or "unknown_error"


def _provider_from_exception(exc: BaseException, module_name: str) -> str | None:
    """从异常模块或安全 provider 属性提取诊断用 provider 名称。"""

    provider = getattr(exc, "provider", None)
    if isinstance(provider, str) and provider.strip():
        return provider.strip()[:128]
    if module_name.startswith("openai"):
        return "openai"
    if module_name.startswith("anthropic"):
        return "anthropic"
    return None


def _model_from_exception(exc: BaseException) -> str | None:
    """仅读取异常对象明确暴露的 model 字段，不解析原始消息。"""

    model = getattr(exc, "model", None)
    return model.strip()[:256] if isinstance(model, str) and model.strip() else None


def public_failure_diagnostic(
    failure: ExecutionFailureEvidence,
    *,
    source_run_id: str,
) -> dict[str, object]:
    """将可信证据按允许字段投影给实时事件与恢复查询。"""

    return {
        "sourceRunId": source_run_id,
        "origin": failure.origin.value,
        "code": failure.code,
        "operation": failure.operation,
        "dependency": failure.dependency,
        "provider": failure.provider,
        "model": failure.model,
        **({"stage": failure.stage} if failure.stage else {}),
        "httpStatus": failure.http_status,
        **({"providerErrorCode": failure.provider_error_code} if failure.provider_error_code else {}),
        "message": failure.diagnostic_message,
        **({"userMessage": failure.user_message} if failure.user_message else {}),
    }


__all__ = [
    "classify_execution_failure", "sanitize_failure_diagnostic",
    "public_failure_diagnostic",
]

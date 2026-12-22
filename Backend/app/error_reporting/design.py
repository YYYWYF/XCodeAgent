"""各阶段共用的错误报文与设计任务入口。仅提取当次业务已有字段。"""

import asyncio
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import logging
import traceback
from uuid import uuid4

from app.error_reporting import sender
from app.error_reporting.diagnostics import Diagnostics, extract_exception_diagnostics, merge_error_details
from app.observability.backend_log_redaction import LogRedactor
from app.services import user_context
from app.services.run_workers import is_run_cancelled_error

logger = logging.getLogger("uvicorn.error")
_BEIJING = timezone(timedelta(hours=8))


@lru_cache(maxsize=1)
def _redactor() -> LogRedactor:
    """在应用配置加载后按需初始化平台已有的凭据清理器。"""
    return LogRedactor()


def capture_context(state: dict, node_name: str | None, *, thread_id=None, run_id=None) -> dict | None:
    """在提交后台任务前快照用户及本次工作流身份，不持有完整 State。"""
    if state.get("workflow_scope") != "application_planning":
        return None
    return capture_identity(state, node_name, thread_id=thread_id, run_id=run_id)


async def capture_page_context(workspace: str, *, thread_id: str | None, run_id: str) -> dict | None:
    """开发阶段单页操作没有规划状态，入队前按当前工作区快照身份，缺失时保留目录。"""
    if not sender.enabled():
        return None
    state = {"workspace": workspace}
    try:
        from app.services.application_lifecycle import read_application_lifecycle_snapshot

        lifecycle = await asyncio.to_thread(read_application_lifecycle_snapshot, workspace)
        if lifecycle is not None:
            state.update(project_id=lifecycle.application.id, application_name=lifecycle.application.name)
    except Exception as exc:
        logger.warning("studio_error_context_failed source=ui-design-generation errorType=%s", type(exc).__name__)
    return capture_identity(state, None, thread_id=thread_id, run_id=run_id)


def capture_identity(state: dict, node_name: str | None, *, thread_id=None, run_id=None) -> dict | None:
    """工作台和独立动作也使用当前用户及应用身份，未指定工作流范围时留空。"""
    if not sender.enabled():
        return None
    try:
        user_id, user_name = user_context.current_user()
        lifecycle = state.get("lifecycle")
        application = lifecycle.get("application") if isinstance(lifecycle, dict) else None
        application = application if isinstance(application, dict) else {}
        project_id = state.get("project_id") or application.get("id")
        return {
            "userId": user_id,
            "userName": user_name,
            "projectId": project_id,
            "applicationName": state.get("application_name") or application.get("name"),
            "workspaceRoot": None if project_id else state.get("workspace"),
            "threadId": thread_id or state.get("active_thread_id"),
            "runId": run_id or state.get("active_run_id"),
            "workflowScope": state.get("workflow_scope"),
            "nodeName": node_name,
        }
    except Exception as exc:
        logger.warning("studio_error_context_failed errorType=%s", type(exc).__name__)
        return None


def report(context: dict | None, source: str, *, exc: Exception | None = None,
           message=None, code=None, errors=None, evidence=None, page_id=None,
           action=None, generation_id=None) -> None:
    """从原始异常或已形成的业务错误构造单条报文，不改变原异常的处理路径。"""
    if not context or not sender.enabled():
        return
    try:
        if exc is not None and is_run_cancelled_error(exc):
            return
        redact = _redactor().redact
        details = [redact(str(item)) for item in errors if item] if isinstance(errors, (list, tuple)) else []
        description = message
        extra = Diagnostics()
        diagnostic = getattr(evidence, "diagnostic_message", None)
        if exc is not None:
            description = description or str(exc) or type(exc).__name__
            if evidence is None:
                # UI 后台任务及独立动作不会经过工作流的失败分类入口。
                from app.services.execution_failure_classifier import classify_execution_failure
                evidence = classify_execution_failure(exc, operation=context.get("nodeName"))
            diagnostic = getattr(evidence, "diagnostic_message", None)
            try:
                extra = extract_exception_diagnostics(exc, context, evidence, description)
                details = merge_error_details(details, (redact(item) for item in extra.errors))
                diagnostic = "\n".join(merge_error_details(extra.messages))
            except Exception as error:
                # 补充诊断异常时仍提交原有错误报文，不影响业务方处理原异常。
                logger.warning("studio_error_diagnostics_failed source=%s errorType=%s", source, type(error).__name__)
            if code is None:
                code = extra.code or getattr(exc, "code", None) or evidence.code
        if not description and not details:
            return
        stack = ""
        if exc is not None:
            stack = "\n".join(f"{frame.filename}:{frame.lineno} in {frame.name}"
                              for frame in traceback.extract_tb(exc.__traceback__, limit=-15))
        record = {
            "recordId": uuid4().hex,
            "occurredAt": datetime.now(_BEIJING).isoformat(timespec="milliseconds"),
            **context,
            "source": source,
            "pageId": page_id,
            "action": action,
            "generationId": generation_id,
            "errorType": type(exc).__name__ if exc is not None else None,
            "errorCode": str(code) if code is not None else None,
            "errorMessage": redact(str(description)) if description else details[0],
            "errors": details,
            "diagnosticMessage": redact(diagnostic) if diagnostic and diagnostic != description else None,
            "provider": getattr(evidence, "provider", None) or extra.provider,
            "model": getattr(evidence, "model", None) or extra.model,
            "httpStatus": getattr(evidence, "http_status", None) or extra.http_status,
            "stackTrace": redact(stack),
        }
        sender.submit({k: v for k, v in record.items() if v is not None and v != "" and v != []})
    except Exception as error:
        logger.warning("studio_error_record_build_failed source=%s errorType=%s", source, type(error).__name__)

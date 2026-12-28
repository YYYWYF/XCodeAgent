"""独立业务动作的错误采集，仅消费本次请求和返回结果。"""

import logging

from app.error_reporting import sender
from app.error_reporting.design import capture_identity, report
from app.error_reporting.diagnostics import preview_errors
from app.error_reporting.planning import expected_plan_probe

logger = logging.getLogger("uvicorn.error")

# 仅覆盖应用旅程的协议，不接入遥测、日志抽屉和运维接口。
_ACTIONS = {
    "application-lifecycle", "application-config", "application-deletion", "application-development-planning",
    "requirement-material", "requirement-material-references", "requirement-spec-draft",
    "technical-plan-document", "technical-planning-conversation",
    "planning-stage-handoff", "workflow-run", "planning-thread-resolved",
    "ui-design-generation", "data-sources", "development-tables", "endpoint-designs", "builtin-authorization",
    "build-task-repair", "build-task-retry", "execution-recovery", "revision-preview", "conversation",
    "temporary-chat", "code-changes", "agent-files", "page-artifact",
    "preview-runtime", "version-publish",
    "version-control", "repository-branch", "iteration-service",
}
_INPUT_KEYS = {
    "application-config": "applicationConfig",
    "workflow-run": "applicationPlanningRecovery",
    "planning-thread-resolved": "applicationPlanningRecovery",
}

# 只排除已知的后台探测、状态同步和清理。文档审阅、创建前 check 等必要读取仍可阻塞操作。
_BACKGROUND_ACTIONS = {
    "application-lifecycle": {
        "get", "release_session_pending", "cleanup_session_failed_executions",
        # 启动和退出时自动补清历史会话，失败由主进程记录并重试，不阻断用户操作。
        "clear_development_session",
    },
    "workflow-run": {"get"},
    "ui-design-generation": {"get"},
    "page-artifact": {"get"},
    "build-task-repair": {"get"},
    "builtin-authorization": {"get", "resume"},
    "preview-runtime": {"get", "watch", "leave"},
    "revision-preview": {"get"},
    "version-control": {"inspect_pending_count"},
    "repository-branch": {"list", "list_local"},
}


def _mapping(value) -> dict:
    """输入校验本身失败时仍可提取有效的其他身份字段。"""
    return value if isinstance(value, dict) else {}


def _uninitialized_git_workspace(exc: Exception | None) -> bool:
    """确认 Git 未发现仓库且工作区没有 .git 入口，保留损坏仓库和不可访问目录的错误。"""
    from app.services.version_control import VersionControlError

    if not isinstance(exc, VersionControlError) or exc.repository_not_found_at is None:
        return False
    root = exc.repository_not_found_at
    try:
        if not root.is_dir():
            return False
        # worktree 的 .git 可能是文件，失效的符号链接也要视为已有入口。
        (root / ".git").lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def request_state(payload: dict, data: dict) -> dict:
    """解析尚未建立工作流状态时可用的应用身份。"""
    forwarded = _mapping(payload.get("forwardedProps"))
    # 新建应用尚未落盘，身份在 applicationLifecycle.application。工作流直接带 application。
    application = _mapping(data.get("application")) or _mapping(forwarded.get("application"))
    return {
        "workflow_scope": payload.get("workflowScope") or forwarded.get("workflowScope"),
        "project_id": data.get("applicationId") or data.get("projectId") or application.get("id")
                      or payload.get("projectId"),
        "application_name": application.get("appName") or application.get("name") or data.get("appName"),
        "workspace": data.get("workspaceRoot") or data.get("workspace") or forwarded.get("workspaceRoot")
                     or payload.get("workspaceRoot") or application.get("workspaceRoot"),
    }


def report_action(payload: dict, event_name: str, state_key: str, response: dict,
                  exc: Exception | None = None, *, code=None, message=None) -> None:
    """异常和直接返回的失败互斥，查询快照不重复采集历史结果。"""
    if not sender.enabled() or event_name not in _ACTIONS:
        return
    try:
        forwarded = _mapping(payload.get("forwardedProps"))
        raw = _mapping(forwarded.get(_INPUT_KEYS.get(event_name, state_key)))
        action = response.get("action") or raw.get("action") or forwarded.get("workflowAction")
        if isinstance(action, str) and action in _BACKGROUND_ACTIONS.get(event_name, ()):
            return
        if (event_name == "version-control" and action == "inspect_all"
                and raw.get("inspectionSource") == "uncommitted_auto_refresh"
                and _uninitialized_git_workspace(exc)):
            return
        if event_name == "application-lifecycle" and action == "workspace_attach":
            # 已知应用首次接入缺少生命周期时，前端会自动补建。损坏、归属冲突仍按失败处理。
            from app.services.application_lifecycle import ApplicationLifecycleMissingError
            if isinstance(exc, ApplicationLifecycleMissingError):
                return
        summary = _mapping(response.get("summary"))
        node = summary.get("phase")
        state = request_state(payload, raw)
        state["lifecycle"] = summary.get("lifecycle")
        details = []
        if exc is not None:
            if event_name == "technical-plan-document" and expected_plan_probe(raw, exc):
                return
            code = code or response.get("errorCode") or response.get("failureCode") or response.get("failureReason")
            if event_name == "application-config":
                details = [response.get("failureStage"), response.get("failureTarget")]
        elif event_name == "preview-runtime":
            if action in ("restart", "restart_backend", "stop", "stop_backend", "stop_frontend"):
                result = _mapping(response.get("launchResult"))
            elif action in ("diagnose", "confirm", "revise"):
                result = _mapping(response.get("repair"))
            else:
                return
            if result.get("status") != "failed":
                return
            message = result.get("message") or message
            details = preview_errors(result)
        elif response.get("status") == "failed":
            error = _mapping(response.get("error"))
            message = error.get("message") or summary.get("message") or response.get("message") or message
            code = error.get("code") or response.get("errorCode") or _mapping(response.get("result")).get("errorCode")
        else:
            return
        context = capture_identity(state, node, run_id=response.get("runId"), thread_id=response.get("threadId"))
        report(context, event_name, exc=exc, action=action, page_id=raw.get("pageId"),
               code=code, message=message, errors=details)
    except Exception as error:
        logger.warning("studio_error_action_failed source=%s errorType=%s", event_name, type(error).__name__)

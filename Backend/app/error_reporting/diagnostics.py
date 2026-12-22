"""只读提取当前报错携带的诊断信息，不修改工作流、恢复证据或用户提示。"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import json

from pydantic import ValidationError

from app.services.planning_issues import ValidationIssue
from app.services.planning_run_contracts import PlanningRunProjection


@dataclass
class Diagnostics:
    """保存本次报文的补充内容，不作为传输对象。"""

    messages: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    provider: str | None = None
    model: str | None = None
    http_status: int | None = None
    code: str | None = None


def merge_error_details(*groups) -> list[str]:
    """按首次出现顺序合并各来源，保留同码但任务或具体证据不同的问题。"""
    return list(dict.fromkeys(text for group in groups for text in group if isinstance(text, str) and text))


def extract_exception_chain(exc: BaseException):
    """从外到内跟随显式原因或未屏蔽的异常上下文，避免循环引用。"""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def _issues(values):
    """只接收现有规划问题对象或按同一合同序列化的校验信息。"""
    if isinstance(values, (tuple, list)):
        for item in values:
            if isinstance(item, ValidationIssue):
                yield item
            elif isinstance(item, Mapping):
                try:
                    # PlanningRun 会把嵌套对象冻结成 mappingproxy，校验时只复制外层容器。
                    yield ValidationIssue.model_validate(dict(item))
                except ValidationError:
                    continue


def format_validation_issue(issue: ValidationIssue) -> str:
    """把问题身份、实际错误描述和诊断详情整理为一条可检索文本。"""
    parts = [issue.code, issue.message, f"层级={issue.level}", f"分类={issue.category}"]
    for label, ids in (("规划单元", issue.unit_ids), ("任务ID", issue.task_ids),
                       ("重试单元", issue.retry_unit_ids)):
        if ids:
            parts.append(f"{label}={','.join(ids)}")
    parts.append("允许自动修复=" + ("是" if issue.retryable else "否"))
    if issue.details:
        details = issue.model_dump(mode="json")["details"]
        parts.append("详情=" + json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return " | ".join(parts)


def validation_errors(values) -> list[str]:
    """节点直接返回的校验列表与异常中的问题采用相同的格式。"""
    return [format_validation_issue(issue) for issue in _issues(values)]


def extract_planning_issues(exc: BaseException, snapshot: PlanningRunProjection | None, result: Diagnostics) -> None:
    """从本次失败取最终校验批次。global_issues 可能仍是上次发起修复时的问题。"""
    failure = snapshot.failure if snapshot is not None else None
    direct = list(_issues(getattr(exc, "issues", ())))
    if failure is not None:
        result.code = result.code or failure.code
        nested = list(_issues(failure.details.get("issues")))
        if nested:
            # 外层只是汇总，详情按原始校验项逐条保留，避免整批 JSON 再嵌套一遍。
            direct = [issue for issue in direct if issue != failure]
            direct.extend(nested)
        else:
            direct.append(failure)
    if not direct:
        return
    # 优先展示真正阻止自动修复的规则，仍保留同批次可重试的问题。
    first = next((issue for issue in direct if not issue.retryable), direct[0])
    summary = f"{first.code}，{first.message}"
    if failure is not None and failure.level == "global":
        summary = f"全局修复轮次={snapshot.global_repair_round} | {summary}"
    result.messages.append(summary)
    result.errors = merge_error_details(result.errors, (format_validation_issue(issue) for issue in direct))


def extract_exception_diagnostics(exc: Exception, context: dict, evidence, description: str) -> Diagnostics:
    """保留已有分类证据，补充底层异常及模型服务信息，拒绝串用其他执行的快照。"""
    from app.services.execution_failure_classifier import classify_execution_failure, sanitize_failure_diagnostic

    result = Diagnostics()
    for error in extract_exception_chain(exc):
        snapshot = getattr(error, "snapshot", None)
        if not isinstance(snapshot, PlanningRunProjection):
            snapshot = None
        elif (snapshot.workflow_run_id != context.get("runId") or snapshot.thread_id != context.get("threadId")):
            # 包装异常的 issues 和 cause 也可能来自同一旧快照。
            return result
        extract_planning_issues(error, snapshot, result)
        if error is exc:
            continue
        cause = classify_execution_failure(error, operation=context.get("nodeName"))
        result.provider = result.provider or cause.provider
        result.model = result.model or cause.model
        result.http_status = result.http_status or cause.http_status
        if not getattr(error, "issues", None):
            reason = sanitize_failure_diagnostic(error) or type(error).__name__
            code = getattr(error, "code", None)
            name = type(error).__name__ + (f" [{code}]" if code else "")
            result.messages.append(f"{name}: {reason}")
    diagnostic = getattr(evidence, "diagnostic_message", None)
    if diagnostic:
        # 既有诊断可能以整段用户提示开头，保留随后各轮实际诊断。
        extra = diagnostic if diagnostic != description else ""
        if extra.startswith(f"{description}\n"):
            extra = extra[len(description) + 1:]
        if extra:
            result.messages.append(extra)
    return result


def preview_errors(launch: dict) -> list[str]:
    """提取启动器已形成的失败阶段、定位和命令结果，不读取日志文件。"""
    details = [launch.get("failedStage") or launch.get("failed_stage")]
    for item in launch.get("diagnostics") or ():
        if not isinstance(item, dict):
            continue
        fields = [item.get(key) for key in ("stage", "category", "code", "message")]
        location = item.get("location")
        if isinstance(location, dict):
            fields.append(":".join(str(location[k]) for k in ("path", "line", "column") if location.get(k)))
        command = item.get("command")
        if isinstance(command, dict):
            if command.get("exitCode") is not None:
                fields.append(f"exitCode={command['exitCode']}")
            if command.get("timedOut"):
                fields.append("命令超时")
        fields.append(item.get("excerpt"))
        details.append(" | ".join(value for value in fields if isinstance(value, str) and value))
    return merge_error_details(details)

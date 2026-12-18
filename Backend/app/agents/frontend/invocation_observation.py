"""沿用 Build 埋点和前端 Trace 记录调用终态，不写入敏感模型正文。"""

from app.observability.build_instrumentation import record_agent_invocation
from app.services.build_invocation_failure import classify_invocation_failure


def record_frontend_invocation(result, scope, trace, tasks):
    """在 Scope 清理前记录正式步骤、Provider 用量与成功完成的任务身份。"""
    completed = [identity for identity, status in scope.outcomes.items()
                 if status in {"completed", "already_satisfied"} and scope.evidence.get(identity)]
    failure = None if len(scope.completed_reports) == len(tasks) else classify_invocation_failure(result)
    fields = {
        "failure_category": failure,
        "finish_reason": result.finish_reason, "stop_reason": result.stop_reason,
        "model_name": result.model_name, "model_name_source": result.model_name_source,
        "usage": result.usage,
        "output_tokens": result.usage.get("completion_tokens", result.usage.get("output_tokens")),
        "max_output_tokens": result.max_output_tokens, "current_step": result.current_step,
        "tool_calls_count": result.tool_calls_count, "completed_task_ids": completed,
        "failed_task_ids": [task["id"] for task in tasks if task["id"] not in completed and (
            failure or scope.outcomes.get(task["id"]) == "failed"
        )],
        "changed_files": None,
    }
    record_agent_invocation(fields)
    if trace:
        trace.frontend_event("frontend_invocation_result", **fields)


def record_invocation_file_facts(results):
    """文件差异核验后补记最终失败分类与真实变更，缺失证据保持 null。"""
    for result in results:
        detail = result.get("failure_detail")
        execution = detail.get("execution") if isinstance(detail, dict) else None
        if isinstance(execution, dict):
            record_agent_invocation({
                "task_id": result["task_id"], "failure_category": result.get("failure_category"),
                "current_step": execution.get("current_step"),
                "changed_files": execution.get("changed_files"),
            })

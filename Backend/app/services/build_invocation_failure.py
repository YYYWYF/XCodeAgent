"""在任务 JSON 解析之前，根据可信模型终态生成确定性失败结果。"""

from app.agents.invocation_result import AgentInvocationResult
from app.agents.messages import NO_AGENT_TEXT


FAILURE_REASONS = {
    "model_output_truncated": "模型在当前阶段达到输出长度上限，未能完成任务。",
    "empty_agent_response": "模型未返回有效结果，任务未能继续。",
    "model_timeout": "模型响应超时，当前任务未完成。",
    "model_invocation_error": "模型服务暂时无法完成本次请求。",
    "invalid_structured_response": "模型未能正确提交任务执行结果。",
    "runner_protocol_error": "Agent 未能按要求完成当前任务。",
    "cancelled": "本次任务已被主动停止。",
}


def classify_invocation_failure(result: AgentInvocationResult | None) -> str | None:
    """只按明确终止信号判断截断；Token 数和空正文均不能证明截断。"""
    if result is None:
        return None
    if result.finish_reason == "length" or result.stop_reason == "max_tokens":
        return "model_output_truncated"
    if result.invocation_error in {"model_timeout", "model_invocation_error"}:
        return result.invocation_error
    if result.final_message_has_text is False or not result.text.strip() or result.text == NO_AGENT_TEXT:
        return "empty_agent_response"
    return None


def invocation_failure_report(task: dict, result: AgentInvocationResult, category: str) -> dict:
    """构造无文件变更断言的失败报告，真实 diff 由外层平台继续核验。"""
    reason = FAILURE_REASONS[category]
    if category == "model_output_truncated" and result.current_step == 1 and task["id"] == result.current_task_id:
        reason = "模型在任务理解阶段达到输出长度上限，未能完成当前任务的分析与执行准备。"
    return {"task_id": task["id"], "status": "failed", "summary": reason,
            "failure_category": category, "failure_reason": reason}

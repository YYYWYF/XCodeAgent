"""二次修改的执行中澄清。只从当前会话的服务端现场恢复任务和授权。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CodingReply(BaseModel):
    """从现有 AG-UI 问答及来源引用中提取一次纯文本回答。"""

    model_config = ConfigDict(str_strip_whitespace=True, strict=True)

    thread_id: str = Field(min_length=1, max_length=512)
    run_id: str = Field(min_length=1, max_length=512)
    answer: str = Field(min_length=1, max_length=16_000)


def coding_reply(forwarded: dict[str, Any]) -> CodingReply | None:
    """只消费执行中问题的答案，入口澄清和确认仍按原协议处理。"""
    answers = forwarded.get("clarificationAnswers")
    if not isinstance(answers, dict) or "coding_clarification" not in answers:
        return None
    reference = forwarded.get("resumeReference")
    if not isinstance(reference, dict) or len(answers) != 1:
        raise ValueError("请单独回答当前代码修改问题，并提供原会话引用。")
    return CodingReply(
        thread_id=reference.get("threadId"), run_id=reference.get("runId"),
        answer=answers["coding_clarification"],
    )


def resume_coding_reply(
    reply: CodingReply, values: dict[str, Any], *, thread_id: str,
    original_request: str | None, target: dict[str, Any],
) -> dict[str, Any]:
    """校验问题归属和有效期，用服务端阶段恢复原任务，不接受客户端指定执行节点。"""
    card = values.get("clarification") or {}
    if (
        reply.thread_id != thread_id or values.get("active_thread_id") != thread_id
        or reply.run_id != values.get("active_run_id")
        or values.get("status") != "requires_user_input"
        or values.get("conversation_intent") != "implementation_fix"
        or card.get("mode") != "coding_clarification"
    ):
        raise ValueError("当前修改问题已失效或不属于本次会话，请查看最新问题。")
    request = str(values.get("request") or "").strip()
    saved_target = values.get("change_target") or {}
    if not request or (original_request and original_request.strip() != request) or (target and target != saved_target):
        raise ValueError("补充回答与原修改请求或目标不匹配。")

    # 返修提问时尚未消耗本轮次数，不允许仅凭答案退回可写范围更大的首次修改。
    repair = bool(values.get("revision_requests"))
    node = "direct_modification_repair" if repair else "execute_coding"
    stage = f"repair_{int(values.get('repair_iteration') or 0) + 1}" if repair else "coding"
    result = (values.get("direct_stage_results") or {}).get(stage) or {}
    if result.get("status") != "requires_clarification" or not result.get("question"):
        raise ValueError("当前执行阶段没有可回答的修改问题。")
    turn = {
        "question": result["question"], "answer": reply.answer,
        "progress": str(result.get("summary") or "")[:1000],
    }
    return {
        "request": request, "change_target": saved_target,
        "direct_coding_answers": [*values.get("direct_coding_answers", []), turn],
        "status": "in_progress", "phase": node, "direct_modification_resume_node": node,
        "message": "已收到补充说明，继续原修改。", "clarification": {},
        "direct_modification_result": {}, "timeline": [],
    }

"""保留模型明确报告的输出截断信号。"""


class PlanningOutputTruncated(ValueError):
    """模型明确因输出长度结束，区别于普通 Markdown 或业务校验错误。"""


def check_output_finish(message) -> None:
    """只根据 SDK 明确的长度终止原因触发缩批，不猜测网络错误或无效 Markdown。"""

    metadata = getattr(message, "response_metadata", {}) or {}
    if metadata.get("finish_reason") == "length" or metadata.get("stop_reason") == "max_tokens":
        raise PlanningOutputTruncated("模型达到输出长度上限，当前片段未提交。")

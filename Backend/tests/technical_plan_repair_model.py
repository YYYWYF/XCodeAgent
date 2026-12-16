"""首版规划全文修复的结构化模型替身。"""

from contextlib import contextmanager
import re
from unittest.mock import Mock, patch

from langchain_core.messages import AIMessage


def replace(path: str, old: str, new: str) -> dict:
    """构造一项绑定章节原文的替换。"""
    return {"op": "replace", "path": "/" + path, "expectedBefore": old, "value": new}


@contextmanager
def repair_model(*responses, agent=None):
    """只隔离外部调用，保留原提示、操作校验、基线比对和整批回放。"""
    replies = iter(responses)
    prompts = []

    def respond(prompt):
        """绑定本轮提示中的真实摘要，支持模拟非法批次和模型故障。"""
        prompts.append(prompt)
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        digest = re.search(r"(?m)^baseSha256=([0-9a-f]{64})$", prompt)[1]
        return {"raw": AIMessage(content=""), "parsed": {
            "schemaVersion": 1, "baseSha256": digest, "operations": reply,
        }}

    model = Mock()
    model.with_structured_output.return_value.invoke.side_effect = respond
    # 使用真实 Agent 循环时，结构化调用之后切换到脚本工具模型。
    models = [model] * len(responses) + ([agent] if agent is not None else [])
    with patch("app.agents.main.technical_plan_revision.create_chat_model", side_effect=models):
        yield prompts

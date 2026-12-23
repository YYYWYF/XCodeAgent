"""为来源推荐和表设计提供仅可读取候选结构的 Agent。"""

from collections.abc import Callable

from langchain.agents import create_agent
from langgraph.errors import GraphRecursionError

from app.agents.execution_control import RunCancellationMiddleware
from app.agents.main.planning_source_prompt import MATCH_RULES
from app.agents.main.technical_plan_fragment_output import check_output_finish
from app.agents.messages import _coerce_content_text
from app.agents.model_factory import create_chat_model, thinking_disabled_kwargs
from app.config import Settings


def recommend_source(prompt: str, read_source_structure: Callable[[str], str]) -> str:
    """在同一次 Agent 运行内读取候选结构，并取最终的结构化推荐文本。"""
    return run_structure_agent("planning-source-recommendation", MATCH_RULES, prompt, read_source_structure)


def run_structure_agent(name: str, rules: str, prompt: str, reader: Callable[[str], str] | None = None) -> str:
    """共享模型、只读工具、取消控制和单次推理的递归上限。"""
    model = create_chat_model(Settings.from_env(), extra_model_kwargs=thinking_disabled_kwargs())
    agent = create_agent(
        name=name,
        model=model,
        tools=[reader] if reader else [],
        system_prompt=rules,
        middleware=[RunCancellationMiddleware(model)],
    )
    try:
        result = agent.invoke({"messages": [{"role": "user", "content": prompt}]}, config={"recursion_limit": 40})
    except GraphRecursionError as exc:
        raise ValueError("来源核对达到处理上限，请缩小候选范围或手动选择来源。") from exc
    message = result["messages"][-1]
    check_output_finish(message)
    return _coerce_content_text(message.content).strip()

"""V1 决策模型评测适配器占位：第二阶段完成生产改造后接入。"""

from __future__ import annotations

from typing import Any

from tests.decision.adapters.base import AdapterResult, DecisionAdapter


class DecisionModelAdapter(DecisionAdapter):
    """第二阶段决策模型适配器骨架，第一阶段禁止伪造 V1 评测结果。"""

    name = "decision"

    def run_case(
        self,
        case: dict[str, Any],
        *,
        live: bool = False,
        execution_id: str | None = None,
    ) -> AdapterResult:
        """在第一阶段显式阻断调用，防止未接入真实决策模型时产生虚假对比。"""
        raise NotImplementedError(
            "DecisionModelAdapter (V1) 预留给第二阶段生产改造后接入；"
            "第一阶段仅运行 LegacyDecisionAdapter (V0) 基线。"
        )

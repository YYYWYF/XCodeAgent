from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ApplicationPlanningArtifact = Literal[
    "requirement_spec",
    "requirement_document",
    "ui_designs",
    "technical_plan",
]
ApplicationPlanningAction = Literal[
    "answer",
    "confirm",
    "revise",
    "ui_action",
    "edit_technical_plan",
    "enter_planning",
    "design_change",
]
PlanningConversationTarget = Literal["technical_planning", "requirements", "ui_confirmation"]


class ApplicationPlanningInteraction(BaseModel):
    """校验前端提交给当前创建规划中断点的显式交互。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    gate_id: str = Field(alias="gateId", min_length=1, max_length=256)
    artifact: ApplicationPlanningArtifact
    artifact_revision: str = Field(
        alias="artifactRevision",
        min_length=1,
        max_length=64,
    )
    action: ApplicationPlanningAction
    request: str = Field(default="", max_length=20000)
    conversation_target: PlanningConversationTarget | None = Field(default=None, alias="conversationTarget")
    answers: dict[str, Any] = Field(default_factory=dict)
    edited_requirement_spec: dict[str, Any] | None = Field(
        default=None,
        alias="editedRequirementSpec",
    )
    requirement_spec_feedback: str = Field(
        default="",
        alias="requirementSpecFeedback",
        max_length=20000,
    )
    ui_action: dict[str, Any] | None = Field(default=None, alias="uiAction")
    retry_advice: str = Field(default="", alias="retryAdvice", max_length=4000)

    @model_validator(mode="after")
    def validate_action_payload(self) -> "ApplicationPlanningInteraction":
        """校验动作与产物、文本及 UI 子动作之间的组合约束。"""

        if self.action == "edit_technical_plan":
            source = self.answers.get("markdown")
            digest = self.answers.get("sourceSha256")
            if (self.artifact != "technical_plan" or set(self.answers) != {"markdown", "sourceSha256"}
                    or not isinstance(source, str) or not source.strip() or not isinstance(digest, str) or len(digest) != 64):
                raise ValueError("编辑技术规划必须提供当前原文和版本摘要。")
        if self.action in {"revise", "design_change"} and not self.request.strip():
            raise ValueError("修改动作必须提供明确的修改要求。")
        if self.conversation_target is not None and self.action != "design_change":
            raise ValueError("执行目标只能用于自由输入，不能代替确认卡动作。")
        if self.conversation_target == "technical_planning":
            raise ValueError("请先完成上游确认并进入计划阶段，再执行技术规划。")
        if self.action == "ui_action":
            if self.artifact != "ui_designs" or not isinstance(self.ui_action, dict):
                raise ValueError("UI 动作必须绑定 ui_designs 并提供 uiAction。")
        elif self.action == "enter_planning":
            if self.artifact != "ui_designs":
                raise ValueError("进入计划阶段动作必须绑定已确认的 ui_designs。")
            if self.ui_action is not None:
                raise ValueError("进入计划阶段动作不能携带 uiAction。")
        elif self.ui_action is not None:
            raise ValueError("只有 ui_action 可以携带 uiAction。")
        if self.retry_advice and not self.is_technical_planning_retry():
            raise ValueError("只有技术规划模型失败重试可以携带 retryAdvice。")
        return self

    def is_technical_planning_retry(self) -> bool:
        """识别技术规划重试按钮的控制文案，实际动作仍由当前审阅门授权。"""

        return (
            self.artifact == "technical_plan"
            and self.action == "revise"
            and self.answers == {"planning_recovery": self.request}
        )


def application_planning_artifact_revision(value: Any) -> str:
    """为待确认产物生成稳定摘要，用于拒绝旧卡片和重复提交。"""

    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def application_planning_gate_id(
    artifact: ApplicationPlanningArtifact,
    revision: str,
) -> str:
    """组合当前产物和版本摘要，形成前后端共同校验的审阅门标识。"""

    return f"{artifact}:{revision}"

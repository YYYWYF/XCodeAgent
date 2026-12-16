"""截图视觉模型的严格需求候选结构，不把可见证据转换成技术实现。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class StrictScreenshotModel(BaseModel):
    """禁止模型增加未约定字段，同时支持既有 camelCase 协议。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _normalize_text_list(value: Any, primary_keys: tuple[str, ...], detail_keys: tuple[str, ...] = ()) -> Any:
    """保留模型标签与说明，异常结构继续交给严格字段校验。"""
    if not isinstance(value, list):
        return value
    normalized = []
    allowed = set(primary_keys) | set(detail_keys)
    for item in value:
        if not isinstance(item, dict) or set(item) - allowed:
            normalized.append(item)
            continue
        primary = next((item[key].strip() for key in primary_keys
                        if isinstance(item.get(key), str) and item[key].strip()), "")
        if not primary:
            normalized.append(item)
            continue
        details = []
        for key in detail_keys:
            detail = item.get(key)
            if detail in (None, ""):
                continue
            if not isinstance(detail, str):
                normalized.append(item)
                break
            detail = detail.strip()
            if detail and detail != primary and detail not in details:
                details.append(detail)
        else:
            normalized.append("：".join([primary, *details]))
    return normalized


class ScreenshotAppInfo(StrictScreenshotModel):
    """截图支持的应用基础信息，不决定平台认证配置。"""
    name: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=4000)
    target: str = "PC"
    menu_enabled: bool = True
    route_root_path: str = "/page"


class ScreenshotUserRole(StrictScreenshotModel):
    """截图可观察或有依据归纳的业务参与者。"""
    id: str = Field(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    isSystemRole: bool = False
    isInitialAdminRole: bool = False


class ScreenshotFeatureModule(StrictScreenshotModel):
    """截图反推的功能模块，不预设固定模块名称。"""
    id: str = Field(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=3000)
    priority: Literal["must", "should", "could", "wont"] = "must"


class ScreenshotPage(StrictScreenshotModel):
    """页面候选及逐项可见信息和交互证据。"""
    pageId: str = Field(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=200)
    path: str = Field(min_length=1, max_length=500)
    module_id: str = Field(validation_alias=AliasChoices("module_id", "moduleId"))
    description: str = Field(min_length=1, max_length=4000)
    visible_information: list[str] = Field(default_factory=list, max_length=80)
    visible_controls: list[str] = Field(default_factory=list, max_length=80)

    @field_validator("visible_information", "visible_controls", mode="before")
    @classmethod
    def normalize_visible_evidence(cls, value: Any) -> Any:
        """把带标签证据合并为完整字符串，拒绝无关对象结构。"""
        return _normalize_text_list(value, ("label", "name", "title", "text"),
                                    ("description", "value", "position", "location", "type"))


class ScreenshotEntityField(StrictScreenshotModel):
    """截图直接可见的业务信息项，不生成技术字段类型。"""
    label: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=1000)


class ScreenshotEntity(StrictScreenshotModel):
    """截图支持的业务对象及展示信息。"""
    id: str = Field(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=3000)
    module_id: str = Field(default="", validation_alias=AliasChoices("module_id", "moduleId"))
    fields: list[ScreenshotEntityField] = Field(default_factory=list, max_length=100)


class ScreenshotBusinessFlow(StrictScreenshotModel):
    """有截图依据的产品流程，证据不足时通过问题澄清。"""
    id: str = Field(pattern=r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=3000)
    steps: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("steps", mode="before")
    @classmethod
    def normalize_steps(cls, value: Any) -> Any:
        """保留步骤说明并统一为现有字符串证据契约。"""
        return _normalize_text_list(value, ("step", "text", "action"), ("description",))


class ScreenshotAuthorizationRequirements(StrictScreenshotModel):
    """权限开关只接受额外背景中的明确配置，不从截图猜测。"""
    enabled: bool = False
    restrictedPages: list[str] = Field(default_factory=list, max_length=100)
    restrictedOperations: list[str] = Field(default_factory=list, max_length=100)


class ScreenshotRequirementOutput(StrictScreenshotModel):
    """视觉模型返回的完整 RequirementSpec 候选及未决问题。"""
    version: Literal["0.1.0"] = "0.1.0"
    status: Literal["draft"] = "draft"
    generated_at: str = Field(min_length=1, max_length=100)
    app_info: ScreenshotAppInfo
    user_roles: list[ScreenshotUserRole] = Field(default_factory=list, max_length=100)
    feature_modules: list[ScreenshotFeatureModule] = Field(min_length=1, max_length=100)
    pages: list[ScreenshotPage] = Field(min_length=1, max_length=100)
    entities: list[ScreenshotEntity] = Field(default_factory=list, max_length=100)
    business_flows: list[ScreenshotBusinessFlow] = Field(default_factory=list, max_length=100)
    authorization_requirements: ScreenshotAuthorizationRequirements
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=100)
    clarification_questions: list[str] = Field(default_factory=list, max_length=100)
    unresolved_requirement_dimensions: list[str] = Field(default_factory=list, max_length=100)
    agent_note: str = Field(default="", max_length=6000)

    @field_validator("acceptance_criteria", "clarification_questions", "unresolved_requirement_dimensions", mode="before")
    @classmethod
    def normalize_summary_text(cls, value: Any) -> Any:
        """保留准则或问题的说明，异常形状不静默丢弃。"""
        return _normalize_text_list(value, ("criterion", "question", "dimension", "text"), ("description",))


class ScreenshotRecognitionResult(StrictScreenshotModel):
    """单图摘要和完整需求候选一起返回，避免再次识图补齐结构。"""
    pageName: str = Field(default="", max_length=100)
    observations: str = Field(min_length=1, max_length=4000)
    visualNotes: str = Field(default="", max_length=4000)
    recognition: ScreenshotRequirementOutput

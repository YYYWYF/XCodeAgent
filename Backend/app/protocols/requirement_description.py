"""新建应用前根据页面素材生成需求描述的独立 AG-UI 协议。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.services.requirement_description_generator import (
    MAX_HTML_CHARACTERS,
    MAX_HTML_DOCUMENTS,
    MAX_REQUIREMENT_DOCUMENT_BYTES,
    MAX_REQUIREMENT_DOCUMENT_CHARACTERS,
    MAX_REQUIREMENT_DOCUMENTS,
    MAX_SCREENSHOTS,
    MAX_SUPPLEMENT_CHARACTERS,
    REQUIREMENT_DESCRIPTION_MIN_TIMEOUT_SECONDS,
    generate_requirement_description,
)


EVENT_NAME = "requirement-description"
STATE_KEY = "requirementDescription"


class NamedMaterial(BaseModel):
    """限制素材文件名，避免空名称或超长文本进入模型消息。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        """清理文件名首尾空白并拒绝空白名称。"""
        normalized = value.strip()
        if not normalized:
            raise ValueError("素材文件名不能为空。")
        return normalized


class RequirementDescriptionHtml(NamedMaterial):
    """一份可独立引用的 HTML 源码。"""

    content: str = Field(min_length=1, max_length=MAX_HTML_CHARACTERS)

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value: str) -> str:
        """清理源码首尾空白并拒绝空 HTML。"""
        normalized = value.strip()
        if not normalized:
            raise ValueError("HTML 内容不能为空。")
        return normalized


class RequirementDescriptionScreenshot(NamedMaterial):
    """一张由后端再次校验真实格式的页面截图。"""

    mediaType: Literal["image/png", "image/jpeg", "image/webp"]
    base64: str = Field(min_length=1, max_length=7_500_000)


class RequirementDescriptionDocument(NamedMaterial):
    """一份由后端按格式提取正文的 DOCX、PDF 或文本需求文档。"""

    base64: str = Field(min_length=1, max_length=14_000_000)


class RequirementDescriptionInput(BaseModel):
    """允许多素材自由组合，但至少提供一类有效内容且不接收工作区。"""

    model_config = ConfigDict(extra="forbid")

    htmlDocuments: list[RequirementDescriptionHtml] = Field(
        default_factory=list, max_length=MAX_HTML_DOCUMENTS
    )
    screenshots: list[RequirementDescriptionScreenshot] = Field(
        default_factory=list, max_length=MAX_SCREENSHOTS
    )
    requirementDocuments: list[RequirementDescriptionDocument] = Field(
        default_factory=list, max_length=MAX_REQUIREMENT_DOCUMENTS
    )
    supplement: str = Field(default="", max_length=MAX_SUPPLEMENT_CHARACTERS)

    @field_validator("supplement")
    @classmethod
    def normalize_supplement(cls, value: str) -> str:
        """清理补充说明首尾空白，允许空字符串。"""
        return value.strip()

    @model_validator(mode="after")
    def require_any_material(self) -> "RequirementDescriptionInput":
        """拒绝四类素材全部为空的请求。"""
        if (
            not self.htmlDocuments
            and not self.screenshots
            and not self.requirementDocuments
            and not self.supplement
        ):
            raise ValueError("请至少提供一张图片、一份 HTML、一份需求文档或一段补充说明。")
        return self


def requirement_description_capabilities() -> dict[str, Any]:
    """发布需求生成入口及其不持久化素材的能力边界。"""
    return {
        "name": "requirement-description",
        "endpoint": "/requirement-description/run",
        "transport": "ag-ui-sse",
        "actionField": "forwardedProps.requirementDescription",
        "customEventName": EVENT_NAME,
        "stateSnapshotKey": STATE_KEY,
        "workflowIndependent": True,
        "workspaceRequired": False,
        "persistence": "none",
        "screenshotMediaTypes": ["image/png", "image/jpeg", "image/webp"],
        "maxScreenshotBytes": 5 * 1024 * 1024,
        "maxScreenshots": MAX_SCREENSHOTS,
        "maxHtmlCharacters": MAX_HTML_CHARACTERS,
        "maxHtmlDocuments": MAX_HTML_DOCUMENTS,
        "maxSupplementCharacters": MAX_SUPPLEMENT_CHARACTERS,
        "requirementDocumentExtensions": [".docx", ".pdf", ".txt", ".md"],
        "maxRequirementDocuments": MAX_REQUIREMENT_DOCUMENTS,
        "maxRequirementDocumentBytes": MAX_REQUIREMENT_DOCUMENT_BYTES,
        "maxRequirementDocumentCharacters": MAX_REQUIREMENT_DOCUMENT_CHARACTERS,
        "minModelReadTimeoutSeconds": REQUIREMENT_DESCRIPTION_MIN_TIMEOUT_SECONDS,
        "modelAutomaticRetries": 0,
        "minCombinedMaterials": 1,
    }


def build_requirement_description_ag_ui_stream(
    *, payload: dict[str, Any], accept: str | None = None,
) -> AsyncIterator[str]:
    """在独立线程生成需求正文，通过完整 AG-UI 生命周期返回结果或错误。"""
    raw_input = _requirement_description_input(payload)

    async def operation() -> AgUiActionResult:
        """只调用模型并返回正文，不创建应用、不写文件或推进现有工作流。"""
        try:
            request = RequirementDescriptionInput.model_validate(raw_input)
        except ValidationError as exc:
            raise ValueError("素材输入不符合要求，请至少提供一项，并检查格式、大小与数量。") from exc
        description = await asyncio.to_thread(
            generate_requirement_description,
            html_documents=[
                {"name": document.name, "content": document.content}
                for document in request.htmlDocuments
            ],
            screenshots=[
                {
                    "name": screenshot.name,
                    "mediaType": screenshot.mediaType,
                    "base64": screenshot.base64,
                }
                for screenshot in request.screenshots
            ],
            requirement_documents=[
                {"name": document.name, "base64": document.base64}
                for document in request.requirementDocuments
            ],
            supplement=request.supplement,
        )
        return AgUiActionResult(
            data={"description": description},
            message="需求描述已生成，请确认后回填。",
        )

    return build_ag_ui_action_stream(
        payload=payload,
        event_name=EVENT_NAME,
        state_key=STATE_KEY,
        run_id_prefix="requirement-description",
        operation=operation,
        error_message_prefix="需求描述生成失败",
        error_data=lambda _exc: {},
        accept=accept,
        register_workspace_run=False,
    )


def _requirement_description_input(payload: dict[str, Any]) -> dict[str, Any]:
    """从 AG-UI forwardedProps 提取当前合同输入。"""
    forwarded = payload.get("forwardedProps")
    if not isinstance(forwarded, dict):
        return {}
    value = forwarded.get("requirementDescription")
    return value if isinstance(value, dict) else {}

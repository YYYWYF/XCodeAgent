"""把已确认应用事实确定性映射为 Template Engine RequestedConfig。"""

from __future__ import annotations

from app.branding import WORKSPACE_ARTIFACT_DIR

from pathlib import Path
from typing import Any

from app.services.workspace_bootstrap.models import TemplateConfigError
from app.workspace.technical_plan_documents import read_technical
from app.services.application_config import read_application_config
from app.services.template_reconcile.desired import TemplateCapabilityError, requested_config_from_application_config


def compile_template_requested_config(
    workspace_root: str | Path,
    *,
    include_application_config: bool = False,
) -> dict[str, Any]:
    """验证 confirmed TechnicalPlan 后生成当前 Engine 请求，仅首次 Generate 携带基础应用配置。"""

    root = Path(workspace_root).expanduser().resolve()
    try:
        technical_plan = read_technical(root / WORKSPACE_ARTIFACT_DIR / "plans/technical-plan.json").plan
    except ValueError as exc:
        raise TemplateConfigError(str(exc)) from exc
    _validate_technical_plan(technical_plan)
    try:
        application_config = read_application_config(root)
        source_revision = technical_plan.get("sourceConfigRevision")
        if source_revision != application_config.get("configRevision"):
            raise TemplateConfigError(
                "TechnicalPlan 基于过期 application.json 配置生成，必须先重新规划。"
            )
        requested = requested_config_from_application_config(application_config)
        if not include_application_config:
            # 设置页变更只提示用户手工更新工程环境变量；后续 Reconcile 不能借由
            # applicationConfig 或 frontendOnly 改写首次生成形态或用户已维护的 frontend/.env。
            requested.pop("applicationConfig", None)
            requested.pop("frontendOnly", None)
        return requested
    except TemplateCapabilityError as exc:
        raise TemplateConfigError(str(exc)) from exc


def _validate_technical_plan(plan: dict[str, Any]) -> None:
    """确认 TechnicalPlan 是当前已确认的正式产物。"""

    if plan.get("artifact_type") != "technical-plan" or plan.get("confirmation_status") != "confirmed":
        raise TemplateConfigError("Template 请求必须使用已确认的 TechnicalPlan。")

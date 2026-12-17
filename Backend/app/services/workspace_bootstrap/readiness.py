"""校验 Workspace Bootstrap 在事务提交前的完整就绪条件。"""

from __future__ import annotations

import json
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.template_state import effective_capabilities, load_template_state, requested_capabilities
from app.services.workspace_bootstrap.git_manager import BootstrapGitManager
from app.services.workspace_bootstrap.models import WorkspaceBootstrapReadinessError

_STAGING_RELATIVE_PATH = WORKSPACE_ARTIFACT_DIR / "bootstrap-staging"
_MANAGED_ROOT_NAMES = ("frontend", "backend", ".git")


class GitBaselineVerifier(Protocol):
    """定义 Readiness 对 Git baseline 的最小验证接口。"""

    def verify_baseline(self, workspace: str | Path) -> str:
        """验证工作区 Git baseline 并返回 HEAD。"""


class WorkspaceTemplateStatus(StrEnum):
    """描述工作区模板相对当前请求的状态，决定 Bootstrap 是否还要拉取模板。"""

    ABSENT = "absent"
    """尚无工程痕迹：正常下载并物化模板。"""

    READY = "ready"
    """已物化且与当前请求一致：沿用已有工程，跳过下载与物化。"""

    STALE = "stale"
    """已有工程痕迹但与当前请求不一致或不完整：不得覆盖，由调用方报明确错误。"""


def _is_frontend_only(requested_config: dict[str, Any]) -> bool:
    """仅当模板请求显式标记 frontendOnly=True 时判定为纯前端模式。"""

    return isinstance(requested_config, dict) and requested_config.get("frontendOnly") is True


def classify_workspace_template(
    workspace: str | Path,
    *,
    requested_config: dict[str, Any],
) -> WorkspaceTemplateStatus:
    """判断工作区模板是否已就绪，供 Bootstrap 决定"沿用已有工程"还是重新拉取。

    与 `validate_workspace_bootstrap_readiness` 的关键区别：本函数**不校验 Git 工作树是否干净**。
    那条校验是给"即将写入并提交"的物化事务准备的；而迭代期间 `.devagentstudio` 自身的状态文件
    本就是脏的（lifecycle/application.json 随规划不断改写），用严格版会把每次迭代都误判成
    "未物化"，从而重新拉取模板并覆盖用户累积的代码。`.git` 目录本身的有效性由
    `_validate_template_roots` 覆盖。
    """

    root = Path(workspace).expanduser().resolve()
    frontend_only = _is_frontend_only(requested_config)
    expected_roots = ("frontend", ".git") if frontend_only else _MANAGED_ROOT_NAMES
    state = _load_template_state_or_none(root)
    present_roots = [
        name for name in _MANAGED_ROOT_NAMES if (root / name).exists() or (root / name).is_symlink()
    ]
    if frontend_only and "backend" in present_roots:
        return WorkspaceTemplateStatus.STALE
    if state is None or not all(name in present_roots for name in expected_roots):
        # 完全没有工程痕迹才需要真正拉取；只留下一半痕迹属于状态不一致，
        # 交给调用方报明确错误，绝不静默覆盖。
        return (
            WorkspaceTemplateStatus.STALE if present_roots else WorkspaceTemplateStatus.ABSENT
        )
    try:
        _validate_formal_artifacts(root)
        _validate_template_roots(root, frontend_only=frontend_only)
        _validate_requested_capabilities(state, requested_config)
        _validate_entrypoints(root, frontend_only=frontend_only)
        _validate_staging_absent(root)
    except ValueError:
        # 正式产物未确认、入口缺失、能力不匹配、staging 残留等一律视为不可沿用。
        return WorkspaceTemplateStatus.STALE
    return WorkspaceTemplateStatus.READY


def _load_template_state_or_none(workspace: Path) -> dict[str, Any] | None:
    """读取 V2 TemplateState；缺失或不符合当前协议时返回 None，不抛错。"""

    try:
        return load_template_state(workspace)
    except (ValueError, OSError):
        return None


def validate_workspace_bootstrap_readiness(
    workspace: str | Path,
    *,
    requested_config: dict[str, Any],
    git_manager: GitBaselineVerifier | None = None,
) -> None:
    """验证正式产物、真实入口、State 映射、Git 和 staging 均符合当前契约。"""

    root = Path(workspace).expanduser().resolve()
    if not root.is_dir() or root.is_symlink():
        raise WorkspaceBootstrapReadinessError("Workspace 必须是非符号链接目录。")
    frontend_only = _is_frontend_only(requested_config)
    _validate_formal_artifacts(root)
    _validate_template_roots(root, frontend_only=frontend_only)
    state = load_template_state(root)
    _validate_requested_capabilities(state, requested_config)
    _validate_entrypoints(root, frontend_only=frontend_only)
    _validate_staging_absent(root)
    (git_manager or BootstrapGitManager()).verify_baseline(root)


def _validate_formal_artifacts(workspace: Path) -> None:
    """要求 Bootstrap 所依赖的正式产物均已确认，UiDesign 可被明确跳过。"""

    statuses = {
        "Product": _artifact_confirmation_status(workspace / WORKSPACE_ARTIFACT_DIR / 'specs/product.json'),
        "UiDesign": _artifact_confirmation_status(workspace / WORKSPACE_ARTIFACT_DIR / 'specs/ui-designs.json'),
        "TechnicalPlan": _artifact_confirmation_status(
            workspace / WORKSPACE_ARTIFACT_DIR / 'plans/technical-plan.json',
            expected_artifact_type="technical-plan",
        ),
    }
    if not (
        statuses["Product"] == "confirmed"
        and statuses["UiDesign"] in {"confirmed", "skipped"}
        and statuses["TechnicalPlan"] == "confirmed"
    ):
        raise WorkspaceBootstrapReadinessError("正式产物未确认，不能完成 Workspace Bootstrap。")


def _validate_template_roots(workspace: Path, *, frontend_only: bool = False) -> None:
    """确认当前模式要求的模板根与 Git 元数据是受管的真实目录。"""

    expected_roots = ("frontend", ".git") if frontend_only else ("frontend", "backend", ".git")
    for name in expected_roots:
        path = workspace / name
        if not path.is_dir() or path.is_symlink():
            raise WorkspaceBootstrapReadinessError(f"Bootstrap 缺少有效 {name}。")
    if frontend_only and ((workspace / "backend").exists() or (workspace / "backend").is_symlink()):
        raise WorkspaceBootstrapReadinessError("纯前端工作区不应包含 backend 目录。")


def _validate_requested_capabilities(state: dict[str, Any], requested_config: dict[str, Any]) -> None:
    """要求 Engine 原样回写的 requested 与应用编译请求完全一致。"""

    expected = _enabled_requested_capabilities(requested_config)
    requested = requested_capabilities(state)
    if requested != expected:
        raise WorkspaceBootstrapReadinessError("TemplateState.requested 与 Bootstrap 请求不一致。")
    effective = effective_capabilities(state)
    missing = sorted(set(expected) - set(effective))
    if missing:
        raise WorkspaceBootstrapReadinessError(
            "TemplateState.effective 缺少已请求能力：" + "、".join(missing)
        )


def _enabled_requested_capabilities(requested_config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """从已编译请求提取 Engine 应原样持久化的 enabled capability 映射。"""

    capabilities = requested_config.get("capabilities") if isinstance(requested_config, dict) else None
    if not isinstance(capabilities, dict):
        raise WorkspaceBootstrapReadinessError("Bootstrap 请求缺少 capabilities 对象。")
    enabled: dict[str, dict[str, Any]] = {}
    for capability_id, definition in capabilities.items():
        if not isinstance(capability_id, str) or not capability_id.strip() or not isinstance(definition, dict):
            raise WorkspaceBootstrapReadinessError("Bootstrap 请求包含无效 capability 定义。")
        if not isinstance(definition.get("enabled"), bool):
            raise WorkspaceBootstrapReadinessError("Bootstrap 请求 capability.enabled 必须为布尔值。")
        config = definition.get("config") or {}
        if not isinstance(config, dict):
            raise WorkspaceBootstrapReadinessError("Bootstrap 请求 capability.config 必须是对象。")
        if definition["enabled"]:
            enabled[capability_id] = {"enabled": True, "config": config}
    return {capability_id: enabled[capability_id] for capability_id in sorted(enabled)}


def _validate_entrypoints(workspace: Path, *, frontend_only: bool = False) -> None:
    """验证当前模式的最小真实入口；纯前端模式仅验证前端入口，不要求后端目录。"""

    package_json = workspace / "frontend/package.json"
    if not package_json.is_file() or package_json.is_symlink():
        raise WorkspaceBootstrapReadinessError("Bootstrap 缺少 frontend/package.json。")
    if frontend_only:
        return
    pom = workspace / "backend/pom.xml"
    java_root = workspace / "backend/src/main/java"
    if not pom.is_file() or pom.is_symlink():
        raise WorkspaceBootstrapReadinessError("Bootstrap 缺少 backend/pom.xml。")
    if not java_root.is_dir() or java_root.is_symlink() or not any(
        path.is_file() and not path.is_symlink() for path in java_root.rglob("*Application.java")
    ):
        raise WorkspaceBootstrapReadinessError("Bootstrap 缺少 backend Spring Boot Application 入口。")


def _validate_staging_absent(workspace: Path) -> None:
    """确认事务 staging 在提交前已完全消失，避免 Attach 看到半成品。"""

    staging = workspace / _STAGING_RELATIVE_PATH
    if staging.exists() or staging.is_symlink():
        raise WorkspaceBootstrapReadinessError("Bootstrap staging 未清理完成。")


def _artifact_confirmation_status(path: Path, *, expected_artifact_type: str | None = None) -> str | None:
    """严格读取当前正式 JSON 的确认状态和可选产物类型。"""

    from app.workspace.legacy_planning import legacy_product
    if path.is_symlink() or not (path.is_file() or (path.name == "product.json" and legacy_product(path.parent.parent))):
        return None
    try:
        if path.name == "product.json":
            from app.workspace.prd_documents import read_prd_index
            value = read_prd_index(path).index
        elif path.name == "technical-plan.json":
            from app.workspace.technical_plan_documents import read_technical
            value = read_technical(path).plan
        else:
            value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "invalid"
    if expected_artifact_type and (
        not isinstance(value, dict) or value.get("artifact_type") != expected_artifact_type
    ):
        return "invalid"
    confirmation_status = value.get("confirmation_status") if isinstance(value, dict) else None
    return confirmation_status if isinstance(confirmation_status, str) else "invalid"

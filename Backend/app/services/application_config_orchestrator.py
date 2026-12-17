"""应用配置 Desired、Capability 和工程参数的统一提交编排。"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.config import Settings
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_config.initial_administrators import validate_admin_change, validate_new_admins
from app.services.application_config.schema import ApplicationConfigError, normalize_application_configuration, validate_application_configuration
from app.services.application_parameter_updater import ApplicationParameterUpdater, ParameterUpdateError
from app.services.template_reconcile.desired import compile_template_application_config, compile_template_capabilities, is_frontend_only_application
from app.services.template_reconcile.transaction_v4 import recover_v4_transaction
from app.services.template_reconcile.config_surfaces import ConfigSurfaceError
from app.services.template_reconcile.service import TemplateReconcileService
from app.services.template_reconcile.state_v3 import load_template_state_v3

_PATHS = frozenset({
    "appName", "appIcon", "repoUrl", "theme.primaryColor", "engineering.backendSourceId", "auth.enable",
    "auth.yht.clientId", "auth.yht.privateKey", "auth.yht.publicKey", "auth.yht.centerPublicKey",
    "auth.yht.centerUri", "auth.yht.authorizeUri", "auth.yht.redirectUri", "auth.yht.endUrl", "auth.yht.logoutShareJs",
    "authorization.enabled", "authorization.initialAdministratorSubjects", "authorization.api.baseUrl", "authorization.api.viewId",
})
_OPTIONAL_SCALAR_PATHS = frozenset({
    "repoUrl",
    "auth.yht.centerUri", "auth.yht.authorizeUri", "auth.yht.redirectUri", "auth.yht.endUrl",
    "auth.yht.logoutShareJs", "authorization.api.baseUrl", "authorization.api.viewId",
})
_LOCKS: dict[str, asyncio.Lock] = {}
from app.services.config_operation_state import (
    ApplicationConfigOperationError,
    value_at as _value_at, safe_failure_code as _safe_failure_code,
    safe_failure_target, failure_summary as _failure_summary,
)


def application_config_lock(root: Path) -> asyncio.Lock:
    """为各应用配置入口提供同一工作区的进程内提交锁。"""
    return _LOCKS.setdefault(os.path.normcase(str(root.resolve())), asyncio.Lock())


class ApplicationConfigOrchestrator:
    """只接受字段提案，在服务端合并当前 application.json。"""

    def __init__(self, settings: Settings) -> None:
        """绑定模板服务配置并复用纯参数更新器。"""

        self._reconcile = TemplateReconcileService(settings)
        self._parameters = ApplicationParameterUpdater()

    async def apply(self, workspace: str | Path, *, changes: dict[str, Any]) -> dict[str, Any]:
        """读取最新配置并直接同步；单进程内同工作区重复请求立即拒绝。"""
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ApplicationConfigOperationError("CONFIG_WORKSPACE_INVALID", "工作区目录不存在。")
        lock = application_config_lock(root)
        if lock.locked():
            raise ApplicationConfigOperationError("CONFIG_WORKSPACE_BUSY", "应用配置正在更新，请勿重复提交。")
        await lock.acquire()
        stage = "config_snapshot_read"
        try:
            current = self._load_current(root)
            desired = self._merge(root, current, changes)
            state_path = root / WORKSPACE_ARTIFACT_DIR / "template-state.json"
            # 工程文件是独立事实，缺失状态不能被误判为尚未生成。
            generated = state_path.exists() or any((root / name).exists() for name in ("frontend", "backend"))
            stage = "template_state_read"
            if generated:
                recover_v4_transaction(root)
                if not state_path.is_file():
                    raise ConfigSurfaceError("CONFIG_STRUCTURE_MISSING", ".devagentstudio/template-state.json")
                applied = {name: value.model_dump(mode="json") for name, value in load_template_state_v3(root).effective.items()}
            else:
                applied = {}
            target = compile_template_capabilities(desired)
            if set(applied) - set(target):
                raise ApplicationConfigOperationError("CAPABILITY_REMOVAL_UNSUPPORTED", "已安装的登录或权限能力不能关闭。")
            changed_files: list[str] = []
            compared_paths = set(changes) | {"auth.enable"}
            if "engineering.backendSourceId" in changes:
                compared_paths.add("engineering.backendUrl")
            if any(_value_at(current, path) != _value_at(desired, path) for path in compared_paths):
                stage = "desired_save"
                desired["configRevision"] = current["configRevision"] + 1
                ApplicationConfigRepository(root).save(desired)
                changed_files.append(".devagentstudio/application.json")
            installed: list[str] = []
            if generated:
                stage = "template_capability_reconcile"
                if applied != target:
                    await self._reconcile.reconcile_capabilities(root)
                stage = "template_state_read"
                after = set(load_template_state_v3(root).effective)
                installed = sorted(after - set(applied))
                stage = "application_parameter_update"
                result = self._parameters.update(root, desired, login_applied="login" in after, authorization_applied="authorization" in after)
                changed_files.extend(result.changed_files)
            return {"changedFiles": changed_files, "installedCapabilities": installed}
        except ApplicationConfigOperationError:
            raise
        except Exception as exc:
            if stage == "template_state_read" and not isinstance(exc, ConfigSurfaceError):
                raise ApplicationConfigOperationError("TEMPLATE_STATE_INVALID", "工程模板状态缺失或格式无效，请检查 .devagentstudio/template-state.json。", failure_stage=stage, failure_code="TEMPLATE_STATE_INVALID", failure_target=".devagentstudio/template-state.json") from exc
            code = "CONFIG_SAVE_FAILED" if stage == "desired_save" else _safe_failure_code(exc)
            target_path = ".devagentstudio/application.json" if stage == "desired_save" else safe_failure_target(exc)
            missing = getattr(exc, "fields", ()) if isinstance(exc, ParameterUpdateError) else ()
            safe_fields = [field for field in missing if field in {"PUBLIC_APP_NAME", "PUBLIC_APP_ICON", "PUBLIC_THEME_PRIMARY_COLOR", "BACKEND_URL", "PUBLIC_YHT_CLIENT_ID", "PUBLIC_YHT_AUTHORIZE_URI", "PUBLIC_YHT_END_URL", "PUBLIC_YHT_LOGOUT_SHARE_JS"}]
            detail = ("；缺少字段：" + "、".join(safe_fields)) if safe_fields else ""
            raise ApplicationConfigOperationError(code, _failure_summary(stage, code) + (f"；目标：{target_path}" if target_path else "") + detail, failure_stage=stage, failure_code=code, failure_target=target_path) from exc
        finally:
            lock.release()

    def _load_current(self, root: Path) -> dict[str, Any]:
        """将 canonical 读取错误转换为稳定安全的阶段诊断。"""
        try:
            return ApplicationConfigRepository(root).load()
        except ApplicationConfigError as exc:
            raise ApplicationConfigOperationError("CONFIG_SNAPSHOT_INVALID", str(exc), failure_stage="config_snapshot_read", failure_code="CONFIG_SNAPSHOT_INVALID", failure_target=".devagentstudio/application.json") from exc

    def _merge(self, root: Path, current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
        """按字段白名单合并服务端当前配置，并确定性展开权限登录依赖与接口域地址。"""

        from app.services.data_sources import DataSourceError, resolve_frontend_backend_domain

        if not isinstance(changes, dict) or not changes or not set(changes) <= _PATHS:
            raise ApplicationConfigOperationError("CONFIG_FIELDS_INVALID", "配置提案包含未知字段或为空。")
        if "engineering.backendSourceId" in changes and not is_frontend_only_application(current):
            raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", "仅纯前端工程支持修改后端接口域。")
        result = normalize_application_configuration(current)
        for path, value in changes.items():
            if path in {"auth.enable", "authorization.enabled"}:
                if type(value) is not bool:
                    raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", f"{path} 必须是布尔值。")
            elif path == "authorization.initialAdministratorSubjects":
                if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
                    raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", "初始管理员必须是非空 Subject 列表。")
            elif not isinstance(value, str) or (path not in _OPTIONAL_SCALAR_PATHS and not value.strip()):
                raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", f"{path} 必须是字符串。")
            if path == "engineering.backendSourceId":
                try:
                    domain = resolve_frontend_backend_domain(root, value)
                except DataSourceError as exc:
                    raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", str(exc)) from exc
                result["engineering"] = {
                    "type": "frontend",
                    "backendSourceId": domain["sourceId"],
                    "backendUrl": domain["baseUrl"],
                }
                continue
            if path == "repoUrl" and value:
                # 仓库地址可留空；非空时与前端一样限定协议、主机和空白字符。
                try:
                    parsed = urlparse(value)
                    valid = parsed.scheme in {"http", "https", "ssh"} and bool(parsed.hostname) and not any(char.isspace() for char in value)
                except ValueError:
                    valid = False
                if not valid:
                    raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", "码云地址必须是完整的 http、https 或 ssh 地址。")
            cursor = result
            parts = path.split(".")
            for part in parts[:-1]:
                # 关闭登录的当前配置可以没有 auth.yht；首次启用时按白名单路径补齐容器。
                nested = cursor.get(part)
                if nested is None:
                    nested = {}
                    cursor[part] = nested
                if not isinstance(nested, dict):
                    raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", f"{path} 的父级配置结构无效。")
                cursor = nested
            cursor[parts[-1]] = value
        if is_frontend_only_application(result) and (result["auth"]["enable"] or result["authorization"]["enabled"]):
            raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", "纯前端工程不支持启用登录认证或权限管理等后端能力。")
        if result["authorization"]["enabled"] and not result["auth"]["enable"]:
            if changes.get("auth.enable") is False:
                raise ApplicationConfigOperationError("CONFIG_DEPENDENCY_CONFLICT", "权限能力需要登录认证。")
            result["auth"]["enable"] = True
        try:
            # 历史资格只能来自当前磁盘基线；首次启用不能借用旧值资格。
            before = current["authorization"]["initialAdministratorSubjects"]
            after = result["authorization"]["initialAdministratorSubjects"]
            if result["authorization"]["enabled"] and not current["authorization"]["enabled"]:
                result["authorization"]["initialAdministratorSubjects"] = validate_new_admins(after)
            elif "authorization.initialAdministratorSubjects" in changes:
                result["authorization"]["initialAdministratorSubjects"] = validate_admin_change(before, after)
            validate_application_configuration(result)
            compile_template_application_config(result)
        except (ApplicationConfigError, ValueError) as exc:
            raise ApplicationConfigOperationError("CONFIG_VALUE_INVALID", "应用配置未满足当前能力或参数约束。") from exc
        return result

"""配置文件定点读取、校验及直接更新。"""

from __future__ import annotations

import os
import re
import stat
import tempfile
import yaml
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.application_parameter_updater.editors import ParameterUpdateError, edit_dotenv, edit_yht_yaml
from app.services.template_reconcile.desired import TemplateCapabilityError, resolve_template_backend_url

_FRONTEND = "frontend/.env"
_BACKEND = "backend/src/main/resources/application-dev.yml"
_ENV_PATHS = {
    "PUBLIC_APP_NAME": "appName", "PUBLIC_APP_ICON": "appIcon",
    "PUBLIC_THEME_PRIMARY_COLOR": "theme.primaryColor", "BACKEND_URL": "engineering.backendUrl",
    "PUBLIC_YHT_CLIENT_ID": "auth.yht.clientId",
    "PUBLIC_YHT_AUTHORIZE_URI": "auth.yht.authorizeUri", "PUBLIC_YHT_END_URL": "auth.yht.endUrl",
    "PUBLIC_YHT_LOGOUT_SHARE_JS": "auth.yht.logoutShareJs",
}
_YAML_PATHS = {
    "yht.authentication.client-id": "auth.yht.clientId", "yht.authentication.private-key": "auth.yht.privateKey",
    "yht.authentication.public-key": "auth.yht.publicKey", "yht.authentication.center-public-key": "auth.yht.centerPublicKey",
    "yht.authentication.center-uri": "auth.yht.centerUri", "yht.authentication.authorize-uri": "auth.yht.authorizeUri",
    "yht.authentication.redirect-uri": "auth.yht.redirectUri", "yht.api.base-url": "authorization.api.baseUrl", "yht.api.view-id": "authorization.api.viewId",
}


@dataclass(frozen=True)
class ParameterUpdateResult:
    """仅报告本次已更新的文件及字段，不持有历史快照。"""

    changed_files: tuple[str, ...]
    changed_keys: tuple[str, ...]


class ApplicationParameterUpdater:
    """仅管理模板冻结的 dotenv 和 auth YAML 字段。"""

    def _calculate(self, workspace: str | Path, desired_config: dict[str, Any], *, login_applied: bool, authorization_applied: bool = False) -> tuple[list[tuple[str, bytes]], list[str]]:
        """只计算当前受管文件的目标字节，供本次写入或续跑事实核验使用。"""

        root = Path(workspace).expanduser().resolve()
        theme = desired_config.get("theme")
        auth = desired_config.get("auth")
        if not isinstance(theme, dict) or not isinstance(auth, dict):
            raise ParameterUpdateError("CONFIG_VALUE_INVALID：应用配置结构无效。")
        try:
            backend_url = resolve_template_backend_url(desired_config)
        except TemplateCapabilityError as exc:
            raise ParameterUpdateError("CONFIG_VALUE_INVALID：工程后端域配置无效。") from exc
        env = {
            "PUBLIC_APP_NAME": desired_config.get("appName"),
            "PUBLIC_APP_ICON": desired_config.get("appIcon"),
            "PUBLIC_THEME_PRIMARY_COLOR": theme.get("primaryColor"),
            "BACKEND_URL": backend_url,
        }
        if login_applied:
            yht = auth.get("yht")
            if not isinstance(yht, dict):
                raise ParameterUpdateError("CONFIG_VALUE_INVALID：一号通配置缺失。")
            env["PUBLIC_YHT_CLIENT_ID"] = yht.get("clientId")
            env["PUBLIC_YHT_AUTHORIZE_URI"] = yht.get("authorizeUri")
            env["PUBLIC_YHT_END_URL"] = yht.get("endUrl")
            env["PUBLIC_YHT_LOGOUT_SHARE_JS"] = yht.get("logoutShareJs")
        env_before = self._read(root, _FRONTEND)
        env_after = edit_dotenv(env_before, env)
        changes: list[tuple[str, bytes]] = []
        keys: list[str] = []
        if env_after != env_before:
            changes.append((_FRONTEND, env_after))
            keys.extend(_changed_leaf_keys(env_before, env_after, _ENV_PATHS, indent=""))
        if login_applied:
            yht = auth["yht"]
            yaml_values = {
                "yht.authentication.client-id": yht.get("clientId"),
                "yht.authentication.private-key": yht.get("privateKey"),
                "yht.authentication.public-key": yht.get("publicKey"),
                "yht.authentication.center-public-key": yht.get("centerPublicKey"),
                "yht.authentication.center-uri": yht.get("centerUri"),
                "yht.authentication.authorize-uri": yht.get("authorizeUri"),
                "yht.authentication.redirect-uri": yht.get("redirectUri"),
            }
            if authorization_applied:
                api = desired_config.get("authorization", {}).get("api", {})
                yaml_values.update({"yht.api.base-url": api.get("baseUrl"), "yht.api.view-id": api.get("viewId")})
            yaml_before = self._read(root, _BACKEND)
            yaml_after = edit_yht_yaml(yaml_before, yaml_values)
            if yaml_after != yaml_before:
                changes.append((_BACKEND, yaml_after))
                keys.extend(_changed_leaf_keys(yaml_before, yaml_after, _YAML_PATHS, indent=" "))
        return changes, keys

    def update(self, workspace: str | Path, desired_config: dict[str, Any], *, login_applied: bool, authorization_applied: bool = False) -> ParameterUpdateResult:
        """本次请求直接计算并写入，不保留跨请求计划或回滚字节。"""
        root = Path(workspace).expanduser().resolve()
        changes, keys = self._calculate(root, desired_config, login_applied=login_applied, authorization_applied=authorization_applied)
        for relative, content in changes:
            try:
                self._read(root, relative)
                self._replace(root, relative, content)
            except OSError as exc:
                raise ParameterUpdateError("CONFIG_APPLY_FAILED：参数文件写入失败，本次更新未全部完成。", target=relative) from exc
        return ParameterUpdateResult(tuple(path for path, _ in changes), tuple(dict.fromkeys(keys)))

    def assert_synchronized(self, workspace: str | Path, desired_config: dict[str, Any], *, login_applied: bool, authorization_applied: bool) -> None:
        """业务续跑只读核验参数事实，不能信任客户端的完成标志。"""
        changes, _ = self._calculate(workspace, desired_config, login_applied=login_applied, authorization_applied=authorization_applied)
        if changes:
            raise ParameterUpdateError("CONFIG_TARGET_CONFLICT：工程参数尚未同步，请重新确认配置。", target=changes[0][0])

    def _read(self, root: Path, relative: str) -> bytes:
        """拒绝符号链接和缺失目标，不跟随工作区外路径。"""

        target = root / relative
        if target.is_symlink() or any(parent.is_symlink() for parent in target.parents if parent != root and root in parent.parents):
            raise ParameterUpdateError("CONFIG_TARGET_CONFLICT：参数目标路径包含符号链接。", target=relative)
        if not target.is_file() or root not in target.resolve().parents:
            raise ParameterUpdateError(f"CONFIG_STRUCTURE_MISSING：{relative} 不是工作区内普通文件。", target=relative)
        try:
            return target.read_bytes()
        except OSError as exc:
            raise ParameterUpdateError("CONFIG_TARGET_CONFLICT：参数目标文件读取失败，请检查权限及文件占用。", target=relative) from exc

    def _replace(self, root: Path, relative: str, content: bytes) -> None:
        """以同目录临时文件和原子替换写入目标字节。"""

        target = root / relative
        descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                # 支持 fchmod 时保留目标权限。即使设置失败，也会先关闭句柄再清理临时文件。
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), stat.S_IMODE(target.stat().st_mode))
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, target)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def _changed_leaf_keys(before: bytes, after: bytes, mapping: dict[str, str], *, indent: str) -> list[str]:
    """比较白名单字段原行，仅向结果暴露变化字段名称。"""

    def extract(content: bytes) -> dict[str, str]:
        """从本次编辑器已验证的文本中提取受管字段行。"""

        result: dict[str, str] = {}
        if indent:
            parsed = yaml.safe_load(content.decode("utf-8"))
            for path in mapping:
                cursor = parsed
                for part in path.split('.'):
                    cursor = cursor.get(part) if isinstance(cursor, dict) else None
                result[path] = cursor
            return result
        for line in content.decode("utf-8").splitlines():
            for key in mapping:
                separator = ":" if indent else "="
                prefix = re.escape(indent) if indent else ""
                match = re.match(rf"^{prefix}\s*{re.escape(key)}\s*{re.escape(separator)}(.*)$", line)
                if match:
                    result[key] = match.group(1)
        return result

    old, new = extract(before), extract(after)
    return [path for key, path in mapping.items() if old.get(key) != new.get(key)]

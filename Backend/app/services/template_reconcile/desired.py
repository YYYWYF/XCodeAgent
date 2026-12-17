"""TechnicalPlan 模板能力与当前 Engine 请求配置之间的确定性映射。"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from app.branding import WORKSPACE_ARTIFACT_DIR


_SUPPORTED_CAPABILITIES = frozenset({"login", "authorization", "runiu"})
_PRIMARY_COLOR_PATTERN = re.compile(r"^#[0-9A-Fa-f]{6}$")
DEFAULT_BACKEND_URL = "http://127.0.0.1:8080"
_YHT_AUTHN_SOURCE = "yst"
_YHT_CONFIG_FIELDS = (
    "clientId", "privateKey", "publicKey", "centerPublicKey", "centerUri", "authorizeUri",
    "redirectUri", "endUrl", "logoutShareJs",
)


class TemplateCapabilityError(ValueError):
    """表示 TechnicalPlan 的模板能力不符合当前 Engine 支持范围。"""


def is_frontend_only_application(application_config: Any) -> bool:
    """仅当 application.json 显式标记 engineering.type == 'frontend' 时判定为纯前端模式。"""

    if not isinstance(application_config, dict):
        return False
    engineering = application_config.get("engineering")
    return isinstance(engineering, dict) and engineering.get("type") == "frontend"


def is_frontend_only_workspace(workspace: str | Path | None) -> bool:
    """读取工作区权威 application.json，判断当前工作区是否为纯前端模式。"""

    if not workspace:
        return False
    path = Path(workspace).expanduser().resolve() / WORKSPACE_ARTIFACT_DIR / "application.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return is_frontend_only_application(data)


def compile_template_capabilities(application_config: Any) -> dict[str, dict[str, Any]]:
    """从已提交 application.json 的能力开关确定性编译模板 Desired Capability。"""

    if not isinstance(application_config, dict):
        raise TemplateCapabilityError("application.json 必须是对象。")
    auth = application_config.get("auth")
    authorization = application_config.get("authorization")
    if not isinstance(auth, dict) or type(auth.get("enable")) is not bool:
        raise TemplateCapabilityError("application.json.auth.enable 必须是布尔值。")
    if not isinstance(authorization, dict) or type(authorization.get("enabled")) is not bool:
        raise TemplateCapabilityError("application.json.authorization.enabled 必须是布尔值。")
    capabilities: dict[str, dict[str, Any]] = {}
    if auth.get("enable") is True:
        capabilities["login"] = {"enabled": True, "config": {}}
    if authorization.get("enabled") is True:
        capabilities["authorization"] = {"enabled": True, "config": {}}
    runiu = application_config.get("runiu", {"enabled": False})
    if not isinstance(runiu, dict) or type(runiu.get("enabled")) is not bool:
        raise TemplateCapabilityError("application.json.runiu.enabled 必须是布尔值。")
    if runiu.get("enabled") is True:
        if auth.get("enable") is not True:
            raise TemplateCapabilityError("启用孺牛时必须同时启用一号通登录。")
        capabilities["runiu"] = {"enabled": True, "config": {}}
    if is_frontend_only_application(application_config) and capabilities:
        raise TemplateCapabilityError("纯前端工程不支持启用登录、权限或孺牛等后端模板能力。")
    return capabilities


def requested_config_from_application_config(application_config: Any) -> dict[str, Any]:
    """只从 canonical application.json 编译 Template Engine RequestedConfig。"""

    requested: dict[str, Any] = {
        "capabilities": compile_template_capabilities(application_config),
        "applicationConfig": compile_template_application_config(application_config),
    }
    if is_frontend_only_application(application_config):
        requested["frontendOnly"] = True
    return requested


def resolve_template_backend_url(application_config: Any) -> str:
    """解析写入 frontend/.env（BACKEND_URL）的后端域；未配置 engineering 即默认前后端，回退本地 8080。"""

    if not isinstance(application_config, dict):
        raise TemplateCapabilityError("application.json 必须是对象。")
    engineering = application_config.get("engineering")
    if engineering is None:
        return DEFAULT_BACKEND_URL
    if not isinstance(engineering, dict):
        raise TemplateCapabilityError("application.json.engineering 必须是对象。")
    if engineering.get("type") != "frontend":
        raise TemplateCapabilityError("application.json.engineering 仅用于纯前端工程（type=frontend），默认前后端不应写入该字段。")
    backend_url = engineering.get("backendUrl")
    if (
        not isinstance(backend_url, str)
        or not backend_url
        or len(backend_url) > 2048
        or any(char.isspace() for char in backend_url)
    ):
        raise TemplateCapabilityError("纯前端工程必须填写有效的 HTTP 或 HTTPS 后端域。")
    try:
        parsed = urlparse(backend_url)
        valid = (
            parsed.scheme.lower() in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.port != 0
            and parsed.username is None
            and parsed.fragment == ""
        )
    except ValueError:
        valid = False
    if not valid:
        raise TemplateCapabilityError("纯前端工程必须填写有效的 HTTP 或 HTTPS 后端域。")
    return backend_url


def compile_template_application_config(application_config: Any) -> dict[str, Any]:
    """编译首次 Generate 所需的基础信息、前端代理后端域和一号通登录配置。"""

    if not isinstance(application_config, dict):
        raise TemplateCapabilityError("application.json 必须是对象。")
    app_name = application_config.get("appName")
    app_icon = application_config.get("appIcon")
    theme = application_config.get("theme")
    primary_color = theme.get("primaryColor") if isinstance(theme, dict) else None
    if not isinstance(app_name, str) or not app_name.strip() or len(app_name) > 128:
        raise TemplateCapabilityError("application.json.appName 必须是长度不超过 128 的非空字符串。")
    if not isinstance(app_icon, str) or not app_icon.strip() or len(app_icon) > 128:
        raise TemplateCapabilityError("application.json.appIcon 必须是长度不超过 128 的非空字符串。")
    if not isinstance(primary_color, str) or _PRIMARY_COLOR_PATTERN.fullmatch(primary_color) is None:
        raise TemplateCapabilityError("application.json.theme.primaryColor 必须是 #RRGGBB 格式。")
    result = {
        "appName": app_name,
        "appIcon": app_icon,
        "theme": {"primaryColor": primary_color},
        "backendUrl": resolve_template_backend_url(application_config),
        "auth": _compile_template_auth_config(application_config.get("auth")),
    }
    authorization = application_config.get("authorization")
    if isinstance(authorization, dict) and isinstance(authorization.get("api"), dict):
        api = authorization["api"]
        if isinstance(api.get("baseUrl"), str) and isinstance(api.get("viewId"), str):
            # Generate 只接收工程可投影的 API 值，不泄露开关或管理员种子。
            result["authorization"] = {"api": {"baseUrl": api["baseUrl"], "viewId": api["viewId"]}}
    return result


def _compile_template_auth_config(value: Any) -> dict[str, Any]:
    """将 application.json 的一号通字段映射为模板引擎固定的认证请求形状。"""

    if not isinstance(value, dict) or type(value.get("enable")) is not bool:
        raise TemplateCapabilityError("application.json.auth.enable 必须是布尔值。")
    yht = value.get("yht")
    if not isinstance(yht, dict):
        yht = {}
    config: dict[str, str] = {}
    for field in _YHT_CONFIG_FIELDS:
        raw_value = yht.get(field, "")
        if not isinstance(raw_value, str):
            raise TemplateCapabilityError(f"application.json.auth.yht.{field} 必须是字符串。")
        if value["enable"] is True and field in {"clientId", "privateKey", "publicKey", "centerPublicKey"} and not raw_value.strip():
            raise TemplateCapabilityError(f"启用一号通登录时必须填写 application.json.auth.yht.{field}。")
        config[field] = raw_value
    return {
        "enable": value["enable"],
        # 认证来源不再由用户输入；Template Engine 仍要求固定来源标识。
        "authnSource": _YHT_AUTHN_SOURCE,
        "yht": config,
    }

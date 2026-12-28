"""模型接入方式及转发连接配置；只校验当前启用的连接。"""

import os
from urllib.parse import urlsplit


def validate_model_transport(value: str) -> str:
    """严格选择接入方式，错误配置不得隐式切换到另一种连接。"""
    value = value.strip().lower()
    if value not in {"direct", "transmit"}:
        raise ValueError("MODEL_TRANSPORT must be direct or transmit")
    return value


def validate_material_model_transport(value: str) -> str:
    """严格选择材料识别接入方式：direct（外部直连）或 subagent（公司内部多模态网关）。"""
    normalized = (value or "direct").strip().lower()
    if normalized not in {"direct", "subagent"}:
        raise ValueError("MATERIAL_MODEL_TRANSPORT must be direct or subagent")
    return normalized


def validate_subagent_token(value: str) -> str:
    """校验公司内部多模态网关 Cookie Token，拒绝空值与会污染请求头的控制字符或分号。"""
    token = (value or "").strip()
    if not token or any(ord(char) <= 32 or ord(char) == 127 or char == ";" for char in token):
        raise ValueError("请配置有效的 MATERIAL_SUBAGENT_TOKEN（不含空白、换行或分号）。")
    return token


def validate_subagent_scene_type(value: str, *, default: str) -> str:
    """校验 OSS scene_type 目录段，避免空段或路径穿越导致对象键错位。"""
    scene = (value or default).strip().strip("/")
    if not scene or ".." in scene.split("/") or any(char in scene for char in ("\\", "\r", "\n", "\x00")):
        raise ValueError("MATERIAL_SUBAGENT_VQA_SCENE_TYPE 必须为有效的目录标识。")
    return scene


def service_url(value: str) -> str:
    """校验转发地址且不在错误中泄漏 URL 中误填的凭据。"""
    value = value.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        valid = parsed.scheme in {"http", "https"} and parsed.hostname and not (
            parsed.username or parsed.password or parsed.query or parsed.fragment
        )
        if parsed.port is not None:
            valid = valid and 1 <= parsed.port <= 65535
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("模型转发地址必须为不含凭证、查询参数或片段的 HTTP(S) URL")
    return value


def load_transmit_settings(transport: str) -> dict:
    """直连时忽略转发配置；转发时所有模型使用唯一全局服务。"""
    if transport != "transmit":
        return {}
    return {
        "model_transmit_url": service_url(os.getenv("MODEL_TRANSMIT_URL", "http://127.0.0.1:8100")),
        "model_transmit_token": os.getenv("MODEL_TRANSMIT_TOKEN", "").strip(),
        "model_transmit_trust_env": os.getenv("MODEL_TRANSMIT_TRUST_ENV", "").strip().lower() in {"1", "true", "yes", "on"},
        "model_transmit_spaid": os.getenv("MODEL_TRANSMIT_SPAID", "").strip(),
    }


def load_material_subagent_settings(transport: str) -> dict:
    """直连时忽略内部多模态网关配置；subagent 模式下按环境变量加载连接信息。"""
    if transport != "subagent":
        return {}
    return {
        "material_subagent_url": os.getenv("MATERIAL_SUBAGENT_URL", "").strip().rstrip("/"),
        "material_subagent_token": os.getenv("MATERIAL_SUBAGENT_TOKEN", "").strip(),
        "material_subagent_sap_id": os.getenv("MATERIAL_SUBAGENT_SAP_ID", "").strip() or "public",
        "material_subagent_trust_env": os.getenv("MATERIAL_SUBAGENT_TRUST_ENV", "").strip().lower() in {"1", "true", "yes", "on"},
        "material_subagent_vqa_scene_type": os.getenv("MATERIAL_SUBAGENT_VQA_SCENE_TYPE", "vqa").strip() or "vqa",
    }

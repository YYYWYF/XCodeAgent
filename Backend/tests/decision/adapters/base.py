"""离线决策评测适配器的基础数据结构、入口映射与临时工作区构造器。"""

from __future__ import annotations

import json
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_config.schema import (
    CURRENT_APPLICATION_SCHEMA_VERSION,
    LOGIN_AUTHORIZATION_DEFAULTS,
)
from tests.decision.adapters.telemetry import (
    EvaluationModelCallback,
    HttpAttemptRecord,
    ModelCallRecord,
    capture_model_calls,
)

RULES_VERSION = "v0-dev_decision-40bc5c09"

# 声明每个评测场景对应的真实生产入口、测量边界、派生诊断字段与最终路由可观测性。
ENTRY_MAPPING: dict[str, dict[str, Any]] = {
    "access_control": {
        "module": "app.services.access_control_intent",
        "functions": ["resolve_capability_intents", "has_explicit_business_access_control_change"],
        "v0_path_kind": "pure_rule",
        "observable_final_route": False,
        "derived_diagnostic_fields": [],
        "notes": "独立能力开关与业务访问控制判定入口，仅产出结构化意图字段，不直接驱动完整工作流路由。",
    },
    "config_prerequisite": {
        "module": "app.services.application_config_prerequisite",
        "functions": ["analyze_application_config_prerequisite", "business_request_for_routing"],
        "v0_path_kind": "pure_rule",
        "observable_final_route": True,
        "derived_diagnostic_fields": ["authorizationChange"],
        "notes": "结合 application.json 与 template-state.json 判断配置前置卡、冲突、已满足状态与剩余业务请求。",
    },
    "revision_routing": {
        "module": "app.services.revision_routing",
        "functions": ["enforce_revision_routing"],
        "v0_path_kind": "pure_rule",
        "observable_final_route": True,
        "derived_diagnostic_fields": ["authorizationChange"],
        "notes": "校验候选路由并执行权限覆写、正式产物路径保护、纯 UI 降级与低置信度澄清规则。",
    },
    "requirements_auth_evidence": {
        "module": "app.agents.main.requirements_analyzer",
        "functions": ["_classify_authorization_evidence"],
        "v0_path_kind": "pure_model",
        "observable_final_route": False,
        "derived_diagnostic_fields": [],
        "notes": "窄职责授权证据判定模型，验证原文证据引用是否触发权限抽取门禁。",
    },
    "design_conversation": {
        "module": "app.agents.design_conversation.router",
        "functions": ["classify_design_conversation"],
        "v0_path_kind": "hybrid",
        "observable_final_route": True,
        "derived_diagnostic_fields": ["authorizationChange"],
        "notes": "显式 @ 与权限变更走确定性快路径，其余输入调用设计路由模型并在调用异常时走保守兜底。",
    },
    "technical_planning": {
        "module": "app.agents.technical_planning_conversation",
        "functions": ["classify_technical_planning_conversation"],
        "v0_path_kind": "hybrid",
        "observable_final_route": True,
        "derived_diagnostic_fields": ["authorizationChange"],
        "notes": "显式 @、自然语言确认拦截与权限变更走规则快路径，其余调用技术规划对话分类模型。",
    },
    "workbench": {
        "module": "app.graph.nodes.direct_modification",
        "functions": ["classify_direct_modification"],
        "v0_path_kind": "hybrid",
        "observable_final_route": True,
        "derived_diagnostic_fields": ["authorizationChange"],
        "notes": "执行工作台前置配置分析、纯前端拦截与 classify_direct_modification_intent 完整节点路由。",
    },
}


@dataclass
class AdapterResult:
    """统一封装单条样本的原始分类、最终路由、耗时、逻辑调用与出站 HTTP 尝试结果。"""

    case_id: str
    scene: str
    adapter: str
    path_type: str
    raw_classification: dict[str, Any]
    final_route: str | None
    wall_time_ms: float
    ttft_ms: float | None = None
    model_calls: list[ModelCallRecord] = field(default_factory=list)
    http_attempts: list[HttpAttemptRecord] = field(default_factory=list)
    http_attempt_tracking: bool = True
    derived_fields: list[str] = field(default_factory=list)
    fallback_used: bool = False
    skipped: bool = False
    skip_reason: str | None = None
    error: str | None = None
    error_type: str | None = None
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """将单条执行结果转为可序列化字典，供 JSONL 落盘与指标汇总。"""
        payload = asdict(self)
        payload["model_calls"] = [call.to_dict() for call in self.model_calls]
        payload["http_attempts"] = [attempt.to_dict() for attempt in self.http_attempts]
        return payload


def build_eval_application_config(context: dict[str, Any]) -> dict[str, Any]:
    """根据样本上下文构造符合 schemaVersion 6 契约的脱敏 application.json。"""
    auth_enabled = bool(context.get("authEnabled", False))
    authorization_enabled = bool(context.get("authorizationEnabled", False))
    if authorization_enabled:
        auth_enabled = True
    frontend_only = bool(context.get("frontendOnly", False))
    app_name = str(context.get("appName") or "演示应用")
    primary_color = str(context.get("primaryColor") or "#722ed1")
    app_icon = str(context.get("appIcon") or "AppstoreOutlined")

    yht: dict[str, Any] = {
        "clientId": "eval-client-id" if auth_enabled else "",
        "privateKey": "EVAL_NON_SECRET_PLACEHOLDER_PRIV" if auth_enabled else "",
        "publicKey": "EVAL_NON_SECRET_PLACEHOLDER_PUB" if auth_enabled else "",
        "centerPublicKey": "EVAL_NON_SECRET_PLACEHOLDER_CENTER" if auth_enabled else "",
        "centerUri": LOGIN_AUTHORIZATION_DEFAULTS["centerUri"],
        "authorizeUri": LOGIN_AUTHORIZATION_DEFAULTS["authorizeUri"],
        "redirectUri": LOGIN_AUTHORIZATION_DEFAULTS["redirectUri"],
        "endUrl": LOGIN_AUTHORIZATION_DEFAULTS["endUrl"],
        "logoutShareJs": LOGIN_AUTHORIZATION_DEFAULTS["logoutShareJs"],
    }
    authorization: dict[str, Any] = {
        "enabled": authorization_enabled,
        "initialAdministratorSubjects": ["admin@example.com"] if authorization_enabled else [],
    }
    if authorization_enabled:
        authorization["api"] = {
            "baseUrl": LOGIN_AUTHORIZATION_DEFAULTS["baseUrl"],
            "viewId": LOGIN_AUTHORIZATION_DEFAULTS["viewId"],
        }

    payload: dict[str, Any] = {
        "schemaVersion": CURRENT_APPLICATION_SCHEMA_VERSION,
        "configRevision": 1,
        "appId": str(context.get("appId") or "eval-app-01"),
        "appName": app_name,
        "appIcon": app_icon,
        "theme": {"primaryColor": primary_color},
        "auth": {"enable": auth_enabled, "yht": yht},
        "authorization": authorization,
        "runiu": {"enabled": False},
    }
    if frontend_only:
        payload["engineering"] = {
            "type": "frontend",
            "backendSourceId": "ext-api-01",
            "backendUrl": "https://api.example.com",
        }
    return payload


@contextmanager
def temporary_eval_workspace(context: dict[str, Any]) -> Iterator[Path]:
    """创建跨平台临时评测工作区并写入合法 application.json 与可选 template-state.json。"""
    with tempfile.TemporaryDirectory(prefix="decision_eval_ws_") as tmp_dir:
        root = Path(tmp_dir)
        artifact_dir = root / WORKSPACE_ARTIFACT_DIR
        artifact_dir.mkdir(parents=True, exist_ok=True)
        app_config = build_eval_application_config(context)
        (artifact_dir / "application.json").write_text(
            json.dumps(app_config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        installed = context.get("installedCapabilities")
        if isinstance(installed, list):
            effective = {
                str(cap): {"enabled": True, "config": {}}
                for cap in installed
                if str(cap).strip()
            }
            template_state = {
                "schemaVersion": 3,
                "templateRevision": "2026.12.01.1",
                "requested": effective,
                "effective": effective,
                "installedArtifacts": {},
                "managedContributions": {},
                "stateSequence": 1,
            }
            (artifact_dir / "template-state.json").write_text(
                json.dumps(template_state, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        yield root


class DecisionAdapter(ABC):
    """评测适配器抽象基类，约束 V0 与 V1 实现统一接口。"""

    name: str = "base"

    @abstractmethod
    def run_case(
        self,
        case: dict[str, Any],
        *,
        live: bool = False,
        execution_id: str | None = None,
    ) -> AdapterResult:
        """执行单条评测样本并返回结构化结果与观测指标。"""


__all__ = [
    "ENTRY_MAPPING",
    "RULES_VERSION",
    "AdapterResult",
    "DecisionAdapter",
    "EvaluationModelCallback",
    "HttpAttemptRecord",
    "ModelCallRecord",
    "build_eval_application_config",
    "capture_model_calls",
    "temporary_eval_workspace",
]

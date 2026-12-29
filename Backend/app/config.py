from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass, field

from app.model_connection_config import (
    load_material_subagent_settings,
    load_transmit_settings,
    service_url,
    validate_material_model_transport,
    validate_model_transport,
    validate_subagent_scene_type,
    validate_subagent_token,
)
from app.environment import load_backend_environment

load_backend_environment()

_DISPLAY_MODEL_SUFFIX = re.compile(r"\s+\[[^\]]+\]\s*$")


@dataclass(frozen=True)
class Settings:
    model_base_url: str = ""
    model_api_key: str = field(default="", repr=False)
    model_name: str = "studio-model"
    model_transport: str = "direct"
    model_transmit_url: str = "http://127.0.0.1:8100"
    model_transmit_token: str = field(default="", repr=False)
    model_transmit_trust_env: bool = False
    model_transmit_spaid: str = ""
    model_provider: str = "openai"
    model_trust_env: bool = False
    model_output_log_enabled: bool = False
    model_timeout_seconds: float = 120.0
    model_max_retries: int = 2
    anthropic_api_version: str = "2023-06-01"
    model_custom_headers: dict[str, str] = field(default_factory=dict)
    # OpenCode Go 请求元数据默认关闭；开启后按当前会话发送 session 和客户端身份。
    model_opencode_go_headers_enabled: bool = False
    default_system_prompt: str = (
        "You are a helpful local agent. Answer clearly and concisely."
    )
    default_temperature: float = 0.2
    default_max_tokens: int = 32768
    # UI 确认节点生成 React 设计稿的生成 token 上限。推理模型（如 glm-5.2）的
    # 思考过程与正文共用该预算，且网关会把 thinking 以 [{'thinking': ..}] 碎片
    # 形式逐 token 拼进 content——16384 时思考可吃掉大部分预算导致正文在
    # `export default` 前被截断，故提到 32768 给足余量。
    # UI 设计稿节点的独立模型配置（可选）。GLM-5.2 等推理模型在长代码任务上
    # thinking 压不掉、生成耗时是正文的两三倍；给 UI 节点单独配一个非推理模型
    # （如 DeepSeek-V4 Pro，其官方 API 真正支持 thinking 开关）可显著缩短生成
    # 时间，其他节点继续用全局模型。四项（base_url/api_key/name）同时配置才生效，
    # 缺任一项即回落全局模型；provider/headers/trust_env 缺省跟随全局。
    ui_design_model_base_url: str = ""
    ui_design_model_api_key: str = ""
    ui_design_model_name: str = ""
    ui_design_model_provider: str = ""
    ui_design_model_custom_headers: dict[str, str] = field(default_factory=dict)
    ui_design_model_trust_env: bool | None = None
    # 材料识别与需求正文润色接入方式：direct（默认外部直连）或 subagent（公司内部多模态网关）。
    material_model_transport: str = "direct"
    material_model_base_url: str = ""
    material_model_api_key: str = field(default="", repr=False)
    material_model_name: str = ""
    material_model_provider: str = ""
    material_model_custom_headers: dict[str, str] | None = field(default=None, repr=False)
    material_model_trust_env: bool | None = None
    # 公司内部 dev-subagent 多模态网关配置（仅 material_model_transport=subagent 生效）。
    material_subagent_url: str = ""
    material_subagent_token: str = field(default="", repr=False)
    material_subagent_sap_id: str = "public"
    material_subagent_trust_env: bool = False
    material_subagent_vqa_scene_type: str = "vqa"
    # 材料识别与需求正文润色的单次输出 token 上限；推理模型的思考过程与正文共用该预算，默认对齐主工作流 32768。
    material_model_max_tokens: int = 32768
    # 截图、文档识别与需求正文润色分别限制连续无响应时长和单轮总时长，避免推理流被短总时限截断。
    material_model_timeout_seconds: float = 300.0
    material_model_total_timeout_seconds: float = 1500.0
    # 文档和 HTML 单次模型请求的正文时限；心跳与推理事件不重置时限。
    material_file_first_text_timeout_seconds: float = 180.0
    material_file_text_idle_timeout_seconds: float = 60.0
    ui_design_max_tokens: int = 32768
    # UI 设计稿生成后校验失败时的自动修复重试次数（回喂错误给 LLM 让其修正）。
    # 默认 1：外层校验重试 1 次 + 内层 API 重试 1 次，最坏 4 次 LLM 调用，
    # 单页最坏约 1 分钟内出结果；校验仍不过则标记 generation_failed 让用户手动重试，
    # 不长时间卡住。如需更激进的自动修复可调高（注意最坏调用数 = (n+1)^2）。
    ui_design_max_retries: int = 1
    # UI 设计稿并发生成 worker 数量：解耦式生成池（ui_design_generation_pool）同时
    # 调用 LLM 生成设计稿的并发上限。默认 3，避免单 API Key 触发模型服务限流。
    ui_design_concurrency: int = 3
    build_task_plan_max_retries: int = 2
    # DAG Unit Generation 独立预算；仅提供配置，不改变其他 Agent 的模型参数。
    dag_unit_max_tokens: int = 4096
    dag_unit_generation_concurrency: int = 3
    # 第一版固定策略，不作为构造参数或环境变量配置开放。
    dag_unit_local_max_attempts: int = field(default=3, init=False)
    dag_global_repair_limit: int = field(default=2, init=False)
    dag_business_self_check_enabled: bool = False
    checkpoint_db_path: str = ""  # populated in from_env
    checkpoint_retention_days: int = 30
    execution_recovery_heartbeat_seconds: float = 10.0
    execution_recovery_lease_ttl_seconds: float = 45.0
    langsmith_tracing_enabled: bool = False
    langsmith_project: str = ""
    langsmith_endpoint: str = ""
    template_engine_base_url: str = ""
    template_engine_connect_timeout_seconds: float = 10.0
    template_engine_read_timeout_seconds: float = 120.0
    version_effort_service_key: str = field(default="", repr=False)
    template_package_max_bytes: int = 104857600
    template_package_max_files: int = 10000
    template_package_max_extracted_bytes: int = 524288000
    template_reconcile_enabled: bool = True
    # SaaS 注册只在启用模拟数据库时使用，服务密钥不进入工作区或前端配置。
    managed_database_base_url: str = "http://127.0.0.1:18081"
    # 内网明文 HTTP 域名白名单（逗号分隔）；不在白名单内的远程服务仍必须使用 HTTPS。
    managed_database_http_allowed_hosts: str = ""
    managed_database_service_key: str = field(default="", repr=False)
    managed_database_timeout_seconds: float = 15.0
    git_username: str = ""
    git_token: str = ""
    # 部署目标操作系统：用于给诊断/修复 Agent 选择对应平台的命令参考。
    # 取值 "macos"、"windows" 或 "linux"；留空时由 Agent 按 sys.platform 自行识别（开发期 fallback）。
    deployment_platform: str = ""
    # 前端依赖安装时使用的 npm registry。公司外部默认 npmmirror，公司内部
    # 是 artifactory 代理。留空时按 npmmirror 处理（保持外部默认）。
    npm_registry: str = ""

    @property
    def model_api_name(self) -> str:
        return _DISPLAY_MODEL_SUFFIX.sub("", self.model_name).strip()

    @property
    def provider_api_name(self) -> str:
        """返回当前接入方式的公开提供方，不暴露未启用的直连配置。"""
        return "transmit" if self.model_transport == "transmit" else self.model_provider

    def for_ui_design_model(self) -> "Settings":
        """返回 UI 设计稿节点应使用的模型配置视图。

        转发模式始终返回全局服务配置。直连模式下独立配置
        （UI_DESIGN_MODEL_BASE_URL/API_KEY/NAME 三项齐全）生效时，返回
        替换了模型字段的 Settings 副本（provider/custom_headers/trust_env 缺省
        跟随全局值）；未配置时返回自身（回落全局模型）。
        """

        if self.model_transport == "transmit":
            # 转发是全局模式，UI 同样使用唯一服务连接，不读取独立模型配置。
            return self
        if not (
            self.ui_design_model_base_url
            and self.ui_design_model_api_key
            and self.ui_design_model_name
        ):
            return self
        provider = self.ui_design_model_provider or self.model_provider
        if provider == "openai-compatible":
            provider = "openai"
        if provider not in ("openai", "anthropic"):
            raise RuntimeError(
                "Only UI_DESIGN_MODEL_PROVIDER=openai or anthropic is supported."
            )
        return dataclasses.replace(
            self,
            model_base_url=self.ui_design_model_base_url,
            model_api_key=self.ui_design_model_api_key,
            model_name=self.ui_design_model_name,
            model_provider=provider,
            model_custom_headers=(
                self.ui_design_model_custom_headers or self.model_custom_headers
            ),
            model_trust_env=(
                self.ui_design_model_trust_env
                if self.ui_design_model_trust_env is not None
                else self.model_trust_env
            ),
        )

    def for_material_model(self) -> "Settings":
        """解析材料识别与需求正文润色配置；支持外部直连与公司内部多模态网关，且不跨连接继承凭据。"""
        if isinstance(self.material_model_max_tokens, bool) or self.material_model_max_tokens < 1:
            raise ValueError("MATERIAL_MODEL_MAX_TOKENS 必须为正整数。")
        if (not 0 < self.material_model_timeout_seconds < float("inf")
                or not self.material_model_timeout_seconds <= self.material_model_total_timeout_seconds < float("inf")):
            raise ValueError("截图模型超时必须为有限正数，且总时限不能小于读取超时。")
        if not (0 < self.material_file_first_text_timeout_seconds < float("inf")
                and 0 < self.material_file_text_idle_timeout_seconds < float("inf")):
            raise ValueError("MATERIAL_FILE_FIRST_TEXT_TIMEOUT_SECONDS 和 MATERIAL_FILE_TEXT_IDLE_TIMEOUT_SECONDS 必须为有限正数。")
        material_transport = validate_material_model_transport(self.material_model_transport)
        if material_transport == "subagent":
            try:
                subagent_url = service_url(self.material_subagent_url)
            except ValueError:
                raise ValueError("请设置有效的 MATERIAL_SUBAGENT_URL（不含凭据的 HTTP(S) 地址）。") from None
            token = validate_subagent_token(self.material_subagent_token)
            vqa_scene_type = validate_subagent_scene_type(self.material_subagent_vqa_scene_type, default="vqa")
            sap_id = self.material_subagent_sap_id.strip() or self.model_transmit_spaid.strip() or "public"
            # 保留主模型连接字段，使纯文本润色、Markdown/HTML 与 JSON 修复可沿当前主聊天模型执行。
            return dataclasses.replace(
                self,
                material_model_transport="subagent",
                material_subagent_url=subagent_url,
                material_subagent_token=token,
                material_subagent_sap_id=sap_id,
                material_subagent_vqa_scene_type=vqa_scene_type,
            )
        try:
            base_url = service_url(self.material_model_base_url or self.model_base_url)
        except ValueError:
            raise ValueError("请设置有效的 MATERIAL_MODEL_BASE_URL（不含凭据的 HTTP(S) 地址）。") from None
        provider = self.material_model_provider or self.model_provider
        if provider == "openai-compatible":
            provider = "openai"
        if provider not in {"openai", "anthropic"}:
            raise ValueError("MATERIAL_MODEL_PROVIDER 必须为 openai 或 anthropic。")
        same_connection = (
            self.model_transport == "direct"
            and base_url == self.model_base_url.strip().rstrip("/")
            and provider == self.model_provider
        )
        api_key = self.material_model_api_key or (self.model_api_key if same_connection else "")
        model_name = self.material_model_name or (self.model_name if self.model_transport == "direct" else "")
        if not api_key or not _DISPLAY_MODEL_SUFFIX.sub("", model_name).strip():
            raise ValueError("请配置 MATERIAL_MODEL_API_KEY 和 MATERIAL_MODEL_NAME。")
        headers = self.material_model_custom_headers
        if headers is None:
            headers = self.model_custom_headers if same_connection else {}
            if self.material_model_api_key:
                # 独立密钥不能被继承请求头中的认证值覆盖。
                headers = {key: value for key, value in headers.items() if key.lower() not in {"authorization", "x-api-key"}}
        return dataclasses.replace(
            self, material_model_transport="direct", model_transport="direct",
            model_base_url=base_url, model_api_key=api_key,
            model_name=model_name, model_provider=provider, model_custom_headers=dict(headers),
            model_opencode_go_headers_enabled=same_connection and self.model_opencode_go_headers_enabled,
            model_trust_env=self.material_model_trust_env if self.material_model_trust_env is not None else (
                same_connection and self.model_trust_env
            ),
        )

    @classmethod
    def from_env(cls) -> "Settings":
        """从环境变量加载模型、UI/DAG 专属生成和持久化配置。"""

        transport = validate_model_transport(os.getenv("MODEL_TRANSPORT", "direct"))
        direct = transport == "direct"
        base_url = _required_any("MODEL_BASE_URL", "OPENAI_BASE_URL") if direct else ""
        model_provider = (
            (os.getenv("MODEL_PROVIDER", "").strip().lower() or "openai")
            if direct
            else "openai"
        )
        if model_provider == "openai-compatible":
            model_provider = "openai"
        if model_provider not in ("openai", "anthropic"):
            raise RuntimeError("Only MODEL_PROVIDER=openai or anthropic is supported.")
        custom_headers_raw = os.getenv("MODEL_CUSTOM_HEADERS", "")
        custom_headers = _parse_custom_headers(custom_headers_raw)
        default_max_tokens = int(os.getenv("AGENT_MAX_TOKENS", "32768"))
        material_transport = validate_material_model_transport(
            os.getenv("MATERIAL_MODEL_TRANSPORT", "direct")
        )
        material_headers = os.getenv("MATERIAL_MODEL_CUSTOM_HEADERS")
        return cls(
            model_transport=transport,
            **load_transmit_settings(transport),
            material_model_transport=material_transport,
            **load_material_subagent_settings(material_transport),
            model_base_url=base_url,
            model_api_key=(
                _required_any("MODEL_API_KEY", "OPENAI_API_KEY") if direct else ""
            ),
            model_name=(
                _required_any("MODEL_NAME", "OPENAI_MODEL")
                if direct
                else "studio-model"
            ),
            model_provider=model_provider,
            model_trust_env=_env_bool("MODEL_TRUST_ENV", default=False),
            model_output_log_enabled=_env_bool(
                "MODEL_OUTPUT_LOG_ENABLED", default=False
            ),
            model_timeout_seconds=float(os.getenv("MODEL_TIMEOUT_SECONDS", "120.0")),
            model_max_retries=int(os.getenv("MODEL_MAX_RETRIES", "2")),
            anthropic_api_version=os.getenv("ANTHROPIC_API_VERSION", "2023-06-01"),
            model_custom_headers=custom_headers,
            model_opencode_go_headers_enabled=_env_bool(
                "MODEL_OPENCODE_GO_HEADERS_ENABLED", default=False
            ),
            default_system_prompt=os.getenv(
                "AGENT_SYSTEM_PROMPT",
                "You are a helpful local agent. Answer clearly and concisely.",
            ),
            default_temperature=float(os.getenv("AGENT_TEMPERATURE", "0.2")),
            default_max_tokens=default_max_tokens,
            ui_design_model_base_url=os.getenv("UI_DESIGN_MODEL_BASE_URL", "").strip(),
            ui_design_model_api_key=os.getenv("UI_DESIGN_MODEL_API_KEY", "").strip(),
            ui_design_model_name=os.getenv("UI_DESIGN_MODEL_NAME", "").strip(),
            ui_design_model_provider=(
                os.getenv("UI_DESIGN_MODEL_PROVIDER", "").strip().lower()
            ),
            ui_design_model_custom_headers=_parse_custom_headers(
                os.getenv("UI_DESIGN_MODEL_CUSTOM_HEADERS", "")
            ),
            ui_design_model_trust_env=(
                _env_bool("UI_DESIGN_MODEL_TRUST_ENV", default=False)
                if os.getenv("UI_DESIGN_MODEL_TRUST_ENV") is not None
                else None
            ),
            ui_design_max_tokens=int(
                os.getenv("DEVAGENTSTUDIO_UI_DESIGN_MAX_TOKENS", "32768")
            ),
            material_model_base_url=os.getenv("MATERIAL_MODEL_BASE_URL", "").strip(),
            material_model_api_key=os.getenv("MATERIAL_MODEL_API_KEY", "").strip(),
            material_model_name=os.getenv("MATERIAL_MODEL_NAME", "").strip(),
            material_model_provider=os.getenv("MATERIAL_MODEL_PROVIDER", "").strip().lower(),
            material_model_custom_headers=_parse_custom_headers(material_headers) if material_headers is not None else None,
            material_model_trust_env=(
                _env_bool("MATERIAL_MODEL_TRUST_ENV", default=False)
                if os.getenv("MATERIAL_MODEL_TRUST_ENV") is not None else None
            ),
            material_model_max_tokens=_env_int(
                "MATERIAL_MODEL_MAX_TOKENS", default=default_max_tokens, minimum=1,
            ),
            material_model_timeout_seconds=_env_float(
                "MATERIAL_MODEL_TIMEOUT_SECONDS", default=300.0, minimum=0.1,
            ),
            material_model_total_timeout_seconds=_env_float(
                "MATERIAL_MODEL_TOTAL_TIMEOUT_SECONDS", default=1500.0, minimum=0.1,
            ),
            material_file_first_text_timeout_seconds=_env_float(
                "MATERIAL_FILE_FIRST_TEXT_TIMEOUT_SECONDS", default=180.0, minimum=0.1,
            ),
            material_file_text_idle_timeout_seconds=_env_float(
                "MATERIAL_FILE_TEXT_IDLE_TIMEOUT_SECONDS", default=60.0, minimum=0.1,
            ),
            ui_design_max_retries=int(
                os.getenv("DEVAGENTSTUDIO_UI_DESIGN_MAX_RETRIES", "1")
            ),
            ui_design_concurrency=int(
                os.getenv("DEVAGENTSTUDIO_UI_DESIGN_CONCURRENCY", "3")
            ),
            build_task_plan_max_retries=int(
                os.getenv("BUILD_TASK_PLAN_MAX_RETRIES", "2")
            ),
            dag_unit_max_tokens=_env_int(
                "DEVAGENTSTUDIO_DAG_UNIT_MAX_TOKENS", default=4096, minimum=1
            ),
            dag_unit_generation_concurrency=_env_int(
                "DEVAGENTSTUDIO_DAG_UNIT_CONCURRENCY", default=3, minimum=1
            ),
            dag_business_self_check_enabled=_env_bool(
                "DEVAGENTSTUDIO_DAG_BUSINESS_SELF_CHECK_ENABLED", default=False
            ),
            checkpoint_db_path=os.getenv("DEVAGENTSTUDIO_CHECKPOINT_DB", ""),
            checkpoint_retention_days=int(
                os.getenv("DEVAGENTSTUDIO_CHECKPOINT_RETENTION_DAYS", "30")
            ),
            execution_recovery_heartbeat_seconds=execution_recovery_heartbeat_seconds(),
            execution_recovery_lease_ttl_seconds=execution_recovery_lease_ttl_seconds(),
            langsmith_tracing_enabled=_env_bool("LANGSMITH_TRACING", default=False),
            langsmith_project=os.getenv("LANGSMITH_PROJECT", ""),
            langsmith_endpoint=os.getenv("LANGSMITH_ENDPOINT", ""),
            template_engine_base_url=os.getenv(
                "DEVAGENTSTUDIO_TEMPLATE_ENGINE_BASE_URL", ""
            ).rstrip("/"),
            template_engine_connect_timeout_seconds=float(
                os.getenv(
                    "DEVAGENTSTUDIO_TEMPLATE_ENGINE_CONNECT_TIMEOUT_SECONDS", "10"
                )
            ),
            template_engine_read_timeout_seconds=float(
                os.getenv("DEVAGENTSTUDIO_TEMPLATE_ENGINE_READ_TIMEOUT_SECONDS", "120")
            ),
            version_effort_service_key=os.getenv("DEVAGENTSTUDIO_VERSION_EFFORT_SERVICE_KEY", ""),
            template_package_max_bytes=int(
                os.getenv("DEVAGENTSTUDIO_TEMPLATE_PACKAGE_MAX_BYTES", "104857600")
            ),
            template_package_max_files=int(
                os.getenv("DEVAGENTSTUDIO_TEMPLATE_PACKAGE_MAX_FILES", "10000")
            ),
            template_package_max_extracted_bytes=int(
                os.getenv(
                    "DEVAGENTSTUDIO_TEMPLATE_PACKAGE_MAX_EXTRACTED_BYTES", "524288000"
                )
            ),
            template_reconcile_enabled=_env_bool(
                "DEVAGENTSTUDIO_TEMPLATE_RECONCILE_ENABLED", default=True
            ),
            managed_database_base_url=os.getenv(
                "DEVAGENTSTUDIO_MANAGED_DATABASE_BASE_URL", "http://127.0.0.1:18081"
            ).rstrip("/"),
            managed_database_http_allowed_hosts=os.getenv(
                "DEVAGENTSTUDIO_MANAGED_DATABASE_HTTP_ALLOWED_HOSTS", ""
            ),
            managed_database_service_key=os.getenv("MANAGED_DATABASE_SERVICE_KEY", ""),
            managed_database_timeout_seconds=_env_float(
                "DEVAGENTSTUDIO_MANAGED_DATABASE_TIMEOUT_SECONDS",
                default=15.0,
                minimum=0.1,
            ),
            git_username=os.getenv("DEVAGENTSTUDIO_GIT_USERNAME", ""),
            git_token=os.getenv("DEVAGENTSTUDIO_GIT_TOKEN", ""),
            deployment_platform=os.getenv("DEVAGENTSTUDIO_PLATFORM", "")
            .strip()
            .lower(),
            npm_registry=os.getenv("DEVAGENTSTUDIO_NPM_REGISTRY", "")
            .strip()
            .rstrip("/"),
        )


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _required_any(*names: str) -> str:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def _env_int(name: str, *, default: int, minimum: int) -> int:
    """严格读取有下界的整数配置，非法值报告变量名而不静默回退默认值。"""

    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer >= {minimum}.") from exc
    if value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}.")
    return value


def _env_float(name: str, *, default: float, minimum: float) -> float:
    """严格读取有下界的浮点配置，非法值报告变量名。"""

    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number >= {minimum}.") from exc
    if value < minimum:
        raise ValueError(f"{name} must be a number >= {minimum}.")
    return value


def execution_recovery_heartbeat_seconds() -> float:
    """读取 Durable Execution lease 的心跳间隔。"""

    return _env_float(
        "XCODEAGENT_EXECUTION_RECOVERY_HEARTBEAT_SECONDS",
        default=10.0,
        minimum=0.001,
    )


def execution_recovery_lease_ttl_seconds() -> float:
    """读取 lease TTL，并确保至少覆盖三个心跳周期。"""

    heartbeat_seconds = execution_recovery_heartbeat_seconds()
    ttl_seconds = _env_float(
        "XCODEAGENT_EXECUTION_RECOVERY_LEASE_TTL_SECONDS",
        default=45.0,
        minimum=0.001,
    )
    if ttl_seconds < heartbeat_seconds * 3:
        raise ValueError(
            "XCODEAGENT_EXECUTION_RECOVERY_LEASE_TTL_SECONDS must be at least "
            "three heartbeat intervals."
        )
    return ttl_seconds


def _env_bool(name: str, *, default: bool) -> bool:
    """把常见环境变量布尔值转换为 Python 布尔值。"""

    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_custom_headers(raw: str) -> dict[str, str]:
    """把 MODEL_CUSTOM_HEADERS 环境变量解析为 header dict。

    格式："Key1: Value1\\nKey2: Value2"，与 .env 里多行字符串兼容。
    """

    if not raw or not raw.strip():
        return {}
    headers: dict[str, str] = {}
    for line in raw.strip().splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if key:
            headers[key] = value
    return headers


def dag_business_self_check_enabled() -> bool:
    """读取 DAG 执行阶段业务自检开关，未配置时默认关闭。"""

    return _env_bool("DEVAGENTSTUDIO_DAG_BUSINESS_SELF_CHECK_ENABLED", default=False)

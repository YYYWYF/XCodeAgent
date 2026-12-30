"""校验并保存技术配置，在现有技术规划启动之前准备模拟数据库。"""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.services.application_config.initial_administrators import validate_admin_change, validate_new_admins
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.application_config.schema import (
    normalize_application_configuration,
    validate_menu_root_path,
)
from app.services.data_sources import resolve_frontend_backend_domain
from app.services.managed_database_registration import ensure_managed_database_registration
from app.services.technical_plan_carryover import read_technical_plan_carryover
from app.services.template_reconcile.desired import (
    compile_template_application_config,
    compile_template_capabilities,
    is_frontend_only_application,
)
from app.services.template_reconcile.state_v3 import load_template_state_v3
from app.services.template_state import template_state_path


class TechnicalConfiguration(BaseModel):
    """明确技术配置可写字段，不接受整个 application.json 或数据库登记结果。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    projectType: Literal["frontend"] | None = None
    backendSourceId: str = Field(default="", max_length=128)
    menuRootPath: str = Field(default="/page", max_length=128)
    useBuiltin: bool = False
    loginEnabled: bool = False
    runiuEnabled: bool = False
    authorizationEnabled: bool = False
    yht: dict[str, str] = Field(default_factory=dict)
    administratorSubjects: list[str] = Field(default_factory=list)
    authorizationApi: dict[Literal["baseUrl", "viewId"], str] = Field(default_factory=dict)

    @field_validator("yht")
    @classmethod
    def validate_login_fields(cls, value: dict[str, str]) -> dict[str, str]:
        """拒绝不属于一号通可编辑范围的字段。"""
        if set(value) - {"clientId", "privateKey", "publicKey", "centerPublicKey", "centerUri",
                         "authorizeUri", "redirectUri", "endUrl", "logoutShareJs"}:
            raise ValueError("一号通配置包含未知字段。")
        return value


def is_engineering_type_locked(root: Path, state: dict[str, Any] | None = None) -> bool:
    """判断是否已生成技术规划、物化模板或经历发布/新迭代，满足任一即锁定工程类型。"""
    artifact_dir = root / WORKSPACE_ARTIFACT_DIR
    # 磁盘权威产物覆盖跨线程、重连与发起新迭代后的持久化事实；
    # state["technical_plan"] 补充当前线程刚完成第四步规划生成后的内存事实。
    return bool(
        (artifact_dir / "drafts" / "plans" / "technical-plan.json").is_file()
        or (artifact_dir / "plans" / "technical-plan.json").is_file()
        or template_state_path(root).is_file()
        or read_technical_plan_carryover(root)
        or (artifact_dir / "AGENTS.md").is_file()
        or (isinstance(state, dict) and bool(state.get("technical_plan")))
    )


def database_type_locked(root: Path, config: dict, state: dict | None) -> bool:
    """已进入清单、已有规划或模拟库绑定在途时，返回编辑不得切换数据库。"""
    progress = state or {}
    return bool(
        (config.get("managedDatabase") or {}).get("status") in {"REGISTERED", "REGISTERING", "UNKNOWN"}
        or (progress.get("technical_planning_reached_step") or 0) >= 2
        or (progress.get("technical_planning_visited_step") or 0) >= 2
        or is_engineering_type_locked(root, state)
    )


def _path_uses_link(path: Path) -> bool:
    """检查路径分量是否为软链接或 Windows 目录联接，避免跨工作区读取。"""
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _requirement_authorization_summary(
    root: Path,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统计已确认需求中的页面/操作权限规则，供第一步前后端配置自动开启权限开关。"""
    spec = state.get("requirement_spec") if isinstance(state, dict) else None
    if isinstance(spec, dict) and isinstance(spec.get("authorization_requirements"), dict):
        rules = spec["authorization_requirements"]
        page_count = len([item for item in rules.get("restrictedPages") or [] if isinstance(item, dict)])
        operation_count = len([item for item in rules.get("restrictedOperations") or [] if isinstance(item, dict)])
        return {
            "authorizationRequired": bool(page_count or operation_count),
            "pageRuleCount": page_count,
            "operationRuleCount": operation_count,
        }

    # 工作流状态未携带需求投影时，回读磁盘已确认的 product.json 索引。
    resolved_root = root.resolve()
    product_path = resolved_root
    for part in (*WORKSPACE_ARTIFACT_DIR.parts, "specs", "product.json"):
        product_path = product_path / part
        if _path_uses_link(product_path):
            return {"authorizationRequired": False, "pageRuleCount": 0, "operationRuleCount": 0}
    if not product_path.is_file() or not product_path.resolve().is_relative_to(resolved_root):
        return {"authorizationRequired": False, "pageRuleCount": 0, "operationRuleCount": 0}
    try:
        payload = json.loads(product_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"authorizationRequired": False, "pageRuleCount": 0, "operationRuleCount": 0}
    if not isinstance(payload, dict):
        return {"authorizationRequired": False, "pageRuleCount": 0, "operationRuleCount": 0}
    targets = payload.get("authorizationTargets") if isinstance(payload.get("authorizationTargets"), dict) else None
    if targets is not None:
        page_count = len([item for item in targets.get("pageRules") or [] if isinstance(item, dict)])
        operation_count = len([item for item in targets.get("operationRules") or [] if isinstance(item, dict)])
    else:
        raw_rules = [item for item in payload.get("permissionRules") or [] if isinstance(item, dict)]
        page_count = sum(1 for item in raw_rules if item.get("type") == "page")
        operation_count = sum(1 for item in raw_rules if item.get("type") == "operation")
    return {
        "authorizationRequired": bool(page_count or operation_count),
        "pageRuleCount": page_count,
        "operationRuleCount": operation_count,
    }


def technical_configuration_view(
    root: Path,
    config: dict[str, Any],
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """投影表单所需字段，私钥仅返回是否已配置。"""
    config = normalize_application_configuration(config)
    yht = dict(config["auth"]["yht"])
    has_private_key = bool(yht.pop("privateKey", ""))
    installed = load_template_state_v3(root).effective if template_state_path(root).is_file() else {}
    menus = config.get("menus") if isinstance(config.get("menus"), dict) else {}
    return {
        "configRevision": config["configRevision"],
        "engineering": config.get("engineering"),
        "menuRootPath": str(menus.get("rootPath") or "/page"),
        "useBuiltin": ((config.get("datasource") or {}).get("db") or {}).get("useBuiltin") is True,
        "auth": {"enable": config["auth"]["enable"], "yht": yht},
        "hasPrivateKey": has_private_key,
        "runiu": config["runiu"],
        "authorization": config["authorization"],
        "requirementCapabilities": _requirement_authorization_summary(root, state),
        "lockedCapabilities": {
            "login": "login" in installed,
            "authorization": "authorization" in installed,
            "engineering": is_engineering_type_locked(root, state),
            "database": database_type_locked(root, config, state),
        },
    }


def _sync_menu_root_path_artifacts(root: Path, root_path: str, *, menus_enabled: bool) -> None:
    """页面根路由变更后同步重编正式产品文档与 UI 绑定摘要，避免后续步骤沿用旧前缀。"""
    from app.services.artifact_invalidation import canonical_sha256
    from app.services.page_implementation_contract import _artifact_hash
    from app.workspace.prd_documents import (
        PRD,
        PRODUCT,
        _replace,
        compile_prd,
        legacy_product,
        persist_prd,
        read_prd,
    )

    artifact_dir = root / WORKSPACE_ARTIFACT_DIR
    if legacy_product(artifact_dir) or not (artifact_dir / PRD).is_file() or not (artifact_dir / PRODUCT).is_file():
        return
    current = read_prd(artifact_dir)
    old_plan_hash = _artifact_hash(current.plan)
    menus_payload: dict[str, Any] = {"menu_enabled": menus_enabled}
    prefix = root_path.strip().rstrip("/")
    if prefix:
        menus_payload["route_root_path"] = prefix
    # 保持需求原文、确认态、生成时间及既有删除/保留路由不变，仅按新根路由重算页面路径。
    updated_bundle = compile_prd(
        current.text,
        app_name=str(current.spec.get("app_info", {}).get("name") or "未命名应用"),
        confirmed=current.spec.get("confirmation_status") == "confirmed",
        menus=menus_payload,
        generated_at=str(current.index.get("generated_at") or ""),
        deleted=current.index.get("deletedPages"),
        routes=current.index.get("retainedRoutes"),
    )
    persist_prd(artifact_dir, updated_bundle, promote=True)

    # 若设计稿原先绑定的是刚刚更新前的同一份 ProductPlan，同步刷新其摘要避免 UI 稿被静默忽略。
    ui_path = artifact_dir / "specs" / "ui-designs.json"
    if not ui_path.is_file() or ui_path.is_symlink():
        return
    try:
        ui_designs = json.loads(ui_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(ui_designs, dict) or ui_designs.get("product_plan_sha256") != old_plan_hash:
        return
    ui_designs["product_plan_sha256"] = _artifact_hash(updated_bundle.plan)
    if isinstance(ui_designs.get("basedOn"), list):
        product_sha = canonical_sha256(artifact_dir / PRODUCT)
        ui_designs["basedOn"] = [
            {**ref, "sha256": product_sha}
            if isinstance(ref, dict) and ref.get("artifactKey") == "product-plan"
            else ref
            for ref in ui_designs["basedOn"]
        ]
    _replace(ui_path, (json.dumps(ui_designs, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def save_technical_configuration(
    root: Path,
    config: dict[str, Any],
    values: TechnicalConfiguration,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """原子保存当前工程配置，已生成工程的能力等正式规划确认后再对齐。"""
    result = normalize_application_configuration(config)
    was_frontend_only = is_frontend_only_application(result)
    frontend_only = values.projectType == "frontend"
    locked = is_engineering_type_locked(root, state)
    if locked and frontend_only != was_frontend_only:
        raise ValueError("已生成技术规划或进入后续迭代后，不允许修改工程类型。")
    login = (not frontend_only) and values.loginEnabled
    authorization = (not frontend_only) and values.authorizationEnabled
    runiu = (not frontend_only) and values.runiuEnabled
    builtin = (not frontend_only) and values.useBuiltin
    menus = dict(result.get("menus") or {"enable": True, "rootPath": "/page"})
    menus_enabled = bool(menus.get("enable", True))
    old_root_path = str(menus.get("rootPath") or "/page").strip() or "/page"
    if len(old_root_path) > 1:
        old_root_path = old_root_path.rstrip("/") or "/"
    new_root_path = validate_menu_root_path(
        values.menuRootPath,
        menus_enabled=menus_enabled,
        auth_enabled=login,
    )
    if locked and new_root_path != old_root_path:
        raise ValueError("已生成技术规划或进入后续迭代后，不允许修改页面根路由。")
    menus["rootPath"] = new_root_path
    result["menus"] = menus
    if frontend_only:
        domain = resolve_frontend_backend_domain(root, values.backendSourceId)
        result["engineering"] = {
            "type": "frontend",
            "backendSourceId": domain["sourceId"],
            "backendUrl": domain["baseUrl"],
        }
    else:
        # 默认前后端工程不写入 engineering 字段，后续仅判断 engineering.type == "frontend"。
        result.pop("engineering", None)
    datasource = result.setdefault("datasource", {"type": "database"})
    current_builtin = (datasource.get("db") or {}).get("useBuiltin") is True
    if builtin != current_builtin and database_type_locked(root, result, state):
        raise ValueError("技术配置已确认或模拟库已申请，无法更改数据库类型。")
    if builtin:
        if datasource.get("type") != "database":
            raise ValueError("模拟数据库需要数据库数据源。")
        datasource["db"] = {**(datasource.get("db") or {}), "useBuiltin": True}
    elif isinstance(datasource.get("db"), dict):
        datasource["db"].pop("useBuiltin", None)
        if not datasource["db"]:
            datasource.pop("db")
    result["auth"]["enable"] = login
    if login:
        fields = dict(values.yht)
        if not fields.get("privateKey"):
            fields.pop("privateKey", None)
        result["auth"]["yht"].update(fields)
    result["runiu"]["enabled"] = runiu
    baseline = result["authorization"]["initialAdministratorSubjects"]
    subjects = (validate_admin_change(baseline, values.administratorSubjects) if config["authorization"]["enabled"]
                else validate_new_admins(values.administratorSubjects)) if authorization else []
    api = dict(result["authorization"].get("api") or {})
    api.update(values.authorizationApi)
    result["authorization"] = {"enabled": authorization, "initialAdministratorSubjects": subjects}
    if authorization:
        result["authorization"]["api"] = api
    result = normalize_application_configuration(result)
    installed = load_template_state_v3(root).effective if template_state_path(root).is_file() else {}
    if set(installed) - set(compile_template_capabilities(result)):
        raise ValueError("已安装的模板能力需要保留，请使用前后端工程并保留已安装能力。")
    compile_template_application_config(result)
    if state is not None:
        _validate_business_capabilities(result, state, root=root)
    if result != config:
        result["configRevision"] += 1
        ApplicationConfigRepository(root).save(result)
    if new_root_path != old_root_path:
        _sync_menu_root_path_artifacts(root, new_root_path, menus_enabled=menus_enabled)
    return register_planning_database(root, result)


def register_planning_database(root: Path, config: dict[str, Any]) -> dict[str, Any]:
    """第一步保存后按权威开关注册模拟库，成功后返回包含绑定的最新版本。"""
    from app.services.managed_database_client import ManagedDatabaseRegistrationError

    if ((config.get("datasource") or {}).get("db") or {}).get("useBuiltin") is True:
        try:
            return ensure_managed_database_registration(root)
        except ManagedDatabaseRegistrationError as exc:
            if exc.uncertain:
                raise ValueError("模拟数据库注册结果待核对，请确认绑定后重试。") from None
            raise ValueError("模拟数据库注册失败，请重试。") from None
    return config


def _validate_business_capabilities(
    config: dict[str, Any],
    state: dict[str, Any],
    *,
    root: Path | None = None,
) -> None:
    """把双端工程的平台能力校验放在技术规划启动之前。"""
    from app.services.authorization_manifest import compile_authorization_resources

    # 未配置 engineering（type 为空）即默认前后端工程，仅纯前端工程跳过后端能力校验。
    if (config.get("engineering") or {}).get("type") == "frontend":
        return
    spec = state.get("requirement_spec") or {}
    product = state.get("product_plan") or {}
    rules = spec.get("authorization_requirements") or {}
    has_auth_rules = bool(rules.get("restrictedPages") or rules.get("restrictedOperations"))
    if not has_auth_rules and not spec and root is not None:
        has_auth_rules = _requirement_authorization_summary(root, state)["authorizationRequired"]
    if has_auth_rules and not config["authorization"]["enabled"]:
        raise ValueError("已确认需求包含资源授权规则，请开启权限控制或修改需求。")
    if any(item.get("system") == "runiu" for item in product.get("external_integrations") or []):
        if not (config.get("runiu") or {}).get("enabled"):
            raise ValueError("已确认需求包含孺牛联动，请开启孺牛系统或修改需求。")
    compile_authorization_resources(spec, product, application_config=config)


def validate_step_confirmation(state: dict[str, Any], step: int, answers: dict[str, Any]) -> None:
    """校验当前步骤，汇总前读取实时配置并核对所需能力。"""
    confirmation = answers.get("technicalPlanningStep")
    if set(answers) != {"technicalPlanningStep"} or not isinstance(confirmation, dict):
        raise ValueError("请从技术规划产物页确认当前步骤。")
    expected_fields = {1: {"step", "configurationChanged"}, 2: {"step", "items"},
                       3: {"step", "sources", "usage"}, 4: {"step"}}[step]
    if step == 2 and "reuseContracts" in confirmation:
        expected_fields.add("reuseContracts")
    if step == 3 and "targets" in confirmation:
        expected_fields.add("targets")
    if step == 3 and "tableDesigns" in confirmation:
        expected_fields.add("tableDesigns")
    if step == 4 and "contract" in confirmation:
        expected_fields.update({"contract", "target", "sources", "usage"})
    elif step == 4 and "selections" in confirmation:
        # 批量确认只引用已审阅的工作区草稿，禁止夹带未选接口的来源和契约正文。
        expected_fields = {"step", "selections", "usage"}
    elif step == 4 and "discardContract" in confirmation:
        expected_fields = {"step", "discardContract"}
    if set(confirmation) != expected_fields or type(confirmation.get("step")) is not int or confirmation["step"] != step:
        raise ValueError("技术规划步骤已更新，请刷新后重试。")
    if step == 1 and type(confirmation["configurationChanged"]) is not bool:
        raise ValueError("技术配置变更标记无效，请重新保存。")
    if step in {2, 3, 4}:
        from app.services.technical_planning_inputs import advance
        advance(state, step, confirmation)
    if step == 3 and not state["technical_planning_inputs"]["items"]:
        check_planning_configuration(ApplicationConfigRepository(state["workspace"]).load(), state, 4)
    if step == 1 or (step == 4 and len(confirmation) == 1):
        check_planning_configuration(ApplicationConfigRepository(state["workspace"]).load(), state, step)


def check_planning_configuration(config: dict, state: dict, step: int) -> None:
    """第一步放行前及第四步汇总前只读核验绑定与业务能力，防止绕过校验直接推进。"""
    workspace = state.get("workspace")
    root = Path(workspace).expanduser().resolve() if isinstance(workspace, str) and workspace.strip() else None
    if step in {1, 4}:
        _validate_business_capabilities(config, state, root=root)
    if (((config.get("datasource") or {}).get("db") or {}).get("useBuiltin") is True
            and (config.get("managedDatabase") or {}).get("status") != "REGISTERED"):
        raise ValueError("请在第一步确认技术配置，完成模拟数据库注册。")

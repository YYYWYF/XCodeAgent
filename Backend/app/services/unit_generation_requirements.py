"""按 Scope、正式职责和 ReuseFacts 计算本轮缺项，不产生 Candidate 或替换历史任务。"""

from collections.abc import Mapping, Sequence
from typing import Any

from app.services.frontend_design_compilation import SHARED_KIND, SHARED_UNIT_PREFIX, writable_design_files
from app.services.build_task_reuse_contracts import ReuseFacts
from app.services.planning_frozen import plain_json
from app.services.unit_generation_contracts import GenerationRequirement
from app.services.unit_generation_requirement_targets import (
    ENDPOINT_PHYSICAL_SOURCE_TYPES, endpoint_source_types, exact_id,
    resource_catalog_fingerprint, responsibility, scoped_formal_targets,
)
from app.services.unit_generation_requirements_contracts import (
    GenerationRequirementsError, UnitGenerationRequirements, fail_requirement_input,
)
from app.services.unit_task_manifest import BACKEND_MODULE_PREFIX, backend_module_unit_id
from app.services.backend_authorization_resources import (
    BACKEND_AUTH_UNIT, BACKEND_AUTH_CAPABILITY, BACKEND_AUTH_PATH, normalize_backend_constants,
)


_STRUCTURAL_UNITS = {"application:root", "app:integration"}
_FRONTEND_ENDPOINT_KINDS = {"frontend.api_module", "frontend.static_data_module"}


def _endpoint_requirements(kind: str, keys: Sequence[tuple[str, str]]) -> list[GenerationRequirement]:
    """为每个正式 Endpoint 建立实现职责，由上层按 Contract 聚合共享 API 模块 Task。"""

    return [responsibility(
        kind, contract_id, endpoint_id, description=f"实现正式接口 {contract_id}/{endpoint_id} 的前端业务访问职责。",
        kind=kind, api_contract_id=contract_id, endpoint_id=endpoint_id,
    ) for contract_id, endpoint_id in sorted(keys)]


def _backend_requirements(
    key: tuple[str, str],
    source_types: Sequence[str],
    *, composing: bool = False,
) -> list[GenerationRequirement]:
    """按 Endpoint 及物理来源集合列出职责，不按实体拆分职责或独立映射阶段。"""

    physical_types = tuple(sorted(set(source_types) & ENDPOINT_PHYSICAL_SOURCE_TYPES))
    shared_refs = {
        "artifact": "endpoint-api-design",
        "api_contract_id": key[0],
        "endpoint_id": key[1],
        "target_id": key[1],
        # 保留静态与孺牛标识供 Business 和 Controller 选规则，基础设施职责仍只看物理来源。
        "data_source_types": sorted(set(source_types)),
        **({"composition": True} if composing else {}),
    }
    result = [responsibility(
        "backend.foundation", *key,
        description=(f"按 {key[0]}/{key[1]} 编排所选表和上游连接准备共享骨架，复用已有实现。" if composing else
                     f"准备 {key[0]}/{key[1]} 所需 PO、基础 Mapper、无业务方法 Repository 或 FeignClient 骨架。"),
        kind="backend.foundation", **shared_refs,
    )] if physical_types else []
    result.append(responsibility(
        "backend.endpoint.objects", *key,
        description=f"实现 Endpoint {key[0]}/{key[1]} 的请求、响应及内部对象职责。",
        kind="backend.objects", **shared_refs,
    ))
    if "database" in physical_types:
        result.append(responsibility(
            "backend.repository", *key,
            description=f"实现 Endpoint {key[0]}/{key[1]} 的数据库访问职责。",
            kind="backend.repository", **shared_refs,
        ))
    if "external_api" in physical_types:
        result.append(responsibility(
            "backend.upstream", *key,
            description=f"实现 Endpoint {key[0]}/{key[1]} 的上游 Client、传输合同及来源快照职责。",
            kind="backend.upstream", **shared_refs,
        ))
    result.extend([
        responsibility(
            "backend.application_service", *key,
            description=(
                f"按已确认的编排规则实现 Endpoint {key[0]}/{key[1]} 的执行顺序、数据传递、异常处理及结果组装。"
                if composing else f"实现 Endpoint {key[0]}/{key[1]} 的字段映射、多来源组合、"
                "业务说明及响应转换职责。"
            ),
            kind="backend.application_service", **shared_refs,
        ),
        responsibility(
            "backend.endpoint_controller", *key,
            description=f"实现 Endpoint {key[0]}/{key[1]} 的内部接口适配职责。",
            kind="backend.endpoint_controller", **shared_refs,
        ),
    ])
    return result


def _unit_responsibilities(
    unit_id: str, pages: Mapping, endpoints: Mapping,
    source_types_by_endpoint: Mapping[tuple[str, str], Sequence[str]], plan: dict,
    composition_keys: set[tuple[str, str]],
) -> list[GenerationRequirement]:
    """由 Unit 的正式身份选择职责规则；未知 Unit 不能默认为任意模型任务。"""

    if unit_id in _STRUCTURAL_UNITS or unit_id == "frontend:shell":
        return []
    if unit_id.startswith("page:"):
        page_id = unit_id.removeprefix("page:")
        if page_id not in pages:
            fail_requirement_input("GENERATION_UNIT_OUTSIDE_SCOPE", f"页面 Unit {unit_id} 不在当前正式 Scope 内。", unit_ids=[unit_id])
        return [responsibility(
            "frontend.page", page_id, description=f"实现页面 {page_id} 的当前正式 PageImplementationContract。",
            kind="frontend.page", page_id=page_id,
        )]
    if unit_id == "frontend:api-client":
        if not endpoints:
            return []
        return _endpoint_requirements("frontend.api_module", list(endpoints))
    if unit_id.startswith("frontend:data:"):
        source_id = unit_id.removeprefix("frontend:data:")
        if source_id != "static":
            fail_requirement_input("GENERATION_UNIT_UNSUPPORTED", f"当前正式静态数据 Unit 身份必须为 frontend:data:static，收到 {unit_id}。", unit_ids=[unit_id])
        return _endpoint_requirements(
            "frontend.static_data_module",
            [key for key in endpoints if not source_types_by_endpoint[key] and key not in composition_keys],
        )
    if unit_id == "backend:bootstrap":
        source_types = {
            source_type
            for endpoint_types in source_types_by_endpoint.values()
            for source_type in endpoint_types
        } & ENDPOINT_PHYSICAL_SOURCE_TYPES
        return [responsibility(
            "backend.bootstrap", source_type,
            artifact="endpoint-api-design",
            description=f"提供 {source_type} 数据源所需的后端公共基础能力。",
            kind="backend.bootstrap", data_source_type=source_type,
        ) for source_type in sorted(source_types)]
    if unit_id.startswith(BACKEND_MODULE_PREFIX):
        matches = [key for key in endpoints if unit_id == backend_module_unit_id(key[0])]
        if not matches:
            fail_requirement_input("GENERATION_UNIT_OUTSIDE_SCOPE", f"后端模块 Unit {unit_id} 不在当前 Scope 内。", unit_ids=[unit_id])
        return [requirement for key in sorted(matches)
                for requirement in _backend_requirements(key, source_types_by_endpoint[key], composing=key in composition_keys)]
    if unit_id == "frontend:auth-guard":
        fingerprint = resource_catalog_fingerprint(plan)
        return [] if fingerprint is None else [responsibility(
            "frontend.auth.resources", fingerprint, description="将当前已确认的完整资源目录物化到 resources.ts。",
            kind="frontend.auth.resources", resource_catalog_fingerprint=fingerprint,
            paths=["frontend/src/constants/resources.ts"],
        )]
    fail_requirement_input("GENERATION_UNIT_UNSUPPORTED", f"Unit {unit_id} 尚无明确的生成职责规则。", unit_ids=[unit_id])


def _is_satisfied(unit_id: str, requirement: GenerationRequirement, facts: ReuseFacts) -> bool:
    """仅匹配精确 capability 或正式前端 Endpoint owner，不检查 Task 数量和执行状态。"""

    capability = requirement.requirement_id
    if facts.reusable_capabilities_by_unit.get(unit_id, {}).get(capability):
        return True
    if any(item.unit_id == unit_id and item.capability_id == capability for item in facts.external_capabilities):
        return True
    refs = requirement.source_refs
    if refs.get("kind") in _FRONTEND_ENDPOINT_KINDS:
        return any(
            owner.api_contract_id == refs["api_contract_id"] and owner.endpoint_id == refs["endpoint_id"]
            for owner in facts.retained_endpoint_owners
        )
    return False


def _requires_endpoint_source_types(
    required_unit_ids: Sequence[str],
    endpoints: Mapping,
    *,
    frontend_only: bool = False,
) -> bool:
    """判断当前职责集合是否真的需要读取 Endpoint Design 的来源映射。"""

    if frontend_only or not endpoints:
        return False
    return any(
        unit_id in {"frontend:api-client", "frontend:data:static", "backend:bootstrap"}
        or unit_id.startswith(BACKEND_MODULE_PREFIX)
        for unit_id in required_unit_ids
    )


def resolve_generation_requirements(
    *, required_unit_ids: Sequence[str], build_execution_scope: Mapping[str, Any],
    unit_skeleton: Mapping[str, Any], reuse_facts: ReuseFacts, formal_target: Mapping[str, Any],
    endpoint_designs: Sequence[Mapping[str, Any]] = (),
    completed_backend_endpoints: Sequence[tuple[str, str]] = (),
    backend_auth_resources: Mapping[str, Any] | None = None,
    frontend_design_slices: Mapping[str, Any] | None = None,
    frontend_only: bool = False,
) -> UnitGenerationRequirements:
    """计算当前 Scope 的新增职责、策略和 planning 集合；source type 只来自 Endpoint Design。

    本函数只读输入，异常携带 T1.1 issues。TechnicalPlan 的 entity_ids 只保留业务语义，
    不参与职责数量、阶段、数据源或 target_id 决策；未知职责和冲突基线显式失败。
    空需求不调度，共享 Unit 可保留全部历史 Task 并仅返回缺项，绝不产生 replacement requirement。
    """

    facts = ReuseFacts.model_validate(reuse_facts)
    if facts.issues:
        raise GenerationRequirementsError(facts.issues)
    if not isinstance(required_unit_ids, (list, tuple)):
        fail_requirement_input("REQUIRED_UNITS_INVALID", "required_unit_ids 必须为明确的 ID 数组。")
    required = sorted({exact_id(unit_id, "required_unit_ids") for unit_id in required_unit_ids})
    if frontend_only:
        forbidden_backend = [unit_id for unit_id in required if unit_id.startswith("backend:")]
        if forbidden_backend:
            fail_requirement_input(
                "FRONTEND_ONLY_BACKEND_UNIT_FORBIDDEN",
                "纯前端模式不允许规划后端任务。",
                unit_ids=forbidden_backend,
            )
    units = unit_skeleton.get("build_units")
    if not isinstance(units, Mapping):
        fail_requirement_input("REQUIRED_UNIT_MISSING", "当前 Unit Skeleton 缺少有效的 build_units。", unit_ids=required)
    missing = [unit_id for unit_id in required if unit_id not in units]
    if missing:
        fail_requirement_input("REQUIRED_UNIT_MISSING", f"当前 Unit Skeleton 缺少必需 Unit：{', '.join(missing)}。", unit_ids=missing)
    for unit_id in required:
        if not isinstance(units[unit_id], Mapping) or units[unit_id].get("id") != unit_id:
            fail_requirement_input("GENERATION_UNIT_IDENTITY_INVALID", "Unit Skeleton 的 key 与节点身份必须一致。", unit_ids=[unit_id], category="platform")
    if not isinstance(formal_target, Mapping) or not isinstance(build_execution_scope, Mapping):
        fail_requirement_input("FORMAL_GENERATION_INPUT_INVALID", "formal_target 与 BuildExecutionScope 必须为明确对象。")
    plan = plain_json(formal_target)
    pages, endpoints = scoped_formal_targets(plan, build_execution_scope)
    composition_keys = set()
    if _requires_endpoint_source_types(required, endpoints, frontend_only=frontend_only):
        sources = endpoint_source_types(endpoint_designs, endpoints)
        # 编排是接口实现方式，不能把它作为物理来源交给 Bootstrap 或 Skill 选择器。
        composition_keys = {(item["apiContractId"], item["endpointId"]) for item in endpoint_designs
                            if item.get("composition") is not None}
    else:
        sources = {key: frozenset() for key in endpoints}
    requirements_by_unit = {}
    strategies = {}
    for unit_id in required:
        if unit_id.startswith(SHARED_UNIT_PREFIX):
            record = (frontend_design_slices or {}).get(unit_id)
            if record is None or unit_id != SHARED_UNIT_PREFIX + record["id"]:
                fail_requirement_input("FRONTEND_SHARED_DESIGN_MISSING", f"{unit_id} 缺少冻结公共模块设计。")
            paths = writable_design_files(record)
            identifier = record["id"]
            requirements_by_unit[unit_id] = [GenerationRequirement(
                requirement_id=f"{SHARED_KIND}:{identifier}", description=record["technical_decisions"],
                source_refs={"kind": SHARED_KIND, "target_id": identifier, "paths": sorted(paths)},
            )] if paths else []
            strategies[unit_id] = "deterministic" if paths else "reuse_only"
            continue
        if unit_id == BACKEND_AUTH_UNIT:
            # 完成事实只认最近成功应用的清单，不复用旧任务声明或计算内容摘要。
            resource_state = backend_auth_resources or {}
            constants = normalize_backend_constants(resource_state.get("constants", []))
            satisfied = resource_state.get("applied") is True
            duties = [] if not constants or satisfied else [GenerationRequirement(
                requirement_id=BACKEND_AUTH_CAPABILITY,
                description="将全部接口的业务权限资源常量写入 AuthConstants.java。",
                source_refs={"artifact": "technical-plan", "kind": BACKEND_AUTH_CAPABILITY,
                             "target_id": BACKEND_AUTH_CAPABILITY, "capability_id": BACKEND_AUTH_CAPABILITY,
                             "constants": constants, "paths": [BACKEND_AUTH_PATH]},
            )]
            requirements_by_unit[unit_id] = duties
            strategies[unit_id] = "deterministic" if duties else "reuse_only" if constants else "not_required"
            continue
        # 配置检查只服务本轮待开发的后端接口；已完成接口仍保留前端调用上下文。
        unit_sources = sources
        if unit_id == "backend:bootstrap" and build_execution_scope.get("type") == "page":
            completed = set(completed_backend_endpoints)
            unit_sources = {key: types for key, types in sources.items() if key not in completed}
        duties = _unit_responsibilities(unit_id, pages, endpoints, unit_sources, plan, composition_keys)
        if build_execution_scope.get("type") == "page" and unit_id.startswith(BACKEND_MODULE_PREFIX):
            # 同模块 A 完成、B 未完成时，只移除 A 的后端职责，前端调用职责保持完整。
            completed = set(completed_backend_endpoints)
            duties = [item for item in duties if (
                item.source_refs.get("api_contract_id"), item.source_refs.get("endpoint_id"),
            ) not in completed]
        missing = [item for item in duties if not _is_satisfied(unit_id, item, facts)]
        if unit_id in _STRUCTURAL_UNITS:
            strategy = "structural_only"
        elif unit_id == "frontend:shell":
            strategy = "prerequisite_only"
            if not any(item.unit_id == unit_id and item.capability_id == "frontend.shell.ready" for item in facts.external_capabilities):
                fail_requirement_input("SHELL_PREREQUISITE_MISSING", "frontend:shell 缺少平台已验证的模板前置能力。", unit_ids=[unit_id])
        elif not duties:
            strategy = "not_required"
        elif not missing:
            strategy = "reuse_only"
        else:
            strategy = "deterministic" if unit_id == "frontend:auth-guard" else "model"
        requirements_by_unit[unit_id] = sorted(missing, key=lambda item: item.requirement_id)
        strategies[unit_id] = strategy
    return UnitGenerationRequirements(
        generation_requirements_by_unit=requirements_by_unit,
        generation_strategy_by_unit=strategies,
        planning_unit_ids=[unit_id for unit_id in required if requirements_by_unit[unit_id] and strategies[unit_id] in {"model", "deterministic"}],
    )

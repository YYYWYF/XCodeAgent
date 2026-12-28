"""DAG 任务业务验收标准的确定性编译器。

本模块只负责把已确认正式产物编译成可追溯的业务检查，不读取工作区源码，
也不调用模型。源码读取和断言执行由 ``business_acceptance_verifier`` 负责。
"""

from __future__ import annotations

from app.services.api_schema_refs import resolve_body_schema
from copy import deepcopy
from hashlib import sha256
import json
import re
from typing import Any

from app.services.api_design_mapping_rules import mapping_business_description, mapping_sources
from app.services.page_identity import canonical_page_entry_path
from app.services.page_task_freshness import without_ui_references
from app.services.runiu_endpoint import runiu_snapshot


BUSINESS_ACCEPTANCE_KINDS = (
    "frontend.api_contract",
    "frontend.page_endpoint_usage",
    "frontend.static_data_contract",
    "backend.foundation_contract",
    "backend.objects_contract",
    "backend.repository_contract",
    "backend.application_service_contract",
    "backend.endpoint_contract",
    "backend.upstream_contract",
)

BUSINESS_VERIFIER_NAMES = {
    "frontend.api_contract": "frontend_api_contract",
    "frontend.page_endpoint_usage": "frontend_page_endpoint_usage",
    "frontend.static_data_contract": "frontend_static_data_contract",
    "backend.foundation_contract": "backend_foundation_contract",
    "backend.objects_contract": "backend_objects_contract",
    "backend.repository_contract": "backend_repository_contract",
    "backend.application_service_contract": "backend_application_service_contract",
    "backend.endpoint_contract": "backend_endpoint_contract",
    "backend.upstream_contract": "backend_upstream_contract",
}

DELIVERABLE_TARGET_IDENTITY_FIELD_BY_KIND = {
    "frontend.page": "page_id",
    "frontend.api_module": "endpoint_id",
    "frontend.static_data_module": "endpoint_id",
    "frontend.shared_capability": "target_id",
    "frontend.shared_module": "target_id",
    "backend.foundation": "endpoint_id",
    "backend.objects": "endpoint_id",
    "backend.repository": "endpoint_id",
    "backend.application_service": "endpoint_id",
    "backend.endpoint_controller": "endpoint_id",
    "backend.upstream": "endpoint_id",
    "backend.bootstrap": "data_source_type",
    "backend.auth.resources": "target_id",
}
DELIVERABLE_KINDS = tuple(DELIVERABLE_TARGET_IDENTITY_FIELD_BY_KIND)

_FRONTEND_DELIVERABLE_KINDS = {
    "frontend.page",
    "frontend.api_module",
    "frontend.static_data_module",
    "frontend.shared_capability",
    "frontend.shared_module",
}
_BACKEND_DELIVERABLE_KINDS = set(DELIVERABLE_KINDS) - _FRONTEND_DELIVERABLE_KINDS
_CHECK_ORDER = {kind: index for index, kind in enumerate(BUSINESS_ACCEPTANCE_KINDS)}
_MAX_ITEMS = 100
_MAX_SCHEMA_DEPTH = 6


def compile_business_acceptance(
    tasks: list[dict[str, Any]],
    context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """在任务完成归一化和 Unit 编译后生成业务验收检查。"""

    compile_context = context if isinstance(context, dict) else {}
    return [_compile_task(task, compile_context) for task in tasks]


def compile_repair_business_acceptance(
    task: dict[str, Any],
    parent_task: dict[str, Any],
) -> dict[str, Any]:
    """让 Repair Task 原样继承失败父任务的业务检查，禁止降低预期。"""

    compiled = deepcopy(task)
    parent_checks = _dict_items(parent_task.get("business_acceptance_checks"))
    compiled["business_acceptance_checks"] = deepcopy(parent_checks)
    compiled["business_acceptance_inherited_from"] = str(
        parent_task.get("id") or ""
    )
    return compiled


def normalize_deliverables(value: Any) -> list[dict[str, Any]]:
    """把模型交付物投射到当前允许字段，忽略所有平台拥有的检查字段。"""

    result: list[dict[str, Any]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        deliverable_id = _text(item.get("id"))
        kind = _text(item.get("kind"))
        paths = _dedupe_paths(item.get("paths"))
        if not deliverable_id or not kind:
            continue
        result.append(
            {
                "id": deliverable_id,
                "kind": kind,
                "target_id": _text(item.get("target_id")),
                "paths": paths,
                "provides": _dedupe_strings(item.get("provides")),
            }
        )
    return result


def business_acceptance_contract_errors(
    task: dict[str, Any],
    *,
    allow_missing_deliverable: bool = False,
    context: dict[str, Any] | None = None,
) -> list[str]:
    """校验交付物、业务检查、路径和来源是否满足当前 DAG 契约。"""

    task_id = _text(task.get("id"), "<unknown>")
    owner = _text(task.get("owner"))
    unit_id = _text(task.get("unit_id"), "application:root")
    deliverables = normalize_deliverables(task.get("deliverables"))
    errors: list[str] = []
    if (
        not allow_missing_deliverable
        and _requires_business_deliverable(task)
        and not deliverables
    ):
        errors.append(f"Task {task_id} must declare at least one deliverable.")

    deliverable_ids: set[str] = set()
    allowed_paths = _task_allowed_paths(task)
    for deliverable in deliverables:
        deliverable_id = deliverable["id"]
        kind = deliverable["kind"]
        if deliverable_id in deliverable_ids:
            errors.append(f"Task {task_id} contains duplicate deliverable id {deliverable_id}.")
        deliverable_ids.add(deliverable_id)
        if kind not in DELIVERABLE_KINDS:
            errors.append(f"Task {task_id} has unsupported deliverable kind {kind}.")
        if kind in _FRONTEND_DELIVERABLE_KINDS and (
            owner != "frontend" or not unit_id.startswith(("page:", "frontend:"))
        ):
            errors.append(
                f"Task {task_id} frontend deliverable {deliverable_id} has invalid owner or Unit."
            )
        if kind in _BACKEND_DELIVERABLE_KINDS and (
            owner != "backend" or not unit_id.startswith("backend:")
        ):
            errors.append(
                f"Task {task_id} backend deliverable {deliverable_id} has invalid owner or Unit."
            )
        paths = deliverable["paths"]
        if not paths and kind != "frontend.shared_capability":
            errors.append(f"Deliverable {deliverable_id} must declare paths.")
        for path in paths:
            normalized = normalize_repo_path(path)
            if not normalized or _is_absolute_repo_path(path) or ".." in normalized.split("/"):
                errors.append(f"Deliverable {deliverable_id} contains unsafe path {path}.")
                continue
            if not _path_matches_any(normalized, allowed_paths):
                errors.append(
                    f"Deliverable {deliverable_id} path {path} is outside the task scope."
                )
        if kind == "backend.endpoint_controller":
            errors.extend(_endpoint_deliverable_errors(task, deliverable))
    errors.extend(_page_deliverable_errors(task, deliverables, context or {}))

    source_refs = _dict_value(task.get("source_refs"))
    entity_ids = set(_string_list(source_refs.get("entity_ids")))
    endpoint_ids = set(_string_list(source_refs.get("endpoint_ids")))
    # Entity ID 由 TechnicalPlan Contract 注入并单独消费，不能再从 Endpoint 物理映射反推。

    checks = _dict_items(task.get("business_acceptance_checks"))
    check_ids: set[str] = set()
    for check in checks:
        check_id = _text(check.get("id"))
        deliverable_id = _text(check.get("deliverable_id"))
        kind = _text(check.get("kind"))
        if not check_id:
            errors.append(f"Task {task_id} contains a business check without id.")
        if check_id in check_ids:
            errors.append(f"Task {task_id} contains duplicate business check id {check_id}.")
        check_ids.add(check_id)
        if deliverable_id not in deliverable_ids:
            errors.append(
                f"Business check {check_id or '<unknown>'} references unknown deliverable {deliverable_id or '<empty>'}."
            )
        if kind not in BUSINESS_ACCEPTANCE_KINDS:
            errors.append(f"Business check {check_id or '<unknown>'} has unsupported kind {kind}.")
        if kind not in BUSINESS_VERIFIER_NAMES:
            errors.append(f"Business check {check_id or '<unknown>'} has no registered verifier.")
        sources = _dict_items(check.get("sources"))
        if not sources:
            errors.append(f"Business check {check_id or '<unknown>'} has no formal sources.")
        for source in sources:
            if not _text(source.get("artifact")):
                errors.append(f"Business check {check_id or '<unknown>'} has an empty source artifact.")
            if not _text(source.get("target_id")):
                errors.append(f"Business check {check_id or '<unknown>'} has an empty source target.")
            if not _text(source.get("pointer")):
                errors.append(f"Business check {check_id or '<unknown>'} has an empty source pointer.")
            if not _text(source.get("sha256")):
                errors.append(f"Business check {check_id or '<unknown>'} has an empty source hash.")
            source_target = _text(source.get("target_id"))
            artifact = _text(source.get("artifact"))
            if artifact in {"api_contract", "endpoint_detail"} and endpoint_ids and source_target not in endpoint_ids:
                errors.append(
                    f"Business check {check_id or '<unknown>'} references endpoint {source_target} outside the Unit."
                )
            if artifact == "api_design" and endpoint_ids and source_target not in endpoint_ids:
                errors.append(
                    f"Business check {check_id or '<unknown>'} references API design {source_target} outside the Unit."
                )
            if artifact == "page_implementation_contract":
                page_id = unit_id.split(":", 1)[1] if unit_id.startswith("page:") else ""
                if page_id and source_target != page_id:
                    errors.append(
                        f"Business check {check_id or '<unknown>'} references page {source_target} outside the Unit."
                    )
        target_paths = _dedupe_paths(check.get("target_paths"))
        if not target_paths:
            errors.append(f"Business check {check_id or '<unknown>'} has no target paths.")
        for path in target_paths:
            if not _path_matches_any(path, allowed_paths):
                errors.append(
                    f"Business check {check_id or '<unknown>'} target path {path} is outside the task scope."
                )
        verification = _dict_value(check.get("verification"))
        if verification.get("mode") != "deterministic":
            errors.append(f"Business check {check_id or '<unknown>'} must use deterministic verification.")
        if verification.get("verifier") != BUSINESS_VERIFIER_NAMES.get(kind):
            errors.append(f"Business check {check_id or '<unknown>'} verifier does not match its kind.")
        if check.get("required") is not True:
            errors.append(f"Business check {check_id or '<unknown>'} must be required.")
        if check.get("verification_stage") != "build":
            errors.append(f"Business check {check_id or '<unknown>'} must run at build stage.")
        errors.extend(_expected_field_errors(check_id, kind, check.get("expected")))
    errors.extend(_frontend_api_deliverable_target_errors(task_id, deliverables, checks))
    return _dedupe_strings(errors)


def normalize_repo_path(value: Any) -> str:
    """将 Windows、macOS 和 Linux 输入归一为相对仓库路径。"""

    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return "/".join(part for part in text.split("/") if part not in {"", "."})


def canonical_frontend_api_module_path(api_contract_id: str) -> str:
    """按 API Contract 身份生成唯一的前端业务 API 模块路径。"""

    contract_id = str(api_contract_id or "").strip()
    if not contract_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", contract_id):
        raise ValueError(f"API Contract ID 不能用于生成前端 API 模块路径：{api_contract_id!r}")
    stem_source = re.sub(r"(?:[_-])api$", "", contract_id, flags=re.IGNORECASE)
    parts = [part for part in re.split(r"[_-]+", stem_source) if part]
    if not parts:
        raise ValueError(f"API Contract ID 缺少业务模块名：{api_contract_id!r}")
    stem = parts[0][:1].lower() + parts[0][1:]
    stem += "".join(part[:1].upper() + part[1:] for part in parts[1:])
    return f"frontend/src/apis/{stem}Api.ts"


def frontend_api_task_id(
    unit_id: str,
    api_contract_id: str,
    endpoint_ids: list[str] | tuple[str, ...],
) -> str:
    """按当前 Unit、Contract 和本轮 Endpoint 集合生成稳定的前端 API Task ID。"""

    normalized_unit = str(unit_id or "").strip()
    normalized_contract = str(api_contract_id or "").strip()
    normalized_endpoints = tuple(sorted({str(endpoint_id).strip() for endpoint_id in endpoint_ids}))
    if not normalized_unit or not normalized_contract or not normalized_endpoints or any(
        not endpoint_id for endpoint_id in normalized_endpoints
    ):
        raise ValueError("前端 API Task ID 必须绑定有效的 Unit、Contract 和 Endpoint 集合。")
    payload = {
        "unit_id": normalized_unit,
        "api_contract_id": normalized_contract,
        "endpoint_ids": normalized_endpoints,
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    suffix = sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{normalized_unit}::{normalized_contract}::api-module::{suffix}"


def _compile_task(task: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """根据单个任务的交付物和正式产物生成稳定的业务检查列表。"""

    compiled = deepcopy(task)
    deliverables = normalize_deliverables(task.get("deliverables"))
    compiled["deliverables"] = deliverables
    if not deliverables:
        compiled["business_acceptance_checks"] = []
        return compiled
    if task.get("kind") == "repair" and _dict_items(task.get("business_acceptance_checks")):
        return compiled
    formal = _formal_inputs(context, task)
    checks: list[dict[str, Any]] = []
    # 同一种业务契约可能由 Entity、PO、DTO、Converter 等多个兄弟交付物共同实现。
    # 验收必须读取该类交付物的完整路径集合，不能要求每个单文件独立承担整条契约。
    for deliverable in _aggregate_deliverables_by_kind(deliverables):
        checks.extend(_checks_for_deliverable(task, deliverable, formal))
    checks.sort(key=lambda item: (_CHECK_ORDER.get(str(item.get("kind")), 999), str(item.get("id"))))
    compiled["business_acceptance_checks"] = checks
    return compiled


def _aggregate_deliverables_by_kind(
    deliverables: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按交付物 kind 聚合兄弟路径，并保留首个交付物作为检查锚点。"""

    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for deliverable in deliverables:
        kind = _text(deliverable.get("kind"))
        if kind not in grouped:
            grouped[kind] = deepcopy(deliverable)
            grouped[kind]["paths"] = []
            grouped[kind]["provides"] = []
            grouped[kind]["target_ids"] = []
            order.append(kind)
        grouped[kind]["paths"] = _dedupe_paths(
            [*grouped[kind]["paths"], *deliverable.get("paths", [])]
        )
        grouped[kind]["provides"] = _dedupe_strings(
            [*grouped[kind]["provides"], *deliverable.get("provides", [])]
        )
        grouped[kind]["target_ids"] = _dedupe_strings(
            [*grouped[kind]["target_ids"], _text(deliverable.get("target_id"))]
        )
    return [grouped[kind] for kind in order]


def _checks_for_deliverable(
    task: dict[str, Any],
    deliverable: dict[str, Any],
    formal: dict[str, Any],
) -> list[dict[str, Any]]:
    """把单个交付物映射到已实现的确定性检查类型。"""

    kind = deliverable["kind"]
    if kind == "frontend.api_module":
        endpoints = _frontend_api_endpoint_expectations(formal, deliverable)
        allowed_existing_endpoints = _frontend_api_allowed_existing_endpoint_expectations(
            formal, endpoints
        )
        return [
            _business_check(
                task,
                deliverable,
                "frontend.api_contract",
                "前端业务 API 模块必须实现已确认的 method、path、请求参数和响应结构。",
                _api_sources(formal, endpoints),
                {
                    # endpoints 保留为 required 的兼容投影，owner/reuse 只消费它，
                    # verifier 则同时读取 required 与 allowed-existing 两个集合。
                    "endpoints": endpoints,
                    "required_endpoints": endpoints,
                    "allowed_existing_endpoints": allowed_existing_endpoints,
                },
            )
        ] if endpoints else []
    if kind == "frontend.page":
        required = _required_endpoint_ids(formal)
        if not required:
            return []
        endpoints = [item for item in _endpoint_expectations(formal) if item.get("endpoint_id") in required]
        sources = _page_sources(formal, endpoints)
        return [
            _business_check(
                task,
                deliverable,
                "frontend.page_endpoint_usage",
                "页面或其任务内可达组件必须实际调用 PageImplementationContract 声明的业务接口。",
                sources,
                {
                    "page_id": _text(formal.get("page_contract", {}).get("pageId")),
                    "required_endpoint_ids": required,
                    "endpoints": endpoints,
                },
            )
        ]
    if kind == "frontend.static_data_module":
        entity = _primary_entity(formal)
        if not entity:
            return []
        endpoints = _endpoint_expectations(formal)
        operations = _operation_expectations(formal, frontend_static=True)
        return [
            _business_check(
                task,
                deliverable,
                "frontend.static_data_contract",
                "静态数据业务模块必须实现已确认字段、种子数据、返回 envelope 和声明的操作结构。",
                _entity_sources(formal, entity) + _api_sources(formal, endpoints),
                {
                    "entity": _entity_expectation(entity),
                    "endpoints": endpoints,
                    "operations": operations,
                    "static_design": _dict_value(entity.get("static_design")),
                    "forbidden_imports": ["axios", "fetch", "src/apis/service", "@/apis/service"],
                },
            )
        ]
    if kind == "backend.foundation":
        from app.services.backend_foundation_inputs import foundation_expectations

        sources = _endpoint_detail_sources(formal)
        if not sources:
            return []
        expectations = [foundation_expectations(design) for design in formal["endpoint_designs"]]
        return [_business_check(
            task,
            deliverable,
            "backend.foundation_contract",
            "模块基础任务必须落实已确认的数据库骨架或外部 API 连接配置。",
            sources,
            {
                "source_types": sorted({kind for item in expectations for kind in item["source_types"]}),
                "tables": [table for item in expectations for table in item["tables"]],
                "config_keys": sorted({key for item in expectations for key in item["config_keys"]}),
            },
        )]
    if kind == "backend.objects":
        entities = _selected_entities(formal)
        if not entities:
            return []
        endpoints = _endpoint_expectations(formal)
        return [
            _business_check(
                task,
                deliverable,
                "backend.objects_contract",
                "后端 PO、Entity、DTO 与 Converter 必须落实字段、表列绑定和类型化转换链。",
                [source for entity in entities for source in _entity_sources(formal, entity)]
                + _api_sources(formal, endpoints),
                {
                    "entities": [_entity_expectation(entity) for entity in entities],
                    "endpoints": endpoints,
                },
            )
        ]
    if kind == "backend.repository":
        # 显式选表的查询即使返回值全由业务生成，也需要验收实际访问。
        operations = [
            operation
            for operation in _operation_expectations(formal)
            if operation.get("requires_repository") is True
        ]
        entities = _selected_entities(formal)
        if not operations and not entities:
            return []
        return [
            _business_check(
                task,
                deliverable,
                "backend.repository_contract",
                "Repository/Mapper 必须按 Endpoint API 设计中的数据库字段和处理逻辑实现访问语义。",
                [source for entity in entities for source in _entity_sources(formal, entity)]
                + _endpoint_detail_sources(formal),
                {"entities": [_entity_expectation(entity) for entity in entities], "operations": operations},
            )
        ]
    if kind == "backend.application_service":
        operations = _operation_expectations(formal)
        if len(operations) == 1:
            # 单接口业务任务只使用本次获批的 Service 签名，避免借用同类其他接口的调用。
            operations[0]["service_methods"] = sorted({
                match.group(1) for item in _dict_items(task.get("change_scope"))
                if item.get("path") in deliverable["paths"]
                and item["path"].endswith(("Service.java", "ServiceImpl.java"))
                if (match := re.search(r"([\w$]+)\s*\(", _text(item.get("description")).split("\n", 1)[0]))
            })
        descriptions = _business_description_expectations(formal)
        if not operations and not descriptions:
            return []
        endpoints = _endpoint_expectations(formal)
        return [
            _business_check(
                task,
                deliverable,
                "backend.application_service_contract",
                "ApplicationService 须按已确认的接口规则处理请求、调用所选来源并组装响应。",
                _endpoint_detail_sources(formal) + _api_sources(formal, endpoints),
                {"operations": operations, "endpoints": endpoints, "business_descriptions": descriptions},
            )
        ]
    if kind == "backend.endpoint_controller":
        endpoints = _endpoint_expectations(formal)
        # Controller 直接绑定路径、查询和请求头参数，DTO 内部字段与返回值由 Business 处理。
        descriptions = [item for item in _business_description_expectations(formal)
                        if item["side"] == "request" and item["location"] in {"path", "query", "header"}]
        if not endpoints and not descriptions:
            return []
        return [
            _business_check(
                task,
                deliverable,
                "backend.endpoint_contract",
                "Controller 必须按 API Contract 暴露 method/path、绑定 DTO、返回约定状态码并委托 ApplicationService。",
                _api_sources(formal, endpoints) + _endpoint_detail_sources(formal),
                {
                    "endpoints": endpoints,
                    "operations": _operation_expectations(formal),
                    "business_descriptions": descriptions,
                },
            )
        ]
    if kind == "backend.upstream":
        designs = _external_designs(formal)
        if not designs:
            return []
        endpoints = _endpoint_expectations(formal)
        return [
            _business_check(
                task,
                deliverable,
                "backend.upstream_contract",
                "Upstream 必须实现已确认的传输对象、可选 Converter、Client、配置和错误适配。",
                [source for entity in designs for source in _entity_sources(formal, entity)]
                + _api_sources(formal, endpoints),
                {
                    "external_apis": [
                        expectation
                        for entity in designs
                        for expectation in _external_api_expectations(entity, endpoints)
                    ]
                },
            )
        ]
    return []


def _frontend_api_endpoint_expectations(
    formal: dict[str, Any], deliverable: dict[str, Any]
) -> list[dict[str, Any]]:
    """按前端 API 交付物声明的 Endpoint 或 API Contract 收窄验收范围。"""

    target_ids = set(
        _dedupe_strings(
            [
                _text(deliverable.get("target_id")),
                *_string_list(deliverable.get("target_ids")),
            ]
        )
    )
    return [
        endpoint
        for endpoint in _endpoint_expectations(formal)
        if _text(endpoint.get("endpoint_id")) in target_ids
        or _text(endpoint.get("api_contract_id")) in target_ids
    ]


def _frontend_api_deliverable_target_errors(
    task_id: str,
    deliverables: list[dict[str, Any]],
    checks: list[dict[str, Any]],
) -> list[str]:
    """拒绝无法映射到当前正式 Endpoint 或 API Contract 的前端 API target_id。"""

    api_deliverables = [
        deliverable
        for deliverable in deliverables
        if deliverable.get("kind") == "frontend.api_module"
    ]
    if not api_deliverables:
        return []
    declared_target_ids = {
        _text(deliverable.get("target_id")) for deliverable in api_deliverables
    }
    expected_endpoints = [
        endpoint
        for check in checks
        if check.get("kind") == "frontend.api_contract"
        for endpoint in _dict_items(_dict_value(check.get("expected")).get("endpoints"))
    ]
    valid_target_ids = {
        target_id
        for endpoint in expected_endpoints
        for target_id in (
            _text(endpoint.get("endpoint_id")),
            _text(endpoint.get("api_contract_id")),
        )
        if target_id
    }
    errors = [
        f"Frontend API deliverable {deliverable['id']} in task {task_id} has target_id "
        f"{deliverable['target_id'] or '<empty>'} outside the current formal Endpoint/API contract scope."
        for deliverable in api_deliverables
        if _text(deliverable.get("target_id")) not in valid_target_ids
    ]
    # 反向校验已编译检查，防止未来再次把 Unit 的完整 Endpoint 集合扩散给单个任务。
    errors.extend(
        f"Frontend API task {task_id} claims Endpoint "
        f"{_text(endpoint.get('endpoint_id')) or '<empty>'} outside its deliverable targets."
        for endpoint in expected_endpoints
        if _text(endpoint.get("endpoint_id")) not in declared_target_ids
        and _text(endpoint.get("api_contract_id")) not in declared_target_ids
    )
    return errors


def _business_check(
    task: dict[str, Any],
    deliverable: dict[str, Any],
    kind: str,
    description: str,
    sources: list[dict[str, Any]],
    expected: dict[str, Any],
) -> dict[str, Any]:
    """创建带稳定 ID、来源哈希和有界目标路径的业务检查。"""

    target_paths = _dedupe_paths(deliverable.get("paths"))
    # 映射可能落在同一接口的 Service 或转换类。只读本任务已批准的兄弟交付物，不扩大写入范围。
    if (kind == "backend.application_service_contract" and expected.get("business_descriptions")
            or kind == "backend.upstream_contract" and any(
                api.get("field_mappings") for api in expected.get("external_apis", ())
            )):
        related = [
            path for item in _dict_items(task.get("deliverables"))
            if item.get("target_id") in deliverable["target_ids"]
            and item.get("kind") in {"backend.objects", "backend.application_service", "backend.upstream"}
            for path in _string_list(item.get("paths"))
            if path.endswith(("Assembler.java", "Converter.java", "Adapter.java", "Service.java", "ServiceImpl.java"))
        ]
        target_paths = _dedupe_paths([*target_paths, *related])
    payload = {
        "kind": kind,
        "deliverable_id": deliverable.get("id"),
        "sources": sources,
        "expected": expected,
        "target_paths": target_paths,
    }
    digest = _stable_hash(payload)[:16]
    return {
        "id": f"business:{task.get('id') or 'task'}:{kind}:{digest}",
        "deliverable_id": deliverable.get("id"),
        "kind": kind,
        "description": description,
        "sources": sources,
        "expected": expected,
        "target_paths": target_paths,
        "verification": {
            "mode": "deterministic",
            "verifier": BUSINESS_VERIFIER_NAMES[kind],
        },
        "required": True,
        "verification_stage": "build",
    }


def _formal_inputs(context: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    """从当前构建上下文和 ProjectPlan 读取完整正式输入而非摘要计数。"""

    project_plan = _dict_value(context.get("project_plan"))
    executable = _dict_value(context.get("executable_details"))
    source_refs = _dict_value(task.get("source_refs"))
    endpoint_ids = _string_list(source_refs.get("endpoint_ids"))
    if not endpoint_ids:
        endpoint_ids = _string_list(context.get("endpoint_ids"))
    source_target = _dict_value(source_refs.get("target"))
    api_contract_ids = set(_string_list(source_refs.get("api_contract_ids")))
    target_contract_id = _text(source_target.get("api_contract_id"))
    if target_contract_id:
        api_contract_ids.add(target_contract_id)
    contracts = _dict_items(project_plan.get("api_contracts")) or _dict_items(executable.get("api_contracts"))
    page_contract = _dict_value(context.get("page_implementation_contract"))
    if not page_contract:
        page_contracts = _dict_items(project_plan.get("page_implementation_contracts"))
        if not page_contracts:
            page_contracts = _dict_items(executable.get("page_implementation_contracts"))
        target_id = _text(_dict_value(context.get("target")).get("id"))
        page_contract = next(
            (item for item in page_contracts if _text(item.get("pageId")) == target_id),
            {},
        )
    endpoint_designs = _dict_items(source_refs.get("endpoint_designs"))
    if not endpoint_designs:
        endpoint_designs = _dict_items(context.get("endpoint_designs"))
    if not endpoint_designs:
        endpoint_designs = _dict_items(executable.get("endpoint_designs"))
    entity_details = _technical_plan_entity_details(project_plan, source_refs, endpoint_designs)
    return {
        "project_plan": project_plan,
        "contracts": contracts,
        "page_contract": page_contract,
        "endpoint_details": [],
        "endpoint_designs": endpoint_designs,
        "entity_details": entity_details,
        "endpoint_ids": endpoint_ids,
        "api_contract_ids": sorted(api_contract_ids),
        "retained_endpoint_owner_constraints": _dict_items(
            context.get("frontend_endpoint_owner_constraints")
        ),
        "source_refs": source_refs,
    }


def _endpoint_expectations(
    formal: dict[str, Any], *, include_all: bool = False
) -> list[dict[str, Any]]:
    """提取当前任务负责的 endpoint、参数和请求响应结构。"""

    endpoint_ids = set(_string_list(formal.get("endpoint_ids")))
    api_contract_ids = set(_string_list(formal.get("api_contract_ids")))
    result: list[dict[str, Any]] = []
    for contract in _dict_items(formal.get("contracts")):
        contract_id = _text(contract.get("id"))
        if api_contract_ids and contract_id not in api_contract_ids:
            continue
        schemas = _dict_value(contract.get("schemas"))
        for endpoint in _dict_items(contract.get("endpoints")):
            endpoint_id = _text(endpoint.get("id"))
            if not include_all and endpoint_ids and endpoint_id not in endpoint_ids:
                continue
            if not endpoint_id:
                continue
            result.append(
                {
                    "api_contract_id": contract_id,
                    "endpoint_id": endpoint_id,
                    "method": _text(endpoint.get("method"), "GET").upper(),
                    "path": _text(endpoint.get("path")),
                    "request_schema_ref": _text(endpoint.get("request_schema_ref")),
                    "response_schema_ref": _text(endpoint.get("response_schema_ref")),
                    "parameters": _project_parameters(endpoint.get("parameters")),
                    "request_schema": _schema_descriptor(schemas, endpoint.get("request_schema_ref")),
                    "response_schema": _schema_descriptor(schemas, endpoint.get("response_schema_ref")),
                }
            )
    return result[:_MAX_ITEMS]


def _frontend_api_allowed_existing_endpoint_expectations(
    formal: dict[str, Any], required: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """允许共享调用文件保留同一正式合同的其他接口，不依赖旧任务的复用归属。"""

    required_keys = {
        (_text(endpoint.get("api_contract_id")), _text(endpoint.get("endpoint_id")))
        for endpoint in required
    }
    contract_ids = {
        contract_id
        for contract_id, _ in required_keys
        if contract_id
    }
    return [
        endpoint
        for endpoint in _endpoint_expectations(formal, include_all=True)
        if _text(endpoint.get("api_contract_id")) in contract_ids and (
            _text(endpoint.get("api_contract_id")),
            _text(endpoint.get("endpoint_id")),
        ) not in required_keys
    ]


def _required_endpoint_ids(formal: dict[str, Any]) -> list[str]:
    """读取 PageImplementationContract 的 requiredEndpointIds。"""

    contract = _dict_value(formal.get("page_contract"))
    return _dedupe_strings(
        contract.get("requiredEndpointIds") or contract.get("required_endpoint_ids")
    )


def _operation_expectations(formal: dict[str, Any], *, frontend_static: bool = False) -> list[dict[str, Any]]:
    """从 Endpoint API 设计提取可转换为确定性断言的操作语义。"""

    result: list[dict[str, Any]] = []
    for design in _dict_items(formal.get("endpoint_designs")):
        endpoint = _dict_value(design.get("endpointContract"))
        if design.get("composition") is not None:
            # 编排可能混合多次读写和上游调用，不能因没有字段映射就推断成单次详情查询。
            result.append({
                "api_contract_id": design["apiContractId"], "endpoint_id": design["endpointId"],
                "operation_kind": "composition", "processing_logic": [design["implementationDescription"]],
                "requires_repository": bool(design["composition"]["tables"]),
                "requires_upstream": bool(design["composition"]["operations"]),
            })
            continue
        field_mappings = _dict_items(design.get("fieldMappings"))
        response_is_collection = any(
            _dict_value(mapping.get("endpointField")).get("side") == "response"
            and "[]" in _text(_dict_value(mapping.get("endpointField")).get("path"))
            for mapping in field_mappings
        )
        declared_operation = _text(design.get("databaseOperation"))
        source_fields = [
            source
            for mapping in field_mappings
            for source in mapping_sources(mapping)
        ]
        database_writes = _database_write_expectations(design)
        external_api_bindings = [
            {
                "field": _dict_value(item.get("externalField")),
                "right": item.get("right"),
            }
            for item in _dict_items(design.get("externalApiBindings"))
        ]
        source_types = {field.get("sourceType") for field in source_fields}
        source_types.add(_dict_value(design.get("sourceBinding")).get("sourceType"))
        runiu = runiu_snapshot(design) is not None
        upstream = not runiu and ("external_api" in source_types or bool(external_api_bindings))
        query = design.get("databaseQuery") if isinstance(design.get("databaseQuery"), dict) else None
        joins = design.get("databaseJoins") or []
        database = "database" in source_types or bool(declared_operation or database_writes or query or joins)
        # 仅数据库读操作区分列表和详情。上游、静态与孺牛的入口名由文件计划给出。
        if frontend_static and not declared_operation:
            operation_kind = "list" if response_is_collection else "read"
        elif database:
            operation_kind = {"insert": "create", "select": "list" if response_is_collection else "read"}.get(
                declared_operation, declared_operation
            )
        elif runiu:
            operation_kind = "runiu"
        elif upstream:
            operation_kind = "external_api"
        elif "static" in source_types:
            operation_kind = "static"
        else:
            operation_kind = "business"
        result.append(
            {
                "api_contract_id": _text(design.get("apiContractId")),
                "endpoint_id": _text(design.get("endpointId")),
                "operation_kind": operation_kind,
                "target_cardinality": "collection" if response_is_collection else "object",
                "selector": {
                    "source": "endpoint_api_design",
                    "query": query,
                    **({"joins": joins} if joins else {}),
                },
                "transaction_required": operation_kind in {"create", "update", "delete"}
                and bool(database_writes),
                "database_writes": database_writes,
                "external_api_bindings": external_api_bindings,
                "zero_match_behavior": "confirmed_processing_logic",
                "multiple_match_behavior": "confirmed_processing_logic",
                "success_status_code": endpoint.get("successStatusCode"),
                "side_effect": "write" if operation_kind in {"create", "update", "delete"} else "none",
                "processing_logic": _mapping_descriptions(design),
                "requires_repository": database,
                "requires_upstream": upstream,
            }
        )
    return result[:_MAX_ITEMS]


def _business_description_expectations(formal: dict[str, Any]) -> list[dict[str, Any]]:
    """提取 Request/Response 字段的业务处理内容。"""

    result: list[dict[str, Any]] = []
    for design in _dict_items(formal.get("endpoint_designs")):
        for mapping in _dict_items(design.get("fieldMappings")):
            description = mapping_business_description(mapping)
            if not description:
                continue
            endpoint = _dict_value(mapping.get("endpointField"))
            result.append(
                {
                    "api_contract_id": _text(design.get("apiContractId")),
                    "endpoint_id": _text(design.get("endpointId")),
                    "path": _text(endpoint.get("path")),
                    "location": _text(endpoint.get("location")),
                    "side": _text(endpoint.get("side")),
                    "description": description,
                    "processing_type": mapping.get("processingType"),
                    "source_fields": mapping_sources(mapping),
                }
            )
    return result[:_MAX_ITEMS]


def _technical_plan_entity_details(
    project_plan: dict[str, Any],
    source_refs: dict[str, Any],
    designs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """从 TechnicalPlan Contract 投射业务 Entity 语义，不构造局部来源绑定。"""

    entity_ids = _string_list(source_refs.get("entity_ids"))
    if not entity_ids:
        contract_ids = {
            _text(design.get("apiContractId"))
            for design in designs
            if _text(design.get("apiContractId"))
        }
        entity_ids = [
            entity_id
            for contract in _dict_items(project_plan.get("api_contracts"))
            if not contract_ids or _text(contract.get("id")) in contract_ids
            for entity_id in _string_list(contract.get("entity_ids"))
        ]
    entities_by_id = {
        _text(entity.get("id")): entity
        for entity in _dict_items(project_plan.get("entities"))
        if _text(entity.get("id"))
    }
    result: list[dict[str, Any]] = []
    for entity_id in dict.fromkeys(entity_ids):
        entity = entities_by_id.get(entity_id)
        if not entity:
            continue
        result.append(
            {
                "entity_id": entity_id,
                "entity_name": _text(entity.get("name"), entity_id),
                "fields": [
                    {
                        "name": _text(field.get("name") or field.get("path")),
                        "type": _text(field.get("type"), "unknown"),
                        "required": bool(field.get("required")),
                        "source_types": [],
                    }
                    for field in _dict_items(entity.get("fields"))
                    if _text(field.get("name") or field.get("path"))
                ],
                "data_source_type": "",
                "database_design": {"matched_table": "", "bindings": []},
                "external_api_design": {},
                "endpoint_api_design": {},
            }
        )
    return result[:_MAX_ITEMS]


def _mapping_descriptions(design: dict[str, Any]) -> list[str]:
    """提取字段映射中的多行业务处理内容。"""

    return _dedupe_strings(
        [
            mapping_business_description(mapping)
            for mapping in _dict_items(design.get("fieldMappings"))
            if mapping_business_description(mapping)
        ]
    )


def _database_write_expectations(design: dict[str, Any]) -> list[dict[str, Any]]:
    """把确认的数据库目标列和值来源投影给下游验收与生成任务。"""

    result: list[dict[str, Any]] = []
    for write in _dict_items(design.get("databaseWrites")):
        right = _dict_value(write.get("right"))
        endpoint_field = _dict_value(right.get("endpointField"))
        result.append(
            {
                "source_id": _text(write.get("sourceId")),
                "schema": _text(write.get("schema")),
                "table": _text(write.get("table")),
                "column": _text(write.get("column")),
                "type": _text(write.get("type"), "unknown"),
                "value_source": _text(right.get("kind")),
                "value_rule": right,
                "endpoint_parameter": (
                    {
                        "side": _text(endpoint_field.get("side")),
                        "location": _text(endpoint_field.get("location")),
                        "path": _text(endpoint_field.get("path")),
                        "type": _text(endpoint_field.get("type"), "unknown"),
                    }
                    if right.get("kind") == "endpoint"
                    else None
                ),
                "fixed_value": right.get("value") if right.get("kind") == "fixed" else None,
            }
        )
    return result[:_MAX_ITEMS]


def _external_operations_from_field_mappings(
    design: dict[str, Any],
    mappings: list[dict[str, Any]],
    contract_id: str,
    endpoint_id: str,
    *,
    entity_payload: bool,
) -> list[dict[str, Any]]:
    """按自包含字段映射汇总外部 Operation 验收事实。"""

    snapshots = {
        (
            _text(item.get("sourceId")),
            _text(_dict_value(item.get("details")).get("directoryId")),
            _text(
                _dict_value(item.get("details")).get("operationId")
                or _dict_value(_dict_value(item.get("details")).get("operation")).get("operationId")
                or _dict_value(_dict_value(item.get("details")).get("operation")).get("id")
            ),
        ): item
        for item in _dict_items(design.get("sourceSnapshots"))
        if item.get("sourceType") == "external_api"
    }
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for ref in _dict_items(_dict_value(design.get("composition")).get("operations")):
        groups.setdefault((ref["sourceId"], ref["directoryId"], ref["operationId"]), [])
    # 无入参且返回值由业务生成时，显式绑定仍代表需要验收的上游操作。
    binding = _dict_value(design.get("sourceBinding"))
    if binding.get("sourceType") == "external_api":
        key = (_text(binding.get("sourceId")), _text(binding.get("directoryId")), _text(binding.get("operationId")))
        if all(key):
            groups.setdefault(key, [])
    for mapping in mappings:
        for source_field in mapping_sources(mapping):
            if source_field.get("sourceType") != "external_api":
                continue
            key = (_text(source_field.get("sourceId")), _text(source_field.get("directoryId")), _text(source_field.get("operationId")))
            groups.setdefault(key, []).append({**mapping, "selected_source": source_field})
    binding_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in _dict_items(design.get("externalApiBindings")):
        source_field = _dict_value(item.get("externalField"))
        key = (_text(source_field.get("sourceId")), _text(source_field.get("directoryId")), _text(source_field.get("operationId")))
        if all(key):
            binding_groups.setdefault(key, []).append({"selected_source": source_field, "right": item.get("right")})
    for key, items in binding_groups.items():
        groups.setdefault(key, [])
    result: list[dict[str, Any]] = []
    for (source_id, directory_id, operation_id), grouped_mappings in groups.items():
        snapshot = _dict_value(snapshots.get((source_id, directory_id, operation_id)))
        binding_items = binding_groups.get((source_id, directory_id, operation_id), [])
        details = _dict_value(snapshot.get("details"))
        operation = _dict_value(details.get("operation"))
        connection = _dict_value(details.get("connection"))
        effective_headers = {
            _text(header.get("name")).casefold(): dict(header)
            for header in _dict_items(connection.get("headers"))
            if _text(header.get("name"))
        }
        for header in _dict_items(operation.get("headers")):
            name = _text(header.get("name"))
            if name:
                effective_headers[name.casefold()] = dict(header)
        result.append(
            {
                "operation_id": operation_id,
                "name": operation.get("name") or operation_id,
                "endpoint_refs": [{"api_contract_id": contract_id, "endpoint_id": endpoint_id}],
                "api_info": {
                    "method": operation.get("method"),
                    "path": operation.get("path"),
                    "parameters": [
                        *_dict_items(operation.get("pathParameters")),
                        *_dict_items(operation.get("queryParameters")),
                    ],
                    "headers": list(effective_headers.values()),
                    "request_body": operation.get("requestStructure"),
                    "response_body": operation.get("responseStructure"),
                },
                "effective_connection": {
                    "base_url": connection.get("baseUrl"),
                    "base_url_config_key": connection.get("baseUrlConfigKey"),
                    "timeout_ms": connection.get("timeoutMs"),
                    "headers": list(effective_headers.values()),
                },
                "response_handling": {"entity_payload": entity_payload, "payload_path": ""},
                "field_mappings": [
                    {
                        **({
                            "entity_field": _text(_dict_value(mapping.get("entityField")).get("path"))
                        } if entity_payload else {
                            "endpoint_field": _text(_dict_value(mapping.get("endpointField")).get("path"))
                        }),
                        "source_field": _text(_dict_value(mapping.get("selected_source")).get("path")),
                        "rule": _text(mapping.get("businessDescription")),
                    }
                    for mapping in grouped_mappings
                ],
                "request_value_bindings": [
                    {
                        "section": _text(_dict_value(item.get("selected_source")).get("section")),
                        "field": _text(_dict_value(item.get("selected_source")).get("path")),
                        "type": _text(_dict_value(item.get("selected_source")).get("type"), "unknown"),
                        "right": item.get("right"),
                    }
                    for item in binding_items
                ],
                "business_descriptions": [mapping_business_description(mapping) for mapping in grouped_mappings if mapping_business_description(mapping)],
                "source_dependencies": [mapping["selected_source"] for mapping in grouped_mappings] + [item["selected_source"] for item in binding_items],
            }
        )
    return result


def _selected_entities(formal: dict[str, Any]) -> list[dict[str, Any]]:
    """返回从当前 Endpoint API 设计投射出的局部实体验收视图。"""

    return _dict_items(formal.get("entity_details"))[:_MAX_ITEMS]


def _primary_entity(formal: dict[str, Any]) -> dict[str, Any]:
    """返回静态数据交付物对应的第一个实体设计。"""

    entities = _selected_entities(formal)
    return entities[0] if entities else {}


def _external_designs(formal: dict[str, Any]) -> list[dict[str, Any]]:
    """筛选包含外部 API 来源的 Endpoint 局部实体或直连映射视图。"""

    result = [
        entity
        for entity in _selected_entities(formal)
        if _dict_value(entity.get("external_api_design"))
    ]
    for design in _dict_items(formal.get("endpoint_designs")):
        direct_mappings = [
            mapping
            for mapping in _dict_items(design.get("fieldMappings"))
            if mapping.get("mappingType") == "source_mapping"
            and any(source.get("sourceType") == "external_api" for source in mapping_sources(mapping))
        ]
        value_bindings = _dict_items(design.get("externalApiBindings"))
        binding = _dict_value(design.get("sourceBinding"))
        operations = _dict_value(design.get("composition")).get("operations")
        if not operations and not direct_mappings and not value_bindings and binding.get("sourceType") != "external_api":
            continue
        contract_id = _text(design.get("apiContractId"))
        endpoint_id = _text(design.get("endpointId"))
        result.append(
            {
                "entity_id": f"endpoint:{contract_id}:{endpoint_id}",
                "entity_name": f"Endpoint {endpoint_id}",
                "external_api_design": {
                    "operations": _external_operations_from_field_mappings(
                        design,
                        direct_mappings,
                        contract_id,
                        endpoint_id,
                        entity_payload=False,
                    )
                },
                "endpoint_api_design": design,
            }
        )
    return result
def _entity_expectation(entity: dict[str, Any]) -> dict[str, Any]:
    """投射实体字段、类型、必填性和数据库绑定。"""

    database = _dict_value(entity.get("database_design"))
    return {
        "entity_id": _text(entity.get("entity_id")),
        "entity_name": _text(entity.get("entity_name") or entity.get("entity_id")),
        "data_source_type": _text(entity.get("data_source_type") or entity.get("data_source_id")),
        "database_table": _text(
            database.get("matched_table")
            or next(
                (
                    binding.get("table")
                    for binding in _dict_items(database.get("bindings"))
                    if _text(binding.get("table"))
                ),
                "",
            )
        ),
        "fields": [
            {
                "name": _text(field.get("name")),
                "type": _text(field.get("type"), "text"),
                "required": bool(field.get("required")),
                "enum_values": _dedupe_strings(field.get("enum_values")),
                "source_types": _dedupe_strings(field.get("source_types")),
            }
            for field in _dict_items(entity.get("fields"))[:_MAX_ITEMS]
            if _text(field.get("name"))
        ],
        "database_bindings": [
            {
                "entity_field": _text(binding.get("entity_field")),
                "table": _text(binding.get("table")),
                "table_column": _text(binding.get("table_column")),
                "rule": _text(binding.get("rule")),
            }
            for binding in _dict_items(database.get("bindings"))[:_MAX_ITEMS]
        ],
    }


def _external_api_expectations(
    entity: dict[str, Any],
    endpoints: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按当前 Endpoint 范围投射上游操作、有效连接和完整字段映射。"""

    design = _dict_value(entity.get("external_api_design"))
    connection = _dict_value(design.get("connection"))
    endpoint_refs = {
        (_text(endpoint.get("api_contract_id")), _text(endpoint.get("endpoint_id")))
        for endpoint in endpoints
    }
    expectations: list[dict[str, Any]] = []
    for operation in _dict_items(design.get("operations"))[:_MAX_ITEMS]:
        api_info = _dict_value(operation.get("api_info"))
        override = _dict_value(operation.get("connection_override"))
        effective = _dict_value(operation.get("effective_connection"))
        operation_refs = _dict_items(operation.get("endpoint_refs"))[:_MAX_ITEMS]
        operation_ref_keys = {
            (_text(ref.get("api_contract_id")), _text(ref.get("endpoint_id")))
            for ref in operation_refs
        }
        if endpoint_refs and not (operation_ref_keys & endpoint_refs):
            continue
        effective_headers = {
            _text(header.get("name")).casefold(): dict(header)
            for header in [
                *_dict_items(connection.get("headers")),
                *_dict_items(effective.get("headers")),
            ]
            if _text(header.get("name"))
        }
        for header in _dict_items(api_info.get("headers")):
            name = _text(header.get("name"))
            if name:
                effective_headers[name.casefold()] = dict(header)
        expectations.append(
            {
                "entity_id": _text(entity.get("entity_id")),
                "operation_id": _text(operation.get("operation_id")),
                "name": _text(operation.get("name")),
                "endpoint_refs": operation_refs,
                "api_info": {
                    "base_url": _text(effective.get("base_url") or override.get("base_url") or connection.get("base_url")),
                    "base_url_config_key": _text(effective.get("base_url_config_key") or override.get("base_url_config_key") or connection.get("base_url_config_key")),
                    "method": _text(api_info.get("method"), "GET").upper(),
                    "path": _text(api_info.get("path")),
                    "timeout_ms": effective.get("timeout_ms") or override.get("timeout_ms") or connection.get("timeout_ms"),
                    "parameters": _dict_items(api_info.get("parameters"))[:_MAX_ITEMS],
                    "headers": list(effective_headers.values())[:_MAX_ITEMS],
                    "request_body": api_info.get("request_body"),
                    "response_body": api_info.get("response_body"),
                },
                "response_handling": _dict_value(operation.get("response_handling")),
                "field_mappings": [
                    {
                        "entity_field": _text(mapping.get("entity_field")),
                        "endpoint_field": _text(mapping.get("endpoint_field")),
                        "source_field": _text(mapping.get("source_field")),
                        "rule": _text(mapping.get("rule")),
                    }
                    for mapping in _dict_items(operation.get("field_mappings"))[:_MAX_ITEMS]
                ],
            }
        )
    return expectations


def _entity_sources(formal: dict[str, Any], entity: dict[str, Any]) -> list[dict[str, Any]]:
    """为 TechnicalPlan Entity 语义生成可追溯来源引用。"""

    endpoint_design = _dict_value(entity.get("endpoint_api_design"))
    endpoint_id = _text(endpoint_design.get("endpointId"))
    if endpoint_id:
        return [_source("api_design", endpoint_id, f"/endpoint_designs/{endpoint_id}", endpoint_design)]
    return _api_sources(formal, _endpoint_expectations(formal))


def _api_sources(formal: dict[str, Any], endpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """为 API Contract endpoint 切片生成来源引用。"""

    sources: list[dict[str, Any]] = []
    for endpoint in endpoints:
        contract_id = _text(endpoint.get("api_contract_id"))
        endpoint_id = _text(endpoint.get("endpoint_id"))
        payload = {
            "contract_id": contract_id,
            "endpoint": endpoint,
            "schemas": _contract_schemas_for_endpoint(formal, contract_id),
        }
        sources.append(
            _source(
                "api_contract",
                endpoint_id,
                f"/api_contracts/{contract_id}/endpoints/{endpoint_id}",
                payload,
            )
        )
    return sources


def _contract_schemas_for_endpoint(formal: dict[str, Any], contract_id: str) -> dict[str, Any]:
    """返回 API Contract 当前契约的完整 schema 切片，保证来源哈希反映结构变化。"""

    for contract in _dict_items(formal.get("contracts")):
        if _text(contract.get("id")) == contract_id:
            return deepcopy(_dict_value(contract.get("schemas")))
    return {}


def _page_sources(formal: dict[str, Any], endpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """为页面契约和其接口依赖生成来源引用。"""

    page = _dict_value(formal.get("page_contract"))
    page_id = _text(page.get("pageId"))
    sources = [_source("page_implementation_contract", page_id, f"/page_implementation_contracts/{page_id}", page)] if page else []
    return sources + _api_sources(formal, endpoints)


def _endpoint_detail_sources(formal: dict[str, Any]) -> list[dict[str, Any]]:
    """为当前 Endpoint API 设计生成正式来源引用。"""

    return [
        _source(
            "api_design",
            _text(design.get("endpointId")),
            f"/endpoint_designs/{_text(design.get('endpointId'))}",
            design,
        )
        for design in _dict_items(formal.get("endpoint_designs"))
        if _text(design.get("endpointId"))
    ]


def _source(
    artifact: str,
    target_id: str,
    pointer: str,
    payload: Any,
    *,
    preferred_hash: str = "",
) -> dict[str, Any]:
    """创建不含源码正文的可追溯正式来源引用。"""

    if artifact == "api_design":
        from app.services.api_design_fingerprint import api_design_content
        payload = api_design_content(payload)
    elif artifact == "page_implementation_contract":
        # 设计稿只供执行参考，不让引用差异改变任务的业务验收来源。
        payload = without_ui_references(payload)
    return {
        "artifact": artifact,
        "target_id": target_id,
        "pointer": pointer,
        "sha256": preferred_hash or _stable_hash(payload),
    }


def _expected_field_errors(check_id: str, kind: str, value: Any) -> list[str]:
    """校验每种检查的结构化 expected 至少包含可执行输入。"""

    expected = _dict_value(value)
    required_fields = {
        "frontend.api_contract": ("endpoints",),
        "frontend.page_endpoint_usage": ("required_endpoint_ids",),
        "frontend.static_data_contract": ("entity", "endpoints", "operations"),
        "backend.foundation_contract": ("source_types", "tables", "config_keys"),
        "backend.objects_contract": ("entities", "endpoints"),
        "backend.repository_contract": ("entities", "operations"),
        "backend.application_service_contract": ("operations",),
        "backend.endpoint_contract": ("endpoints",),
        "backend.upstream_contract": ("external_apis",),
    }.get(kind, ())
    return [
        f"Business check {check_id or '<unknown>'} expected is missing {field}."
        for field in required_fields
        if field not in expected
    ]


def _page_deliverable_errors(
    task: dict[str, Any], deliverables: list[dict[str, Any]], context: dict[str, Any]
) -> list[str]:
    """校验页面 Unit 唯一交付物完整声明平台给定的页面入口。"""

    unit_id = _text(task.get("unit_id"))
    if not unit_id.startswith("page:"):
        return []
    page_id = unit_id.split(":", 1)[1]
    page_deliverables = [item for item in deliverables if item.get("kind") == "frontend.page"]
    if not page_deliverables:
        return []
    if len(page_deliverables) != 1:
        return [f"Page Unit {unit_id} must declare exactly one frontend.page deliverable."]
    try:
        expected_paths, strict_path = _page_entry_paths(page_id, context)
    except ValueError:
        return [f"Page Unit {unit_id} has an invalid pageId: {page_id}."]
    deliverable = page_deliverables[0]
    declared_paths = {normalize_repo_path(path) for path in deliverable.get("paths", [])}
    expected_path = expected_paths[0]
    if not any(path in declared_paths for path in expected_paths):
        return [f"Page deliverable {deliverable['id']} must include the {page_id} page entry."]
    if not strict_path:
        return []
    change_paths = {
        normalize_repo_path(item.get("path"))
        for item in _dict_items(task.get("change_scope"))
    }
    allowed_paths = {normalize_repo_path(path) for path in _string_list(task.get("allowed_paths"))}
    errors: list[str] = []
    if expected_path not in change_paths:
        errors.append(f"Page task {task.get('id')} must include {expected_path} in change_scope.")
    if expected_path not in allowed_paths:
        errors.append(f"Page task {task.get('id')} must include {expected_path} in allowed_paths.")
    return errors


def _page_entry_paths(page_id: str, context: dict[str, Any]) -> tuple[list[str], bool]:
    """按正式 pageId 计算唯一 canonical 页面入口，不读取上下文中的派生 PageKey。"""

    del context
    return [canonical_page_entry_path(page_id)], True


def _endpoint_deliverable_errors(task: dict[str, Any], deliverable: dict[str, Any]) -> list[str]:
    """校验 Controller 交付物属于当前 endpoint Unit。"""

    if not _text(deliverable.get("target_id")):
        return [f"Endpoint controller deliverable {deliverable['id']} must declare target_id."]
    source_refs = _dict_value(task.get("source_refs"))
    endpoint_ids = set(_string_list(source_refs.get("endpoint_ids")))
    target_id = _text(deliverable.get("target_id"))
    unit_endpoint_id = _text(task.get("unit_id")).rsplit(":", 1)[-1]
    allowed_endpoint_ids = endpoint_ids or ({unit_endpoint_id} if unit_endpoint_id else set())
    return [] if target_id in allowed_endpoint_ids else [
        f"Endpoint controller deliverable {deliverable['id']} targets an endpoint outside the Unit."
    ]


def _requires_business_deliverable(task: dict[str, Any]) -> bool:
    """判断任务是否属于需要业务交付物的可执行代码任务。"""

    if _text(task.get("kind")) == "repair":
        return False
    owner = _text(task.get("owner"))
    unit_id = _text(task.get("unit_id"))
    if owner not in {"frontend", "backend"}:
        return False
    return unit_id not in {"frontend:shell", "frontend:api-client", "frontend:auth-guard", "backend:bootstrap"}


def _task_allowed_paths(task: dict[str, Any]) -> list[str]:
    """汇总任务声明的所有授权路径并归一化分隔符。"""

    paths = _dedupe_paths(task.get("allowed_paths"))
    paths.extend(_dedupe_paths(task.get("target_files")))
    paths.extend(
        normalize_repo_path(item.get("path"))
        for item in _dict_items(task.get("change_scope"))
        if normalize_repo_path(item.get("path"))
    )
    return _dedupe_strings(paths)


def _path_matches_any(path: str, patterns: list[str]) -> bool:
    """以跨平台大小写不敏感方式匹配精确、目录和通配授权路径。"""

    candidate = normalize_repo_path(path).casefold()
    for raw_pattern in patterns:
        pattern = normalize_repo_path(raw_pattern).casefold()
        if not pattern:
            continue
        if pattern.endswith("/**") and candidate.startswith(pattern[:-3].rstrip("/") + "/"):
            return True
        if candidate == pattern or candidate.startswith(pattern.rstrip("/") + "/"):
            return True
        regex = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        if re.fullmatch(regex, candidate):
            return True
    return False


def _is_absolute_repo_path(value: Any) -> bool:
    """识别 POSIX、UNC 和 Windows drive 绝对路径。"""

    text = str(value or "").strip().replace("\\", "/")
    return text.startswith("/") or bool(re.match(r"^[A-Za-z]:/", text)) or text.startswith("//")


def _schema_descriptor(schemas: dict[str, Any], schema_ref: Any) -> dict[str, Any] | None:
    """把 JSON Schema 投射为有界结构描述，保留嵌套、数组、枚举和必填性。"""

    name = _text(schema_ref).rsplit("/", 1)[-1]
    if not name:
        return None
    visited: set[str] = set()

    def visit(value: Any, depth: int) -> dict[str, Any] | None:
        """递归读取 schema 节点并限制引用深度。"""

        if depth > _MAX_SCHEMA_DEPTH or not isinstance(value, dict):
            return None
        ref = _text(value.get("$ref")).rsplit("/", 1)[-1]
        if ref:
            if ref in visited:
                return {"$ref": ref}
            visited.add(ref)
            resolved = visit(schemas.get(ref), depth + 1)
            if resolved is None:
                return {"$ref": ref}
            return {"$ref": ref, **resolved}
        result: dict[str, Any] = {}
        if value.get("type"):
            result["type"] = value.get("type")
        if isinstance(value.get("enum"), list):
            result["enum"] = deepcopy(value["enum"][:_MAX_ITEMS])
        if isinstance(value.get("required"), list):
            result["required"] = _dedupe_strings(value.get("required"))
        properties = value.get("properties")
        if isinstance(properties, dict):
            required_names = {
                str(item)
                for item in value.get("required", [])
                if str(item).strip()
            }
            result["properties"] = {
                str(key): {
                    **(visit(child, depth + 1) or {}),
                    "required": str(key) in required_names,
                }
                for key, child in list(properties.items())[:_MAX_ITEMS]
                if str(key).strip()
            }
        if value.get("items") is not None:
            result["items"] = visit(value.get("items"), depth + 1) or {}
        return result

    return visit(resolve_body_schema(schemas, name), 0)


def _project_parameters(value: Any) -> list[dict[str, Any]]:
    """投射 endpoint 参数位置、必填性和结构引用。"""

    return [
        {
            "name": _text(item.get("name")),
            "in": _text(item.get("in"), "query"),
            "required": bool(item.get("required")),
            "schema": deepcopy(item.get("schema")) if isinstance(item.get("schema"), dict) else {},
        }
        for item in _dict_items(value)[:_MAX_ITEMS]
        if _text(item.get("name"))
    ]


def _unique_objects(items: list[dict[str, Any]], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    """按复合标识去重对象，保留正式输入顺序。"""

    result: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for item in items:
        key = tuple(_text(item.get(name)) for name in keys)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _stable_hash(value: Any) -> str:
    """用排序 JSON 生成跨平台稳定 SHA-256。"""

    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _dedupe_paths(value: Any) -> list[str]:
    """归一化并去重路径，保留首次出现顺序。"""

    if not isinstance(value, list):
        return []
    normalized = [normalize_repo_path(item) for item in value]
    return _dedupe_strings([item for item in normalized if item])


def _dedupe_strings(value: Any) -> list[str]:
    """把不可信列表归一为非空唯一字符串。"""

    result: list[str] = []
    for item in value if isinstance(value, (list, tuple, set)) else []:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _string_list(value: Any) -> list[str]:
    """读取字符串数组并去除空白项。"""

    return _dedupe_strings(value)


def _dict_items(value: Any) -> list[dict[str, Any]]:
    """读取列表中的字典项。"""

    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _dict_value(value: Any) -> dict[str, Any]:
    """读取字典输入并避免不可信对象向下传播。"""

    return dict(value) if isinstance(value, dict) else {}


def _text(value: Any, default: str = "") -> str:
    """规整单个文本值并提供安全默认值。"""

    text = str(value or "").strip()
    return text or default

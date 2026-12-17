from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from typing import Any

from app.services.runiu_endpoint import is_runiu_snapshot
from app.services.authorization_capability_dependency import (
    AUTH_GUARD_UNIT_ID,
    AuthCapabilityDependencyResolution,
    current_auth_resource_capability,
    resolve_auth_capability_dependency,
)
from app.services.authorization_overlay import unit_authorization_slice
from app.services.backend_module_scope import design_endpoint_keys, module_task_dependencies
from app.services.planning_issues import ValidationIssue
from app.services.page_task_freshness import page_task_input_digest
from app.services.unit_task_manifest import BACKEND_MODULE_PREFIX
from app.services.backend_authorization_resources import BACKEND_AUTH_TASK, BACKEND_AUTH_UNIT


class BuildUnitCompilationError(ValueError):
    """携带 Unit dependency 编译产生的结构化 Global 问题。"""

    def __init__(self, issues: list[ValidationIssue] | tuple[ValidationIssue, ...]) -> None:
        """冻结完整问题集合，禁止调用方从错误文本反推问题类型。"""

        self.issues = tuple(ValidationIssue.model_validate(issue) for issue in issues)
        super().__init__("；".join(issue.message for issue in self.issues))


def apply_unit_compilation(
    build_task_plan: dict[str, Any],
    tasks: list[dict[str, Any]],
    build_context: dict[str, Any],
    *,
    preserve_compiled_task_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """补齐本轮任务 Unit 来源，并为全量任务重建 Unit 依赖边。"""

    units = build_task_plan.get("build_units")
    units = units if isinstance(units, dict) else {}
    preserved_ids = preserve_compiled_task_ids or set()
    with_sources = [
        deepcopy(task)
        if str(task.get("id") or "") in preserved_ids
        else _with_task_unit_metadata(task, units, build_context)
        for task in tasks
    ]
    return _apply_unit_task_dependencies(
        with_sources, units, build_task_plan.get("unit_graph"), build_context
    )


def annotate_unit_inputs(
    build_units_value: Any,
    build_context: dict[str, Any],
    task_registry_value: Any,
) -> dict[str, dict[str, Any]]:
    """为本次范围内的 Unit 记录来源引用、输入指纹和准备状态。"""

    build_units = deepcopy(
        build_units_value if isinstance(build_units_value, dict) else {}
    )
    task_registry = task_registry_value if isinstance(task_registry_value, dict) else {}
    required_unit_ids = set(_string_list(build_context.get("required_unit_ids")))
    for unit_id, unit in build_units.items():
        if not isinstance(unit, dict):
            continue
        task_ids = _string_list(unit.get("task_ids"))
        if unit_id in required_unit_ids:
            source_refs = _unit_source_refs(unit_id, unit, build_context)
            authorization = unit_authorization_slice(unit_id, build_context)
            if authorization is not None:
                source_refs["authorization"] = authorization
            else:
                source_refs.pop("authorization", None)
            unit["source_refs"] = source_refs
            unit["input_fingerprint"] = _stable_fingerprint(
                _unit_fingerprint_payload(unit_id, source_refs, build_context)
            )
            unit["status"] = "prepared" if task_ids else "not_prepared"
        unit["task_ids"] = [
            task_id
            for task_id in task_ids
            if isinstance(task_registry.get(task_id), dict)
        ]
    return build_units


def _with_task_unit_metadata(
    task: dict[str, Any],
    units: dict[str, Any],
    build_context: dict[str, Any],
) -> dict[str, Any]:
    """为单个任务补齐稳定 Unit、source_refs 和 capability 字段。"""

    unit_id = _text(task.get("unit_id"), "application:root")
    unit = units.get(unit_id) if isinstance(units.get(unit_id), dict) else {}
    canonical_source_refs = _unit_source_refs(unit_id, unit, build_context)
    provided_source_refs = _dict_value(task.get("source_refs"))
    provided_source_refs.pop("entity_ids", None)
    provided_source_refs.pop("entity_designs", None)
    provided_source_refs.pop("endpoint_designs", None)
    provided_source_refs.pop("business_descriptions", None)
    source_refs = {
        **canonical_source_refs,
        **provided_source_refs,
    }
    # 覆盖声明绑定正式页面内容，不能用 Unit 已刷新的元数据替旧任务背书。
    if unit_id.startswith("page:"):
        source_refs["page_input_sha256"] = page_task_input_digest(
            unit_id, _dict_value(build_context.get("project_plan"))
        )
    # 权限 Overlay 是平台拥有的只读事实，模型候选不得提交或覆盖同名来源字段。
    authorization = unit_authorization_slice(unit_id, build_context)
    if authorization is not None:
        source_refs["authorization"] = authorization
    else:
        source_refs.pop("authorization", None)
    # Endpoint 设计是平台确认的确定性来源，模型候选不得覆盖或扩展其字段映射记录。
    if unit_id == "backend:bootstrap":
        source_types = {item["target_id"] for item in _dict_items(task.get("deliverables"))
                        if item.get("kind") == "backend.bootstrap"}
        source_refs["endpoint_designs"] = _endpoint_design_items(
            canonical_source_refs.get("endpoint_designs")
        )
        source_refs["endpoint_designs"] = [
            {**design, "sourceSnapshots": snapshots}
            for design in source_refs["endpoint_designs"]
            if (snapshots := [item for item in _dict_items(design.get("sourceSnapshots"))
                              if item.get("sourceType") in source_types and not is_runiu_snapshot(item)])
        ]
    if unit_id.startswith(BACKEND_MODULE_PREFIX):
        # 用交付职责裁剪模块上下文，业务任务不会收到其他接口的设计或权限。
        endpoint_ids = sorted({item.get("target_id") for item in _dict_items(task.get("deliverables"))
                               if item.get("target_id")})
        kinds = {item.get("kind") for item in _dict_items(task.get("deliverables"))}
        stage = ("foundation" if kinds == {"backend.foundation"} else
                 "controller" if kinds == {"backend.endpoint_controller"} else "business")
        source_refs["backend_stage"] = stage
        source_refs["endpoint_ids"] = endpoint_ids
        source_refs["target"] = canonical_source_refs["target"]
        source_refs["endpoint_designs"] = [item for item in canonical_source_refs.get("endpoint_designs", [])
                                           if item.get("endpointId") in endpoint_ids]
        source_refs["source_types"] = sorted({item["sourceType"] for design in source_refs["endpoint_designs"]
                                              for item in _dict_items(design.get("sourceSnapshots"))
                                              if item.get("sourceType") and not is_runiu_snapshot(item)})
        source_refs["business_descriptions"] = [item for item in canonical_source_refs.get("business_descriptions", [])
                                                if item.get("endpoint_id") in endpoint_ids]
        if authorization is not None and stage == "controller":
            endpoints = [item for item in authorization.get("endpoints", []) if item.get("endpointId") in endpoint_ids]
            keys = {key for item in endpoints for key in item.get("operationResourceKeys", [])}
            source_refs["authorization"] = {"endpoints": endpoints, "authConstants": [
                item for item in authorization.get("authConstants", []) if item.get("resourceKey") in keys]}
        else:
            source_refs.pop("authorization", None)
    task_with_refs = {
        **task,
        "unit_id": unit_id,
        "source_refs": source_refs,
        "requires_capabilities": _dedupe_strings(
            _string_list(task.get("requires_capabilities"))
        ),
        "provides_capabilities": _dedupe_strings(
            _string_list(task.get("provides_capabilities")) or [unit_id]
        ),
    }
    return task_with_refs


def _apply_unit_task_dependencies(
    tasks: list[dict[str, Any]],
    units: dict[str, Any],
    unit_graph: Any,
    build_context: dict[str, Any],
) -> list[dict[str, Any]]:
    """仅保留同 Unit 显式依赖，并以 Unit Graph 编译唯一的跨 Unit 依赖。"""

    tasks_by_unit: dict[str, list[str]] = {}
    task_ids = {str(task.get("id") or "") for task in tasks if task.get("id")}
    task_units = {
        str(task.get("id")): str(task.get("unit_id") or "application:root")
        for task in tasks
        if task.get("id")
    }
    # 当前完整权限清单已成功应用时，固定平台任务即使不进入本轮 DAG，归属仍然明确。
    # 让原跨 Unit 重编译移除其旧执行边；不补任务、不放行其他来源不明的缺失依赖。
    if (build_context.get("backend_auth_resources") or {}).get("applied") is True:
        task_units.setdefault(BACKEND_AUTH_TASK, BACKEND_AUTH_UNIT)
    bootstrap_types = {
        task["id"]: {item.get("target_id") for item in _dict_items(task.get("deliverables"))
                     if item.get("kind") == "backend.bootstrap"}
        for task in tasks if task.get("unit_id") == "backend:bootstrap" and task.get("id")
    }
    for task in tasks:
        tasks_by_unit.setdefault(
            str(task.get("unit_id") or "application:root"), []
        ).append(str(task.get("id")))
    dependency_units = _unit_dependency_map(unit_graph)
    from app.services.task_generation_policy import completed_backend_keys, completed_backend_units

    completed_units = completed_backend_units(build_context)
    module_dependencies = module_task_dependencies(
        tasks, _dict_value(build_context.get("_backend_foundation_providers")),
        design_endpoint_keys(build_context.get("endpoint_designs", ())) - completed_backend_keys(build_context),
    )
    auth_resolution = _auth_dependency_resolution(
        tasks,
        dependency_units,
        build_context,
    )
    if auth_resolution is not None and auth_resolution.issues:
        raise BuildUnitCompilationError(auth_resolution.issues)
    auth_consumer_units = {
        unit_id
        for unit_id, dependencies in dependency_units.items()
        if AUTH_GUARD_UNIT_ID in dependencies and unit_id.startswith("page:")
    }
    result: list[dict[str, Any]] = []
    for task in tasks:
        unit_id = str(task.get("unit_id") or "application:root")
        # 前端页面 Unit 只继承同 frontend 域的依赖（如 frontend:api-client），
        # 不继承 backend:module:* / database:* 的任务依赖，使前端页面可与后端
        # 接口并行生成：前端通过 api-client（已封装 service.get + 契约 schema）
        # 调接口，无需等后端实现。前后端契约一致性由 app:integration 集成测试兜底。
        page_frontend_only = unit_id.startswith("page:")
        # shell 边仅表达模板架构前置；即使登记过历史任务，也不能变为执行依赖。
        inherited_dependencies: list[str] = []
        for dependency_unit_id in dependency_units.get(unit_id, []):
            if dependency_unit_id == "frontend:shell" or not (
                not page_frontend_only
                or dependency_unit_id.startswith("frontend:")
                or (
                    bool(tasks_by_unit.get(dependency_unit_id))
                    and all(
                        str(candidate.get("owner") or "") == "frontend"
                        for candidate in tasks
                        if str(candidate.get("unit_id") or "application:root")
                        == dependency_unit_id
                    )
                )
            ):
                continue
            dependency_task_ids = tasks_by_unit.get(dependency_unit_id, [])
            if unit_id.startswith("frontend:shared:") and dependency_unit_id == "frontend:api-client":
                from urllib.parse import quote

                api_capabilities = {
                    "frontend.api_module:" + ":".join(quote(part, safe="") for part in item["identity"].split(":")[1:])
                    for item in (task.get("frontend_design") or {}).get("api_dependencies", [])
                }
                dependency_task_ids = [
                    provider["id"] for provider in tasks if provider["id"] in dependency_task_ids
                    and any(api_capabilities.intersection(item.get("provides", ()))
                            for item in provider.get("deliverables", ()))
                ]
            if unit_id.startswith(BACKEND_MODULE_PREFIX) and dependency_unit_id == "backend:bootstrap":
                source_types = set(_string_list((task.get("source_refs") or {}).get("source_types")))
                dependency_task_ids = [
                    provider for provider in dependency_task_ids
                    if source_types & bootstrap_types.get(provider, set())
                ]
            if (
                auth_resolution is not None
                and unit_id in auth_consumer_units
                and dependency_unit_id == AUTH_GUARD_UNIT_ID
            ):
                dependency_task_ids = list(auth_resolution.provider_task_ids)
            inherited_dependencies.extend(
                dependency_task_id
                for dependency_task_id in dependency_task_ids
                if dependency_task_id and dependency_task_id != task.get("id")
            )
        explicit_dependencies = module_dependencies.get(task.get("id"), _task_dependencies(task))
        removed_cross_unit_dependencies = [
            dependency
            for dependency in explicit_dependencies
            if dependency in task_units and task_units[dependency] != unit_id
        ]
        same_unit_or_unknown_dependencies = [
            dependency
            for dependency in explicit_dependencies
            if dependency not in task_units or task_units[dependency] == unit_id
        ]
        dependencies = _dedupe_strings(
            [*same_unit_or_unknown_dependencies, *inherited_dependencies]
        )
        existing_rewrites = [
            rewrite
            for rewrite in task.get("dependency_rewrites", [])
            if isinstance(rewrite, dict)
        ]
        result.append(
            {
                **task,
                "requires_capabilities": _dedupe_strings([
                    *_string_list(task.get("requires_capabilities")),
                    *(
                        [auth_resolution.capability_id]
                        if auth_resolution is not None and unit_id in auth_consumer_units
                        else []
                    ),
                ]),
                "dependencies": dependencies,
                "unit_dependencies": dependency_units.get(unit_id, []),
                "dependency_rewrites": [
                    *existing_rewrites,
                    *[
                        {
                            "dependency": dependency,
                            "reason": "unit_graph_authoritative",
                            "from_unit_id": task_units.get(dependency),
                            "to_unit_id": unit_id,
                        }
                        for dependency in removed_cross_unit_dependencies
                    ],
                ],
                "missing_unit_dependencies": [
                    dependency_unit_id
                    for dependency_unit_id in dependency_units.get(unit_id, [])
                    if dependency_unit_id in units
                    and dependency_unit_id not in completed_units
                    and dependency_unit_id != "frontend:shell"
                    and not (dependency_unit_id == BACKEND_AUTH_UNIT and (
                        not (build_context.get("backend_auth_resources") or {}).get("constants")
                        or (build_context.get("backend_auth_resources") or {}).get("applied") is True
                    ))
                    and not (
                        auth_resolution is not None
                        and unit_id in auth_consumer_units
                        and dependency_unit_id == AUTH_GUARD_UNIT_ID
                    )
                    and not tasks_by_unit.get(dependency_unit_id)
                ],
                "invalid_dependencies": [
                    dependency
                    for dependency in dependencies
                    if dependency not in task_ids
                ],
            }
        )
    return result


def _auth_dependency_resolution(
    tasks: list[dict[str, Any]],
    dependency_units: dict[str, list[str]],
    build_context: dict[str, Any],
) -> AuthCapabilityDependencyResolution | None:
    """在 Scope Assembly 明示启用时，为受控 Page 解析当前 R 的精确 provider。"""

    if build_context.get("_compile_auth_capability_dependencies") is not True:
        return None
    task_unit_ids = {
        str(task.get("unit_id") or "")
        for task in tasks
        if task.get("id")
    }
    consumer_units = sorted(
        unit_id
        for unit_id, dependencies in dependency_units.items()
        if unit_id in task_unit_ids
        and unit_id.startswith("page:")
        and AUTH_GUARD_UNIT_ID in dependencies
    )
    if not consumer_units:
        return None
    project_plan = build_context.get("project_plan")
    if not isinstance(project_plan, dict):
        return None
    capability_id = current_auth_resource_capability(project_plan)
    if capability_id is None:
        return None
    consumer_task_ids = [
        str(task.get("id"))
        for task in tasks
        if task.get("id") and str(task.get("unit_id") or "") in consumer_units
    ]
    external = build_context.get("external_capabilities")
    return resolve_auth_capability_dependency(
        capability_id=capability_id,
        tasks=tasks,
        external_capabilities=(external if isinstance(external, list) else []),
        consumer_unit_ids=consumer_units,
        consumer_task_ids=consumer_task_ids,
    )


def _unit_dependency_map(unit_graph: Any) -> dict[str, list[str]]:
    """从 Unit Graph 中提取 depends_on 边的反向依赖表。"""

    graph = unit_graph if isinstance(unit_graph, dict) else {}
    result: dict[str, list[str]] = {}
    for edge in graph.get("edges", []) if isinstance(graph.get("edges"), list) else []:
        if not isinstance(edge, dict) or edge.get("type") != "depends_on":
            continue
        source = str(edge.get("from") or "")
        target = str(edge.get("to") or "")
        if source and target:
            result.setdefault(target, []).append(source)
    return {
        unit_id: _dedupe_strings(dependencies)
        for unit_id, dependencies in result.items()
    }


def _unit_source_refs(
    unit_id: str,
    unit: dict[str, Any],
    build_context: dict[str, Any],
) -> dict[str, Any]:
    """按 Unit 类型映射到页面实现契约、TechnicalPlan Endpoint 或 API 设计。"""

    existing = {
        key: value
        for key, value in _dict_value(unit.get("source_refs")).items()
        if key != "source_types"
    }
    target = _dict_value(build_context.get("target"))
    refs = _dict_value(build_context.get("source_refs"))
    endpoint_designs = _endpoint_design_items(build_context.get("endpoint_designs"))
    source_types = _string_list(build_context.get("source_types"))
    entity_ids = _string_list(build_context.get("entity_ids"))
    if unit_id.startswith("page:"):
        descriptions = _dict_items(build_context.get("business_descriptions"))
        return {
            **existing,
            "type": "page_implementation_contract",
            "target": target,
            "page_implementation_contract": _dict_value(
                refs.get("page_implementation_contract")
            ),
            "endpoint_ids": _string_list(build_context.get("endpoint_ids")),
            "entity_ids": entity_ids,
            "endpoint_designs": endpoint_designs,
            "mapping_flows": _string_list(build_context.get("mapping_flows")),
            **({"source_types": source_types} if source_types else {}),
            **({"business_descriptions": descriptions} if descriptions else {}),
        }
    if unit_id.startswith(BACKEND_MODULE_PREFIX):
        from app.services.task_generation_policy import completed_backend_keys

        contract_id = unit_id.removeprefix(BACKEND_MODULE_PREFIX)
        completed = completed_backend_keys(build_context)
        # 模块来源只覆盖本轮后端职责；页面与 API client 仍保留全部调用设计。
        designs = [item for item in endpoint_designs if item.get("apiContractId") == contract_id
                   and (contract_id, item.get("endpointId")) not in completed]
        endpoint_ids = [item["endpointId"] for item in designs]
        return {
            **existing, "type": "technical_plan_module",
            "target": {"type": "module", "id": contract_id, "api_contract_id": contract_id},
            "technical_plan_endpoints": _matching_endpoint_refs(refs.get("technical_plan_endpoints"), endpoint_ids),
            "endpoint_ids": endpoint_ids, "entity_ids": entity_ids, "endpoint_designs": designs,
            "mapping_flows": _string_list(build_context.get("mapping_flows")),
            "source_types": source_types,
            "business_descriptions": [item for item in _dict_items(build_context.get("business_descriptions"))
                                      if item.get("api_contract_id") == contract_id
                                      and item.get("endpoint_id") in endpoint_ids],
        }
    if unit_id == "backend:bootstrap":
        descriptions = _dict_items(build_context.get("business_descriptions"))
        return {
            **existing,
            "type": "backend_bootstrap",
            "target": target,
            "endpoint_ids": _string_list(build_context.get("endpoint_ids")),
            "entity_ids": entity_ids,
            "endpoint_designs": endpoint_designs,
            "mapping_flows": _string_list(build_context.get("mapping_flows")),
            **({"source_types": source_types} if source_types else {}),
            **({"business_descriptions": descriptions} if descriptions else {}),
        }
    return {
        **existing,
        "type": "application_unit",
        "target": {"type": "application", "id": "application"},
    }


def _unit_fingerprint_payload(
    unit_id: str,
    source_refs: dict[str, Any],
    build_context: dict[str, Any],
) -> dict[str, Any]:
    """按 Unit 类型选择定向失效所需的最小输入集合。"""

    design = build_context.get("frontend_design_slices", {}).get(unit_id)
    design_identity = {"frontend_design_digest": design["slice_digest"]} if design else {}
    if unit_id.startswith("frontend:shared:"):
        return {"unit_id": unit_id, "source_refs": source_refs, **design_identity}
    if unit_id.startswith("page:"):
        return {
            "unit_id": unit_id,
            "source_refs": source_refs,
            **design_identity,
            "endpoint_ids": _string_list(build_context.get("endpoint_ids")),
            "entity_ids": _string_list(build_context.get("entity_ids")),
            "endpoint_designs": _endpoint_design_items(build_context.get("endpoint_designs")),
            "mapping_flows": _string_list(build_context.get("mapping_flows")),
            "business_descriptions": _dict_items(build_context.get("business_descriptions")),
        }
    if unit_id.startswith(BACKEND_MODULE_PREFIX):
        return {
            "unit_id": unit_id,
            "source_refs": source_refs,
            "endpoint_ids": _string_list(build_context.get("endpoint_ids")),
            "entity_ids": _string_list(build_context.get("entity_ids")),
            "endpoint_designs": _endpoint_design_items(build_context.get("endpoint_designs")),
            "mapping_flows": _string_list(build_context.get("mapping_flows")),
            "business_descriptions": _dict_items(build_context.get("business_descriptions")),
        }
    return {
        "unit_id": unit_id,
        "source_refs": source_refs,
    }


def _matching_endpoint_refs(
    value: Any, endpoint_ids: list[str]
) -> list[dict[str, Any]]:
    """在当前构建上下文中查找指定 endpoint 详情引用。"""

    if not isinstance(value, list):
        return []
    allowed_ids = set(endpoint_ids)
    return [
        dict(item)
        for item in value
        if isinstance(item, dict) and str(item.get("id") or "") in allowed_ids
    ]


def _task_dependencies(task: dict[str, Any]) -> list[str]:
    """读取当前 DAG v3 任务的依赖列表。"""

    return _string_list(task.get("dependencies"))


def _string_list(value: Any) -> list[str]:
    """将列表输入规整为去空字符串列表。"""

    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _endpoint_design_items(value: Any) -> list[dict[str, Any]]:
    """读取构建上下文中的 Endpoint API 设计，只保留字典项。"""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _dict_items(value: Any) -> list[dict[str, Any]]:
    """把不可信列表收敛为字典列表。"""

    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def _dedupe_strings(values: list[str]) -> list[str]:
    """按原始字符串去重并保留顺序。"""

    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _text(value: Any, default: str = "") -> str:
    """规整文本输入。"""

    text = str(value or "").strip()
    return text or default


def _dict_value(value: Any) -> dict[str, Any]:
    """将不可信输入规整为字典。"""

    return dict(value) if isinstance(value, dict) else {}


def _stable_fingerprint(value: Any) -> str:
    """为 Unit 局部输入生成稳定哈希，支持后续定向失效。"""

    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return sha256(encoded.encode("utf-8")).hexdigest()

"""T6.4 正式输入、真实 reuse/skeleton 与严格模型正文夹具。"""

from app.services.build_task_reuse import resolve_reuse_facts
from app.services.build_task_reuse_contracts import ExternalCapability
from app.services.business_acceptance import (
    canonical_frontend_api_module_path,
    frontend_api_task_id,
)
from app.services.build_unit_skeleton import ensure_build_unit_skeleton
from app.services.dag_planning_inputs import SequentialPlanningInputs
from app.services.frozen_contract_manifest import compile_expected_unit_formal_source_refs
from app.services.frozen_contract_store import FrozenContractStore, PlanningFormalInputs
from app.services.unit_generation_requirement_targets import scoped_formal_targets
from app.services.unit_generation_requirements import resolve_generation_requirements
from app.services.unit_generation_requirements_contracts import GenerationRequirementsError
from tests.dag_planning_baseline_fixtures import build_context, execution_scope, project_plan, task, workspace_snapshot


def _fixture_endpoint_designs(plan: dict) -> list[dict]:
    """为不带工作区路径的测试 Scope 构造当前版 Endpoint Design 快照。"""

    source_type = "database"
    result = []
    for contract in plan.get("api_contracts", []):
        contract_id = str(contract.get("id") or "")
        for endpoint in contract.get("endpoints", []):
            endpoint_id = str(endpoint.get("id") or "")
            result.append({
                "schemaVersion": "endpoint-field-mapping.v7",
                "artifactType": "endpoint-field-mapping",
                "status": "confirmed",
                "confirmationStatus": "confirmed",
                "artifactRevision": "0123456789abcdef0123456789abcdef",
                "apiContractId": contract_id,
                "endpointId": endpoint_id,
                "endpointContract": endpoint,
                "databaseOperation": "select",
                "fieldMappings": [{
                    "endpointField": {
                        "side": "response",
                        "location": "response_body",
                        "path": "id",
                        "type": "string",
                        "required": True,
                        "description": "",
                    },
                    "mappingType": "source_mapping",
                    "processingType": "direct",
                    "sourceFields": [{
                        "sourceType": source_type,
                        "sourceId": f"fixture-{source_type}",
                        "schema": "public",
                        "table": "fixture",
                        "column": "id",
                        "type": "string",
                        "usage": "read",
                    }],
                }],
                "databaseWrites": [],
                "sourceSnapshots": [{
                    "sourceType": source_type,
                    "sourceId": f"fixture-{source_type}",
                    "name": "测试来源",
                    "details": {},
                }],
                "implementationDescription": "测试 Endpoint 实现",
                "basedOn": [{
                    "artifactKey": "technical-plan",
                    "sha256": "a" * 64,
                }],
                "confirmedAt": "2026-09-10T00:00:00Z",
            })
    return result


def _formal_contract_inputs(
    plan: dict,
    endpoint_designs: list[dict] | tuple[dict, ...] = (),
) -> PlanningFormalInputs:
    """把测试 TechnicalPlan 与当前 Endpoint Design 拆成 Store 正式输入。"""

    technical_source = {"artifact": "technical-plan.json", "revision": plan.get("version", "confirmed")}
    page_sources = {
        item["pageId"]: {"artifact": "runtime-page-contracts", "page_id": item["pageId"]}
        for item in plan.get("page_implementation_contracts", [])
    }
    api_sources = {
        item["id"]: {"artifact": "technical-plan.json", "api_contract_id": item["id"]}
        for item in plan.get("api_contracts", [])
    }
    authorization_slices = []
    authorization_sources = {}
    manifest = plan.get("authorization_manifest")
    if isinstance(manifest, dict) and manifest.get("resources"):
        bindings = manifest.get("bindings", {})
        for page in plan.get("page_implementation_contracts", []):
            page_id = page["pageId"]
            endpoint_ids = set(page.get("requiredEndpointIds", []))
            source = {"artifact": "authorization-manifest", "page_id": page_id}
            authorization_sources[page_id] = source
            authorization_slices.append({
                "content": {
                    "pageId": page_id,
                    "pages": [item for item in bindings.get("pages", []) if item.get("pageId") == page_id],
                    "actions": [item for item in bindings.get("actions", []) if item.get("pageId") == page_id],
                    "endpoints": [item for item in bindings.get("endpoints", []) if item.get("endpointId") in endpoint_ids],
                },
                "source": source,
            })
    current_endpoint_designs = tuple(endpoint_designs) or tuple(
        _fixture_endpoint_designs(plan)
    )
    inputs = PlanningFormalInputs(
        product_plan={
            "content": {
                "artifact_type": "product-plan",
                "confirmation_status": "confirmed",
                "pages": plan.get("pages", []),
            },
            "source": {"artifact": "product-plan.json", "revision": "confirmed"},
        },
        technical_plan={"content": plan, "source": technical_source},
        page_contracts=[
            {"content": item, "source": page_sources[item["pageId"]]}
            for item in plan.get("page_implementation_contracts", [])
        ],
        api_contracts=[
            {"content": item, "source": api_sources[item["id"]]}
            for item in plan.get("api_contracts", [])
        ],
        endpoint_api_designs=[
            {
                "content": design,
                "source": {
                    "artifact": "confirmed-endpoint-api-design",
                    "api_contract_id": design.get("apiContractId"),
                    "endpoint_id": design.get("endpointId"),
                    "artifact_revision": design.get("artifactRevision"),
                },
            }
            for design in current_endpoint_designs
        ],
        authorization_slices=authorization_slices,
    )
    return inputs


def _formal_source_refs(
    plan: dict,
    skeleton: dict,
    requirements,
    formal_inputs: PlanningFormalInputs,
    scope: dict,
) -> list[dict]:
    """用平台期望清单编译器生成测试生产者输入，负例再从完整清单中定点破坏。"""

    store = FrozenContractStore.create(
        planning_run_id="fixture-formal-source-manifest",
        formal_inputs=formal_inputs,
    )
    _, endpoints = scoped_formal_targets(plan, scope)
    result = []
    for unit_id, duties in requirements.generation_requirements_by_unit.items():
        result.extend(
            item.model_dump(mode="json")
            for item in compile_expected_unit_formal_source_refs(
                unit_id=unit_id,
                unit_kind=skeleton["build_units"][unit_id]["kind"],
                generation_requirements=duties,
                scoped_endpoint_keys=tuple(endpoints),
                frozen_contract_store=store,
            )
        )
    return result


def planning_inputs(*, plan=None, baseline=None, required=None, scope=None, context=None):
    """构造真实骨架/reuse；纯页面应用用明确的 application BuildContext。"""

    if plan is None:
        plan = {
            "artifact_type": "technical-plan", "confirmation_status": "confirmed",
            "architecture": {"frontend": "React"}, "entities": [], "api_contracts": [],
            "pages": [{"pageId": key, "name": key.upper(), "path": f"/{key}"} for key in ("a", "b", "c", "history")],
            "page_implementation_contracts": [{
                "schema_version": "page-implementation-contract.v1", "pageId": key,
                "uiDesignRef": {"path": f".devagentstudio/ui-design/pages/{key.title()}/index.tsx"},
                "requiredEndpointIds": [],
            } for key in ("a", "b", "c", "history")],
        }
    scope = scope or {"type": "application", "targetId": "application"}
    context = context or {
        "scope": scope,
        "template_context": {
            "state_path": ".devagentstudio/template-state.json",
            "template_revision": "2026.10.13.1",
            "effective_capabilities": {},
        },
    }
    context = {
        **context,
        "endpoint_designs": context.get("endpoint_designs") or _fixture_endpoint_designs(plan),
    }
    context = {**context, "required_unit_ids": required if required is not None else ["frontend:shell", "page:a", "page:b", "page:c"]}
    snapshot = workspace_snapshot()
    skeleton = ensure_build_unit_skeleton(plan, snapshot, baseline)
    facts = resolve_reuse_facts(confirmed_plan=baseline, unit_skeleton=skeleton,
                               build_context=context, workspace_snapshot=snapshot, formal_plan=plan)
    facts = facts.model_copy(update={"external_capabilities": (ExternalCapability(
        unit_id="frontend:shell", capability_id="frontend.shell.ready", source="template_state",
        workspace_revision=snapshot["workspace_revision"], source_refs={"manifest_path": ".devagentstudio/template-generation-manifest.json"},
    ),)})
    try:
        requirements = resolve_generation_requirements(
            required_unit_ids=context["required_unit_ids"],
            build_execution_scope=scope,
            unit_skeleton=skeleton,
            reuse_facts=facts,
            formal_target=plan,
            endpoint_designs=context.get("endpoint_designs", ()),
        )
    except GenerationRequirementsError:
        # 负向夹具仍应在正式 orchestrator 前置门禁失败，而不是被测试辅助构造提前截断。
        requirements = None
    formal_contract_inputs = _formal_contract_inputs(
        plan,
        context.get("endpoint_designs", ()),
    )
    return SequentialPlanningInputs(
        project_plan=plan, base_confirmed_plan=baseline, skeleton_plan=skeleton, build_context=context,
        build_execution_scope=scope, workspace_snapshot=snapshot, reuse_facts=facts,
        formal_contract_inputs=formal_contract_inputs,
        formal_source_refs=(
            _formal_source_refs(
                plan,
                skeleton,
                requirements,
                formal_contract_inputs,
                scope,
            )
            if requirements is not None else []
        ),
    )


def shared_inputs(baseline):
    """提供 customers 增量 Scope，正式历史含 orders 的共享 adapter/API 及其他 Unit。"""

    plan = project_plan()
    scope = execution_scope(name="customers")
    return planning_inputs(plan=plan, baseline=baseline, required=["frontend:api-client"],
                           scope=scope, context=build_context(plan, scope))


def model_tasks(job):
    """生成遵守当前 Unit 规则的测试任务，按 Contract 聚合前端 API 职责。"""

    tasks = []
    backend_stage_by_kind = {
        "backend.objects": "objects",
        "backend.repository": "repository",
        "backend.upstream": "upstream",
        "backend.application_service": "service",
        "backend.endpoint_controller": "controller",
    }
    backend_stages = {
        backend_stage_by_kind.get(requirement.source_refs.get("kind"))
        for requirement in job.context.generation_requirements
    }
    retained_task_ids = {
        summary.get("id")
        for summary in job.context.dependency_context.get("retained_task_summaries", ())
        if isinstance(summary, dict) and isinstance(summary.get("id"), str)
    }
    available_backend_task_ids = retained_task_ids | {
        f"{job.identity.unit_id}::{stage}"
        for stage in backend_stages
        if stage
    }
    handled_api_contracts = set()
    for index, requirement in enumerate(job.context.generation_requirements):
        refs = requirement.source_refs
        kind = refs["kind"]
        if kind == "frontend.api_module":
            contract_id = refs["api_contract_id"]
            if contract_id in handled_api_contracts:
                continue
            contract_requirements = [
                item
                for item in job.context.generation_requirements
                if item.source_refs.get("kind") == kind
                and item.source_refs.get("api_contract_id") == contract_id
            ]
            endpoint_ids = tuple(sorted(
                str(item.source_refs["endpoint_id"])
                for item in contract_requirements
            ))
            path = canonical_frontend_api_module_path(contract_id)
            task_id = frontend_api_task_id(
                job.identity.unit_id, contract_id, endpoint_ids
            )
            value = task(
                task_id,
                job.identity.unit_id,
                kind,
                path,
                contract_id,
            )
            value.update({
                "title": "实现本 Unit 正式职责",
                "source_refs": {
                    **dict(refs),
                    "api_contract_ids": [contract_id],
                    "endpoint_ids": list(endpoint_ids),
                },
                "task_type": "frontend.code",
                "status": "pending",
                "can_run_in_parallel": False,
                "parallel_reason": "串行测试",
                "impact_scope": {
                    "summary": "当前职责",
                    "affected_modules": [],
                    "public_contracts": [],
                    "risks": [],
                },
            })
            value["change_scope"][0]["description"] = "按正式职责修改"
            value["deliverables"] = [
                {
                    "id": f"{task_id}::deliverable::{endpoint_id}",
                    "kind": kind,
                    "target_id": endpoint_id,
                    "paths": [path],
                    "provides": [item.requirement_id],
                }
                for endpoint_id, item in sorted(
                    ((item.source_refs["endpoint_id"], item) for item in contract_requirements),
                    key=lambda pair: pair[0],
                )
            ]
            tasks.append(value)
            handled_api_contracts.add(contract_id)
            continue
        target = refs.get("page_id") if kind == "frontend.page" else (
            refs.get("endpoint_id") if kind in {"frontend.api_module", "frontend.static_data_module", "backend.endpoint_controller"}
            else refs.get("target_id") if kind == "frontend.shared_capability"
            else refs.get("data_source_type") if kind == "backend.bootstrap" else refs.get("target_id")
        )
        path = f"frontend/src/pages/{target.title()}/index.tsx" if kind == "frontend.page" else (
            "backend/pom.xml" if kind == "backend.bootstrap"
            else f"backend/src/main/java/example/{index}Implementation.java" if kind.startswith("backend.")
            else f"frontend/src/apis/{index}Implementation.ts"
        )
        stage = backend_stage_by_kind.get(kind)
        task_id = (
            f"{job.identity.unit_id}::{stage}"
            if stage
            else "backend:bootstrap::bootstrap"
            if kind == "backend.bootstrap"
            else f"{job.identity.unit_id}-r{job.identity.generation_round}-a{job.identity.attempt_in_round}-{index}"
        )
        objects_id = f"{job.identity.unit_id}::objects"
        branch_ids = [
            f"{job.identity.unit_id}::{branch}"
            for branch in ("repository", "upstream")
            if f"{job.identity.unit_id}::{branch}" in available_backend_task_ids
        ]
        service_id = f"{job.identity.unit_id}::service"
        # 模型替身必须遵守与生产 Prompt 相同的 Endpoint 分支汇合拓扑。
        if stage in {None, "objects"}:
            dependencies = ()
        elif stage in {"repository", "upstream"}:
            dependencies = (
                (objects_id,) if objects_id in available_backend_task_ids else ()
            )
        elif stage == "service":
            dependencies = tuple(
                branch_ids
                or ([objects_id] if objects_id in available_backend_task_ids else [])
            )
        else:
            dependencies = (
                (service_id,)
                if service_id in available_backend_task_ids
                else tuple(
                    branch_ids
                    or ([objects_id] if objects_id in available_backend_task_ids else [])
                )
            )
        value = task(
            task_id,
            job.identity.unit_id,
            kind,
            path,
            target,
            dependencies=dependencies,
        )
        value.update({"title": "实现本 Unit 正式职责", "source_refs": dict(refs),
                      "task_type": "backend.code" if kind.startswith("backend.") else "frontend.code",
                      "status": "pending", "can_run_in_parallel": False, "parallel_reason": "串行测试",
                      "impact_scope": {"summary": "当前职责", "affected_modules": [], "public_contracts": [], "risks": []}})
        value["change_scope"][0]["description"] = "按正式职责修改"
        value["deliverables"][0]["provides"] = [requirement.requirement_id]
        tasks.append(value)
    # 临时工程没有预置这些业务源码，设计绑定的文件再按真实设计覆盖。
    for item in tasks:
        item["change_scope"][0]["operation"] = "add"
    if design := job.context.frontend_design:
        # 只模拟模型正常回报设计中已确定的文件和操作。
        for item in tasks:
            scope = [{"path": file["path"], "operation": file["operation"],
                      "description": file["responsibility"]}
                     for file in design["files"] if file["operation"] != "reuse"]
            paths = [change["path"] for change in scope]
            item.update(id=f"{job.context.unit_id}::page", target_files=paths, allowed_paths=paths, change_scope=scope)
            for deliverable in item["deliverables"]:
                deliverable["paths"] = paths
    return tasks

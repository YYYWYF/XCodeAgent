"""纯前端模式（engineering.type == 'frontend'）开发阶段与单元测试的回归测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.small_task.unit_test_repair import unit_test_code_packet
from app.agents.test_generation.agent import _test_generation_system_prompt
from app.agents.test_generation.generator import (
    _allowed_test_path,
    _build_prompt,
    _validate_test_files,
)
from app.agents.test_generation.scope import (
    ScopedTestGenerationBackend,
    is_test_generation_path_allowed,
)
from app.graph.nodes.api_design import api_design_readiness_gate
from app.graph.nodes.tasks import _build_prerequisite_errors
from app.graph.subgraphs.testing import (
    _unit_test_layers,
    _validate_generation_files,
    collect_unit_test_targets,
    unit_test_confirmation,
)
from app.services.api_design import ApiDesignError
from app.services.backend_authorization_resources import backend_resource_planning_context
from app.services.build_context_resolver import resolve_target_build_context
from app.services.build_task_reuse_contracts import ExternalCapability, ReuseFacts
from app.services.build_unit_skeleton import ensure_build_unit_skeleton
from app.services.development_prerequisite_overview import _read_readiness
from app.services.frozen_contract_catalog import ContractCatalogBindingError
from app.services.frozen_contract_manifest import compile_expected_unit_formal_source_refs
from app.services.frozen_contract_store import FrozenContractStore, PlanningFormalInputs
from app.services.page_artifact_overview import page_artifact_overview
from app.services.page_development_files import page_development_flow
from app.services.page_development_request import page_development_inputs
from app.services.unit_generation_requirements import resolve_generation_requirements
from app.services.unit_generation_requirements_contracts import GenerationRequirementsError


def _write_application_json(workspace: Path, *, frontend_only: bool) -> None:
    """在工作区写入最小可校验的 application.json（schemaVersion=6）。"""

    meta_dir = workspace / ".devagentstudio"
    meta_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "schemaVersion": 6,
        "configRevision": 1,
        "id": "app-dev-1",
        "name": "纯前端开发测试应用",
        "platform": "web",
        "datasource": {"type": "static"},
        "menus": {"rootPath": "/page", "items": []},
        "runiu": {"enabled": False},
        "auth": {"enable": False},
        "authorization": {"enabled": False, "initialAdministratorSubjects": []},
        "workspaceRoot": str(workspace),
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-01T00:00:00Z",
    }
    if frontend_only:
        payload["engineering"] = {
            "type": "frontend",
            "backendSourceId": "ext-main",
            "backendUrl": "http://localhost:9000",
        }
    (meta_dir / "application.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _sample_project_plan() -> dict[str, object]:
    """构造包含一个页面和一个外部 API 契约的最小 TechnicalPlan 投影。"""

    return {
        "artifact_type": "technical-plan",
        "confirmation_status": "confirmed",
        "version": 1,
        "architecture": {"frontend": {"framework": "react"}},
        "pages": [
            {
                "pageId": "page-time",
                "name": "系统时间页",
                "path": "/page/system-time",
                "references": {
                    "endpoint_dependencies": [
                        {
                            "endpoint_id": "ep-randtime",
                            "usage": "首屏加载外部随机时间",
                            "trigger": "页面加载时",
                        }
                    ]
                },
            }
        ],
        "page_implementation_contracts": [
            {
                "pageId": "page-time",
                "name": "系统时间页",
                "path": "/page/system-time",
                "requiredEndpointIds": ["ep-randtime"],
            }
        ],
        "api_contracts": [
            {
                "id": "contract-time",
                "name": "系统时间",
                "entity_ids": ["ent-time"],
                "endpoints": [
                    {
                        "id": "ep-randtime",
                        "name": "获取系统时间",
                        "method": "GET",
                        "path": "/randtime",
                        "summary": "获取外部随机时间",
                    }
                ],
            }
        ],
        "entities": [
            {"id": "ent-time", "name": "时间记录", "fields": []}
        ],
    }


def _write_minimal_workspace_docs(workspace: Path, *, frontend_only: bool) -> Path:
    """在临时工作区写入 application.json、product.json、technical-plan.json 与 template-state.json。"""

    _write_application_json(workspace, frontend_only=frontend_only)
    meta_dir = workspace / ".devagentstudio"
    (meta_dir / "specs").mkdir(parents=True, exist_ok=True)
    (meta_dir / "plans").mkdir(parents=True, exist_ok=True)
    (meta_dir / "specs" / "product.json").write_text(
        json.dumps(
            {
                "confirmation_status": "confirmed",
                "pages": [
                    {
                        "pageId": "page-time",
                        "name": "系统时间页",
                        "path": "/page/system-time",
                        "description": "展示当前系统时间",
                        "goal": "展示外部时间",
                        "information_items": [],
                        "actions": [],
                    }
                ],
                "authorizationTargets": {"pageRules": [], "operationRules": []},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (meta_dir / "specs" / "product.md").write_text(
        "# 需求文档\n\n## 系统时间页\n",
        encoding="utf-8",
    )
    plan_path = meta_dir / "plans" / "technical-plan.json"
    plan_path.write_text(
        json.dumps(_sample_project_plan(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (meta_dir / "template-state.json").write_text(
        json.dumps(
            {
                "schemaVersion": 3,
                "template": {"id": "springboot-template", "revision": "1.0.0"},
                "effective": {"capabilities": {}},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return plan_path


class FrontendOnlyDevStageTests(unittest.TestCase):
    """覆盖纯前端模式开发阶段入口门禁、任务规划解耦与纯前端单元测试全链路。"""

    def test_entry_gates_allow_pages_without_mapping_and_block_endpoints(self) -> None:
        """纯前端模式下页面免后端字段映射直接放行，接口开发入口被显式拒绝。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_minimal_workspace_docs(root, frontend_only=True)
            plan = _sample_project_plan()

            # 1. api_design_readiness_gate：页面直接放行，接口显式报错
            page_gate = api_design_readiness_gate(
                {
                    "workspace": str(root),
                    "project_plan": plan,
                    "selectedPageId": "page-time",
                }
            )
            self.assertEqual(page_gate["status"], "completed")
            self.assertTrue(page_gate["api_design_readiness"]["ready"])

            with self.assertRaises(ApiDesignError):
                api_design_readiness_gate(
                    {
                        "workspace": str(root),
                        "project_plan": plan,
                        "selected_endpoint_id": "ep-randtime",
                        "selected_api_contract_id": "contract-time",
                    }
                )

            # 2. _build_prerequisite_errors：页面无字段映射文件也不报错；endpoint 报错
            formal_artifacts = {
                "requirement_spec": {"confirmation_status": "confirmed"},
                "product_plan": {"confirmation_status": "confirmed"},
                "ui_designs": {},
                "technical_plan": plan,
            }
            page_errors = _build_prerequisite_errors(
                {"workspace": str(root)},
                plan,
                workspace=str(root),
                build_execution_scope={"type": "page", "targetId": "page-time"},
                formal_artifacts=formal_artifacts,
            )
            self.assertEqual(page_errors, [])

            endpoint_errors = _build_prerequisite_errors(
                {"workspace": str(root)},
                plan,
                workspace=str(root),
                build_execution_scope={
                    "type": "endpoint",
                    "targetId": "ep-randtime",
                    "apiContractId": "contract-time",
                },
                formal_artifacts=formal_artifacts,
            )
            self.assertTrue(any("纯前端模式不支持开发后端接口" in item for item in endpoint_errors))

            # 3. _read_readiness：页面直接 ready，接口抛出 ValueError
            self.assertTrue(_read_readiness(root, "page-time", None)["ready"])
            with self.assertRaises(ValueError):
                _read_readiness(root, "ep-randtime", "contract-time")

            # 4. page_development_flow 与 page_development_inputs：页面直入 planning/inspect_workspace，接口拒绝
            flow = page_development_flow(root, "page-time", None, None)
            self.assertEqual(flow["stage"], "planning")
            self.assertEqual(flow["action"], "generate")

            product_payload = json.loads(
                (root / ".devagentstudio/specs/product.json").read_text(encoding="utf-8")
            )
            with patch(
                "app.workspace.plan_documents.load_project_plan_json",
                return_value=product_payload,
            ):
                entry_node, _ = page_development_inputs(
                    str(root),
                    {"pageId": "page-time", "action": "generate"},
                )
            self.assertEqual(entry_node, "inspect_workspace")

            with self.assertRaises(ValueError):
                page_development_inputs(
                    str(root),
                    {
                        "apiContractId": "contract-time",
                        "endpointId": "ep-randtime",
                        "action": "generate",
                    },
                )

    def test_unit_skeleton_and_build_context_exclude_backend_units(self) -> None:
        """纯前端模式 Unit 骨架和页面 BuildContext 仅含前端 Unit，不含任何 backend:* 单元。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_path = _write_minimal_workspace_docs(root, frontend_only=True)
            plan = _sample_project_plan()

            skeleton = ensure_build_unit_skeleton(plan, {}, frontend_only=True)
            unit_ids = set(skeleton["build_units"])
            self.assertIn("frontend:shell", unit_ids)
            self.assertIn("frontend:api-client", unit_ids)
            self.assertIn("page:page-time", unit_ids)
            self.assertFalse(any(uid.startswith("backend:") for uid in unit_ids))
            edges = skeleton["unit_graph"]["edges"]
            self.assertFalse(
                any(
                    edge["from"].startswith("backend:") or edge["to"].startswith("backend:")
                    for edge in edges
                )
            )
            self.assertIn(
                {"from": "frontend:api-client", "to": "page:page-time", "type": "depends_on"},
                edges,
            )

            # 默认全栈模式仍包含 backend:bootstrap 与 backend:module:contract-time
            fullstack_skeleton = ensure_build_unit_skeleton(plan, {}, frontend_only=False)
            self.assertIn("backend:bootstrap", fullstack_skeleton["build_units"])
            self.assertIn("backend:module:contract-time", fullstack_skeleton["build_units"])

            # 页面 BuildContext 在纯前端模式下跳过 endpoint-api-design 与后端 Unit
            ctx = resolve_target_build_context(
                plan,
                target_type="page",
                target_id="page-time",
                project_plan_path=plan_path,
            )
            self.assertTrue(ctx.get("frontend_only"))
            self.assertEqual(ctx["endpoint_designs"], [])
            self.assertEqual(ctx["entity_ids"], [])
            self.assertEqual(
                ctx["required_unit_ids"],
                ["frontend:shell", "frontend:api-client", "page:page-time"],
            )

            # 后端权限资源上下文在纯前端模式下跳过编译
            auth_ctx = backend_resource_planning_context(
                plan,
                ctx,
                application_config={"authorization": {"enabled": False}},
                workspace=root,
            )
            self.assertEqual(auth_ctx["backend_auth_resources"], {"constants": [], "applied": False})
            self.assertNotIn("backend:auth-resources", auth_ctx["required_unit_ids"])

            # 纯前端模式下直接请求 endpoint BuildContext 必须报错
            with self.assertRaises(ValueError):
                resolve_target_build_context(
                    plan,
                    target_type="endpoint",
                    target_id="ep-randtime",
                    api_contract_id="contract-time",
                    project_plan_path=plan_path,
                )

    def test_requirements_and_frozen_contracts_work_without_endpoint_api_design(self) -> None:
        """纯前端模式下无 endpoint_api_design 也能规划前端 API 模块与页面任务，并冻结 api_contract。"""

        plan = _sample_project_plan()
        skeleton = ensure_build_unit_skeleton(plan, {}, frontend_only=True)
        scope = {"type": "page", "targetId": "page-time"}
        reuse_facts = ReuseFacts(
            retained_task_ids_by_unit={},
            reusable_capabilities_by_unit={},
            retained_endpoint_owners=(),
            external_capabilities=(
                ExternalCapability(
                    unit_id="frontend:shell",
                    capability_id="frontend.shell.ready",
                    source="template_state",
                    workspace_revision="rev-1",
                    source_refs={},
                ),
            ),
        )

        # 1. 纯前端正常产出 frontend:api-client（frontend.api_module）与 page:page-time（frontend.page）
        reqs = resolve_generation_requirements(
            required_unit_ids=["frontend:shell", "frontend:api-client", "page:page-time"],
            build_execution_scope=scope,
            unit_skeleton=skeleton,
            reuse_facts=reuse_facts,
            formal_target=plan,
            endpoint_designs=(),
            frontend_only=True,
        )
        self.assertEqual(reqs.planning_unit_ids, ("frontend:api-client", "page:page-time"))
        self.assertEqual(
            [item.source_refs["kind"] for item in reqs.generation_requirements_by_unit["frontend:api-client"]],
            ["frontend.api_module"],
        )
        self.assertEqual(
            [item.source_refs["kind"] for item in reqs.generation_requirements_by_unit["page:page-time"]],
            ["frontend.page"],
        )

        # 2. 若在纯前端模式误传 backend:* Unit，必须 fail-closed 拦截
        fullstack_skeleton = ensure_build_unit_skeleton(plan, {}, frontend_only=False)
        with self.assertRaises(GenerationRequirementsError):
            resolve_generation_requirements(
                required_unit_ids=["frontend:shell", "backend:bootstrap"],
                build_execution_scope=scope,
                unit_skeleton=fullstack_skeleton,
                reuse_facts=reuse_facts,
                formal_target=plan,
                endpoint_designs=(),
                frontend_only=True,
            )

        # 3. compile_expected_unit_formal_source_refs 在纯前端模式无 endpoint_api_design 时正常绑定 api_contract + page_contract
        store = FrozenContractStore.create(
            planning_run_id="run-fe-1",
            formal_inputs=PlanningFormalInputs(
                product_plan={"content": {"pages": []}, "source": {"artifact": "product.json"}},
                technical_plan={"content": plan, "source": {"artifact": "technical-plan.json"}},
                page_contracts=[
                    {
                        "content": plan["page_implementation_contracts"][0],
                        "source": {"artifact": "runtime-page-contracts", "page_id": "page-time"},
                    }
                ],
                api_contracts=[
                    {
                        "content": plan["api_contracts"][0],
                        "source": {"artifact": "technical-plan.json", "api_contract_id": "contract-time"},
                    }
                ],
                endpoint_api_designs=[],
                authorization_slices=[],
            ),
        )
        api_refs = compile_expected_unit_formal_source_refs(
            unit_id="frontend:api-client",
            unit_kind="frontend",
            generation_requirements=reqs.generation_requirements_by_unit["frontend:api-client"],
            scoped_endpoint_keys=(("contract-time", "ep-randtime"),),
            frozen_contract_store=store,
            frontend_only=True,
        )
        self.assertIn("api_contract", {ref.kind for ref in api_refs})
        self.assertNotIn("endpoint_api_design", {ref.kind for ref in api_refs})

        page_refs = compile_expected_unit_formal_source_refs(
            unit_id="page:page-time",
            unit_kind="page",
            generation_requirements=reqs.generation_requirements_by_unit["page:page-time"],
            scoped_endpoint_keys=(("contract-time", "ep-randtime"),),
            frozen_contract_store=store,
            frontend_only=True,
        )
        self.assertEqual({ref.kind for ref in page_refs}, {"technical_plan", "page_contract", "api_contract"})

        # 默认全栈模式下缺少 endpoint_api_design 仍保持严格失败
        with self.assertRaises(ContractCatalogBindingError):
            compile_expected_unit_formal_source_refs(
                unit_id="frontend:api-client",
                unit_kind="frontend",
                generation_requirements=reqs.generation_requirements_by_unit["frontend:api-client"],
                scoped_endpoint_keys=(("contract-time", "ep-randtime"),),
                frozen_contract_store=store,
                frontend_only=False,
            )

    def test_page_artifact_overview_hides_entities_and_keeps_endpoints_in_frontend_only(self) -> None:
        """纯前端模式下页面概览隐藏关联实体，保留关联接口只读契约。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_minimal_workspace_docs(root, frontend_only=True)
            with (
                patch(
                    "app.services.page_artifact_overview.read_prd",
                    return_value=type(
                        "Bundle",
                        (),
                        {
                            "spec": {"features": [], "user_roles": []},
                            "plan": json.loads(
                                (root / ".devagentstudio/specs/product.json").read_text(encoding="utf-8")
                            ),
                            "index": {
                                "permissionRules": [],
                                "pages": [{"pageId": "page-time", "coverage": []}],
                            },
                            "legacy": False,
                        },
                    )(),
                ),
                patch(
                    "app.services.page_artifact_overview._document",
                    return_value=_sample_project_plan(),
                ),
            ):
                overview = page_artifact_overview(str(root), "page-time")
            self.assertEqual(overview["entities"], [])
            self.assertEqual(len(overview["endpoints"]), 1)
            self.assertEqual(overview["endpoints"][0]["path"], "/randtime")
            self.assertNotIn("entities", overview["issues"])
            self.assertNotIn("endpoints", overview["issues"])

    def test_unit_test_pipeline_and_agent_boundaries_are_frontend_only(self) -> None:
        """纯前端模式下单元测试目标收集、确认文案、Agent 边界与修复包均完全隔离后端。"""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_application_json(root, frontend_only=True)

            # 1. 目标收集仅保留 frontend/ 源码，忽略 backend/ Java 文件
            collected = collect_unit_test_targets(
                {
                    "workspace": str(root),
                    "code_changes": {
                        "files": [
                            {"path": "frontend/src/apis/timeApi.ts", "changeType": "added"},
                            {"path": "backend/src/main/java/com/demo/TimeService.java", "changeType": "added"},
                            {"path": "backend/src/test/java/com/demo/TimeServiceTest.java", "changeType": "added"},
                        ]
                    },
                }
            )
            ctx = collected["unit_test_generation_context"]
            self.assertTrue(ctx.get("frontend_only"))
            self.assertEqual(ctx["source_files"], ["frontend/src/apis/timeApi.ts"])
            self.assertEqual(ctx["affected_layers"], ["frontend"])
            self.assertEqual(ctx["existing_test_files"], [])

            # 2. _unit_test_layers 过滤掉任何误传的 backend 层
            self.assertEqual(
                _unit_test_layers(
                    {
                        "workspace": str(root),
                        "unit_test_affected_layers": ["frontend", "backend"],
                    }
                ),
                ["frontend"],
            )

            # 3. 确认卡片文案为纯前端单元测试口径
            confirm = unit_test_confirmation({"workspace": str(root)})
            self.assertEqual(confirm["status"], "requires_user_input")
            self.assertIn("前端单元测试", confirm["clarification"]["message"])
            self.assertEqual(confirm["clarification"]["questions"][0]["header"], "前端单元测试")

            # 4. 写入路径白名单与 ScopedTestGenerationBackend 禁止写入 backend/src/test/java/
            self.assertTrue(
                is_test_generation_path_allowed("frontend/tests/timeApi.test.ts", frontend_only=True)
            )
            self.assertFalse(
                is_test_generation_path_allowed(
                    "backend/src/test/java/com/demo/TimeServiceTest.java",
                    frontend_only=True,
                )
            )
            self.assertTrue(
                is_test_generation_path_allowed(
                    "backend/src/test/java/com/demo/TimeServiceTest.java",
                    frontend_only=False,
                )
            )
            scoped_backend = ScopedTestGenerationBackend(delegate=object(), frontend_only=True)  # type: ignore[arg-type]
            denied = scoped_backend.write("backend/src/test/java/com/demo/TimeServiceTest.java", "class A {}")
            self.assertIn("test_generation_path_denied", denied.error or "")

            # 5. System Prompt 与 User Prompt 在纯前端模式下剔除 Java/JUnit/Mockito/MockMvc 规则
            fe_sys_prompt = _test_generation_system_prompt(frontend_only=True)
            self.assertNotIn("JUnit", fe_sys_prompt)
            self.assertNotIn("Mockito", fe_sys_prompt)
            self.assertNotIn("backend/src/test/java", fe_sys_prompt)

            fs_sys_prompt = _test_generation_system_prompt(frontend_only=False)
            self.assertIn("JUnit 5", fs_sys_prompt)
            self.assertIn("Mockito", fs_sys_prompt)

            fe_user_prompt = _build_prompt(
                {"source_files": ["frontend/src/apis/timeApi.ts"]},
                frontend_only=True,
            )
            self.assertNotIn("JUnit", fe_user_prompt)
            self.assertNotIn("MockMvc", fe_user_prompt)

            # 6. generator 路径校验与 testing._validate_generation_files 拒绝后端测试路径
            self.assertFalse(
                _allowed_test_path(
                    "backend/src/test/java/com/demo/TimeServiceTest.java",
                    frontend_only=True,
                )
            )
            val = _validate_test_files(
                str(root),
                ["backend/src/test/java/com/demo/TimeServiceTest.java"],
                [],
                frontend_only=True,
            )
            self.assertFalse(val["valid"])
            self.assertIn("backend/src/test/java/com/demo/TimeServiceTest.java", val["invalid_paths"])

            gen_val = _validate_generation_files(
                {"workspace": str(root)},
                {"test_files": ["backend/src/test/java/com/demo/TimeServiceTest.java"]},
                {"valid": True},
            )
            self.assertFalse(gen_val["valid"])
            self.assertIn(
                "backend/src/test/java/com/demo/TimeServiceTest.java",
                gen_val.get("unauthorized_paths", []),
            )

            # 7. 单测代码修复包拒绝 backend owner
            packet = unit_test_code_packet(
                {
                    "id": "repair-be-1",
                    "owner": "backend",
                    "source_ref": {"failed_check_id": "backend_unit_tests"},
                    "failure_evidence": {
                        "failed_attempt": {
                            "failure_category": "test_failure",
                            "execution": {"returncode": 1, "stderr_tail": "AssertionError: expected: 1"},
                        }
                    },
                },
                {"workspace": str(root)},
                "unit_test.small_task",
            )
            self.assertIsNone(packet)


if __name__ == "__main__":
    unittest.main()

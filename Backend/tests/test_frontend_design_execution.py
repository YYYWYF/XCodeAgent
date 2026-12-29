"""验证已确认设计切片到真实前端工具权限和强制工程验收的执行链。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from langchain_core.messages import ToolMessage

from app.agents.frontend.execution_middleware import FrontendExecutionMiddleware
from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.file_backend import FILE_ACCESS, FrontendScopedFilesystemBackend
from app.agents.frontend.generator import _scoped_generation_prompt, generate_frontend_with_deep_agent
from app.agents.frontend.model_context import project_frontend_model_packet
from app.agents.frontend.task_packet import PAGE, SHARED, frontend_task_packet
from app.services.build_repair_planner import _repair_task
from app.services.engineering_acceptance import ensure_engineering_acceptance
from app.services.engineering_acceptance_verifier import verify_engineering_acceptance
from app.services.frontend_design_contracts import compile_design
from tests.frontend_design_fixtures import page_design_fields

ENTRY = "frontend/src/pages/Orders/index.tsx"
COMPONENT = "frontend/src/pages/Orders/components/Details/index.tsx"
DICTIONARY = "frontend/src/constants/orderStatus.ts"
MODULE = "frontend:shared:order-status"
PAGE_UNIT = "page:orders"


def _write(root, path, content):
    """写入临时工作区内的真实模块文件。"""
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")


def _task(design, unit, kind, suffix):
    """构造经确定性编译后任务所使用的当前正式字段。"""
    paths = [item["path"] for item in design["files"] if item["operation"] != "reuse"]
    name = f"{unit}::{suffix}"
    return ensure_engineering_acceptance({
        "id": name, "unit_id": unit, "task_type": "frontend.code", "owner": "frontend",
        "title": name, "description": "实现设计", "status": "pending",
        "target_files": paths, "allowed_paths": paths, "dependencies": [],
        "change_scope": [{"path": file["path"], "operation": file["operation"]} for file in design["files"]],
        "deliverables": [{"kind": kind, "id": name, "target_id": design["id"], "paths": paths}],
        "frontend_design": design,
    })


class FrontendDesignExecutionTests(unittest.TestCase):
    """覆盖两种职责、精确依赖以及未引用文件的 Repair。"""

    def setUp(self):
        """同一工作区包含页面入口、私有组件入口、公共常量。"""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        fields = page_design_fields(ENTRY, private=COMPONENT, dependency="order-status", dependency_path=DICTIONARY)
        fields.pop("Imports")
        shared = {"Files": f"| {DICTIONARY} | add | 状态常量 |", "Dependencies": "none",
                  "Contract": f"- 公开接口：`{DICTIONARY}` → `ORDER_STATUS` — 订单公共状态"}
        records = compile_design(self.root, {("Page", "orders"): fields, ("Shared Module", "order-status"): shared},
                                 page_ids=["orders"], page_api_keys={"orders": []}, api_keys=[])
        self.shared = _task(records[MODULE], MODULE, SHARED, "implementation")
        self.page = _task(records[PAGE_UNIT], PAGE_UNIT, PAGE, "page")
        self.page["dependencies"] = [self.shared["id"]]
        self.formal = {"artifact_type": "technical-plan", "pages": [{"pageId": "orders", "path": "/orders"}],
                       "page_implementation_contracts": [{"pageId": "orders", "requiredEndpointIds": []}],
                       "api_contracts": [], "entities": []}
        self.plan = {"task_registry": {self.shared["id"]: self.shared, self.page["id"]: self.page}}

    def _sources(self):
        """实现页面经相对路径引用私有组件，组件经别名复用字典。"""
        _write(self.root, ENTRY, "import Details from './components/Details'; export default Details;")
        _write(self.root, COMPONENT, "import { ORDER_STATUS } from '@/constants/orderStatus';\n"
                                    "export default function Details() { return <div>{ORDER_STATUS}</div>; }")
        _write(self.root, DICTIONARY, "export const ORDER_STATUS = 'ready';")

    def _verify(self, task):
        """走 Build 实际使用的确定性工程验证入口。"""
        return verify_engineering_acceptance(task=task, status="already_satisfied", code_change_set=None,
            workspace_root=str(self.root), authorization_checks_only=True, frontend_build_task_plan=self.plan)

    def test_reference_requires_unambiguous_source_evidence(self):
        """索引线索必须由实际源码证实，不凭过期符号、歧义或已废弃的导入增加依赖。"""
        from app.services.frontend_design_reuse import MissingSharedDependency, check_shared_references

        page = self.page["frontend_design"]
        page["shared_dependencies"] = []
        page["technical_decisions"] = "使用 `ORDER_STATUS`。"
        index = {DICTIONARY: ["ORDER_STATUS"]}
        _write(self.root, DICTIONARY, "export const OTHER = 1;")
        check_shared_references(self.root, page, index)
        _write(self.root, DICTIONARY, "export const ORDER_STATUS = 1;")
        for text in ("使用 `ORDER_STATUS`。", "使用ORDER_STATUS作为字典。", "引用 @/constants/orderStatus。"):
            page["technical_decisions"] = text
            with self.assertRaisesRegex(MissingSharedDependency, DICTIONARY):
                check_shared_references(self.root, page, index)
        page["technical_decisions"] = "使用ORDER_STATUS作为字典。"
        other = "frontend/src/constants/other.ts"
        _write(self.root, other, "export const ORDER_STATUS = 2;")
        index[other] = ["ORDER_STATUS"]
        check_shared_references(self.root, page, index)
        self._sources()
        page["technical_decisions"] = "引用 `@/constants/orderStatus`。"
        with self.assertRaisesRegex(MissingSharedDependency, DICTIONARY):
            check_shared_references(self.root, page, {})
        page["technical_decisions"] = "切换到页面本地的 `FILTER_OPTIONS`。"
        check_shared_references(self.root, page, index)

    def test_source_only_dependency_is_read_only_and_bound_to_verified_files(self):
        """无任务字典只读进入开发和业务验收，源码漂移后两条路径都须拒绝。"""
        from app.services.frontend_design_reuse import bind_source_proofs
        from app.services.frontend_design_verification import read_page_dependency_sources

        self._sources()
        shared = self.shared["frontend_design"]
        shared["files"][0]["operation"] = "reuse"
        self.plan["task_registry"].pop(self.shared["id"])
        self.page["dependencies"] = []
        slices = {MODULE: shared, PAGE_UNIT: self.page["frontend_design"]}
        _write(self.root, DICTIONARY, "export const OTHER = 'ready';")
        with self.assertRaisesRegex(ValueError, "设计导出缺失"):
            bind_source_proofs(self.root, slices, self.plan["task_registry"])
        self._sources()
        bind_source_proofs(self.root, slices, self.plan["task_registry"])
        packet = frontend_task_packet(self.formal, self.plan, self.page, workspace=str(self.root))
        scope = FrontendTaskExecutionScope(str(self.root), [packet])
        scope.step = 2
        scope.authorize("read_file", "/" + DICTIONARY)
        with self.assertRaises(ValueError):
            scope.authorize("edit_file", "/" + DICTIONARY)
        self.assertIn(DICTIONARY, read_page_dependency_sources(self.root, self.page, self.plan, {}, max_files=3))
        self.assertEqual(self._verify(self.page)[1], [])
        _write(self.root, DICTIONARY, "export const ORDER_STATUS = 'changed';")
        with self.assertRaisesRegex(ValueError, "源码已变化"):
            read_page_dependency_sources(self.root, self.page, self.plan, {}, max_files=3)
        with self.assertRaisesRegex(ValueError, "源码已变化"):
            frontend_task_packet(self.formal, self.plan, self.page, workspace=str(self.root))

    def test_page_canonical_entry_permissions_and_design_acceptance(self):
        """私有组件也用 index.tsx 时，真实入口与只读公共依赖仍可确定。"""
        self._sources()
        self.shared["status"] = "completed"
        packet = frontend_task_packet(self.formal, self.plan, self.page, workspace=str(self.root))
        self.assertEqual(packet["implementation_contract"]["page_entry"], "/" + ENTRY)
        scope = FrontendTaskExecutionScope(str(self.root), [packet])
        for step in range(1, 5):
            scope.step = step
            scope.authorize("read_file", "/" + DICTIONARY)
            with self.assertRaises(ValueError):
                scope.authorize("edit_file", "/" + DICTIONARY)
            with self.assertRaises(ValueError):
                scope.authorize("read_file", "/frontend/src/constants/other.ts")
        evidence, errors = self._verify(self.page)
        self.assertEqual(errors, [])
        self.assertIn("frontend_design_consistency", {item["kind"] for item in evidence})

    def test_absent_import_and_export_fail_with_exact_repair_contract(self):
        """存在的文件若未被使用，或公共导出丢失，平台阻断成功并保留定向权限。"""
        self._sources()
        self.shared["status"] = "already_satisfied"
        _write(self.root, ENTRY, "import Details from './components/Details'; export default function Orders() { return null; }")
        _, errors = self._verify(self.page)
        self.assertTrue(any("引用缺失" in error and COMPONENT in error for error in errors))
        repair = _repair_task(self.page, {"task_id": self.page["id"], "failure_category": "acceptance_verification_failed"},
                              {"failure_signature": "a" * 64})
        self.assertEqual(repair["frontend_design"], self.page["frontend_design"])
        self.assertEqual(repair["allowed_paths"], self.page["allowed_paths"])
        _write(self.root, DICTIONARY, "export const DIFFERENT = 'ready';")
        with self.assertRaisesRegex(ValueError, "ORDER_STATUS"):
            frontend_task_packet(self.formal, self.plan, self.page, workspace=str(self.root))

    def test_model_delegation_uses_only_verified_completed_direct_module(self):
        """沿正式设计、已完成 Task 与真实导出取证，保持正式 API 验收覆盖。"""
        fields = page_design_fields(ENTRY, dependency="order-status", dependency_path=DICTIONARY)
        fields.pop("Imports")
        shared = {"Files": f"| {DICTIONARY} | add | 公共订单查询 |", "Dependencies": "| api:orders-api:archive |",
                  "Contract": f"- 公开接口：`{DICTIONARY}` → `loadArchive` — 加载历史订单"}
        endpoint = ("orders-api", "archive")
        designs = compile_design(self.root, {("Page", "orders"): fields, ("Shared Module", "order-status"): shared},
                                 page_ids=["orders"], page_api_keys={"orders": [endpoint]}, api_keys=[endpoint])
        provider = _task(designs[MODULE], MODULE, SHARED, "implementation")
        page = _task(designs[PAGE_UNIT], PAGE_UNIT, PAGE, "page")
        page["dependencies"] = [provider["id"]]
        provider["status"] = "completed"
        build = {"task_registry": {provider["id"]: provider, page["id"]: page}}
        _write(self.root, DICTIONARY, "import { archive } from '@/apis/ordersApi'; export const loadArchive = () => archive();")
        self.formal["api_contracts"] = [{"id": "orders-api", "endpoints": [{"id": "archive"}]}]
        self.formal["page_implementation_contracts"][0]["requiredEndpointIds"] = ["archive"]
        packet = frontend_task_packet(self.formal, build, page, workspace=str(self.root))
        model = project_frontend_model_packet(packet)["implementation_contract"]
        self.assertEqual(packet["implementation_contract"]["api_contracts"][0]["endpoints"], [{"id": "archive"}])
        self.assertEqual(model["api_contracts"], [])
        self.assertEqual(model["delegated_api_dependencies"], [
            {"api_contract_id": "orders-api", "endpoint_id": "archive", "module_ids": ["order-status"]},
        ])
        self.assertEqual(model["page_implementation_contracts"][0]["requiredEndpointIds"], ["archive"])
        provider["status"] = "pending"
        with self.assertRaisesRegex(ValueError, "缺少已完成的公共模块依赖"):
            frontend_task_packet(self.formal, build, page, workspace=str(self.root))

    def test_page_checks_shared_export_then_reuses_read_coverage(self):
        """共享导出按冻结路径核对，同版本覆盖与变化后补读沿原账本记录。"""
        self._sources()
        self.shared["status"] = "completed"
        packet = frontend_task_packet(self.formal, self.plan, self.page, workspace=str(self.root))
        path = "/" + DICTIONARY
        self.assertEqual(packet["implementation_contract"]["design_read_paths"], [path])
        self.assertIn("Props/事件", packet["step_contracts"]["step_1"])
        self.assertIn("Hook 入参与返回", packet["step_contracts"]["step_1"])
        self.assertIn("复用已核对的公共接口", packet["step_contracts"]["step_3"])
        self.assertIn("公共模块的真实引用", packet["step_contracts"]["step_4"])

        trace = Mock()
        scope = FrontendTaskExecutionScope(str(self.root), [packet], trace)
        scope.activate_next_page()
        middleware = FrontendExecutionMiddleware(scope)
        request = SimpleNamespace(state={"messages": []}, tool_call={"id": "read-shared", "name": "read_file", "args": {"file_path": path}})

        def read(current_request):
            """保留文件当前正文并模拟现有工具的行号格式。"""
            content = (self.root / DICTIONARY).read_text(encoding="utf-8")
            return ToolMessage(content="     1\t" + content, tool_call_id=current_request.tool_call["id"])

        self.assertEqual(middleware.wrap_tool_call(request, read).status, "success")
        self.assertTrue(trace.call_args.kwargs["full_read"])
        for _ in range(2):
            scope.transition("advance_frontend_step", {"task_id": self.page["id"], "completion_evidence": "已核对"})
        self.assertEqual(scope.step, 3)
        self.assertEqual(middleware.wrap_tool_call(request, read).status, "success")
        self.assertEqual(trace.call_args.kwargs["duplicate_read_kind"], "exact")
        _write(self.root, DICTIONARY, "export const ORDER_STATUS = 'ready for review';")
        self.assertIn("ready for review", middleware.wrap_tool_call(request, read).content)
        self.assertEqual(trace.call_args.kwargs["duplicate_read_kind"], "new_revision")

    def test_shared_module_uses_lightweight_frontend_agent(self):
        """公共模块走受控 Agent，独占作用域且没有页面步骤控制和底层 service 权限。"""
        def invoke(*, scope, **kwargs):
            """模拟模型响应，保留真实任务分发、包、权限和结果协调。"""
            self.assertTrue(scope.active)
            self.assertEqual(scope.current["kind"], SHARED)
            self.assertEqual(scope.control_tools(), [])
            self.assertEqual(scope.writable(), {"/" + DICTIONARY: "add"})
            self.assertNotIn("/frontend/src/apis/service.ts", scope.readable())
            self.assertNotIn("/" + ENTRY, scope.readable())
            return json.dumps({"task_results": [{"task_id": self.shared["id"],
                "status": "completed", "summary": "公共模块已完成"}]})

        with patch("app.agents.frontend.generator._invoke_live_frontend_agent", side_effect=invoke) as live:
            results = generate_frontend_with_deep_agent(
                project_plan=self.formal, build_task_plan=self.plan, tasks=[self.shared], workspace=str(self.root),
            )
        live.assert_called_once()
        self.assertEqual(results[0]["status"], "completed")

    def test_satisfied_shared_module_keeps_source_and_contract(self):
        """沿轻量入口接受无改动结果，之后仍验证真实公共导出。"""
        self._sources()
        path = self.root / DICTIONARY
        original = path.read_bytes()

        def invoke(*, scope, **kwargs):
            """核对已激活的真实作用域及其模型执行指引。"""
            prompt = _scoped_generation_prompt(scope.packets)
            self.assertIn("平台已激活当前公共模块的任务级授权", prompt)
            self.assertIn("直接提交 already_satisfied", prompt)
            self.assertIn("change_request", prompt)
            self.assertIn("无需先读待创建文件", prompt)
            self.assertIn("真实缺失的必要依赖不得猜测接口", prompt)
            self.assertNotIn("begin_frontend_task", prompt)
            return json.dumps({"task_results": [{"task_id": self.shared["id"],
                "status": "already_satisfied", "summary": "现有导出符合公开契约"}]})

        with patch("app.agents.frontend.generator._invoke_live_frontend_agent", side_effect=invoke) as live:
            results = generate_frontend_with_deep_agent(
                project_plan=self.formal, build_task_plan=self.plan, tasks=[self.shared], workspace=str(self.root),
            )
        live.assert_called_once()
        self.assertEqual(results[0]["status"], "already_satisfied")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self._verify(self.shared)[1], [])

    def test_shared_create_and_incremental_edit_keep_existing_authorization(self):
        """真实文件工具允许正式创建及编辑，拒绝覆盖已有公共模块。"""
        packet = frontend_task_packet(self.formal, self.plan, self.shared, workspace=str(self.root))
        scope = FrontendTaskExecutionScope(str(self.root), [packet])
        backend = FrontendScopedFilesystemBackend(scope)
        path = "/" + DICTIONARY
        with scope.task_context():
            scope.authorize("write_file", path)
            token = FILE_ACCESS.set((scope, path))
            try:
                self.assertIsNone(backend.write(path, "export const ORDER_STATUS = 'ready';").error)
                with self.assertRaisesRegex(ValueError, "必须使用 edit_file"):
                    scope.authorize("write_file", path)
                scope.authorize("edit_file", path)
                self.assertIsNone(backend.edit(path, "'ready'", "'done'").error)
            finally:
                FILE_ACCESS.reset(token)
        self.assertEqual((self.root / DICTIONARY).read_text(encoding="utf-8"), "export const ORDER_STATUS = 'done';")
        self.assertEqual(self._verify(self.shared)[1], [])

    def test_undeclared_business_dependency_fails(self):
        """即使未声明的业务模块真实存在，也不允许引用或读取它。"""
        self._sources()
        _write(self.root, "frontend/src/constants/other.ts", "export const OTHER = true;")
        _write(self.root, COMPONENT,
               "import { ORDER_STATUS } from '@/constants/orderStatus';"
               "import { OTHER } from '@/constants/other';"
               "export default function Details() { return <div>{ORDER_STATUS}{OTHER}</div>; }")
        _, errors = self._verify(self.page)
        self.assertTrue(any("未声明业务模块" in error and "constants/other" in error for error in errors))

    def test_shared_internal_file_can_support_reexport_but_is_not_a_public_dependency(self):
        """公共重导出能读到内部实现，页面直接绕过公开接口仍会失败。"""
        self._sources()
        self.shared["status"] = "completed"
        private = "frontend/src/constants/orderStatusInternal.ts"
        self.page["frontend_design"]["shared_dependencies"][0]["paths"].append(private)
        self.shared["frontend_design"]["files"].append({"path": private, "operation": "add", "responsibility": "内部状态值"})
        _write(self.root, private, "export const STATUS = 'ready';")
        _write(self.root, DICTIONARY, "export { STATUS as ORDER_STATUS } from './orderStatusInternal';")
        self.assertEqual(self._verify(self.page)[1], [])
        _write(self.root, COMPONENT, "import { STATUS } from '@/constants/orderStatusInternal';\n"
               "export default function Details() { return <div>{STATUS}</div>; }")
        _, errors = self._verify(self.page)
        self.assertTrue(any("未声明业务模块" in error and private.removesuffix('.ts') in error for error in errors))
        self.assertTrue(any("引用缺失" in error and "order-status" in error for error in errors))

    def test_shared_module_cannot_call_template_http_client(self):
        """即使公共模块具有设计导出，也不能直接透过模板 HTTP 执行查询。"""
        _write(self.root, DICTIONARY, "import service from '@/apis/service';\n"
               "export const ORDER_STATUS = service.get('/orders');")
        _, errors = self._verify(self.shared)
        self.assertTrue(any("FE-NO-DIRECT-HTTP" in item for item in errors))

    def test_type_only_import_and_reexport_are_real_design_edges(self):
        """类型旁路、命名重导出和私有 Hook 均以真实 AST 边核对。"""
        from app.services.frontend_design_verification import read_design_source, verify_frontend_design

        hook = "frontend/src/pages/Orders/useOrderEditor.ts"
        types = "frontend/src/pages/Orders/editorTypes.ts"
        design = {**self.page["frontend_design"], "shared_dependencies": [],
                  "files": [{"path": path, "operation": "add", "responsibility": purpose} for path, purpose in
                            ((ENTRY, "持有标签页状态"), (COMPONENT, "管理表单"), (hook, "提交和异常"),
                             (types, "表单输入类型"))],
                  "required_imports": [{"from": source, "to": target} for source, target in
                                       ((ENTRY, COMPONENT), (COMPONENT, hook), (hook, types))]}
        _write(self.root, ENTRY, "export { default } from './components/Details';")
        _write(self.root, COMPONENT, "import { useOrderEditor } from '../../useOrderEditor';\n"
               "export default function Editor() { return <div>{useOrderEditor({name: 'order'})}</div>; }")
        _write(self.root, hook, "import type { Input } from './editorTypes';"
               "export function useOrderEditor(input: Input) { return input.name; }")
        _write(self.root, types, "export type Input = { name: string };")
        self.assertEqual(verify_frontend_design(design, lambda path: read_design_source(self.root, path)), [])

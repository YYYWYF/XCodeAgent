"""用同一份正式契约回归前后端 Build 强制路由验收。"""

from pathlib import Path
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.graph.subgraphs.build import _verify_business_results
from app.services.business_acceptance import compile_business_acceptance, compile_repair_business_acceptance
from app.services.page_development_request import page_development_inputs
from app.services.task_execution_preflight import execution_issues
from tests.test_business_acceptance import _formal_context, _task


CONTROLLER = "backend/src/main/java/RecordsController.java"
MODULE = "frontend/src/apis/recordsApi.ts"
CONFIG = "backend/src/main/resources/application.yml"
JAVA = """
@RestController
@RequestMapping(path="/records")
class RecordsController {
    private OrderService service;
    @GetMapping(produces="application/json")
    ResponseEntity<OrderResponse> list(@RequestParam String status) { return service.list(status); }
}
"""
TYPESCRIPT = """
import service from './service';
export function list(params: {status: string}): Promise<{id: string}> {
    return service.get('/api/records', {params});
}
"""


class BuildRouteContractTests(TestCase):
    """模拟任务独立完成、跳过修改和修复后重新验收。"""

    def setUp(self):
        """由正式编译器生成检查，保持技术规划与 API 设计分开传入。"""
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        context = _formal_context()
        plan = context["project_plan"]
        plan["api_contracts"][0]["endpoints"][0]["path"] = "/api/records"
        self.backend, self.frontend = compile_business_acceptance([
            _task("backend.endpoint_controller", path=CONTROLLER, owner="backend",
                  unit_id="backend:orders.list", target_id="orders.list"),
            _task("frontend.api_module", path=MODULE, owner="frontend",
                  unit_id="frontend:api-client", target_id="orders.list"),
        ], context)
        self.state = {"project_plan": plan, "build_context": {"endpoint_designs": context["endpoint_designs"]}}
        self.write(CONTROLLER, JAVA)
        self.write(MODULE, TYPESCRIPT)

    def write(self, path, text):
        """写入当前用例的独立工作区。"""
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def verify(self, task, enabled=False, status="completed"):
        """只切换通用自检开关，调用真实的 Build 验收入口。"""
        with patch("app.graph.subgraphs.build.dag_business_self_check_enabled", return_value=enabled):
            return _verify_business_results(self.state, [task], [{"task_id": task["id"], "status": status}],
                                            workspace_root=str(self.root))[0]

    def test_planning_rejects_the_same_invalid_route_before_code_generation(self):
        """前端请求和后端控制器在发布计划前都用正式路由与实际验收范围核对。"""
        for task in (self.frontend, self.backend):
            with self.subTest(owner=task["owner"]):
                project = {**self.state["project_plan"], "frontend_pages": []}
                self.assertFalse(execution_issues([task], project=project))
                invalid = deepcopy(task)
                invalid["business_acceptance_checks"][0]["expected"]["endpoints"][0]["path"] = "/wrong"
                issue, = execution_issues([invalid], project=project)
                self.assertIn("方法或路径", issue.message)
                self.assertEqual(issue.retry_unit_ids, (task["unit_id"],))
                invalid["business_acceptance_checks"] = []
                self.assertIn("缺少当前正式契约检查", execution_issues([invalid], project=project)[0].message)

    def test_planning_checks_actual_module_input_and_acceptance_limit(self):
        """路由正确也要保证开发时能取到对应设计，验收范围不能被静默截断。"""
        from app.services.business_acceptance_verifiers.common import MAX_FILES

        project = self.state["project_plan"]
        task = deepcopy(self.backend)
        task["unit_id"] = "backend:module:orders"
        task["source_refs"] = {"backend_stage": "controller", "endpoint_ids": ["orders.list"],
                               "target": {"api_contract_id": project["api_contracts"][0]["id"]}}
        issue, = execution_issues([task], project=project)
        self.assertIn("携带一个已确认 API 设计", issue.message)
        task["business_acceptance_checks"][0]["target_paths"] = [
            f"backend/src/main/java/Record{index}.java" for index in range(MAX_FILES + 1)
        ]
        issue, = execution_issues([task], project=project)
        self.assertIn("不能截断验收范围", issue.message)

    def test_planning_honors_frontend_boundary_and_backend_delivery_kind(self):
        """禁止在前端任务中越权写基础文件，也不能让 Java 业务只交 XML。"""
        frontend = deepcopy(self.frontend)
        frontend["allowed_paths"] = []
        self.assertIn("未获授权", execution_issues([frontend])[0].message)
        backend = _task("backend.application_service", path="backend/src/main/resources/mapper/Orders.xml",
                        owner="backend", unit_id="backend:module:orders", target_id="orders.list")
        self.assertIn("Java 源文件", execution_issues([backend])[0].message)
        backend["deliverables"][0]["kind"] = "backend.repository"
        self.assertFalse(execution_issues([backend]))

    def test_missing_prefix_blocks_until_repaired(self):
        """复现前端有 /api，后端缺少前缀，修复任务必须重新核对。"""
        repair = compile_repair_business_acceptance({**self.backend, "id": "repair", "kind": "repair"}, self.backend)
        for enabled in (False, True):
            for status in ("completed", "already_satisfied"):
                with self.subTest(enabled=enabled, status=status):
                    self.assertEqual(self.verify(self.frontend, enabled, status)["status"], status)
                    result = self.verify(self.backend, enabled, status)
                    self.assertEqual(result["scheduler_decision"]["action"], "repair", result)
                    self.assertIn("GET /api/records", result["failure_reason"])
                    self.assertIn("GET /records", result["failure_reason"])
        self.assertEqual(self.verify(repair)["status"], "failed")
        self.write(CONTROLLER, JAVA.replace('"/records"', '"/api/records"'))
        self.assertEqual(self.verify(repair)["status"], "completed")

    def test_context_and_mapping_are_composed_once(self):
        """两种配置写法都要组合类和方法路径，多拼一层也须阻断。"""
        for key in ("context-path", "contextPath"):
            self.write(CONFIG, f"server:\r\n  servlet:\r\n    {key}: /api/\r\n")
            for enabled in (False, True):
                self.assertEqual(self.verify(self.backend, enabled)["status"], "completed")
        self.write(CONTROLLER, JAVA.replace('"/records"', '"/api/records"'))
        self.assertIn("GET /api/api/records", self.verify(self.backend)["failure_reason"])
        self.write(CONFIG, "server: {}")
        source = JAVA.replace('"/records"', '"/api"').replace(
            '@GetMapping(produces="application/json")',
            '@RequestMapping(value="/records", method=RequestMethod.GET)')
        self.write(CONTROLLER, source)
        self.assertEqual(self.verify(self.backend)["status"], "completed")

    def test_wrong_method_requires_repair_on_either_side(self):
        """相同路径上的其他 HTTP 方法不能代替正式方法。"""
        self.write(CONTROLLER, JAVA.replace('"/records"', '"/api/records"').replace("GetMapping", "PostMapping"))
        self.write(MODULE, TYPESCRIPT.replace("service.get", "service.post"))
        for task in (self.frontend, self.backend):
            for enabled in (False, True):
                result = self.verify(task, enabled)
                self.assertEqual(result["scheduler_decision"]["action"], "repair")
                self.assertIn("POST /api/records", result["failure_reason"])

    def test_only_unambiguous_static_mappings_count(self):
        """注解的非路径参数不能冒充路径，多个处理器也不能证明唯一映射。"""
        source = JAVA.replace('"/records"', '"/api/records"')
        self.write(CONTROLLER, source.replace(
            '@GetMapping(produces="application/json")',
            '@RequestMapping(method={RequestMethod.POST, RequestMethod.GET})'))
        self.assertEqual(self.verify(self.backend)["status"], "completed")
        self.write(CONTROLLER, source.replace('"/api/records"', '"/other", name="/api/records"'))
        self.assertEqual(self.verify(self.backend)["status"], "failed")
        self.write(CONTROLLER, source + source.replace("RecordsController", "SecondController"))
        self.assertIn("重复声明", self.verify(self.backend)["failure_reason"])

    def test_unverified_frontend_calls_only_warn(self):
        """动态地址、动态方法和内部函数转调保留未核实证据，任务无需修复。"""
        delegated = TYPESCRIPT.replace("export function list", "function query")
        for source in (
            TYPESCRIPT.replace("'/api/records'", "resolveUrl(params)"),
            TYPESCRIPT.replace("'/api/records'", "`${baseUrl}/records`"),
            TYPESCRIPT.replace("service.get", "service[verb]"),
            delegated + "export const list = (params: {status: string}) => query(params);",
        ):
            self.write(MODULE, source)
            for enabled in (False, True):
                for status in ("completed", "already_satisfied"):
                    with self.subTest(source=source, enabled=enabled, status=status):
                        result = self.verify(self.frontend, enabled, status)
                        self.assertEqual(result["status"], status)
                        self.assertEqual(result["acceptance_status"]["business"], "warning")
                        self.assertEqual(result["scheduler_decision"]["action"], "complete")
                        item, = result["business_acceptance_evidence"]
                        self.assertEqual(item["facts"]["reason_code"], "verifier_unsupported_syntax")
                        self.assertFalse(item["facts"]["routes_verified"])
                        self.assertEqual(item["facts"]["endpoint_exports"], [])

    def test_only_known_ast_limitations_are_advisory(self):
        """无法解析的 AST 仅告警，检查器故障和缺失文件仍阻断。"""
        from app.services.business_acceptance_verifiers.typescript_ast import TypeScriptAstError

        parser = "app.services.business_acceptance_verifiers.typescript_inspection.inspect_typescript_sources"
        with patch(parser, side_effect=TypeScriptAstError("unsupported")):
            self.assertEqual(self.verify(self.frontend)["acceptance_status"]["business"], "warning")
        with patch(parser, side_effect=RuntimeError("internal error")):
            self.assertEqual(self.verify(self.frontend)["failure_category"], "business_acceptance_blocked")
        self.frontend["business_acceptance_checks"][0]["target_paths"] = ["frontend/src/apis/missing.ts"]
        result = self.verify(self.frontend)
        self.assertEqual(result["failure_category"], "business_acceptance_blocked")
        self.assertIn("目标文件不存在", result["failure_reason"])

    def test_unverified_url_does_not_hide_known_errors(self):
        """未知地址不能掩盖明确的错误方法、错误路径、绕过公共服务或未导出的调用。"""
        dynamic = TYPESCRIPT.replace("'/api/records'", "resolveUrl(params)")
        for source in (
            dynamic.replace("service.get", "service.post"),
            TYPESCRIPT.replace("service.get", "service[verb]").replace("/api/records", "/wrong"),
            TYPESCRIPT.replace("service.get", "service['post']"),
            TYPESCRIPT.replace("service.get('/api/records', {params})", "service.get()"),
            dynamic + "export const extra = () => service.get('/wrong');",
            dynamic + "export const extra = () => fetch('/api/records');",
            dynamic + "function save() { return service.post('/api/records'); } export const extra = () => save();",
            TYPESCRIPT.replace("export function list", "function hidden") + "export const list = () => [];",
        ):
            with self.subTest(source=source):
                self.write(MODULE, source)
                result = self.verify(self.frontend)
                self.assertEqual(result["failure_category"], "business_acceptance_failed")
                self.assertEqual(result["scheduler_decision"]["action"], "repair")

    def test_risk_check_post_must_be_present_even_with_dynamic_list(self):
        """同一路径的查询无法代替新增，动态查询也不能让缺失的 POST 自动放行。"""
        path = "frontend/src/apis/riskCheckApi.ts"
        endpoints = [{"id": f"riskCheck.{key}", "method": method, "path": "/api/risk-checks" + suffix}
                     for key, method, suffix in (("list", "GET", ""), ("create", "POST", ""),
                                                 ("update", "PUT", "/{id}"), ("delete", "DELETE", "/{id}"))]
        plan = {"api_contracts": [{"id": "riskCheck", "endpoints": endpoints}]}
        self.state = {"project_plan": plan}
        task = _task("frontend.api_module", path=path, owner="frontend", unit_id="frontend:api-client")
        ids = [item["id"] for item in endpoints]
        task["source_refs"] = {"api_contract_ids": ["riskCheck"], "endpoint_ids": ids}
        task["deliverables"] = [{**task["deliverables"][0], "id": key, "target_id": key} for key in ids]
        task, = compile_business_acceptance([task], {"project_plan": plan, "endpoint_ids": ids})
        source = """
        import service from './service';
        export const getRiskCheckList = () => service.get(resolveUrl());
        export const updateRiskCheck = (id: number, data: object) => service.put(`/api/risk-checks/${id}`, data);
        export const deleteRiskCheck = (id: number) => service.delete(`/api/risk-checks/${id}`);
        """
        self.write(path, source)
        result = self.verify(task)
        self.assertIn("POST /api/risk-checks", result["failure_reason"])
        self.assertNotIn("GET /api/risk-checks", result["failure_reason"])
        self.assertEqual(result["scheduler_decision"]["action"], "repair")
        self.write(path, source + "export const createRiskCheck = (data: object) => service.post('/api/risk-checks', data);")
        self.assertEqual(self.verify(task)["acceptance_status"]["business"], "warning")

    def test_unverifiable_contract_cannot_complete(self):
        """缺少正式证据、篡改预期或配置前缀无法确定都不能当作通过。"""
        self.write(CONFIG, "server:\n  servlet:\n    context-path: ${PREFIX}")
        self.assertEqual(self.verify(self.backend)["failure_category"], "business_acceptance_blocked")
        self.write(CONFIG, "server: {}")
        for task in (self.backend, self.frontend):
            for checks in ([], [{**task["business_acceptance_checks"][0], "expected": {"endpoints": []}}]):
                result = self.verify({**task, "business_acceptance_checks": checks})
                self.assertEqual(result["failure_category"], "business_acceptance_blocked")
            task["business_acceptance_checks"][0]["expected"]["endpoints"][0]["path"] = "/records"
            self.assertEqual(self.verify(task)["failure_category"], "business_acceptance_blocked")

    def test_controller_business_checks_remain_optional(self):
        """方法和路径正确时，Service 委托检查仍遵守开关。"""
        self.write(CONTROLLER, JAVA.replace('"/records"', '"/api/records"').replace("service.list(status)", "null"))
        self.assertEqual(self.verify(self.backend)["status"], "completed")
        self.assertIn("ApplicationService", self.verify(self.backend, True)["failure_reason"])

    def test_file_reentry_rebuilds_formal_sources_before_controller_acceptance(self):
        """页面和接口的新 Run 必须携带当前设计，仍阻断设计缺失及哈希变化。"""
        plan = deepcopy(self.state["project_plan"])
        plan.pop("executable_details", None)
        current = {"project_plan": plan, "build_context": deepcopy(self.state["build_context"])}
        self.write(CONTROLLER, JAVA.replace('"/records"', '"/api/records"'))
        # 复现原故障：任务合同仍有来源哈希，新 Run 的技术规划没有设计正文。
        self.state = {"project_plan": plan}
        self.assertEqual(self.verify(self.backend)["failure_category"], "business_acceptance_blocked")
        for target in ({"pageId": "orders"}, {"apiContractId": "orders-api", "endpointId": "orders.list"}):
            for action in ("continue_build", "retry_task", "retry_failed_tasks"):
                with (
                    self.subTest(target=target, action=action),
                    patch("app.workspace.plan_documents.load_project_plan_json",
                          return_value={"pages": [{"pageId": "orders"}]}),
                    patch("app.services.endpoint_artifact_overview.current_endpoint"),
                    patch("app.services.page_development_request.load_application_lifecycle", return_value=None),
                    patch("app.services.page_development_request.is_frontend_only_workspace", return_value=False),
                    patch("app.services.page_development_request.page_development_flow",
                          return_value={"action": "continue_build"}),
                    patch("app.services.page_development_request.page_build_record",
                          return_value=({"execution_run_id": "source", "progress": {}}, {})),
                    patch("app.services.page_development_request.load_confirmed_build_task_plan", return_value={}),
                    patch("app.services.build_task_retry_queue.resolve_task_retry_ids", return_value={"retry"}),
                    patch("app.services.page_development_request.resolve_confirmation_context",
                          return_value=current) as resolve,
                ):
                    request = {**target, "action": action}
                    if action != "continue_build":
                        request["sourceRunId"] = "source"
                    if action == "retry_task":
                        request["taskId"] = "retry"
                    node, values = page_development_inputs(str(self.root), request)
                    self.assertEqual(node, "build")
                    scope = ({"type": "page", "targetId": "orders"} if "pageId" in target else
                             {"type": "endpoint", "targetId": "orders.list", "apiContractId": "orders-api"})
                    resolve.assert_called_once_with(self.root.resolve(), scope)
                    self.state = values
                    self.assertEqual(self.verify(self.backend)["status"], "completed")
        for designs in ([], [{**current["build_context"]["endpoint_designs"][0], "implementationDescription": "新版本"}]):
            self.state = {**current, "build_context": {"endpoint_designs": designs}}
            self.assertEqual(self.verify(self.backend)["failure_category"], "business_acceptance_blocked")

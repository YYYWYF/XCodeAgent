"""用同一份正式契约回归前后端 Build 强制路由验收。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.graph.subgraphs.build import _verify_business_results
from app.services.business_acceptance import compile_business_acceptance, compile_repair_business_acceptance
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

    def test_unverified_frontend_url_blocks_even_when_self_check_is_disabled(self):
        """未知计算表达式不能被当作普通的参数推断告警。"""
        self.write(MODULE, TYPESCRIPT.replace("'/api/records'", "resolveUrl(params)"))
        self.assertEqual(self.verify(self.frontend)["failure_category"], "business_acceptance_blocked")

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

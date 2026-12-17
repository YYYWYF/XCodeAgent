"""验证设计输入、引用权限和原重试反馈使用同一份正式路径事实。"""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.graph.nodes.task_planning_adapter import _assemble_planning_context
from app.services.frontend_design_contracts import api_dependency_paths, compile_design
from app.services.frontend_implementation_design import prepare_frontend_design
from app.workspace.frontend_design_documents import parse_design, render_design
from tests.dag_planning_baseline_fixtures import execution_scope
from tests.frontend_design_fixtures import page_design_fields
from tests.test_async_workflow_planning_adapter import PlanningAdapterFixture
from tests.test_build_task_reuse_workspace import _ready_template

PAGE = "employee_list_page"
ENTRY = "frontend/src/pages/EmployeeListPage/index.tsx"
DEPENDENCY = "api:employee:employee.list"
API = "frontend/src/apis/employeeApi.ts"


class FrontendDesignReferenceTests(unittest.TestCase):
    """对正确路径、越权边及依赖缺项分别验证，不通过改写输入绕过权限。"""

    def _compile(self, directory, fields):
        """使用正式页面及 Endpoint 身份调用生产编译器。"""
        return compile_design(directory, {("Page", PAGE): fields}, page_ids=[PAGE],
                              known_pages=[PAGE], api_keys=[("employee", "employee.list")])

    def test_planned_api_file_is_allowed_without_existing_source(self):
        """正式 API 由后续任务生成时，只需路径与已声明依赖一致。"""
        self.assertEqual(api_dependency_paths([("employee", "employee.list")]), {DEPENDENCY: API})
        with TemporaryDirectory() as directory:
            self.assertFalse((Path(directory) / API).exists())
            fields = page_design_fields(ENTRY, dependency=DEPENDENCY, dependency_path=API)
            result = self._compile(directory, fields)
            self.assertEqual(result["page:" + PAGE]["api_dependencies"], [{"identity": DEPENDENCY, "path": API}])

    def test_invalid_edges_report_exact_reason_and_allowed_paths(self):
        """错误 API、第三方包、错误来源、自引用和未声明依赖继续拒绝。"""
        baseline = page_design_fields(ENTRY, dependency=DEPENDENCY, dependency_path=API)
        cases = [
            (ENTRY, "frontend/src/apis/employee.ts", DEPENDENCY, "目标不属于"),
            (ENTRY, "ahooks", DEPENDENCY, "目标不属于"),
            ("frontend/src/pages/Other/index.tsx", API, DEPENDENCY, "来源未在"),
            (ENTRY, ENTRY, DEPENDENCY, "自引用"),
            (ENTRY, API, None, "目标不属于"),
            (ENTRY, "frontend/src/components/Unrelated.tsx", DEPENDENCY, "目标不属于"),
        ]
        with TemporaryDirectory() as directory:
            for source, target, dependency, reason in cases:
                fields = deepcopy(baseline)
                fields["Imports"] = f"| {source} | {target} |"
                fields["Dependencies"] = f"| {dependency} |" if dependency else "none"
                with self.subTest(target=target, source=source):
                    with self.assertRaises(ValueError) as raised:
                        self._compile(directory, fields)
                    message = str(raised.exception)
                    for detail in (source, target, reason, "允许来源", "允许目标"):
                        self.assertIn(detail, message)
                    self.assertEqual(fields["Imports"], f"| {source} | {target} |")
                    if dependency:
                        self.assertIn(API, message)

    def test_missing_and_unknown_dependencies_name_the_evidence(self):
        """缺失引用明确给出 API 身份及路径，未知依赖不进入允许集合。"""
        with TemporaryDirectory() as directory:
            fields = page_design_fields(ENTRY, dependency=DEPENDENCY)
            with self.assertRaises(ValueError) as raised:
                self._compile(directory, fields)
            for detail in ("未连通 API", DEPENDENCY, API):
                self.assertIn(detail, str(raised.exception))
            fields["Dependencies"] = "| api:employee:employee.delete |"
            with self.assertRaises(ValueError) as raised:
                self._compile(directory, fields)
            self.assertIn("api:employee:employee.delete", str(raised.exception))
            self.assertIn(DEPENDENCY, str(raised.exception))


class FrontendDesignReferenceServiceTests(PlanningAdapterFixture):
    """通过原服务验证精确事实首次注入与失败反馈的闭环。"""

    async def test_retry_rejects_unknown_api_and_freezes_formal_mapping(self):
        """未授权 API 进入原反馈；漏写的正式 API 由平台补齐且不冒用模型指纹。"""
        _ready_template(self.workspace)
        context = _assemble_planning_context(self._state(execution_scope()))
        calls = []

        async def respond(messages, **kwargs):
            """模拟模型读取平台路径和具体反馈后生成同一页面的有效设计。"""
            data = json.loads(messages[-1].content)
            calls.append(data)
            page_id, page = next(iter(data["pages"].items()))
            endpoint_id = page["contract"]["requiredEndpointIds"][0]
            contract = next(item for item in data["apiContracts"] if item["endpoint"]["id"] == endpoint_id)
            dependency = f"api:{contract['apiContractId']}:{endpoint_id}"
            expected = api_dependency_paths([(contract["apiContractId"], endpoint_id)])[dependency]
            self.assertEqual(data["apiDependencyPaths"][dependency], expected)
            self.assertIn("不生成 Imports、Exports", messages[0].content)
            if len(calls) == 2:
                self.assertIn("页面契约以外的 API", data["validationFeedback"])
            fields = page_design_fields(page["entry"], dependency="api:unknown:missing" if len(calls) == 1 else None)
            fields.pop("Imports")
            fields["Input Fingerprint"] = "fake-model-fingerprint"
            return SimpleNamespace(content=render_design({("Page", page_id): fields}))

        model = AsyncMock()
        model.ainvoke.side_effect = respond
        with patch("app.services.frontend_implementation_design.create_chat_model", return_value=model):
            result = await prepare_frontend_design(context, None, self.policy)
        self.assertEqual(model.ainvoke.await_count, 2)
        self.assertEqual(calls[0]["validationFeedback"], "")
        design = result.slices["page:orders"]
        self.assertTrue(design["api_dependencies"])
        self.assertEqual(design["required_imports"], [])
        self.assertTrue(all(item["identity"] in parse_design(result.markdown)[("Page", "orders")]["Dependencies"]
                            for item in design["api_dependencies"]))
        self.assertNotIn("fake-model-fingerprint", result.markdown)

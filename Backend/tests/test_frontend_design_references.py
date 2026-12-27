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
API_KEY = ("employee", "employee.list")


class FrontendDesignReferenceTests(unittest.TestCase):
    """对正确路径、越权边及依赖缺项分别验证，不通过改写输入绕过权限。"""

    def _compile(self, directory, fields, *, formal=(API_KEY,)):
        """使用正式页面及 Endpoint 身份调用生产编译器。"""
        return compile_design(directory, {("Page", PAGE): fields}, page_ids=[PAGE],
                              api_keys=[API_KEY], page_api_keys={PAGE: formal})

    def test_planned_api_file_is_allowed_without_existing_source(self):
        """正式 API 由后续任务生成时，只需路径与已声明依赖一致。"""
        self.assertEqual(api_dependency_paths([("employee", "employee.list")]), {DEPENDENCY: API})
        with TemporaryDirectory() as directory:
            self.assertFalse((Path(directory) / API).exists())
            fields = page_design_fields(ENTRY)
            fields["Imports"] = f"| {ENTRY} | {API} |"
            result = self._compile(directory, fields)
            self.assertEqual(result["page:" + PAGE]["api_dependencies"], [{"identity": DEPENDENCY, "path": API}])

    def test_invalid_edges_report_exact_reason_and_allowed_paths(self):
        """错误 API、第三方包、错误来源、自引用和未声明依赖继续拒绝。"""
        baseline = page_design_fields(ENTRY)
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
                with self.subTest(target=target, source=source):
                    with self.assertRaises(ValueError) as raised:
                        self._compile(directory, fields, formal=(API_KEY,) if dependency else ())
                    message = str(raised.exception)
                    for detail in (source, target, reason, "允许来源", "允许目标"):
                        self.assertIn(detail, message)
                    self.assertEqual(fields["Imports"], f"| {source} | {target} |")
                    if dependency:
                        self.assertIn(API, message)

    def test_missing_and_unknown_dependencies_name_the_evidence(self):
        """缺失引用明确给出 API 身份及路径，未知依赖不进入允许集合。"""
        with TemporaryDirectory() as directory:
            fields = page_design_fields(ENTRY)
            with self.assertRaises(ValueError) as raised:
                self._compile(directory, fields)
            for detail in ("未连通 API", DEPENDENCY, API):
                self.assertIn(detail, str(raised.exception))
            fields["Dependencies"] = "| api:employee:employee.delete |"
            with self.assertRaises(ValueError) as raised:
                self._compile(directory, fields)
            self.assertIn("api:employee:employee.delete", str(raised.exception))
            self.assertIn("正式契约", str(raised.exception))

    def test_direct_api_excludes_transitive_hooks_and_respects_empty_mapping(self):
        """多层模块承担的 API 不再分配给页面，空关联也不会引入同轮其他接口。"""
        details = ("employee", "employee.detail")
        api_keys = [API_KEY, details]
        page = page_design_fields(ENTRY, dependency="employee-view")
        del page["Imports"]
        sections = {
            ("Page", PAGE): page,
            ("Page", "empty"): {
                key: value for key, value in page_design_fields("frontend/src/pages/Empty/index.tsx").items()
                if key not in {"Imports", "Dependencies"}
            },
            ("Shared Module", "employee-view"): {
                "Files": "| frontend/src/components/EmployeeView.tsx | add | 人员视图 |",
                "Dependencies": "| employee-query |",
                "Contract": "- 公开接口：`frontend/src/components/EmployeeView.tsx` → `EmployeeView`",
            },
            ("Shared Module", "employee-query"): {
                "Files": "| frontend/src/hooks/useEmployees.ts | add | 人员查询 |",
                "Dependencies": f"| {DEPENDENCY} |",
                "Contract": "- 公开接口：`frontend/src/hooks/useEmployees.ts` → `useEmployees`",
            },
        }
        kwargs = dict(page_ids=[PAGE, "empty"], api_keys=api_keys, page_api_keys={PAGE: api_keys, "empty": []})
        with TemporaryDirectory() as directory:
            slices = compile_design(directory, sections, **kwargs)
            self.assertEqual(slices, compile_design(directory, parse_design(render_design(sections)), **kwargs))
            self.assertEqual(slices[f"page:{PAGE}"]["api_dependencies"], [{"identity": "api:employee:employee.detail", "path": API}])
            self.assertEqual(slices["frontend:shared:employee-query"]["api_dependencies"], [{"identity": DEPENDENCY, "path": API}])
            self.assertEqual(slices["page:empty"]["api_dependencies"], [])
            with self.assertRaisesRegex(ValueError, "正式页面 API 映射缺失"):
                compile_design(directory, sections, **(kwargs | {"page_api_keys": {PAGE: api_keys}}))
            with self.assertRaisesRegex(ValueError, "正式 API 契约冲突"):
                compile_design(directory, sections, **(kwargs | {"api_keys": [API_KEY]}))
            sections["Page", "empty"]["Dependencies"] = "| employee-view |"
            with self.assertRaisesRegex(ValueError, "empty.*正式页面契约以外的 API"):
                compile_design(directory, sections, **(kwargs | {"page_ids": [PAGE]}))
            sections["Shared Module", "employee-query"]["Dependencies"] = "| api:employee:deleted |"
            with self.assertRaisesRegex(ValueError, "正式范围以外的 API"):
                compile_design(directory, sections, **kwargs)


class FrontendDesignReferenceServiceTests(PlanningAdapterFixture):
    """通过原服务验证精确事实首次注入与失败反馈的闭环。"""

    async def test_retry_rejects_unknown_api_and_freezes_formal_mapping(self):
        """越权引用仍重试，重复声明的正式 API 自动归一，最终仅采用平台分配的依赖和指纹。"""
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
                self.assertIn("Dependencies 仅可声明公共模块", data["validationFeedback"])
            fields = page_design_fields(page["entry"], dependency="api:unknown:missing" if len(calls) == 1 else dependency)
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
        self.assertEqual(parse_design(result.markdown)[("Page", "orders")]["Dependencies"], "none")
        self.assertNotIn("### 依赖", result.markdown)
        self.assertNotIn("fake-model-fingerprint", result.markdown)

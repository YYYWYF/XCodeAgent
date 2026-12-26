"""映射缺项只阻断前置步骤，明确重新检测不得启动任务生成或改写开发成果。"""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes.page_artifacts import page_artifacts_router
from app.services.api_design import confirm_api_design, endpoint_field_nodes, load_confirmed_endpoint_designs
from app.services.application_lifecycle import load_application_lifecycle, write_application_lifecycle
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.workspace.endpoint_design_documents import endpoint_design_path
from tests import test_page_artifacts


class MappingPrerequisiteOverviewTests(unittest.TestCase):
    """使用真实映射校验与项目文件，隔离模型、数据库及用户工程。"""

    def setUp(self):
        """在现有概览夹具里确认完整映射，再模拟当前映射遗漏响应字段。"""
        self.fixture = test_page_artifacts.PageArtifactTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        plan = self.fixture.technical
        contract = plan["api_contracts"][0]
        contract["endpoints"][0]["response_schema_ref"] = "Order"
        contract["schemas"] = {"Order": {"type": "object", "properties": {
            "id": {"type": "integer"}, "memberName": {"type": "string"}}}}
        self.fixture.save_technical()
        fields = endpoint_field_nodes(contract, contract["endpoints"][0])
        self.design = confirm_api_design(self.root, plan, {
            "action": "confirm", "apiContractId": "api", "endpointId": "api.list", "draft": {
                "fieldMappings": [{"endpointField": {key: value for key, value in field.items()
                                                       if key not in {"id", "nodeType"}},
                                   "mappingType": "business_description", "businessDescription": "返回订单字段。"}
                                  for field in fields]}})["design"]
        self.path = endpoint_design_path(self.root, "api", "api.list")
        incomplete = deepcopy(self.design)
        incomplete["fieldMappings"] = incomplete["fieldMappings"][:1]
        self.path.write_text(json.dumps(incomplete, ensure_ascii=False), encoding="utf-8")
        self.fixture.plan["build_execution_scope"] = {"type": "page", "targetId": "orders"}
        self.fixture.save_tasks()
        lifecycle = load_application_lifecycle(self.root)
        lifecycle.development_artifacts.pages["orders"].prerequisite_status = "passed"
        write_application_lifecycle(self.root, lifecycle)
        app = FastAPI()
        app.include_router(page_artifacts_router)
        self.client = TestClient(app)

    def _files(self):
        """按原始字节记录文件，验证展示和检测都不触碰原计划与源码。"""
        return {path.resolve(): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def _validate_context(self, *_args, **_kwargs):
        """任务输入加载仍执行真实的正式映射校验，不用错误文字模拟字段缺项。"""
        load_confirmed_endpoint_designs(self.root, self.fixture.technical, ["api.list"])
        return {"project_plan": self.fixture.technical, "build_context": {}}

    def _request(self, action, target):
        """通过完整 AG-UI 路由提交明确动作，并验证成功或业务失败均正常结束。"""
        response = self.client.post("/page-artifacts/run", json={"threadId": "view", "runId": "check",
            "forwardedProps": {"pageArtifact": {"workspaceRoot": str(self.root), "action": action, **target}}})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        for kind in ("TEXT_MESSAGE_START", "TEXT_MESSAGE_END", "CUSTOM", "STATE_SNAPSHOT"):
            self.assertIn(kind, [event["type"] for event in events])
        return events[-1]["result"]["pageArtifact"]

    def test_outline_reads_all_targets_once_without_writes_or_selection(self):
        """目录动作只扫描一次执行记录，单个目标前置受阻不能影响其他接口或页面。"""
        from app.services.stage_execution_artifacts import _result_candidates
        lifecycle = load_application_lifecycle(self.root)
        lifecycle.development_artifacts.endpoints["api"]["api.list"].prerequisite_status = "failed"
        write_application_lifecycle(self.root, lifecycle)
        before = self._files()
        with patch("app.services.page_development_files.resolve_confirmation_context", side_effect=self._validate_context), \
                patch("app.services.page_development_files._result_candidates", wraps=_result_candidates) as scan:
            result = self._request("outline", {})
            self.assertEqual(result["status"], "completed", result)
            scan.assert_called_once()
        self.assertEqual([(item["target"], item["flow"]["status"]) for item in result["items"]], [
            ({"pageId": "orders"}, "blocked"),
            ({"pageId": "other"}, "pending"),
            ({"apiContractId": "api", "endpointId": "api.list"}, "failed"),
        ])
        self.assertEqual(self._request("outline", {"pageId": "orders"})["status"], "failed")
        self.assertEqual(before, self._files())

    def test_mapping_mismatch_returns_to_prerequisites_for_page_and_endpoint_without_writes(self):
        """页面与接口使用同一缺项投影，保留原检查事实、任务和全部文件。"""
        with patch("app.services.page_development_files.resolve_confirmation_context", side_effect=self._validate_context):
            for scope, read in (({"type": "page", "targetId": "orders"}, self.fixture.overview),
                                ({"type": "endpoint", "targetId": "api.list", "apiContractId": "api"},
                                 lambda: endpoint_artifact_overview(str(self.root), "api", "api.list"))):
                self.fixture.plan["build_execution_scope"] = scope
                self.fixture.save_tasks()
                before = self._files()
                result = read()
                self.assertEqual(result["flow"], {"stage": "prerequisites", "status": "blocked", "action": "generate"})
                self.assertNotIn("flow", result["issues"])
                self.assertEqual(result["prerequisites"]["designs"][0]["status"], "stale")
                self.assertIn("memberName", result["prerequisites"]["designs"][0]["reason"])
                self.assertEqual(before, self._files())
            self.assertTrue(self.fixture.overview()["tasks"])

    def test_explicit_detection_only_changes_check_result_and_retains_plan(self):
        """缺项检测失败归回前置步骤；补齐再检测通过，只更新检查结论且不生成或确认任务。"""
        before = self._files()
        with patch("app.services.page_development_files.resolve_confirmation_context", side_effect=self._validate_context):
            result = self._request("check_prerequisites", {"pageId": "orders"})
            self.assertEqual(result["overview"]["flow"]["stage"], "prerequisites")
        self.assertEqual(load_application_lifecycle(self.root).development_artifacts.pages["orders"].prerequisite_status, "blocked")
        self.path.write_text(json.dumps(self.design, ensure_ascii=False), encoding="utf-8")
        with patch("app.services.page_development_files.page_plan_covers_current_input", return_value=False):
            result = self._request("check_prerequisites", {"pageId": "orders"})
        self.assertEqual(result["overview"]["flow"]["status"], "needs_regeneration")
        self.assertEqual(load_application_lifecycle(self.root).development_artifacts.pages["orders"].prerequisite_status, "passed")
        after = self._files()
        changed = {path for path in before if before[path] != after[path]}
        self.assertEqual(changed, {self.path.resolve(), (self.fixture.meta / "application-lifecycle.json").resolve()})
        self.assertEqual(set(before), set(after))

    def test_real_read_error_is_not_misclassified_as_mapping_problem(self):
        """读取故障继续明确报错，不能把所有异常都转换成配置缺项。"""
        with patch("app.services.page_development_files.page_development_flow", side_effect=OSError("真实读取故障")):
            result = self.fixture.overview()
        self.assertEqual(result["issues"]["flow"], "真实读取故障")
        self.assertNotIn("prerequisites", result)

    def test_detection_rejects_busy_workspace_without_writing(self):
        """应用正在执行任务时拒绝检测提交，保持已有状态和文件。"""
        before = self._files()
        with patch("app.protocols.workflow.run_control.workflow_run_registry.workspace_active_runs", return_value=["running"]):
            result = self._request("check_prerequisites", {"apiContractId": "api", "endpointId": "api.list"})
        self.assertEqual(result["status"], "failed")
        self.assertEqual(before, self._files())

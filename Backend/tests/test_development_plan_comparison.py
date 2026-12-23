"""同一迭代多次确认正式规划，按页面与接口分别核对最近完成版本。"""

from copy import deepcopy

from app.services.application_lifecycle import start_workbench_execution
from app.services.completed_development_analysis import analyze_completed_development
from app.services.development_artifacts import (
    complete_initial_development, read_confirmed_technical_plan, refresh_development_artifacts,
    test_entry_gate as gate,
)
from app.services.development_change_snapshot import write_change_snapshot
from app.workspace.prd_documents import compile_prd, persist_prd, read_prd
from tests.test_page_api_completion import PageApiWorkspace
from tests.test_technical_plan_whole import TODO_PRD


class DevelopmentPlanComparisonTests(PageApiWorkspace):
    """通过真实页面构建完成路径登记两个接口，第三个接口仍未开始。"""

    def setUp(self):
        """同一契约不同接口使用不同类型，页面分步动作仅依赖查询。"""
        super().setUp()
        self.product = read_prd(self.workspace / ".devagentstudio").plan
        self.plan = read_confirmed_technical_plan(self.workspace)
        self.contract = self.plan["api_contracts"][0]
        self.contract["schemas"] = {
            "List": {"type": "array", "items": {"$ref": "#/schemas/Row"}},
            "Row": {"type": "object", "properties": {"title": {"type": "string"}}},
            "Result": {"type": "boolean", "description": "操作结果"},
        }
        self.endpoints = {item["id"]: item for item in self.contract["endpoints"]}
        self.endpoints["get"]["response_schema_ref"] = "List"
        self.endpoints["save"]["response_schema_ref"] = "Result"
        self.plan["pages"][0]["references"] = {"action_implementations": [
            {"actionId": "view", "stepBindings": [{"stepId": "read", "endpointId": "get"}]}
        ]}
        self.confirm("first")
        self.start_page()
        self.done = complete_initial_development(self.workspace, run_id="run", build_state=self.build_state())
        self.assertEqual(gate(self.done).completed, 3)

    def confirm(self, change_id):
        """只提交本次规划并按正式工作台路径读取状态。"""
        snapshot = write_change_snapshot(self.workspace, technical_plan=self.plan,
                                         product_plan=self.product, change_id=change_id)
        return snapshot, refresh_development_artifacts(self.workspace)

    def test_same_content_and_unrelated_changes(self):
        """审阅标记、顺序、说明和未依赖接口改变，不重置已完成的开发进度。"""
        self.contract["schemas"]["Result"]["description"] = "操作返回结果"
        self.contract["endpoints"].reverse()
        self.endpoints["other"]["path"] = "/new"
        self.endpoints["get"]["_change_status"] = "modified"
        snapshot, state = self.confirm("second")
        self.assertEqual(snapshot["pages"]["one"], "added")
        self.assertEqual(set(snapshot["endpoints"]["api"].values()), {"added"})
        self.assertEqual(state.development_artifacts, self.done.development_artifacts)
        self.assertEqual(self.confirm("second")[0], snapshot)

    def test_schema_change_follows_only_actual_consumers_and_reverts(self):
        """真实字段名即使叫 description 也参与比较，未重做前连续修订不能丢失变更。"""
        fields = self.contract["schemas"]["Row"]["properties"]
        fields["description"] = fields.pop("title")
        for change_id in ("second", "third"):
            snapshot, state = self.confirm(change_id)
            self.assertEqual(snapshot["pages"]["one"], "modified")
            self.assertEqual(snapshot["endpoints"]["api"], {"get": "modified", "save": "added", "other": "added"})
            self.assertEqual(gate(state).completed, 1)
            self.assertEqual(state.development_artifacts.endpoints["api"]["save"],
                             self.done.development_artifacts.endpoints["api"]["save"])
        fields["title"] = fields.pop("description")
        snapshot, state = self.confirm("revert")
        self.assertEqual(snapshot["pages"]["one"], "added")
        self.assertEqual(gate(state).completed, 3)

    def test_independent_endpoint_completion_does_not_complete_page(self):
        """接口单独重做后以新合同为准，页面仍要遵循它上次完成时的依赖。"""
        self.endpoints["get"]["path"] = "/new"
        self.confirm("second")
        start_workbench_execution(
            self.workspace, scope="endpoint", target_id="get", api_contract_id="api",
            page_id=None, run_id="new-api", thread_id="api-thread",
            phase="api_design_readiness_gate", initial_development_entry=True,
        )
        complete_initial_development(self.workspace, run_id="new-api")
        snapshot, state = self.confirm("third")
        self.assertEqual(snapshot["endpoints"]["api"]["get"], "modified")
        self.assertEqual(state.development_artifacts.pages["one"].change_status, "changed")
        self.assertEqual(state.development_artifacts.endpoints["api"]["get"].change_status, "unchanged")
        self.assertEqual(gate(state).completed, 2)
        self.endpoints["get"]["path"] = "/api/get"
        _, state = self.confirm("fourth")
        self.assertEqual(state.development_artifacts.pages["one"].change_status, "unchanged")
        self.assertEqual(state.development_artifacts.endpoints["api"]["get"].change_status, "changed")

    def test_changed_page_without_endpoint_changes(self):
        """页面绑定或业务要求调整不能让未变更的接口重新进入待开发。"""
        page = self.plan["pages"][0]
        before = deepcopy(page["references"])
        page["references"]["action_implementations"][0]["stepBindings"][0]["endpointId"] = "save"
        snapshot, state = self.confirm("mapping")
        self.assertEqual(snapshot["pages"]["one"], "modified")
        self.assertEqual(gate(state).completed, 2)
        page["references"] = before
        self.product["pages"][0]["description"] = "变更页面职责"
        snapshot, state = self.confirm("product")
        self.assertEqual(snapshot["pages"]["one"], "modified")
        self.assertEqual(state.development_artifacts.endpoints, self.done.development_artifacts.endpoints)

    def test_deletion_overrides_completion(self):
        """已完成接口改为删除，引用页要重做，同组无关接口保持完成。"""
        self.endpoints["get"]["_change_status"] = "deleted"
        snapshot, state = self.confirm("delete")
        self.assertEqual(snapshot["endpoints"]["api"]["get"], "deleted")
        self.assertEqual(snapshot["pages"]["one"], "modified")
        self.assertEqual(gate(state).completed, 1)

    def test_unrelated_page_survives_revision_and_analysis(self):
        """修改第一张页面引用的接口，第二张页面的完成记录和门禁计数不受影响。"""
        text = TODO_PRD.replace("`todos`", "`one`").replace("# 权限要求", """## 页面 `two` 记录
展示已保存记录。
### 功能 `manage` 管理待办
- 信息 `detail` 已保存记录
# 权限要求""")
        directory = self.workspace / ".devagentstudio"
        persist_prd(directory, compile_prd(text, confirmed=True), promote=True)
        self.product = read_prd(directory).plan
        self.plan["pages"].append({"pageId": "two", "references": {
            "endpoint_dependencies": [{"endpoint_id": "save"}],
        }})
        self.confirm("add-page")
        start_workbench_execution(
            self.workspace, scope="page", target_id="two", page_id="two",
            run_id="second-page", thread_id="page-thread",
            phase="api_design_readiness_gate", initial_development_entry=True,
        )
        complete_initial_development(self.workspace, run_id="second-page")
        self.endpoints["get"]["path"] = "/new"
        snapshot, state = self.confirm("update")
        self.assertEqual(snapshot["pages"], {"one": "modified", "two": "added"})
        self.assertEqual(gate(state).completed, 2)
        result = analyze_completed_development(str(self.workspace), change_id="update")
        self.assertEqual(result, {"checked": 4, "changed": 2, "unavailable": 0})
        after = refresh_development_artifacts(self.workspace)
        self.assertEqual(gate(after).completed, 2)
        self.assertEqual(after.development_artifacts.pages["two"].change_status, "unchanged")
        self.assertEqual(after.development_artifacts.pages["two"].completed_run_id, "second-page")

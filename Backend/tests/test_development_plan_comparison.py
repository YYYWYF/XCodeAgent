"""同一迭代多次确认正式规划，按页面与接口分别核对最近完成版本。"""

import json
from copy import deepcopy
from unittest.mock import patch

from app.services.api_design import endpoint_api_fields
from app.services.application_lifecycle import start_workbench_execution
from app.services.completed_development_analysis import analyze_completed_development
from app.services.development_artifacts import (
    complete_initial_development, read_confirmed_technical_plan, refresh_development_artifacts,
    test_entry_gate as gate,
)
from app.services.development_change_snapshot import write_change_snapshot
from app.services.development_change_details import add_change_details, review_changes
from app.workspace.prd_documents import compile_prd, persist_prd, read_prd
from app.workspace.task_documents import build_run_task_plan_json_path, build_task_plan_sha256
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
            "Row": {"type": "object", "properties": {"title": {"type": "string", "description": "标题。"}}},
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
        self.done = complete_initial_development(
            self.workspace, run_id="run", build_state={**self.build_state(), "unit_test_decision": "skip"},
        )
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

    def test_review_uses_last_completed_version_without_changing_actions(self):
        """连续调整页面和接口时对比上次开发版本，确认、继续等动作不附加修改入口。"""
        fields = self.contract["schemas"]["Row"]["properties"]
        fields["otherTitle"] = fields.pop("title")
        self.confirm("intermediate")
        fields["description"] = fields.pop("otherTitle")
        self.product["pages"][0]["path"] = "/changed"
        snapshot, state = self.confirm("current")
        self.assertLessEqual(len(snapshot["reviewInputs"]), len(snapshot["targetDigests"]) + 2)
        progress = state.development_artifacts.endpoints["api"]["get"].model_dump(by_alias=True)
        flow = {"stage": "completed", "status": "completed", "action": "redevelop"}
        overview = {"progress": progress, "flow": flow.copy()}
        add_change_details(self.workspace, overview, "get", "api")
        self.assertEqual(overview["flow"], {**flow, "changes": [
            {"label": "返回字段「标题」更名", "before": "title", "after": "description"}]})
        page = {"progress": state.development_artifacts.pages["one"].model_dump(by_alias=True), "flow": flow.copy()}
        add_change_details(self.workspace, page, "one")
        rows = page["flow"]["changes"]
        self.assertEqual(rows[0]["after"], "/changed")
        self.assertIn("关联接口", rows[1]["label"])
        for action in ("confirm", "continue_generation", "continue_build", "regenerate", None):
            overview["flow"] = {**flow, "action": action}
            add_change_details(self.workspace, overview, "get", "api")
            self.assertNotIn("changes", overview["flow"])
        # 无同分组证据时不能借用同名接口的差异。
        overview["flow"] = flow.copy()
        add_change_details(self.workspace, overview, "get", "unrelated")
        self.assertEqual(overview["flow"], flow)

    def test_review_checks_the_shared_build_before_comparing_fields(self):
        """随页面交付的接口只使用上次完成且能核验的任务计划，拒绝串用或被改写的计划。"""
        state = self.build_state()
        plan = state["build_task_plan"]
        endpoint = self.endpoints["get"]
        plan["task_registry"]["task-1"]["source_refs"] = {"endpoint_designs": [{
            "apiContractId": "api", "endpointId": "get", "endpointContract": endpoint,
            "fieldMappings": [{"endpointField": field} for field in endpoint_api_fields(self.contract, endpoint)],
        }]}
        ref = {"sourcePageId": "one", "executionRunId": "run", "buildRunId": "build-" + "e" * 32,
               "planSha256": build_task_plan_sha256(plan)}
        path = build_run_task_plan_json_path(state, ref["buildRunId"])
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(plan), encoding="utf-8")
        fields = self.contract["schemas"]["Row"]["properties"]
        fields["description"] = fields.pop("title")
        progress = {"initialDevelopmentStatus": "completed", "changeStatus": "changed", "lastCompletedBuild": ref}
        flow = {"stage": "completed", "status": "completed", "action": "redevelop"}
        overview = {"progress": progress, "flow": flow.copy(), "tasks": [{"id": "task-1"}],
                    "buildExecutionRunId": "run"}
        with patch("app.services.page_artifact_overview._document", return_value=self.plan):
            add_change_details(self.workspace, overview, "get", "api")
            self.assertEqual(overview["flow"].pop("changes"), [
                {"label": "返回字段「标题」更名", "before": "title", "after": "description"}])
            overview["buildExecutionRunId"] = "another"
            add_change_details(self.workspace, overview, "get", "api")
            self.assertEqual(overview["flow"], flow)
            overview["buildExecutionRunId"] = "run"
            ref["planSha256"] = "0" * 64
            add_change_details(self.workspace, overview, "get", "api")
            self.assertEqual(overview["flow"], flow)

    def test_ambiguous_field_names_are_not_paired(self):
        """同层有相同含义的多个字段时只显示增删，不猜测更名关系。"""
        field = {"label": "名称", "type": "string", "required": False}
        source = {"summary": "", "authentication": "", "errors": "", "parameters": {}}
        before = {**source, "fields": {"response_body": {"list[].a": field, "list[].b": field}}}
        after = {**source, "fields": {"response_body": {"list[].c": field, "list[].b": field}}}
        self.assertEqual(review_changes(before, after, page=False), [
            {"label": "删除返回字段", "before": "list[].a"}, {"label": "新增返回字段", "after": "list[].c"}])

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

    def test_additive_contract_does_not_force_page_and_removal_still_counts(self):
        """新增可选请求和响应属性不影响已有调用，约束收紧和原字段消失必须传播。"""
        query = {"name": "filter", "in": "query", "schema": {"type": "string"}, "required": False}
        self.endpoints["get"]["parameters"] = [query]
        fields = self.contract["schemas"]["Row"]["properties"]
        fields["owner"] = {"type": "integer"}
        snapshot, state = self.confirm("optional")
        self.assertEqual(snapshot["endpoints"]["api"]["get"], "modified")
        self.assertEqual(state.development_artifacts.pages["one"].change_status, "unchanged")
        self.assertEqual(gate(state).completed, 2)
        self.confirm("optional-again")
        self.endpoints["get"]["parameters"] = []
        del fields["owner"]
        self.assertEqual(gate(self.confirm("withdraw")[1]).completed, 3)
        self.endpoints["get"]["parameters"] = [query]
        query["required"] = True
        self.assertEqual(self.confirm("required")[0]["pages"]["one"], "modified")
        query["required"] = False
        del fields["title"]
        self.assertEqual(self.confirm("removed")[0]["pages"]["one"], "modified")

    def test_unknown_mapping_blocks_only_affected_endpoints(self):
        """分组关联改变缺少证据时，刷新和完成分析都不得绕过待检查，撤回后恢复。"""
        from app.services.page_development_files import page_development_flow

        original = self.contract.get("entity_ids", [])
        self.contract["entity_ids"] = [*original, "extra"]
        snapshot, _ = self.confirm("check")
        self.assertIn("endpoint:api:get", snapshot["pendingChecks"])
        self.assertEqual(analyze_completed_development(str(self.workspace), change_id="check")["unavailable"], 2)
        state = refresh_development_artifacts(self.workspace)
        self.assertEqual(gate(state).completed, 1)
        self.assertEqual(state.development_artifacts.pages["one"].change_status, "unchanged")
        progress = state.development_artifacts.endpoints["api"]["get"]
        self.assertEqual(progress.change_status, "unavailable")
        flow = page_development_flow(self.workspace, "get", progress.model_dump(by_alias=True), state, "api")
        self.assertEqual(flow["action"], "redevelop")
        self.contract["entity_ids"] = original
        self.assertEqual(gate(self.confirm("restore")[1]).completed, 3)

    def test_permission_changes_propagate_and_scope_is_preserved(self):
        """接口权限影响直接消费者，页面权限不反向污染接口。"""
        bindings = {"endpoints": [{"endpointId": "get", "operationResourceKeys": ["read"]}]}
        self.plan["authorization_manifest"] = {"bindings": bindings}
        snapshot, _ = self.confirm("api-permission")
        self.assertEqual(snapshot["pages"]["one"], "modified")
        self.assertEqual(snapshot["endpoints"]["api"]["get"], "modified")
        bindings.clear()
        bindings["actions"] = [{"pageId": "one", "actionId": "save", "resourceKey": "write"}]
        snapshot, state = self.confirm("action-permission")
        self.assertEqual(snapshot["pages"]["one"], "modified")
        self.assertEqual(state.development_artifacts.endpoints["api"]["get"].change_status, "unchanged")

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

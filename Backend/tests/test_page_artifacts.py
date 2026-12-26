"""验证页面概览事实来源、任务范围和只读 AG-UI 生命周期。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes.page_artifacts import page_artifacts_router
from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle
from app.services.application_lifecycle import load_application_lifecycle
from app.domain.development_artifacts import DevelopmentArtifactProgress
from app.services.page_artifact_overview import page_artifact_overview
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.services.feature_verification import checklist
from app.services.feature_verification_scope import verification_scope
from app.services.page_artifact_tasks import page_tasks
from app.services.managed_database_metadata import ManagedMetadataResourceBusyError
from app.workspace.prd_documents import compile_prd, persist_prd
from app.workspace.technical_plan_documents import persist_technical
from app.workspace.technical_plan_source import parse_source, render_source
from app.workspace.task_documents import write_build_task_plan_json


class PageArtifactTests(unittest.TestCase):
    """每例使用当前合同的隔离工作区，不依赖真实模型或修改用户项目。"""

    def setUp(self) -> None:
        """准备两个页面、接口依赖和真实存在的任务关联文件。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.meta = self.root / ".devagentstudio"
        (self.meta / "plans").mkdir(parents=True)
        self.product = """# 产品概述
按状态查看订单。
# 业务参与者
- `viewer` 查看者：查看订单。
# 功能需求
## 模块 `sales` 销售
### 功能 `browse` 浏览订单
订单按创建时间倒序排列。
验收项
- `sorted` 最新订单排在首位。
### 功能 `view` 查看详情
显示订单状态。
验收项
- `detail` 展示选中订单。
# 页面规划
## 页面 `orders` 订单列表
核对订单
### 功能 `browse` 浏览订单
- 信息 `orders_table` 订单列表：展示订单编号和状态。
- 信息 `query_hint` 查询提示：无订单时显示暂无订单。
- 页面跳转 `open` 点击订单 → `other`
## 页面 `other` 另一页面
查看详情
### 功能 `view` 查看详情
- 信息 `detail` 订单状态
# 权限要求
无
# 业务流程
1. 选择订单并查看详情。
# 跨页验收
- `cross` 从列表进入详情。
"""
        persist_prd(self.meta, compile_prd(self.product, confirmed=True), promote=True)
        self.technical = {
            "architecture": {}, "artifact_type": "technical-plan", "confirmation_status": "confirmed",
            "entities": [{"id": "order", "name": "订单"}],
            "pages": [{"pageId": "orders", "references": {
                "endpoint_dependencies": [{"endpoint_id": "api.list", "usage": "展示订单列表",
                                           "trigger": "首次加载及刷新列表时调用", "required_for_initial_load": True}]}}],
            "api_contracts": [{"id": "api", "entity_ids": ["order"], "endpoints": [
                {"id": "api.list", "name": "查询订单", "method": "GET", "path": "/api/orders"}]}],
        }
        self.save_technical()
        self.write("development-change-snapshot.json", {
            "schemaVersion": 1, "pages": {"orders": "unchanged", "other": "unchanged"},
            "endpoints": {"api": {"api.list": "unchanged"}},
        })
        self.write("application.json", {"branchName": "v2_0", "schemaVersion": 6, "configRevision": 1,
            "auth": {"enable": False}, "authorization": {"enabled": False, "initialAdministratorSubjects": []}})
        lifecycle = create_application_lifecycle(application_id="app", application_name="测试应用")
        lifecycle.development_artifacts.catalog_error = None
        lifecycle.development_artifacts.pages["orders"] = DevelopmentArtifactProgress(initialDevelopmentStatus="pending")
        write_application_lifecycle(self.root, lifecycle)
        self.plan = {
            "schema_version": "build-dag.v4", "confirmation_status": "confirmed", "status": "ready",
            "unit_graph": {"nodes": ["page:orders", "backend:endpoint:api:api.list", "page:other"],
                           "edges": [{"type": "depends_on", "from": "backend:endpoint:api:api.list", "to": "page:orders"}],
                           "validation": {"is_valid": True, "errors": []}},
            "task_graph": {"validation": {"is_valid": True}},
            "task_registry": {
                "orders.ui": {"id": "orders.ui", "title": "真实页面实现任务", "unit_id": "page:orders", "status": "completed", "dependencies": ["api.list"], "target_files": ["frontend/orders.tsx", "frontend/not-created.tsx", "../escape.txt"]},
                "api.list": {"id": "api.list", "title": "真实查询接口任务", "unit_id": "backend:endpoint:api:api.list", "status": "already_satisfied", "dependencies": []},
                "other": {"id": "other", "title": "无关任务", "unit_id": "page:other", "status": "failed", "dependencies": []},
            },
        }
        (self.root / "frontend").mkdir()
        (self.root / "frontend/orders.tsx").write_text("export default () => null")

    def save_technical(self) -> None:
        """从示例中生成与真实原文一致的字段及空清单。"""
        self.technical.update(parse_source(render_source(self.technical)))
        persist_technical(self.meta / "plans/technical-plan.json", self.technical)

    def write(self, path: str, value: object) -> None:
        """把指定当前来源写入临时工作区。"""
        (self.meta / path).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def save_tasks(self) -> None:
        """使用生产内容引用存储写入正式 DAG。"""
        write_build_task_plan_json({"workspace": str(self.root)}, self.plan)

    def overview(self) -> dict:
        """调用生产只读概览投影。"""
        return page_artifact_overview(str(self.root), "orders")

    def test_scope_sources_and_files_are_factual_and_read_only(self) -> None:
        """只展示页面闭包，存在的计划目标不冒充已交付文件，任务完成不推导页面完成。"""
        self.save_tasks()
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        result = self.overview()
        self.assertEqual(result["page"]["description"], "核对订单")
        self.assertNotIn("branchName", result)
        self.assertEqual(result["page"]["goal"], "核对订单")
        self.assertEqual(result["page"]["access"], "所有访问者，无需登录")
        self.assertEqual(result["page"]["acceptanceCriteria"], [{"id": "browse.sorted", "title": "最新订单排在首位。"}])
        self.assertEqual(result["page"]["businessRules"], [
            {"id": "browse", "name": "浏览订单", "text": "订单按创建时间倒序排列。"}])
        self.assertEqual(result["page"]["actions"][0]["steps"][0]["target"], {"id": "other", "name": "另一页面"})
        self.assertEqual(result["entities"], [{"id": "order", "name": "订单"}])
        self.assertEqual(result["page"]["informationItems"], [
            {"id": "orders_table", "label": "订单列表", "description": "展示订单编号和状态"},
            {"id": "query_hint", "label": "查询提示", "description": "无订单时显示暂无订单"},
        ])
        self.assertEqual([task["id"] for task in result["tasks"]], ["orders.ui", "api.list"])
        self.assertEqual([task["scope"] for task in result["tasks"]], ["page", "dependency"])
        self.assertEqual(result["progress"]["initialDevelopmentStatus"], "pending")
        self.assertEqual(result["files"], [{"path": "frontend/orders.tsx", "taskIds": ["orders.ui"]}])
        self.assertEqual(result["endpoints"][0]["endpointId"], "api.list")
        self.assertEqual(result["issues"], {})
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})

    def test_acceptance_ids_include_shared_feature_without_early_verification(self) -> None:
        """同名验收项按功能区分，概览标明跨页等待，正式规划仍保留原页面职责。"""
        text = self.product.replace("# 页面规划", """### 功能 `filter` 筛选订单
筛选结果仍按创建时间倒序排列。
验收项
- `sorted` 最新订单排在首位。
# 页面规划""").replace("- 页面跳转 `open`", """### 功能 `view` 查看详情
- 页面跳转 `open`""").replace("## 页面 `other`", """### 功能 `filter` 筛选订单
- 信息 `filters` 筛选条件
## 页面 `other`""")
        bundle = compile_prd(text, confirmed=True)
        persist_prd(self.meta, bundle, promote=True)
        rows, _ = checklist(verification_scope(self.root, "orders"))
        self.assertEqual(rows, [])
        criteria = self.overview()["page"]["acceptanceCriteria"]
        self.assertEqual(criteria, [
            {"id": "browse.sorted", "title": "【浏览订单】最新订单排在首位。"},
            {"id": "view.detail", "title": "【查看详情】展示选中订单。", "waitingFor": ["另一页面"]},
            {"id": "filter.sorted", "title": "【筛选订单】最新订单排在首位。"},
        ])
        self.assertEqual([item["title"] for item in criteria if "waitingFor" not in item],
                         bundle.plan["pages"][0]["acceptance_criteria"])

    def test_access_and_sequence_use_current_config_and_bound_rules(self) -> None:
        """权限开关取自应用配置，角色按页面和顶层操作分别绑定，步骤保留跳转。"""
        text = self.product.replace("无\n# 业务流程", """| 受控类型 | 功能或页面 ID | 默认授权角色 ID |
| --- | --- | --- |
| 页面访问 | `orders` | `viewer` |
| 功能操作 | `browse` | `viewer` |
# 业务流程""").replace("- 页面跳转 `open` 点击订单 → `other`", """- 组合操作 `open` 保存并查看
  1. 业务操作 `save` 需确认 保存订单
  2. 页面跳转 `show` 查看详情 → `other`""")
        persist_prd(self.meta, compile_prd(text, confirmed=True), promote=True)
        self.assertEqual(self.overview()["page"]["actions"][0]["defaultRoles"], [])
        self.write("application.json", {"schemaVersion": 6, "configRevision": 2, "auth": {"enable": True,
            "yht": dict.fromkeys(["clientId", "privateKey", "publicKey", "centerPublicKey"], "fixture")},
            "authorization": {"enabled": True, "initialAdministratorSubjects": ["admin"],
                              "api": {"baseUrl": "", "viewId": ""}}})
        page = self.overview()["page"]
        self.assertEqual(page["access"], "需登录，默认授权给查看者")
        self.assertEqual(page["actions"][0]["defaultRoles"], ["查看者"])
        first, second = page["actions"][0]["steps"]
        self.assertTrue(first["requiresConfirmation"])
        self.assertEqual(second["target"]["id"], "other")
        self.write("application.json", {})
        result = self.overview()
        self.assertIn("access", result["issues"])
        self.assertEqual(result["page"]["access"], "")
        self.assertEqual(result["page"]["actions"][0]["defaultRoles"], [])

    def test_entities_only_follow_linked_groups(self) -> None:
        """实体按本页接口分组去重，引用错误不能影响原有接口展示。"""
        self.technical["entities"].append({"id": "other", "name": "无关实体"})
        self.technical["api_contracts"].extend([
            {"id": "unused", "entity_ids": ["other"], "endpoints": []},
            {"id": "shared", "entity_ids": ["order"], "endpoints": [{"id": "shared.get"}]},
        ])
        self.technical["pages"][0]["references"]["endpoint_dependencies"].append({"endpoint_id": "shared.get"})
        self.save_technical()
        self.assertEqual(self.overview()["entities"], [{"id": "order", "name": "订单"}])
        self.technical["api_contracts"][-1]["entity_ids"] = ["missing"]
        self.save_technical()
        result = self.overview()
        self.assertIn("entities", result["issues"])
        self.assertEqual(len(result["endpoints"]), 2)

    def test_missing_plan_is_empty_and_refresh_reads_current_status(self) -> None:
        """没有正式任务时不补造任务，后续状态修改由再次读取真实获取。"""
        self.assertFalse(self.overview()["taskPlanAvailable"])
        self.assertEqual(self.overview()["tasks"], [])
        self.save_tasks()
        self.plan["task_registry"]["orders.ui"]["status"] = "failed"
        self.plan["task_registry"]["orders.ui"]["failure_reason"] = "真实构建失败"
        self.save_tasks()
        self.assertEqual(self.overview()["tasks"][0]["failureReason"], "真实构建失败")
        self.assertIn("未找到该任务对应的执行记录", self.overview()["tasks"][0]["retryUnavailableReason"])

    def test_retry_restrictions_use_latest_results_and_confirmation(self) -> None:
        """失败说明跟随真实结果与确认门，允许重试时不误报缺少记录或需要修复。"""
        task = {**self.plan["task_registry"]["orders.ui"], "status": "failed", "failure_category": "timeout"}
        for category, summary, expected, retryable in [
            ("timeout", {}, "", True),
            ("contract_mismatch", {}, "任务要求与现有实现存在冲突", False),
            ("compile_error", {}, "代码实现或验收未通过", False),
            ("timeout", {"status": "requires_confirmation"}, "当前开发正在等待确认", False),
            ("database_approval_required", {}, "需要先处理审批或确认", False),
            ("unsupported_failure", {}, "当前失败类型不支持直接重试", False),
        ]:
            with self.subTest(category=category, summary=summary):
                progress = {"tasks": [task], "build_summary": summary, "build_results": [
                    {"task_id": task["id"], "status": "failed", "failure_category": "timeout"},
                    {"task_id": task["id"], "status": "failed", "failure_category": category},
                ]}
                record = {"execution_run_id": "saved-run", "progress": progress}
                with patch("app.services.page_development_files.page_build_record", return_value=(record, self.plan)):
                    result = page_tasks(self.root, "orders")
                failed = next(item for item in result["tasks"] if item["id"] == task["id"])
                self.assertEqual(failed["retryable"], retryable)
                self.assertIn(expected, failed["retryUnavailableReason"])
                self.assertNotIn("未找到", failed["retryUnavailableReason"])
                self.assertEqual(result["buildExecutionRunId"], "saved-run")

    def test_bound_build_without_progress_keeps_planned_tasks_visible(self) -> None:
        """页面和接口刚绑定计划但尚无进度时仍展示任务，不计算重试资格或写盘。"""
        from app.services.build_task_retry_queue import resolve_task_retry_ids
        from app.services.unit_task_manifest import backend_module_unit_id

        module = backend_module_unit_id("api")
        plan = {**self.plan, "unit_graph": {
            "nodes": ["page:orders", module], "edges": []}, "task_registry": {
                "orders.ui": {**self.plan["task_registry"]["orders.ui"],
                              "status": "pending", "dependencies": []},
                "api.list": {**self.plan["task_registry"]["api.list"],
                             "status": "pending", "unit_id": module,
                             "deliverables": [{"target_id": "api.list"}]},
            }}
        record = {"execution_run_id": "bound-run", "execution_stage": "bound", "progress": None}
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        for read, expected in [(self.overview, "orders.ui"),
                               (lambda: endpoint_artifact_overview(str(self.root), "api", "api.list"), "api.list")]:
            with self.subTest(task=expected), patch(
                "app.services.page_development_files.page_build_record", return_value=(record, plan),
            ), patch("app.services.build_task_retry_queue.resolve_task_retry_ids", wraps=resolve_task_retry_ids) as retry:
                result = read()
                self.assertNotIn("tasks", result["issues"])
                self.assertTrue(result["taskPlanAvailable"])
                self.assertEqual([task["id"] for task in result["tasks"]], [expected])
                self.assertEqual(result["tasks"][0]["status"], "pending")
                self.assertFalse(result["tasks"][0]["retryable"])
                self.assertEqual(result["buildExecutionRunId"], "bound-run")
                retry.assert_not_called()
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})

    def test_malformed_saved_progress_still_reports_read_failure(self) -> None:
        """已保存的畸形进度不能当成尚无进度，避免隐藏真实数据损坏。"""
        record = {"execution_run_id": "saved-run", "progress": {"build_results": []}}
        with patch("app.services.page_development_files.page_build_record", return_value=(record, self.plan)):
            self.assertEqual(self.overview()["issues"]["tasks"], "'tasks'")

    def test_endpoint_relationship_ignores_progress_and_preserves_lifecycle(self) -> None:
        """关联项只由技术规划决定，读取不修改接口状态或带入同契约的无关接口。"""
        from app.services.application_lifecycle import load_application_lifecycle

        self.technical["api_contracts"][0]["endpoints"].append(
            {"id": "api.other", "name": "无关接口", "method": "GET", "path": "/api/other"})
        self.save_technical()
        expected = [{"apiContractId": "api", "endpointId": "api.list", "name": "查询订单",
                     "method": "GET", "path": "/api/orders", "summary": "",
                     "usage": "展示订单列表", "trigger": "首次加载及刷新列表时调用"}]
        for status in ("pending", "in_progress", "completed"):
            with self.subTest(status=status):
                lifecycle = load_application_lifecycle(self.root)
                lifecycle.development_artifacts.endpoints["api"] = {
                    "api.list": DevelopmentArtifactProgress(initialDevelopmentStatus=status, **(
                        {"completedAt": "2026-12-06T00:00:00Z", "completedRunId": "endpoint-run",
                         "completedThreadId": "endpoint-thread"} if status == "completed" else {}))}
                write_application_lifecycle(self.root, lifecycle)
                before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
                self.assertEqual(self.overview()["endpoints"], expected)
                self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})
        (self.meta / "application-lifecycle.json").write_text("broken", encoding="utf-8")
        result = self.overview()
        self.assertIn("progress", result["issues"])
        self.assertEqual(result["endpoints"], expected)

    def test_corruption_and_unconfirmed_sources_are_not_empty_success(self) -> None:
        """损坏和未确认任务单独报错，不清空或伪造其他来源。"""
        self.write("plans/build-task-plan.json", {})
        result = self.overview()
        self.assertIn("tasks", result["issues"])
        self.assertEqual(result["page"]["name"], "订单列表")
        (self.meta / "plans/technical-plan.json").write_text("broken")
        self.assertIn("endpoints", self.overview()["issues"])
        persist_prd(self.meta, compile_prd(self.product.replace("`orders`", "`renamed`"), confirmed=True), promote=True)
        with self.assertRaisesRegex(ValueError, "没有唯一对应"):
            self.overview()

    def test_long_task_details_and_dangling_endpoints(self) -> None:
        """完整保留真实长任务说明，找不到接口时显式错误而非无接口。"""
        self.plan["task_registry"]["orders.ui"]["description"] = "真实任务说明" * 1000
        self.save_tasks()
        self.assertEqual(self.overview()["tasks"][0]["description"], "真实任务说明" * 1000)
        self.technical["api_contracts"] = []
        self.save_technical()
        self.assertIn("不存在或身份不唯一", self.overview()["issues"]["endpoints"])

    def test_endpoint_contract_summary(self) -> None:
        """只返回当前正式接口的计数，合计请求参数和正文，嵌套响应按叶子统计。"""
        group = self.technical["api_contracts"][0]
        group["schemas"] = {
            "Query": {"type": "object", "properties": {"keyword": {"type": "string"}}},
            "Result": {"type": "object", "properties": {
                "total": {"type": "integer"}, "items": {"type": "array", "items": {"$ref": "Order"}}}},
            "Order": {"type": "object", "properties": {"id": {"type": "integer"}, "title": {"type": "string"}}},
        }
        group["endpoints"][0].update({
            "summary": "按关键词查询订单", "method": "POST", "authentication": {"required": True},
            "parameters": [{"in": "query", "name": "page", "schema": {"type": "integer"}}],
            "request_schema_ref": "Query", "response_schema_ref": "Result", "error_codes": ["INVALID_PAGE"],
        })
        self.save_technical()
        endpoint = endpoint_artifact_overview(str(self.root), "api", "api.list")["endpoint"]
        self.assertEqual(endpoint["summary"], "按关键词查询订单")
        self.assertEqual(endpoint["contractSummary"], {
            "authentication": {"required": True}, "requestFieldCount": 2, "responseFieldCount": 3, "errorCodeCount": 1,
        })
        self.assertNotIn("fields", endpoint)

    def test_ag_ui_success_and_handled_failure_emit_complete_lifecycle(self) -> None:
        """真实 ASGI 流覆盖成功和请求校验失败，两者均发送消息、结果、快照和结束事件。"""
        app = FastAPI()
        app.include_router(page_artifacts_router)
        client = TestClient(app)
        for request, expected in [({"action": "get", "workspaceRoot": str(self.root), "pageId": "orders"}, "completed"),
                                  ({"action": "get", "workspaceRoot": str(self.root), "pageId": "orders", "status": "completed"}, "failed")]:
            response = client.post("/page-artifacts/run", json={"threadId": "view", "runId": "read", "forwardedProps": {"pageArtifact": request}})
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
            types = [event["type"] for event in events]
            self.assertEqual(types[0], "RUN_STARTED")
            self.assertEqual(types[-1], "RUN_FINISHED")
            for kind in ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "CUSTOM", "STATE_SNAPSHOT"]:
                self.assertIn(kind, types)
            self.assertEqual(events[-1]["result"]["pageArtifact"]["status"], expected)
            if expected == "completed":
                page = events[-1]["result"]["pageArtifact"]["overview"]["page"]
                self.assertEqual(page["goal"], "核对订单")
                self.assertEqual(page["informationItems"][0]["id"], "orders_table")
                self.assertEqual(page["acceptanceCriteria"], [{"id": "browse.sorted", "title": "最新订单排在首位。"}])
                self.assertEqual(events[-1]["result"]["pageArtifact"]["overview"]["entities"][0]["id"], "order")

    def test_prerequisites_reopen_from_current_files_without_sessions_or_writes(self) -> None:
        """页面和接口重开均读取当前映射，完整身份隔离目标且不改写检查结论。"""
        lifecycle = load_application_lifecycle(self.root)
        lifecycle.development_artifacts.pages["orders"].prerequisite_status = "blocked"
        lifecycle.development_artifacts.endpoints["api"] = {
            "api.list": DevelopmentArtifactProgress(prerequisiteStatus="blocked")}
        write_application_lifecycle(self.root, lifecycle)
        self.technical["api_contracts"].append({"id": "unrelated", "endpoints": [
            {"id": "unrelated.list", "method": "GET", "path": "/unrelated"}]})
        self.save_technical()
        for read in [self.overview, lambda: endpoint_artifact_overview(str(self.root), "api", "api.list")]:
            for path in ["/api/orders", "/api/current-orders"]:
                self.technical["api_contracts"][0]["endpoints"][0]["path"] = path
                self.save_technical()
                before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
                for _ in range(2):
                    result = read()
                    self.assertEqual(result["prerequisites"]["designs"], [{
                        "api_contract_id": "api", "endpoint_id": "api.list", "method": "GET",
                        "path": path, "status": "pending", "designed": False,
                        "reason": "缺少当前版 API 设计产物。"}])
                    self.assertEqual(result["progress"]["prerequisiteStatus"], "blocked")
                self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_prerequisite_read_failure_keeps_other_regions_and_all_ready_waits_for_detection(self) -> None:
        """读取异常明确展示；当前映射齐全也不替用户确认或写成检查通过。"""
        lifecycle = load_application_lifecycle(self.root)
        lifecycle.development_artifacts.pages["orders"].prerequisite_status = "blocked"
        write_application_lifecycle(self.root, lifecycle)
        with patch("app.services.development_prerequisite_overview.api_design_readiness",
                   side_effect=ManagedMetadataResourceBusyError()):
            result = self.overview()
        self.assertIn("内置数据库正在执行操作", result["issues"]["prerequisites"])
        self.assertEqual(result["page"]["id"], "orders")
        self.assertNotIn("prerequisites", result)
        ready = {"ready": True, "api_designs": [{"api_contract_id": "api", "endpoint_id": "api.list",
                 "method": "GET", "path": "/api/orders", "designed": True, "status": "confirmed", "reason": ""}]}
        with patch("app.services.development_prerequisite_overview.api_design_readiness", return_value=ready):
            result = self.overview()
        self.assertTrue(result["prerequisites"]["designs"][0]["designed"])
        self.assertEqual(result["flow"], {"stage": "prerequisites", "status": "blocked", "action": "generate"})
        self.assertEqual(load_application_lifecycle(self.root).development_artifacts.pages["orders"].prerequisite_status, "blocked")

    def test_old_tasks_and_completion_do_not_hide_current_prerequisite_blockers(self) -> None:
        """旧开发成果继续保留，但重新检查受阻后重开应先展示缺项并进入原门禁。"""
        from app.services.page_development_request import page_development_inputs

        self.save_tasks()
        lifecycle = load_application_lifecycle(self.root)
        lifecycle.development_artifacts.pages["orders"] = DevelopmentArtifactProgress(
            initialDevelopmentStatus="completed", prerequisiteStatus="blocked", unitTestStatus="pending",
            completedAt="2026-12-06T00:00:00Z", completedRunId="old-run", completedThreadId="old-thread")
        write_application_lifecycle(self.root, lifecycle)
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.overview()
        self.assertEqual(result["flow"], {"stage": "prerequisites", "status": "blocked", "action": "generate"})
        self.assertTrue(result["tasks"])
        self.assertTrue(result["prerequisites"]["designs"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        entry, fields = page_development_inputs(str(self.root), {"pageId": "orders", "action": "generate"})
        self.assertEqual(entry, "api_design_readiness_gate")
        self.assertEqual(fields["selectedPageId"], "orders")


if __name__ == "__main__":
    unittest.main()

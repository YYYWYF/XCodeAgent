"""验证页面和独立 API 两种开发方式的证据归属与详情回读。"""

from copy import deepcopy
from unittest.mock import patch

from app.graph.nodes.lifecycle import test_phase_confirmation
from app.services.application_lifecycle import load_application_lifecycle, start_workbench_execution, write_application_lifecycle
from app.services.development_outline import development_outline
from app.services.development_stage_status import record_development_node_status
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.services.page_development_files import OutlineFiles, completed_page_build, page_scope
from app.services.page_development_request import page_development_inputs
from app.workspace.task_documents import (
    build_task_plan_sha256, write_build_execution_record, write_build_run_task_plan_json,
)
from tests.test_page_api_completion import PageApiWorkspace


class EndpointCompletionTests(PageApiWorkspace):
    """通过真实文件写入器、完成节点和概览读取，分开 Build 与完成确认身份。"""

    def complete(self, *, decision="skip", endpoint=False):
        """生成两条接口的模块任务，模拟在 Build 结束后的新运行中确认。"""
        if endpoint:
            start_workbench_execution(self.workspace, scope="endpoint", target_id="get", api_contract_id="api",
                page_id=None, run_id="solo", thread_id="standalone", phase="api_design_readiness_gate",
                initial_development_entry=True)
        else:
            self.start_page()
        state = self.build_state("solo" if endpoint else "run")
        scope = page_scope("get", "api") if endpoint else page_scope("one")
        state["build_execution_scope"] = scope
        plan = state["build_task_plan"]
        plan["build_execution_scope"] = scope
        state["tasks"][1]["target_files"] = ["backend/Get.java"]
        state["tasks"][2]["target_files"] = ["backend/Save.java"]
        for task in state["tasks"]:
            plan["task_registry"][task["id"]] = deepcopy(task)
        (self.workspace / "backend").mkdir(exist_ok=True)
        for name in ("Get", "Save"):
            (self.workspace / f"backend/{name}.java").write_text("// 文件", encoding="utf-8")
        build_id = "build-" + ("b" if endpoint else "a") * 32
        execution = "api-build" if endpoint else "page-build"
        path = write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=plan)
        binding = dict(build_run_id=build_id, build_run_plan_sha256=build_task_plan_sha256(plan),
                       build_execution_scope=scope, build_run_plan_path=path)
        self.record = {**binding, "execution_run_id": execution, "execution_stage": "finalized",
                       "progress": {**binding, "active_run_id": execution, "tasks": state["tasks"],
                                    "build_summary": {"status": "completed"}}}
        write_build_execution_record(state, self.record)
        record_development_node_status(self.workspace, "api_design_readiness_gate", {
            "build_execution_scope": scope, "status": "completed", "api_design_readiness": {"ready": True}})
        record_development_node_status(self.workspace, "unit_test", {
            "build_execution_scope": scope, "status": "completed", "unit_test_decision": decision,
            "unit_test_gate_passed": True})
        saved, progress = completed_page_build(state, "test_phase_confirmation")
        test_phase_confirmation({**state, **progress, "build_task_plan": saved, "unit_test_decision": decision})
        return load_application_lifecycle(self.workspace)

    def detail(self, name="get"):
        """按完整接口身份打开详情。"""
        return endpoint_artifact_overview(str(self.workspace), "api", name)

    def legacy(self):
        """还原旧版只登记共同完成事实的工作区。"""
        lifecycle = self.complete()
        lifecycle.development_artifacts.pages["one"].last_completed_build = None
        for item in lifecycle.development_artifacts.endpoints["api"].values():
            item.last_completed_build = None
            item.prerequisite_status = item.unit_test_status = "pending"
        write_application_lifecycle(self.workspace, lifecycle)

    def test_shared_skip_and_scope(self):
        """页面跳过单测，API 共用记录，只能看见本接口任务和文件。"""
        artifacts = self.complete().development_artifacts
        item = artifacts.endpoints["api"]["get"]
        self.assertEqual((item.prerequisite_status, item.unit_test_status), ("passed", "skipped"))
        self.assertEqual(item.last_completed_build.execution_run_id, "page-build")
        self.assertEqual(item.last_completed_build, artifacts.pages["one"].last_completed_build)
        self.assertIsNone(artifacts.endpoints["api"]["other"].last_completed_build)
        detail = self.detail()
        self.assertFalse(detail["issues"])
        self.assertEqual(detail["flow"]["stage"], "completed")
        self.assertEqual([task["id"] for task in detail["tasks"]], ["task-1", "task-4"])
        self.assertEqual([f["path"] for f in detail["files"]], ["backend/Get.java"])
        self.assertFalse(any(t["retryable"] for t in detail["tasks"]))
        self.assertIsNone(completed_page_build({"workspace": str(self.workspace),
            "build_execution_scope": page_scope("get", "api")}, "unit_test"))

    def test_independent_restart_and_new_completion(self):
        """一个 API 重做时另一个仍读取原页面，独立成功后只更新自己的引用。"""
        before = self.complete(decision="run").development_artifacts
        self.assertEqual(before.endpoints["api"]["save"].unit_test_status, "completed")
        page_development_inputs(str(self.workspace), {"apiContractId": "api", "endpointId": "get", "action": "restart"})
        self.assertNotEqual(self.detail()["flow"]["stage"], "completed")
        self.assertEqual(self.detail("save")["flow"]["stage"], "completed")
        after = self.complete(endpoint=True).development_artifacts
        item = after.endpoints["api"]["get"]
        self.assertEqual(item.completed_run_id, "run")
        self.assertEqual(item.last_completed_build.execution_run_id, "api-build")
        self.assertIsNone(item.last_completed_build.source_page_id)
        self.assertEqual(self.detail()["buildExecutionRunId"], "api-build")
        self.assertEqual(after.endpoints["api"]["save"], before.endpoints["api"]["save"])
        self.assertEqual(after.pages["one"], before.pages["one"])

    def test_history_is_read_only_and_restart_wins(self):
        """历史详情只作内存关联，明确重做后不能恢复旧完成步骤。"""
        self.legacy()
        path = self.workspace / ".devagentstudio/application-lifecycle.json"
        before = path.read_bytes()
        detail = self.detail()
        self.assertEqual(detail["flow"]["stage"], "completed")
        self.assertEqual(detail["progress"]["unitTestStatus"], "skipped")
        self.assertEqual(detail["buildExecutionRunId"], "page-build")
        row = next(row for row in development_outline(str(self.workspace)) if row["target"].get("endpointId") == "get")
        self.assertEqual(row["flow"], detail["flow"])
        self.assertEqual(path.read_bytes(), before)
        page_development_inputs(str(self.workspace), {"apiContractId": "api", "endpointId": "get", "action": "restart"})
        self.assertEqual(self.detail()["flow"]["stage"], "prerequisites")

    def test_restart_source_page_keeps_verified_api_tasks(self):
        """旧页面重做后已随页完成的接口仍各自保留任务，独立重做其中之一不影响另一个。"""
        self.legacy()
        targets = {(None, "one"), ("api", "get"), ("api", "save")}
        # 仅指定夹具属于旧 JSON，实际执行、任务归属、生命周期与重新开发标记均读写磁盘。
        with patch.object(OutlineFiles, "legacy_targets", targets):
            page_development_inputs(str(self.workspace), {"action": "restart", "pageId": "one"})
            rows = {item["target"].get("endpointId"): item["flow"] for item in development_outline(str(self.workspace))}
            self.assertEqual(rows[None]["stage"], "prerequisites")
            for key in ("get", "save"):
                detail = self.detail(key)
                self.assertEqual(rows[key]["stage"], "completed")
                self.assertEqual(detail["buildExecutionRunId"], "page-build")
                self.assertEqual(detail["progress"]["unitTestStatus"], "skipped")
                self.assertFalse(any(task["retryable"] for task in detail["tasks"]))
            self.assertNotEqual(rows["other"]["stage"], "completed")
            page_development_inputs(str(self.workspace), {"apiContractId": "api", "endpointId": "get", "action": "restart"})
            self.assertEqual(self.detail()["flow"]["stage"], "prerequisites")
            self.assertFalse(self.detail()["tasks"])
            self.assertEqual(self.detail("save")["flow"]["stage"], "completed")

    def test_missing_bound_record_cannot_use_another_execution(self):
        """同一页面有另一份成功记录也不能替代已登记但丢失的原记录。"""
        from app.workspace.task_documents import build_execution_record_path
        self.complete()
        state = {"workspace": str(self.workspace)}
        path = build_execution_record_path(state, "page-build")
        path.rename(path.with_suffix(".missing"))
        write_build_execution_record(state, {**self.record, "execution_run_id": "other"})
        detail = self.detail()
        self.assertIn("tasks", detail["issues"])
        self.assertFalse(detail["tasks"])
        self.assertEqual(detail["progress"]["lastCompletedBuild"]["executionRunId"], "page-build")

    def test_reject_wrong_execution_or_failed_task(self):
        """引用错位、任务失败都不能显示其他执行的任务。"""
        self.complete()
        for change in ("build", "task"):
            record = deepcopy(self.record)
            if change == "build":
                record["build_run_id"] = "build-" + "f" * 32
            else:
                record["progress"]["tasks"][1]["status"] = "failed"
            write_build_execution_record({"workspace": str(self.workspace)}, record)
            detail = self.detail()
            self.assertIn("tasks", detail["issues"])
            self.assertFalse(detail["tasks"])

    def test_legacy_without_matching_completion_cannot_borrow(self):
        """相同接口出现在页面计划里，完成运行不同也不能继承页面单测。"""
        self.legacy()
        lifecycle = load_application_lifecycle(self.workspace)
        lifecycle.development_artifacts.endpoints["api"]["get"].last_completed_run_id = "other-run"
        write_application_lifecycle(self.workspace, lifecycle)
        detail = self.detail()
        self.assertEqual(detail["progress"]["unitTestStatus"], "pending")
        self.assertFalse(detail["tasks"])

"""旧版页面或接口重新开发只切换选中的流程，继续、确认和重试仍以真实成果为准。"""

import os
import unittest
from unittest.mock import patch

from tests import test_legacy_planning
from app.services.application_lifecycle import load_application_lifecycle
from app.services.development_outline import development_outline
from app.services.development_stage_status import record_development_node_status
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.services.legacy_page_restart import page_restart
from app.services.page_development_request import page_development_inputs
from app.workspace.task_documents import (
    build_execution_record_path, write_build_execution_record, write_build_run_task_plan_json,
)


class LegacyPageRestartTests(unittest.TestCase):
    """沿用旧版页面夹具，每次从磁盘重读目录、详情和工作流请求。"""

    def setUp(self):
        """准备真实的旧版完成登记与已收尾执行。"""
        fixture = self.fixture = test_legacy_planning.LegacyPageFlowTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.page = fixture.page
        self.root = self.page.root

    def action(self, name, **values):
        """模拟独立页面入口提交，不绑定旧会话。"""
        return page_development_inputs(str(self.root), {"pageId": "orders", "action": name, **values})

    def test_restart_before_and_after_prerequisites_never_reopens_old_verification(self):
        """立即停止、重开及检查后停止均不能跳回旧任务、旧验收或旧单测。"""
        self.assertEqual(self.fixture.flow()["legacyProgress"]["stage"], "completed")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()
                  and p.name != "application-lifecycle.json"}
        node, values = self.action("restart")
        self.assertEqual(node, "api_design_readiness_gate")
        self.assertFalse(values["retry_source_run_id"])
        self.assertEqual(self.fixture.flow(), {"stage": "prerequisites", "status": "pending", "action": "generate"})
        progress = self.page.overview()["progress"]
        self.assertEqual(progress["completedRunId"], "confirmation")
        self.assertEqual((progress["prerequisiteStatus"], progress["unitTestStatus"]), ("pending", "pending"))
        self.assertFalse(self.page.overview()["taskPlanAvailable"])
        self.assertEqual(self.page.overview()["tasks"], [])
        self.assertIsNone(page_restart(self.root, "other"))
        self.assertIsNone(page_restart(self.root, "orders", "api"))
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        record_development_node_status(self.root, node, {"status": "completed",
            "api_design_readiness": {"ready": True}, "build_execution_scope": values["build_execution_scope"]})
        self.assertEqual(self.fixture.flow(), {"stage": "planning", "status": "pending", "action": "generate"})
        for name, fields in (("verify", {"verificationDecision": "run"}), ("continue_build", {}),
                             ("unit_test", {"unitTestDecision": "skip"}), ("retry_failed_tasks", {"sourceRunId": "run-a"})):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "已失效"):
                self.action(name, **fields)
        self.page.save_pending()
        self.assertEqual(self.fixture.flow()["status"], "awaiting_confirmation")

    def test_confirmed_new_plan_and_new_execution_take_over(self):
        """同样的任务内容重新确认后进入新 Build，不能重用旧 Run 的代码和测试进度。"""
        from app.services.page_development_files import completed_page_builds
        from app.workspace.task_documents import build_task_plan_sha256
        state = {"workspace": str(self.root)}
        old = {**self.page.record, "execution_run_id": "older", "build_run_id": "build-" + "c" * 32}
        write_build_execution_record(state, old)
        self.action("restart")
        self.assertFalse(completed_page_builds(self.root, {"orders"}))
        self.page.plan["confirmed_at"] = "2026-12-10T00:00:00Z"
        self.page.save_tasks()
        self.assertEqual(self.fixture.flow(), {"stage": "build", "status": "ready", "action": "continue_build"})
        node, values = self.action("continue_build")
        self.assertEqual(node, "build")
        self.assertNotIn("retry_source_run_id", values)
        build_id = "build-" + "b" * 32
        write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=self.page.plan)
        record = self.page.record
        record.update(execution_run_id="run-b", thread_id="new-thread", build_run_id=build_id,
                      build_run_plan_sha256=build_task_plan_sha256(self.page.plan))
        record["progress"].update(build_run_id=build_id, build_run_plan_sha256=record["build_run_plan_sha256"])
        write_build_execution_record(state, record)
        # 模拟复制到另一台机器后，新执行的文件时间反而排在旧执行之前。
        os.utime(build_execution_record_path(state, "run-b"), (1700000000, 1700000000))
        self.assertEqual(self.fixture.flow()["stage"], "feature_verification")
        self.assertEqual(self.page.overview()["buildExecutionRunId"], "run-b")
        self.assertEqual(completed_page_builds(self.root, {"orders"}), {"orders": build_id})

    def test_stale_regeneration_and_invalid_restart_record_never_revive_old_tasks(self):
        """过期的重新生成请求不切换流程，记录失效时也不能借旧任务继续。"""
        self.page.save_pending()
        identity = self.fixture.flow()["confirmation"]["draftIdentity"]
        with self.assertRaisesRegex(ValueError, "待确认计划已变化"):
            self.action("regenerate", planningRunId=identity["planningRunId"], draftDigest="0" * 64)
        self.assertIsNone(page_restart(self.root, "orders"))
        self.action("regenerate", **identity)
        self.assertEqual(self.fixture.flow()["stage"], "prerequisites")
        path = next((self.page.meta / "plans/build-runs").glob("page-restart-*.json"))
        path.write_text("{}", encoding="utf-8")
        self.assertEqual(self.fixture.flow()["status"], "unavailable")
        self.assertFalse(self.page.overview()["tasks"])

    def test_continue_uses_old_interruption_until_explicit_restart(self):
        """继续未完成的开发不清除可用进度，明确从头开发才隔离旧记录。"""
        self.fixture.build(completed=False)
        _, values = self.action("continue_build")
        self.assertEqual(values["retry_source_run_id"], "run-a")
        self.assertIsNone(page_restart(self.root, "orders"))
        self.action("restart")
        self.assertEqual(self.fixture.flow()["stage"], "prerequisites")
        self.assertFalse(self.page.overview()["tasks"])

    def test_restart_only_abandons_own_pending(self):
        """其他页面的待确认草稿保持原样，当前页面的草稿沿原写入器放弃。"""
        self.page.save_pending()
        path = self.page.meta / "drafts/plans/build-task-plan.pending.json"
        old = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "其他开发目标"):
            page_development_inputs(str(self.root), {"pageId": "other", "action": "restart"})
        with self.assertRaisesRegex(ValueError, "其他开发目标"):
            page_development_inputs(str(self.root), {"apiContractId": "api", "endpointId": "api.list", "action": "restart"})
        self.assertEqual(path.read_bytes(), old)
        self.assertIsNone(page_restart(self.root, "other"))
        self.assertIsNone(page_restart(self.root, "api.list", "api"))
        self.action("restart")
        self.assertFalse(path.exists())
        self.assertEqual(self.fixture.flow()["stage"], "prerequisites")

    def test_restarting_another_page_keeps_unrecorded_steps_absent(self):
        """同一项目的另一页切换到新版时，本页即使没有单测报告也能保留原完成记录。"""
        self.page.technical["pages"].append({"pageId": "other", "references": {"endpoint_dependencies": []}})
        self.page.write("plans/technical-plan.json", self.page.technical)
        self.fixture.state["developmentArtifacts"]["pages"]["other"] = {"initialDevelopmentStatus": "pending"}
        self.page.write("application-lifecycle.json", self.fixture.state)
        page_development_inputs(str(self.root), {"pageId": "other", "action": "restart"})
        self.assertIsNotNone(page_restart(self.root, "other"))
        self.assertIsNone(page_restart(self.root, "orders"))
        self.assertEqual(self.fixture.flow()["legacyProgress"]["stage"], "completed")

    def test_busy_workspace_does_not_change_history(self):
        """真实运行互斥检查失败时，不能提前切走用户正在查看的历史进度。"""
        with patch("app.protocols.workflow.run_control.workflow_run_registry.workspace_active_runs", return_value=["active"]):
            with self.assertRaisesRegex(ValueError, "正在执行"):
                self.action("restart")
        self.assertIsNone(page_restart(self.root, "orders"))
        self.assertEqual(self.fixture.flow()["legacyProgress"]["stage"], "completed")

    def test_independent_api_history_and_restart(self):
        """相同接口 ID 按分组隔离，重做仅清本轮显示，其他页面和接口不补写检查记录。"""
        target = {"apiContractId": "api", "endpointId": "api.list"}
        self.page.plan["build_execution_scope"] = {"type": "endpoint", "apiContractId": "api", "targetId": "api.list"}
        self.page.plan["unit_graph"].update(nodes=["backend:module:api"], edges=[])
        self.page.plan["task_registry"] = {"api.list": {**self.page.plan["task_registry"]["api.list"],
            "unit_id": "backend:module:api", "deliverables": [{"target_id": "api.list"}]}}
        self.page.technical["api_contracts"].append({**self.page.technical["api_contracts"][0], "id": "API"})
        self.page.write("plans/technical-plan.json", self.page.technical)
        self.page.write("development-change-snapshot.json", {"schemaVersion": 1, "pages": {"orders": "unchanged"},
            "endpoints": {key: {"api.list": "unchanged"} for key in ("api", "API")}})
        self.fixture.state["developmentArtifacts"]["endpoints"] = {
            key: {"api.list": dict(self.fixture.previous)} for key in ("api", "API")}
        self.page.write("application-lifecycle.json", self.fixture.state)
        self.fixture.build()

        def detail():
            """实际回读独立接口详情和对应目录项，核对两处的状态及历史提示。"""
            item = endpoint_artifact_overview(str(self.root), "api", "api.list")
            row = next(row for row in development_outline(str(self.root)) if row["target"] == target)
            self.assertEqual(row["flow"], {k: item["flow"][k] for k in row["flow"]})
            return item

        with patch("app.services.page_development_files.page_plan_covers_current_input", return_value=True):
            # 汇总已完成但任务仍在等待，不能借用旧的完成登记。
            task = self.page.record["progress"]["tasks"][0]
            task["status"] = "pending"
            write_build_execution_record({"workspace": str(self.root)}, self.page.record)
            self.assertNotIn("legacyProgress", detail()["flow"])
            task["status"] = "already_satisfied"
            write_build_execution_record({"workspace": str(self.root)}, self.page.record)
            before = detail()
            self.assertEqual(before["flow"]["legacyProgress"], {"stage": "completed", "status": "completed"})
            self.assertEqual([task["id"] for task in before["tasks"]], ["api.list"])
            node, fields = page_development_inputs(str(self.root), {**target, "action": "restart"})
            self.assertEqual(node, "api_design_readiness_gate")
            self.assertEqual(fields["build_execution_scope"], self.page.plan["build_execution_scope"])
            current = detail()
            self.assertEqual(current["flow"], {"stage": "prerequisites", "status": "pending", "action": "generate"})
            self.assertFalse(current["tasks"])
            self.assertEqual(page_restart(self.root, "api.list", "api").build_run_ids, {self.page.record["build_run_id"]})
            self.assertIsNone(page_restart(self.root, "api.list", "API"))
            self.assertIsNone(page_restart(self.root, "api.list"))
            artifacts = load_application_lifecycle(self.root).development_artifacts
            self.assertIn("unit_test_status", artifacts.endpoints["api"]["api.list"].model_fields_set)
            self.assertNotIn("unit_test_status", artifacts.endpoints["API"]["api.list"].model_fields_set)
            self.assertNotIn("unit_test_status", artifacts.pages["orders"].model_fields_set)
            record_development_node_status(self.root, node, {"status": "completed",
                "api_design_readiness": {"ready": True}, "build_execution_scope": fields["build_execution_scope"]})
            self.assertEqual(detail()["flow"], {"stage": "planning", "status": "pending", "action": "generate"})
            with self.assertRaisesRegex(ValueError, "已失效"):
                page_development_inputs(str(self.root), {**target, "action": "unit_test", "unitTestDecision": "skip"})
            self.page.save_pending()
            self.assertEqual(detail()["flow"]["status"], "awaiting_confirmation")

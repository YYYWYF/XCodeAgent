"""验证产物稳定状态写盘、跨页面隔离，以及无需会话和报告的页面读取。"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from app.domain.development_artifacts import DevelopmentArtifactProgress, DevelopmentArtifactTarget
from app.services.application_lifecycle import load_application_lifecycle, application_lifecycle_path
from app.services.development_stage_status import record_development_node_status, update_development_stage_status
from app.services.feature_verification import SkippedVerification, save_report
from tests import test_page_artifacts, test_page_development


class DevelopmentStageStatusTests(test_page_artifacts.PageArtifactTests):
    """使用真实 Lifecycle 与计划文件检查稳定状态，不建立执行或会话索引。"""

    def result(self, node, **values):
        """为指定页面提交节点结论，范围只在本次调用内传递。"""
        record_development_node_status(self.root, node, {
            "build_execution_scope": {"type": "page", "targetId": "orders"}, **values,
        })

    def test_prerequisite_conclusion_survives_reconciliation_and_controls_entry(self):
        """检查通过才保存通过并进入生成；阻断和失败均不能打完成勾。"""
        from app.services.page_development_request import page_development_inputs
        for status, ready, expected in (
            ("requires_user_input", False, "blocked"), ("failed", False, "failed"),
            ("completed", True, "passed"),
        ):
            with self.subTest(status=expected):
                self.result("api_design_readiness_gate", status=status, api_design_readiness={"ready": ready})
                overview = self.overview()
                self.assertEqual(overview["progress"]["prerequisiteStatus"], expected)
                self.assertEqual(overview["flow"]["stage"], "planning" if ready else "prerequisites")
                node, _ = page_development_inputs(str(self.root), {"pageId": "orders", "action": "generate"})
                self.assertEqual(node, "inspect_workspace" if ready else "api_design_readiness_gate")
        raw = json.loads(application_lifecycle_path(self.root).read_text(encoding="utf-8"))
        progress = raw["developmentArtifacts"]["pages"]["orders"]
        self.assertEqual(progress["prerequisiteStatus"], "passed")
        self.assertEqual(set(progress) & {"buildExecutionRunId", "prerequisites", "unitTestResult"}, set())

    def test_no_running_status_is_written_and_other_page_is_unchanged(self):
        """内存过程不写成稳定状态，也不把其他页面的结果挪给当前页面。"""
        before = application_lifecycle_path(self.root).read_bytes()
        self.result("api_design_readiness_gate", status="running", api_design_readiness={"ready": True})
        self.result("unit_test", status="requires_user_input")
        self.assertEqual(application_lifecycle_path(self.root).read_bytes(), before)
        self.result("unit_test", status="completed", unit_test_gate_passed=True, unit_test_decision="skip")
        state = load_application_lifecycle(self.root)
        self.assertEqual(state.development_artifacts.pages["orders"].unit_test_status, "skipped")
        self.assertEqual(state.development_artifacts.pages["other"].unit_test_status, "pending")
        for field in ("prerequisiteStatus", "unitTestStatus"):
            with self.assertRaises(ValidationError):
                DevelopmentArtifactProgress.model_validate({field: "running"})

    def test_failed_checks_cannot_be_saved_as_successful_skip(self):
        """阻塞失败产生的自动跳过仍保留失败结论，后续真正通过才能覆盖。"""
        self.result("unit_test", status="failed", unit_test_decision="skip",
                    unit_test_gate_passed=False, unit_test_report={"passed": False})
        self.assertEqual(self.overview()["progress"]["unitTestStatus"], "failed")
        self.result("unit_test", status="completed", unit_test_decision="run", unit_test_gate_passed=True)
        self.assertEqual(self.overview()["progress"]["unitTestStatus"], "completed")

    def prepare_unit_test(self):
        """保存本页 Build 和独立的功能验收选择，让概览真实进入单测步骤。"""
        from app.services.page_task_freshness import page_task_input_digest
        # 本组专测单测结论，原项目与复制件使用同一份页面合同。
        context = {"project_plan": self.technical, "build_context": {}}
        resolver = patch("app.services.page_development_files.resolve_confirmation_context", return_value=context)
        resolver.start()
        self.addCleanup(resolver.stop)
        self.plan["task_registry"]["orders.ui"]["source_refs"] = {
            "page_input_sha256": page_task_input_digest("page:orders", self.technical)}
        self.plan["build_execution_scope"] = {"type": "page", "targetId": "orders"}
        self.save_tasks()
        test_page_development.PageDevelopmentTests.save_build(self, completed=True)
        save_report(self.root, SkippedVerification(pageId="orders", buildId=self.record["build_run_id"], skipped=True))

    def test_shared_report_cannot_replace_lifecycle_status(self):
        """共享报告被别页覆盖时，步骤状态继续读取本页 Lifecycle。"""
        self.prepare_unit_test()
        self.result("unit_test", status="completed", unit_test_decision="skip", unit_test_gate_passed=True)
        self.write("reports/unit-test-report.json", {"passed": False, "artifact_context": {
            "build_execution_scope": {"type": "page", "targetId": "other"},
        }})
        overview = self.overview()
        self.assertEqual(overview["flow"]["status"], "skipped")
        from app.services.page_development_request import page_development_inputs
        node, values = page_development_inputs(str(self.root), {"pageId": "orders", "action": "unit_test"})
        self.assertEqual(node, "test_phase_confirmation")
        self.assertTrue(values["unit_test_gate_passed"])
        self.assertEqual(values["unit_test_decision"], "skip")

    def test_project_copy_retains_status_without_report_or_checkpoint(self):
        """保留功能验收选择，单测结论不需要原机会话、单测报告或 checkpoint。"""
        self.prepare_unit_test()
        self.result("api_design_readiness_gate", status="completed", api_design_readiness={"ready": True})
        self.result("unit_test", status="completed", unit_test_decision="skip", unit_test_gate_passed=True)
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "含空格 project"
            shutil.copytree(self.root, copied, ignore=shutil.ignore_patterns("runtime", "checkpoints", "unit-test-report.json"))
            from app.services.page_artifact_overview import page_artifact_overview
            overview = page_artifact_overview(str(copied), "orders")
            self.assertEqual(overview["flow"]["status"], "skipped")
            self.assertEqual(overview["progress"]["prerequisiteStatus"], "passed")

    def test_new_generation_resets_unit_test_without_losing_prerequisite(self):
        """重新生成只重置本产物单测，不清除已保存前置结论或别页状态。"""
        target = DevelopmentArtifactTarget(type="page", pageId="orders")
        update_development_stage_status(self.root, target, prerequisite_status="passed", unit_test_status="completed")
        from app.services.page_development_request import page_development_inputs
        page_development_inputs(str(self.root), {"pageId": "orders", "action": "generate"})
        progress = self.overview()["progress"]
        self.assertEqual((progress["prerequisiteStatus"], progress["unitTestStatus"]), ("passed", "pending"))


class DevelopmentStageAgUiTests(unittest.IsolatedAsyncioTestCase):
    """经过生产 AG-UI 和 Lifecycle 节点边界验证状态，而非只测单个写入函数。"""

    async def test_prerequisite_result_is_saved_by_real_generation_flow(self):
        """没有历史通过记录时真正执行前置节点，然后把通过状态经 AG-UI 发布。"""
        from app.graph.workflow import build_graph
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from langgraph.checkpoint.memory import InMemorySaver
        fixture, _, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
        target = DevelopmentArtifactTarget(type="page", pageId="orders")
        update_development_stage_status(fixture.workspace, target, prerequisite_status="pending")
        payload["forwardedProps"]["pageDevelopment"]["action"] = "regenerate"
        graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=fixture.adapter)
        frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        saved = load_application_lifecycle(fixture.workspace).development_artifacts.pages["orders"]
        self.assertEqual(saved.prerequisite_status, "passed", frames[-2500:])
        self.assertEqual(saved.unit_test_status, "pending")
        self.assertIn('"prerequisiteStatus":"passed"', frames)

    async def test_actual_unit_node_conclusions_are_published_separately(self):
        """单测完成、正常跳过和失败通过同一生产入口写入不同稳定值。"""
        from app.graph.workflow import build_graph
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from app.services.page_development_request import confirm_page_development_plan
        from app.workspace.task_documents import write_build_execution_record, write_build_run_task_plan_json
        from langgraph.checkpoint.memory import InMemorySaver
        for decision, passed, expected in (("run", True, "completed"), ("skip", True, "skipped"), ("skip", False, "failed"), ("raise", False, "failed")):
            with self.subTest(expected=expected):
                # 跨页功能尚待另一页开发，本页可直接选择单测，不绕过待验收的功能。
                fixture, _, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self, shared=True)
                (fixture.workspace / ".devagentstudio/development-change-snapshot.json").write_text(
                    '{"pages":{"orders":"added"},"endpoints":{}}', encoding="utf-8")
                request = payload["forwardedProps"]["pageDevelopment"]
                state = confirm_page_development_plan({"workspace": str(fixture.workspace),
                    "build_execution_scope": {"type": "page", "targetId": "orders"},
                    "selectedPageId": "orders", "owner_session_id": "owner", "active_run_id": "initial", "active_thread_id": "thread",
                    "build_task_plan_confirmation": {"action": "confirm", "planning_run_id": request["planningRunId"], "draft_digest": request["draftDigest"]}})
                build_id = "build-" + "b" * 32
                path = write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=state["build_task_plan"])
                from app.workspace.task_documents import build_task_plan_sha256
                write_build_execution_record(state, {"execution_run_id": "initial", "thread_id": "thread",
                    "build_execution_scope": state["build_execution_scope"], "build_run_id": build_id,
                    "build_run_plan_path": path, "build_run_plan_sha256": build_task_plan_sha256(state["build_task_plan"]),
                    "execution_stage": "finalized", "progress": {"build_summary": {"status": "completed"}}})
                payload["forwardedProps"]["pageDevelopment"] = {"pageId": "orders", "action": "unit_test"}
                def unit_test(_state):
                    """仅替换测试命令执行；实际 AG-UI、Graph 和产物状态写入均保持生产实现。"""
                    if decision == "raise":
                        raise RuntimeError("单测命令异常")
                    return {"phase": "unit_test", "status": "completed" if passed else "failed",
                            "unit_test_decision": decision, "unit_test_gate_passed": passed,
                            "unit_test_next_action": "test_phase_confirmation" if passed else "handle_failure",
                            "unit_test_report": {"passed": passed}}
                def stop_at_completion(_state):
                    """在完成门禁前停止隔离测试，避免依赖应用其他页面的完成情况。"""
                    return {"phase": "test_phase_confirmation", "status": "requires_user_input",
                            "clarification": {"message": "检查状态已写入"}}
                with patch("app.graph.workflow.nodes.unit_test", new=unit_test), patch("app.graph.workflow.nodes.test_phase_confirmation", new=stop_at_completion):
                    graph = build_graph(checkpointer=InMemorySaver())
                    frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
                saved = load_application_lifecycle(fixture.workspace).development_artifacts.pages["orders"]
                self.assertEqual(saved.unit_test_status, expected, frames[-2500:])
                # 即便下一节点没有登记完成，成功与用户跳过也已保存，失败和异常不增加进度。
                self.assertEqual(saved.initial_development_status == "completed", passed)
                self.assertEqual(saved.last_completed_build is not None, passed)
                self.assertIn(f'"unitTestStatus":"{expected}"', frames)

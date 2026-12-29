"""验证页面流程仅使用项目文件和已保存成果，且不依赖会话 checkpoint。"""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from types import SimpleNamespace
import unittest

from tests.test_page_artifacts import PageArtifactTests
from app.workspace.prd_documents import compile_prd, persist_prd, read_prd
from app.workspace.technical_plan_documents import persist_technical
from app.services.build_plan_content import same_build_plan
from app.services.build_context_resolver import resolve_confirmation_context
from app.services.development_outline import development_outline
from app.services.page_development_request import page_development_inputs
from app.services.page_task_freshness import page_task_input_digest
from app.workspace.task_documents import (
    build_task_plan_sha256, write_build_execution_record, write_build_run_task_plan_json,
    load_pending_build_task_plan, write_pending_build_task_plan_atomic,
)


class PageDevelopmentTests(PageArtifactTests):
    """复用真实项目文件夹具，生成和执行成果均使用已有写入器。"""

    def setUp(self):
        """为当前任务计划补充明确页面范围。"""
        super().setUp()
        self.plan["build_execution_scope"] = {"type": "page", "targetId": "orders"}
        self.current_plan = {**deepcopy(self.technical), "pages": read_prd(self.meta).plan["pages"],
                             "page_implementation_contracts": [{"pageId": "orders", "productAcceptance": ["查看订单"]}]}
        self.plan["task_registry"]["orders.ui"]["source_refs"] = {
            "page_input_sha256": page_task_input_digest("page:orders", self.current_plan)}
        # 夹具隔离上游正式合同物化，任务裁剪、实际内容比较及文件读写仍使用生产实现。
        context = {"project_plan": self.current_plan, "build_context": {}}

        def fixture_context(workspace, scope, **kwargs):
            """仅隔离这个夹具的正式合同，其他独立工作区仍从其真实文件读取。"""
            if Path(workspace).resolve() == self.root.resolve():
                return context
            return resolve_confirmation_context(workspace, scope, **kwargs)

        for target in ("app.services.page_development_files.resolve_confirmation_context",
                       "app.services.page_development_request.resolve_confirmation_context",
                       "app.services.planning_refresh_recovery.resolve_confirmation_context"):
            patcher = patch(target, side_effect=fixture_context)
            patcher.start()
            self.addCleanup(patcher.stop)

    def save_pending(self):
        """使用现有草稿写入器保存真实待确认计划，不增加另一份状态文件。"""
        ids = list(self.plan["task_registry"])
        write_pending_build_task_plan_atomic({"workspace": str(self.root)}, self.plan,
            owner_session_id="session", planning_run_id="planning", workflow_run_id="workflow",
            base_confirmed_plan_digest=None, input_fingerprint="a" * 64,
            build_execution_scope=self.plan["build_execution_scope"], created_at="2026-12-06T00:00:00Z",
            planning_provenance={"schema_version": "planning-provenance.v2", "review_task_ids": ids,
                "platform_task_ids": [], "new_task_ids": ids, "reused_task_ids": []})

    def test_outline_reads_current_pending_before_detail_without_confirmation_payload(self):
        """未浏览页面也能看到待确认，正式输入变更后立即丢弃旧计划进度。"""
        self.save_pending()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with patch("app.services.planning_refresh_recovery._pending_confirmation",
                   side_effect=AssertionError("目录不生成确认卡片")):
            self.assertEqual(development_outline(str(self.root))[0], {"target": {"pageId": "orders"},
                "flow": {"stage": "planning", "status": "awaiting_confirmation", "action": "confirm"}})
            self.current_plan["page_implementation_contracts"][0]["productAcceptance"] = ["按金额排序"]
            self.assertEqual(development_outline(str(self.root))[0]["flow"],
                             {"stage": "planning", "status": "needs_regeneration", "action": "regenerate"})
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_current_tasks_not_old_change_notice_decide_regeneration(self):
        """旧变更结论不能使新任务失效；任务输入真正改变后才提示重新生成。"""
        from app.services.page_development_files import page_development_flow
        self.save_pending()
        progress = {"initialDevelopmentStatus": "completed", "changeStatus": "changed",
                    "changeReason": "旧任务已不再覆盖页面职责"}
        result = page_development_flow(self.root, "orders", progress, None)
        self.assertEqual(result["status"], "awaiting_confirmation")
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        self.current_plan["page_implementation_contracts"][0]["productAcceptance"] = ["新的页面业务要求"]
        result = page_development_flow(self.root, "orders", progress, None)
        self.assertEqual((result["stage"], result["status"], result["action"]),
                         ("planning", "needs_regeneration", "regenerate"))
        self.assertTrue(result["confirmation"]["draftIdentity"]["draftDigest"])
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})

    def test_regeneration_reuses_existing_pending_action_and_new_plan_requires_confirmation(self):
        """页面按钮使用原草稿身份重新生成，新的任务仍必须显式确认。"""
        self.save_pending()
        self.current_plan["page_implementation_contracts"][0]["productAcceptance"] = ["新的页面业务要求"]
        identity = self.overview()["flow"]["confirmation"]["draftIdentity"]
        node, _ = page_development_inputs(str(self.root), {"pageId": "orders", "action": "regenerate", **identity})
        self.assertEqual(node, "api_design_readiness_gate")
        self.assertIsNone(load_pending_build_task_plan({"workspace": str(self.root)}))
        self.plan["task_registry"]["orders.ui"]["source_refs"]["page_input_sha256"] = page_task_input_digest(
            "page:orders", self.current_plan)
        self.save_pending()
        self.assertEqual(self.overview()["flow"]["action"], "confirm")

    def test_formal_tasks_requiring_new_page_inputs_return_to_planning(self):
        """未完成的正式任务不再适用时显示生成步骤，而非继续开发旧任务。"""
        self.save_tasks()
        self.current_plan["page_implementation_contracts"][0]["productAcceptance"] = ["新的页面业务要求"]
        self.assertEqual(self.overview()["flow"]["status"], "needs_regeneration")
        self.assertEqual(self.overview()["flow"]["action"], "redevelop")

    def test_layout_ui_and_unrelated_page_changes_do_not_require_regeneration(self):
        """键序、排版、可选设计稿及其他页面变化不撤销当前任务的适用性。"""
        self.save_pending()
        self.current_plan["page_implementation_contracts"][0]["uiDesignRef"] = {"path": "new-design", "sha256": "new"}
        self.current_plan["pages"][1]["description"] = "其他页面的变化"
        self.plan = json.loads(json.dumps(self.plan, sort_keys=True, indent=4))
        self.save_pending()
        self.assertEqual(self.overview()["flow"]["status"], "awaiting_confirmation")

    def save_build(self, *, completed=False):
        """保存旧机器路径和真实任务状态，读取必须按当前工作区与 Build ID 定位。"""
        state = {"workspace": str(self.root)}
        build_id = "build-" + "a" * 32
        write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=self.plan)
        self.record = {
            "execution_run_id": "run-a", "thread_id": "deleted-local-thread",
            "build_execution_scope": self.plan["build_execution_scope"],
            "build_run_id": build_id, "build_run_plan_path": "C:\\旧电脑\\plans\\a.json",
            "build_run_plan_sha256": build_task_plan_sha256(self.plan),
            "execution_stage": "finalized" if completed else "batch_committed",
            "progress": {"active_run_id": "run-a", "tasks": list(self.plan["task_registry"].values()),
                "build_summary": {"status": "completed" if completed else "in_progress"}},
        }
        write_build_execution_record(state, self.record)

    def test_empty_generation_does_not_restore_running_or_create_checkpoint(self):
        """没有落盘候选时返回待生成，读取过程不能建立执行库。"""
        result = self.overview()
        self.assertEqual(result["flow"]["action"], "generate")
        self.assertEqual(result["flow"]["status"], "pending")
        node, _ = page_development_inputs(str(self.root), {"pageId": "orders", "action": "generate"})
        self.assertEqual(node, "api_design_readiness_gate")
        self.assertFalse((self.meta / "checkpoints").exists())

    def test_plan_comparison_ignores_layout_progress_and_confirmation_metadata(self):
        """JSON 排版、键序、任务状态、时间和确认来源不能使业务合同失效。"""
        self.save_tasks()
        self.save_build()
        other = json.loads(json.dumps(self.plan, sort_keys=True, indent=4))
        other.update(confirmed_at="2026-12-06", generated_at="later", confirmed_from={"planning_run_id": "new-id"})
        other["task_registry"]["orders.ui"].update(status="pending", updated_at="later")
        self.assertTrue(same_build_plan(self.plan, other))
        self.plan = other
        self.save_tasks()
        self.assertEqual(self.overview()["flow"]["action"], "continue_build")

    def test_unfinished_build_requires_its_plan_but_finished_build_survives_unrelated_plans(self):
        """未完成的开发不能套用另一份计划；已完成的开发只看自己的业务输入。"""
        self.save_tasks()
        self.save_build()
        self.plan["task_registry"]["orders.ui"]["description"] = "新的实现要求"
        self.save_tasks()
        self.assertEqual(self.overview()["flow"], {"stage": "planning", "status": "invalid_plan", "action": "redevelop"})
        self.save_build(completed=True)
        self.assertEqual(self.overview()["flow"]["stage"], "feature_verification")
        self.plan["build_execution_scope"] = {"type": "page", "targetId": "other"}
        self.save_tasks()
        self.assertEqual(self.overview()["flow"]["stage"], "feature_verification")
        self.assertNotIn("invalid", self.overview()["flow"]["status"])

    def test_stale_finished_build_cannot_resume_verification_or_testing(self):
        """即使正式计划已换成别的页面，也必须用本页冻结计划核对最新要求。"""
        from app.services.page_development_files import page_development_flow
        self.save_build(completed=True)
        self.assertEqual(development_outline(str(self.root))[0]["flow"]["stage"], "feature_verification")
        self.plan["build_execution_scope"] = {"type": "page", "targetId": "other"}
        self.save_tasks()
        self.current_plan["page_implementation_contracts"][0]["productAcceptance"] = ["修改后需按金额排序"]
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        expected = {"stage": "planning", "status": "needs_regeneration", "action": "redevelop"}
        self.assertEqual(development_outline(str(self.root))[0]["flow"], expected)
        self.assertEqual(self.overview()["flow"], expected)
        progress = {"initialDevelopmentStatus": "completed", "changeStatus": "changed",
                    "prerequisiteStatus": "passed", "unitTestStatus": "pending"}
        self.assertEqual(page_development_flow(self.root, "orders", progress, None), expected)
        for action in ({"action": "verify", "verificationDecision": "run"},
                       {"action": "unit_test", "unitTestDecision": "skip"}, {"action": "continue_build"}):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "已失效"):
                page_development_inputs(str(self.root), {"pageId": "orders", **action})
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        node, fields = page_development_inputs(str(self.root), {"pageId": "orders", "action": "redevelop"})
        self.assertEqual(node, "api_design_readiness_gate")
        self.assertNotIn("retry_source_run_id", fields)

    def test_continue_uses_saved_results_without_original_session(self):
        """新会话继续只定位已有 Build 文件，业务输入没有原 checkpoint 或原线程。"""
        self.save_tasks()
        self.save_build()
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        node, values = page_development_inputs(str(self.root), {"pageId": "orders", "action": "continue_build"})
        self.assertEqual(node, "build")
        self.assertEqual(values["retry_source_run_id"], "run-a")
        self.assertNotIn("active_thread_id", values)
        self.assertNotIn("active_run_id", values)
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})

    def test_stopped_build_files_offer_continue_without_failure_or_checkpoint(self):
        """停止后的待执行成果只显示继续开发，既不报错也不要求原 Graph。"""
        self.save_tasks()
        self.save_build()
        self.record["progress"]["build_summary"] = {"status": "paused", "failed": 0}
        write_build_execution_record({"workspace": str(self.root)}, self.record)
        flow = self.overview()["flow"]
        self.assertEqual((flow["stage"], flow["status"], flow["action"]), ("build", "paused", "continue_build"))
        self.assertFalse(flow["failureReason"])
        node, values = page_development_inputs(str(self.root), {"pageId": "orders", "action": "continue_build"})
        self.assertEqual(node, "build")
        self.assertEqual(values["retry_source_run_id"], "run-a")
        self.assertNotIn("resume_reference", values)
        self.assertFalse((self.meta / "checkpoints").exists())

    def test_diagnosed_plan_regeneration_checks_run_and_carries_approved_requirements(self):
        """旧执行和继续开发不能绕过重排，诊断及已确认要求仅随新规划请求传递。"""
        from app.protocols.workflow.request import workflow_run_inputs
        from tests.test_build_failure_diagnosis import FAILURE, TASK, diagnosis, plan_for

        task = self.plan["task_registry"]["orders.ui"]
        task.update(TASK, approved_revision={"acceptance": ["含税总额按分取整"]})
        self.save_tasks()
        self.save_build()
        self.record["progress"].update(build_summary={"status": "failed"}, build_results=[FAILURE],
                                       repair_task_plan=plan_for(diagnosis(), task=task, workspace=self.root.resolve()))
        write_build_execution_record({"workspace": str(self.root)}, self.record)
        flow = self.overview()["flow"]
        self.assertEqual((flow["stage"], flow["status"], flow["action"]),
                         ("planning", "needs_regeneration", "redevelop"))
        self.assertEqual(flow["failureOrigin"], "task_plan")
        for stale in ({"action": "redevelop", "sourceRunId": "other"}, {"action": "redevelop"},
                      {"action": "continue_build"}, {"action": "generate"}):
            with self.assertRaises(ValueError):
                page_development_inputs(str(self.root), {"pageId": "orders", **stale})
        parsed = workflow_run_inputs({"runId": "regen", "threadId": "orders",
            "request": "重新生成任务", "forwardedProps": {"workspaceRoot": str(self.root),
                "pageDevelopment": {"pageId": "orders", "action": "redevelop", "sourceRunId": "run-a"}}})
        self.assertIn(parsed["resume_from"], {"api_design_readiness_gate", "inspect_workspace"})
        self.assertNotIn("retry_source_run_id", parsed["resume_values"])
        self.assertNotIn("build_task_plan_confirmation", parsed["resume_values"])
        self.assertIn("含税总额按分取整", parsed["retry_guidance"].text)
        self.assertIn("前置依赖", parsed["retry_guidance"].previous_failure)

    def test_task_retry_uses_current_files_without_session_or_checkpoint(self):
        """已删除会话时仍按当前任务文件定位失败，成功任务不进入重试列表。"""
        self.plan["task_registry"]["orders.ui"].update(status="failed", failure_category="network_error",
            failure_reason="模型连接断开")
        self.save_tasks()
        self.save_build()
        overview = self.overview()
        self.assertEqual(overview["flow"]["status"], "failed")
        self.assertIn("真实页面实现任务", overview["flow"]["failureReason"])
        self.assertEqual(overview["tasks"][0]["failureReason"], "模型连接断开")
        self.assertTrue(overview["tasks"][0]["retryable"])
        node, values = page_development_inputs(str(self.root), {"pageId": "orders", "action": "retry_task",
            "taskId": "orders.ui", "sourceRunId": overview["buildExecutionRunId"]})
        self.assertEqual(node, "build")
        self.assertEqual(values["build_retry_task_ids"], ["orders.ui"])
        self.assertEqual(values["retry_source_run_id"], "run-a")
        self.assertNotIn("owner_session_id", values)
        from app.protocols.workflow.request import workflow_run_inputs
        parsed = workflow_run_inputs({"runId": "new-run", "threadId": "new-execution-thread",
            "request": "重试任务", "forwardedProps": {"workspaceRoot": str(self.root),
                "pageDevelopment": {"pageId": "orders", "action": "retry_task",
                    "taskId": "orders.ui", "sourceRunId": "run-a"}}})
        self.assertEqual(parsed["resume_from"], "build")
        self.assertFalse(parsed["resume_values"].get("owner_session_id"))
        self.assertFalse((self.meta / "checkpoints").exists())

    def test_retry_advice_is_only_current_run_input_and_uses_latest_failure(self):
        """建议仅交给选中任务，使用最新脱敏失败证据，不能进入 Graph 输入或修改项目文件。"""
        from app.protocols.workflow.request import workflow_run_inputs

        self.plan["task_registry"]["orders.ui"].update(owner="frontend", status="failed", failure_category="network_error")
        self.save_tasks()
        self.save_build()
        self.record["progress"]["build_results"] = [
            {"task_id": "orders.ui", "status": "failed", "failure_category": "network_error", "failure_reason": reason}
            for reason in ("旧失败", "新失败 token=synthetic-secret")
        ]
        write_build_execution_record({"workspace": str(self.root)}, self.record)
        overview = self.overview()
        self.assertTrue(overview["tasks"][0]["retryAdviceAvailable"])
        self.assertFalse(overview["tasks"][1]["retryAdviceAvailable"])
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        request = {"pageId": "orders", "action": "retry_task", "taskId": "orders.ui", "sourceRunId": "run-a"}
        forwarded = {"workspaceRoot": str(self.root), "pageDevelopment": {**request, "retryAdvice": " 核对空值处理 \n"}}
        parsed = workflow_run_inputs({"runId": "advice-run", "request": "重试任务", "forwardedProps": forwarded})
        advice = parsed["build_task_retry_advice"]
        self.assertEqual((advice.task_id, advice.text, advice.previous_failure),
                         ("orders.ui", "核对空值处理", "新失败 token=[REDACTED]"))
        self.assertEqual(parsed["resume_values"]["build_retry_task_ids"], ["orders.ui"])
        self.assertNotIn("核对空值处理", repr(parsed["resume_values"]))
        self.assertEqual(parsed["request"], "重试任务")
        self.assertNotIn("build_task_retry_advice", page_development_inputs(str(self.root), {**request, "retryAdvice": " \n "})[1])
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})

    def test_retry_advice_does_not_enable_deterministic_tasks_or_other_actions(self):
        """确定性执行不显示或消费建议，超长文本和批量建议仍被请求模型拒绝。"""
        from pydantic import ValidationError
        from app.services.page_development_request import PageDevelopmentRequest

        self.plan["task_registry"]["orders.ui"].update(owner="frontend", execution_strategy="deterministic",
            platform_executor="test.executor", status="failed", failure_category="network_error")
        self.save_tasks()
        self.save_build()
        task = self.overview()["tasks"][0]
        self.assertTrue(task["retryable"])
        self.assertFalse(task["retryAdviceAvailable"])
        request = {"pageId": "orders", "action": "retry_task", "taskId": "orders.ui", "sourceRunId": "run-a"}
        node, values = page_development_inputs(str(self.root), {**request, "retryAdvice": "核对配置"})
        self.assertEqual((node, values["build_retry_task_ids"]), ("build", ["orders.ui"]))
        self.assertNotIn("build_task_retry_advice", values)
        for invalid in ({**request, "retryAdvice": "字" * 4001},
                        {"pageId": "orders", "action": "retry_failed_tasks", "sourceRunId": "run-a", "retryAdvice": "建议"},
                        {"pageId": "orders", "action": "confirm", "retryAdvice": "建议"}):
            with self.subTest(action=invalid["action"]), self.assertRaises(ValidationError):
                PageDevelopmentRequest.model_validate(invalid)

    def test_bulk_retry_uses_original_selector_and_rejects_stale_source(self):
        """批量沿原筛选器选中本页失败任务，保留成功及其他页面任务并拒绝过期来源。"""
        from app.services.build_task_retry_queue import resolve_task_retry_ids
        for task_id in ("orders.ui", "other"):
            self.plan["task_registry"][task_id].update(status="failed", failure_category="runner_protocol_error")
        self.save_tasks()
        self.save_build()
        request = {"pageId": "orders", "action": "retry_failed_tasks", "sourceRunId": "run-a"}
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        node, values = page_development_inputs(str(self.root), request)
        expected = resolve_task_retry_ids({**self.record["progress"], "build_task_plan": self.plan,
            "build_execution_scope": self.plan["build_execution_scope"]}, None)
        self.assertEqual((node, values["build_retry_task_ids"]), ("build", sorted(expected)))
        self.assertEqual(expected, {"orders.ui"})
        self.assertEqual(values["retry_source_run_id"], "run-a")
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})
        with self.assertRaisesRegex(ValueError, "新的执行结果"):
            page_development_inputs(str(self.root), {**request, "sourceRunId": "stale"})
        for invalid in ({**request, "taskId": "orders.ui"}, {"pageId": "orders", "action": "retry_failed_tasks"}):
            with self.assertRaises(ValueError):
                page_development_inputs(str(self.root), invalid)
        self.record["progress"]["clarification"] = {"mode": "confirmation"}
        write_build_execution_record({"workspace": str(self.root)}, self.record)
        with self.assertRaisesRegex(ValueError, "确认"):
            page_development_inputs(str(self.root), request)

    def test_finalized_results_advance_without_reading_original_execution(self):
        """Build 成果完整时先验收功能，不查原执行是否成功或中断。"""
        self.save_tasks()
        self.save_build(completed=True)
        with patch("app.persistence.execution_recovery.get_execution", side_effect=AssertionError("不能读取原执行")):
            overview = self.overview()
            self.assertEqual(overview["flow"]["stage"], "feature_verification")
            with self.assertRaises(ValueError):
                page_development_inputs(str(self.root), {
                    "pageId": "orders", "action": "unit_test", "unitTestDecision": "skip"})
            node, values = page_development_inputs(str(self.root), {
                "pageId": "orders", "action": "verify", "verificationDecision": "run"})
        self.assertEqual(node, "feature_verification")
        self.assertEqual(values["unit_test_decision"], "")
        self.assertNotIn("active_thread_id", values)
        self.assertFalse((self.meta / "checkpoints").exists())

    def test_finalization_failure_preserves_successful_tasks_and_reports_step_reason(self):
        """开发收尾失败保留成功任务，只在代码步骤提供原因和继续入口。"""
        self.save_tasks()
        self.save_build(completed=True)
        self.record["progress"]["build_summary"] = {"status": "failed", "finalization_error": "路由配置无法写入"}
        write_build_execution_record({"workspace": str(self.root)}, self.record)
        result = self.overview()
        self.assertEqual(result["flow"]["status"], "failed")
        self.assertEqual(result["flow"]["action"], "continue_build")
        self.assertIn("路由配置无法写入", result["flow"]["failureReason"])
        self.assertEqual([item["status"] for item in result["tasks"]], ["completed", "already_satisfied"])

    def test_task_error_details_are_read_from_saved_latest_result(self):
        """任务摘要遗漏原因时仍读取该任务最新失败记录，重开后可识别要重试的任务。"""
        self.plan["task_registry"]["orders.ui"].update(status="failed", failure_category="network_error")
        self.save_tasks()
        self.save_build()
        self.record["progress"]["build_results"] = [
            {"task_id": "orders.ui", "status": "failed", "failure_category": "network_error", "failure_reason": "旧失败"},
            {"task_id": "orders.ui", "status": "failed", "failure_category": "network_error", "failure_reason": "模型连接断开"}]
        write_build_execution_record({"workspace": str(self.root)}, self.record)
        task = self.overview()["tasks"][0]
        self.assertEqual(task["title"], "真实页面实现任务")
        self.assertEqual(task["failureReason"], "模型连接断开")
        self.assertTrue(task["retryable"])

    def test_task_retry_rejects_stale_execution_and_successful_task(self):
        """旧页面上的按钮和成功任务不能控制当前执行。"""
        self.save_tasks()
        self.save_build()
        for task_id, run_id in [("orders.ui", "stale-run"), ("api.list", "run-a")]:
            with self.assertRaises(ValueError):
                page_development_inputs(str(self.root), {"pageId": "orders", "action": "retry_task",
                    "taskId": task_id, "sourceRunId": run_id})

    def test_task_retry_cannot_bypass_confirmation(self):
        """需要确认的失败继续保留门禁，不能通过行内重试直接运行。"""
        self.plan["task_registry"]["orders.ui"].update(status="failed", failure_category="network_error")
        self.save_tasks()
        self.save_build()
        self.record["progress"]["build_summary"]["status"] = "requires_confirmation"
        write_build_execution_record({"workspace": str(self.root)}, self.record)
        self.assertFalse(self.overview()["tasks"][0]["retryable"])
        with self.assertRaisesRegex(ValueError, "确认"):
            page_development_inputs(str(self.root), {"pageId": "orders", "action": "retry_task",
                "taskId": "orders.ui", "sourceRunId": "run-a"})

    def test_saved_running_task_is_pending_after_restart(self):
        """任务没有提交完成结果时，文件中的 running 不会在新电脑上冒充真实执行。"""
        self.plan["task_registry"]["orders.ui"]["status"] = "running"
        self.save_tasks()
        self.assertEqual(self.overview()["tasks"][0]["status"], "pending")

    def test_completed_build_keeps_own_tasks_and_recomputes_unit_test_slice(self):
        """其他当前计划不可读也不影响已完成 Build，单测切片从现有任务在内存重算。"""
        from app.services.page_development_files import completed_page_build
        self.save_tasks()
        self.save_build(completed=True)
        self.write("plans/build-task-plan.json", {})
        overview = self.overview()
        self.assertEqual(overview["flow"]["stage"], "feature_verification")
        self.assertNotIn("tasks", overview["issues"])
        _, restored = completed_page_build({"workspace": str(self.root),
            "build_execution_scope": self.plan["build_execution_scope"]}, "unit_test")
        self.assertEqual(set(restored["build_execution_slice"]["task_ids"]), {"orders.ui", "api.list"})
        self.assertNotIn("active_run_id", restored)

    def test_actual_live_execution_blocks_other_page_actions(self):
        """只由真实内存注册阻止启动，旧文件标签不形成运行锁。"""
        with patch("app.protocols.workflow.run_control.workflow_run_registry.workspace_active_runs", return_value=["real-run"]):
            with self.assertRaisesRegex(ValueError, "正在执行"):
                page_development_inputs(str(self.root), {"pageId": "orders", "action": "generate"})

    def test_changed_delivery_contract_is_not_metadata(self):
        """真实文件、依赖和验收要求的变化不能被宽松比较吞掉。"""
        for field, value in (("target_files", ["frontend/new.tsx"]), ("dependencies", []),
                             ("business_acceptance_checks", [{"description": "新的验收要求"}])):
            changed = deepcopy(self.plan)
            changed["task_registry"]["orders.ui"][field] = value
            self.assertFalse(same_build_plan(self.plan, changed), field)

    def test_finished_page_does_not_read_later_plan_or_old_build(self):
        """完整流程完成后无须检查当前计划和原执行文件，后续页面损坏不撤销完成事实。"""
        from app.services.page_development_files import page_development_flow
        with patch("app.services.page_development_files.page_build_record", side_effect=AssertionError("不应读取旧 Build")), \
                patch("app.services.page_development_files.page_pending_plan", side_effect=AssertionError("不应读取新计划")):
            result = page_development_flow(self.root, "orders",
                {"initialDevelopmentStatus": "completed", "changeStatus": "unchanged", "unitTestStatus": "completed"}, None)
        self.assertEqual(result, {"stage": "completed", "status": "completed", "action": None})


class PageDevelopmentConfirmationTests(unittest.IsolatedAsyncioTestCase):
    """从真实生成文件经过页面 AG-UI 入口验证确认，不替换规划输入组装或确认 authority。"""

    async def pending_page(self, scope=None, *, shared=False, owner_session_id="old-session"):
        """只用固定模型输出生成真实 Pending，正式文件、扫描及后续确认均走生产实现。"""
        from pathlib import Path
        from tests.dag_planning_baseline_fixtures import project_plan, formal_artifacts, workspace_snapshot, write_json, write_confirmed_endpoint_designs
        from tests.dag_planning_orchestrator_fixtures import model_tasks
        from tests.test_unit_generation_contracts import _policy_payload
        from tests.test_build_task_reuse_workspace import _ready_template
        from tests.test_workflow_run_control import _write_ready_workbench_lifecycle
        from app.graph.nodes.task_planning_adapter import create_async_workflow_planning_adapter
        from app.services.page_implementation_contract import materialize_technical_plan_runtime
        from app.services.unit_generation_contracts import UnitGenerationPolicy, UnitGenerationAttemptResult
        from app.services.stage_artifacts import _ARTIFACTS
        from app.persistence.checkpoints import close_workflow_checkpointer
        from app.workspace.task_documents import validate_pending_self_digest
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addAsyncCleanup(close_workflow_checkpointer)
        fixture = SimpleNamespace(workspace=Path(temporary.name), generated_jobs=[])
        from tests.frontend_design_fixtures import SimpleFrontendDesignModel

        fixture.design_model = SimpleFrontendDesignModel(fixture.workspace)
        design_patch = patch("app.services.frontend_implementation_design.create_chat_model", return_value=fixture.design_model)
        design_patch.start()
        self.addCleanup(design_patch.stop)
        plan = project_plan()
        for page in plan["pages"]:
            page["references"]["endpoint_dependencies"] = [{"endpoint_id": f"{page['pageId']}.list"}]
        artifacts = formal_artifacts(plan)
        artifacts["ui_designs"]["confirmation_status"] = "confirmed"
        # 使用当前正式产物写入器，避免两个内存视图互相覆盖 product.json。
        meta = fixture.workspace / ".devagentstudio"
        text = """# 产品概述
查看订单和客户。
# 业务参与者
- `viewer` 访问者：查看信息
# 功能需求
## 模块 `sales` 销售
### 功能 `browse` 浏览订单
查看订单。
验收项
- `list` 显示订单列表。
### 功能 `lookup` 查看客户
查看客户。
验收项
- `list` 显示客户列表。
# 页面规划
## 页面 `orders` 订单
页面目标：查看订单列表
### 功能 `browse` 浏览订单
- 信息 `items` 订单列表
## 页面 `customers` 客户
页面目标：查看客户
### 功能 `lookup` 查看客户
- 信息 `customers` 客户列表
# 权限要求
无
# 业务流程
1. 查看订单。
# 跨页验收
无"""
        if shared:
            text = text.replace("# 权限要求", """### 功能 `browse` 浏览订单
- 页面跳转 `open_orders` 打开订单列表 → `orders`
# 权限要求""")
        product = compile_prd(text, confirmed=True)
        persist_prd(meta, product, promote=True)
        from app.workspace.technical_plan_source import parse_source, render_source
        artifacts["technical_plan"] = {"artifact_type": "technical-plan", "confirmation_status": "confirmed",
                                       **parse_source(render_source(artifacts["technical_plan"]))}
        persist_technical(meta / _ARTIFACTS["technical_plan"], artifacts["technical_plan"])
        write_json(meta, _ARTIFACTS["ui_designs"], artifacts["ui_designs"])
        plan = materialize_technical_plan_runtime(artifacts["technical_plan"], product.spec,
                                                product.plan, artifacts["ui_designs"])
        write_confirmed_endpoint_designs(fixture.workspace, plan)
        _ready_template(fixture.workspace)
        _write_ready_workbench_lifecycle(str(fixture.workspace))
        snapshot_path = write_json(fixture.workspace, ".devagentstudio/cache/workspace-snapshot.json", workspace_snapshot())
        state = {"workspace": str(fixture.workspace), "project_plan": plan,
                 "workspace_snapshot_path": str(snapshot_path), "build_execution_scope": scope or {"type": "page", "targetId": "orders"},
                 "owner_session_id": owner_session_id, "active_run_id": "old-run", "active_thread_id": "old-thread"}
        from app.graph.nodes.api_design import api_design_readiness_gate
        from app.services.development_stage_status import record_development_node_status
        gate = api_design_readiness_gate(state)
        record_development_node_status(fixture.workspace, "api_design_readiness_gate", {**state, **gate})

        async def generate(job, **_):
            """只替换外部模型的文本输出，保持规划编译及确认上下文真实。"""
            fixture.generated_jobs.append(job)
            tasks = model_tasks(job)
            return UnitGenerationAttemptResult(identity=job.identity, input_fingerprint=job.context.input_fingerprint,
                raw_response=json.dumps({"tasks": tasks}), tasks=tasks)

        adapter = create_async_workflow_planning_adapter(policy=UnitGenerationPolicy(**_policy_payload()), generate_once=generate)
        fixture.adapter = adapter
        await adapter(state)
        pending = load_pending_build_task_plan(state)
        identity = validate_pending_self_digest(pending)
        return fixture, pending, {
            "runId": "page-confirm-run", "threadId": "page-confirm-thread", "request": "开发页面：订单",
            "forwardedProps": {"workspaceRoot": str(fixture.workspace), "sessionId": "brand-new-session",
                "pageDevelopment": {"pageId": "orders", "action": "confirm",
                    "planningRunId": identity.planning_run_id, "draftDigest": identity.draft_digest}},
        }

    async def test_page_agui_confirmation_starts_build_without_any_planning_node(self):
        """新会话完整入口直接执行原计划；扫描缓存变化不触发前置节点或第二次模型生成。"""
        from app.protocols.workflow.request import workflow_run_inputs
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from app.graph.workflow import build_graph
        from langgraph.checkpoint.memory import InMemorySaver
        from app.workspace.task_documents import load_confirmed_build_task_plan
        fixture, pending, payload = await self.pending_page()
        payload["forwardedProps"].pop("sessionId")
        parsed = workflow_run_inputs(payload)
        self.assertTrue(parsed["page_development"])
        self.assertEqual(parsed["resume_from"], "build")
        self.assertNotIn("resume_execution_run_id", parsed["resume_values"])
        calls = len(fixture.generated_jobs)
        visited = []

        def build(state):
            """在真实 Build 入口核对确认的仍是原任务；本例不调用代码生成模型。"""
            visited.append("build")
            self.assertEqual(state["build_task_plan"]["task_registry"], pending["task_registry"])
            self.assertEqual(state["build_task_plan"]["confirmation_status"], "confirmed")
            return {"phase": "build", "status": "requires_user_input",
                    "clarification": {"message": "测试停在 Build 入口"}}

        with patch("app.graph.workflow.nodes.build", new=build), \
                patch("app.graph.workflow.nodes.inspect_workspace", side_effect=AssertionError("不能回到扫描节点")), \
                patch("app.graph.workflow.nodes.api_design_readiness_gate", side_effect=AssertionError("不能回到前置节点")):
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=lambda state: self.fail("不能重新生成计划"))
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertEqual(visited, ["build"], frames[-2500:])
        self.assertEqual(len(fixture.generated_jobs), calls)
        self.assertIsNone(load_pending_build_task_plan({"workspace": str(fixture.workspace)}))
        self.assertEqual(load_confirmed_build_task_plan(fixture.workspace)["confirmed_from"]["draft_digest"],
                         payload["forwardedProps"]["pageDevelopment"]["draftDigest"])
        self.assertNotIn('"nodeName":"prepare_build_tasks"', frames)

    async def test_changed_business_inputs_do_not_implicitly_regenerate_after_confirm(self):
        """实际页面合同变更时拒绝确认并保留草稿，不启动 Build 或偷偷生成另一份计划。"""
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from app.graph.workflow import build_graph
        from langgraph.checkpoint.memory import InMemorySaver
        from app.workspace.task_documents import build_task_plan_pending_json_path
        fixture, _, payload = await self.pending_page()
        path = build_task_plan_pending_json_path({"workspace": str(fixture.workspace)})
        before = path.read_bytes()
        meta = fixture.workspace / ".devagentstudio"
        text = read_prd(meta).text.replace("查看订单列表", "新的页面业务要求")
        persist_prd(meta, compile_prd(text, confirmed=True), promote=True)
        calls = len(fixture.generated_jobs)
        with patch("app.graph.workflow.nodes.build", side_effect=AssertionError("不可执行过期计划")) as build:
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=lambda state: self.fail("确认不能授权重新生成"))
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        build.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(fixture.generated_jobs), calls)
        self.assertIn('"type":"RUN_ERROR"', frames)
        self.assertIn("当前页面的前端设计输入已变化", frames)

    async def test_generate_after_discard_stays_in_planning_and_waits_for_confirmation(self):
        """放弃计划后去生成只扫描当前源码并生成新任务，不重跑前置或自动进入 Build。"""
        from app.protocols.workflow.request import workflow_run_inputs
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from app.graph.workflow import build_graph
        from langgraph.checkpoint.memory import InMemorySaver
        fixture, pending, payload = await self.pending_page()
        request = payload["forwardedProps"]["pageDevelopment"]
        page_development_inputs(str(fixture.workspace), {**request, "action": "abandon"})
        request.clear()
        request.update(pageId="orders", action="generate")
        parsed = workflow_run_inputs(payload)
        self.assertEqual(parsed["resume_from"], "inspect_workspace")
        calls = len(fixture.generated_jobs)
        with patch("app.graph.workflow.nodes.api_design_readiness_gate", side_effect=AssertionError("不能重跑前置检查")), \
                patch("app.graph.workflow.nodes.build", side_effect=AssertionError("新计划必须等待确认")):
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=fixture.adapter)
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertGreater(len(fixture.generated_jobs), calls, frames[-2500:])
        generated = load_pending_build_task_plan({"workspace": str(fixture.workspace)})
        self.assertIsNotNone(generated, frames[-2500:])
        self.assertNotEqual(generated["draft_identity"]["planning_run_id"], pending["draft_identity"]["planning_run_id"])
        self.assertNotIn('"nodeName":"api_design_readiness_gate"', frames)
        self.assertNotIn('"nodeName":"build"', frames)
        self.assertNotIn('"type":"RUN_ERROR"', frames)

    async def test_file_confirmation_keeps_template_binding_gate(self):
        """按任务业务输入确认也不能跳过原模板绑定，失败保持当前草稿不变。"""
        from app.services.page_development_request import confirm_page_development_plan
        from app.workspace.task_documents import build_task_plan_pending_json_path
        fixture, _, payload = await self.pending_page()
        path = build_task_plan_pending_json_path({"workspace": str(fixture.workspace)})
        before = path.read_bytes()
        template_path = fixture.workspace / ".devagentstudio/template-state.json"
        template = json.loads(template_path.read_text())
        template["templateRevision"] = "2026.12.06.2"
        template_path.write_text(json.dumps(template), encoding="utf-8")
        request = payload["forwardedProps"]["pageDevelopment"]
        with self.assertRaisesRegex(ValueError, "template_context"):
            confirm_page_development_plan({"workspace": str(fixture.workspace), "selectedPageId": "orders",
                "build_execution_scope": {"type": "page", "targetId": "orders"},
                "owner_session_id": "new-session", "active_run_id": "new-run", "active_thread_id": "new-thread",
                "build_task_plan_confirmation": {"action": "confirm", "planning_run_id": request["planningRunId"],
                    "draft_digest": request["draftDigest"]}})
        self.assertEqual(path.read_bytes(), before)

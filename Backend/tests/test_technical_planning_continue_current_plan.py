"""真实续跑使用磁盘当前技术规划，不比较旧请求或基线指纹，失败仍属于计划阶段。"""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from app.domain.application_planning_recovery import (
    ApplicationPlanningOperation, ApplicationPlanningRecoveryBoundary, application_planning_boundary_payload,
)
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.application_page_planning import ApplicationPlanningRecoveryRequest, _prepare_start_design_revision_payload
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.technical_planning_retry import prepare_technical_planning_retry
from app.services.stage_artifacts import load_stage_artifacts
from app.protocols.planning_recovery import build_planning_recovery_stream
from app.services.planning_recovery_facts import read_planning_facts
from app.graph.application_planning_workflow import application_planning_graph_for_request
from app.workspace.plan_documents import current_technical_plan_json_path, technical_plan_json_path, technical_plan_draft_json_path
from tests.test_technical_planning_recovery_journey import TechnicalPlanningRecoveryJourneyHarness


class ContinueCurrentTechnicalPlanTests(unittest.IsolatedAsyncioTestCase):
    """保留生产包装节点、SQLite 和 AG-UI，只隔离模型生成边界。"""

    async def asyncSetUp(self):
        """准备已停止的修改请求及与其不同的当前磁盘计划。"""
        self.h = TechnicalPlanningRecoveryJourneyHarness()
        self.h.model_name = "working-model"
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings):
            await self.h.initialize_graph()
        self.config = {"configurable": {"thread_id": self.h.thread_id}}
        snapshot = await self.h.graph.aget_state(self.config)
        self.request = "调整技术方案描述，保留现有接口和页面"
        old_plan = deepcopy(self.h.candidate)
        old_plan["architecture"]["frontend"] = "checkpoint 中的旧计划"
        self.disk_plan = deepcopy(self.h.candidate)
        self.disk_plan["architecture"]["frontend"] = "磁盘当前计划"
        self.disk_plan["confirmation_status"] = "pending_user_confirmation"
        boundary = application_planning_boundary_payload(operation_id="continue-modification",
            operation=ApplicationPlanningOperation.REPAIR, boundary=ApplicationPlanningRecoveryBoundary.GENERATION_READY)
        # 当前用户现场中可能仍带着此前写入的诊断；它们不再参与读取或续跑资格。
        boundary.update(baselineSha256="0" * 64, requestSha256="1" * 64)
        state = {**snapshot.values, "request": self.request, "design_change_generation_request": self.request,
            "technical_plan": old_plan, "technical_plan_baseline": old_plan,
            "technical_plan_baseline_origin": "resumed", "application_planning_recovery_boundary": boundary,
            "phase": "technical_planning_generate", "status": "running"}
        await self.h.graph.aupdate_state(self.config, state, as_node="technical_planning_begin")
        self.path = current_technical_plan_json_path(state)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.disk_plan, ensure_ascii=False), encoding="utf-8")
        self.metadata = self.h.workspace / ".devagentstudio/application-lifecycle.json"
        self.before = self.metadata.read_bytes()

    async def asyncTearDown(self):
        """释放本例实际保存器，不操作用户的 Electron 或后台任务。"""
        await close_workflow_checkpointer_for_workspace(workspace=str(self.h.workspace), project_id=self.h.project_id)
        self.h.close()

    async def continue_stream(self, run_id):
        """只提交原 Thread 和新的 Run ID，沿生产继续接口执行保存的节点。"""
        request = ApplicationPlanningRecoveryRequest(action="continue", workspaceRoot=str(self.h.workspace), applicationId=self.h.project_id)
        frames = [frame async for frame in build_planning_recovery_stream(graph=self.h.graph,
            payload={"threadId": self.h.thread_id, "runId": run_id, "request": "继续生成",
                     "forwardedProps": {"workspaceRoot": str(self.h.workspace)}}, request=request, accept="text/event-stream")]
        return [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]

    async def test_continue_uses_current_disk_and_original_request_then_waits_for_confirmation(self):
        """旧内容不匹配也进入模型，当前磁盘是修改基础，新结果仍停在原技术规划确认卡。"""
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), \
             patch("app.graph.nodes.application_technical_planning.resolve_technical_plan_revision_scope", return_value=({}, {}, [])), \
             patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision",
                   return_value=(deepcopy(self.h.candidate), [])) as model:
            events = await self.continue_stream("continue-current-plan")
        first = next(event["value"] for event in events if event.get("name") == "workflow-run")
        self.assertEqual(first["summary"]["phase"], "technical_planning_generate")
        self.assertEqual(first["state"]["phase"], "technical_planning_generate")
        terminal = [event["value"] for event in events if event.get("name") == "workflow-run"][-1]
        self.assertTrue(model.called, str(terminal["summary"]) + str(terminal["state"].get("clarification")))
        model.assert_called_once()
        self.assertEqual(model.call_args.args[2], self.disk_plan)
        self.assertEqual(model.call_args.args[3], self.request)
        snapshot = await self.h.graph.aget_state(self.config)
        self.assertEqual(snapshot.values["active_run_id"], "continue-current-plan")
        self.assertEqual(snapshot.values["request"], self.request)
        self.assertEqual(snapshot.next, ("technical_planning_review",))
        facts = await read_planning_facts(str(self.h.workspace), self.h.thread_id, self.h.graph, snapshot=snapshot)
        self.assertTrue(facts.waiting)
        self.assertEqual(snapshot.values["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertNotIn("baselineSha256", snapshot.values["application_planning_recovery_boundary"])
        self.assertNotIn("requestSha256", snapshot.values["application_planning_recovery_boundary"])
        self.assertTrue(any(event["type"] == "RUN_FINISHED" for event in events))
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        self.assertEqual(self.metadata.read_bytes(), self.before)

    async def test_generation_failure_keeps_actual_planning_phase(self):
        """真实模型调用失败时沿用技术生成节点，不能投影成通用 failed 导致切到开发。"""
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), \
             patch("app.graph.nodes.application_technical_planning.resolve_technical_plan_revision_scope", return_value=({}, {}, [])), \
             patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision",
                   side_effect=ValueError("本次生成失败")) as model:
            events = await self.continue_stream("continue-failed-plan")
        terminal = [event["value"] for event in events if event.get("name") == "workflow-run"][-1]
        self.assertTrue(model.called, str(terminal["summary"]) + str(terminal["state"].get("clarification")))
        model.assert_called_once()
        workflows = [event["value"] for event in events if event.get("name") == "workflow-run"]
        failed = next(workflow for workflow in reversed(workflows) if workflow["summary"]["status"] == "failed")
        self.assertEqual(failed["summary"]["phase"], "technical_planning_generate")
        self.assertEqual(failed["state"]["phase"], "technical_planning_generate")
        self.assertIn("本次生成失败", failed["summary"]["message"])
        self.assertEqual(json.loads(self.path.read_text()), self.disk_plan)
        self.assertEqual(self.metadata.read_bytes(), self.before)

    async def test_new_development_revision_uses_formal_plan_and_overwrites_old_draft(self):
        """从开发重新发起时只用正式计划，保留旧草稿直到新稿覆盖，同轮补充再读新稿。"""
        workspace = str(self.h.workspace)
        formal = deepcopy(self.h.candidate)
        formal["confirmation_status"] = "confirmed"
        formal["architecture"]["frontend"] = "已确认的正式技术方案"
        formal_path = technical_plan_json_path({"workspace": workspace})
        formal_path.parent.mkdir(parents=True, exist_ok=True)
        formal_path.write_text(json.dumps(formal, ensure_ascii=False), encoding="utf-8")
        draft_path = technical_plan_draft_json_path({"workspace": workspace})
        draft_path.parent.mkdir(parents=True, exist_ok=True)
        draft_path.write_text(json.dumps(self.disk_plan, ensure_ascii=False), encoding="utf-8")
        old_draft = draft_path.read_bytes()
        formal_bytes = formal_path.read_bytes()
        original_request = "从开发阶段重新修改技术方案，不继承上一轮草稿"
        impact = {"interactionId": "new-impact", "formalBranch": "workbench_plan_revision",
            "earliestArtifact": "technical-plan"}
        await self.h.graph.aupdate_state(self.config, {"revision_impact": impact,
            "request": original_request, "change_target": {"type": "application"}}, as_node="technical_planning_begin")
        payload = {"threadId": "new-technical-revision", "runId": "new-revision-run",
            "forwardedProps": {"application": {"id": self.h.project_id, "workspaceRoot": workspace},
                "workspaceRoot": workspace}}
        raw = {"source": "conversation_handoff", "formalBranch": "workbench_plan_revision",
            "sourceThreadId": self.h.thread_id, "sourceRunId": "development-request",
            "target": {"type": "application"}, "request": original_request,
            "confirmedImpact": {"interactionId": "new-impact"}}
        generated = deepcopy(self.h.candidate)
        generated["architecture"]["frontend"] = "新一轮生成的技术方案"

        def generate(state, requirement, baseline, request):
            """在真实模型边界检查输入，旧草稿不需要清理或比较即可继续。"""
            self.assertEqual(baseline["architecture"]["frontend"], formal["architecture"]["frontend"])
            self.assertEqual(request, original_request)
            self.assertEqual(draft_path.read_bytes(), old_draft)
            return deepcopy(generated), []

        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings):
            prepared, state = await _prepare_start_design_revision_payload(payload, raw)
            self.assertFalse(state.get("clarification"))
            self.assertNotIn("application_planning_interrupt", state)
            self.assertNotIn("planning_stage_handoff", state)
            self.assertEqual(state["technical_plan"]["architecture"]["frontend"], formal["architecture"]["frontend"])
            self.assertEqual(draft_path.read_bytes(), old_draft)
            with patch("app.graph.nodes.application_technical_planning.resolve_technical_plan_revision_scope",
                       return_value=({}, {}, [])), \
                 patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision",
                       side_effect=generate) as model:
                frames = [frame async for frame in build_workflow_ag_ui_stream(graph=self.h.graph,
                    payload=prepared, accept="text/event-stream", _server_resume_state=state)]
        events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]
        model.assert_called_once()
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events), str(events[-2:]))
        snapshot = await self.h.graph.aget_state({"configurable": {"thread_id": payload["threadId"]}})
        self.assertEqual(snapshot.next, ("technical_planning_review",))
        self.assertFalse(snapshot.values.get("planning_stage_handoff"))
        self.assertNotIn("technical_plan", snapshot.values["formal_revision_pending_artifacts"])
        self.assertEqual(json.loads(draft_path.read_text())["architecture"]["frontend"], generated["architecture"]["frontend"])
        self.assertEqual(formal_path.read_bytes(), formal_bytes)
        follow_up = prepare_technical_planning_retry(dict(snapshot.values), new_request="继续微调本轮方案")
        self.assertEqual(follow_up["technical_plan"]["architecture"]["frontend"], generated["architecture"]["frontend"])
        self.assertEqual(self.metadata.read_bytes(), self.before)

    async def test_cold_continue_commits_saved_candidate_without_generating_again(self):
        """二次修改退出前候选已保存、调度仍指向生成时，重开直接提交候选并保留原确认卡。"""
        snapshot = await self.h.graph.aget_state(self.config)
        candidate = deepcopy(self.h.candidate)
        candidate["architecture"]["frontend"] = "退出前已经生成的新方案"
        state = {**snapshot.values, "technical_plan_candidate": candidate,
            "technical_plan_candidate_diff": candidate, "phase": "technical_planning_generate",
            "status": "running", "application_planning_recovery_boundary": application_planning_boundary_payload(
                operation_id="saved-candidate", operation=ApplicationPlanningOperation.REPAIR,
                boundary=ApplicationPlanningRecoveryBoundary.CANDIDATE_COMMITTED, candidate=candidate)}
        # 复现截图：产物已有，Graph 的待执行节点仍是 generate；不能被该旧位置挡住。
        await self.h.graph.aupdate_state(self.config, state, as_node="technical_planning_begin")
        await close_workflow_checkpointer_for_workspace(workspace=str(self.h.workspace), project_id=self.h.project_id)
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings):
            self.h.graph = await application_planning_graph_for_request(
                workspace=str(self.h.workspace), project_id=self.h.project_id)
        facts = await read_planning_facts(str(self.h.workspace), self.h.thread_id, self.h.graph)
        self.assertEqual(facts.origin, "checkpoint")
        self.assertEqual(facts.node, "technical_planning_commit")
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), \
             patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision",
                   side_effect=AssertionError("已有候选不能重新调用模型")) as model:
            events = await self.continue_stream("continue-saved-candidate")
        model.assert_not_called()
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        restored = await self.h.graph.aget_state(self.config)
        self.assertEqual(restored.next, ("technical_planning_review",))
        self.assertEqual(restored.values["technical_plan"]["architecture"]["frontend"], candidate["architecture"]["frontend"])
        self.assertEqual(restored.values["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(restored.values["request"], self.request)
        self.assertEqual(self.metadata.read_bytes(), self.before)

    async def test_new_revision_interrupted_before_draft_keeps_formal_input_after_reopen(self):
        """新一轮尚未写出草稿就退出，重开仍以正式计划继续，不读原处留下的旧稿。"""
        formal = deepcopy(self.h.candidate)
        formal["confirmation_status"] = "confirmed"
        formal["architecture"]["frontend"] = "新修订的正式输入"
        formal_path = technical_plan_json_path({"workspace": str(self.h.workspace)})
        formal_path.parent.mkdir(parents=True, exist_ok=True)
        formal_path.write_text(json.dumps(formal, ensure_ascii=False), encoding="utf-8")
        snapshot = await self.h.graph.aget_state(self.config)
        await self.h.graph.aupdate_state(self.config, {**snapshot.values,
            "formal_revision_pending_artifacts": ["technical_plan"]}, as_node="technical_planning_begin")
        await close_workflow_checkpointer_for_workspace(workspace=str(self.h.workspace), project_id=self.h.project_id)
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings):
            self.h.graph = await application_planning_graph_for_request(
                workspace=str(self.h.workspace), project_id=self.h.project_id)
            with patch("app.graph.nodes.application_technical_planning.resolve_technical_plan_revision_scope",
                       return_value=({}, {}, [])), \
                 patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision",
                       return_value=(deepcopy(self.h.candidate), [])) as model:
                await self.continue_stream("continue-new-formal-revision")
        model.assert_called_once()
        self.assertEqual(model.call_args.args[2]["architecture"]["frontend"], formal["architecture"]["frontend"])
        self.assertEqual(model.call_args.args[3], self.request)
        restored = await self.h.graph.aget_state(self.config)
        self.assertEqual(restored.next, ("technical_planning_review",))
        self.assertEqual(restored.values["technical_plan_baseline_origin"], "resumed")
        self.assertEqual(self.metadata.read_bytes(), self.before)

    async def test_new_revision_reads_formal_upstream_without_touching_old_drafts(self):
        """新修订读取正式需求及产品规划，磁盘上留下的旧草稿无需处理或校验。"""
        workspace = str(self.h.workspace)
        root = self.h.workspace / ".devagentstudio"
        for relative in ("specs/requirement-spec.json", "plans/product-plan.json"):
            draft = root / "drafts" / relative
            draft.parent.mkdir(parents=True, exist_ok=True)
            draft.write_text("尚未完成的旧草稿", encoding="utf-8")
        state = {"workspace": workspace, "workflow_scope": "application_planning",
            "formal_revision_pending_artifacts": ["requirement_spec", "product_plan", "technical_plan"]}
        for node in ("requirements", "product_planning", "technical_planning_begin"):
            fields = load_stage_artifacts(state, node)
            self.assertEqual(fields["requirement_spec_json_path"], str(root / "specs/requirement-spec.json"))
            if node != "requirements":
                self.assertEqual(fields["product_plan_json_path"], str(root / "plans/product-plan.json"))
        self.assertEqual((root / "drafts/specs/requirement-spec.json").read_text(), "尚未完成的旧草稿")
        self.assertEqual(self.metadata.read_bytes(), self.before)

    async def test_continue_without_candidate_ignores_boundary_label(self):
        """没有新候选时继续生成，旧 boundary 标签不成为恢复门槛。"""
        snapshot = await self.h.graph.aget_state(self.config)
        state = {**snapshot.values, "technical_plan_candidate": {},
            "application_planning_recovery_boundary": application_planning_boundary_payload(
                operation_id="stale-label", operation=ApplicationPlanningOperation.REPAIR,
                boundary=ApplicationPlanningRecoveryBoundary.ARTIFACT_COMMITTED)}
        await self.h.graph.aupdate_state(self.config, state, as_node="technical_planning_begin")
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), \
             patch("app.graph.nodes.application_technical_planning.resolve_technical_plan_revision_scope", return_value=({}, {}, [])), \
             patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision",
                   return_value=(deepcopy(self.h.candidate), [])) as model:
            events = await self.continue_stream("continue-with-current-facts")
        model.assert_called_once()
        self.assertEqual(model.call_args.args[3], self.request)
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        self.assertEqual((await self.h.graph.aget_state(self.config)).next, ("technical_planning_review",))

    async def test_live_runtime_precedes_saved_candidate(self):
        """实时生成尚未退出时仍展示当前运行，不被 checkpoint 中的候选提前推进。"""
        import asyncio
        from app.protocols.workflow.run_control import workflow_run_registry
        snapshot = await self.h.graph.aget_state(self.config)
        await self.h.graph.aupdate_state(self.config, {**snapshot.values,
            "active_run_id": "live-technical-run", "technical_plan_candidate": self.h.candidate},
            as_node="technical_planning_begin")
        workflow_run_registry.register("live-technical-run", asyncio.current_task(),
            workspace=str(self.h.workspace), thread_id=self.h.thread_id)
        try:
            facts = await read_planning_facts(str(self.h.workspace), self.h.thread_id, self.h.graph)
            self.assertEqual(facts.origin, "runtime")
            self.assertTrue(facts.running)
            self.assertEqual(facts.node, "technical_planning_generate")
        finally:
            workflow_run_registry.unregister("live-technical-run")

    async def test_saved_candidate_does_not_require_boundary_metadata(self):
        """候选和原请求足以继续保存，不因缺少 boundary 元数据拒绝用户。"""
        snapshot = await self.h.graph.aget_state(self.config)
        await self.h.graph.aupdate_state(self.config, {**snapshot.values,
            "technical_plan_candidate": deepcopy(self.h.candidate),
            "application_planning_recovery_boundary": {}}, as_node="technical_planning_begin")
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), \
             patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision",
                   side_effect=AssertionError("已保存候选不能重复生成")) as model:
            events = await self.continue_stream("continue-without-boundary")
        model.assert_not_called()
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        snapshot = await self.h.graph.aget_state(self.config)
        self.assertEqual(snapshot.next, ("technical_planning_review",))
        self.assertEqual(snapshot.values["request"], self.request)
        self.assertEqual(self.metadata.read_bytes(), self.before)

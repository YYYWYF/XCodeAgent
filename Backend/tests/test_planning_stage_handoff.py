"""验证独立阶段线程的真实 Graph 确认门、单一归属和重复提交。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver

from app.graph.application_planning_workflow import build_application_planning_graph
from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.protocols.planning_stage_handoff import PlanningStageHandoffRequest, handoff_planning_stage
from app.services.application_lifecycle import load_application_lifecycle
from tests.test_application_page_planning import _confirmed_state, _write_planning_stage_entry_lifecycle


class PlanningStageHandoffTests(unittest.IsolatedAsyncioTestCase):
    """新线程只承接最新正式上下文，旧线程不能继续推进或产生第二份有效分支。"""

    async def asyncSetUp(self):
        """准备真实的等待进入技术规划审阅门。"""

        self.directory = tempfile.TemporaryDirectory()
        self.workspace = Path(self.directory.name)
        self.source = "design-thread"
        self.target = "plan-thread"
        self.graph = build_application_planning_graph(checkpointer=InMemorySaver())
        _write_planning_stage_entry_lifecycle(self.workspace)
        state = _confirmed_state(self.workspace)
        state.update(active_run_id="design-run", active_thread_id=self.source, resume_from="planning_stage_entry",
                     project_id=self.workspace.name, workflow_scope="application_planning", request="任务中心", timeline=["old-history"])
        await self.graph.ainvoke(state, {"configurable": {"thread_id": self.source}})
        self.lifecycle = load_application_lifecycle(self.workspace)
        self.request = PlanningStageHandoffRequest(workspaceRoot=str(self.workspace), applicationId=self.workspace.name,
            sourceThreadId=self.source, sourceRunId="design-run", targetPhase="planning")

    async def asyncTearDown(self):
        """清理本测试创建的临时工作区。"""

        self.directory.cleanup()

    async def test_handoff_preserves_gate_and_confirmed_artifacts_without_generating(self):
        """设计到技术使用独立 Graph thread，未消费入口确认，也不调用模型。"""

        source = await self.graph.aget_state({"configurable": {"thread_id": self.source}})
        with patch("app.graph.nodes.planning._generate_valid_technical_plan") as generate:
            workflow = await handoff_planning_stage(self.graph, self.request, self.target)
        generate.assert_not_called()
        target = await self.graph.aget_state({"configurable": {"thread_id": self.target}})
        self.assertEqual(workflow["threadId"], self.target)
        self.assertEqual(target.values["requirement_spec"], source.values["requirement_spec"])
        self.assertEqual(target.values["product_plan"], source.values["product_plan"])
        self.assertNotIn("old-history", target.values.get("timeline", []))
        self.assertNotEqual(target.values["active_run_id"], "design-run")
        old_gate = application_planning_interrupt_from_snapshot(source)
        new_gate = application_planning_interrupt_from_snapshot(target)
        self.assertEqual(new_gate["gateId"], old_gate["gateId"])
        self.assertEqual(load_application_lifecycle(self.workspace), self.lifecycle)
        self.assertEqual(target.values["planning_scope_id"], self.source)
        self.assertEqual(workflow["state"]["planningScopeId"], self.source)
        self.assertEqual(source.config, (await self.graph.aget_state(source.config)).config)

    async def test_replay_returns_same_target_and_keeps_checkpoint_scope(self):
        """断线重试复用同一目标，阶段交接仅承接 checkpoint 而不修改共享状态。"""

        first = await handoff_planning_stage(self.graph, self.request, self.target)
        again = await handoff_planning_stage(self.graph, self.request, self.target)
        self.assertEqual(first["runId"], again["runId"])
        await handoff_planning_stage(self.graph, self.request.model_copy(update={
            "sourceThreadId": self.target, "sourceRunId": first["runId"], "targetPhase": "product"
        }), "another-design-thread")
        next_stage = await self.graph.aget_state({"configurable": {"thread_id": "another-design-thread"}})
        self.assertEqual(next_stage.values["planning_scope_id"], self.source)
        self.assertEqual(load_application_lifecycle(self.workspace), self.lifecycle)

    async def test_same_thread_and_old_run_do_not_add_recovery_admission(self):
        """同 Thread 或旧 Run 标记不增加继续校验，节点来自实际 checkpoint。"""

        current = await handoff_planning_stage(self.graph, self.request, self.source)
        self.assertEqual(current["threadId"], self.source)
        await handoff_planning_stage(self.graph, self.request.model_copy(update={"sourceRunId": "old-run"}), self.target)
        self.assertEqual(load_application_lifecycle(self.workspace), self.lifecycle)

    async def test_protocol_reports_complete_ag_ui_lifecycle(self):
        """交接成功和业务拒绝均产生标准消息、结果、快照和运行终态。"""

        for phase, status in (("planning", "completed"), ("invalid-phase", "failed")):
            frames = [frame async for frame in build_application_page_planning_ag_ui_stream(graph=self.graph,
                payload={"threadId": self.target, "forwardedProps": {"planningStageHandoff": {
                    **self.request.model_dump(), "targetPhase": phase}}})]
            events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]
            self.assertEqual(events[0]["type"], "RUN_STARTED")
            self.assertEqual(events[-1]["type"], "RUN_FINISHED")
            self.assertTrue(any(event["type"] == "STATE_SNAPSHOT" for event in events))
            result = next(event["value"] for event in events if event.get("name") == "planning-stage-handoff")
            self.assertEqual(result["status"], status)

    async def test_finished_or_stopped_template_returns_to_design_entry(self):
        """模板完成或停止后，目标设计线程重建原生入口，不执行生成或改写来源。"""

        source_config = {"configurable": {"thread_id": self.source}}
        request = self.request.model_copy(update={"targetPhase": "product"})
        technical_path = self.workspace / ".devagentstudio/plans/technical-plan.json"
        original_plan = technical_path.read_bytes()
        for status in ("completed", "failed"):
            with self.subTest(template_status=status):
                await self.graph.aupdate_state(source_config, {
                    "phase": "template_preparation", "status": status, "resume_from": "",
                    "template_bootstrap": {"status": status, "error": "模板生成失败" if status == "failed" else ""},
                    "template_preparation": {"status": status}, "template_reconcile_pending": True,
                    "technical_plan_diff": {"summary": "旧技术规划"},
                }, as_node="template_reconcile")
                source = await self.graph.aget_state(source_config)
                target_thread = f"design-after-template-{status}"
                with (
                    patch("app.services.application_planning_template.pending_template_node", return_value="completed"),
                    patch("app.graph.nodes.planning._generate_valid_technical_plan") as generate,
                ):
                    workflow = await handoff_planning_stage(self.graph, request, target_thread)
                generate.assert_not_called()
                target = await self.graph.aget_state({"configurable": {"thread_id": target_thread}})
                self.assertEqual(workflow["threadId"], target_thread)
                self.assertEqual(workflow["summary"]["phase"], "planning_stage_entry")
                self.assertEqual(workflow["summary"]["status"], "requires_user_input")
                self.assertEqual(workflow["state"]["planning_stage_handoff"]["targetPhase"], "product")
                self.assertEqual(target.next, ("planning_stage_entry",))
                gate = application_planning_interrupt_from_snapshot(target)
                self.assertEqual(gate["clarification"]["mode"], "planning_stage_entry_confirmation")
                for key in ("technical_plan", "technical_plan_diff", "template_bootstrap", "template_preparation", "template_reconcile_pending"):
                    self.assertFalse(target.values.get(key), key)
                for key in ("requirement_spec", "product_plan", "ui_designs"):
                    self.assertEqual(target.values[key], source.values[key])
                self.assertEqual((await self.graph.aget_state(source_config)).config, source.config)
                self.assertEqual(technical_path.read_bytes(), original_plan)
                self.assertEqual(load_application_lifecycle(self.workspace), self.lifecycle)

    async def test_development_entered_cannot_reopen_design_via_stage_handoff(self):
        """已进入开发的历史规划不能借普通阶段交接绕过正式修订入口。"""

        source_config = {"configurable": {"thread_id": self.source}}
        await self.graph.aupdate_state(source_config, {
            "phase": "completed", "status": "completed", "resume_from": "", "planning_development_entered": True,
        }, as_node="template_reconcile")
        request = self.request.model_copy(update={"targetPhase": "product"})
        with self.assertRaisesRegex(ValueError, "开发阶段提出"):
            await handoff_planning_stage(self.graph, request, self.target)
        target = await self.graph.aget_state({"configurable": {"thread_id": self.target}})
        self.assertFalse(target.values)


    async def test_formal_revision_changes_thread_without_changing_source_or_change(self):
        """设计修订交给技术线程只更新执行归属，保留原开发来源、changeId 与目标。"""

        from app.domain.application_revision import ActiveFormalRevision
        from app.services.application_lifecycle import write_application_lifecycle
        current = load_application_lifecycle(self.workspace)
        active = ActiveFormalRevision(changeId="change-A", formalBranch="design_stage_revision",
            sourceThreadId="development-source", sourceRunId="development-run", request="修改需求",
            target={"type": "application"}, impactInteractionId="impact-A", planningThreadId=self.source,
            status="design_planning", currentArtifact="ui-design", remainingArtifacts=["technical-plan"])
        write_application_lifecycle(self.workspace, current.model_copy(update={"active_formal_revision": active}))
        await handoff_planning_stage(self.graph, self.request, self.target)
        updated = load_application_lifecycle(self.workspace).active_formal_revision
        self.assertEqual(updated.planning_thread_id, self.source)
        self.assertEqual(updated.change_id, active.change_id)
        self.assertEqual(updated.source_thread_id, active.source_thread_id)
        self.assertEqual(updated.target, active.target)

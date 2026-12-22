"""验证开发前恢复不依赖 lifecycle 的运行、版本和哈希镜像。"""

import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt

from app.graph.state import ProjectState
from app.domain.application_lifecycle import ApplicationLifecycleStage, ApplicationLifecycleStatus
from app.persistence.checkpoints import workflow_checkpointer, close_workflow_checkpointer_for_workspace
from app.protocols.application_page_planning import ApplicationPlanningRecoveryRequest
from app.protocols.planning_recovery import build_planning_recovery_stream
from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle, load_application_lifecycle
from app.services.planning_recovery_facts import read_planning_facts, planning_fact_payload, planning_continue_projection


def _entry(state):
    """提供真实 checkpoint 入口，不调用任何模型。"""
    return {}


def _generate(state):
    """用保存的业务输入作为可观测结果，检查继续时没有丢失上下文。"""
    return {"request": state["request"], "message": "已继续：" + state["request"], "status": "completed"}


def _review(state):
    """保留原生确认门，确保停止后读取不会把它替换成生成入口。"""
    interrupt({"type": "application_planning_review", "phase": "technical_planning", "artifact": "technical_plan",
               "gateId": "original-gate", "artifactRevision": "current-draft",
               "clarification": {"mode": "technical_plan_confirmation", "message": "请确认原稿。"}})
    return {}


class PlanningRecoveryFactsTests(unittest.IsolatedAsyncioTestCase):
    """在真实 SQLite 和隔离工程中覆盖停止、重开、原确认门与新电脑。"""

    def setUp(self):
        """只建立最小应用元数据，故意留下与现场不一致的生命周期阶段。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        state = create_application_lifecycle(application_id="app", application_name="恢复测试")
        state = state.model_copy(update={"revision": 77})
        write_application_lifecycle(self.workspace, state)

    async def asyncTearDown(self):
        """关闭本次隔离工作区的 SQLite 连接。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    async def graph(self, review=False):
        """使用生产同款 SQLite 保存器建立生成或确认图。"""
        builder = StateGraph(ProjectState)
        builder.add_node("workflow_entry", _entry)
        builder.add_node("requirements", _review if review else _generate)
        builder.add_edge(START, "workflow_entry")
        builder.add_edge("workflow_entry", "requirements")
        builder.add_edge("requirements", END)
        return builder.compile(checkpointer=await workflow_checkpointer(workspace=self.workspace))

    async def test_checkpoint_node_and_context_win_over_lifecycle(self):
        """元数据已就绪也不能遮掉停止在生成前的实际节点和输入。"""
        graph = await self.graph()
        await graph.aupdate_state({"configurable": {"thread_id": "thread"}},
            {"workspace": self.workspace, "request": "保留这次修改", "active_run_id": "old", "phase": "requirements", "status": "running"},
            as_node="workflow_entry")
        facts = await read_planning_facts(self.workspace, "thread", graph)
        self.assertEqual(facts.node, "requirements")
        self.assertEqual(facts.values["request"], "保留这次修改")
        self.assertTrue((await planning_continue_projection(facts, "thread")).can_continue)
        payload = planning_fact_payload(facts, "thread")
        self.assertEqual(payload["status"], "stopped")
        self.assertNotIn("lifecycle", payload)

    async def test_continue_reexecutes_with_facts_without_recovery_credentials(self):
        """只带工作区和 Thread 即能执行原节点，不提交 hash、revision、Run 或 token。"""
        graph = await self.graph()
        await graph.aupdate_state({"configurable": {"thread_id": "thread"}},
            {"workspace": self.workspace, "project_id": "app", "request": "原始业务要求", "active_run_id": "old", "phase": "requirements"},
            as_node="workflow_entry")
        frames = [frame async for frame in build_planning_recovery_stream(graph=graph,
            payload={"threadId": "thread", "runId": "new-run"}, accept=None,
            request=ApplicationPlanningRecoveryRequest(action="continue", workspaceRoot=self.workspace, applicationId="app"))]
        self.assertFalse(any('"type":"RUN_ERROR"' in frame for frame in frames), "".join(frames)[-5000:])
        saved = await graph.aget_state({"configurable": {"thread_id": "thread"}})
        self.assertEqual(saved.values["message"], "已继续：原始业务要求")

    async def test_confirmation_remains_confirmation_after_stop_or_reopen(self):
        """有原生确认中断时不需要执行索引或 lifecycle 的 awaiting_user 镜像。"""
        graph = await self.graph(review=True)
        await graph.ainvoke({"workspace": self.workspace, "request": "原要求", "active_run_id": "cancelled-run"},
                           {"configurable": {"thread_id": "thread"}})
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        graph = await self.graph(review=True)
        facts = await read_planning_facts(self.workspace, "thread", graph)
        projection = await planning_continue_projection(facts, "thread")
        self.assertTrue(facts.waiting)
        self.assertEqual(projection.classification, "awaiting_user")
        self.assertFalse(projection.can_continue)

    async def test_new_computer_ignores_unwritten_remote_revision(self):
        """只复制 Git 工程内容时，不能从 lifecycle 的远端运行恢复不存在的新修改。"""
        from app.domain.application_revision import ActiveFormalRevision
        state = load_application_lifecycle(self.workspace)
        active = ActiveFormalRevision(changeId="remote-change", formalBranch="design_stage_revision", sourceThreadId="remote",
            sourceRunId="remote-run", request="尚未生成的新修改", target={"type": "application"},
            impactInteractionId="remote-impact", planningThreadId="remote", status="design_planning", currentArtifact="technical-plan")
        write_application_lifecycle(self.workspace, state.model_copy(update={"active_formal_revision": active}))
        root = Path(self.workspace) / ".devagentstudio"
        for relative in ("specs/requirement-spec.json", "plans/product-plan.json", "plans/technical-plan.json", "template-state.json"):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"confirmation_status": "confirmed", "frontend": {"pages": []}}))
        from tests.test_template_capability_reconcile import _application, _state
        from app.services.template_reconcile.state_v3 import write_template_state_v3
        (root / "application.json").write_text(json.dumps(_application(False, False)))
        write_template_state_v3(self.workspace, _state({}))
        with tempfile.TemporaryDirectory() as copied:
            shutil.copytree(root, Path(copied) / ".devagentstudio", ignore=shutil.ignore_patterns("checkpoints", "runtime", "recovery", "artifacts"))
            from app.services.planning_recovery_facts import read_planning_document_facts
            facts = read_planning_document_facts(copied)
            self.assertEqual(facts.origin, "documents")
            self.assertEqual(facts.node, "completed")
            restored = planning_fact_payload(facts, "local-thread")
            self.assertNotIn("formal_revision", restored)
            self.assertNotIn("lifecycle", restored)
            self.assertNotIn("尚未生成", facts.values["request"])

    async def test_runtime_before_first_checkpoint_wins_over_documents(self):
        """实时任务尚未保存第一个节点时，不显示第二个生成入口。"""
        from app.protocols.workflow.run_control import workflow_run_registry
        graph = await self.graph()
        workflow_run_registry.register("live-run", asyncio.current_task(), workspace=self.workspace, thread_id="thread")
        try:
            facts = await read_planning_facts(self.workspace, "thread", graph)
            self.assertEqual(facts.origin, "runtime")
            self.assertFalse((await planning_continue_projection(facts, "thread")).can_continue)
            payload = planning_fact_payload(facts, "thread")
            self.assertEqual(payload["phase"], "requirements")
            self.assertEqual(payload["status"], "running")
            self.assertEqual(payload["planning_node"], "")
        finally:
            workflow_run_registry.unregister("live-run")

    async def test_live_start_keeps_checkpoint_phase_without_old_initial_input(self):
        """新运行首个 checkpoint 前仅更新运行状态，不能把需求或计划位置覆盖成 running。"""
        from app.protocols.workflow.run_control import workflow_run_registry
        graph = await self.graph()
        for phase in ("requirements", "technical_planning_generate"):
            thread = "live-" + phase
            await graph.aupdate_state({"configurable": {"thread_id": thread}},
                {"workspace": self.workspace, "phase": phase, "active_run_id": "previous-run",
                 "awaiting_initial_request": True}, as_node="workflow_entry")
            workflow_run_registry.register("new-" + phase, asyncio.current_task(), workspace=self.workspace, thread_id=thread)
            try:
                facts = await read_planning_facts(self.workspace, thread, graph)
                payload = planning_fact_payload(facts, thread)
                self.assertEqual(payload["phase"], phase)
                self.assertEqual(payload["status"], "running")
                self.assertEqual(payload["planning_node"], "")
                self.assertNotIn("awaiting_initial_request", payload)
                self.assertFalse(facts.waiting)
            finally:
                workflow_run_registry.unregister("new-" + phase)

    async def test_half_generated_requirement_document_continues_product_node(self):
        """已落盘需求但产品规划尚不存在时，新电脑显示生成入口而非损坏的确认卡。"""
        from app.services.planning_recovery_facts import read_planning_document_facts
        path = Path(self.workspace) / ".devagentstudio/specs/requirement-spec.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"confirmation_status": "pending_user_confirmation", "source_request": "已有需求"}))
        facts = read_planning_document_facts(self.workspace)
        self.assertEqual(facts.node, "product_planning")
        self.assertTrue((await planning_continue_projection(facts, "thread")).can_continue)

    async def test_new_live_request_wins_over_previous_checkpoint(self):
        """新请求的首个 checkpoint 未写入时，旧确认卡不能重新出现。"""
        from app.protocols.workflow.run_control import workflow_run_registry
        graph = await self.graph(review=True)
        await graph.ainvoke({"workspace": self.workspace, "request": "旧请求", "active_run_id": "old"},
                           {"configurable": {"thread_id": "thread"}})
        workflow_run_registry.register("new-live-run", asyncio.current_task(), workspace=self.workspace, thread_id="thread")
        try:
            facts = await read_planning_facts(self.workspace, "thread", graph)
            self.assertEqual(facts.origin, "runtime")
            self.assertTrue(facts.running)
            self.assertFalse(facts.waiting)
            self.assertFalse((await planning_continue_projection(facts, "thread")).can_continue)
        finally:
            workflow_run_registry.unregister("new-live-run")

    async def test_completed_checkpoint_cannot_revive_consumed_revision(self):
        """已完成规划的旧镜像不能把已结束或消费的开发续接重新写回元数据。"""
        from app.domain.application_revision import ActiveFormalRevision
        active = ActiveFormalRevision(changeId="finished", formalBranch="design_stage_revision",
            sourceThreadId="source", sourceRunId="run", request="原修改", target={"type": "application"},
            impactInteractionId="impact", planningThreadId="thread", status="continuation_ready")
        graph = await self.graph()
        await graph.ainvoke({"workspace": self.workspace, "request": "原修改", "lifecycle": {
            "activeFormalRevision": active.model_dump(mode="json", by_alias=True)}},
            {"configurable": {"thread_id": "thread"}})
        facts = await read_planning_facts(self.workspace, "thread", graph)
        self.assertEqual(facts.node, "completed")
        self.assertNotIn("lifecycle", planning_fact_payload(facts, "thread"))

"""用真实 SQLite 节点完成写入复现退出时的交接空档，不调用模型或用户工程。"""

import tempfile
import unittest
from pathlib import Path

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt

from app.graph.state import ProjectState
from app.graph.application_planning_workflow import build_application_planning_graph, _route_requirements, _route_start
from app.persistence.checkpoints import workflow_checkpointer, close_workflow_checkpointer_for_workspace
from app.protocols.application_page_planning import ApplicationPlanningRecoveryRequest
from app.protocols.planning_recovery import build_planning_recovery_stream
from app.services.planning_checkpoint_position import planning_checkpoint_node
from app.services.planning_recovery_facts import read_planning_facts, planning_fact_payload, planning_continue_projection


class PlanningCheckpointPositionTests(unittest.IsolatedAsyncioTestCase):
    """首次与二次修改共用同一节点解析，交接不能被误判为规划全部结束。"""

    async def asyncSetUp(self):
        """为每个用例建立独立工程和实际 SQLite 保存器。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        self.saver = await workflow_checkpointer(workspace=self.workspace)
        self.config = {"configurable": {"thread_id": "current-planning"}}
        self.base = {"workspace": self.workspace, "workflow_scope": "application_planning",
                     "request": "本次原始需求", "active_run_id": "previous-run", "phase": "requirements"}

    async def asyncTearDown(self):
        """只释放本用例的数据库与临时目录。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    async def completed_task(self, graph, *, previous, output, target=None, thread="current-planning"):
        """保存节点产出和真实调度写入，但不提交下一 superstep，重现 Electron 退出空档。"""
        config = {"configurable": {"thread_id": thread}}
        await graph.aupdate_state(config, self.base, as_node=previous)
        pending = await graph.aget_state(config)
        writes = list(output.items())
        if target:
            writes.append(("branch:to:" + target, None))
        await graph.checkpointer.aput_writes(pending.config, writes, pending.tasks[0].id)
        return await graph.aget_state(config)

    async def test_requirements_handoff_uses_saved_route_after_sqlite_reopen(self):
        """首次需求完成而产品尚未启动时，clear 等文案状态均不能变成模板就绪。"""
        graph = build_application_planning_graph(checkpointer=self.saver)
        for status in ("clear", "running", "completed", "stopped"):
            snapshot = await self.completed_task(graph, previous="workflow_entry", thread=status,
                output={"phase": "requirements", "status": status,
                        "requirement_spec": {"confirmation_status": "pending_user_confirmation"}},
                target="product_planning")
            self.assertEqual(snapshot.next, ())
            self.assertIsNotNone(snapshot.tasks[0].result)
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.saver = await workflow_checkpointer(workspace=self.workspace)
        graph = build_application_planning_graph(checkpointer=self.saver)
        for status in ("clear", "running", "completed", "stopped"):
            facts = await read_planning_facts(self.workspace, status, graph)
            self.assertEqual(facts.node, "product_planning")
            self.assertEqual(facts.values["request"], "本次原始需求")
            self.assertTrue((await planning_continue_projection(facts, status)).can_continue)
            self.assertEqual(planning_fact_payload(facts, status)["phase"], "product_planning")
            self.assertFalse((Path(self.workspace) / ".devagentstudio/plans/technical-plan.json").exists())

    async def test_continue_and_get_share_handoff_node_and_original_context(self):
        """实际继续必须直达读取时同一个后继，不重新调用需求节点，并停在原确认门。"""
        called = []

        def entry(_state):
            """复用运行器所需入口，不生成产物。"""
            return {}

        def requirements(_state):
            """禁止把已完成需求误当成待重跑节点。"""
            raise AssertionError("已完成的需求节点不能重新生成")

        def product(state):
            """记录本次传给后继的原始需求和已产出候选。"""
            called.append((state["request"], state["requirement_spec"], state.get("formal_revision")))
            return {"phase": "product_planning", "status": "requires_user_input"}

        def review(_state):
            """使用原生中断保留需求文档的明确确认步骤。"""
            interrupt({"type": "application_planning_review", "phase": "product_planning",
                       "artifact": "requirement_document", "gateId": "original-review",
                       "artifactRevision": "draft", "clarification": {"mode": "requirement_document_confirmation"}})
            return {}

        builder = StateGraph(ProjectState)
        for name, fn in (("workflow_entry", entry), ("requirements", requirements),
                         ("product_planning", product), ("requirement_document_review", review)):
            builder.add_node(name, fn)
        builder.add_edge(START, "workflow_entry")
        builder.add_conditional_edges("workflow_entry", _route_start,
            {"requirements": "requirements", "product_planning": "product_planning"})
        builder.add_conditional_edges("requirements", _route_requirements,
            {"product_planning": "product_planning", "requirements_review": "requirement_document_review"})
        builder.add_edge("product_planning", "requirement_document_review")
        builder.add_edge("requirement_document_review", END)
        graph = builder.compile(checkpointer=self.saver)
        revision = {"sourceThreadId": "development", "request": "本次二次修改"}
        for suffix, context in (("first", {}), ("revision", {"formal_revision": revision})):
            snapshot = await self.completed_task(graph, previous="workflow_entry", thread=suffix,
                output={"phase": "requirements", "status": "clear", "request": "本次原始需求",
                        "requirement_spec": {"summary": suffix}, **context}, target="product_planning")
            facts = await read_planning_facts(self.workspace, suffix, graph, snapshot=snapshot)
            self.assertEqual(facts.node, "product_planning")
            frames = [frame async for frame in build_planning_recovery_stream(graph=graph,
                payload={"threadId": suffix, "runId": "new-" + suffix}, accept=None,
                request=ApplicationPlanningRecoveryRequest(action="continue", workspaceRoot=self.workspace))]
            self.assertFalse(any('"type":"RUN_ERROR"' in frame for frame in frames), "".join(frames)[-2500:])
            self.assertEqual(called[-1], ("本次原始需求", {"summary": suffix}, context.get("formal_revision")))
            restored = await read_planning_facts(self.workspace, suffix, graph)
            self.assertTrue(restored.waiting)
            self.assertFalse((await planning_continue_projection(restored, suffix)).can_continue)

    async def test_unfinished_node_stays_put_even_with_completed_business_status(self):
        """状态文字不是任务完成证据；真实待执行任务仍恢复到原节点。"""
        graph = build_application_planning_graph(checkpointer=self.saver)
        await graph.aupdate_state(self.config, {**self.base, "status": "completed"}, as_node="workflow_entry")
        facts = await read_planning_facts(self.workspace, "current-planning", graph)
        self.assertEqual(facts.node, "requirements")

    async def test_ui_and_technical_handoffs_use_existing_graph_edges(self):
        """UI 完成、技术候选生成和技术草稿提交都沿真实后继，二次修改不会跨过确认。"""
        graph = build_application_planning_graph(checkpointer=self.saver)
        cases = [
            ("ui", "workflow_entry", "ui_confirmation", "planning_stage_entry", {}),
            ("generate", "technical_planning_begin", "technical_planning_generate", "technical_planning_commit",
             {"technical_plan_candidate": {"version": "revision-candidate"}}),
            ("commit", "technical_planning_generate", "technical_planning_commit", "technical_planning_review",
             {"technical_plan": {"confirmation_status": "pending_user_confirmation"}}),
        ]
        for thread, previous, phase, target, artifacts in cases:
            if phase == "ui_confirmation":
                self.base["resume_from"] = "ui_confirmation"
            if previous == "technical_planning_generate":
                self.base["technical_plan_candidate"] = {"version": "candidate"}
            snapshot = await self.completed_task(graph, previous=previous, thread=thread,
                output={"phase": phase, "status": "completed", **artifacts}, target=target)
            self.assertEqual(await planning_checkpoint_node(graph, snapshot, running=False), target)

    async def test_terminal_node_uses_original_end_edge_without_status_guess(self):
        """模板更新节点完成后沿 Graph 的 END 收口，无需枚举业务 status。"""
        graph = build_application_planning_graph(checkpointer=self.saver)
        # 工作流入口可直接路由到本次模板更新，不修改生产流程。
        self.base["resume_from"] = "template_reconcile"
        snapshot = await self.completed_task(graph, previous="workflow_entry",
            output={"phase": "template_reconcile", "status": "completed"})
        self.assertEqual(snapshot.tasks[0].name, "template_reconcile")
        self.assertEqual(await planning_checkpoint_node(graph, snapshot, running=False), "completed")

"""单页功能验收的选择与跳过记录，覆盖真实 AG-UI 和文件重入。"""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver

from app.graph.workflow import build_graph
from app.persistence.checkpoints import close_workflow_checkpointer
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.feature_verification import current_report, verification_flow
from app.services.page_development_files import page_development_flow
from app.services.page_development_request import page_development_inputs
from tests import test_page_development as fixtures


async def completed_page(test, *, shared=False):
    """使用完整的正式规划及确认流程到达页面验收选择，保留单测前置检查。"""
    from app.workspace.task_documents import (
        build_task_plan_sha256, write_build_execution_record, write_build_run_task_plan_json,
    )
    fixture, _, payload = await fixtures.PageDevelopmentConfirmationTests.pending_page(test, shared=shared)
    root = fixture.workspace

    def build(state):
        """只替代实际写代码的步骤，使用原计划和正式 Build 结果写入器。"""
        # 新增文件必须在任务计划确认后才创建，否则尚未进入验收就会被设计校验拦截。
        source = root / "frontend/src/pages/Orders/index.tsx"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("export const Orders = () => null", encoding="utf-8")
        plan = state["build_task_plan"]
        tasks = [{**t, "status": "completed"} for t in plan["task_registry"].values()]
        scope = state["build_execution_scope"]
        build_id = "build-" + "b" * 32
        write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=plan)
        progress = {"tasks": tasks, "build_summary": {"status": "completed"}}
        write_build_execution_record(state, {
            "execution_run_id": state["active_run_id"], "thread_id": state["active_thread_id"],
            "build_execution_scope": scope, "build_run_id": build_id,
            "build_run_plan_sha256": build_task_plan_sha256(plan),
            "execution_stage": "finalized", "progress": progress,
        })
        return {"phase": "build", "status": "completed", "build_execution_scope": scope, **progress}

    with patch("app.graph.workflow.nodes.build", new=build):
        graph = build_graph(checkpointer=InMemorySaver())
        frames = "".join([chunk async for chunk in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
    if shared:
        test.assertNotIn("feature_verification_confirmation", frames)
        test.assertIn("unit_test_confirmation", frames, frames[-1200:])
    else:
        test.assertIn("feature_verification_confirmation", frames, frames[-1200:])
        test.assertNotIn("unit_test_confirmation", frames)
    return root, graph, payload


class VerificationDecisionTests(IsolatedAsyncioTestCase):
    """使用真实 Build 记录，跳过不依赖可供验收的源码或模型。"""

    def setUp(self):
        """创建等待验收选择的独立页面。"""
        self.fixture = fixtures.PageDevelopmentTests()
        self.addCleanup(self.fixture.doCleanups)
        self.addAsyncCleanup(close_workflow_checkpointer)
        self.fixture.setUp()
        self.fixture.save_tasks()
        self.fixture.save_build(completed=True)
        self.root = self.fixture.root.resolve()
        self.request = {"pageId": "orders", "action": "verify"}

    def test_decisions_are_explicit_and_independent(self):
        """跳过不能通过单测、接口、任务操作或核对旧报告夹带提交。"""
        for invalid in (
            {}, {"verificationDecision": "yes"}, {"unitTestDecision": "skip"},
            {"verificationDecision": "run", "unitTestDecision": "skip"},
            {"verificationDecision": "skip", "reviewVerificationId": "a" * 32},
            {"verificationDecision": "skip", "action": "unit_test"},
            {"verificationDecision": "skip", "action": "restart"},
            {"verificationDecision": "skip", "pageId": None, "apiContractId": "api", "endpointId": "list"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                page_development_inputs(str(self.root), {**self.request, **invalid})
        self.assertEqual(self.fixture.overview()["flow"]["action"], "verify")

    async def test_deferred_feature_reaches_unit_choice_in_same_run(self):
        """订单页只有跨页功能时，真实确认流直接停在单测选择，重开也没有跳过记录。"""
        with patch("app.graph.nodes.feature_verification.verify_features") as verify, \
                patch("app.graph.nodes.feature_verification.repair_missing_features") as repair:
            root, _, _ = await completed_page(self, shared=True)
        verify.assert_not_called()
        repair.assert_not_called()
        self.assertEqual(page_development_flow(root, "orders", None, None), {
            "stage": "unit_test", "action": "unit_test", "status": "pending"})

    async def test_skip_and_reopen(self):
        """跳过后只询问单测，重新读取及完成后仍显示跳过，另一轮 Build 重新选择。"""
        root, graph, payload = await completed_page(self)
        payload.update(threadId="skip-thread", runId="skip-run")
        payload["forwardedProps"]["pageDevelopment"] = {**self.request, "verificationDecision": "skip"}
        with patch("app.graph.nodes.feature_verification.checklist") as checklist, \
                patch("app.graph.nodes.feature_verification.verify_features") as verify, \
                patch("app.graph.nodes.feature_verification.repair_missing_features") as repair:
            frames = "".join([chunk async for chunk in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertNotIn("RUN_ERROR", frames, frames[-900:])
        self.assertIn("unit_test_confirmation", frames, frames[-900:])
        checklist.assert_not_called()
        verify.assert_not_called()
        repair.assert_not_called()
        self.assertIsNone(current_report(root, "orders"))
        self.assertEqual(page_development_flow(root, "orders", None, None), {
            "stage": "unit_test", "action": "unit_test", "status": "pending", "verificationSkipped": True})
        with self.assertRaises(ValueError):
            page_development_inputs(str(root), {**self.request, "verificationDecision": "run"})
        node, fields = page_development_inputs(str(root), {
            "pageId": "orders", "action": "unit_test", "unitTestDecision": "run"})
        self.assertEqual((node, fields["unit_test_decision"]), ("unit_test", "run"))
        progress = {"initialDevelopmentStatus": "completed", "unitTestStatus": "skipped"}
        self.assertTrue(page_development_flow(root, "orders", progress, None)["verificationSkipped"])
        self.assertEqual(verification_flow(root, "orders", "different-build", "pending"), {
            "stage": "feature_verification", "action": "verify", "status": "pending"})

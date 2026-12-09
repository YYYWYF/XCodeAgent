"""设计稿的生成状态、页面内容和上游摘要均不阻断显式确认。"""
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import InMemorySaver

from app.agents.design_conversation import DesignConversationDecision
from app.graph.application_planning_workflow import build_application_planning_graph
from app.graph.nodes.ui_confirmation import ui_confirmation
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.services.product_plan import create_product_plan
from app.services.requirement_spec import create_requirement_spec
from app.workspace.product_plan_documents import write_product_plan_documents
from app.workspace.spec_documents import write_requirement_spec_draft_document, write_ui_designs_json
from tests.test_requirement_document_special_interactions import submission


class UiDesignConfirmationGateTests(unittest.IsolatedAsyncioTestCase):
    """通过真实确认分支验证设计稿只作可选参考。"""

    async def test_joint_confirmation_does_not_replay_consumed_page_removal(self):
        """联合确认已撤回草稿页；进入 UI 时不重放旧删除，仍可转交新的结构变更。"""
        with tempfile.TemporaryDirectory() as workspace:
            spec = create_requirement_spec("展示欢迎语")
            spec["confirmation_status"] = "pending_user_confirmation"
            plan = create_product_plan(spec)
            instruction = "删除人员明细列表页"
            state = {
                "workspace": workspace,
                "workflow_scope": "application_planning",
                "resume_from": "product_planning",
                "request": instruction,
                "design_change_submission": True,
                "design_conversation_target": "ui_confirmation",
                "design_change_target": "requirements",
                "design_change_request": instruction,
                "design_change_generation_target": "product_planning",
                "design_change_existing_artifacts": {"ui_confirmation": True},
            }
            write_requirement_spec_draft_document(state, spec)
            write_product_plan_documents(state, plan)
            # 已撤回的页面只存在于上游旧草稿；磁盘上的 UI 清单恰好和新 ProductPlan 页集合相同。
            page_ids = [page["pageId"] for page in plan["pages"]]
            write_ui_designs_json(state, {
                "confirmation_status": "pending_user_confirmation",
                "product_plan_sha256": "before-product-confirmation",
                "pages": [{"pageId": page_id, "status": "confirmed"} for page_id in page_ids],
            })
            graph = build_application_planning_graph(checkpointer=InMemorySaver())
            config = {"configurable": {"thread_id": "no-repeat-ui-transfer"}}
            await graph.ainvoke(state, config)
            pending = await graph.aget_state(config)
            self.assertEqual(pending.next, ("requirement_document_review",))

            # 不调用真实模型：若误走 UI 调整，让它产生会触发前端转交的真实结构变更回执。
            decision = DesignConversationDecision(
                intent="requirement_change", change_level="requirement", reason="页面集合变化",
            )
            with patch("app.agents.design_conversation.router.classify_design_conversation", return_value=decision) as classify:
                await graph.ainvoke(submission(pending, "confirm"), config)
                ui = await graph.aget_state(config)
                gate = application_planning_interrupt_from_snapshot(ui)
                self.assertEqual(ui.next, ("ui_confirmation_review",))
                self.assertEqual(gate["phase"], "ui_confirmation")
                clarification = gate["clarification"]
                self.assertEqual([page["pageId"] for page in clarification["pages"]], page_ids)
                self.assertNotIn("structural_change", clarification)
                self.assertNotIn("structural_change_instruction", clarification)
                self.assertTrue(clarification["product_plan_stale"])
                self.assertTrue(all(page["status"] == "confirmed" for page in clarification["pages"]))
                self.assertIsNone(ui.values["design_conversation_target"])
                self.assertEqual(ui.values["design_change_generation_target"], "technical_planning")
                downstream_request = ui.values["design_change_generation_request"]
                self.assertIn("TechnicalPlan", downstream_request)
                self.assertNotIn(instruction, downstream_request)
                self.assertFalse(ui.values.get("ui_design_action"))
                classify.assert_not_called()

                new_instruction = "新增一个报表页"
                await graph.ainvoke(submission(ui, "ui_action", uiAction={
                    "action": "adjust_pages", "pageIds": [], "instruction": new_instruction,
                }), config)
                adjusted = await graph.aget_state(config)
                clarify_adjustment = application_planning_interrupt_from_snapshot(adjusted)["clarification"]
                self.assertTrue(clarify_adjustment["structural_change"])
                self.assertEqual(clarify_adjustment["structural_change_instruction"], new_instruction)
                classify.assert_called_once()
                self.assertEqual(classify.call_args.args[0], new_instruction)

    async def test_any_ui_manifest_can_be_confirmed_without_readiness_checks(self):
        """空清单、过期摘要、无代码、错误控件和各类生成状态都可继续。"""
        with tempfile.TemporaryDirectory() as workspace:
            for status in ('pending', 'queued', 'generating', 'stopping', 'generation_failed', 'cancelled', 'confirmed'):
                for pages in ([], [{'pageId': 'old-page', 'status': status}]):
                    with self.subTest(status=status, pages=pages):
                        manifest = {'confirmation_status': 'pending_user_confirmation',
                                    'product_plan_sha256': 'outdated', 'pages': pages}
                        state = {'workspace': workspace, 'requirement_spec': {},
                                 'product_plan': {'confirmation_status': 'confirmed', 'pages': []},
                                 'ui_designs': manifest, 'workflow_scope': 'application_planning',
                                 'application_planning_interaction': {'action': 'confirm'}}
                        with patch('app.graph.nodes.ui_confirmation.require_current_product_plan', return_value=state['product_plan']), \
                             patch('app.graph.nodes.ui_confirmation._latest_ui_designs', new=AsyncMock(return_value=manifest)), \
                             patch('app.graph.nodes.ui_confirmation._persist_ui_designs') as persist, \
                             patch('app.graph.nodes.ui_confirmation._ui_design_confirmed_payload', return_value={}):
                            result = await ui_confirmation(state)
                        self.assertEqual(result['status'], 'completed')
                        self.assertEqual(result['ui_designs']['confirmation_status'], 'confirmed')
                        self.assertEqual(result['ui_designs']['pages'], pages)
                        persist.assert_called_once()

    async def test_missing_manifest_and_explicit_skip_can_continue(self):
        """没有设计稿也能确认；显式跳过不进入生成器或代码验证。"""
        with tempfile.TemporaryDirectory() as workspace:
            for action in ('confirm', 'ui_action'):
                state = {'workspace': workspace, 'requirement_spec': {},
                         'product_plan': {'confirmation_status': 'confirmed', 'pages': []},
                         'ui_designs': {}, 'workflow_scope': 'application_planning',
                         'application_planning_interaction': {'action': action},
                         'ui_design_action': {'action': 'skip'} if action == 'ui_action' else None}
                with patch('app.graph.nodes.ui_confirmation.require_current_product_plan', return_value=state['product_plan']), \
                     patch('app.graph.nodes.ui_confirmation._latest_ui_designs', new=AsyncMock(return_value={})), \
                     patch('app.graph.nodes.ui_confirmation._persist_ui_designs'), \
                     patch('app.graph.nodes.ui_confirmation._ui_design_confirmed_payload', return_value={}):
                    result = await ui_confirmation(state)
                self.assertEqual(result['status'], 'completed')

"""设计稿的生成状态、页面内容和上游摘要均不阻断显式确认。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import InMemorySaver

from app.agents.design_conversation import DesignConversationDecision
from app.graph.application_planning_workflow import build_application_planning_graph
from app.graph.nodes.ui_confirmation import ui_confirmation
from app.protocols.application_planning_interrupt import application_planning_interrupt_from_snapshot
from app.workspace.prd_documents import persist_prd, prepare_prd
from app.workspace.spec_documents import write_ui_designs_json
from tests.test_merged_prd import MARKDOWN
from tests.test_requirement_document_special_interactions import submission


class UiDesignConfirmationGateTests(unittest.IsolatedAsyncioTestCase):
    """通过真实确认分支验证设计稿只作可选参考。"""

    async def test_joint_confirmation_does_not_replay_consumed_page_removal(self):
        """联合确认已撤回草稿页；进入 UI 时不重放旧删除，仍可转交新的结构变更。"""
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace) / ".devagentstudio"
            bundle = prepare_prd(root, MARKDOWN)
            plan = bundle.plan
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
            persist_prd(root, bundle)
            # 已撤回的页面只存在于上游旧草稿；磁盘上的 UI 清单恰好和新 ProductPlan 页集合相同。
            page_ids = [page["pageId"] for page in plan["pages"]]
            write_ui_designs_json(state, {
                "confirmation_status": "pending_user_confirmation",
                "product_plan_sha256": "before-product-confirmation",
                "pages": [{"pageId": page_id, "status": "confirmed"} for page_id in page_ids],
            })
            graph = build_application_planning_graph(checkpointer=InMemorySaver())
            config = {"configurable": {"thread_id": "no-repeat-ui-transfer"}}
            with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(MARKDOWN, {})):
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
            for status in ('pending', 'queued', 'generating', 'stopping', 'generation_failed', 'cancelled', 'confirmed', 'skipped', 'deleted'):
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
                        expected_pages = [
                            page if page['status'] in {'confirmed', 'deleted', 'skipped'} else {**page, 'status': 'skipped'}
                            for page in pages
                        ]
                        self.assertEqual(result['ui_designs']['pages'], expected_pages)
                        persist.assert_called_once()

    async def test_restore_skipped_page_reopens_review_without_regenerating(self):
        """计划入口恢复只重开目标页和审阅门，其他设计稿及材料来源原样保留。"""
        with tempfile.TemporaryDirectory() as workspace:
            generated = {'pageId': 'done', 'status': 'confirmed', 'code_path': 'done/index.tsx',
                         'screenshot_material_ids': ['a' * 64]}
            skipped = {'pageId': 'later', 'status': 'skipped', 'page_key': 'Later'}
            state = {'workspace': workspace, 'requirement_spec': {},
                     'product_plan': {'confirmation_status': 'confirmed', 'pages': []},
                     'ui_designs': {'confirmation_status': 'confirmed', 'pages': [generated, skipped]},
                     'workflow_scope': 'application_planning',
                     'application_planning_interaction': {'action': 'ui_action'},
                     'ui_design_action': {'action': 'restore_ui_design', 'pageId': 'later'}}
            with patch('app.graph.nodes.ui_confirmation.require_current_product_plan', return_value=state['product_plan']), \
                 patch('app.graph.nodes.ui_confirmation._persist_ui_designs') as persist, \
                 patch('app.graph.nodes.ui_confirmation._ui_design_confirmation_payload', return_value={}), \
                 patch('app.graph.nodes.ui_confirmation._enqueue_ui_design_generation', new=AsyncMock()) as enqueue:
                result = await ui_confirmation(state)
            self.assertEqual(result['status'], 'requires_user_input')
            self.assertEqual(result['ui_designs']['confirmation_status'], 'pending_user_confirmation')
            self.assertEqual(result['ui_designs']['pages'][0], generated)
            self.assertEqual(result['ui_designs']['pages'][1], {**skipped, 'status': 'pending'})
            self.assertIsNone(result['ui_design_action'])
            persist.assert_called_once_with(state, result['ui_designs'])
            enqueue.assert_not_called()

    async def test_skip_and_restore_single_page_stay_in_ui_review_and_preserve_disk_state(self):
        """设计阶段单页跳过与恢复只改目标页状态、留在当前审阅门，并保留磁盘上其他已生成页。"""
        with tempfile.TemporaryDirectory() as workspace:
            confirmed = {'pageId': 'done', 'status': 'confirmed', 'code_path': 'done/index.tsx',
                         'screenshot_material_ids': ['a' * 64]}
            failed = {'pageId': 'later', 'status': 'generation_failed', 'error': 'timeout'}
            checkpoint_stale = {'confirmation_status': 'pending_user_confirmation',
                                'pages': [{'pageId': 'done', 'status': 'generating'}, failed]}
            write_ui_designs_json({'workspace': workspace}, {
                'confirmation_status': 'pending_user_confirmation',
                'pages': [confirmed, failed],
            })
            base_state = {
                'workspace': workspace, 'requirement_spec': {},
                'product_plan': {'confirmation_status': 'confirmed', 'pages': []},
                'ui_designs': checkpoint_stale, 'workflow_scope': 'application_planning',
                'application_planning_interaction': {'action': 'ui_action'},
            }
            with patch('app.graph.nodes.ui_confirmation.require_current_product_plan', return_value=base_state['product_plan']), \
                 patch('app.graph.nodes.ui_confirmation._ui_design_confirmation_payload', return_value={}), \
                 patch('app.graph.nodes.ui_confirmation._enqueue_ui_design_generation', new=AsyncMock()) as enqueue:
                # 1. 跳过失败页：清除旧错误并标为 skipped，同时保留磁盘上另一页的 confirmed 状态。
                skipped_result = await ui_confirmation({
                    **base_state,
                    'ui_design_action': {'action': 'skip_ui_design', 'pageId': 'later'},
                })
                self.assertEqual(skipped_result['status'], 'requires_user_input')
                self.assertEqual(skipped_result['ui_designs']['confirmation_status'], 'pending_user_confirmation')
                done_after_skip = skipped_result['ui_designs']['pages'][0]
                self.assertEqual(done_after_skip['pageId'], 'done')
                self.assertEqual(done_after_skip['status'], 'confirmed')
                self.assertEqual(done_after_skip['code_path'], 'done/index.tsx')
                self.assertEqual(done_after_skip['screenshot_material_ids'], ['a' * 64])
                later_after_skip = skipped_result['ui_designs']['pages'][1]
                self.assertEqual(later_after_skip['pageId'], 'later')
                self.assertEqual(later_after_skip['status'], 'skipped')
                self.assertNotIn('error', later_after_skip)
                self.assertIsNone(skipped_result['ui_design_action'])

                # 2. 已生成页不允许单页跳过。
                with self.assertRaisesRegex(ValueError, '只能跳过当前设计清单中尚未生成的页面'):
                    await ui_confirmation({
                        **base_state,
                        'ui_designs': skipped_result['ui_designs'],
                        'ui_design_action': {'action': 'skip_ui_design', 'pageId': 'done'},
                    })

                # 3. 在活跃 UI 审阅门直接恢复已跳过页：回到 pending 且保留另一页 confirmed。
                restored_result = await ui_confirmation({
                    **base_state,
                    'ui_designs': skipped_result['ui_designs'],
                    'ui_design_action': {'action': 'restore_ui_design', 'pageId': 'later'},
                })
                self.assertEqual(restored_result['status'], 'requires_user_input')
                self.assertEqual(restored_result['ui_designs']['confirmation_status'], 'pending_user_confirmation')
                self.assertEqual(restored_result['ui_designs']['pages'][0]['status'], 'confirmed')
                self.assertEqual(restored_result['ui_designs']['pages'][1]['status'], 'pending')
                enqueue.assert_not_called()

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

    def test_prd_review_diff_marks_page_modified_when_feature_links_change_without_goal_change(self):
        """仅增删页面下承接的功能、信息或操作（未改页面目标文案）也必须把该页标为 modified。"""
        from app.services.prd_projection import prd_review_diff
        from app.graph.nodes.ui_confirmation import _with_change_status

        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace) / ".devagentstudio"
            before = prepare_prd(root, MARKDOWN).spec
            updated_md = MARKDOWN.replace(
                "- 信息 `records` 账单明细\n",
                "- 信息 `records` 账单明细\n- 信息 `drawer` 账单详情抽屉\n- 业务操作 `open_drawer` 点击条目展开右侧抽屉\n",
            )
            after = prepare_prd(root, updated_md).spec
            diff = prd_review_diff(before, after)
            statuses = {p["pageId"]: p["_change_status"] for p in diff["pages"]}
            self.assertEqual(statuses["list_page"], "modified")
            self.assertEqual(statuses["form_page"], "unchanged")

            # 同版本内修订（iteration_origins 为空）时，未变更页也不能锁成历史旧页；
            # 只有真正来自历史迭代（iteration_origins 非空）且未变更的页面才保持 unchanged。
            state = {"workspace": workspace, "requirement_spec_diff": diff}
            same_iter = _with_change_status(
                state, [{"pageId": "list_page"}, {"pageId": "form_page"}], iteration_origins={}
            )
            self.assertEqual([p["change_status"] for p in same_iter], ["modified", "added"])
            cross_iter = _with_change_status(
                state,
                [{"pageId": "list_page"}, {"pageId": "form_page"}],
                iteration_origins={"form_page": {"designedIn": "v1.0"}},
            )
            self.assertEqual([p["change_status"] for p in cross_iter], ["modified", "unchanged"])

    async def test_reopen_ui_review_preserves_unaffected_confirmed_pages_when_deleting_or_modifying_pages(self):
        """删除某页面后，其他未受影响且绑定仍兼容的已生成页面保持 confirmed；仅绑定失效页回退待重新生成。"""
        from app.graph.nodes.ui_confirmation import _reopen_ui_review
        from app.services.ui_design_generator import persist_page_code
        from app.services.ui_design_project_setup import setup_ui_design_project

        with tempfile.TemporaryDirectory() as workspace:
            setup = setup_ui_design_project(workspace)
            project_dir = setup["project_dir"]
            board_code = (
                "import React from 'react';\n"
                "export default function BoardPage() {\n"
                "  return <div data-information-item-id=\"info_1\" data-control-id=\"c1\">总表</div>;\n"
                "}\n"
            )
            record_code = (
                "import React from 'react';\n"
                "export default function RecordPage() {\n"
                "  return <div data-information-item-id=\"info_10\" data-control-id=\"c10\">记录</div>;\n"
                "}\n"
            )
            board_path = persist_page_code(project_dir, "BoardPage", board_code)
            record_path = persist_page_code(project_dir, "RecordPage", record_code)
            existing = {
                "confirmation_status": "pending_user_confirmation",
                "product_plan_sha256": "old-sha",
                "pages": [
                    {"pageId": "board_page", "page_key": "BoardPage", "status": "confirmed", "code_path": board_path},
                    {"pageId": "record_page", "page_key": "RecordPage", "status": "confirmed", "code_path": record_path},
                    {"pageId": "data_io_page", "page_key": "DataIoPage", "status": "confirmed", "code_path": "DataIoPage/index.tsx"},
                ],
            }
            # 场景 1：仅删除 data_io_page，board_page 与 record_page 绑定仍兼容 -> 二者均保持 confirmed。
            state_delete_only = {
                "workspace": workspace,
                "requirement_spec": {"pages": [
                    {"pageId": "board_page"}, {"pageId": "record_page"},
                    {"pageId": "data_io_page", "_change_status": "deleted"},
                ]},
                "product_plan": {"pages": [
                    {"pageId": "board_page", "name": "总表", "information_items": [{"itemId": "info_1"}], "actions": []},
                    {"pageId": "record_page", "name": "记录", "information_items": [{"itemId": "info_10"}], "actions": []},
                    {"pageId": "data_io_page", "name": "导入导出", "_change_status": "deleted"},
                ]},
            }
            merged_delete = await _reopen_ui_review(state_delete_only, existing)
            self.assertIsNotNone(merged_delete)
            by_id = {p["pageId"]: p for p in merged_delete["pages"]}
            self.assertEqual(by_id["board_page"]["status"], "confirmed")
            self.assertEqual(by_id["record_page"]["status"], "confirmed")
            self.assertEqual(by_id["data_io_page"]["status"], "deleted")

            # 场景 2：删除 data_io_page 且给 board_page 新增 info_14（旧 TSX 缺新元素）-> 仅 board_page 降回 pending，record_page 仍 confirmed。
            state_with_new_item = {
                **state_delete_only,
                "product_plan": {"pages": [
                    {"pageId": "board_page", "name": "总表",
                     "information_items": [{"itemId": "info_1"}, {"itemId": "info_14"}], "actions": []},
                    {"pageId": "record_page", "name": "记录", "information_items": [{"itemId": "info_10"}], "actions": []},
                    {"pageId": "data_io_page", "name": "导入导出", "_change_status": "deleted"},
                ]},
            }
            merged_invalidated = await _reopen_ui_review(state_with_new_item, existing)
            self.assertIsNotNone(merged_invalidated)
            by_id2 = {p["pageId"]: p for p in merged_invalidated["pages"]}
            self.assertEqual(by_id2["board_page"]["status"], "pending")
            self.assertEqual(by_id2["board_page"]["page_key"], "BoardPage")
            self.assertEqual(by_id2["record_page"]["status"], "confirmed")
            self.assertEqual(by_id2["data_io_page"]["status"], "deleted")
            self.assertTrue(merged_invalidated.get("product_plan_stale"))

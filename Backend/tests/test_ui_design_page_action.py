"""开发阶段单页入口复用真实协议、生成池及磁盘提交，仅替换模型输出。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.graph.direct_modification_workflow import direct_modification_graph_for_request
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.direct_modification import build_conversation_ag_ui_stream
from app.protocols.ui_design_generation import build_ui_design_generation_stream
from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle
from app.services.ui_design_generation_pool import UiDesignGenerationPool
from app.services.ui_design_generator import load_page_code
from app.workspace.spec_documents import load_ui_designs_json, ui_designs_json_path, write_ui_designs_json
from app.workspace.prd_documents import PRODUCT, compile_prd, persist_prd
from tests.test_merged_prd import MARKDOWN
from tests.test_ui_design_generation_pool import FAKE_CODE


class UiDesignPageActionTests(unittest.IsolatedAsyncioTestCase):
    """验证当前产品页面身份、原生成/修改调用和失败生命周期。"""

    async def asyncSetUp(self):
        """创建包含空格和中文的隔离工作区，验证宿主路径不依赖 POSIX 拼接。"""
        self.temporary = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temporary.name) / "工作区 with spaces"
        self.root = self.workspace / ".devagentstudio"
        self.product_path = self.root / PRODUCT
        self.markdown = MARKDOWN.replace("list_page", "orders").replace("form_page", "other")
        bundle = compile_prd(self.markdown, confirmed=True)
        persist_prd(self.root, bundle, promote=True)
        self.product = bundle.plan
        self.original_product = self.product_path.read_bytes()
        self.routing_patch = patch("app.services.ui_design_page_action.resolve_ui_design_feedback",
            return_value={"transferToProduct": False, "transferTargetLabel": ""})
        self.routing = self.routing_patch.start()
        self.pool = UiDesignGenerationPool(1)
        self.project_dir = str(self.workspace / ".devagentstudio" / "ui-design")

    async def asyncTearDown(self):
        """等待真实池收口并关闭 worker 后清理测试目录。"""
        await asyncio.wait_for(self.pool._queue.join(), 5)
        for worker in self.pool._workers:
            worker.cancel()
        await asyncio.gather(*self.pool._workers, return_exceptions=True)
        await close_workflow_checkpointer_for_workspace(workspace=str(self.workspace))
        self.temporary.cleanup()
        self.routing_patch.stop()

    async def request(self, action, **fields):
        """调用生产 AG-UI 协议并要求成功和业务失败都包含完整生命周期。"""
        request = {"workspaceRoot": str(self.workspace), "pageId": "orders", "action": action, **fields}
        frames = []
        with patch("app.services.ui_design_generation_pool._POOL", self.pool):
            async for raw in build_ui_design_generation_stream(payload={"forwardedProps": {"uiDesignGeneration": request}}):
                frames.extend(json.loads(line[5:]) for line in raw.splitlines() if line.startswith("data:"))
        self.assertEqual(frames[0]["type"], "RUN_STARTED")
        self.assertEqual(frames[-1]["type"], "RUN_FINISHED")
        self.assertIn("STATE_SNAPSHOT", [frame["type"] for frame in frames])
        self.assertIn("TEXT_MESSAGE_END", [frame["type"] for frame in frames])
        self.frames = frames
        return next(frame["value"] for frame in frames if frame.get("name") == "ui-design-generation"
            and frame.get("value", {}).get("status") in {"completed", "failed"})

    async def test_generation_and_adjustment_reuse_existing_generators_without_product_changes(self):
        """生成后直接修改传入同一页原稿及用户意见，不触发产品、技术或开发流程。"""
        with patch("app.services.ui_design_generation_task.generate_page_react_code", return_value=FAKE_CODE) as generate:
            result = await self.request("regenerate")
            self.assertEqual(result["status"], "completed")
            await self.pool._queue.join()
            self.assertEqual(generate.call_count, 1)
            self.assertEqual(generate.call_args.args[0], self.product["pages"][0])
            self.assertEqual(generate.call_args.args[0]["acceptance_criteria"], ["【查看账单】仅显示当月账单。"])
        manifest = load_ui_designs_json(ui_designs_json_path({"workspace": str(self.workspace)}))
        page = manifest["pages"][0]
        old_code = load_page_code(self.project_dir, page["page_key"])
        page["screenshot_material_ids"] = ["a" * 64]
        write_ui_designs_json({"workspace": str(self.workspace)}, manifest)
        adjusted = FAKE_CODE.replace("页面设计稿", "调整后设计稿")
        with patch("app.services.ui_design_generation_task.generate_adjusted_page_react_code", return_value=adjusted) as modify:
            result = await self.request("adjust_pages", instruction="把布局改得紧凑一些")
            self.assertEqual(result["status"], "completed")
            self.assertTrue(any(frame.get("value", {}).get("progress", {}).get("stage") == "generating"
                for frame in self.frames))
            await self.pool._queue.join()
            self.assertEqual(modify.call_args.args[0], self.product["pages"][0])
            self.assertEqual(modify.call_args.args[3:], (old_code, "把布局改得紧凑一些"))
        self.assertEqual(load_page_code(self.project_dir, page["page_key"]), adjusted)
        latest = load_ui_designs_json(ui_designs_json_path({"workspace": str(self.workspace)}))
        self.assertEqual(latest["pages"][0]["screenshot_material_ids"], ["a" * 64])
        self.assertEqual(self.product_path.read_bytes(), self.original_product)
        self.assertEqual([page["pageId"] for page in manifest["pages"]], ["orders"])

    async def test_conversation_adjusts_only_the_bound_design_after_approval(self):
        """普通对话只识别一次，确认后复用原稿生成器，不触发二次分流和应用编码。"""
        write_application_lifecycle(self.workspace, create_application_lifecycle(
            application_id="app", application_name="修改设计稿"))
        with patch("app.services.ui_design_generation_task.generate_page_react_code", return_value=FAKE_CODE):
            await self.request("regenerate")
            await self.pool._queue.join()
        instruction = "我想把背景改成红色"
        target = {"type": "page", "pageId": "orders", "artifact": "ui-design"}
        invoke = Mock(return_value=SimpleNamespace(content=json.dumps({
            "route": "implementation_fix", "confidence": 0.99, "reason": "仅调整本页设计稿颜色",
            "clarifiedRequirements": ["将账单列表设计稿背景改成红色"], "candidatePaths": [],
        })))
        with patch("app.graph.direct_modification_workflow.execute_coding",
                   side_effect=AssertionError("设计稿不能执行编码")) as coding:
            graph = await direct_modification_graph_for_request(workspace=str(self.workspace))

        async def send(run_id, message, **options):
            """用相同普通对话线程提交原文和确认，读取服务端真实 checkpoint。"""
            stream = build_conversation_ag_ui_stream(payload={
                "threadId": "design-orders", "runId": run_id,
                "messages": [{"role": "user", "content": message}],
                "forwardedProps": {"sessionId": "design-session", "conversation": {
                    "workspaceRoot": str(self.workspace), "target": target, "confirmScopeBeforeExecution": True,
                    **options,
                }},
            })
            frames = [json.loads(line[5:]) async for raw in stream
                      for line in raw.splitlines() if line.startswith("data:")]
            self.assertEqual(frames[0]["type"], "RUN_STARTED")
            self.assertEqual(frames[-1]["type"], "RUN_FINISHED", frames[-2:])
            self.assertIn("STATE_SNAPSHOT", [frame["type"] for frame in frames])
            return (await graph.aget_state({"configurable": {"thread_id": "design-orders"}})).values

        adjusted = FAKE_CODE.replace("页面设计稿", "红色背景设计稿")
        with (
            patch("app.agents.direct_modification.create_chat_model", return_value=SimpleNamespace(invoke=invoke)),
            patch("app.services.ui_design_generation_pool._POOL", self.pool),
            patch("app.services.ui_design_generation_task.generate_adjusted_page_react_code",
                  return_value=adjusted) as modify,
        ):
            pending = await send("design-request", instruction)
            self.assertEqual(pending.get("status"), "requires_user_input", pending.get("message"))
            self.assertEqual(pending["clarification"]["mode"], "implementation_fix_confirmation")
            self.assertIn("设计稿", pending["clarification"]["message"])
            modify.assert_not_called()
            completed = await send("design-approval", "确认", handoffDecision="approved")
            self.assertEqual(completed.get("status"), "completed", completed.get("message"))
            self.assertIn("设计稿", completed["message"])
            await self.pool._queue.join()
            invoke.assert_called_once()
            prompt = invoke.call_args.args[0][-1].content
            self.assertIn("orders", prompt)
            self.assertIn('"pageName":"账单列表"', prompt)
            self.assertIn('"path":"/orders"', prompt)
            self.assertIn("ui-design", prompt)
            modify.assert_called_once()
            self.assertEqual(modify.call_args.args[0], self.product["pages"][0])
            self.assertEqual(modify.call_args.args[3:], (FAKE_CODE, instruction))
            self.routing.assert_not_called()
            coding.assert_not_called()
        self.assertEqual(self.product_path.read_bytes(), self.original_product)

    async def test_invalid_targets_and_missing_inputs_never_submit(self):
        """未知/删除页面、缺失模板和空修改意见明确失败，不能排队或写出设计稿。"""
        for action, fields in [
            ("regenerate", {"pageId": "missing"}),
            ("select_template", {}),
            ("adjust_pages", {"instruction": "  "}),
        ]:
            with self.subTest(action=action):
                self.assertEqual((await self.request(action, **fields))["status"], "failed")
        deleted = [compile_prd(self.markdown, confirmed=True).spec["pages"][0]]
        updated = compile_prd(self.markdown.replace("orders", "new_list"), confirmed=True, deleted=deleted)
        persist_prd(self.root, updated, promote=True)
        self.assertEqual((await self.request("regenerate"))["status"], "failed")
        self.assertFalse(self.pool.pending_page_ids(str(self.workspace)))
        self.assertFalse(ui_designs_json_path({"workspace": str(self.workspace)}).exists())

    async def test_unchanged_page_allows_generation_template_adjustment_and_product_transfer(self):
        """未变更标记不限制设计稿操作或需求识别，生成仍交给原池处理。"""
        # 未变更的正式页从同一份索引还原，不向索引写入临时页面状态。
        baseline = self.product_path.read_bytes()
        with patch("app.services.ui_design_page_action.run_ui_design_thread",
                return_value={"status": "ready", "project_dir": self.project_dir}), \
             patch.object(self.pool, "submit", return_value=["orders"]) as submit:
            for action, fields in [("regenerate", {}), ("select_template", {"templateId": "table"}),
                    ("adjust_pages", {"instruction": "缩小标题"})]:
                with self.subTest(action=action):
                    result = await self.request(action, **fields)
                    self.assertEqual(result["status"], "completed")
                    self.assertTrue(result["accepted"])
                    self.assertEqual(submit.call_args.args[0][0].action, action)
            self.assertEqual(submit.call_count, 3)
            self.routing.return_value = {"transferToProduct": True, "transferTargetLabel": "需求文档阶段"}
            result = await self.request("adjust_pages", instruction="增加导出功能")
            self.assertTrue(result["transferToProduct"])
            self.assertEqual(submit.call_count, 3, "需求转交不能排队生成设计稿")
        self.assertEqual(self.product_path.read_bytes(), baseline)

    async def test_unconfirmed_product_plan_cannot_generate(self):
        """独立入口仍尊重产品规划确认门，不得消费未确认正式产物。"""
        index = json.loads(self.original_product)
        index["confirmation_status"] = "pending_user_confirmation"
        self.product_path.write_text(json.dumps(index), encoding="utf-8")
        self.assertEqual((await self.request("regenerate"))["status"], "failed")
        self.assertFalse(self.pool.pending_page_ids(str(self.workspace)))
        self.assertFalse(ui_designs_json_path({"workspace": str(self.workspace)}).exists())

    async def test_product_feedback_transfers_without_writing_or_generating(self):
        """需求类输入返回交接回执，不能先改设计稿或产品文档。"""
        self.routing.return_value = {"transferToProduct": True, "transferTargetLabel": "需求文档阶段"}
        result = await self.request("adjust_pages", instruction="增加一个审批页面")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["transferToProduct"])
        self.assertEqual(result["transferTargetLabel"], "需求文档阶段")
        self.assertFalse(any(frame.get("value", {}).get("progress", {}).get("stage") == "generating"
            for frame in self.frames))
        self.assertEqual(result["instruction"], "增加一个审批页面")
        self.assertFalse(self.pool.pending_page_ids(str(self.workspace)))
        self.assertFalse(ui_designs_json_path({"workspace": str(self.workspace)}).exists())
        self.assertEqual(self.product_path.read_bytes(), self.original_product)

    async def test_design_stage_explicit_page_also_uses_shared_routing(self):
        """设计阶段指定页面也不能绕过共享识别；上下文和原文交给原产品识别器。"""
        from app.graph.nodes.ui_confirmation import _apply_adjust_pages
        from app.agents.design_conversation.models import DesignConversationDecision
        decision = DesignConversationDecision(intent="requirement_change", change_level="requirement", reason="新增页面")
        with patch("app.agents.design_conversation.router.classify_design_conversation", return_value=decision) as classify:
            result, product = await _apply_adjust_pages({"product_plan": self.product}, [], "",
                {"pageIds": ["orders"], "instruction": "增加一个审批页面"})
        self.assertTrue(result["structural_change"])
        self.assertEqual(classify.call_args.args[0], "增加一个审批页面")
        self.assertEqual(product, self.product)

        # 右侧单页 UI 抽屉自动拼接的「请修改页面…的 UI 设计稿：」前缀转交上游修订时应转为中性页面语境。
        drawer_instruction = "请修改页面“需求数据导入导出”（data_io_page）的 UI 设计稿：新增一个审批备注字段"
        with patch("app.agents.design_conversation.router.classify_design_conversation", return_value=decision):
            transferred, _ = await _apply_adjust_pages({"product_plan": self.product}, [], "",
                {"pageIds": ["data_io_page"], "instruction": drawer_instruction})
        self.assertTrue(transferred["structural_change"])
        self.assertEqual(
            transferred["structural_change_instruction"],
            "关于页面“需求数据导入导出”（data_io_page）：新增一个审批备注字段",
        )

    async def test_shared_router_only_keeps_pure_ui_on_page(self):
        """需求、产品行为和问答交回产品流程，只有纯 UI 视觉修改留在当前页。"""
        from app.services.ui_design_feedback import requires_product_flow
        from app.agents.design_conversation.models import DesignConversationDecision
        for intent, level, expected in [
            ("ui_change", "ui", False), ("requirement_change", "requirement", True),
            ("requirement_change", "product_behavior", True), ("read_only", "none", True),
        ]:
            with self.subTest(intent=intent, level=level):
                decision = DesignConversationDecision(intent=intent, change_level=level, reason="分类测试")
                with patch("app.agents.design_conversation.router.classify_design_conversation", return_value=decision):
                    result = await requires_product_flow("用户原文", requirement_spec={},
                        product_plan=self.product, ui_designs={"pages": []})
                self.assertEqual(result, expected)

    async def test_transfer_stage_uses_existing_product_policy(self):
        """沿原策略区分需求与产品行为，提示阶段不越过现有上游确认门。"""
        from app.services.ui_design_feedback import resolve_ui_design_feedback
        from app.agents.design_conversation.models import DesignConversationDecision
        for level, label in [("requirement", "需求文档阶段"), ("product_behavior", "产品规划阶段")]:
            decision = DesignConversationDecision(intent="requirement_change", change_level=level, reason="分类测试")
            with patch("app.agents.design_conversation.router.classify_design_conversation", return_value=decision):
                result = await resolve_ui_design_feedback("用户原文",
                    requirement_spec={"confirmation_status": "confirmed"}, product_plan=self.product, ui_designs={})
            self.assertEqual(result["transferTargetLabel"], label)

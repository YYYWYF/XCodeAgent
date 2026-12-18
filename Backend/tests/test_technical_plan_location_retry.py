"""通过真实规划图验证底部重试对原稿、分段进度和确认门的处理。"""

import json
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.graph.application_planning_workflow import build_application_planning_graph
from app.services.page_implementation_contract import _artifact_hash
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from app.workspace.prd_documents import prepare_prd, persist_prd
from tests.test_merged_prd import setup_workspace
from tests.test_technical_plan_whole import DOCUMENT, TODO_PRD
from tests.technical_plan_repair_model import repair_model, replace


class TechnicalPlanLocationRetryTests(IsolatedAsyncioTestCase):
    """只替换模型响应，按原生审阅卡提交重试，保留实际的文件和节点交接。"""

    def setUp(self):
        """写入已确认的上游输入，使用同一会话执行失败和重试。"""
        workspace = self.enterContext(TemporaryDirectory(prefix="技术规划 重试 "))
        self.root = setup_workspace(workspace)
        bundle = prepare_prd(self.root, TODO_PRD, confirmed=True)
        persist_prd(self.root, bundle, promote=True)
        ui = {"schema_version": "ui-manifest.v3", "pages": [], "confirmation_status": "confirmed",
              "product_plan_sha256": _artifact_hash(bundle.plan)}
        (self.root / "specs/ui-designs.json").write_text(json.dumps(ui), encoding="utf-8")
        self.store = TechnicalPlanFragmentStore(workspace)
        self.graph = build_application_planning_graph(checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": "planning"}}
        self.start = {"workspace": workspace, "workflow_scope": "application_planning",
                      "request": "按创建时间倒序展示待办。", "resume_from": "technical_planning_begin"}

    async def advance(self, responses, previous=None):
        """第一次从技术规划入口生成，之后只提交当前错误卡的内置重试。"""
        entry = self.start
        if previous is not None:
            gate = previous["__interrupt__"][0].value
            self.assertEqual(gate["clarification"]["mode"], "technical_plan_generation_error")
            message = "请重新生成技术规划，并修复全部结构和契约错误。"
            entry = Command(resume={
                **{key: gate[key] for key in ("gateId", "artifact", "artifactRevision")},
                "action": "revise", "request": message, "answers": {"planning_recovery": message},
            })
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=responses) as model:
            state = await self.graph.ainvoke(entry, self.config)
        self.assertEqual(model.call_count, len(responses))
        return state, [call.args[0] for call in model.call_args_list]

    async def assert_whole_retry(self, failed):
        """点击前保留工作副本，点击后只发整份请求，新稿必须重新确认。"""
        error = failed["clarification"]["errors"][0]
        self.assertIn("点击重试将重新生成整份技术规划", error)
        self.assertNotIn("从未完成片段继续", error)
        self.assertTrue(self.store.path.is_file())
        self.assertFalse((self.root / "drafts/plans/technical-plan.json").exists())
        state, prompts = await self.advance([DOCUMENT], failed)
        self.assertTrue(prompts[0].startswith("生成阶段：whole_plan"))
        self.assertIn(self.start["request"], prompts[0])
        self.assertNotIn("修复全部结构和契约错误", prompts[0])
        self.assertEqual(state["__interrupt__"][0].value["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(state["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertFalse((self.root / "plans/technical-plan.json").exists())

    async def test_missing_section_retries_whole(self):
        """缺失章节找不到目标行时，等用户点击后才整份重生成。"""
        failed, _ = await self.advance(["## 实体\n无"])
        await self.assert_whole_retry(failed)

    async def test_multiple_repairs_keep_bindings_and_stop_at_confirmation(self):
        """在真实工作流中拒绝删绑定，随后累积两处修正，只落盘最终待确认稿。"""
        bad = DOCUMENT.replace("text | 是", "text | 错").replace("TodoList | 否", "Missing | 否")
        field = replace("实体字段 Todo", "text | 错", "text | 是")
        drop = [replace("页面操作 todos", "| add | | todo.add |\n", ""),
                replace("页面依赖 todos", "| todo.add | 否 | 保存待办 | 新增时 |\n", "")]
        schema = replace("接口 todo", "Missing | 否", "TodoList | 否")
        with repair_model([field, *drop], [field], [schema]) as prompts:
            state, _ = await self.advance([bad])
        self.assertIn("不能删除其实现", prompts[1])
        self.assertIn(bad, prompts[1])
        self.assertNotIn("text | 错", prompts[2])
        self.assertEqual(state["__interrupt__"][0].value["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(state["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertTrue((self.root / "drafts/plans/technical-plan.md").read_text(encoding="utf-8").endswith(DOCUMENT))
        self.assertFalse((self.root / "plans/technical-plan.json").exists())

    async def test_segment_failure_restarts_whole(self):
        """分段无法定位时，整份重试不受上一轮截断记录约束。"""
        failed, prompts = await self.advance([PlanningOutputTruncated("length"), "缺少目录"])
        self.assertTrue(prompts[1].startswith("生成阶段：catalog_registry"))
        await self.assert_whole_retry(failed)

    async def test_unlocated_after_final_repair_uses_full_context(self):
        """最终校验出现无行号的新错误时仍能基于同一原稿修复。"""
        row = next(line for line in DOCUMENT.splitlines() if line.startswith("| todo.add | 新增"))
        with patch("app.graph.nodes.planning._project_plan_validation_errors", side_effect=[
            ["Endpoint todo.add 说明不完整。"], ["缺少关联业务规则。"], [], [],
        ]), repair_model(
            [replace("接口 todo", row, row.replace("保存新待办。", "保存新增的待办记录。"))],
            [replace("接口 todo", row, row.replace("保存新待办。", "保存标题并创建待办记录。"))],
        ) as prompts:
            state, _ = await self.advance([DOCUMENT])
        self.assertIn("缺少关联业务规则", prompts[1])
        self.assertIn(DOCUMENT, prompts[1])
        self.assertEqual(state["clarification"]["mode"], "technical_plan_confirmation")

    async def test_stalled_section_offers_whole_only_on_second_click(self):
        """首轮停滞只重建故障章节，重建仍失败时第二次点击才允许整篇生成。"""
        bad = DOCUMENT.replace("| finish |", "| 错误 |")
        with patch("app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
                   side_effect=ValueError("纠错未完成")):
            with repair_model(DOCUMENT, DOCUMENT):
                failed, _ = await self.advance([bad])
            self.assertEqual(failed["technical_retry_next"], "section")
            self.assertIn("重做出错章节", failed["clarification"]["errors"][0])
            with repair_model(DOCUMENT, DOCUMENT) as prompts:
                second, _ = await self.advance([], failed)
            self.assertIn("重建以下章节的错误内容：页面操作 todos", prompts[0])
            self.assertEqual(second["technical_retry_next"], "regenerate")
        await self.assert_whole_retry(second)

    async def test_failure_after_regeneration_still_resumes_original(self):
        """上一轮整份重试不会让新原稿修复耗尽后的手动重试再次整份生成。"""
        failed, _ = await self.advance(["## 实体\n无"])
        invalid = DOCUMENT.replace("| finish |", "| 错误 |")
        with repair_model(DOCUMENT, DOCUMENT), patch(
            "app.agents.main.technical_plan_revision.repair_technical_plan_changeset", side_effect=ValueError("纠错未完成"),
        ):
            failed, _ = await self.advance([invalid], failed)
        self.assertIn("修复未通过", failed["clarification"]["errors"][0])
        rejected = self.root / "drafts/plans/technical-plan.rejected.md"
        self.assertEqual(rejected.read_bytes(), invalid.encode("utf-8"))
        self.assertFalse((self.root / "drafts/plans/technical-plan.md").exists())
        # 模拟已有修复稿误改了接口标识。重试应从同一输入的原稿重新诊断。
        self.store.retain(failed["technical_plan_generation_input_sha256"], {
            "key": "whole", "original": invalid,
            "text": invalid.replace("todo.finish | 标记完成", "wrong | 签到"),
        })
        self.assertEqual(rejected.read_bytes(), invalid.encode("utf-8"))
        rejected.write_bytes("排查用副本发生变化".encode("utf-8"))
        with repair_model([replace("页面操作 todos", "| 错误 |", "| finish |")]) as prompts:
            state, _ = await self.advance([], failed)
        self.assertIn(invalid, prompts[0])
        self.assertNotIn("排查用副本发生变化", prompts[0])
        self.assertFalse(rejected.exists())
        self.assertNotIn("wrong | 签到", prompts[0])
        self.assertIn(self.start["request"], prompts[0])
        self.assertNotIn("修复全部结构和契约错误", prompts[0])
        self.assertEqual(state["clarification"]["mode"], "technical_plan_confirmation")

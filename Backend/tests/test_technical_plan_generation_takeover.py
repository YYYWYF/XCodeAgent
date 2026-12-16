"""首版纠错通过真实工具循环重拟修改，覆盖重复方案、无进展和失败原稿。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from tests.technical_plan_repair_model import repair_model, replace
from tests.test_technical_plan_fragment_editor import ScriptedEditorModel, tool_response
from tests.test_technical_plan_whole import DOCUMENT


class GenerationTakeoverTests(TestCase):
    """用可控模型输出触发原生 Agent 和完整 Markdown 校验。"""

    def setUp(self):
        """准备一个有错误动作的整稿和具有非 ASCII 路径的临时工作区。"""
        workspace = self.enterContext(TemporaryDirectory(prefix="技术规划 纠错 "))
        page = {"pageId": "todos", "actions": [
            {"actionId": aid, "behavior": {"type": "business"}} for aid in ("add", "finish")
        ]}
        self.requirement = {"confirmed_product_plan": {"pages": [page]}, "technical_plan_generation_workspace": workspace}
        self.store = TechnicalPlanFragmentStore(workspace)
        self.rejected = Path(workspace).resolve() / ".devagentstudio/drafts/plans/technical-plan.rejected.md"
        self.original = DOCUMENT.replace("| finish | |", "| 错误 | |").replace("\n", "\r\n")
        self.invalid = replace("页面操作 todos", "| 错误 | |", "| 还是错 | |")
        self.correct = replace("页面操作 todos", "| 错误 | |", "| finish | |")
        self.finish = tool_response("finish_revision", checks=[{
            "requirement": "恢复原业务动作", "evidence_paths": ["/页面操作 todos"],
        }])
        self.progress = {}

    def generate(self):
        """只替换首次生成，后续纠错、回放与持久化均走真实入口。"""
        return generate_technical_plan_sections(
            self.requirement, invoke=Mock(return_value=self.original), fragments=self.progress,
        )

    def test_repeat_transfers_early_and_agent_replaces_batch(self):
        """重复失败两次立即交接，新方案从最初原稿执行，校验通过后仍须核对。"""
        agent = ScriptedEditorModel(responses=[
            tool_response("validate_plan"),
            tool_response("submit_operations", operations=[self.correct]), self.finish,
        ])
        with repair_model([self.invalid], [self.invalid], agent=agent) as prompts:
            self.generate()
        self.assertEqual(len(prompts), 2)
        self.assertIn("submit_operations", agent.seen_tools[0])
        self.assertIn("换一种修法", agent.seen_messages[1][0].content)
        self.assertEqual(self.progress["body"], DOCUMENT.replace("\n", "\r\n"))
        self.assertFalse(self.rejected.exists())

    def test_agent_can_start_without_operations(self):
        """未得到任何有效操作时仍能接管，三次不同错误保留原有预算。"""
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=[self.correct]), self.finish,
        ])
        with repair_model(ValueError("甲"), ValueError("乙"), ValueError("丙"), agent=agent) as prompts:
            self.generate()
        self.assertEqual(len(prompts), 3)
        self.assertIn("暂无可执行操作", agent.seen_messages[0][0].content)
        self.assertEqual(self.progress["body"], DOCUMENT.replace("\n", "\r\n"))

    def test_repeated_validation_stops_and_preserves_original(self):
        """原地重复校验不能消耗整个图预算，原稿保留原始字节，不保存最后的错误候选。"""
        agent = ScriptedEditorModel(responses=[tool_response("validate_plan") for _ in range(5)])
        with repair_model([self.invalid], [self.invalid], agent=agent), self.assertRaisesRegex(
            PlanningFragmentFailed, "连续 3 轮没有进展",
        ) as caught:
            self.generate()
        self.assertEqual(len(agent.seen_messages), 3)
        self.assertEqual(caught.exception.attempts, 4)
        self.assertIn("还是错", str(caught.exception))
        self.assertEqual(self.rejected.read_bytes(), self.original.encode("utf-8"))
        self.assertEqual(self.progress["pending"]["original"], self.original)
        self.assertNotIn("whole", self.progress["completed"])

    def test_useful_reads_and_reduced_errors_allow_more_rounds(self):
        """补读新章节以及实际减少错误不会被算成原地重复。"""
        self.original = self.original.replace("text | 是", "text | 错")
        field = replace("实体字段 Todo", "text | 错", "text | 是")
        agent = ScriptedEditorModel(responses=[
            tool_response("read_plan", path="/页面操作 todos"),
            tool_response("read_plan", path="/实体字段 Todo"),
            tool_response("read_plan", path="/接口 todo"),
            tool_response("submit_operations", operations=[field]),
            tool_response("submit_operations", operations=[field, self.correct]), self.finish,
        ])
        with repair_model([], [], agent=agent):
            self.generate()
        self.assertEqual(self.progress["body"], DOCUMENT.replace("\n", "\r\n"))

    def test_alternating_failures_stop_before_graph_limit(self):
        """在两个已知错误之间来回切换时，同样提前结束。"""
        other = replace("页面操作 todos", "| 错误 | |", "| 又错了 | |")
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=[edit])
            for edit in (other, self.invalid, other, self.invalid, self.correct)
        ])
        with repair_model([self.invalid], [self.invalid], agent=agent), self.assertRaisesRegex(
            PlanningFragmentFailed, "连续 3 轮没有进展",
        ):
            self.generate()
        self.assertEqual(len(agent.seen_messages), 4)
        self.assertEqual(self.rejected.read_bytes(), self.original.encode("utf-8"))

    def test_repeated_reads_do_not_reset_progress(self):
        """一次有效读取后，重复读取同一内容不能无限续期。"""
        agent = ScriptedEditorModel(responses=[
            tool_response("read_plan", path="/页面操作 todos") for _ in range(6)
        ])
        with repair_model([], [], agent=agent), self.assertRaisesRegex(PlanningFragmentFailed, "提前停止"):
            self.generate()
        self.assertEqual(len(agent.seen_messages), 4)

    def test_changing_error_names_and_reading_new_sections_cannot_renew_the_loop(self):
        """来回换错、每轮读新章节都不能不断重置进度。"""
        responses = []
        for n, title in enumerate(("实体", "接口分组", "数据类型 todo", "接口 todo", "页面依赖 todos")):
            edit = replace("页面操作 todos", "| 错误 | |", f"| 错误{n} | |")
            responses.extend([tool_response("submit_operations", operations=[edit]),
                              tool_response("read_plan", path="/" + title)])
        agent = ScriptedEditorModel(responses=responses)
        with repair_model([self.invalid], [self.invalid], agent=agent), self.assertRaisesRegex(
            PlanningFragmentFailed, "连续 3 轮没有进展",
        ):
            self.generate()
        self.assertLessEqual(len(agent.seen_messages), 7)
        self.assertEqual(self.rejected.read_bytes(), self.original.encode("utf-8"))

    def test_unbounded_distinct_reads_do_not_keep_the_agent_alive(self):
        """单独补读整个文档不能无限挤占修复轮次，同时保留原有有效补读空间。"""
        paths = ("实体", "接口分组", "实体字段 Todo", "接口 todo", "数据类型 todo", "页面操作 todos", "页面依赖 todos")
        agent = ScriptedEditorModel(responses=[tool_response("read_plan", path="/" + title) for title in paths])
        with repair_model([], [], agent=agent), self.assertRaisesRegex(PlanningFragmentFailed, "提前停止"):
            self.generate()
        self.assertEqual(len(agent.seen_messages), 6)
        self.assertEqual(self.rejected.read_bytes(), self.original.encode("utf-8"))

    def test_valid_candidate_still_needs_finish(self):
        """通过校验后若始终不核对证据，不能发布临时候选。"""
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=[self.correct]),
            *[tool_response("validate_plan") for _ in range(4)],
        ])
        with repair_model([], [], agent=agent), self.assertRaisesRegex(PlanningFragmentFailed, "未完成证据核对"):
            self.generate()
        self.assertNotIn("whole", self.progress["completed"])
        self.assertIn("finish_revision", agent.seen_messages[-1][0].content)

    def test_replan_cannot_remove_business_bindings(self):
        """重新提交整批操作也不能丢失有效绑定，必须从原稿重新保留业务调用。"""
        drop = [replace("页面操作 todos", "| add | | todo.add |\n", ""),
                replace("页面依赖 todos", "| todo.add | 否 | 保存待办 | 新增时 |\n", "")]
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=[self.correct, *drop]),
            tool_response("submit_operations", operations=[self.correct]), self.finish,
        ])
        with repair_model([], [], agent=agent):
            self.generate()
        self.assertIn("不能删除其实现", agent.seen_messages[1][-1].content)
        self.assertEqual(self.progress["body"], DOCUMENT.replace("\n", "\r\n"))

    def test_copy_follows_current_input_and_never_becomes_resume_source(self):
        """最终校验的原稿也应可见，更换输入使旧副本失效，迟到的修复不能覆盖新稿。"""
        first, second = "a" * 64, "b" * 64
        self.store.load(first)
        draft = {"key": "final", "original": self.original, "text": "未通过的修改"}
        self.store.retain(first, draft)
        self.assertEqual(self.rejected.read_bytes(), self.original.encode("utf-8"))
        self.store.load(second)
        self.assertFalse(self.rejected.exists())
        self.store.retain(second, {**draft, "original": "新原稿"})
        with self.assertRaisesRegex(ValueError, "输入已改变"):
            self.store.retain(first, draft)
        self.store.clear(first)
        self.assertEqual(self.rejected.read_text(encoding="utf-8"), "新原稿")
        self.store.clear(second)
        self.assertFalse(self.rejected.exists())

    def test_copy_sharing_violation_preserves_current_reference(self):
        """模拟 Windows 共享冲突，副本更新失败不能丢失恢复用的真实原稿。"""
        key = "a" * 64
        draft = {"key": "whole", "original": self.original, "text": self.original}
        self.store.load(key)
        with patch("app.workspace.prd_documents._replace", side_effect=PermissionError("文件被占用")), self.assertLogs(
            "uvicorn.error", level="WARNING",
        ):
            self.store.retain(key, draft)
        pending = {}
        self.store.load(key, pending=pending)
        self.assertEqual(pending, draft)
        self.assertFalse(self.rejected.exists())

    def test_junction_blocks_both_export_and_cleanup(self):
        """模拟 Windows 目录联接，写入和清理副本都不得穿过联接。"""
        key = "a" * 64
        self.store.load(key)
        self.rejected.parent.mkdir(parents=True)
        self.rejected.write_bytes(b"outside")
        with patch.object(Path, "is_junction", lambda path: path == self.rejected.parent, create=True), self.assertLogs(
            "uvicorn.error", level="WARNING",
        ):
            self.store.retain(key, {"key": "whole", "original": self.original, "text": self.original})
            self.assertEqual(self.rejected.read_bytes(), b"outside")
            self.store.clear(key)
            self.assertEqual(self.rejected.read_bytes(), b"outside")

    def test_segment_is_not_exported_as_an_entire_plan(self):
        """截断后尚未组装的独立片段只保留原有恢复引用。"""
        key = "b" * 64
        self.store.load(key)
        self.store.retain(key, {"key": "contract:todo", "original": "接口片段", "text": "工作副本"})
        self.assertFalse(self.rejected.exists())

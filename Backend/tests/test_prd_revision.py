"""Markdown 工具、需求修订和提交边界的回归。只替换模型响应。"""

import tempfile
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.graph.application_planning_workflow import build_application_planning_graph
from app.graph.nodes.merged_prd import generate_document, review_document
from app.services.run_workers import RunCancelledError
from app.tools.markdown_document import EditDocument, MarkdownEditBatch
from app.workspace.prd_documents import PRD, PRODUCT, persist_prd, prepare_prd, read_prd
from tests.test_merged_prd import MARKDOWN, revision_message, setup_workspace
from tests.test_requirement_document_special_interactions import submission


class MarkdownToolsTest(unittest.TestCase):
    """验证通用工具不依赖产品数据结构或磁盘路径。"""

    def setUp(self):
        """混合行尾、缩进和无末尾换行均须保留。"""
        self.source = "# 标题\r\n  - 甲\r\n  - 乙\n  - 甲"

    def test_precise_edits_preserve_unrelated_bytes(self):
        """按本批最新结果连续替换，模型使用 LF 定位 Windows 多行片段。"""
        batch = MarkdownEditBatch(edits=[
            EditDocument(old_string="# 标题\n  - 甲", new_string="# 标题\n  - 甲\n  - 丙"),
            EditDocument(old_string="  - 丙", new_string="  - 新增"),
        ])
        self.assertEqual(batch.apply(self.source), self.source.replace("  - 乙", "  - 新增\r\n  - 乙"))

    def test_ambiguous_missing_and_unsafe_edits_do_not_mutate(self):
        """拒绝歧义、空匹配、无变化、整篇替换和路径参数。"""
        for old, new in [("甲", "丁"), ("不存在", "丁"), ("  ", "丁"), ("乙", "乙"), (self.source, "丁")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                MarkdownEditBatch(edits=[EditDocument(old_string=old, new_string=new)]).apply(self.source)
        edit = {"old_string": "甲", "new_string": "丁"}
        for args in ({"edits": []}, {"edits": [edit], "path": "other.md"},
                     {"edits": [{**edit, "path": "other.md"}]}, {"edits": [{**edit, "replace_all": "true"}]}):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                MarkdownEditBatch.model_validate(args)

    def test_explicit_replace_all_and_undo(self):
        """全局替换需显式开启，改回原稿不能作为新版本。"""
        edit = EditDocument(old_string="甲", new_string="丁", replace_all=True)
        self.assertEqual(MarkdownEditBatch(edits=[edit]).apply(self.source), self.source.replace("甲", "丁"))
        undo = EditDocument(old_string="丁", new_string="甲", replace_all=True)
        with self.assertRaisesRegex(ValueError, "实际修改"):
            MarkdownEditBatch(edits=[edit, undo]).apply(self.source)


def tool_reply(name: str, **args) -> AIMessage:
    """构造单次 LangChain 工具请求。"""
    return AIMessage(content="", tool_calls=[{"name": name, "id": name, "args": args}])


class PrdRevisionTest(unittest.TestCase):
    """从真实的待确认原稿出发，不在模型回合之间写入文件。"""

    def setUp(self):
        """准备隔离工作区和仅在工具层返回模拟响应的模型。"""
        folder = tempfile.TemporaryDirectory(prefix="需求工具 ")
        self.addCleanup(folder.cleanup)
        self.root = setup_workspace(folder.name)
        self.draft = self.root / "drafts"
        pending = persist_prd(self.root, prepare_prd(self.root, MARKDOWN))
        self.state = {**pending, "workspace": folder.name, "workflow_scope": "application_planning",
                      "application_planning_interaction": {"action": "revise", "request": "调整金额下限"}}
        factory = patch("app.agents.main.merged_prd.create_chat_model")
        self.model = factory.start().return_value
        self.addCleanup(factory.stop)
        self.editor = self.model.bind_tools.return_value.invoke

    def test_one_model_call_for_multiple_edits_and_confirmation(self):
        """模型一次给全操作，中间跳转暂时悬空，整批完成后校验并等待用户确认。"""
        self.editor.return_value = revision_message(
            ("→ `form_page`", "→ `new_page`"), ("## 页面 `form_page`", "## 页面 `new_page`"),
            ("大于 0", "大于 5"), ("大于 5", "大于 10"))
        revised = generate_document(self.state)
        self.editor.assert_called_once()
        self.model.bind_tools.return_value.stream.assert_not_called()
        tools = [convert_to_openai_tool(t)["function"] for t in self.model.bind_tools.call_args.args[0]]
        self.assertEqual([t["name"] for t in tools], ["MarkdownEditBatch", "ask_user"])
        self.assertEqual(tools[0]["parameters"]["properties"]["edits"]["items"]["required"],
                         ["old_string", "new_string"])
        updated = MARKDOWN.replace("大于 0", "大于 10").replace("form_page", "new_page")
        self.assertEqual(read_prd(self.draft).text, updated)
        self.assertIn("大于 10", revised["product_plan"]["pages"][1]["acceptance_criteria"][0])
        self.assertFalse(revised["requirements_confirmed"])
        self.assertFalse((self.root / PRD).exists())
        confirmed = review_document({**self.state, **revised, "application_planning_interaction": {"action": "confirm"}})
        self.assertTrue(confirmed["requirements_confirmed"])
        self.assertEqual(read_prd(self.root).text, updated)

    def test_failure_retries_complete_batch_from_original(self):
        """匹配和整稿校验失败后均从原稿重放，不把已成功的部分或工具历史带入下一次。"""
        replies = iter([
            revision_message(("大于 0", "大于 5"), ("新增账单", "新建账单")),
            revision_message(("大于 0", "大于 6"), ("→ `form_page`", "→ `missing_page`")),
            revision_message(("大于 0", "大于 10")),
        ])

        def respond(messages, **kwargs):
            """每次重试只携带原需求、同一原稿及本次诊断，磁盘不变。"""
            self.assertEqual(read_prd(self.draft).text, MARKDOWN)
            self.assertEqual(len(messages), 2)
            self.assertIn(MARKDOWN, messages[1].content)
            self.assertIn("调整金额下限", messages[1].content)
            return next(replies)

        self.editor.side_effect = respond
        generate_document(self.state)
        self.assertEqual(self.editor.call_count, 3)
        self.assertIn("第 2 项修改失败", self.editor.call_args_list[1].args[0][1].content)
        self.assertIn("匹配多处", self.editor.call_args_list[1].args[0][1].content)
        self.assertIn("跳转目标不存在", self.editor.call_args_list[2].args[0][1].content)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN.replace("大于 0", "大于 10"))

    def test_retry_preserves_participants_heading_when_removing_role_restrictions(self):
        """删除整个参与者章节时退回批次，重试保留标题、参与者 ID 和原有页面。"""
        participant = "- `member` 成员：管理账单"
        revised_participant = "- `member` 用户：登录后管理账单"
        self.editor.side_effect = [
            revision_message((f"# 业务参与者\n{participant}\n", "")),
            revision_message((participant, revised_participant)),
        ]
        interaction = {"action": "revise", "request": "取消角色限制，所有登录用户均可管理账单。"}
        revised = generate_document({**self.state, "application_planning_interaction": interaction})
        self.assertEqual(self.editor.call_count, 2)
        instructions, feedback = self.editor.call_args.args[0]
        self.assertIn("业务参与者描述谁使用应用及其职责", instructions.content)
        self.assertIn("缺少一级标题 ['业务参与者']", feedback.content)
        self.assertIn("逐字保留该标题", feedback.content)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN.replace(participant, revised_participant))
        self.assertFalse(revised["requirements_confirmed"])

    def test_clarification_is_separate_from_batch(self):
        """只提问时不提交编辑，回答后沿原始请求和磁盘版本生成一个批次。"""
        self.editor.side_effect = [
            tool_reply("ask_user", questions=[{"header": "下限", "question": "大于多少？", "type": "text"}]),
            revision_message(("大于 0", "大于 8")),
        ]
        waiting = generate_document(self.state)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)
        answer = {"action": "answer", "answers": {"下限": "大于 8"}}
        result = generate_document({**self.state, **waiting, "application_planning_interaction": answer})
        prompt = self.editor.call_args.args[0][1].content
        self.assertIn("调整金额下限", prompt)
        self.assertIn("大于 8", prompt)
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual(read_prd(self.draft).text, MARKDOWN.replace("大于 0", "大于 8"))

    def test_invalid_batches_stop_after_three_attempts(self):
        """整稿、空批、混合工具、参数错误和局部失败都不能提交或回退为整篇生成。"""
        originals = [(self.draft / name).read_bytes() for name in (PRD, PRODUCT)]
        mixed = revision_message(("大于 0", "大于 2"))
        mixed.tool_calls.extend(tool_reply("ask_user", questions=[{"header": "范围", "question": "谁？",
                                                                   "type": "text"}]).tool_calls)
        for reply in (AIMessage(content=MARKDOWN), tool_reply("write_file"), revision_message(), mixed,
                      tool_reply("MarkdownEditBatch", edits=[{"old_string": "大于 0", "new_string": "大于 2",
                                                               "path": "other.md"}]),
                      revision_message(("大于 0", "大于 2"), ("未找到", "替换"))):
            self.editor.reset_mock()
            self.editor.return_value = reply
            with self.subTest(reply=reply), self.assertRaisesRegex(ValueError, "尝试 3 次"):
                generate_document(self.state)
            self.assertEqual(self.editor.call_count, 3)
            self.assertEqual([(self.draft / name).read_bytes() for name in (PRD, PRODUCT)], originals)
        self.model.bind_tools.return_value.stream.assert_not_called()

    def test_cancel_or_truncation_never_executes_a_partial_batch(self):
        """主动停止或明确截断时立即结束，截断前即使有合法批次也不采用。"""
        truncated = revision_message(("大于 0", "大于 2"))
        truncated.response_metadata = {"finish_reason": "length"}
        for reply, error in ((truncated, ValueError), (RunCancelledError("已取消"), RunCancelledError)):
            self.editor.reset_mock()
            self.editor.side_effect = [reply]
            with self.subTest(error=error), self.assertRaises(error):
                generate_document(self.state)
            self.editor.assert_called_once()
            self.assertEqual(read_prd(self.draft).text, MARKDOWN)

    def test_repair_cannot_turn_an_undo_into_a_new_revision(self):
        """格式修复撤销了唯一编辑时不更新索引和审阅版本。"""
        original = (self.draft / PRODUCT).read_bytes()
        self.editor.return_value = revision_message(("→ `form_page`", "`form_page`"))
        self.model.invoke.return_value = AIMessage(content="- 页面跳转 `open_form` 进入表单 → `form_page`")
        with self.assertRaisesRegex(ValueError, "没有实际变化"):
            generate_document(self.state)
        self.assertEqual((self.draft / PRODUCT).read_bytes(), original)

    def test_missing_baseline_cannot_trigger_regeneration(self):
        """修订丢失索引时不能回退为首次生成。"""
        (self.draft / PRODUCT).rename(self.draft / "specs" / "incomplete.json")
        with self.assertRaisesRegex(ValueError, "缺少当前需求原稿"):
            generate_document(self.state)
        self.model.bind_tools.assert_not_called()

    def test_concurrent_save_wins(self):
        """从正式版或待确认稿开始的修订都不能覆盖并发的手动编辑。"""
        manual = MARKDOWN.replace("大于 0", "大于 100")

        def save_first(*args, **kwargs):
            """模拟模型工作期间手动保存最新草稿。"""
            persist_prd(self.root, prepare_prd(self.root, manual))
            return revision_message(("大于 0", "大于 3"))

        self.editor.side_effect = save_first
        with self.assertRaisesRegex(ValueError, "已更新"):
            generate_document(self.state)
        self.assertEqual(read_prd(self.draft).text, manual)
        formal = persist_prd(self.root, prepare_prd(self.root, MARKDOWN, confirmed=True), promote=True)
        with self.assertRaisesRegex(ValueError, "已更新"):
            generate_document({**self.state, **formal})
        self.assertEqual(read_prd(self.draft).text, manual)
        self.assertEqual(read_prd(self.root).text, MARKDOWN)


class PrdRevisionGraphTest(unittest.IsolatedAsyncioTestCase):
    """验证真正的需求审阅入口能走到局部编辑并再次中断。"""

    async def test_revise_gate_then_confirm_latest_version(self):
        """首次只生成一次，修订调用工具，旧确认版本失效，确认新稿后才能推进。"""
        graph = build_application_planning_graph(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "prd-tools"}}
        with (tempfile.TemporaryDirectory() as workspace,
              patch("app.agents.main.merged_prd.create_chat_model") as factory,
              patch("app.graph.nodes.ui_confirmation", return_value={
                  "phase": "ui_confirmation", "status": "requires_user_input",
                  "clarification": {"mode": "ui_design_confirmation", "status": "requires_user_input",
                                    "questions": []}}) as ui):
            root = setup_workspace(workspace)
            model = factory.return_value.bind_tools.return_value
            model.stream.return_value = [AIMessageChunk(content=MARKDOWN)]
            model.invoke.return_value = revision_message(("大于 0", "大于 6"))
            await graph.ainvoke({"workspace": workspace, "request": "记账", "workflow_scope": "application_planning"},
                                config)
            first = await graph.aget_state(config)
            await graph.ainvoke(submission(first, "revise", request="金额必须大于 6"), config)
            revised = await graph.aget_state(config)
            self.assertEqual(revised.next, ("requirement_document_review",))
            self.assertFalse(revised.values["requirements_confirmed"])
            self.assertFalse((root / PRD).exists())
            self.assertNotEqual(first.values["requirement_spec"]["sourceSha256"],
                                revised.values["requirement_spec"]["sourceSha256"])
            ui.assert_not_called()
            await graph.ainvoke(submission(revised, "confirm"), config)
            self.assertTrue((await graph.aget_state(config)).values["requirements_confirmed"])
            self.assertEqual(read_prd(root).text, MARKDOWN.replace("大于 0", "大于 6"))
            model.stream.assert_called_once()
            model.invoke.assert_called_once()
            ui.assert_called_once()

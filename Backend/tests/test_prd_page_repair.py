"""首稿的页面承接、局部引用纠错和同轮章节重建。仅模拟模型返回。"""

from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from langchain_core.messages import AIMessage

from app.agents.main.prd_generation_repair import inspect_candidate
from app.graph.nodes.merged_prd import generate_document
from app.services.prd_action_draft import binding_choices
from app.services.prd_repair_draft import RepairDraft
from app.services.run_workers import RunCancelledError
from app.workspace.prd_documents import PRD, REJECTED_PRD, read_prd
from tests.test_merged_prd import MARKDOWN, TABLE, revision_message, setup_workspace
from tests.test_prd_generation import chunk
from tests.test_prd_repair import BROKEN_CRITERION, BROKEN_JUMP, CRITERION, FIX, JUMP


TITLE = "### 功能 `warning_panel` 账单异常提醒"
FEATURE = TITLE + "\n列表底部展示逾期账单和异常金额，可展开查看明细。\n验收项\n- `warn` 底部警告区列出异常账单。\n"
MISSING = MARKDOWN.replace("# 页面规划", FEATURE + "# 页面规划")
ANCHOR = "## 页面 `form_page` 账单表单"
BLOCK = TITLE + "\n- 信息 `alerts` 列表底部展示逾期账单和异常金额\n"
FIXED = MISSING.replace(ANCHOR, BLOCK + ANCHOR)
INSERT = revision_message((ANCHOR, BLOCK + ANCHOR))


def page_section(text: str) -> AIMessage:
    """模拟只返回一章的模型响应，范围检查和编译沿用生产实现。"""
    return AIMessage(content="# 页面规划" + text.split("# 页面规划")[1].split("# 权限要求")[0])


class PrdPageRepairTest(TestCase):
    """从生成入口检查最终草稿、确认状态和修复次数。"""

    def setUp(self):
        """使用带中文和空格的独立工作区，禁止真实请求和遥测。"""
        home = self.enterContext(TemporaryDirectory(prefix="页面 纠错 "))
        self.root = setup_workspace(home, authorized=True)
        self.draft = self.root / "drafts"
        self.state = dict(workspace=home, workflow_scope="application_planning", request="查看账单及底部异常提醒")
        self.model = self.enterContext(patch("app.agents.main.merged_prd.create_chat_model")).return_value
        self.enterContext(patch("app.services.generated_document_inclusion.report_inclusion_rate"))
        self.editor = self.model.bind_tools.return_value
        self.editor.stream.return_value = chunk(MISSING)

    def test_missing_feature_without_candidate_reaches_review(self):
        """没有规则候选时模型可补展示组，保留已有权限、页面、跳转和 CRLF。"""
        raw = MISSING.replace("无", TABLE).replace("\n", "\r\n")
        _, errors = inspect_candidate(self.root, RepairDraft(raw, raw, ""))
        self.assertEqual(errors, ["L1: 未承接功能 ['warning_panel']"])
        self.assertFalse(binding_choices(raw, errors))
        self.editor.stream.return_value = chunk(raw)
        self.editor.invoke.return_value = INSERT
        state = generate_document(self.state)
        self.assertFalse(state["requirements_confirmed"])
        self.assertFalse((self.root / PRD).exists())
        self.assertFalse((self.draft / REJECTED_PRD).exists())
        self.editor.invoke.assert_called_once()
        self.model.invoke.assert_not_called()
        question = self.editor.invoke.call_args.args[0][1].content
        for value in (TITLE, "未承接功能", self.state["request"], "逐字连续摘取", JUMP):
            self.assertIn(value, question)
        bundle = read_prd(self.draft)
        self.assertEqual(bundle.text, FIXED.replace("无", TABLE).replace("\n", "\r\n"))
        self.assertEqual(bundle.index["pages"][0]["coverage"][-1],
                         {"featureId": "warning_panel", "itemIds": ["alerts"]})

    def test_uncovered_after_format_repair_and_multiple_groups(self):
        """先修排版才暴露两个未关联功能，分两轮修复仍计为进展。"""
        other = "### 功能 `totals` 汇总"
        extra = other + "\n顶部展示本月合计。\n验收项\n- `total` 显示合计。\n"
        info = other + "\n- 信息 `total_amount` 顶部展示本月合计\n"
        src = MISSING.replace("# 页面规划", extra + "# 页面规划")
        self.editor.stream.return_value = chunk(src.replace(CRITERION, BROKEN_CRITERION))
        self.editor.invoke.side_effect = [FIX, INSERT, revision_message((ANCHOR, info + ANCHOR))]
        generate_document(self.state)
        self.assertEqual(read_prd(self.draft).text, src.replace(ANCHOR, BLOCK + info + ANCHOR))
        self.assertEqual(self.editor.invoke.call_count, 3)
        self.model.invoke.assert_not_called()

    def test_unsupported_additions_and_action_takeover_rejected(self):
        """模型不能造字段、混入业务规则或把现有动作抢到新增展示组。"""
        invented = BLOCK.replace("列表底部展示逾期账单和异常金额", "展示身份证号")
        steal = "- 组合操作 `save`"
        self.editor.invoke.side_effect = [
            revision_message((ANCHOR, invented + ANCHOR)),
            revision_message((steal, BLOCK + steal)),
            revision_message((ANCHOR, BLOCK + ANCHOR), ("大于 0", "大于 5")),
            INSERT,
        ]
        generate_document(self.state)
        self.assertEqual(self.editor.invoke.call_count, 4)
        self.assertEqual(read_prd(self.draft).text, FIXED)

    def test_action_named_by_acceptance_can_be_bound_without_fake_information(self):
        """按钮名与功能名不同，验收原文明确点名时只补已有功能标题。"""
        heading = "### 功能 `archive` 归档"
        feature = heading + "\n保存当月账单副本。\n验收项\n- `copy` 点击“生成副本”后完成归档。\n"
        action = "- 业务操作 `copy_bill` 生成副本：保存当月账单副本"
        raw = MARKDOWN.replace("# 页面规划", feature + "# 页面规划").replace("账单明细", "账单明细\n" + action)
        self.editor.stream.return_value = chunk(raw)
        self.editor.invoke.return_value = AIMessage(content="", tool_calls=[
            {"name": "ApplyPrdFix", "args": {"choice": 1}, "id": "one"}])
        generate_document(self.state)
        self.assertEqual(read_prd(self.draft).text, raw.replace(action, heading + "\n" + action))
        self.editor.invoke.assert_called_once()
        self.model.invoke.assert_not_called()

    def test_wrong_reference_requires_unique_original_name(self):
        """引用错误必须原行点名目标，只接纳唯一正确 ID，不能顺便换到另一页。"""
        heading = "### 功能 `view_bills` 查看账单\n- 信息"
        wrong = heading.replace("view_bills", "wrong")
        jump = JUMP.replace("进入表单", "进入账单表单")
        broken = jump.replace("form_page", "bad_target")
        self.editor.stream.return_value = chunk(MARKDOWN.replace(heading, wrong).replace(JUMP, broken))
        self.editor.invoke.side_effect = [
            revision_message((wrong, heading), (broken, jump.replace("form_page", "list_page"))),
            revision_message((wrong, heading), (broken, jump)),
        ]
        generate_document(self.state)
        self.assertEqual(self.editor.invoke.call_count, 2)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN.replace(JUMP, jump))
        self.model.invoke.assert_not_called()

    def test_stalled_repair_rebuilds_once_in_same_run(self):
        """无效局部提案到达停滞上限后自动重建，成功直接进入待确认。"""
        self.editor.invoke.return_value = revision_message()
        self.model.invoke.return_value = page_section(FIXED)
        state = generate_document(self.state)
        self.assertFalse(state["requirements_confirmed"])
        self.editor.stream.assert_called_once()
        self.assertEqual(self.editor.invoke.call_count, 5)
        self.model.invoke.assert_called_once()
        self.assertIn("未承接功能", self.model.invoke.call_args.args[0])
        self.assertEqual(read_prd(self.draft).text, FIXED)
        self.assertFalse((self.draft / REJECTED_PRD).exists())

    def test_partial_progress_and_repaired_action_id_survive_rebuild(self):
        """前一处排版已经修好时，章节重建只处理剩余操作标识，不能误判为添加操作。"""
        raw = MARKDOWN.replace(JUMP, BROKEN_JUMP).replace(CRITERION, BROKEN_CRITERION)
        self.editor.stream.return_value = chunk(raw)
        self.editor.invoke.side_effect = [FIX, *([revision_message()] * 4)]
        self.model.invoke.return_value = page_section(MARKDOWN)
        self.assertFalse(generate_document(self.state)["requirements_confirmed"])
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)
        self.assertIn(CRITERION, self.model.invoke.call_args.args[0])
        self.model.invoke.assert_called_once()

    def test_cross_page_acceptance_rebuild_keeps_pages_unchanged(self):
        """跨页验收单章可在同轮修正，保留此前所有内容、原始换行符和文件尾。"""
        expected = MARKDOWN.replace("\n", "\r\n")
        self.editor.stream.return_value = chunk(expected.replace("`find_bill`", "`find_bill"))
        self.editor.invoke.return_value = revision_message()
        self.model.invoke.return_value = AIMessage(content="# 跨页验收" + MARKDOWN.split("# 跨页验收")[1])
        self.assertFalse(generate_document(self.state)["requirements_confirmed"])
        self.assertEqual((self.draft / PRD).read_bytes(), expected.encode())
        self.model.invoke.assert_called_once()

    def test_section_cannot_change_business_on_retry(self):
        """两次生成均出现相同问题时提前停止，不能接受篡改业务的重建结果。"""
        for text in (FIXED.replace("保存，失败保留输入", "删除，失败保留输入"), MISSING,
                     FIXED.replace("列表底部展示逾期账单和异常金额\n", "新增银行卡号\n")):
            with self.subTest(text=text[-180:]):
                self.editor.stream.return_value = chunk(MISSING)
                self.editor.invoke.return_value = revision_message()
                self.model.invoke.return_value = page_section(text)
                with self.assertRaisesRegex(ValueError, "重试将重新生成需求文档.*未承接功能"):
                    generate_document(self.state)
                self.assertEqual(self.editor.stream.call_count, 2)
                self.assertEqual(self.editor.invoke.call_count, 10)
                self.assertEqual(self.model.invoke.call_count, 2)
                self.assertEqual((self.draft / REJECTED_PRD).read_bytes(), MISSING.encode())
                self.assertFalse((self.draft / PRD).exists())
                self.model.reset_mock()

    def test_cancel_and_transport_do_not_escalate(self):
        """外部异常不应被误判为内容错误触发第二次模型调用。"""
        for error in (RuntimeError("中断"), RunCancelledError("停止")):
            self.editor.stream.return_value = chunk(MISSING)
            self.editor.invoke.side_effect = error
            with self.assertRaises(type(error)):
                generate_document(self.state)
            self.model.invoke.assert_not_called()

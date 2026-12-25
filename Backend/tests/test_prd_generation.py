"""需求首稿、独立诊断、工具接管、截断及失败恢复。禁止测试访问真实模型。"""

import tempfile
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk

from app.agents.main.prd_generation_repair import inspect_candidate
from app.graph.nodes.merged_prd import generate_document
from app.services.planning_recovery_facts import PlanningRecoveryFacts, planning_continue_context
from app.services.prd_draft import assemble_prd
from app.services.prd_repair import protect_changes
from app.services.prd_repair_draft import RepairDraft, prepare_repair_retry
from app.workspace.prd_documents import PRD, PRODUCT, compile_prd, persist_prd, prepare_prd, read_prd
from tests.test_merged_prd import MARKDOWN, TABLE, revision_message, setup_workspace
from tests.test_prd_repair import BROKEN, BROKEN_CRITERION, BROKEN_JUMP, CRITERION, FIX, JUMP


def chunk(text: str, reason: str = "stop"):
    """模拟完整模型返回，保留真正的长度终止信号。"""
    return [AIMessageChunk(content=text, response_metadata={"finish_reason": reason})]


def segments():
    """四段均由同一份已确认规则的样例构造，第一段的临时目录不属于原文。"""
    overview, body = MARKDOWN.split("# 功能需求")
    features, pages = body.split("# 页面规划")
    page, tail = pages.split("# 权限要求")
    catalog = "\n".join(line for line in features.splitlines() if line.startswith("##"))
    return [chunk(overview + "# 功能目录\n" + catalog), chunk("# 功能需求" + features),
            chunk("# 页面规划" + page), chunk("# 权限要求" + tail)]


class PrdGenerationTest(unittest.IsolatedAsyncioTestCase):
    """经真实编译与联合审阅入口验证，模型只替换传输。"""

    def setUp(self):
        """独立应用和线程，避免测试间的失败候选相互覆盖。"""
        folder = tempfile.TemporaryDirectory(prefix="需求 首稿 ")
        self.addCleanup(folder.cleanup)
        self.root = setup_workspace(folder.name, authorized=True)
        self.draft = self.root / "drafts"
        self.state = {"workspace": folder.name, "workflow_scope": "application_planning", "request": "家庭记账",
                      "active_thread_id": "test", "active_run_id": "first"}
        factory = patch("app.agents.main.merged_prd.create_chat_model")
        self.model = factory.start().return_value
        self.addCleanup(factory.stop)
        self.stream = self.model.bind_tools.return_value.stream
        self.editor = self.model.bind_tools.return_value.invoke

    def retry(self, **updates):
        """重试只能使用本次失败关联的候选。"""
        self.assertTrue(prepare_repair_retry(self.root, "test", "first", None, ""))
        return generate_document({**self.state, **updates, "active_run_id": "next",
                                  "prd_repair_retry": {"run": "next", "source": "first"}})

    def test_first_draft_and_table_compile_to_same_permissions(self):
        """同一对反引号包裹多个已声明角色，旧问题不再触发模型。"""
        example = MARKDOWN.replace("# 功能需求", "- `auditor` 审核员\n# 功能需求")
        expected = TABLE.replace("`member`", "`member`, `auditor`")
        for row in ("- 功能操作 `add_bill` → `save`：`member,auditor`",
                    TABLE.replace("`member`", "`member，auditor`")):
            text = example.replace("无", row).replace("### 功能 `add_bill` 新增账单\n- ", "### 功能 `add_bill`\n- ")
            normalized = assemble_prd(text.replace("\n", "\r\n"))
            self.assertEqual(normalized, example.replace("无", expected).replace("\n", "\r\n"))
            self.assertEqual(compile_prd(normalized).index["permissionRules"][0]["defaultGrantedRoleIds"],
                             ["member", "auditor"])
        self.stream.return_value = chunk(text)
        result = generate_document(self.state)
        self.assertFalse(result["requirements_confirmed"])
        self.editor.assert_not_called()
        self.assertEqual(read_prd(self.draft).text, example.replace("无", expected))

    def test_invalid_role_is_never_guessed(self):
        """中文解释、否定和未声明 ID 都进入澄清，不能根据字面片段默认授权。"""
        for role in ("除 member 外", "`member,unknown`", "成员", "无", "`member` 和 `visitor`"):
            self.stream.return_value = chunk(MARKDOWN.replace("无", TABLE.replace("`member`", role)))
            result = generate_document(self.state)
            self.assertEqual(result["requirement_spec"]["confirmation_status"], "pending_user_input")
            self.assertIn("允许哪些", result["clarification"]["questions"][0]["question"])
            self.assertFalse((self.draft / PRODUCT).exists())
        self.editor.assert_not_called()

    def test_independent_diagnostics_and_batch(self):
        """验收与跳转两处独立错误一次诊断一次修复，无关内容和稳定 ID 原样保留。"""
        source = BROKEN.replace(JUMP, BROKEN_JUMP)
        self.stream.return_value = chunk(source)
        self.editor.return_value = revision_message((BROKEN_CRITERION, CRITERION), (BROKEN_JUMP, JUMP))
        result = generate_document(self.state)
        self.assertFalse(result["requirements_confirmed"])
        self.editor.assert_called_once()
        request = self.editor.call_args.args[0][1].content
        self.assertIn("需要明确的 ID", request)
        self.assertIn("操作格式无效", request)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)

    def test_permission_grants_checked_even_when_page_is_broken(self):
        """独立诊断不因页面操作有误就跳过错误的角色清单。"""
        text = MARKDOWN.replace(JUMP, BROKEN_JUMP).replace("无", TABLE.replace("`member`", "`unknown`"))
        bundle, issues = inspect_candidate(self.root, RepairDraft(text, text, ""))
        self.assertIsNone(bundle)
        self.assertTrue(any("操作格式无效" in e for e in issues))
        self.assertTrue(any("引用未知角色" in e for e in issues))

    def test_ordered_steps_preserved_only_for_clear_first_draft(self):
        """明确的两个步骤修正父项类型，修订和否定语义均不重组。"""
        text = MARKDOWN.replace("- 组合操作 `save`", "- 业务操作 `save`")
        self.assertEqual(assemble_prd(text), MARKDOWN)
        self.assertEqual(assemble_prd(text, first=False), text)
        pair = "- 业务操作 `create` 创建未成功时提示错误\n- 页面跳转 `open` 创建成功后打开 → `form_page`"
        negative = MARKDOWN.replace(JUMP, pair)
        self.assertEqual(assemble_prd(negative), negative)

    def test_repeat_switches_to_agent_with_read_and_fix(self):
        """相同无效提案两次后提前交接，工具仅可查看工作副本。"""
        self.stream.return_value = chunk(BROKEN)
        invalid = revision_message(("不存在", "文本"))
        read = AIMessage(content="", tool_calls=[{"name": "ReadPrdLines", "args": {"start": 10, "count": 1}, "id": "rd"}])
        self.editor.side_effect = [invalid, invalid, read, FIX]
        generate_document(self.state)
        self.assertEqual(self.editor.call_count, 4)
        self.assertEqual(self.model.bind_tools.call_args.args[0][1].__name__, "ReadPrdLines")
        self.assertIn(BROKEN_CRITERION, self.editor.call_args.args[0][-1].content)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN)

    def test_guard_refuses_semantic_changes(self):
        """任何一次修复都不能偷换确认、数字、目标、授权或操作顺序。"""
        text = MARKDOWN.replace("无", TABLE)
        for old, new in [("大于 0", "大于 8"), ("→ `form_page`", "→ `list_page`"),
                         ("| `member`", "| `admin`"), ("保存，失败", "需确认 保存，失败"),
                         (JUMP, ""), ("- 信息", "- 业务操作")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                protect_changes(text, text.replace(old, new), [f"L{i}: 排版" for i in range(1, 50)])

    def test_truncation_restarts_four_parts_and_verifies(self):
        """截断的前缀和临时目录不进入正式文档，后段携带前段上下文。"""
        self.stream.return_value = chunk("残缺的原稿", "length")
        self.model.stream.side_effect = segments()
        result = generate_document(self.state)
        self.assertFalse(result["requirements_confirmed"])
        self.assertEqual(self.model.stream.call_count, 4)
        self.assertIn("家庭成员记账", self.model.stream.call_args.args[0])
        self.assertNotIn("残缺的原稿", self.model.stream.call_args.args[0])
        self.assertNotIn("# 功能目录", read_prd(self.draft).text)
        self.assertFalse((self.root / PRD).exists())

    def test_segment_retry_starts_at_parts(self):
        """后段错用 ID 时不拼接，重试不再次生成必然截断的整稿。"""
        self.stream.return_value = chunk("截断证据", "max_tokens")
        parts = segments()
        self.model.stream.side_effect = [parts[0], chunk("# 功能需求\n## 模块 `other` 其他"), *parts[1:]]
        with self.assertRaisesRegex(ValueError, "目录不一致"):
            generate_document(self.state)
        self.assertEqual((self.draft / "specs/product.rejected.md").read_text(encoding="utf-8"), "截断证据")
        self.assertFalse((self.draft / PRODUCT).exists())
        self.assertFalse(self.retry()["requirements_confirmed"])
        self.assertEqual(self.model.stream.call_count, 5)
        self.stream.assert_called_once()

    def test_unusable_text_regenerates_only_on_retry(self):
        """无法寻址时保留原稿，点击重试才重新请求全文。"""
        self.stream.side_effect = [chunk("只有开头"), chunk(MARKDOWN)]
        with self.assertRaisesRegex(ValueError, "重试将重新生成"):
            generate_document(self.state)
        self.stream.assert_called_once()
        self.assertFalse(self.retry()["requirements_confirmed"])
        self.assertEqual(self.stream.call_count, 2)
        self.assertIn('上次失败的只读诊断', self.stream.call_args.args[0])

    def test_missing_identifier_skips_unproductive_repair(self):
        """缺少参与者 ID 时不凭空制造角色，重试时保留原始需求和首次诊断。"""
        original = MARKDOWN.replace("`member` 成员：管理账单", "无：未指定业务角色")
        self.stream.side_effect = [chunk(original), chunk(MARKDOWN)]
        with self.assertRaisesRegex(ValueError, "重试将重新生成.*需要明确的 ID"):
            generate_document(self.state)
        self.editor.assert_not_called()
        self.assertFalse((self.draft / PRODUCT).exists())
        self.assertFalse(self.retry()["requirements_confirmed"])
        self.assertIn("需要明确的 ID", self.stream.call_args.args[0])
        self.assertEqual(self.stream.call_count, 2)

    def test_streams_model_thinking_without_polluting_prd_markdown(self):
        """需求生成流式收到思考块时推送思考过程事件且绝不把思考正文混入需求文档。"""
        from langchain_core.messages import AIMessageChunk
        from app.agents.main.merged_prd import generate_prd
        from app.agents.messages import extract_chunk_thinking_text

        anthropic_chunk = AIMessageChunk(content=[{"type": "thinking", "thinking": "先梳理业务参与者"}])
        openai_chunk = AIMessageChunk(content="", additional_kwargs={"reasoning_content": "再规划页面操作"})
        text_chunk = AIMessageChunk(content=[{"type": "text", "text": "# 产品概述\n正文内容"}])
        self.assertEqual(extract_chunk_thinking_text(anthropic_chunk), "先梳理业务参与者")
        self.assertEqual(extract_chunk_thinking_text(openai_chunk), "再规划页面操作")
        self.assertEqual(extract_chunk_thinking_text(text_chunk), "")

        emitted: list[tuple[str, str, bool]] = []
        self.stream.return_value = [anthropic_chunk, openai_chunk, text_chunk]
        with patch(
            "app.agents.main.merged_prd.emit_prd_output",
            side_effect=lambda kind="thinking", text="", *, done=False: emitted.append((kind, text, done)),
        ):
            doc, clarification = generate_prd("做一个账本", "", 0, lambda _t: None, allow_questions=True)
        self.assertEqual(clarification, {})
        self.assertEqual(doc, "# 产品概述\n正文内容")
        combined_thinking = "".join(text for kind, text, _ in emitted if kind == "thinking")
        combined_output = "".join(text for kind, text, _ in emitted if kind == "output")
        self.assertIn("先梳理业务参与者", combined_thinking)
        self.assertIn("再规划页面操作", combined_thinking)
        self.assertEqual(combined_output, "# 产品概述\n正文内容")
        self.assertTrue(any(done for _, _, done in emitted))

    async def resume(self, state):
        """从实际的节点继续入口取回输入，仅隔离外部运行记录。"""
        facts = PlanningRecoveryFacts(values=state, node="requirements", snapshot=None, origin="checkpoint")
        with patch("app.services.execution_recovery.observe_execution_started"), patch(
                "app.services.failed_run_cleanup.require_failed_run_drained"):
            context = await planning_continue_context(workspace=state["workspace"], thread_id="test",
                                                      application_id=None, graph=None, facts=facts, run_id="next")
        return generate_document(context.fork_snapshot.values)

    async def test_resume_after_answer_keeps_user_input_once(self):
        """重试由答案生成的失败稿，指纹应一致，原请求与人类回答各出现一次。"""
        state = {**self.state, "clarification": {"questions": [{"id": "scope", "question": "查看周期"}]},
                 "requirement_changeset_context": {"request": "家庭记账"},
                 "application_planning_interaction": {"action": "answer", "answers": {"scope": "只看当月"}}}
        self.stream.side_effect = [chunk("无效正文"), chunk(MARKDOWN)]
        with self.assertRaisesRegex(ValueError, "重试将重新生成"):
            generate_document(state)
        self.assertFalse((await self.resume(state))["requirements_confirmed"])
        prompt = self.stream.call_args.args[0]
        self.assertEqual(prompt.count("家庭记账"), 1)
        self.assertEqual(prompt.count("只看当月"), 1)
        self.assertFalse((self.root / PRD).exists())

    async def test_resume_before_candidate_repeats_revision_not_confirmation(self):
        """修改工具尚未交付候选就中断，继续时不能把原稿直接送回审阅。"""
        fields = persist_prd(self.root, prepare_prd(self.root, MARKDOWN))
        state = {**self.state, **fields, "application_planning_interaction": {
            "action": "revise", "request": "调整为按自然月查看"}}
        self.editor.side_effect = [revision_message(), revision_message(), revision_message(),
                                   revision_message(("按月查看。", "按自然月查看。"))]
        with self.assertRaisesRegex(ValueError, "需求修改尝试"):
            generate_document(state)
        self.assertFalse((await self.resume(state))["requirements_confirmed"])
        self.assertEqual(self.editor.call_count, 4)
        self.assertIn("调整为按自然月查看", self.editor.call_args.args[0][1].content)
        self.assertIn("按自然月查看。", read_prd(self.draft).text)
        self.stream.assert_not_called()

    async def test_revision_retry_can_read_lines_without_spending_an_edit(self):
        """首次修订耗尽后只读定位，不将读工具当作修改或把原稿替换为首稿。"""
        fields = persist_prd(self.root, prepare_prd(self.root, MARKDOWN))
        state = {**self.state, **fields, "application_planning_interaction": {
            "action": "revise", "request": "按自然月查看"}}
        query = AIMessage(content="", tool_calls=[{"name": "ReadPrdLines", "id": "read", "args": {"start": 8}}])
        self.editor.side_effect = [*([revision_message()] * 3), query, revision_message(), revision_message(),
                                   revision_message(("按月查看。", "按自然月查看。"))]
        with self.assertRaisesRegex(ValueError, "需求修改尝试"):
            generate_document(state)
        self.assertFalse((await self.resume(state))["requirements_confirmed"])
        self.assertIn("只读原稿 L8", self.editor.call_args.args[0][1].content)
        self.assertEqual(self.editor.call_count, 7)
        self.assertEqual(read_prd(self.draft).text, MARKDOWN.replace("按月查看。", "按自然月查看。"))
        self.stream.assert_not_called()

    def test_input_changes_prevent_reuse(self):
        """原有需求或材料发生变化时停止，不回写已过期副本。"""
        self.stream.return_value = chunk("无效首稿")
        with self.assertRaises(ValueError):
            generate_document(self.state)
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.retry(request="另一份需求")
        self.stream.assert_called_once()

    def test_page_item_ids_and_confirmation(self):
        """同页重名信息各自保留内容。只有显式确认标记才允许前移。"""
        text = MARKDOWN.replace(JUMP, "- 信息 `records` 金额汇总\n- 业务操作 `reset` 重置，需确认：确认后重置\n" + JUMP)
        bundle, errors = inspect_candidate(self.root, RepairDraft(text, text, ""))
        self.assertFalse(errors)
        self.assertTrue(bundle.plan["pages"][0]["actions"][0]["requiresConfirmation"])
        self.assertEqual([item["itemId"] for item in bundle.plan["pages"][0]["information_items"]],
                         ["records", "records_2"])
        self.assertIn("金额汇总", bundle.text)
        self.assertNotIn("`reset` 需确认", assemble_prd(text.replace("需确认：", "不需确认：")))

"""真实步骤投影、保守回退以及本次运行缓存隔离。"""

import json
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from app.agents.frontend.history_projection import paired_messages
from app.agents.frontend.model_context import INITIAL_TASKS_ID
from app.agents.frontend.model_step_context import ordinary_page_step, project_core_reference_index
from app.agents.frontend.scoped_prompt import page_generation_parts
from app.agents.frontend.task_packet import PAGE, _standard_rules
from tests import test_frontend_expected_missing as fixture
from tests import test_frontend_request_history as history
from tests.test_frontend_core_docs import _context


class StepProjectionTests(TestCase):
    """控制回执与权威状态共同满足要求时才允许去重。"""

    def test_real_page_steps(self):
        """同页各步保留最近推进，去重早期控制回执，原始推进和契约完整。"""
        for mode in ("sync", "async"):
            case = fixture.FrontendExpectedMissingTests()
            self.addCleanup(case.doCleanups)
            task = fixture.page("Orders")
            task["implementation_contract"]["frontend_standards"] = _standard_rules(PAGE)
            before = deepcopy(task)
            turns = [fixture.advance("Orders", step) for step in (1, 2, 3)]
            scope, inputs, raw = case.execute([task], turns, mode)
            self.assertEqual(fixture.ids(raw), {"Orders-1", "Orders-2", "Orders-3"})
            self.assertEqual(task, before)
            self.assertEqual(scope.request_history.stats["removed_kind_counts"], {"redundant_step_control": 2})
            for step, messages in enumerate(inputs, 1):
                self.assertTrue(paired_messages(messages))
                self.assertEqual(fixture.ids(messages), {f"Orders-{step - 1}"} if step > 1 else set())
                self.assertEqual(_context(messages)["evidence"]["Orders"], ["已核对"] * (step - 1))
                prompt = next(m.content for m in messages if m.id == INITIAL_TASKS_ID)
                instructions, packet = prompt.split("前端任务包\n")
                self.assertEqual("简述已核实的依赖接口" in instructions, step == 1)
                self.assertEqual("连续实施" in instructions, step in {2, 3})
                self.assertEqual("依据正式契约与最终源码独立判断" in instructions, step == 4)
                self.assertEqual("直接排他创建" in instructions, step in {2, 3})
                self.assertEqual("组件" in instructions and "设计稿缺失" in instructions, step < 3)
                expected = _standard_rules(PAGE)
                if step == 4:
                    del expected["example_refs"]
                self.assertEqual(json.loads(packet)[0]["implementation_contract"]["frontend_standards"], expected)
            self.assertEqual(scope.request_history.project(raw), raw)

    def test_only_verified_plain_control_removed(self):
        """真实绑定告警、延期、额外协议、缺证据和异常模式都必须保留。"""
        case = history.FrontendRequestHistoryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        scope = case.scope
        scope.step = 2
        scope.evidence[PAGE] = ["完成"]
        state = {"step": "step_2", "readable_files": [], "writable_files": []}

        def exchange(identity, extra=None, **kwargs):
            """构造真实指纹，避免误把未知回执回退当作字段校验。"""
            return case.exchange("advance_frontend_step", identity, step=1, task_id=PAGE,
                                 completion_evidence="完成", body=json.dumps(state | (extra or {})), **kwargs)

        def project(messages):
            """使用带权威证据的模型视图。"""
            return scope.request_history.project(messages, with_platform_state=True)

        plain = exchange("plain")
        # 当前仍在第二步，刚成功的 1→2 回执必须保留，不能仅靠状态字段替代对话轨迹。
        self.assertEqual(project(plain), plain)
        scope.step = 3
        # 进入第三步后，1→2 才是可以去重的旧控制；2→3 的最新回执由独立用例核对。
        self.assertEqual(project(plain), [])
        for messages in (exchange("warn", {"ast_warnings": ["注意"]}), exchange("defer", defer_to_repair=True),
                         exchange("extra", {"unknown": True}), exchange("wrong", {"step": "step_3"})):
            self.assertEqual(project(messages), messages)
        for field in ({"content": "独立结论"}, {"response_metadata": {"signature": "opaque"}},
                      {"additional_kwargs": {"tool_calls": [{"extra": "unknown"}]}}):
            messages = [plain[0].model_copy(update=field), plain[1]]
            self.assertEqual(project(messages), messages)
        with patch.dict(scope.evidence, {PAGE: ["其他证据"]}):
            self.assertEqual(project(plain), plain)
        with patch.dict(scope.retry.failures, {("task", "unknown"): {}}):
            self.assertEqual(project(plain), plain)
        for key in ("approved_revision", "repair_instructions"):
            with patch.dict(scope.current["implementation_contract"], {key: "修改"}):
                self.assertEqual(project(plain), plain)

    def test_multiple_reference_blocks_and_cache_invalidation(self):
        """复验 CRLF、多个独立区块、未知规则及同页内容变更。"""
        case = history.FrontendRequestHistoryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        scope = case.scope
        block = "<!-- frontend-context:reference steps={} -->\r\n- [{}](references/a.md)\r\n<!-- /frontend-context:reference -->\r\n"
        first, second = block.format("1,3", "API"), block.format("2,4", "UI")
        body = first + "必须保留\r\n" + second
        self.assertEqual(project_core_reference_index(body, scope), (first + "必须保留\r\n\r\n", False))
        scope.step = 2
        self.assertEqual(project_core_reference_index(body, scope), ("\r\n必须保留\r\n" + second, False))
        for invalid in (body + first.splitlines()[0], body.replace("2,4", "4,2"),
                        body.replace("- [UI]", "正文"), body.replace("- [UI]", first)):
            self.assertEqual(project_core_reference_index(invalid, scope), (invalid, True))
        standard = _standard_rules(PAGE)
        scope.current["implementation_contract"]["frontend_standards"] = standard
        scope.step = 4
        self.assertNotIn("example_refs", page_generation_parts(scope, 4)[1])
        with patch.dict(scope.retry.failures, {("task", "unknown"): {}}):
            self.assertIn("example_refs", page_generation_parts(scope, ordinary_page_step(scope))[1])
        standard["example_refs"].append("new-example")
        self.assertIn("new-example", page_generation_parts(scope, 4)[1])

    def test_conservative_material_view_does_not_reset_execution_step(self):
        """失败、修订和 Repair 保留完整任务参考，但不得把真实执行步骤降回第一步。"""
        case = history.FrontendRequestHistoryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        scope = case.scope
        scope.current["implementation_contract"]["frontend_standards"] = _standard_rules(PAGE)
        for mode in ("failure", "approved_revision", "repair_instructions"):
            for step in (2, 3, 4):
                with self.subTest(mode=mode, step=step):
                    scope.step = step
                    target = scope.retry.failures if mode == "failure" else scope.current["implementation_contract"]
                    key = (PAGE, "unknown") if mode == "failure" else mode
                    with patch.dict(target, {key: "保留完整对照"}):
                        self.assertEqual(ordinary_page_step(scope), 0)
                        instructions, task_text = page_generation_parts(scope, 0)
                    self.assertIn("example_refs", task_text)
                    self.assertNotIn("Step 1 只读", instructions)
                    if step == 3:
                        self.assertIn("本步实际完成 step_contracts 的 API 接入", instructions)
                    if step == 4:
                        self.assertIn("本步不使用 grep 或 code_graph_context", instructions)

    def test_cache_scope_and_fallback(self):
        """重复预算复用规范视图；同一步进入失败模式立即恢复全文，退出释放缓存。"""
        from app.agents.frontend.core_documents import CORE_DOCUMENTS, FrontendCoreDocuments
        from app.agents.frontend.execution_scope import FrontendTaskExecutionScope

        case = history.FrontendRequestHistoryTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        scope = FrontendTaskExecutionScope(str(case.fixture.root), [fixture.page("Orders")])
        documents = FrontendCoreDocuments(scope, None)
        raw = "<!-- frontend-context:reference steps=1 -->\n- [API](references/api.md)\n<!-- /frontend-context:reference -->"
        documents.pending = {path: (None, (1, 1), "", True, raw) for path in CORE_DOCUMENTS}
        with scope.task_context(), patch("app.agents.frontend.core_documents.project_core_reference_index",
                                         wraps=project_core_reference_index) as projection:
            scope.activate_next_page()
            scope.step = 4
            page_generation_parts(scope, 4)
            self.assertNotIn("API", documents.bodies()[CORE_DOCUMENTS[0]])
            documents.bodies()
            self.assertEqual(projection.call_count, len(CORE_DOCUMENTS))
            with patch.dict(scope.retry.failures, {("task", "unknown"): {}}):
                self.assertEqual(documents.bodies()[CORE_DOCUMENTS[0]], raw)
        self.assertFalse(scope.core_document_views)
        self.assertIsNone(scope.page_prompt_cache)

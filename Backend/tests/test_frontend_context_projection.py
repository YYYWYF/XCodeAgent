"""前端请求投影的正确性回归，不执行性能实验或模型请求。"""

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agents.frontend.context_guard import CONTEXT_ID, STATIC_ID
from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.model_context import INITIAL_TASKS_ID
from app.agents.frontend.model_step_context import project_core_reference_index
from app.agents.frontend.generator import _scoped_generation_prompt
from app.agents.frontend.task_packet import PAGE
from app.observability.frontend_context_observation import bind_frontend_context, claim_frontend_context
from app.observability.telemetry_models import TelemetryFrontendContext
from tests import test_frontend_build_harness as harness
from tests.test_frontend_build_execution import _packet, _create_file, _PAGE
from tests.test_frontend_core_docs import _advance, _complete, _context


class FrontendContextProjectionTests(unittest.TestCase):
    """真实图覆盖切页和步骤边界，独立断言覆盖脱敏、绑定和保守回退。"""

    def setUp(self):
        """复用受控文件后端和无外部追踪的真实工厂。"""
        self.fixture = harness.FrontendBuildHarnessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_current_page_replaces_batch_and_preserves_original_and_retry(self):
        """每轮只交付活动页，原始批次及建议身份不变，四步顺序不变。"""
        next_page = "/frontend/src/pages/Second/index.tsx"
        packets = [{**_packet(PAGE), "id": "A"}, {
            **_packet(PAGE), "id": "B", "target_files": [next_page],
            "change_scope": [{"path": next_page, "operation": "add"}],
            "implementation_contract": {"page_entry": next_page, "api_dependencies": [], "unique": "second-page-only"},
        }]
        original = deepcopy(packets)
        for path in (_PAGE, next_page):
            _create_file(self.fixture.root, path, "export default () => <div />;")
        for mode in ("sync", "async"):
            scope = FrontendTaskExecutionScope(str(self.fixture.root), packets)
            scope.model_retry_advice = {"A": "\nA-specific-retry", "B": "\nB-specific-retry"}
            responses = [*[_advance("A", step) for step in (1, 2, 3)],
                         harness.turn(_complete("A", "completed")), AIMessage(content="done")]
            agent, model = self.fixture.agent(scope, responses)
            prompt = _scoped_generation_prompt(packets)
            result = self.fixture.invoke(agent, mode, [HumanMessage(id=INITIAL_TASKS_ID, content=prompt)])
            for index, messages in enumerate(model.inputs):
                current, = [m for m in messages if m.id == INITIAL_TASKS_ID]
                self.assertIsInstance(current, HumanMessage)
                self.assertEqual("second-page-only" in current.content, index == 4)
                self.assertEqual("A-specific-retry" in current.content, index < 4)
                self.assertEqual("B-specific-retry" in current.content, index == 4)
                self.assertEqual(_context(messages)["pending_task_ids"], ["B" if index == 4 else "A"])
            initial = next(m for m in result["messages"] if m.id == INITIAL_TASKS_ID)
            self.assertEqual(initial.content, prompt)
            self.assertEqual(packets, original)

    def test_plain_core_text_and_step_four_keeps_all_rules_and_design(self):
        """无工具行号；第四步仅省略纯链接目录，业务规则与冻结设计仍可见。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        _create_file(self.fixture.root, _PAGE, "export default () => <div />;")
        agent, model = self.fixture.agent(scope, [*[_advance(PAGE, n) for n in (1, 2, 3)], AIMessage(content="done")])
        self.fixture.invoke(agent)
        first, last = [_context(messages)["core_documents"] for messages in (model.inputs[0], model.inputs[-1])]
        for path, body in first.items():
            self.assertNotRegex(body, r"(?m)^ *\d+(?:\.\d+)?\t")
            if path.endswith("frontend-engineering-standards/SKILL.md"):
                self.assertIn("- [业务 API 与 useRequest]", body)
                self.assertNotIn("- [业务 API 与 useRequest]", last[path])
                for rule in ("FE-TYPES", "FE-DATA-PRECISION", "FE-NO-DIRECT-HTTP", "FE-RENDER-SECURITY"):
                    self.assertIn(rule, last[path])
                self.assertIn("已确认的前端详细设计", last[path])
                self.assertIn("页面任务 Step 4 自检", last[path])
            else:
                self.assertEqual(body, last[path])

    def test_completed_page_prunes_only_private_source_groups(self):
        """正式成功切页后裁剪独占源码交换，保留业务说明、共享读取与正式结果。"""
        next_page = "/frontend/src/pages/Second/index.tsx"
        for mode in ("sync", "async"):
            packets = [{**_packet(PAGE), "id": "A"}, {
                **_packet(PAGE), "id": "B", "target_files": [next_page],
                "change_scope": [{"path": next_page, "operation": "add"}],
                "implementation_contract": {"page_entry": next_page, "api_dependencies": []},
            }]
            _create_file(self.fixture.root, _PAGE, "export default () => <div />;")
            _create_file(self.fixture.root, next_page, "export default () => <div />;")
            scope = FrontendTaskExecutionScope(str(self.fixture.root), packets)
            responses = [harness.turn(harness.call("read_file", "read-a", file_path=_PAGE)),
                         _advance("A", 1).model_copy(update={"content": "独立业务决定必须保留"}),
                         *[_advance("A", step) for step in (2, 3)],
                         harness.turn(_complete("A", "completed")), AIMessage(content="done")]
            agent, model = self.fixture.agent(scope, responses)
            result = self.fixture.invoke(agent, mode)
            final = model.inputs[-1]
            self.assertFalse(any(isinstance(m, ToolMessage) and m.tool_call_id == "read-a" for m in final))
            self.assertFalse(any(isinstance(m, ToolMessage) and m.tool_call_id == "A-done" for m in final))
            self.assertEqual(_context(final)["completed_tasks"]["A"], "completed")
            self.assertIn("独立业务决定必须保留", str(final))
            self.assertTrue(any(isinstance(m, ToolMessage) and m.tool_call_id == "read-a" for m in result["messages"]))

    def test_completed_page_shared_dependency_and_failed_completion_stay(self):
        """后续显式依赖与失败正式结果都不能建立无依赖成功裁剪边界。"""
        from tests.test_frontend_request_history import FrontendRequestHistoryTests

        fixture = FrontendRequestHistoryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        scope = fixture.scope
        history = fixture.exchange("read_file", "old", file_path=_PAGE, body="1\t正文")
        scope.step = 0
        scope.index = 1
        scope.completed_reports[PAGE] = {"task_id": PAGE, "status": "completed", "summary": "完成"}
        scope.outcomes[PAGE] = "completed"
        complete = fixture.exchange("complete_frontend_task", "complete", step=4, **scope.completed_reports[PAGE])
        scope.packets.append({**_packet(PAGE), "id": "B"})
        scope.activate_next_page()
        self.assertEqual(scope.request_history.project([*history, *complete]), [*history, *complete])
        scope.outcomes[PAGE] = "failed"
        scope.packets[1] = {**scope.packets[1], "target_files": [], "implementation_contract": {}}
        self.assertEqual(scope.request_history.project([*history, *complete]), [*history, *complete])
        scope.outcomes[PAGE] = "completed"
        scope.packets[1]["change_scope"] = []
        scope.packets[1]["implementation_contract"] = {"design_read_paths": [_PAGE.lstrip("/")]}
        self.assertEqual(scope.request_history.project([*history, *complete]), [*history, *complete])
        scope.packets[1]["implementation_contract"] = {"unknown_consumer": True}
        self.assertEqual(scope.request_history.project([*history, *complete]), [*history, *complete])

    def test_reference_projection_rejects_unknown_markers_rules_and_repair(self):
        """未知模板、误包强制规则、修订、Repair 和轻量任务全部完整保留。"""
        start = "<!-- frontend-context:reference steps=1,2,3 -->"
        end = "<!-- /frontend-context:reference -->"
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.activate_next_page()
        scope.step = 4
        for body in ("# 未标记规范", start + "\n必须保留规则 FE-TYPES\n" + end,
                     start + "\n- [API](references/api.md)\n", end + start):
            self.assertEqual(project_core_reference_index(body, scope), (body, True))
        body = "全程规范\n" + start + "\n- [API](references/api.md)\n" + end + "\n完整验收"
        projected, fallback = project_core_reference_index(body, scope)
        self.assertFalse(fallback)
        self.assertEqual(projected, "全程规范\n\n完整验收")
        for field in ("approved_revision", "repair_instructions"):
            scope.current["implementation_contract"][field] = {"required": True}
            self.assertEqual(project_core_reference_index(body, scope), (body, True))
            del scope.current["implementation_contract"][field]
        scope.task_level = True
        self.assertEqual(project_core_reference_index(body, scope), (body, False))

    def request(self, text):
        """构造具有真实平台块身份的模型请求，工具 Schema 使用标准字典。"""
        return SimpleNamespace(system_message=SystemMessage(content=[
            {"type": "text", "id": STATIC_ID, "text": '完整核心规范\n{"core_documents":{"/frontend/AGENTS.md":"原文规则"}}'},
            {"type": "text", "id": CONTEXT_ID, "text": "平台状态"},
        ]), messages=[HumanMessage(id=INITIAL_TASKS_ID, content=text)], tools=[])

    def test_observation_off_matching_once_and_safe_schema(self):
        """关闭时不计数；开启只匹配真实主调用，Schema 不接收正文或任意字段。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.activate_next_page()
        request = self.request("sensitive-source-value")

        def counter(messages):
            """使用确定性本地计数替身验证绑定，不评估性能。"""
            return len(messages[0].content)

        with patch("app.observability.frontend_context_observation.telemetry.enabled", return_value=False), patch(
            "app.observability.frontend_context_observation.snapshot", side_effect=AssertionError("关闭时不能统计")
        ), bind_frontend_context(request, scope, counter):
            self.assertIsNone(claim_frontend_context([[request.system_message, *request.messages]]))
        with patch("app.observability.frontend_context_observation.telemetry.enabled", return_value=True):
            with bind_frontend_context(request, scope, counter, before_request=request):
                self.assertIsNone(claim_frontend_context([[HumanMessage(content="summary")]]))
                context, task, step = claim_frontend_context([[request.system_message, *request.messages]])
                TelemetryFrontendContext.model_validate(context)
                self.assertEqual((task, step), (PAGE, "step_1"))
                self.assertNotIn("sensitive-source-value", json.dumps(context))
                self.assertEqual(context["projection"]["before_estimated_tokens"], context["projection"]["after_estimated_tokens"])
                self.assertIsNone(claim_frontend_context([[request.system_message, *request.messages]]))
            self.assertIsNone(claim_frontend_context([[request.system_message, *request.messages]]))

    def test_async_observation_isolation_and_cancel_cleanup(self):
        """并发协程各自领取；取消和异常不会泄漏绑定给后续模型。"""
        async def run():
            """在两个协程之间交错，验证 ContextVar 隔离与 finally 清理。"""
            async def observe(identity):
                """真实异步调度交错，不以时间邻近推断调用归属。"""
                scope = FrontendTaskExecutionScope(str(self.fixture.root), [{**_packet(PAGE), "id": identity}])
                scope.activate_next_page()
                request = self.request(identity)
                with bind_frontend_context(request, scope, lambda messages: 1):
                    await asyncio.sleep(0)
                    result = claim_frontend_context([[request.system_message, *request.messages]])
                    self.assertEqual(result[1], identity)
                    if identity == "cancel":
                        raise asyncio.CancelledError()
                return identity

            results = await asyncio.gather(observe("A"), observe("B"), observe("cancel"), return_exceptions=True)
            self.assertEqual(results[:2], ["A", "B"])
            self.assertIsInstance(results[2], asyncio.CancelledError)
            self.assertIsNone(claim_frontend_context([[HumanMessage(content="other")]]))

        with patch("app.observability.frontend_context_observation.telemetry.enabled", return_value=True):
            asyncio.run(run())

    def test_real_callback_attaches_only_to_main_terminal_span(self):
        """真实图摘要与主调用各有唯一终态，仅主调用绑定最终请求快照。"""
        from app.agents.frontend.context_guard import FrontendContextGuard
        from app.observability.build_instrumentation import BuildTrace, Span
        from app.observability.model_usage_callback import BuildModelUsageCallback

        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        agent, _ = self.fixture.agent(scope, [AIMessage(content="保留必要历史事实"), AIMessage(content="done")])
        trace = BuildTrace(identity={}, extra={})
        callback = BuildModelUsageCallback("test", "fake")
        with patch("app.observability.frontend_context_observation.telemetry.enabled", return_value=True), patch(
            "app.observability.model_usage_callback.start_model", side_effect=lambda: Span(trace, "model_inference", "model")
        ), patch("app.observability.model_usage_callback.finish") as finish, patch.object(
            FrontendContextGuard, "_should_summarize", return_value=True
        ), patch.object(FrontendContextGuard, "_determine_cutoff_index", return_value=6):
            agent.invoke({"messages": [HumanMessage(content=f"必要事实{i}") for i in range(8)]}, {"callbacks": [callback]})
        self.assertEqual(finish.call_count, 2)
        attached = [call for call in finish.call_args_list if call.kwargs["model"].get("frontend_context")]
        self.assertEqual(len(attached), 1)
        TelemetryFrontendContext.model_validate(attached[0].kwargs["model"]["frontend_context"])
        self.assertEqual(attached[0].args[0].extra["frontend_active_task_id"], PAGE)
        self.assertFalse(callback.inflight)

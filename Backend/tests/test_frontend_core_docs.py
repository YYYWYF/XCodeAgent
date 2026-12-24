"""通过真实 Agent 图验证规范交付、权限隔离及正式终止。"""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from deepagents.backends import StateBackend
from deepagents.backends.protocol import ReadResult
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langsmith import tracing_context

from app.agents.frontend.agent import create_frontend_agent
from app.agents.frontend.context_guard import CONTEXT_ID
from app.agents.frontend.core_documents import _core_document_read_error
from app.agents.frontend.execution_scope import (
    FRONTEND_ENGINEERING_DOC as SKILL, FRONTEND_TEMPLATE_AGENTS_DOC as AGENTS,
    FrontendTaskExecutionScope,
)
from app.agents.frontend.file_backend import FrontendScopedFilesystemBackend
from app.agents.frontend.retry_guard import FrontendTaskRetryExhausted
from app.agents.frontend.task_packet import API, PAGE, SHARED
from app.agents.tool_activity_stream import invoke_agent_with_tool_activity
from tests.test_frontend_build_harness import CapturingModel, call, turn
from tests.test_frontend_build_execution import _create_file, _packet, _PAGE


def _advance(task, step):
    """用模型的步骤工具提交证据，测试夹具允许把结构问题交给 Repair。"""
    return turn(call("advance_frontend_step", f"{task}-{step}", task_id=task,
                     completion_evidence="已核对", defer_to_repair=True))


def _complete(task, status, identity=None, **fields):
    """构造当前任务的一次正式完成尝试。"""
    return call("complete_frontend_task", identity or f"{task}-done",
                task_id=task, status=status, summary=f"{task} 结果说明", **fields)


def _context(messages):
    """合并实际请求的静态与动态平台块，供原有行为断言使用。"""
    from app.agents.frontend.context_guard import STATIC_ID

    blocks = [item for item in messages[0].content if item.get("id") in {CONTEXT_ID, STATIC_ID}]
    return {key: value for block in blocks
            for key, value in json.loads(block["text"].split("\n", 1)[1]).items()}


class ReceiptCallback(BaseCallbackHandler):
    """在下一次模型节点前观察正式工具回调的真实执行状态。"""

    def __init__(self, scope, document, change):
        """绑定要观察的页面批次及可选的下一页规范变更。"""
        self.scope = scope
        self.document = document
        self.change = change
        self.receipts = []

    def on_tool_end(self, output, **kwargs):
        """正式回执返回时记录授权状态，可模拟外部更新模板规范。"""
        if isinstance(output, ToolMessage) and output.name == "complete_frontend_task" and output.status == "success":
            self.receipts.append((output.tool_call_id, self.scope.current))
            if self.change and output.tool_call_id == "A-done":
                self.document.write_bytes("# 新版本\r\n第二页独有规范\r\n".encode("utf-8"))


class FrontendCoreDocsTests(unittest.TestCase):
    """同步、异步及流式路径使用生产后端与真实 LangGraph。"""

    def setUp(self):
        """建立真实模板文档并关闭外部追踪。"""
        self.enterContext(tracing_context(enabled=False))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.document = _create_file(self.root, AGENTS, "# 当前模板\n模板能力与归属说明\n")

    def _agent(self, scope, responses):
        """保留真实图、中间件与磁盘读取，只替换模型。"""
        model = CapturingModel(responses=responses, cache=False)
        agent = create_frontend_agent(
            model, str(self.root), user_skills_backend=StateBackend(),
            agent_memory_backend=StateBackend(), build_scope=scope,
        )
        return agent, model

    def test_task_level_preload_and_duplicates(self):
        """API 和 SHARED 首轮即见完整规范，重复工具读被拒，示例仍可按需读取。"""
        for kind in (API, SHARED):
            with self.subTest(kind=kind):
                trace = Mock()
                contract = {"api_dependencies": []} if kind == SHARED else {}
                packet = {**_packet(kind), "implementation_contract": contract}
                scope = FrontendTaskExecutionScope(str(self.root), [packet], trace)
                self.document.write_text("# 当前模板\n" + "模板能力\n" * 100 + "模板能力与归属说明\n", encoding="utf-8")
                example = SKILL.removesuffix("SKILL.md") + "references/api-request-patterns.md"
                turns = [
                    turn(call("read_file", "duplicate", file_path=AGENTS),
                         call("read_file", "example", file_path=example)),
                    AIMessage(content='{"task_results":[]}'),
                ]
                agent, model = self._agent(scope, turns)
                with scope.task_context():
                    result = agent.invoke({"messages": [HumanMessage(content="执行")]})
                    self.assertEqual(scope.core_docs_read, {(kind, SKILL), (kind, AGENTS)})
                    state = _context(model.inputs[0])
                    self.assertTrue(state["task_started"])
                    self.assertIsNone(state["step"])
                    self.assertTrue(state["writable"])
                    self.assertEqual(set(state["core_documents"]), {SKILL, AGENTS})
                    self.assertIn("模板能力与归属说明", state["core_documents"][AGENTS])
                    self.assertIn("FE-API-BOUNDARY", state["core_documents"][SKILL])
                self.assertFalse(scope.core_docs_read)
                tools = {message.tool_call_id: message for message in result["messages"] if isinstance(message, ToolMessage)}
                self.assertEqual(tools["duplicate"].status, "error")
                self.assertEqual(tools["example"].status, "success")
                self.assertEqual(sum(event.kwargs.get("source") == "platform" for event in trace.call_args_list), 2)

    def test_version_change_during_page_uses_current_document_once(self):
        """页面推进后只重新读取变化的规范，其余请求继续复用相同版本。"""
        trace = Mock()
        scope = FrontendTaskExecutionScope(str(self.root), [_packet(PAGE)], trace)
        agent, model = self._agent(scope, [
            _advance(PAGE, 1), _advance(PAGE, 2), AIMessage(content="结束测试"),
        ])
        document = self.document

        class UpdateDocument(BaseCallbackHandler):
            """在第一步工具返回后模拟模板文档发生外部更新。"""

            def on_tool_end(self, output, **kwargs):
                """用 CRLF 模拟更新后的文档内容。"""
                if isinstance(output, ToolMessage) and output.tool_call_id == f"{PAGE}-1":
                    document.write_bytes("# 模板规范已经更新\r\n".encode("utf-8"))

        with scope.task_context():
            agent.invoke({"messages": [HumanMessage(content="执行")]}, {"callbacks": [UpdateDocument()]})
            self.assertEqual(scope.core_docs_read, {(PAGE, SKILL), (PAGE, AGENTS)})
        documents = [_context(messages)["core_documents"][AGENTS] for messages in model.inputs]
        self.assertIn("当前模板", documents[0])
        self.assertIn("模板规范已经更新", documents[1])
        self.assertEqual(documents[1:3], [documents[1], documents[1]])
        reads = [event.kwargs["virtual_path"] for event in trace.call_args_list
                 if event.args[0] == "frontend_tool_permission" and event.kwargs.get("source") == "platform"]
        self.assertCountEqual(reads, [SKILL, AGENTS, AGENTS])

    def test_two_pages_end_after_tool_callbacks_and_reuse_only_current_version(self):
        """两页共用一次图运行，中间页继续，末页在工具回调及消息提交后结束。"""
        for mode, change in (("sync", False), ("async", True), ("stream", True)):
            with self.subTest(mode=mode):
                self.document.write_text("# 当前模板\n模板能力与归属说明\n", encoding="utf-8")
                page_b = "/frontend/src/pages/Next/index.tsx"
                packets = [{**_packet(PAGE), "id": "A"}, {
                    **_packet(PAGE), "id": "B", "target_files": [page_b],
                    "change_scope": [{"path": page_b, "operation": "add"}],
                    "implementation_contract": {"page_entry": page_b, "api_dependencies": []},
                }]
                for path in (_PAGE, page_b):
                    _create_file(self.root, path, "export default () => <div />;")
                trace = Mock()
                scope = FrontendTaskExecutionScope(str(self.root), packets, trace)
                activity = Mock()
                callback = ReceiptCallback(scope, self.document, change)
                responses = [_advance("A", step) for step in (1, 2, 3)]
                responses += [
                    turn(_complete("A", "completed", "batched"),
                         call("read_file", "next", file_path=page_b)),
                    turn(_complete("A", "completed")),
                    *[_advance("B", step) for step in (1, 2, 3)],
                    turn(_complete("B", "already_satisfied")),
                ]
                agent, model = self._agent(scope, responses)
                payload = {"messages": [HumanMessage(content="执行两页")]}
                config = {"callbacks": [callback]}
                with scope.task_context():
                    if mode == "stream":
                        outcome = invoke_agent_with_tool_activity(
                            agent, payload, workspace=str(self.root), config=config,
                            on_tool_activity=activity, return_result=True,
                        )
                        self.assertFalse(outcome.final_message_has_text)
                        self.assertEqual(outcome.tool_calls_count, 10)
                    else:
                        result = asyncio.run(agent.ainvoke(payload, config)) if mode == "async" else agent.invoke(payload, config)
                        tools = {item.tool_call_id: item for item in result["messages"] if isinstance(item, ToolMessage)}
                        self.assertEqual(tools["batched"].status, "error")
                        self.assertEqual(tools["next"].status, "error")
                        self.assertEqual(result["messages"][-1].tool_call_id, "B-done")
                    self.assertIsNone(scope.current)
                    self.assertFalse(scope.writable())
                    self.assertEqual(scope.index, len(packets))
                    self.assertEqual([receipt["status"] for receipt in scope.completed_reports.values()],
                                     ["completed", "already_satisfied"])
                self.assertEqual(len(model.inputs), len(responses))
                self.assertEqual(callback.receipts, [("A-done", None), ("B-done", None)])
                first, second = _context(model.inputs[0]), _context(model.inputs[5])
                self.assertEqual((first["task_id"], first["step"], first["writable"]), ("A", 1, {}))
                self.assertEqual((second["task_id"], second["step"], second["writable"]), ("B", 1, {}))
                self.assertIn("第二页独有规范" if change else "模板能力与归属说明", second["core_documents"][AGENTS])
                events = [item.kwargs for item in trace.call_args_list]
                starts = [event for event in events if event.get("to_step") == 1]
                self.assertEqual([(item["task_id"], item["source"]) for item in starts],
                                 [("A", "platform"), ("B", "platform")])
                reads = [event for event in events if event.get("source") == "platform" and event.get("virtual_path")]
                self.assertEqual([(event["task_id"], event["step_id"]) for event in reads],
                                 [("A", "step_1")] * 2 + [("B", "step_1")] * 2)
                self.assertEqual([event["reused_context"] for event in reads], [False, False, True, not change])

    def test_invalid_and_rejected_completions_continue_in_step_four(self):
        """非法状态、缺变更请求和最终验收失败均留在 Step 4，正式失败后正常终止。"""
        scope = FrontendTaskExecutionScope(str(self.root), [_packet(PAGE)])
        responses = [*[_advance(PAGE, step) for step in (1, 2, 3)],
                     turn(_complete(PAGE, "done", "invalid")),
                     turn(_complete(PAGE, "failed", "missing", failure_category="plan_mismatch", failure_reason="冲突")),
                     turn(_complete(PAGE, "completed", "rejected")),
                     turn(_complete(PAGE, "failed", failure_category="plan_mismatch",
                                    failure_reason="当前页面缺少已确认的状态契约",
                                    change_request={"reason": "补充订单取消态及其按钮可用条件"}))]
        agent, model = self._agent(scope, responses)
        with scope.task_context():
            result = agent.invoke({"messages": [HumanMessage(content="执行")]})
        tools = {item.tool_call_id: item for item in result["messages"] if isinstance(item, ToolMessage)}
        for identity in ("invalid", "missing", "rejected"):
            self.assertEqual(tools[identity].status, "error")
        self.assertIn("acceptance_failures", tools["rejected"].content)
        self.assertTrue(all(_context(messages)["step"] == 4 for messages in model.inputs[3:]))
        self.assertEqual(len(model.inputs), 7)
        receipt = scope.completed_reports[PAGE]
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["failure_category"], "plan_mismatch")
        self.assertEqual(receipt["change_request"]["reason"], "补充订单取消态及其按钮可用条件")

    def test_failed_preparation_never_calls_model_or_registers_partial_delivery(self):
        """缺失、满页、输出超限、不安全路径与底层读错误均阻断请求。"""
        for scenario in ("missing", "full_page", "large", "link", "io_error"):
            with self.subTest(scenario=scenario):
                self.document.unlink(missing_ok=True)
                if scenario == "full_page":
                    self.document.write_text("模板\n" * 2000, encoding="utf-8")
                elif scenario == "large":
                    self.document.write_text("模板" * 41000, encoding="utf-8")
                elif scenario == "link":
                    alias = _create_file(self.root, "/frontend/alias", "# 非法目标")
                    self.document.hardlink_to(alias)
                elif scenario == "io_error":
                    self.document.write_text("# 规范", encoding="utf-8")
                scope = FrontendTaskExecutionScope(str(self.root), [_packet(PAGE)])
                agent, model = self._agent(scope, [AIMessage(content="模型不应运行")])
                original = FrontendScopedFilesystemBackend.read

                def read(backend, path, **kwargs):
                    """模拟普通文件在已通过路径核验后返回读取错误。"""
                    if scenario == "io_error" and path == AGENTS:
                        return ReadResult(error="permission denied")
                    return original(backend, path, **kwargs)

                with scope.task_context(), patch.object(FrontendScopedFilesystemBackend, "read", read):
                    with self.assertRaises(FrontendTaskRetryExhausted):
                        agent.invoke({"messages": [HumanMessage(content="执行")]})
                    self.assertFalse(scope.core_docs_read)
                self.assertEqual(scope.retry.termination["code"], "core_document_read_failed")
                self.assertEqual(model.inputs, [])
                self.assertIsNone(scope.current)

    def test_output_format_checks_source_lines_and_truncation(self):
        """长行续号属于同一源代码行，截断标记与分页均不可交付。"""
        self.assertFalse(_core_document_read_error("1\t正文\n1.1\t续行", {"limit": 2}))
        for body, args in [
            ("2\t正文", {"offset": 1}),
            ("1\t正文\n2\t末尾", {"limit": 2}),
            ("1\t正文\n\n[Output was truncated due to size limits.]", {}),
        ]:
            self.assertTrue(_core_document_read_error(body, args))

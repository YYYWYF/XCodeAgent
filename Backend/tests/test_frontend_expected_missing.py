"""通过真实工具与离线模型请求核对新增文件、连续版本和跨页隔离。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deepagents.backends.protocol import ReadResult, WriteResult
from langchain_core.messages import AIMessage, ToolMessage

from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.file_backend import FrontendScopedFilesystemBackend
from app.agents.frontend.history_projection import paired_messages
from app.agents.frontend.task_packet import PAGE
from app.observability.frontend_context_models import TelemetryFrontendContext
from app.observability.frontend_context_observation import snapshot
from tests import test_frontend_build_harness as harness
from tests.test_frontend_build_execution import _packet, _PAGE
from tests.test_frontend_core_docs import _context


def page(identity):
    """创建互不引用的页面，避免共享测试文件误触发跨页保护。"""
    task = _packet(PAGE)
    path = _PAGE.replace("Orders", identity)
    task.update(id=identity, target_files=[path], change_scope=[{"path": path, "operation": "add"}])
    task["implementation_contract"]["page_entry"] = path
    return task


def tool(name, identity, **args):
    """每轮独立发送一次工具调用。"""
    return harness.turn(harness.call(name, identity, **args))


def advance(task, index):
    """生成带真实任务标识的步骤提交。"""
    return tool("advance_frontend_step", f"{task}-{index}", task_id=task, completion_evidence="已核对")


def ids(messages):
    """提取实际发给模型的回执标识。"""
    return {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}


class FrontendExpectedMissingTests(unittest.TestCase):
    """使用不同的临时工作区验证同步和异步工具边界。"""

    def execute(self, packets, turns, mode="sync"):
        """保留实际授权、文件操作及投影，只隔离页面业务验收。"""
        fixture = harness.FrontendBuildHarnessTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        scope = FrontendTaskExecutionScope(str(fixture.root), packets)
        agent, model = fixture.agent(scope, [*turns, AIMessage(content="done")])
        with patch.object(scope.checks, "run", return_value=[]), patch.object(
            scope.checks, "final", return_value=[]
        ), patch.object(scope.checks, "design_findings", return_value=[]):
            result = fixture.invoke(agent, mode)
        return scope, model.inputs, result["messages"]

    def test_missing_then_create(self):
        """第一步重复探测不消耗重试，第二步创建后关闭预期缺失。"""
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                scope, inputs, raw = self.execute([page("Orders")], [
                    tool("read_file", "missing", file_path=_PAGE),
                    tool("read_file", "again", file_path=_PAGE),
                    advance("Orders", 1),
                    tool("write_file", "created", file_path=_PAGE, content="new"),
                ], mode)
                self.assertFalse(scope.retry.failures)
                self.assertFalse(scope.retry.expected_missing)
                self.assertEqual(scope.retry.expected_missing_count, 2)
                self.assertEqual(scope.retry.expected_missing_resolved_count, 1)
                self.assertIn("尚未创建", inputs[1][-1].content)
                self.assertIn("missing", ids(raw))

    def test_unverified_or_failed_creation_does_not_resolve(self):
        """创建失败或内容指纹未获验证时，不能关闭预期缺失。"""
        for failure in (patch.object(FrontendScopedFilesystemBackend, "write", return_value=WriteResult(error="I/O")),
                        patch("app.agents.frontend.request_history.FrontendRequestHistory._written_version",
                              return_value=None)):
            with failure:
                scope, _, _ = self.execute([page("Orders")], [
                    tool("read_file", "missing", file_path=_PAGE), advance("Orders", 1),
                    tool("write_file", "create", file_path=_PAGE, content="new")])
                self.assertEqual(scope.retry.expected_missing, {("Orders", _PAGE)})
                self.assertEqual(scope.retry.expected_missing_resolved_count, 0)

    def test_untrusted_error_and_real_failures_survive_creation(self):
        """相同的错误文案没有后端证据仍须计数，创建也不能清除真实读取失败。"""
        read = FrontendScopedFilesystemBackend.read

        def fail_target(backend, path, **kwargs):
            """仅模拟目标读取失败，不干扰核心文档。"""
            return ReadResult(error=error) if path == _PAGE else read(backend, path, **kwargs)

        for error in (f"File '{_PAGE}' not found", "Permission denied", "UTF-8 decode error", "I/O"):
            with patch.object(FrontendScopedFilesystemBackend, "read", fail_target):
                scope, _, _ = self.execute([page("Orders")], [
                    tool("read_file", "bad", file_path=_PAGE), advance("Orders", 1),
                    tool("write_file", "created", file_path=_PAGE, content="created")])
            self.assertIn(("Orders", "tool_result_error", "read_file", _PAGE), scope.retry.failures)
            self.assertFalse(scope.retry.expected_missing)

    def test_disappearance_after_creation_is_an_error(self):
        """文件创建后被外部移走，下一次缺失不得再按首次探测处理。"""
        read = FrontendScopedFilesystemBackend.read

        def move_then_read(backend, path, **kwargs):
            """在授权与读取之间模拟外部移走文件。"""
            if path == _PAGE:
                physical = backend.scope.physical_path(path)
                if physical.exists():
                    physical.rename(physical.with_suffix(".moved"))
            return read(backend, path, **kwargs)

        with patch.object(FrontendScopedFilesystemBackend, "read", move_then_read):
            scope, _, _ = self.execute([page("Orders")], [
                advance("Orders", 1), tool("write_file", "created", file_path=_PAGE, content="new"),
                tool("read_file", "lost", file_path=_PAGE), tool("read_file", "lost-again", file_path=_PAGE)])
        self.assertEqual(scope.retry.failures[("Orders", "tool_result_error", "read_file", _PAGE)]["retry_count"], 1)
        self.assertFalse(scope.retry.expected_missing)

    def test_live_projection_requires_trusted_chain_and_latest_exchange(self):
        """本步缺少后继回执、版本断链、存在冲突或进入修订时均保留对照。"""
        scope, inputs, raw = self.execute([page("Orders")], [
            advance("Orders", 1), tool("write_file", "v1", file_path=_PAGE, content="old"),
            tool("read_file", "r1", file_path=_PAGE),
            tool("edit_file", "v2", file_path=_PAGE, old_string="old", new_string="longer")])
        history = scope.request_history
        self.assertEqual(history.stats["removed_kind_counts"], {
            "same_step_stale_write": 1,
        })
        self.assertTrue({"r1", "v2"} <= ids(inputs[-1]))
        self.assertEqual(history.project(raw[:-3]), raw[:-3])
        with patch.dict(scope.retry.failures, {("Orders", "file_version_conflict", _PAGE): {}}):
            self.assertEqual(history.project(raw), raw)
        with patch.dict(scope.current["implementation_contract"], {"approved_revision": "revision"}):
            self.assertEqual(history.project(raw), raw)
        with patch.dict(history.successors, {}, clear=True):
            self.assertEqual(history.project(raw), raw)
        scope.physical_path(_PAGE).write_text("external update", encoding="utf-8")
        self.assertEqual(history.project(raw), raw)

    def test_live_successors_and_three_pages(self):
        """同一步只移除失效版本，切页后独占源码不回流，后页真实失败仍保留。"""
        for mode in ("sync", "async"):
            packets = [page(name) for name in ("Orders", "Next", "Last")]
            last = packets[-1]["target_files"][0]
            packets[-1]["change_scope"][0]["operation"] = "modify"
            turns = []
            for task in packets[:2]:
                name, path = task["id"], task["target_files"][0]
                turns.extend([advance(name, 1),
                              tool("write_file", name+"w", file_path=path, content="old" * 500),
                              tool("read_file", name+"r", file_path=path),
                              tool("edit_file", name+"e", file_path=path, old_string="old"*500, new_string="latest"),
                              advance(name, 2), advance(name, 3),
                              tool("complete_frontend_task", name+"done", task_id=name,
                                   status="completed", summary="页面完成")])
            turns.append(tool("read_file", "failed", file_path=last))
            scope, inputs, raw = self.execute(packets, turns, mode)
            self.assertTrue({"Ordersw", "Ordersr", "Orderse"} <= ids(raw))
            self.assertIn("Orderse", ids(inputs[4]))
            self.assertIn("Ordersr", ids(inputs[4]))
            self.assertNotIn("Ordersw", ids(inputs[4]))
            for messages in inputs[7:]:
                self.assertTrue(paired_messages(messages))
                self.assertFalse({"Ordersw", "Ordersr", "Orderse"} & ids(messages))
                self.assertEqual(_context(messages)["completed_tasks"]["Orders"], "completed")
                for message in messages:
                    if isinstance(message.id, str) and message.id.startswith("frontend-handoff:"):
                        facts = json.loads(message.content.split("\n", 1)[1])["tool_observations"]
                        self.assertFalse(any(fact.get("task_id") == "Orders" and "old" * 500 in json.dumps(fact)
                                             for fact in facts))
            self.assertFalse({"Nextw", "Nextr", "Nexte"} & ids(inputs[-1]))
            self.assertIn(("Last", "tool_result_error", "read_file", last), scope.retry.failures)
            self.assertIn("failed", ids(inputs[-1]))
            request = SimpleNamespace(system_message=inputs[-1][0], messages=inputs[-1][1:], tools=[])
            context = TelemetryFrontendContext.model_validate(snapshot(request, scope, len))
            self.assertEqual(context.projection.removed_kind_counts, {})
            self.assertEqual(_context(inputs[-1])["completed_tasks"]["Next"], "completed")
            # 反向验证后页引用前页文件或失败归属不明时，不允许沿用上一轮裁剪结论。
            with patch.dict(packets[-1]["implementation_contract"], {"design_read_paths": [_PAGE]}):
                self.assertIn("Ordersr", ids(scope.request_history.project(raw)))
            with patch.dict(scope.retry.failures, {("@call", "context_compression_failed"): {}}):
                self.assertIn("Ordersr", ids(scope.request_history.project(raw)))
            scope.physical_path(_PAGE).write_text("external update", encoding="utf-8")
            self.assertIn("Ordersr", ids(scope.request_history.project(raw)))

    def test_failed_read_stays_isolated_after_second_transition(self):
        """独占目标的真实失败随第二页完成继续保留，但不引回第一页源码。"""
        packets = [page(name) for name in ("Orders", "Next", "Last")]
        path = packets[1]["target_files"][0]
        packets[1]["change_scope"][0]["operation"] = "modify"
        scope, inputs, _ = self.execute(packets, [
            advance("Orders", 1), tool("write_file", "source", file_path=_PAGE, content="source"),
            advance("Orders", 2), advance("Orders", 3),
            tool("complete_frontend_task", "done", task_id="Orders", status="completed", summary="完成"),
            tool("read_file", "failed", file_path=path), *[advance("Next", i) for i in range(1, 4)],
            tool("complete_frontend_task", "next", task_id="Next", status="completed", summary="完成")])
        self.assertEqual(scope.current["id"], "Last")
        for messages in inputs[6:]:
            self.assertIn(path, str(messages))
            self.assertIn("not found", str(messages))
            self.assertNotIn("source", ids(messages))

    def test_creation_does_not_clear_other_page_probe(self):
        """两页同路径时，只能关闭创建者本页的预期缺失。"""
        second = page("Orders")
        second["id"] = "Next"
        scope, _, _ = self.execute([page("Orders"), second], [
            tool("read_file", "probe", file_path=_PAGE), *[advance("Orders", i) for i in range(1, 4)],
            tool("complete_frontend_task", "done", task_id="Orders", status="completed", summary="完成"),
            tool("read_file", "next-probe", file_path=_PAGE), advance("Next", 1),
            tool("write_file", "created", file_path=_PAGE, content="new")])
        self.assertEqual(scope.retry.expected_missing, {("Orders", _PAGE)})
        self.assertEqual(scope.retry.expected_missing_resolved_count, 1)

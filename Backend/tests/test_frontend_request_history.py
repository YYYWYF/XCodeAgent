"""请求投影、真实工具复用与 Provider 静态前缀的功能回归。"""

import json
import os
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai.chat_models.base import _convert_message_to_dict

from app.agents.frontend.context_guard import CONTEXT_ID, STATIC_ID, FrontendContextGuard
from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.generator import _scoped_generation_prompt
from app.agents.frontend.model_context import INITIAL_TASKS_ID
from app.agents.frontend.task_packet import PAGE
from app.compat.provider_compat import optional_langchain_anthropic_submodule

_anthropic_chat_models = optional_langchain_anthropic_submodule("chat_models")
_format_messages = getattr(_anthropic_chat_models, "_format_messages", None)
from tests import test_frontend_build_harness as harness
from tests.test_frontend_build_execution import _packet, _create_file, _PAGE, _API
from tests.test_frontend_file_versions import _stat_view


class FrontendRequestHistoryTests(unittest.TestCase):
    """隔离任务与临时目录，同时使用生产工厂覆盖两条执行路径。"""

    def setUp(self):
        """复用真实工厂的工作区准备，不继承并重复执行其用例。"""
        self.fixture = harness.FrontendBuildHarnessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        self.scope.activate_next_page()
        self.path = _create_file(self.fixture.root, _PAGE, "export default function Page() { return null; }")

    def exchange(self, name, identity, *, step=2, body="success", **args):
        """绑定真实格式的交换与平台成功回执。"""
        ai = harness.turn(harness.call(name, identity, **args))
        result = ToolMessage(content=body, tool_call_id=identity, name=name)
        request = SimpleNamespace(tool_call=ai.tool_calls[0], state={"messages": [ai]})
        path = args.get("file_path", "")
        physical = self.scope.physical_path(path) if path else None
        version = self.scope.reads.version(physical)
        if name in {"write_file", "edit_file"}:
            self.scope.mutation_notice = {"content_sha256": sha256(physical.read_bytes()).hexdigest()}
        self.scope.request_history.observe(request, result, PAGE, step, path, physical, version)
        return [ai, result]

    def boundary(self):
        """模拟工具已成功从第二步推进到第三步的可信回执。"""
        self.scope.step = 3
        return self.exchange("advance_frontend_step", "boundary", task_id=PAGE, completion_evidence="职责完成")

    def test_compaction_is_request_only_idempotent_and_version_bound(self):
        """完整后续源码可替代已推进写入；外部变更和未解决错误保留原文。"""
        history = self.exchange("edit_file", "write", file_path=_PAGE, old_string="old", new_string="new")
        original = deepcopy(history)
        self.assertEqual(self.scope.request_history.project(history), history)
        history += self.exchange("read_file", "snapshot", file_path=_PAGE,
                                 body="1\texport default function Page() { return null; }")
        history += self.boundary()
        view = self.scope.request_history.project(history)
        self.assertEqual(len(view), 5)
        self.assertIn("平台工具事实", view[0].content)
        self.assertNotIn("new_string", view[0].content)
        self.assertEqual(self.scope.request_history.project(history), view)
        self.assertEqual(self.scope.request_history.project(view), view)
        self.assertEqual(history[:2], original)
        self.scope.retry.failures[(PAGE, "unresolved")] = {"reason": "需要对照旧版本"}
        self.assertEqual(self.scope.request_history.project(history), history)
        self.scope.retry.failures.clear()
        self.path.write_text("external update", encoding="utf-8")
        self.assertEqual(self.scope.request_history.project(history), history)

    def test_external_change_before_receipt_cannot_bind_wrong_written_version(self):
        """写入返回后、回执采样前的外部改动不得被标成模型写入版本。"""
        exchange = self.exchange("edit_file", "race", file_path=_PAGE, old_string="old", new_string="new")
        self.path.write_text("externally replaced", encoding="utf-8")
        self.scope.request_history.observe(SimpleNamespace(tool_call=exchange[0].tool_calls[0]),
                                          exchange[1], PAGE, 2, _PAGE, self.path, None)
        history = [*exchange, *self.boundary()]
        self.assertEqual(self.scope.request_history.project(history), history)

    def test_written_receipt_windows_metadata_and_changed_handle(self):
        """路径与句柄 ctime 语义不同仍可绑定，但句柄真实变化或身份未知时拒绝。"""
        history = self.scope.request_history
        self.scope.mutation_notice = {"content_sha256": sha256(self.path.read_bytes()).hexdigest()}
        fstat = os.fstat
        for mode in ("windows", "changed", "unknown"):
            count = 0

            def handle_view(fd):
                """分离平台元数据差异、句柄内变化与未知文件身份。"""
                nonlocal count
                count += 1
                info = fstat(fd)
                return _stat_view(info, st_ctime_ns=info.st_ctime_ns + 1000 + int(mode == "changed" and count > 1),
                                  st_ino=0 if mode == "unknown" else info.st_ino)

            with self.subTest(mode=mode), patch("app.agents.frontend.request_history.os.fstat", side_effect=handle_view):
                version = history._written_version(_PAGE, self.path)
            self.assertEqual(version is not None, mode == "windows")

    def test_mixed_incomplete_unknown_and_failed_boundary_remain(self):
        """不拆混合批次，不裁剪未完成调用、未知内容及没有成功回执的推进。"""
        write = self.exchange("write_file", "w", file_path=_PAGE, content="new")
        read = self.exchange("read_file", "r", step=2, file_path=_PAGE, body="1\tinterface Props {}")
        mixed = AIMessage(content="", tool_calls=write[0].tool_calls + read[0].tool_calls)
        boundary = self.boundary()
        for history in ([mixed, write[1], read[1], *boundary], [write[0], *boundary],
                        [write[0].model_copy(update={"content": "必须保留此接口说明"}), write[1], *boundary],
                        [write[0].model_copy(update={"additional_kwargs": {"reasoning_content": "未知正文"}}), write[1], *boundary],
                        [*write, harness.turn(harness.call("advance_frontend_step", "failed", task_id=PAGE)),
                         ToolMessage(content="失败", status="error", tool_call_id="failed")]):
            with self.subTest(history=history):
                self.assertEqual(self.scope.request_history.project(history), history)
        self.scope.request_history.clear()
        self.assertEqual(self.scope.request_history.project([*write, *boundary]), [*write, *boundary])

    def test_duplicate_reads_keep_one_complete_exchange_and_interfaces(self):
        """重复正文仅在同版本、同范围和已完成步骤中裁剪一组，接口原文保留。"""
        body = "1\texport interface Props { id: string }"
        first = self.exchange("read_file", "r1", step=2, file_path=_PAGE, body=body)
        second = self.exchange("read_file", "r2", step=2, file_path=_PAGE, body=body)
        history = [*first, *second, *self.boundary()]
        view = self.scope.request_history.project(history)
        self.assertEqual(view, [*second, *history[-2:]])
        self.assertIn("Props", view[1].content)
        self.assertEqual(len(history), 6)

    def test_reuse_requires_final_visibility_coverage_and_version(self):
        """摘要淘汰、截断、区间变化与文件变化时均读取正文，重复请求可恢复。"""
        read = self.exchange("read_file", "r", step=1, file_path=_PAGE, body="1\ta\n2\tb")
        history = self.scope.request_history
        request = SimpleNamespace(tool_call=harness.call("read_file", "again", file_path=_PAGE),
                                  state={"messages": read})
        version = self.scope.reads.version(self.path)
        self.assertIsNone(history.reuse_read(request, _PAGE, self.path, version))
        history.commit_visible(read)
        self.assertIsNotNone(history.reuse_read(request, _PAGE, self.path, version))
        self.assertIsNone(history.reuse_read(request, _PAGE, self.path, version))
        history.reused.clear()
        request.tool_call["args"].update(offset=2, limit=1)
        self.assertIsNone(history.reuse_read(request, _PAGE, self.path, version))
        request.tool_call["args"].clear()
        history.commit_visible([read[1].model_copy(update={"content": "1\ta [Output was truncated]"})])
        self.assertIsNone(history.reuse_read(request, _PAGE, self.path, version))
        history.commit_visible([HumanMessage(content="摘要中提到 Props")])
        self.assertIsNone(history.reuse_read(request, _PAGE, self.path, version))
        history.commit_visible(read)
        self.path.write_text("changed", encoding="utf-8")
        self.assertIsNone(history.reuse_read(request, _PAGE, self.path, version))

    def test_real_sync_async_read_reuse_recovery_and_permission_first(self):
        """真实同版本读取复用一次，再次请求恢复正文；第二步越权读取仍拒绝。"""
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
                _create_file(self.fixture.root, _API, "export const list = () => [];")
                responses = [harness.turn(harness.call("read_file", identity, file_path=_API))
                             for identity in ("first", "reuse", "restore")]
                responses += [harness.turn(harness.call("advance_frontend_step", "advance", task_id=PAGE,
                                                        completion_evidence="已核对依赖")),
                              harness.turn(harness.call("read_file", "denied", file_path=_API)),
                              AIMessage(content="done")]
                agent, model = self.fixture.agent(scope, responses)
                result = self.fixture.invoke(agent, mode)
                tools = {m.tool_call_id: m for m in result["messages"] if isinstance(m, ToolMessage)}
                self.assertIn("export const", tools["first"].content)
                self.assertIn("请复用", tools["reuse"].content)
                self.assertIn("export const", tools["restore"].content)
                self.assertEqual(tools["denied"].status, "error")
                self.assertEqual(len(model.inputs), 6)

    def test_real_step_compaction_original_history_and_fallback(self):
        """完整后续读取替代写入后可裁剪；投影异常回退原视图，图历史仍含完整参数。"""
        for mode in ("sync", "async"):
            for fallback in (False, True):
                scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
                self.path.write_text("export default function Page() { return null; }", encoding="utf-8")
                responses = [harness.turn(harness.call("advance_frontend_step", "a", task_id=PAGE, completion_evidence="已核对")),
                             harness.turn(harness.call("edit_file", "w", file_path=_PAGE,
                                                      old_string="return null", new_string="return <div />")),
                             harness.turn(harness.call("read_file", "snapshot", file_path=_PAGE)),
                             harness.turn(harness.call("advance_frontend_step", "b", task_id=PAGE, completion_evidence="UI 已完成")),
                             harness.turn(harness.call("advance_frontend_step", "c", task_id=PAGE, completion_evidence="交互已完成")),
                             AIMessage(content="done")]
                agent, model = self.fixture.agent(scope, responses)
                if fallback:
                    with patch.object(scope.request_history, "project", side_effect=ValueError("unknown")):
                        result = self.fixture.invoke(agent, mode)
                else:
                    result = self.fixture.invoke(agent, mode)
                self.assertTrue(any(m.tool_calls and m.tool_calls[0]["id"] == "w"
                                    for m in result["messages"] if isinstance(m, AIMessage)))
                writes = [m for m in model.inputs[-1] if isinstance(m, AIMessage)
                          and any(c["id"] == "w" for c in m.tool_calls)]
                # 即使旧投影回退，也不得重新引入已退休的工具 ID；源码用版本快照交付。
                self.assertFalse(writes)
                self.assertTrue(any(m.id == f"frontend-source-snapshot:{_PAGE}" and "return <div />" in m.content
                                    for m in model.inputs[-1]))

    def test_summary_eviction_allows_real_read_and_no_change_encourages_completion(self):
        """摘要移走正文后必须重读；无变化操作保留成功结果并提示结束等价修改。"""
        for mode in ("sync", "async"):
            scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
            responses = [harness.turn(harness.call("read_file", "r1", file_path=_PAGE)),
                         harness.turn(harness.call("advance_frontend_step", "a", task_id=PAGE, completion_evidence="已核对")),
                         AIMessage(content="历史依赖核对已完成"),
                         harness.turn(harness.call("read_file", "r2", file_path=_PAGE)),
                         harness.turn(harness.call("edit_file", "same", file_path=_PAGE,
                                                  old_string="return null", new_string="return null")),
                         AIMessage(content="done")]
            agent, model = self.fixture.agent(scope, responses)
            summarized = False

            def should_summarize(guard, messages, tokens):
                """仅在成功推进后触发一次真实摘要，使首个读取正文被淘汰。"""
                nonlocal summarized
                if scope.step == 2 and not summarized:
                    summarized = True
                    return True
                return False

            with patch.object(FrontendContextGuard, "_should_summarize", should_summarize), patch.object(
                FrontendContextGuard, "_determine_cutoff_index", return_value=3
            ):
                result = self.fixture.invoke(agent, mode)
            tools = {m.tool_call_id: m for m in result["messages"] if isinstance(m, ToolMessage)}
            self.assertIn("平台源码快照", tools["r2"].content)
            self.assertTrue(any(m.id == f"frontend-source-snapshot:{_PAGE}" and "export default" in m.content
                                for m in model.inputs[-1]))
            self.assertTrue(tools["same"].additional_kwargs["no_change"])
            self.assertIn("优先推进或提交", tools["same"].content)
            self.assertEqual(len(model.inputs), 6)

    def test_provider_serialized_static_prefix_stable_and_version_updates(self):
        """核对 OpenAI 和 Anthropic 序列化：规范和契约在动态块前保持稳定。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        agent, model = self.fixture.agent(scope, [harness.turn(harness.call(
            "advance_frontend_step", "a", task_id=PAGE, completion_evidence="已核对")), AIMessage(content="done")])
        prompt = _scoped_generation_prompt(scope.packets)
        self.fixture.invoke(agent, messages=[HumanMessage(id=INITIAL_TASKS_ID, content=prompt)])
        snapshots = []
        for messages in model.inputs:
            blocks = messages[0].content
            static = next(b for b in blocks if b.get("id") == STATIC_ID)
            dynamic = next(b for b in blocks if b.get("id") == CONTEXT_ID)
            self.assertLess(blocks.index(static), blocks.index(dynamic))
            self.assertIn("core_documents", static["text"])
            snapshots.append(static)
        self.assertEqual(snapshots[0], snapshots[1])
        serializers = [lambda m: _convert_message_to_dict(m[0])]
        if _format_messages is not None:
            serializers.append(lambda m: _format_messages(m, model="test")[0])
        for serialize in serializers:
            first, second = [json.dumps(serialize(messages), ensure_ascii=False) for messages in model.inputs]
            prefix = first.split("平台状态为权威", 1)[0]
            self.assertEqual(prefix, second.split("平台状态为权威", 1)[0])
            self.assertIn("完整核心规范", prefix)
        initial = [next(m for m in messages if m.id == INITIAL_TASKS_ID) for messages in model.inputs]
        self.assertTrue(all(isinstance(m, HumanMessage) for m in initial))
        self.assertEqual(initial[0].content, prompt)
        self.assertIn("直接排他创建", initial[1].content)
        self.assertNotIn("Step 1 只读", initial[1].content)
        self.assertEqual(initial[1].content.split("前端任务包\n")[1], prompt.split("前端任务包\n")[1])
        self.fixture.root.joinpath("frontend/AGENTS.md").write_text("# 新规范\n新版本要求", encoding="utf-8")
        fresh, changed = self.fixture.agent(scope, [AIMessage(content="done")])
        self.fixture.invoke(fresh)
        updated = next(b for b in changed.inputs[0][0].content if b.get("id") == STATIC_ID)
        self.assertNotEqual(updated, snapshots[0])
        self.assertIn("新版本要求", updated["text"])

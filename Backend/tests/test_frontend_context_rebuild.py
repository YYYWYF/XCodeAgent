"""离线验证闭合交换交接、服务端推理恢复入口清除及源码版本保护。"""

import json
import os
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai.chat_models.base import _convert_message_to_dict

from app.agents.frontend.context_rebuild import FrontendContextRebuilder
from app.agents.frontend.context_sources import FrontendSourceSnapshots
from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.history_projection import paired_messages
from app.agents.frontend.retry_guard import FrontendTaskRetryExhausted
from app.agents.frontend.task_packet import API, PAGE
from tests import test_frontend_build_harness as harness
from tests.test_frontend_build_execution import _packet, _create_file, _PAGE


class FrontendContextRebuildTests(unittest.TestCase):
    """使用真实工厂及文件，禁止真实模型调用和性能比较。"""

    def setUp(self):
        """每个用例使用独立工作区与无网络追踪。"""
        self.fixture = harness.FrontendBuildHarnessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_review_preserves_tool_history_and_current_sources(self):
        """同步、异步进入验收时保留上一步的工具回执和源码修改信息。"""
        source = "export default function Orders() { return null; }\n"
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
                responses = [
                    harness.turn(harness.call("advance_frontend_step", "step1", task_id=PAGE, completion_evidence="依赖核对完成")),
                    harness.turn(harness.call("write_file", "write", file_path=_PAGE, content=source)),
                    harness.turn(harness.call("advance_frontend_step", "step2", task_id=PAGE, completion_evidence="结构实现完成")),
                    harness.turn(harness.call("edit_file", "edit", file_path=_PAGE, old_string="null", new_string="<main />")),
                    harness.turn(harness.call("advance_frontend_step", "step3", task_id=PAGE, completion_evidence="交互接入完成")),
                    harness.turn(harness.call("complete_frontend_task", "complete", task_id=PAGE, status="completed", summary="完成")),
                ]
                agent, model = self.fixture.agent(scope, responses)
                with patch.object(scope.checks, "run", return_value=[]):
                    result = self.fixture.invoke(agent, mode)
                self.assertIn("step1", {getattr(m, "tool_call_id", None) for m in model.inputs[1]})
                for index in (1, 3, 5):
                    self.assertTrue(paired_messages(model.inputs[index]))
                wire = [_convert_message_to_dict(m) for m in model.inputs[5]]
                self.assertIn("step3", {m.get("tool_call_id") for m in wire})
                coding = [_convert_message_to_dict(m) for m in model.inputs[3]]
                self.assertTrue({"write", "step2"} <= {m.get("tool_call_id") for m in coding})
                self.assertIn("依赖核对完成", json.dumps(coding, ensure_ascii=False))
                final = json.dumps([m.model_dump() for m in model.inputs[-1]], ensure_ascii=False)
                # 未重建时最终源码由写入基线和后续编辑共同表达。
                args = {call["id"]: call["args"] for m in model.inputs[-1] for call in getattr(m, "tool_calls", [])}
                edit = args["edit"]
                self.assertIn("return <main />", args["write"]["content"].replace(edit["old_string"], edit["new_string"]))
                self.assertIn("交互接入完成", final)
                self.assertEqual(scope.outcomes[PAGE], "completed")
                self.assertTrue(any(isinstance(m, AIMessage) and any(c["id"] == "write" for c in m.tool_calls)
                                    for m in result["messages"]))

    def test_budget_rebuild_is_atomic_and_removes_provider_reasoning(self):
        """达到供应商输入上限时整批退休，错误与模型正文保留为数据，不改写任何 ID。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.step = 2
        rebuild = FrontendContextRebuilder(scope)
        rebuild.prepare([HumanMessage(content="实施")])
        ai = AIMessage(content="方案说明", additional_kwargs={"reasoning_content": "must-not-replay"},
                       tool_calls=[harness.call("read_file", "a", file_path=_PAGE),
                                   harness.call("read_file", "b", file_path="/forbidden")])
        messages = [ai, ToolMessage(content="source", tool_call_id="a"),
                    ToolMessage(content="denied", status="error", tool_call_id="b")]
        original = deepcopy(messages)
        response = SimpleNamespace(result=[AIMessage(content="", usage_metadata={
            "input_tokens": 48000, "output_tokens": 100, "total_tokens": 48100})])
        rebuild.observe(response, 10000)
        rebuild.prepare(messages)
        view = rebuild.view(messages)
        serialized = json.dumps([_convert_message_to_dict(m) for m in view], ensure_ascii=False)
        self.assertIn("方案说明", serialized)
        self.assertIn("denied", serialized)
        self.assertNotIn("must-not-replay", serialized)
        self.assertNotIn("tool_call_id", serialized)
        self.assertNotIn('"tool_calls"', serialized)
        self.assertEqual(messages, original)
        self.assertEqual(rebuild.retired_calls, {"a", "b"})
        self.assertEqual(rebuild.reason, "provider_budget")
        self.assertEqual(rebuild.view(view), view)

    def test_page_keeps_history_through_review_until_next_page(self):
        """同页超过八轮并进入验收仍保留历史，切到下一页才重建。"""
        second = {**_packet(PAGE), "id": "second"}
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE), second])
        scope.step = 2
        rebuild = FrontendContextRebuilder(scope)
        messages = [harness.turn(harness.call("read_file", "code", file_path=_PAGE)),
                    ToolMessage(content="source", tool_call_id="code")]
        rebuild.prepare(messages)
        response = SimpleNamespace(result=[AIMessage(content="", usage_metadata={
            "input_tokens": 37095, "output_tokens": 9000, "total_tokens": 46095,
            "output_token_details": {"reasoning": 8500}})])
        for turn in range(1, 10):
            rebuild.observe(response, 15127)
            if turn == 8:
                scope.step = 3
            rebuild.prepare(messages)
            self.assertEqual(rebuild.rebuild_count, 0)
            self.assertEqual(rebuild.view(messages), messages)
        scope.step = 4
        rebuild.prepare(messages)
        self.assertEqual(rebuild.rebuild_count, 0)
        self.assertEqual(rebuild.view(messages), messages)
        scope.index = 1
        scope.step = 1
        rebuild.prepare(messages)
        self.assertEqual(rebuild.reason, "step_boundary")
        self.assertEqual(rebuild.retired_calls, {"code"})

    def test_incomplete_or_duplicate_exchange_cannot_be_rebuilt(self):
        """预算触发不能修补缺失回执或重复 ID，更不能丢掉尚未执行的调用。"""
        for duplicate in (False, True):
            scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
            scope.step = 2
            rebuild = FrontendContextRebuilder(scope)
            ai = harness.turn(harness.call("read_file", "a", file_path=_PAGE))
            messages = [ai, ToolMessage(content="ok", tool_call_id="a")] * 2 if duplicate else [ai]
            with self.assertRaises(FrontendTaskRetryExhausted):
                rebuild.prepare(messages)

    def test_input_gap_only_rebuilds_task_level_context(self):
        """复现实验 E 的第七轮输入，页面进入编码时保留工具交换，API 仍检查差值。"""
        messages = [harness.turn(harness.call("read_file", "a", file_path=_PAGE)),
                    ToolMessage(content="ok", tool_call_id="a")]
        for kind in (PAGE, API):
            scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(kind)])
            rebuild = FrontendContextRebuilder(scope)
            scope.step = 1 if kind == PAGE else 0
            rebuild.prepare([])
            rebuild.rounds, rebuild.provider_input, rebuild.local_input = 7, 24588, 13506
            if kind == PAGE:
                scope.step = 2
            rebuild.prepare(messages)
            if kind == PAGE:
                self.assertEqual(rebuild.rebuild_count, 0)
                self.assertEqual(rebuild.view(messages), messages)
            else:
                self.assertEqual(rebuild.reason, "provider_budget")

    def test_round_and_provider_budgets_work_without_telemetry(self):
        """API 保留轮数保护，页面达到八轮时仍按供应商输入总量触发重建。"""
        for kind, reason, provider in ((API, "round_budget", 0), (PAGE, "provider_budget", 48000)):
            scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(kind)])
            scope.step = 2 if kind == PAGE else 0
            rebuild = FrontendContextRebuilder(scope)
            rebuild.prepare([])
            metadata = {"token_usage": {"prompt_tokens": provider}} if provider else {}
            response = SimpleNamespace(result=[AIMessage(content="", response_metadata=metadata)])
            for _ in range(8):
                rebuild.observe(response, provider)
            if kind == PAGE:
                scope.step = 3
            messages = [harness.turn(harness.call("read_file", "original", file_path=_PAGE)),
                        ToolMessage(content="observed", tool_call_id="original")]
            rebuild.prepare(messages)
            self.assertEqual(rebuild.reason, reason)
            self.assertFalse(any(getattr(m, "tool_calls", []) for m in rebuild.view(messages)))

    def test_out_of_order_tool_results_keep_their_actual_association(self):
        """协议允许回执乱序，交接必须按原始 ID 关联工具，不能按位置交换结果。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.step = 2
        rebuild = FrontendContextRebuilder(scope)
        rebuild.prepare([])
        rebuild.provider_input = 48000
        messages = [harness.turn(harness.call("read_file", "read", file_path=_PAGE),
                                harness.call("grep", "search", path=_PAGE, pattern="value")),
                    ToolMessage(content="search-denied", status="error", tool_call_id="search"),
                    ToolMessage(content="read-result", tool_call_id="read")]
        rebuild.prepare(messages)
        facts = json.loads(rebuild.view(messages)[0].content.split("\n", 1)[1])["tool_observations"]
        self.assertEqual([(fact["tool"], fact["result"]) for fact in facts],
                         [("read_file", "read-result"), ("grep", "search-denied")])

    def test_source_snapshots_preserve_crlf_and_reject_external_change_and_links(self):
        """原始字节摘要与换行保持一致，外部版本变化及链接不能成为当前源码。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.step = 3
        real = _create_file(self.fixture.root, _PAGE, "")
        raw = "// 中文\r\nexport default () => null;\r\n".encode()
        real.write_bytes(raw)
        sources = FrontendSourceSnapshots(scope)
        sources.refresh({_PAGE, "/frontend/unauthorized.ts"})
        self.assertEqual(sources.valid()[_PAGE]["content"].encode(), raw)
        real.write_bytes(b"external")
        self.assertFalse(sources.valid())
        self.assertNotIn("中文", sources.messages(sources.valid())[0].content)
        link = real.parent / "Link.tsx"
        if os.name != "nt":
            link.symlink_to(real)
            linked = "/frontend/src/pages/Orders/Link.tsx"
            scope.current["target_files"].append(linked)
            sources.refresh({linked})
            self.assertFalse(sources.files)

    def test_windows_ctime_difference_is_allowed_but_handle_changes_are_rejected(self):
        """模拟 Windows stat/fstat ctime 差异，仍拒绝句柄读取期间的真实修改。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.step = 3
        _create_file(self.fixture.root, _PAGE, "export default () => null;")
        original = os.fstat

        def handle_stat(fd):
            """保留真实文件身份，仅模拟句柄 ctime 的 Windows 语义。"""
            info = original(fd)
            return SimpleNamespace(**{k: getattr(info, k) for k in (
                "st_dev", "st_ino", "st_size", "st_mtime_ns")}, st_ctime_ns=info.st_ctime_ns + 100)

        snapshots = FrontendSourceSnapshots(scope)
        with patch("app.agents.frontend.context_sources.os.fstat", side_effect=handle_stat):
            snapshots.refresh({_PAGE})
        self.assertIn(_PAGE, snapshots.valid())
        def changing_stat(fd):
            """第二次句柄查询发生变更，必须拒绝交付快照。"""
            info = handle_stat(fd)
            info.st_ctime_ns += changing_stat.calls
            changing_stat.calls += 1
            return info

        changing_stat.calls = 0
        with patch("app.agents.frontend.context_sources.os.fstat", side_effect=changing_stat):
            snapshots.refresh({_PAGE})
        self.assertFalse(snapshots.files)

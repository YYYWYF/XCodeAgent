"""活动页可继续编辑的源码链必须保留，不能用磁盘可恢复代替实际可见性。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from deepagents.middleware.summarization import _DeepAgentsSummarizationMiddleware

from langchain_core.messages import AIMessage, ToolMessage

from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.history_projection import paired_messages
from app.agents.frontend.task_packet import PAGE
from app.observability.frontend_context_models import TelemetryFrontendContext
from app.observability.frontend_context_observation import snapshot
from tests import test_frontend_build_harness as harness
from tests.test_frontend_build_execution import _packet, _PAGE


SOURCE = "// 当前业务页面\nexport default function Page() {\n  return null;\n}\n"


def call_ids(messages):
    """从真实最终模型输入收集仍可见的调用，不以原始图历史代替。"""
    return {call["id"] for message in messages if isinstance(message, AIMessage)
            for call in message.tool_calls}


def visible_args(messages, identity):
    """检查编码段实际保留的完整工具参数，避免把图历史误当作模型可见源码。"""
    return next(call["args"] for message in messages if isinstance(message, AIMessage)
                for call in message.tool_calls if call["id"] == identity)


def source_body(messages):
    """读取最终可见的完整源码快照，不把旧工具参数当作当前源码。"""
    message = next(m for m in messages if m.id == f"frontend-source-snapshot:{_PAGE}")
    return json.loads(message.content.split("\n", 1)[1])["content"]


class FrontendActiveSourceTests(unittest.TestCase):
    """生产工厂及文件工具覆盖同步、异步、当前源码替代与步骤边界。"""

    def setUp(self):
        """使用独立临时工作区并禁用外部追踪。"""
        self.fixture = harness.FrontendBuildHarnessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def run_page(self, turns, mode):
        """保留真实授权、版本、工具回执和投影，仅隔离模型及本例无关的 AST 门禁。"""
        path = self.fixture.root / _PAGE.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("before", encoding="utf-8")
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        agent, model = self.fixture.agent(scope, [*turns, AIMessage(content="done")])
        with patch.object(scope.checks, "run", return_value=[]):
            result = self.fixture.invoke(agent, mode)
        for messages in model.inputs:
            self.assertTrue(paired_messages(messages))
        return scope, model.inputs, result["messages"]

    def advance(self, step):
        """快照用例在第三步结束时模拟达到输入上限，由预算触发源码快照。"""
        response = harness.turn(harness.call("advance_frontend_step", f"advance-{step}",
                                             task_id=PAGE, completion_evidence="本步职责完成"))
        if step == 3:
            response.usage_metadata = {"input_tokens": 48000, "output_tokens": 100, "total_tokens": 48100}
        return response

    def write(self, identity="seed", content=SOURCE):
        """通过真实文件工具交付完整源码基线。"""
        return harness.turn(harness.call("write_file", identity, file_path=_PAGE, content=content))

    def read(self, identity="snapshot", **args):
        """通过真实文件工具交付指定范围，而不是伪造全文可见证据。"""
        return harness.turn(harness.call("read_file", identity, file_path=_PAGE, **args))

    def edit(self, identity="edit-a", old="return null", new="return <main />"):
        """提交可验证的增量编辑，源码链需要保留其前后版本关系。"""
        return harness.turn(harness.call("edit_file", identity, file_path=_PAGE,
                                         old_string=old, new_string=new))

    def test_cross_step_source_and_edit_chain_stay_until_complete_snapshot(self):
        """编码段保留写入与编辑链，验收段改用最新完整快照。"""
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                scope, inputs, raw = self.run_page([
                    self.advance(1), self.write(), self.advance(2), self.edit(),
                    self.edit("edit-b", "return <main />", "return <section />"),
                    self.read(), self.advance(3),
                ], mode)
                self.assertEqual(visible_args(inputs[3], "seed")["content"], SOURCE)
                self.assertIn("return <main />", visible_args(inputs[4], "edit-a")["new_string"])
                self.assertIn("return <section />", visible_args(inputs[5], "edit-b")["new_string"])
                self.assertIn("return <section />", source_body(inputs[-1]))
                self.assertFalse({"seed", "edit-a", "edit-b"} & call_ids(inputs[-1]))
                self.assertTrue({"seed", "edit-a", "edit-b", "snapshot"} <= call_ids(raw))
                self.assertEqual(scope.request_history.stats["restore_reads"], 0)

    def test_superseded_read_still_required_as_base_of_visible_edits(self):
        """读过完整文件再编辑时，物理版本变旧不能证明模型已不再需要该正文。"""
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                _, inputs, _ = self.run_page([
                    self.advance(1), self.write(), self.read("base"), self.advance(2),
                    self.edit(), self.edit("edit-b", "return <main />", "return <section />"),
                ], mode)
                self.assertTrue({"edit-a", "edit-b"} <= call_ids(inputs[-1]))
                self.assertNotIn("seed", call_ids(inputs[-1]))
                self.assertIn("base", call_ids(inputs[-1]))
                self.assertIn("return <section />", visible_args(inputs[-1], "edit-b")["new_string"])

    def test_partial_or_gapped_reads_cannot_replace_complete_source(self):
        """单段和有缺口的分段读取不能释放仍需使用的完整源码基线。"""
        source = "// 首行\n// 第二行\n// 第三行\n" + SOURCE
        for mode in ("sync", "async"):
            for reads in ([self.read("partial", limit=1)],
                          [self.read("head", limit=1), self.read("tail", offset=3, limit=100)]):
                with self.subTest(mode=mode, reads=len(reads)):
                    _, inputs, _ = self.run_page([
                        self.advance(1), self.write(content=source), self.advance(2),
                        self.edit(), *reads, self.advance(3),
                    ], mode)
                    self.assertEqual(source_body(inputs[-1]), source.replace("return null", "return <main />"))
                    self.assertFalse({"seed", "edit-a"} & call_ids(inputs[-1]))

    def test_contiguous_complete_ranges_replace_older_source_chain(self):
        """同版连续分段覆盖完整文件后，允许裁掉更早的写入和编辑参数。"""
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                _, inputs, _ = self.run_page([
                    self.advance(1), self.write(), self.advance(2), self.edit(),
                    self.read("head", limit=2), self.read("tail", offset=2, limit=100),
                    self.advance(3),
                ], mode)
                self.assertEqual(source_body(inputs[-1]), SOURCE.replace("return null", "return <main />"))
                self.assertFalse({"seed", "edit-a"} & call_ids(inputs[-1]))

    def test_full_replacement_can_retire_previous_snapshot(self):
        """新的完整写入本身可用作当前基线，前一次完整写入无需继续保留。"""
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                _, inputs, _ = self.run_page([
                    self.advance(1), self.write(), self.write("replacement", SOURCE.replace("null", "<div />")),
                    self.advance(2), self.edit(old="return <div />", new="return <main />"),
                ], mode)
                self.assertIn("edit-a", call_ids(inputs[-1]))
                self.assertEqual(visible_args(inputs[-1], "replacement")["content"], SOURCE.replace("null", "<div />"))
                self.assertEqual(visible_args(inputs[-1], "edit-a")["new_string"], "return <main />")
                self.assertNotIn("seed", call_ids(inputs[-1]))

    def test_no_change_keeps_completion_feedback_without_losing_source(self):
        """无变化回执保持可见，不能靠等价写入把唯一源码基线替换成平台事实。"""
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                _, inputs, raw = self.run_page([
                    self.advance(1), self.write(), self.advance(2),
                    self.edit(old="return null", new="return null"),
                ], mode)
                self.assertEqual(visible_args(inputs[-1], "seed")["content"], SOURCE)
                result = next(m for m in raw if isinstance(m, ToolMessage) and m.tool_call_id == "edit-a")
                self.assertTrue(result.additional_kwargs["no_change"])
                self.assertIn("优先推进或提交", result.content)

    def test_actual_tool_default_limit_is_not_inferred_as_end_of_file(self):
        """默认只读百行不能证明文件结束，也不能拦截随后扩大范围的真实读取。"""
        source = "".join(f"// 第 {index} 行\n" for index in range(130)) + SOURCE
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                scope, inputs, raw = self.run_page([
                    self.advance(1), self.write(content=source),
                    self.read("default-range"), self.read("expanded-range", limit=150), self.advance(2),
                ], mode)
                self.assertIn("seed", call_ids(inputs[3]))
                self.assertEqual(scope.request_history.receipts["default-range"]["args"]["limit"], 100)
                expanded = next(m for m in raw if isinstance(m, ToolMessage)
                                and m.tool_call_id == "expanded-range")
                self.assertIn("return null", expanded.content)
                self.assertNotIn("请复用", expanded.content)

    def test_source_protection_counters_follow_strict_telemetry_contract(self):
        """新保留原因必须通过现有严格采集合同，不能导致真实 Usage 终态被丢弃。"""
        with patch("app.observability.frontend_context_observation.telemetry.enabled", return_value=True):
            scope, inputs, _ = self.run_page([
                self.advance(1), self.write(), self.advance(2), self.edit(),
            ], "sync")
            request = SimpleNamespace(system_message=inputs[-1][0], messages=inputs[-1][1:], tools=[])
            context = TelemetryFrontendContext.model_validate(snapshot(request, scope, len))
        self.assertGreater(context.projection.blocked_reason_counts["active_source_dependency"], 0)

    def test_framework_argument_trimming_cannot_remove_active_source(self):
        """强制触发真实框架参数裁剪，当前基线及增量不能先于最终投影丢失。"""
        source = SOURCE + "// 必须保留的当前页面上下文\n" * 300
        for mode in ("sync", "async"):
            with self.subTest(mode=mode), patch.object(
                _DeepAgentsSummarizationMiddleware, "_should_truncate_args", return_value=True,
            ), patch.object(
                _DeepAgentsSummarizationMiddleware, "_determine_truncate_cutoff_index",
                side_effect=lambda messages: max(0, len(messages) - 1),
            ):
                _, inputs, raw = self.run_page([
                    self.advance(1), self.write(content=source), self.advance(2), self.edit(),
                ], mode)
                self.assertEqual(visible_args(inputs[3], "seed")["content"], source)
                self.assertEqual(visible_args(inputs[-1], "seed")["content"], source)
                self.assertEqual(visible_args(inputs[-1], "edit-a")["new_string"], "return <main />")
                seed = next(call for message in raw if isinstance(message, AIMessage)
                            for call in message.tool_calls if call["id"] == "seed")
                self.assertEqual(seed["args"]["content"], source)


if __name__ == "__main__":
    unittest.main()

"""二次修改的同文件多点替换、真实回执及模型性能统计。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import ToolException

from app.agents.coding import create_coding_agent
from app.agents.coding.edits import batch_tool
from app.agents.coding.files import CodingFiles
from app.agents.coding.performance import CodingPerformance
from app.agents.tool_activity_projection import normalized_tool_activity
from app.agents.workspace_scope import create_workspace_backend
from app.services.direct_modification import APPLICATION_ROOTS
from app.services.run_workers import RunCancelledError
from tests.test_coding_agent import call
from tests.test_coding_context import InspectModel


def replacements(*pairs):
    """构造发给工具的原文和新内容。"""
    return [{"old_string": old, "new_string": new} for old, new in pairs]


class BatchTests(unittest.TestCase):
    """在真实文件和 Agent 循环中检查批次边界。"""

    def setUp(self):
        """构造含 BOM、中文、空格和 Windows 换行的源码。"""
        temp = TemporaryDirectory(prefix="项目 测试")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.name = "/frontend/src/列表 page.tsx"
        self.page = self.root / self.name[1:]
        self.page.parent.mkdir(parents=True)
        self.original = "first\r\nmiddle\r\nlast\r\n".encode("utf-8-sig")
        self.page.write_bytes(self.original)
        self.files = CodingFiles(self.root, APPLICATION_ROOTS, None)
        self.tool = batch_tool(self.files)
        inclusion = patch("app.agents.coding.files.report_inclusion_rate")
        self.report = inclusion.start()
        self.addCleanup(inclusion.stop)

    def edit(self, *pairs):
        """通过生产工具的参数解析调用后端。"""
        return self.tool.invoke({"file_path": self.name, "edits": replacements(*pairs)})

    def test_original_offsets_and_one_write(self):
        """逆序提交、替换内容再命中其他锚点时也只匹配原文，返回改后行号。"""
        self.files.read(self.name)
        result = self.edit(("last", "done"), ("first\n", "last\n增加\n"))
        self.assertEqual(self.page.read_bytes(), "last\r\n增加\r\nmiddle\r\ndone\r\n".encode("utf-8-sig"))
        self.assertIn("已修改 2 处", result)
        self.assertIn("第 4 行", result)
        self.assertNotIn("done", result)
        self.assertNotIn("增加", result)
        self.assertEqual(self.files.written, {self.name[1:]})
        self.report.assert_called_once()
        self.assertFalse(self.files.edit(self.name, "增加", "改").error)

    def test_reject_whole_batch(self):
        """无匹配、多匹配、自重叠、交叉、空片段和整批无变化均不能部分提交。"""
        self.files.read(self.name)
        for pairs, reason in [
            ([], "提供"),
            ([("first", "inserted"), ("inserted", "next")], "第 2 处未匹配"),
            ([("first", "ok"), ("t", "bad")], "第 2 处匹配多处"),
            ([("fir", "new"), ("first", "x")], "重叠"),
            ([("first", "ok"), ("", "bad")], "第 2 处"),
            ([("first", "ok"), ("last", "last")], "第 2 处"),
            ([("fi", "f"), ("rst", "irst")], "内容没有变化"),
        ]:
            with self.subTest(pairs=pairs), self.assertRaisesRegex(ToolException, reason):
                self.edit(*pairs)
            self.assertEqual(self.page.read_bytes(), self.original)
        self.page.write_bytes(b"aaa")
        self.files.read(self.name)
        with self.assertRaisesRegex(ToolException, "多处"):
            self.edit(("aa", "b"))
        self.assertFalse(self.files.written)
        self.report.assert_not_called()

    def test_permissions_and_changed_versions(self):
        """必须先读，不能使用过期读版本、跨返修授权或访问 Windows 设备路径。"""
        with self.assertRaisesRegex(ToolException, "read_file"):
            self.edit(("first", "ok"))
        self.files.read(self.name)
        self.page.write_bytes(b"first changed")
        with self.assertRaisesRegex(ToolException, "read_file"):
            self.edit(("first", "ok"))
        self.files.read(self.name)
        self.files.repair = frozenset()
        with self.assertRaisesRegex(ToolException, "返修"):
            self.edit(("first", "ok"))
        for name in ("C:/frontend/src/page.tsx", "/frontend/src/CON.tsx", "/frontend/../file"):
            self.name = name
            with self.assertRaisesRegex(ToolException, "受保护"):
                self.edit(("first", "ok"))
        self.assertEqual(self.page.read_bytes(), b"first changed")

    def test_last_moment_change_and_cancellation(self):
        """预检后再发生的外部改动和取消都必须保留。"""
        self.files.read(self.name)
        with patch("app.agents.coding.files.capture_inclusion_before", side_effect=lambda p: p.write_bytes(b"external")):
            with self.assertRaisesRegex(ToolException, "版本"):
                self.edit(("first", "ok"), ("last", "end"))
        self.files.read(self.name)
        with patch.object(self.files, "require_active", side_effect=[None, RunCancelledError("暂停")]):
            with self.assertRaises(RunCancelledError):
                self.edit(("external", "ok"))
        self.assertEqual(self.page.read_bytes(), b"external")
        self.report.assert_not_called()

    def test_agent_recovers_and_sees_only_current_source(self):
        """失败能整体纠正，之后原生编辑直接沿用新版本，工具回执不再展示旧片段。"""
        backend = create_workspace_backend(str(self.root))
        model = InspectModel(responses=[
            call(1, "read_file", file_path=self.name),
            call(2, "edit_file_batch", file_path=self.name, edits=replacements(("first", "ok"), ("typo", "finish"))),
            call(3, "edit_file_batch", file_path=self.name, edits=replacements(("first", "ok"), ("last", "finish"))),
            call(4, "edit_file", file_path=self.name, old_string="middle", new_string="new"),
            AIMessage(content="done"),
        ])
        agent = create_coding_agent(
            model, files=self.files, target={}, user_skills_backend=backend, agent_memory_backend=backend,
            required_user_skills_prompt="",
        )
        result = agent.invoke({"messages": [{"role": "user", "content": "修改列表"}]})
        statuses = [m.status for m in result["messages"] if isinstance(m, ToolMessage)]
        self.assertEqual(statuses, ["success", "error", "success", "success"])
        self.assertIn("第 2 处未匹配", model.rounds[2]["2"])
        self.assertIn("已失效", model.rounds[3]["2"])
        self.assertIn("第 3 行", model.rounds[3]["3"])
        self.assertNotIn("finish", model.rounds[3]["3"])
        self.assertIn("已失效", model.rounds[4]["3"])
        self.assertIn("第 2 行", model.rounds[4]["4"])
        self.assertNotIn("new", model.rounds[4]["4"])
        self.assertIn("finish", model.rounds[4]["1"])
        self.assertNotIn("middle", str(model.rounds[4]))
        self.assertEqual(self.report.call_count, 2)

    def test_visible_activity_uses_existing_contract(self):
        """活动流只发既有编辑类型和安全路径，源码只在模型上下文内可见。"""
        activity = normalized_tool_activity(
            call_id="x", tool_name="edit_file_batch", workspace=str(self.root),
            args={"file_path": self.name, "edits": replacements(("secret_old", "secret_new"))},
        )
        self.assertEqual((activity["tool"], activity["category"]), ("edit_file", "write"))
        self.assertIn("列表 page.tsx", activity["path"])
        self.assertNotIn("secret", str(activity))


class PerformanceTests(unittest.TestCase):
    """验证计时、用量和隐私边界。"""

    def test_tool_delta_cache_and_failure(self):
        """空帧不计首输出，真实工具帧可计时，并发失败不能误用另一轮的缓存值。"""
        meter = CodingPerformance()
        message = AIMessage(content="敏感内容", usage_metadata={
            "input_tokens": 120, "output_tokens": 20, "total_tokens": 140, "input_token_details": {"cache_read": 100},
        })
        response = SimpleNamespace(generations=[[SimpleNamespace(message=message)]])
        chunk = ChatGenerationChunk(message=AIMessageChunk(
            content="", tool_call_chunks=[{"name": "edit_file_batch", "args": "", "index": 0}],
        ))
        with self.assertLogs("app.agents.coding.performance", "INFO") as logs, \
                patch("app.agents.coding.performance.monotonic_ns", side_effect=[0, 1, 90_000_000, 99_000_000]), \
                patch("app.observability.model_stream_timing.monotonic_ns", side_effect=[1, 30_000_000]):
            meter.on_chat_model_start({}, [], run_id=1)
            meter.on_chat_model_start({}, [], run_id=2)
            meter.on_llm_new_token("", run_id=1)
            meter.on_llm_new_token("", run_id=1, chunk=chunk)
            meter.on_llm_end(response, run_id=1)
            meter.on_llm_error(ValueError("敏感内容"), run_id=2)
        ok, failed = [json.loads(entry.args[0]) for entry in logs.records]
        self.assertEqual((ok["ttft_ms"], ok["output_duration_ms"]), (30, 60))
        self.assertEqual((ok["input_tokens"], ok["output_tokens"], ok["cached_input_tokens"]), (120, 20, 100))
        self.assertEqual(failed["status"], "error")
        self.assertIsNone(failed["cached_input_tokens"])
        self.assertIsNone(failed["ttft_ms"])
        self.assertFalse(meter.active)
        self.assertNotIn("敏感内容", str(logs.output))

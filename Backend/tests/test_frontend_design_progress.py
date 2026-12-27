"""设计实时现场独立于性能日志，验证节流、取消与现有 AG-UI 投影。"""

import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ag_ui.encoder import EventEncoder
from langchain_core.messages import AIMessageChunk

from app.services.frontend_design_progress import FrontendDesignProgress, frontend_design_progress
from app.protocols.workflow.development_process import development_process_frame


class FrontendDesignProgressTests(unittest.IsolatedAsyncioTestCase):
    """用真实回调及协程退出路径验证临时事件合同。"""

    async def test_streaming_counts_sections_throttle_and_retry(self):
        """只计正文，跨分片标题实际完整后才出现，重试边界立即更新。"""
        rows = []
        p = FrontendDesignProgress(rows.append)
        p.stage(0, "准备")
        p.model_attempt(0)
        p.on_llm_new_token("", chunk=SimpleNamespace(message=AIMessageChunk(content="", additional_kwargs={"reasoning_content": "secret"})))
        self.assertEqual(p.characters, 0)
        p.on_llm_new_token("## 页")
        p.on_llm_new_token("面：orders\n## 公共模块：order-status\n## Page: orders\n正文")
        self.assertEqual(p.sections, ["页面 orders", "公共模块 order-status"])
        self.assertEqual(p.characters, len("## 页面：orders\n## 公共模块：order-status\n## Page: orders\n正文"))
        self.assertEqual(len(rows), 3)
        p.stage(2, "校验")
        p.failed(ValueError("缺少 Files"), retrying=True)
        self.assertEqual(rows[-1]["rows"][2]["status"], "running")
        self.assertIn("缺少 Files", rows[-1]["rows"][2]["detail"])
        p.model_attempt(1)
        self.assertEqual(rows[-1]["rows"][2]["status"], "pending")
        self.assertIn("自动修复", rows[-1]["message"])
        self.assertEqual(rows[-1]["retryCount"], 1)
        self.assertEqual(rows[-1]["bodyChars"], 0)
        self.assertFalse(rows[-1]["dagStarted"])
        self.assertNotIn("secret", json.dumps(rows))
        self.assertNotIn("percent", json.dumps(rows))

    async def test_waiting_heartbeat_and_cancel_stop_late_events(self):
        """无首字也有耗时更新，取消回收后台任务并禁止迟到正文。"""
        rows = []
        with patch("app.services.frontend_design_progress.get_stream_writer", return_value=rows.append):
            with self.assertRaises(asyncio.CancelledError):
                async with frontend_design_progress(True) as p:
                    p.model_attempt(0)
                    await asyncio.sleep(1.05)
                    self.assertGreaterEqual(rows[-1]["elapsedMs"], 1000)
                    self.assertEqual(rows[-1]["bodyChars"], 0)
                    raise asyncio.CancelledError
        self.assertEqual(rows[-1]["rows"][1]["status"], "aborted")
        count = len(rows)
        p.on_llm_new_token("late")
        p.emit(force=True)
        self.assertEqual(len(rows), count)

    async def test_design_and_dag_use_same_agui_panel_contract(self):
        """设计阶段独立事件映射为原节点现场，DAG 继续消费原快照。"""
        rows = []
        p = FrontendDesignProgress(rows.append)
        p.stage(0, "准备")
        args = dict(encoder=EventEncoder(), run_id="run", node_name="prepare_build_tasks", attempt=1,
                    state={"build_execution_scope": {"type": "page", "targetId": "orders"}})
        frame = development_process_frame(**args, progress=rows[-1])
        self.assertIn('"planningPhase":"frontend_design"', frame)
        self.assertIn('"name":"development-process"', frame)
        self.assertNotIn('"dag_generation"', frame)
        dag = development_process_frame(**args, progress={"type": "prepare_build_tasks.progress", "dag_generation": {
            "units": [{"id": "page:orders", "status": "generating"}], "summary": {"unitCount": 1}}})
        self.assertIn('"planningPhase":"dag"', dag)
        self.assertIn("DAG 已开始", dag)

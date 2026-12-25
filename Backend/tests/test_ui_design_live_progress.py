"""UI 设计稿后台生成实时阶段进度、环形尾流与 AG-UI watch 流单测。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from app.protocols.ui_design_generation import (
    build_ui_design_generation_stream,
    ui_design_generation_capabilities,
)
from app.services.ui_design_generation_pool import UiDesignGenerationPool
from app.services.ui_design_generation_task import UiDesignGenerationTask
from app.services.ui_design_live_progress import (
    MAX_OUTPUT_TAIL_CHARS,
    MAX_THINKING_TAIL_CHARS,
    UiDesignLiveProgress,
    record_ui_design_chunk,
    record_ui_design_stage,
    summarize_validation_issue,
)


def _decode_sse(chunks: list[str]) -> list[dict]:
    """把 AG-UI SSE 字符串流解析为事件对象列表。"""
    events: list[dict] = []
    for raw in chunks:
        for line in raw.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


class UiDesignLiveProgressTests(unittest.IsolatedAsyncioTestCase):
    """覆盖进度记录器、尾流截断与 `/ui-design-generation/run` watch 流。"""

    def test_ring_tail_buffer_trims_head_and_resets_round_counters_on_new_call(self) -> None:
        """超长思考或代码流仅保留尾部窗口，新修复轮次重置计数并插入分隔线。"""
        tracker = UiDesignLiveProgress()
        tracker.set_stage("generating", "正在生成设计稿首稿", attempt=1, max_attempts=4, new_call=True)
        tracker.append_chunk(
            AIMessageChunk(
                content=[
                    {"type": "thinking", "thinking": "T" * (MAX_THINKING_TAIL_CHARS + 50)},
                    {"type": "text", "text": "C" * (MAX_OUTPUT_TAIL_CHARS + 80)},
                ]
            )
        )
        first = tracker.snapshot()
        self.assertEqual(first["stage"], "generating")
        self.assertEqual(first["attempt"], 1)
        self.assertEqual(first["maxAttempts"], 4)
        self.assertEqual(first["thinkingChars"], MAX_THINKING_TAIL_CHARS + 50)
        self.assertEqual(first["outputChars"], MAX_OUTPUT_TAIL_CHARS + 80)
        self.assertEqual(len(first["thinkingTail"]), MAX_THINKING_TAIL_CHARS)
        self.assertEqual(len(first["outputTail"]), MAX_OUTPUT_TAIL_CHARS)
        self.assertTrue(first["truncatedThinking"])
        self.assertTrue(first["truncatedOutput"])
        self.assertEqual(first["streamKind"], "output")

        # 进入第 1 轮局部补丁修复：本轮字符数归零，尾流追加阶段分隔线。
        tracker.set_stage(
            "repairing",
            "正在局部补丁修复（第 1 轮）",
            attempt=2,
            max_attempts=4,
            repair_mode="patch",
            issue_summary=summarize_validation_issue("边界校验失败：\n- 缺少 action a1\n- 缺少 info i1"),
            new_call=True,
        )
        tracker.append_chunk(AIMessageChunk(content='{"edits":[]}'))
        second = tracker.snapshot()
        self.assertEqual(second["stage"], "repairing")
        self.assertEqual(second["repairMode"], "patch")
        self.assertEqual(second["outputChars"], len('{"edits":[]}'))
        self.assertIn("发现 2 处校验问题", second["issueSummary"])
        self.assertIn("── 正在局部补丁修复（第 1 轮） ──", second["outputTail"])
        self.assertTrue(second["outputTail"].endswith('{"edits":[]}'))

    async def test_watch_action_streams_live_progress_and_settles_with_full_ag_ui_lifecycle(self) -> None:
        """`/ui-design-generation/run` watch 在任务运行期间持续推送阶段与尾流，完成后正常收口。"""
        caps = ui_design_generation_capabilities()
        self.assertIn("watch", caps["actions"])
        self.assertEqual(caps["liveProgressField"], "liveProgress")

        with tempfile.TemporaryDirectory() as folder:
            workspace = str(Path(folder).resolve())
            project_dir = str(Path(workspace) / ".devagentstudio" / "ui-design")
            pool = UiDesignGenerationPool(concurrency=1)
            started_gate = threading.Event()
            release_gate = threading.Event()

            def fake_generate(task: UiDesignGenerationTask, *, should_cancel=lambda: False):
                """模拟工作线程更新阶段、吐出思考与代码片段，等待观测后再完成。"""
                record_ui_design_stage("generating", "正在生成设计稿首稿", attempt=1, max_attempts=3, new_call=True)
                record_ui_design_chunk(
                    AIMessageChunk(
                        content=[
                            {"type": "thinking", "thinking": "规划筛选栏与表格布局"},
                            {"type": "text", "text": "export default function Orders() { return <div /> }"},
                        ]
                    )
                )
                started_gate.set()
                release_gate.wait(timeout=5.0)
                record_ui_design_stage("validating", "正在校验语法与产品边界")
                return {
                    "pageId": task.page_id,
                    "name": "订单页",
                    "page_key": task.page_key,
                    "status": "confirmed",
                    "code": "export default function Orders() { return <div /> }",
                }

            task = UiDesignGenerationTask(
                workspace=workspace,
                project_id="app",
                project_dir=project_dir,
                page_id="orders",
                spec_page={"pageId": "orders", "name": "订单页"},
                page_key="Orders",
                action="regenerate",
            )
            with patch("app.services.ui_design_generation_pool.generate_page_entry", side_effect=fake_generate), \
                 patch("app.protocols.ui_design_generation.get_ui_design_generation_pool", return_value=pool), \
                 patch("app.services.ui_design_generation_control._WATCH_POLL_INTERVAL_SECONDS", 0.05):
                await pool.submit([task])
                await asyncio.to_thread(started_gate.wait, 5.0)

                raw_frames: list[str] = []

                async def consume_watch() -> None:
                    """消费 AG-UI watch 流并在收到首帧活跃输出后放行后台任务完成。"""
                    payload = {
                        "forwardedProps": {
                            "uiDesignGeneration": {
                                "action": "watch",
                                "workspaceRoot": workspace,
                                "pageId": "orders",
                            }
                        }
                    }
                    async for frame in build_ui_design_generation_stream(payload=payload):
                        raw_frames.append(frame)
                        if '"outputTail"' in frame and not release_gate.is_set():
                            release_gate.set()

                await asyncio.wait_for(consume_watch(), timeout=5.0)
                events = _decode_sse(raw_frames)
                event_types = [ev.get("type") for ev in events]
                self.assertEqual(event_types[0], "RUN_STARTED")
                self.assertEqual(event_types[-1], "RUN_FINISHED")

                custom_values = [
                    ev["value"] for ev in events
                    if ev.get("type") == "CUSTOM" and ev.get("name") == "ui-design-generation"
                ]
                in_progress = [val for val in custom_values if val.get("status") == "in_progress"]
                completed = [val for val in custom_values if val.get("status") == "completed"]
                self.assertTrue(in_progress, "watch 期间应推送至少一帧 in_progress 实时快照")
                self.assertTrue(completed, "任务落定后应推送最终 completed 回执")
                live = in_progress[0]["liveProgress"]
                self.assertEqual(live["stage"], "generating")
                self.assertEqual(live["stageLabel"], "正在生成设计稿首稿")
                self.assertIn("规划筛选栏与表格布局", live["thinkingTail"])
                self.assertIn("export default function Orders", live["outputTail"])
                self.assertEqual(completed[-1]["taskState"], "settled")
                self.assertEqual(completed[-1]["pageStatus"], "confirmed")

                # 清理常驻 worker task，避免事件循环退出警告。
                for worker in pool._workers:
                    worker.cancel()
                await asyncio.gather(*pool._workers, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()

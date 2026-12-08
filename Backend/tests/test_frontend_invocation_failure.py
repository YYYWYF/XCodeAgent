"""验证前端 Build 的终态分类、真实完成保护和文件差异保留。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.agents.invocation_result import AgentInvocationResult
from app.services.build_result_coordinator import create_agent_task_results
from app.services.build_scheduler import attribute_task_file_changes, classify_task_result
from app.workspace.code_changes import capture_workspace_changes, snapshot_workspace


class FrontendInvocationFailureTests(unittest.TestCase):
    """分类使用确定信号，不根据猜测预算、模型自述或默认空列表下结论。"""

    def reports(self, result, completed=None):
        """在当前结构化入口执行两个任务的结果协调。"""
        return create_agent_task_results(
            [{"id": "A", "owner": "frontend"}, {"id": "B", "owner": "frontend"}],
            result.text, require_structured=True, strict_schema=True,
            invocation_result=result, completed_reports=completed,
        )

    def test_failure_priority_and_no_budget_inference(self):
        """length 优先于损坏 JSON，空响应和预算相等不能推断截断。"""
        cases = [
            (AgentInvocationResult(finish_reason="length"), "model_output_truncated"),
            (AgentInvocationResult(text='{"task_results":[', finish_reason="length"), "model_output_truncated"),
            (AgentInvocationResult(stop_reason="max_tokens"), "model_output_truncated"),
            (AgentInvocationResult(finish_reason="stop"), "empty_agent_response"),
            (AgentInvocationResult(usage={"completion_tokens": 32768}), "empty_agent_response"),
            (AgentInvocationResult(text='{"task_results":[', finish_reason="stop"), "invalid_structured_response"),
            (AgentInvocationResult(text='{"task_results":[{"status":"completed"}]}'), "runner_protocol_error"),
            (AgentInvocationResult(invocation_error="model_timeout"), "model_timeout"),
            (AgentInvocationResult(invocation_error="model_invocation_error"), "model_invocation_error"),
        ]
        for result, category in cases:
            with self.subTest(category=category, result=result):
                reports = self.reports(result)
                self.assertEqual([item["failure_category"] for item in reports], [category, category])
                self.assertTrue(all(item["status"] == "failed" for item in reports))

    def test_valid_stop_and_formal_partial_completion(self):
        """完整报告沿原规则解析；截断只能保留平台的正式成功回执。"""
        normal = AgentInvocationResult(text=json.dumps({"task_results": [
            {"task_id": identity, "status": "completed", "summary": "done"} for identity in ("A", "B")
        ]}), finish_reason="stop")
        self.assertEqual([item["status"] for item in self.reports(normal)], ["completed", "completed"])
        for status in ("completed", "already_satisfied"):
            formal = {"A": {"task_id": "A", "status": status, "summary": "正式完成"}}
            reports = self.reports(AgentInvocationResult(text=normal.text, finish_reason="length"), formal)
            self.assertEqual([item["status"] for item in reports], [status, "failed"])
            self.assertEqual(reports[1]["failure_category"], "model_output_truncated")
            self.assertEqual(classify_task_result(reports[1])["action"], "retry")

    def test_failed_task_keeps_real_diff_and_unknown_is_explicit(self):
        """失败前写入的文件必须留在平台 diff 中，不能因为报告失败而丢弃。"""
        with TemporaryDirectory() as folder:
            target = Path(folder) / "page.tsx"
            def action():
                """模拟写入后模型截断，仍返回原结构化任务失败。"""
                target.write_text("export default () => null;\n", encoding="utf-8")
                return self.reports(AgentInvocationResult(finish_reason="length"))
            captured = capture_workspace_changes(workspace=folder, source_tool="frontend", action=action)
            self.assertTrue(captured.snapshots_verified)
            reports = captured.value
            for report in reports:
                report["failure_detail"] = {"execution": {"current_step": 2, "code_changes_verified": captured.snapshots_verified}}
            tasks = [{"id": "A", "owner": "frontend", "target_files": ["page.tsx"]},
                     {"id": "B", "owner": "frontend", "target_files": ["other.tsx"]}]
            attributed = attribute_task_file_changes(results=reports, code_change_set=captured.code_change_set, tasks=tasks)
            self.assertEqual(attributed[0]["changed_files"], ["page.tsx"])
            self.assertEqual(attributed[1]["changed_files"], [])
            self.assertEqual(attributed[0]["failure_detail"]["execution"]["changed_files"], ["page.tsx"])
            self.assertEqual(attributed[1]["failure_detail"]["execution"]["changed_files"], [])
            reports[0]["failure_detail"]["execution"]["code_changes_verified"] = False
            unknown = attribute_task_file_changes(results=reports[:1], code_change_set=None, tasks=tasks)[0]
            self.assertIsNone(unknown["failure_detail"]["execution"]["changed_files"])

    def test_no_changes_requires_complete_snapshots(self):
        """真实空 diff 可确认无修改；读取失败的快照只能标记未知。"""
        with TemporaryDirectory() as folder:
            captured = capture_workspace_changes(workspace=folder, source_tool="frontend", action=lambda: None)
            self.assertIsNone(captured.code_change_set)
            self.assertTrue(captured.snapshots_verified)
            (Path(folder) / "unreadable.ts").write_text("x", encoding="utf-8")
            with patch.object(Path, "read_bytes", side_effect=PermissionError("denied")):
                self.assertFalse(snapshot_workspace(folder).complete)

    def test_scheduler_keeps_retry_and_verified_step_for_new_model_failures(self):
        """经真实调度器验证新分类仍等待原任务重试，AG-UI 切片保留正式步骤与真实空 diff。"""
        from app.graph.subgraphs.build import run_build_scheduler
        from app.services.build_task_planner import replace_build_task_plan_tasks
        from tests.test_build_subgraph_scheduler import _ready_build_state

        for category in ("model_output_truncated", "empty_agent_response", "model_timeout", "model_invocation_error"):
            with self.subTest(category=category), TemporaryDirectory() as folder:
                task = {"id": "A", "owner": "frontend", "status": "pending", "dependencies": [],
                        "target_files": ["frontend/src/pages/Example/index.tsx"]}
                state = _ready_build_state(folder, {
                    "workspace": folder, "project_plan": {"version": "1.0.0"},
                    "build_execution_scope": {"type": "application", "targetId": "application"},
                    "build_task_plan": replace_build_task_plan_tasks({
                        "schema_version": "build-dag.v4",
                        "build_units": {"application:root": {"id": "application:root", "kind": "application", "task_ids": ["A"]}},
                        "unit_graph": {"nodes": ["application:root"], "edges": []},
                    }, [task]), "tasks": [task],
                })
                report = {"task_id": "A", "owner": "frontend", "status": "failed", "failure_category": category,
                          "failure_reason": "任务未完成", "changed_files": [],
                          "failure_detail": {"execution": {"current_step": 1, "code_changes_verified": False}}}
                with patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", return_value=[report]):
                    result = run_build_scheduler(state)
                self.assertEqual(result["status"], "requires_user_input")
                self.assertEqual(result["build_summary"]["status"], "awaiting_task_retry")
                actual = result["build_execution_slice"]["tasks"][0]
                self.assertEqual(actual["failure_category"], category)
                execution = actual["failure_detail"]["execution"]
                self.assertEqual(execution["current_step"], 1)
                self.assertTrue(execution["code_changes_verified"])
                self.assertEqual(execution["changed_files"], [])

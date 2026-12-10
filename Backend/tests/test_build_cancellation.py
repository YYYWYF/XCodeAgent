"""验证主动停止只保存真实成果，新 Run 从业务文件继续且不要求 checkpoint。"""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.graph.subgraphs.build import _execute_deterministic_task, run_build_scheduler
from app.graph.workflow import route_build_result
from app.services.build_task_planner import replace_build_task_plan_tasks
from app.services.model_request_cancellation import _check_cancelled
from app.services.run_workers import bind_run_workers
from app.services.workspace_process_registry import workspace_process_registry
from app.workspace.task_documents import load_build_execution_record
from tests.test_build_subgraph_scheduler import _ready_build_state, _write_workspace_file


class BuildCancellationTests(unittest.TestCase):
    """使用真实取消登记、调度器、文件差异和业务执行记录，只替换模型与收尾。"""

    def entry(self, workspace, run_id, tasks):
        """落盘当前已确认计划，完全不建立 Graph 或聊天执行现场。"""
        return _ready_build_state(workspace, {
            "workspace": workspace, "project_plan": {"version": "1.0.0"},
            "build_execution_scope": {"type": "application", "targetId": "application"},
            "build_task_plan": replace_build_task_plan_tasks({
                "schema_version": "build-dag.v4",
                "build_units": {"application:root": {"id": "application:root", "kind": "application",
                                                        "task_ids": [task["id"] for task in tasks]}},
                "unit_graph": {"nodes": ["application:root"], "edges": []},
            }, tasks),
            "active_run_id": run_id, "active_thread_id": f"thread-{run_id}",
        })

    def tasks(self, dependencies):
        """用显式文件范围构造真正可以核验完成的任务。"""
        return [{"id": name, "owner": "frontend" if name == "C" else "backend", "status": "pending",
                 "dependencies": deps, "change_scope": [{"operation": "add", "path": f"backend/app/{name}.py"}]}
                for name, deps in dependencies.items()]

    def test_stop_preserves_completed_and_partial_files_then_new_run_continues(self):
        """并行任务被中止后回到 pending，跨线程的新执行只做剩余项并核实原文件。"""
        run_id = f"stop-{uuid4()}"
        barrier = threading.Barrier(2)
        calls = []
        tasks = self.tasks({"A": [], "B": ["A"], "C": ["A"], "D": ["B", "C"]})

        def stopped_runner(**kwargs):
            """模拟 A 成功、B/C 已写入部分源码时收到真实模型读取取消信号。"""
            task = kwargs["tasks"][0]
            calls.append(task["id"])
            _write_workspace_file(kwargs["workspace"], task["change_scope"][0]["path"])
            if task["id"] in {"B", "C"}:
                barrier.wait(timeout=5)
                workspace_process_registry.cancel_run(run_id)
                _check_cancelled(run_id)
            return [{"task_id": task["id"], "owner": task["owner"], "status": "completed"}]

        with tempfile.TemporaryDirectory(prefix="停止继续 工作区 ") as workspace:
            entry = self.entry(workspace, run_id, tasks)
            with (
                bind_run_workers(run_id, workspace),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=stopped_runner),
                patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", side_effect=stopped_runner),
                patch("app.graph.subgraphs.build._finalize_build") as finalize,
            ):
                stopped = run_build_scheduler(entry)
            self.assertEqual(set(calls), {"A", "B", "C"})
            self.assertEqual({task["id"]: task["status"] for task in stopped["tasks"]},
                             {"A": "completed", "B": "pending", "C": "pending", "D": "pending"})
            self.assertEqual(stopped["build_summary"]["status"], "paused")
            self.assertEqual(stopped["build_summary"]["failed"], 0)
            self.assertNotIn("finalization_error", stopped["build_summary"])
            self.assertEqual(stopped["error"], "")
            self.assertEqual(route_build_result(stopped), "await_user_input")
            self.assertEqual([item["task_id"] for item in stopped["build_results"]], ["A"])
            finalize.assert_not_called()
            changed_paths = {item["path"] for item in stopped["code_changes"]["files"]}
            self.assertTrue({"backend/app/B.py", "backend/app/C.py"} <= changed_paths)
            record = load_build_execution_record(entry, run_id)
            self.assertEqual(record["progress"]["build_summary"]["status"], "paused")
            self.assertEqual({task["id"]: task["status"] for task in record["progress"]["tasks"]},
                             {"A": "completed", "B": "pending", "C": "pending", "D": "pending"})

            calls.clear()

            def continue_runner(**kwargs):
                """新执行读取当前文件，已完成 A 不重跑，部分源码不丢失。"""
                task = kwargs["tasks"][0]
                calls.append(task["id"])
                if task["id"] in {"B", "C"}:
                    self.assertTrue((Path(workspace) / task["change_scope"][0]["path"]).is_file())
                _write_workspace_file(workspace, task["change_scope"][0]["path"])
                return [{"task_id": task["id"], "owner": task["owner"], "status": "completed"}]

            child = {**entry, "active_run_id": f"next-{uuid4()}", "active_thread_id": "new-independent-thread",
                     "retry_source_run_id": run_id}
            with (
                bind_run_workers(child["active_run_id"], workspace),
                patch("app.graph.nodes.workspace_inspection.get_code_graph_manager", return_value=None),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=continue_runner),
                patch("app.graph.subgraphs.build.generate_frontend_with_deep_agent", side_effect=continue_runner),
                patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)),
            ):
                continued = run_build_scheduler(child)
            self.assertEqual(set(calls), {"B", "C", "D"})
            self.assertEqual(continued["build_summary"]["status"], "completed", continued.get("error"))
            self.assertFalse((Path(workspace) / ".devagentstudio/checkpoints").exists())

    def test_stop_does_not_erase_real_failure_even_with_same_error_text(self):
        """同时取消不能吞掉普通异常，错误文字包含停止也不能被当作取消凭据。"""
        run_id = f"mixed-{uuid4()}"
        barrier = threading.Barrier(2)
        tasks = self.tasks({"F": [], "S": []})

        def runner(**kwargs):
            """让真实异常与平台取消并发发生，验证仍保留前者。"""
            task = kwargs["tasks"][0]
            barrier.wait(timeout=5)
            workspace_process_registry.cancel_run(run_id)
            if task["id"] == "F":
                raise RuntimeError("当前运行已停止")
            _check_cancelled(run_id)

        with tempfile.TemporaryDirectory() as workspace:
            entry = self.entry(workspace, run_id, tasks)
            with (
                bind_run_workers(run_id, workspace),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=runner),
                patch("app.graph.subgraphs.build._finalize_build") as finalize,
            ):
                result = run_build_scheduler(entry)
            self.assertEqual({task["id"]: task["status"] for task in result["tasks"]},
                             {"F": "failed", "S": "pending"})
            self.assertEqual(result["build_summary"]["failed"], 1)
            self.assertEqual(result["build_results"][0]["failure_category"], "runner_crash")
            self.assertNotIn("finalization_error", result["build_summary"])
            finalize.assert_not_called()

    def test_deterministic_stop_also_keeps_real_file_changes(self):
        """平台执行器中途被停止时，同样保留已写文件且不生成失败结果。"""
        run_id = f"deterministic-stop-{uuid4()}"
        task = self.tasks({"A": []})[0]

        def executor(current_task, context):
            """写入一部分文件后响应明确的停止信号。"""
            _write_workspace_file(context["workspace"], current_task["change_scope"][0]["path"])
            workspace_process_registry.cancel_run(run_id)
            _check_cancelled(run_id)

        with tempfile.TemporaryDirectory() as workspace, patch(
            "app.graph.subgraphs.build.resolve_platform_task_executor", return_value=executor
        ):
            results, changes = _execute_deterministic_task({"workspace": workspace}, task, "test-executor")
            self.assertEqual(results, [])
            self.assertEqual(changes["files"][0]["path"], "backend/app/A.py")
            self.assertTrue((Path(workspace) / "backend/app/A.py").is_file())

    def test_stop_after_last_task_defers_finalization_until_file_based_continue(self):
        """任务全部成功时停止也不提前进入测试，新 Run 仅补做 Build 收尾。"""
        run_id = f"stop-before-finalization-{uuid4()}"

        def runner(**kwargs):
            """返回真实完成结果，同时模拟用户恰好在最后任务结束时停止。"""
            _write_workspace_file(kwargs["workspace"], "backend/app/A.py")
            workspace_process_registry.cancel_run(run_id)
            return [{"task_id": "A", "owner": "backend", "status": "completed"}]

        with tempfile.TemporaryDirectory() as workspace:
            entry = self.entry(workspace, run_id, self.tasks({"A": []}))
            with (
                bind_run_workers(run_id, workspace),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=runner),
                patch("app.graph.subgraphs.build._finalize_build") as finalize,
            ):
                result = run_build_scheduler(entry)
            self.assertEqual(result["tasks"][0]["status"], "completed")
            self.assertEqual(result["build_summary"]["status"], "paused")
            self.assertEqual(route_build_result(result), "await_user_input")
            finalize.assert_not_called()
            with (
                patch("app.graph.nodes.workspace_inspection.get_code_graph_manager", return_value=None),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent") as owner,
                patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)) as finalize,
            ):
                continued = run_build_scheduler({**entry, "active_run_id": f"next-{uuid4()}",
                    "active_thread_id": "next-independent-thread", "retry_source_run_id": run_id})
            owner.assert_not_called()
            finalize.assert_called_once()
            self.assertEqual(continued["build_summary"]["status"], "completed")


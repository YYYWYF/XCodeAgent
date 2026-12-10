"""文件入口重试必须准备完整工作区上下文，不能只恢复任务执行进度。"""

import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from app.agents.data_source.workspace_context import backend_workspace_context
from app.graph.subgraphs.build import _bound_build_task_plan_for_build, run_build_scheduler
from app.services.build_task_planner import replace_build_task_plan_tasks, tasks_from_build_task_plan
from app.workspace.task_documents import write_build_execution_record
from tests.test_build_subgraph_scheduler import _ready_build_state, _write_workspace_file


class TaskRetryWorkspaceContextTests(unittest.TestCase):
    """真实扫描和调度，仅替换外部模型及 Build 收尾。"""

    def run_retry(self, selected, *, retained_snapshot=False, backend_name="backend"):
        """构造已完成 A、失败 B/C 及下游 D，检查真正派发给 Agent 的目录资料。"""
        calls = []
        scope = {"type": "application", "targetId": "application"}
        tasks = [{"id": name, "owner": "backend", "status": "pending",
                  "dependencies": ["B", "C"] if name == "D" else [],
                  "change_scope": [{"operation": "add", "path": f"{backend_name}/app/{name}.py"}]}
                 for name in ("A", "B", "C", "D")]

        def runner(**kwargs):
            """使用真实后端目录校验，缺上下文时像生产 Agent 一样拒绝执行。"""
            context = backend_workspace_context(kwargs.get("workspace_snapshot"))
            self.assertEqual(context["backend_working_directory"], f"/{backend_name}")
            calls.extend(task["id"] for task in kwargs["tasks"])
            for task in kwargs["tasks"]:
                _write_workspace_file(kwargs["workspace"], task["change_scope"][0]["path"])
            return [{"task_id": task["id"], "owner": "backend", "status": "completed"}
                    for task in kwargs["tasks"]]

        with tempfile.TemporaryDirectory(prefix="retry-工作区 ") as workspace:
            _write_workspace_file(workspace, f"{backend_name}/app/A.py")
            entry = _ready_build_state(workspace, {
                "workspace": workspace, "project_plan": {"version": "1.0.0"},
                "build_execution_scope": scope,
                "build_task_plan": replace_build_task_plan_tasks({
                    "schema_version": "build-dag.v4",
                    "build_units": {"application:root": {"id": "application:root", "kind": "application",
                                                        "task_ids": ["A", "B", "C", "D"]}},
                    "unit_graph": {"nodes": ["application:root"], "edges": []},
                }, tasks),
                "active_run_id": "run-child", "active_thread_id": "thread-child",
                "retry_source_run_id": "run-source", "build_retry_task_ids": selected,
            })
            _, binding, errors = _bound_build_task_plan_for_build(entry)
            self.assertEqual(errors, [])
            formal = tasks_from_build_task_plan(entry["build_task_plan"])
            progress = {**binding, "active_run_id": "run-source", "build_execution_scope": scope,
                        "tasks": [{**task, "status": "completed" if task["id"] == "A"
                                   else "pending" if task["id"] == "D" else "failed"}
                                  for task in formal],
                        "build_results": [
                            {"task_id": name, "owner": "backend", "status": "completed" if name == "A" else "failed",
                             **({"failure_category": "runner_protocol_error"} if name != "A" else {})}
                            for name in ("A", "B", "C")]}
            write_build_execution_record(entry, {
                "execution_run_id": "run-source", "thread_id": "thread-source",
                "build_execution_scope": scope, **binding, "progress": progress,
                "progress_source_run_id": "run-source", "execution_stage": "finalized",
            })
            if retained_snapshot:
                # 原会话已有有效资料时继续沿用，不能无故重扫。
                entry["workspace_snapshot"] = {"backend": {"dir_structure": f"└── {backend_name}/"}}
            with (
                patch("app.graph.nodes.workspace_inspection.get_code_graph_manager", return_value=None),
                patch("app.graph.subgraphs.build.generate_data_sources_with_deep_agent", side_effect=runner),
                patch("app.graph.subgraphs.build._finalize_build", return_value=({}, {}, None, [], None)),
                patch("app.graph.subgraphs.build.refresh_build_workspace",
                      side_effect=AssertionError("已有上下文不能重扫")) if retained_snapshot else nullcontext(),
            ):
                result = run_build_scheduler(entry)
            self.assertNotIn("A", calls)
            self.assertEqual(next(task for task in result["tasks"] if task["id"] == "A")["status"], "completed")
            self.assertEqual(set(result["build_summary"]["retry_task_ids"]), set(selected))
            return calls, result

    def test_single_retry_initializes_missing_workspace_context(self):
        """新单项入口只执行 B，拿到真实目录资料并保留另一个失败任务。"""
        calls, result = self.run_retry(["B"])
        self.assertEqual(calls, ["B"])
        statuses = {task["id"]: task["status"] for task in result["tasks"]}
        self.assertEqual(statuses, {"A": "completed", "B": "completed", "C": "failed", "D": "pending"})

    def test_bulk_retry_initializes_context_and_releases_downstream(self):
        """批量重试两个失败任务，成功后执行下游且不会重跑已完成任务。"""
        calls, result = self.run_retry(["B", "C"])
        self.assertEqual(set(calls), {"B", "C", "D"})
        self.assertEqual(result["build_summary"]["status"], "completed")
        self.assertTrue(result["workspace_snapshot_path"])

    def test_existing_retry_context_is_retained(self):
        """保留原入口目录上下文，不增加扫描，大小写目录均遵循现有合同。"""
        for backend_name in ("backend", "Backend"):
            with self.subTest(backend_name=backend_name):
                calls, result = self.run_retry(["B", "C"], retained_snapshot=True, backend_name=backend_name)
                self.assertEqual(set(calls), {"B", "C", "D"})
                self.assertEqual(result["build_summary"]["status"], "completed")

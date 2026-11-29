from __future__ import annotations

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.domain.application_lifecycle import (
    ApplicationLifecycleStage,
    ApplicationLifecycleStatus,
    PendingInteractionType,
    WorkbenchExecutionStatus,
)
from app.services.application_lifecycle import (
    complete_workbench_execution,
    ApplicationLifecycleConflictError,
    ApplicationLifecycleCorruptedError,
    create_application_lifecycle,
    end_workbench_execution,
    application_lifecycle_path,
    load_application_lifecycle,
    start_workbench_execution,
    stop_workbench_execution,
    update_workbench_execution,
    write_application_lifecycle,
)


class ApplicationLifecycleTests(unittest.TestCase):
    """验证生命周期 schema、状态机和原子写入规则。"""

    def test_lifecycle_uses_application_lifecycle_file_name(self) -> None:
        """生命周期持久化应使用与应用配置文件清晰区分的新文件名。"""

        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                application_lifecycle_path(directory).name,
                "application-lifecycle.json",
            )


    def test_new_application_snapshot_has_no_entity_development_handoff(self) -> None:
        """新应用真实写盘和重读均不产生旧实体开发续接登记表。"""

        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(
                application_id="new-application", application_name="新应用",

            )
            write_application_lifecycle(directory, state, expected_revision=0)
            payload = json.loads(application_lifecycle_path(directory).read_text(encoding="utf-8"))
            self.assertNotIn("developmentContinuations", payload)
            loaded = load_application_lifecycle(directory)
            self.assertEqual(loaded.application.id, "new-application")
            self.assertNotIn('initialization', loaded.model_dump(by_alias=True))
            self.assertEqual(loaded.active_executions, {})




    def test_atomic_write_interruption_preserves_previous_file(self) -> None:
        """原子替换前失败时应保留上一版完整状态。"""

        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(application_id="app-1", application_name="任务中心")
            write_application_lifecycle(directory, state)
            original = application_lifecycle_path(directory).read_text(encoding="utf-8")
            updated = state.model_copy(update={"revision": state.revision + 1})
            with patch("app.services.application_lifecycle.os.replace", side_effect=OSError("interrupted")):
                with self.assertRaisesRegex(OSError, "interrupted"):
                    write_application_lifecycle(directory, updated)

            self.assertEqual(application_lifecycle_path(directory).read_text(encoding="utf-8"), original)

    def test_corrupt_snapshot_fails_explicitly(self) -> None:
        """损坏的生命周期快照不得被静默当作缺失状态。"""

        with tempfile.TemporaryDirectory() as directory:
            path = application_lifecycle_path(directory)
            path.parent.mkdir(parents=True)
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ApplicationLifecycleCorruptedError):
                load_application_lifecycle(directory)

    def test_revision_compare_and_swap_rejects_lost_update(self) -> None:
        """并发写入必须通过 expected_revision 防止覆盖新状态。"""

        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(application_id="app-1", application_name="任务中心")
            write_application_lifecycle(directory, state)
            updated = state.model_copy(update={"revision": state.revision + 1})
            with self.assertRaises(ApplicationLifecycleConflictError):
                write_application_lifecycle(directory, updated, expected_revision=99)

    def test_concurrent_compare_and_swap_allows_only_one_writer(self) -> None:
        """同一 revision 的并发事务只能有一个完成，另一个必须冲突。"""

        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(application_id="app-1", application_name="任务中心")
            write_application_lifecycle(directory, state)
            updated = state.model_copy(update={"revision": state.revision + 1})

            def write_once() -> str:
                """执行一次共享 revision 的 CAS 写入并返回结果分类。"""

                try:
                    write_application_lifecycle(directory, updated, expected_revision=state.revision)
                    return "written"
                except ApplicationLifecycleConflictError:
                    return "conflict"

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda _index: write_once(), range(2)))

            self.assertEqual(sorted(results), ["conflict", "written"])



    def test_current_snapshot_loads_with_workbench_defaults(self) -> None:
        """当前初始化快照应获得空的工作台字段默认值且不包含 delivery。"""

        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",
            )
            payload = state.model_dump(mode="json", by_alias=True)
            payload.pop("activeExecutions", None)
            payload.pop("resourceLocks", None)
            path = application_lifecycle_path(directory)
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(payload), encoding="utf-8")

            loaded = load_application_lifecycle(directory)

            assert loaded is not None
            self.assertEqual(loaded.active_executions, {})
            self.assertEqual(loaded.resource_locks.pages, {})
            self.assertNotIn("schemaVersion", loaded.model_dump(mode="json", by_alias=True))
            self.assertNotIn("project", payload)
            self.assertNotIn("delivery", payload)

    def test_legacy_workbench_execution_without_owner_session_id_still_loads(self) -> None:
        """旧生命周期文件缺少 ownerSessionId 时仍可按当前 schema 读取。"""

        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(
                application_id="app-legacy-owner",
                application_name="Legacy owner",
            )
            state = state.model_copy(
                update={

                }
            )
            write_application_lifecycle(directory, state)
            started = start_workbench_execution(
                directory,
                scope="application",
                target_id="application",
                page_id=None,
                thread_id="workflow-thread-legacy",
                run_id="run-legacy",
                phase="build",
                owner_session_id="session-legacy",
            )
            payload = started.model_dump(mode="json", by_alias=True)
            payload["activeExecutions"]["run-legacy"].pop("ownerSessionId", None)
            application_lifecycle_path(directory).write_text(
                json.dumps(payload),
                encoding="utf-8",
            )

            loaded = load_application_lifecycle(directory)

        self.assertIsNotNone(loaded)
        self.assertIsNone(loaded.active_executions["run-legacy"].owner_session_id)

    def test_workbench_entry_does_not_require_lifecycle_planning_stage(self) -> None:
        """没有初始化阶段字段的共享元数据不阻止原有开发入口。"""
        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(application_id="app-1", application_name="任务中心")
            write_application_lifecycle(directory, state)
            running = start_workbench_execution(directory, scope="application", target_id="application",
                page_id=None, thread_id="development-thread", run_id="development-run", phase="build")
            self.assertIn("development-run", running.active_executions)
            self.assertNotIn("initialization", running.model_dump(by_alias=True))

    def test_workbench_execution_stop_end_and_acceptance_are_persisted(self) -> None:
        """计划执行应持久化停止、释放输入锁和页面验收边界。"""

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            plan_path = workspace / ".devagentstudio/plans/technical-plan.json"
            plan_path.parent.mkdir(parents=True)
            plan_path.write_text(
                json.dumps({"artifact_type": "technical-plan", "pages": [{"pageId": "dashboard"}]}),
                encoding="utf-8",
            )
            state = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",
            )
            state = state.model_copy(update={"revision": state.revision + 1})
            state = state.model_copy(update={"revision": state.revision + 1})
            state = state.model_copy(update={"revision": state.revision + 1})
            state = state.model_copy(update={"revision": state.revision + 1})
            state = state.model_copy(update={"revision": state.revision + 1})
            write_application_lifecycle(directory, state)

            running = start_workbench_execution(
                directory,
                scope="page",
                target_id="dashboard",
                page_id="dashboard",
                thread_id="thread-1",
                run_id="run-1",
                phase="build",
            )
            self.assertNotIn('initialization', running.model_dump(by_alias=True))
            self.assertNotIn('initialization', running.model_dump(by_alias=True))
            self.assertEqual(
                running.active_executions["run-1"].status,
                WorkbenchExecutionStatus.RUNNING,
            )

            stopped = stop_workbench_execution(directory, run_id="run-1")
            self.assertEqual(
                stopped.active_executions["run-1"].status,
                WorkbenchExecutionStatus.STOPPED,
            )
            ended = end_workbench_execution(directory, run_id="run-1")
            self.assertEqual(ended.active_executions, {})
            self.assertNotIn('initialization', ended.model_dump(by_alias=True))

            start_workbench_execution(
                directory,
                scope="page",
                target_id="dashboard",
                page_id="dashboard",
                thread_id="thread-2",
                run_id="run-2",
                phase="launch_project",
            )
            update_workbench_execution(
                directory,
                run_id="run-2",
                phase="launch_project",
                status=WorkbenchExecutionStatus.AWAITING_USER,
                pending_type=PendingInteractionType.PAGE_ACCEPTANCE,
            )
            completed = complete_workbench_execution(directory, run_id="run-2")
            self.assertNotIn('initialization', completed.model_dump(by_alias=True))
            self.assertNotIn("delivery", completed.model_dump(mode="json", by_alias=True))

    def test_overlapping_pages_keep_independent_active_executions(self) -> None:
        """页面执行可并存，同一资源键只投影最近一次运行的登记。"""

        with tempfile.TemporaryDirectory() as directory:
            state = create_application_lifecycle(
                application_id="app-1",
                application_name="任务中心",
            )
            state = state.model_copy(
                update={

                }
            )
            write_application_lifecycle(directory, state)

            start_workbench_execution(
                directory,
                scope="page",
                target_id="dashboard",
                page_id="dashboard",
                thread_id="thread-1",
                run_id="run-1",
                phase="build",
            )
            parallel = start_workbench_execution(
                directory,
                scope="page",
                target_id="settings",
                page_id="settings",
                thread_id="thread-2",
                run_id="run-2",
                phase="build",
            )

            self.assertEqual(set(parallel.active_executions), {"run-1", "run-2"})
            overlapping = start_workbench_execution(
                directory,
                scope="page",
                target_id="dashboard",
                page_id="dashboard",
                thread_id="thread-3",
                run_id="run-3",
                phase="build",
            )

            self.assertEqual(
                set(overlapping.active_executions),
                {"run-1", "run-2", "run-3"},
            )
            self.assertEqual(overlapping.resource_locks.pages["dashboard"].run_id, "run-3")


if __name__ == "__main__":
    unittest.main()

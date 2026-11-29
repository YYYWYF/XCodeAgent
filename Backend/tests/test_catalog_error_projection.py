"""验证目录错误只来自当前读取，不能进入协作者共享的生命周期文件。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.domain.development_artifacts import DevelopmentArtifactProgress
from app.protocols.application_lifecycle import build_application_lifecycle_ag_ui_stream
from app.services.application_lifecycle import (
    application_lifecycle_path,
    application_lifecycle_payload,
    create_application_lifecycle,
    load_application_lifecycle,
    write_application_lifecycle,
)
from app.services.development_artifacts import (
    DevelopmentArtifactsIncompleteError,
    refresh_development_artifacts,
    require_test_entry,
    test_entry_gate as read_test_entry_gate,
)


class CatalogErrorProjectionTests(unittest.TestCase):
    """使用真实文档和原有测试入口判断，不调用模型或修改用户工程。"""

    def setUp(self) -> None:
        """建立一个已经完成开发的页面及其当前正式文档。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.plans = self.workspace / ".devagentstudio/plans"
        self.plans.mkdir(parents=True)
        self.technical = {"confirmation_status": "confirmed", "entities": [], "api_contracts": []}
        (self.plans / "product-plan.json").write_text(json.dumps({
            "confirmation_status": "confirmed", "pages": [{"pageId": "one"}],
        }), encoding="utf-8")
        self.technical_path = self.plans / "technical-plan.json"
        self.technical_path.write_text(json.dumps(self.technical), encoding="utf-8")
        self.changes_path = self.workspace / ".devagentstudio/development-change-snapshot.json"
        self.changes = {"schemaVersion": 1, "pages": {"one": "unchanged"}, "endpoints": {}}
        self.changes_path.write_text(json.dumps(self.changes), encoding="utf-8")
        state = create_application_lifecycle(application_id="catalog", application_name="目录测试")
        state.development_artifacts.pages["one"] = DevelopmentArtifactProgress(
            initialDevelopmentStatus="completed", completedAt="2026-11-28T00:00:00Z",
            completedRunId="completed-run", completedThreadId="completed-thread",
        )
        write_application_lifecycle(self.workspace, state)
        self.path = application_lifecycle_path(self.workspace)

    def test_refresh_reads_catalog_once_and_keeps_standalone_diagnostics(self) -> None:
        """正常、缺失及损坏目录刷新均只读一次，错误恢复不改共享文件。"""
        from app.services import development_artifacts

        refresh_development_artifacts(self.workspace)
        before = self.path.read_bytes()
        for content in (json.dumps(self.technical), None, '{broken', json.dumps(self.technical)):
            with self.subTest(content=content):
                if content is None:
                    self.technical_path.unlink()
                else:
                    self.technical_path.write_text(content, encoding='utf-8')
                with patch.object(development_artifacts, '_read_development_catalog',
                        wraps=development_artifacts._read_development_catalog) as reader:
                    refreshed = refresh_development_artifacts(self.workspace)
                self.assertEqual(reader.call_count, 1)
                with patch.object(development_artifacts, '_read_development_catalog',
                        wraps=development_artifacts._read_development_catalog) as reader:
                    standalone = load_application_lifecycle(self.workspace)
                self.assertEqual(reader.call_count, 1)
                self.assertEqual(refreshed.development_artifacts.catalog_error,
                    standalone.development_artifacts.catalog_error)
                self.assertEqual(self.path.read_bytes(), before)

    def test_changed_refresh_persists_without_rereading_catalog(self) -> None:
        """目录确实变化时只读一次再保存，原 revision 递增及完成事实保持不变。"""
        from app.services import development_artifacts

        before = refresh_development_artifacts(self.workspace)
        (self.plans / 'product-plan.json').write_text(json.dumps({
            'confirmation_status': 'confirmed', 'pages': [{'pageId': 'one'}, {'pageId': 'two'}],
        }), encoding='utf-8')
        with patch.object(development_artifacts, '_read_development_catalog',
                wraps=development_artifacts._read_development_catalog) as reader:
            refreshed = refresh_development_artifacts(self.workspace)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(refreshed.revision, before.revision + 1)
        self.assertEqual(refreshed.development_artifacts.pages['one'].initial_development_status, 'completed')
        self.assertEqual(refreshed.development_artifacts.pages['two'].initial_development_status, 'pending')
        self.assertIn('two', json.loads(self.path.read_text())['developmentArtifacts']['pages'])

    def test_write_omits_diagnostic_but_response_keeps_current_error(self) -> None:
        """写盘时排除错误文本，AG-UI 投影仍呈现本次真实读取失败及原有测试禁用原因。"""
        self.technical_path.unlink()
        state = load_application_lifecycle(self.workspace)
        written = write_application_lifecycle(self.workspace, state)
        persisted = json.loads(self.path.read_text())
        self.assertNotIn("catalogError", persisted["developmentArtifacts"])
        self.assertNotIn("catalog_error", persisted["developmentArtifacts"])
        self.assertNotIn("catalogError", written.development_artifacts.model_dump(by_alias=True))
        payload = application_lifecycle_payload(written)
        error = payload["developmentArtifacts"]["catalogError"]
        self.assertIn("technical-plan.json", error)
        self.assertEqual(payload["testEntryGate"]["reason"], error)
        self.assertFalse(payload["testEntryGate"]["allowed"])

    def test_reads_follow_files_without_writing_or_losing_completed_facts(self) -> None:
        """文档缺失与恢复立即改变原有入口结果，读取本身不修改共享文件或 revision。"""
        before = self.path.read_bytes()
        self.assertTrue(read_test_entry_gate(load_application_lifecycle(self.workspace)).allowed)
        self.technical_path.unlink()
        unavailable = load_application_lifecycle(self.workspace)
        self.assertFalse(read_test_entry_gate(unavailable).allowed)
        self.assertEqual(unavailable.development_artifacts.pages["one"].initial_development_status, "completed")
        with self.assertRaises(DevelopmentArtifactsIncompleteError):
            require_test_entry(self.workspace)
        self.assertEqual(self.path.read_bytes(), before)
        self.technical_path.write_text(json.dumps(self.technical), encoding="utf-8")
        restored = load_application_lifecycle(self.workspace)
        self.assertIsNone(restored.development_artifacts.catalog_error)
        self.assertTrue(read_test_entry_gate(require_test_entry(self.workspace)).allowed)
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_change_snapshot_is_a_read_only_diagnostic(self) -> None:
        """既有快照缺失判断保持不变，错误出现与消失都不制造 lifecycle 写入。"""
        before = self.path.read_bytes()
        self.changes_path.unlink()
        state = refresh_development_artifacts(self.workspace)
        self.assertIn("缺少本轮变更快照", state.development_artifacts.catalog_error)
        self.assertFalse(read_test_entry_gate(state).allowed)
        self.assertEqual(self.path.read_bytes(), before)
        self.changes_path.write_text(json.dumps(self.changes), encoding="utf-8")
        self.assertTrue(read_test_entry_gate(load_application_lifecycle(self.workspace)).allowed)
        self.assertEqual(self.path.read_bytes(), before)

    def test_summary_ag_ui_projects_diagnostic_without_persisting_it(self) -> None:
        """轻量读取也返回当次目录错误，并保留标准 AG-UI 生命周期。"""
        self.technical_path.unlink()
        before = self.path.read_bytes()

        async def collect() -> list[dict]:
            """收集已有只读动作的 AG-UI 帧，不触发执行恢复或生成。"""
            frames = [frame async for frame in build_application_lifecycle_ag_ui_stream(payload={
                "threadId": "catalog-reader", "runId": "catalog-read",
                "forwardedProps": {"applicationLifecycle": {
                    "action": "get", "workspaceRoot": str(self.workspace), "includeRecovery": False,
                }},
            })]
            return [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]

        events = asyncio.run(collect())
        snapshots = [event for event in events if event["type"] == "STATE_SNAPSHOT"]
        self.assertTrue(snapshots)
        self.assertIn("technical-plan.json", json.dumps(snapshots, ensure_ascii=False))
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertEqual(self.path.read_bytes(), before)

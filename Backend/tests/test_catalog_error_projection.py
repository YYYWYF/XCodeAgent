"""验证目录错误只来自当前读取，不能进入协作者共享的生命周期文件。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# 与后端入口保持相同的初始化顺序，避免单独运行协议用例时循环导入。
import app.graph  # noqa: F401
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
from app.services.product_plan import requirement_spec_sha256
from app.workspace.legacy_planning import PLAN, SPEC
from app.workspace.prd_documents import PRD, PRODUCT, read_prd
from app.workspace.technical_plan_documents import read_technical
from tests.deletion_workspace import write_product, write_technical


class CatalogErrorProjectionTests(unittest.TestCase):
    """使用真实文档和原有测试入口判断，不调用模型或修改用户工程。"""

    def setUp(self) -> None:
        """建立一个已经完成开发的页面及其当前正式文档。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.plans = self.workspace / ".devagentstudio/plans"
        self.plans.mkdir(parents=True)
        write_product(self.workspace, {"one": "第一页"})
        write_technical(self.workspace, {"confirmation_status": "confirmed", "entities": [], "api_contracts": []})
        self.technical_path = self.plans / "technical-plan.json"
        self.technical = json.loads(self.technical_path.read_bytes())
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
        write_product(self.workspace, {"one": "第一页", "two": "第二页"})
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
        """新版规划仍要求快照，错误出现与消失都不制造 lifecycle 写入。"""
        before = self.path.read_bytes()
        self.changes_path.unlink()
        state = refresh_development_artifacts(self.workspace)
        self.assertIn("缺少本轮变更快照", state.development_artifacts.catalog_error)
        self.assertFalse(read_test_entry_gate(state).allowed)
        self.assertEqual(self.path.read_bytes(), before)
        self.changes_path.write_text(json.dumps(self.changes), encoding="utf-8")
        self.assertTrue(read_test_entry_gate(load_application_lifecycle(self.workspace)).allowed)
        self.assertEqual(self.path.read_bytes(), before)

    def use_legacy_product(self) -> None:
        """将临时目录中的产品文档换成已确认且摘要匹配的两份旧 JSON。"""
        root = self.plans.parent
        product = read_prd(root)
        spec = {key: value for key, value in product.spec.items() if key != "sourceSha256"}
        plan = {**product.plan, "requirement_spec_sha256": requirement_spec_sha256(spec)}
        for name, data in ((SPEC, spec), (PLAN, plan)):
            (root / name).write_text(json.dumps(data), encoding="utf-8")
        for name in (PRD, PRODUCT):
            (root / name).rename(root / (name + ".unused"))

    def use_legacy_technical(self) -> None:
        """用旧版完整技术规划替换临时工作区的原文与索引。"""
        plan = read_technical(self.technical_path).plan
        self.technical_path.write_text(json.dumps(plan), encoding="utf-8")
        self.technical_path.with_suffix(".md").rename(self.plans / "technical-plan.md.unused")

    def test_legacy_missing_snapshot_keeps_completed_progress_without_writes(self) -> None:
        """只有三份旧 JSON 时，读取、刷新及测试入口都沿用完成事实，不补文件。"""
        self.use_legacy_product()
        self.use_legacy_technical()
        self.changes_path.rename(self.changes_path.with_suffix(".unused"))
        before = self.path.read_bytes()
        for read in (load_application_lifecycle, refresh_development_artifacts, require_test_entry):
            payload = application_lifecycle_payload(read(self.workspace))
            self.assertIsNone(payload["developmentArtifacts"]["catalogError"])
            self.assertTrue(payload["testEntryGate"]["allowed"])
            self.assertEqual(payload["developmentArtifacts"]["pages"]["one"]["completedRunId"], "completed-run")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.changes_path.exists())

    def test_legacy_present_snapshot_still_checks_changes_and_errors(self) -> None:
        """旧版快照存在时仍识别待修改页面，损坏或无法读取不能当作缺失。"""
        self.use_legacy_product()
        self.use_legacy_technical()
        self.changes_path.write_text(json.dumps({"pages": {"one": "modified"}}), encoding="utf-8")
        state = refresh_development_artifacts(self.workspace)
        self.assertIsNone(state.development_artifacts.catalog_error)
        self.assertEqual(state.development_artifacts.pages["one"].change_status, "changed")
        self.assertFalse(read_test_entry_gate(state).allowed)
        self.changes_path.rename(self.changes_path.with_suffix(".unused"))
        state = refresh_development_artifacts(self.workspace)
        self.assertIsNone(state.development_artifacts.catalog_error)
        self.assertEqual(state.development_artifacts.pages["one"].change_status, "changed")
        self.assertFalse(read_test_entry_gate(state).allowed)
        for content in ("{broken", "{}"):
            self.changes_path.write_text(content, encoding="utf-8")
            self.assertTrue(load_application_lifecycle(self.workspace).development_artifacts.catalog_error)
            self.assertFalse(read_test_entry_gate(refresh_development_artifacts(self.workspace)).allowed)
        self.changes_path.rename(self.changes_path.with_suffix(".broken"))
        self.changes_path.mkdir()
        self.assertTrue(load_application_lifecycle(self.workspace).development_artifacts.catalog_error)

    def test_mixed_plans_still_require_snapshot(self) -> None:
        """任一文档已经升级时，不能因另一份旧 JSON 免除快照检查。"""
        self.changes_path.rename(self.changes_path.with_suffix(".unused"))
        self.use_legacy_technical()
        self.assertIn("缺少本轮变更快照", load_application_lifecycle(self.workspace).development_artifacts.catalog_error)
        self.use_legacy_product()
        write_technical(self.workspace, {"confirmation_status": "confirmed", "entities": [], "api_contracts": []})
        self.assertIn("缺少本轮变更快照", refresh_development_artifacts(self.workspace).development_artifacts.catalog_error)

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

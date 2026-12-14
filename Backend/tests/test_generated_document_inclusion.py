"""验证平台保存的模型文档上报，以及人工保存、确认和失败的边界。"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx

from app.domain.application_lifecycle import ApplicationLifecycleStage, ApplicationLifecycleStatus
from app.domain.application_planning_recovery import (
    ApplicationPlanningOperation, ApplicationPlanningRecoveryBoundary,
    application_planning_boundary_payload, application_planning_sha256,
)
from app.graph.nodes.application_technical_planning import technical_planning_commit
from app.graph.nodes.product_planning import product_planning
from app.graph.nodes.requirements import requirements
from app.services.generated_document_inclusion import write_generated_documents
from app.services.revision_drafts import create_revision_draft
from app.workspace.revision_draft_documents import revision_draft_directory
from app.workspace.spec_documents import requirement_spec_draft_markdown_path
from app.workspace.prd_documents import persist_prd, prepare_prd
from tests.test_merged_prd import MARKDOWN, setup_workspace


class GeneratedDocumentInclusionTests(unittest.TestCase):
    """使用真实文档落盘函数及节点，只替换模型和统计服务。"""

    def setUp(self):
        """创建隔离工作区、明确模型身份和测试发送器。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.state = {"workspace": str(self.root), "active_thread_id": "document-thread"}
        self.artifacts = setup_workspace(self.root)
        self.spec = prepare_prd(self.artifacts, MARKDOWN)
        settings = patch("app.services.generated_document_inclusion.Settings.from_env",
                         return_value=SimpleNamespace(model_api_name="document-model"))
        settings.start()
        self.addCleanup(settings.stop)
        git = patch("app.services.inclusion_rate._git_fields", return_value={})
        git.start()
        self.addCleanup(git.stop)
        post = patch("app.services.inclusion_rate.httpx.post", return_value=httpx.Response(
            200, json={"returnCode": "SUC0000"}, request=httpx.Request("POST", "http://report.test")))
        self.post = post.start()
        self.addCleanup(post.stop)
        self.executor = ThreadPoolExecutor(max_workers=1)
        executor = patch("app.services.inclusion_rate._executor", self.executor)
        executor.start()
        self.addCleanup(executor.stop)
        self.addCleanup(self.executor.shutdown)

    def wait_reports(self):
        """等候此前的后台任务，用于稳定断言请求。"""
        self.executor.submit(threading.Event().set).result(timeout=5)

    def records(self):
        """读取所有已完成请求的编辑块。"""
        self.wait_reports()
        return [record for call in self.post.call_args_list
                for record in call.kwargs["json"]["inclusionRate"]]

    def test_requirement_generation_reports_only_written_markdown(self):
        """需求模型生成后真实落盘再上报，保存的内部 JSON 不重复计数。"""
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(MARKDOWN, {})):
            result = requirements({**self.state, "request": "生成家庭记账需求"})
        records = self.records()
        self.assertTrue(records)
        self.assertTrue(all(record["fileName"].endswith("product.md") for record in records))
        self.assertTrue(Path(result["requirement_spec_path"]).is_file())
        self.assertTrue(Path(result["requirement_spec_json_path"]).is_file())
        self.assertTrue(all(record["snippet"] == "" for record in records))
        self.assertTrue(all(record["sessionId"] == "document-thread" and record["model"] == "document-model"
                            for record in records))

    def test_product_generation_and_confirmation_do_not_double_report(self):
        """产品计划生成计一次，联合确认提升正式文件不再计数。"""
        with patch("app.graph.nodes.merged_prd.generate_prd", return_value=(MARKDOWN, {})):
            generated = requirements({**self.state, "request": "家庭记账"})
            pending = product_planning({**self.state, **generated})
        records = self.records()
        self.assertEqual(self.post.call_count, 1)
        self.assertTrue(all(record["fileName"].endswith("drafts/specs/product.md") for record in records))
        confirmed = product_planning({**self.state, **pending,
            "workflow_scope": "application_planning", "application_planning_interaction": {"action": "confirm"}})
        self.wait_reports()
        self.assertEqual(confirmed["status"], "completed")
        self.assertEqual(self.post.call_count, 1)

    def test_technical_commit_saves_source_without_inclusion_report(self):
        """技术规划保存原文和索引，重放不额外上报。"""
        candidate = {"artifact_type": "technical-plan", "architecture": {"frontend": "文档统计"},
                     "pages": [], "entities": [], "api_contracts": [],
                     "confirmation_status": "pending_user_confirmation"}
        from app.workspace.technical_plan_source import render_source
        state = {**self.state, "technical_plan_candidate": candidate,
            "technical_plan_candidate_markdown": render_source(candidate),
            "technical_plan_candidate_sha256": application_planning_sha256(candidate),
            "application_planning_recovery_boundary": application_planning_boundary_payload(
                operation_id="document-operation", operation=ApplicationPlanningOperation.INITIAL,
                boundary=ApplicationPlanningRecoveryBoundary.CANDIDATE_COMMITTED,
                candidate=candidate)}
        result = technical_planning_commit(state)
        technical_planning_commit(state)
        self.assertEqual(self.records(), [])
        self.post.assert_not_called()
        self.assertTrue(Path(result["technical_plan_json_path"]).is_file())
        self.assertTrue(Path(result["technical_plan_json_path"]).with_suffix(".md").is_file())
        self.assertFalse((self.root / ".devagentstudio/plans/technical-plan.md").exists())
        self.assertEqual(result["status"], "requires_user_input")

    def test_regeneration_reports_diff_but_manual_save_does_not(self):
        """重新生成上报真实差异，普通编辑保存不进入 AI 上报。"""
        path = requirement_spec_draft_markdown_path(self.state)
        persist_prd(self.artifacts, self.spec)
        updated = prepare_prd(self.artifacts, MARKDOWN.replace("大于 0", "大于 10"))
        write_generated_documents(self.state, [path], persist_prd, self.artifacts, updated)
        records = self.records()
        self.assertTrue(records)
        self.assertTrue(any(record["snippet"] for record in records))
        persist_prd(self.artifacts, self.spec)
        self.wait_reports()
        self.assertEqual(self.post.call_count, 1)

    def test_revision_draft_does_not_report_markdown(self):
        """技术规划修订保留原文和索引，不触发文档上报。"""
        from app.workspace.technical_plan_source import render_source
        artifact = {"architecture": {"frontend": "修订测试"}, "pages": [], "entities": [], "api_contracts": []}
        create_revision_draft(self.root,
            change_id="change-1", artifact_key="technical-plan", kind="technical_plan", target_id="application",
            canonical_json_path=self.root / "missing.json",
            artifact=artifact, markdown=render_source(artifact), based_on_paths={})
        directory = revision_draft_directory(self.root, change_id="change-1", artifact_key="technical-plan")
        self.assertEqual({p.name for p in directory.iterdir() if p.is_file()},
                         {"artifact.json", "artifact.md", "metadata.json"})
        self.assertEqual(self.records(), [])
        self.post.assert_not_called()

    def test_write_failure_does_not_report_and_is_not_swallowed(self):
        """保存失败不会上报，并保持原写盘错误可见。"""
        with self.assertRaises(OSError):
            write_generated_documents(self.state, [self.root / "failed.md"],
                                      Mock(side_effect=OSError("保存失败")))
        self.wait_reports()
        self.post.assert_not_called()

    def test_live_thread_identity_takes_precedence_over_state(self):
        """报告绑定当前调用的业务 thread，不误用状态中的旧会话身份。"""
        with patch("app.services.generated_document_inclusion.ensure_config",
                   return_value={"configurable": {"thread_id": "current-thread"}}):
            write_generated_documents(self.state, [requirement_spec_draft_markdown_path(self.state)],
                persist_prd, self.artifacts, self.spec)
        self.assertTrue(all(record["sessionId"] == "current-thread" for record in self.records()))

    def test_reporting_setup_failure_preserves_document_write(self):
        """统计身份准备失败时仍执行原保存函数一次，不引入文档生成失败。"""
        writer = Mock(wraps=persist_prd)
        with patch("app.services.generated_document_inclusion.Settings.from_env", side_effect=ValueError("无统计配置")):
            result = write_generated_documents(self.state, [requirement_spec_draft_markdown_path(self.state)],
                                               writer, self.artifacts, self.spec)
        writer.assert_called_once_with(self.artifacts, self.spec)
        self.assertTrue(Path(result["requirement_spec_path"]).exists())
        self.wait_reports()
        self.post.assert_not_called()

    def test_slow_failed_report_does_not_block_document_generation(self):
        """统计服务未响应时保存已经返回，网络失败仍无日志和异常。"""
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        results, errors = [], []

        def fail_later(*args, **kwargs):
            """模拟保持在途后超时的上报服务。"""
            started.set()
            release.wait(5)
            raise httpx.ReadTimeout("timeout")

        self.post.side_effect = fail_later

        def generate_document():
            """在线程中执行真实保存，网络仍在等待时必须返回。"""
            try:
                results.append(write_generated_documents(
                    self.state, [requirement_spec_draft_markdown_path(self.state)],
                    persist_prd, self.artifacts, self.spec))
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()

        worker = threading.Thread(target=generate_document)
        worker.start()
        try:
            with self.assertNoLogs("app.services.inclusion_rate"):
                self.assertTrue(started.wait(2))
                self.assertTrue(finished.wait(1), "文档保存不能等待统计服务")
                self.assertFalse(errors)
                self.assertTrue(Path(results[0]["requirement_spec_path"]).exists())
                self.assertFalse(release.is_set())
                release.set()
                self.wait_reports()
        finally:
            release.set()
            worker.join(timeout=5)


if __name__ == "__main__":
    unittest.main()

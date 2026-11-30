from __future__ import annotations

import unittest
import tempfile
from unittest.mock import patch

from app.protocols.workflow.projection import (
    _public_workflow_state,
    _workflow_code_review_scan,
    _workflow_next_nodes,
    _workflow_node_detail,
    _workflow_summary,
    _workflow_visual_payload,
)


class WorkflowProjectionTests(unittest.TestCase):
    def test_model_usage_is_projected_without_entering_business_state(self) -> None:
        """模型用量只进入可视化载荷，不写入正式 Workflow State。"""
        parts = {"run:run-usage": {
            "callCount": 2, "durationMs": 1250, "inputTokens": 10,
            "outputTokens": 4, "totalTokens": 14, "tokenCallCount": 2,
            "tokenCoverage": "complete",
        }}
        with patch(
            "app.protocols.workflow.projection.model_usage_for_workflow", return_value=parts,
        ) as usage:
            payload = _workflow_visual_payload(
                run_id="run-usage", thread_id="thread-usage",
                summary={"phase": "ui_confirmation", "status": "running"}, events=[],
                result={"phase": "ui_confirmation"}, workspace="/tmp/workspace",
            )
        self.assertEqual(payload["modelUsageBySource"], parts)
        self.assertNotIn("modelUsageBySource", payload["state"])
        self.assertNotIn("modelUsageBySource", payload.get("result", {}))
        usage.assert_called_once_with(
            "run-usage", thread_id="thread-usage", workspace="/tmp/workspace", ui_design=True,
        )

    def test_visual_payload_omits_usage_when_no_model_call_finished(self) -> None:
        """未结束模型调用或开关关闭时不产生空统计字段。"""
        with patch("app.protocols.workflow.projection.model_usage_for_workflow", return_value=None):
            payload = _workflow_visual_payload(
                run_id="run-no-usage", thread_id="thread-no-usage",
                summary={"phase": "requirements", "status": "running"}, events=[], result={},
            )
        self.assertNotIn("modelUsageBySource", payload)

    def test_confirmed_ui_keeps_product_page_labels_after_stage_entry(self) -> None:
        """确认门切到阶段入口后仍投影中文页名，不修改内部 Manifest。"""
        designs = {"confirmation_status": "confirmed", "pages": [{"pageId": "notice", "status": "confirmed"}]}
        product = {"pages": [{"pageId": "notice", "name": "回归测试首页", "path": "/page/notice"}]}
        with tempfile.TemporaryDirectory() as workspace:
            payload = _workflow_visual_payload(run_id="run", thread_id="thread",
                summary={"phase": "planning_stage_entry", "status": "requires_user_input"}, events=[],
                result={"ui_designs": designs, "product_plan": product}, workspace=workspace)
        page = payload["state"]["ui_designs"]["pages"][0]
        self.assertEqual((page["name"], page["path"]), ("回归测试首页", "/page/notice"))
        self.assertNotIn("name", designs["pages"][0])

    def test_technical_confirmation_survives_document_externalization_without_stale_receipt(self) -> None:
        """当前确认事实独立于正文引用；旧确认回执不能覆盖新版本待确认状态。"""
        with tempfile.TemporaryDirectory() as workspace:
            for status, expected in (("confirmed", True), ("pending_user_confirmation", False)):
                with self.subTest(status=status):
                    payload = _workflow_visual_payload(run_id="current", thread_id="thread",
                        summary={"phase": "technical_planning", "status": "completed"}, events=[],
                        result={"technical_plan": {"confirmation_status": status},
                            "application_planning_confirmation": {"confirmedAt": "previous"}}, workspace=workspace)
                    self.assertIs(payload["state"]["technicalPlanConfirmed"], expected)
                    self.assertNotIn("technical_plan", payload["state"])
                    self.assertIn("technical_plan", payload["state"]["artifactRefs"])

    def test_current_failure_is_not_replaced_by_previous_build_retry_message(self) -> None:
        """底部摘要保留当前单测原始错误，不被已完成 Build 的旧提示覆盖。"""
        error = "测试生成 Agent 检测到测试目录外实际写入：.devagentstudio/recovery/execution-recovery.sqlite"
        summary = _workflow_summary({
            "status": "failed", "phase": "failed", "error": error,
            "build_summary": {"status": "completed", "retry_message": "旧构建重试提示"},
        }, [])
        self.assertEqual(summary["message"], error)

    def test_build_retry_hint_does_not_hide_explicit_build_error(self) -> None:
        """Build 本身有真实错误时也保留错误，无错误时仍允许显示既有重试提示。"""
        result = {"status": "failed", "phase": "build", "build_summary": {
            "status": "failed", "retry_message": "当前没有可重试的构建任务"}}
        self.assertEqual(_workflow_summary(result, [])["message"], "当前没有可重试的构建任务")
        self.assertEqual(_workflow_summary({**result, "error": "真实构建错误"}, [])["message"], "真实构建错误")

    def test_code_review_scan_projects_only_safe_relative_source_path(self) -> None:
        """瞬态审查进度只公开当前契约允许的工作区源码相对路径。"""

        scan = {"status": "running", "current_file": "/frontend/src/App.tsx"}
        self.assertEqual(
            _workflow_code_review_scan(scan),
            {"status": "running", "currentFile": "frontend/src/App.tsx"},
        )
        self.assertEqual(
            _workflow_code_review_scan(
                {
                    "status": "running",
                    "current_file": "/.devagentstudio/builtin-skills/frontend-code-scan/SKILL.md",
                }
            ),
            {},
        )
        self.assertEqual(
            _public_workflow_state({"phase": "code_review", "code_review_scan": scan})[
                "codeReviewScan"
            ],
            {"status": "running", "currentFile": "frontend/src/App.tsx"},
        )

    def test_api_design_gate_projects_waiting_and_completed_routes(self) -> None:
        """字段映射门禁等待时停图，检测完成后投影工作区检查。"""

        self.assertEqual(
            _workflow_next_nodes(
                "api_design_readiness_gate", {"status": "requires_user_input"}
            ),
            [],
        )
        self.assertEqual(
            _workflow_next_nodes("api_design_readiness_gate", {"status": "completed"}),
            ["inspect_workspace"],
        )
        detail = _workflow_node_detail(
            "api_design_readiness_gate",
            {
                "status": "requires_user_input",
                "clarification": {
                    "mode": "api_design_required",
                    "message": "当前目标的字段映射已准备，请确认检测后继续开发。",
                },
            },
        )
        self.assertEqual(
            detail["message"],
            "当前目标的字段映射已准备，请确认检测后继续开发。",
        )

    def test_non_mutating_product_result_projects_as_visible_assistant_reply(self) -> None:
        """越界产品对话即使恢复原审阅门，也必须投影为普通 Agent 正文。"""

        result = {
            "phase": "design_chat_response",
            "status": "requires_user_input",
            "conversation_response": "fallback response",
            "product_conversation_result": {
                "kind": "out_of_scope",
                "mutating": False,
                "response": "请切换到目标工程的开发阶段处理。",
                "presentation": {"artifactPresentation": "preserve"},
            },
            "clarification": {
                "status": "requires_user_input",
                "mode": "requirement_document_confirmation",
            },
        }

        summary = _workflow_summary(result, [])
        public_state = _public_workflow_state(result)
        payload = _workflow_visual_payload(
            run_id="run-1",
            thread_id="thread-1",
            summary=summary,
            events=[],
            result=result,
        )

        self.assertEqual(summary["message"], "请切换到目标工程的开发阶段处理。")
        self.assertEqual(
            summary["productConversationResult"]["presentation"],
            {"artifactPresentation": "preserve"},
        )
        self.assertNotIn("product_conversation_result", public_state)
        self.assertFalse(public_state["productConversationResult"]["mutating"])
        self.assertEqual(
            payload["state"]["productConversationResult"]["kind"],
            "out_of_scope",
        )

    def test_workspace_inspection_projects_direct_task_preparation(self) -> None:
        """工作区检查完成后不再投射独立数据库上下文节点。"""

        self.assertEqual(
            _workflow_next_nodes("inspect_workspace", {"status": "completed"}),
            ["prepare_build_tasks"],
        )

    def test_confirmed_technical_revision_projects_template_reconcile(self) -> None:
        """二次 TechnicalPlan 确认后，AG-UI 必须发布模板更新开始事件。"""

        self.assertEqual(
            _workflow_next_nodes(
                "technical_planning",
                {"status": "completed", "template_reconcile_pending": True},
            ),
            ["template_reconcile"],
        )
        self.assertEqual(
            _workflow_next_nodes(
                "technical_planning",
                {"status": "completed", "template_reconcile_pending": False},
            ),
            [],
        )

    def test_build_projects_unit_test_gate(self) -> None:
        """Build 成功后的可视化下一节点必须是开发阶段单测门禁。"""

        self.assertEqual(
            _workflow_next_nodes(
                "build", {"build_summary": {"status": "completed"}}
            ),
            ["unit_test"],
        )

        self.assertEqual(
            _workflow_next_nodes(
                "build",
                {"status": "failed", "build_summary": {"status": "completed"}},
            ),
            ["handle_failure"],
        )

    def test_test_phase_confirmation_projects_target(self) -> None:
        """测试阶段确认投影包含结构化目标摘要。"""

        summary = _workflow_summary(
            {
                "phase": "test_phase_confirmation",
                "status": "requires_user_input",
                "test_target": {"type": "endpoint", "id": "orders.list", "label": "GET /orders"},
                "clarification": {
                    "mode": "test_phase_confirmation",
                    "status": "requires_user_input",
                    "testTarget": {
                        "type": "endpoint",
                        "id": "orders.list",
                        "label": "GET /orders",
                    },
                },
            },
            [],
        )

        self.assertEqual(summary["testTarget"]["label"], "GET /orders")

    def test_integration_repair_next_nodes_match_runtime_route(self) -> None:
        """验证可视化预测与实际修复任务路由保持一致。"""

        self.assertEqual(
            _workflow_next_nodes(
                "integration_test",
                {"quality_gate_passed": False, "integration_next_action": "small_task_repair"},
            ),
            ["small_task_repair"],
        )

    def test_code_review_result_projects_nested_fields_to_camel_case(self) -> None:
        """审查结果的目标、问题和规则字段均使用 AG-UI camelCase。"""

        summary = _workflow_summary(
            {
                "phase": "code_review",
                "status": "completed",
                "code_review_result": {
                    "status": "completed",
                    "issue_count": 1,
                    "loaded_skills": ["frontend-code-scan", "backend-code-scan"],
                    "targets": [
                        {
                            "side": "frontend",
                            "root": "frontend",
                            "status": "completed",
                            "scanned_file_count": 3,
                        }
                    ],
                    "issues": [
                        {
                            "id": "issue-1",
                            "side": "frontend",
                            "rule_id": "FE001",
                            "severity": "high",
                            "title": "问题",
                            "summary": "说明",
                            "file": "frontend/src/App.tsx",
                            "line": 8,
                            "repair_actions": ["pnpm_install"],
                        }
                    ],
                },
                "code_review_report_path": "/private/workspace/.devagentstudio/reports/code-review.md",
            },
            [],
        )

        review = summary["codeReviewResult"]
        self.assertEqual(review["issueCount"], 1)
        self.assertEqual(review["targets"][0]["scannedFileCount"], 3)
        self.assertEqual(review["issues"][0]["ruleId"], "FE001")
        self.assertEqual(review["reportPath"], ".devagentstudio/reports/code-review.md")
        self.assertNotIn("repairActions", review["issues"][0])
        self.assertNotIn("code_review_report_path", summary)

    def test_failed_repair_projects_retry_and_required_review_snapshot(self) -> None:
        """审查模型失败终态必须保留受控重试标记和修复所需的有限问题快照。"""

        result = {
            "phase": "failed",
            "status": "failed",
            "code_review_retry": {"available": True, "target": "repair"},
            "code_review_result": {
                "status": "completed",
                "issue_count": 1,
                "targets": [],
                "issues": [
                    {
                        "id": "issue-1",
                        "side": "frontend",
                        "rule_id": "FE001",
                        "severity": "high",
                        "title": "问题",
                        "summary": "说明",
                        "file": "frontend/src/App.tsx",
                    }
                ],
            },
            "code_review_repair_result": {
                "status": "failed",
                "iteration": 2,
                "max_iterations": 3,
                "failure": "模型返回无效结果",
            },
        }

        summary = _workflow_summary(result, [])
        public_state = _public_workflow_state(result, phase="failed")

        self.assertEqual(summary["codeReviewRetry"], {"available": True, "target": "repair"})
        self.assertEqual(summary["codeReviewResult"]["issues"][0]["id"], "issue-1")
        self.assertEqual(public_state["codeReviewRetry"]["target"], "repair")
        self.assertEqual(public_state["codeReviewRepair"]["iteration"], 2)

    def test_integration_test_hides_stale_code_review_result(self) -> None:
        """测试重跑期间不得向测试 Agent 投影上一轮代码审查结果。"""

        result = {
            "phase": "integration_test",
            "status": "requires_user_input",
            "clarification": {
                "mode": "frontend_performance_confirmation",
                "status": "requires_user_input",
                "questions": [],
            },
            "code_review_result": {
                "status": "completed",
                "summary": "上一轮代码审查完成。",
                "issue_count": 0,
                "targets": [],
                "issues": [],
            },
        }
        summary = _workflow_summary(result, [])
        payload = _workflow_visual_payload(
            run_id="run-retest",
            thread_id="thread-test",
            summary=summary,
            events=[],
            result=result,
        )

        self.assertEqual(summary["codeReviewResult"], {})
        self.assertEqual(payload["state"]["codeReviewResult"], {})
        self.assertEqual(payload["state"]["codeReviewResult"], {})

    def test_test_report_projects_relative_markdown_and_hides_internal_json(self) -> None:
        """测试报告只公开固定 Markdown 相对路径并隐藏内部 JSON 路径。"""

        result = {
            "phase": "review_phase_confirmation",
            "status": "requires_user_input",
            "test_report_path": "/private/workspace/.devagentstudio/reports/test-report.md",
            "test_report_json_path": "/private/workspace/.devagentstudio/reports/test-report.json",
        }
        summary = _workflow_summary(result, [])
        public_state = _public_workflow_state(result)
        payload = _workflow_visual_payload(
            run_id="run-test-report",
            thread_id="thread-test-report",
            summary=summary,
            events=[],
            result=result,
        )

        expected = {"reportPath": ".devagentstudio/reports/test-report.md"}
        self.assertEqual(summary["testReportResult"], expected)
        self.assertEqual(
            summary["artifacts"]["test_report_path"], expected["reportPath"]
        )
        self.assertEqual(public_state["testReportResult"], expected)
        self.assertNotIn("test_report_path", public_state)
        self.assertNotIn("test_report_json_path", public_state)
        self.assertEqual(payload["state"]["testReportResult"], expected)
        self.assertEqual(payload["state"]["testReportResult"], expected)

    def test_code_review_repair_projects_status_and_build_checks(self) -> None:
        """代码审查修复状态和独立构建检查应持续投影为 camelCase。"""

        summary = _workflow_summary(
            {
                "phase": "code_review",
                "status": "in_progress",
                "code_review_result": {
                    "status": "completed",
                    "issue_count": 1,
                    "issues": [],
                },
                "code_review_repair_result": {
                    "status": "building",
                    "iteration": 1,
                    "max_iterations": 3,
                    "requested_issue_count": 1,
                    "attempted_issue_ids": ["CKR6002-1"],
                    "changed_files": [
                        "frontend/package.json",
                        "frontend/pnpm-lock.yaml",
                        "frontend/.env",
                        "frontend/node_modules/pkg/index.js",
                        "backend/src/main/java/App.java",
                    ],
                    "build_checks": [
                        {
                            "id": "backend_build",
                            "name": "后端构建检查",
                            "layer": "backend",
                            "status": "running",
                        }
                    ],
                },
            },
            [],
        )

        repair = summary["codeReviewRepair"]
        self.assertEqual(repair["status"], "building")
        self.assertEqual(repair["iteration"], 1)
        self.assertEqual(repair["buildChecks"][0]["id"], "backend_build")
        self.assertEqual(
            repair["changedFiles"],
            [
                "frontend/package.json",
                "frontend/pnpm-lock.yaml",
                "backend/src/main/java/App.java",
            ],
        )

    def test_code_review_repair_preserves_skipped_build_check_status(self) -> None:
        """独立构建中未执行的可选检查应投影为 skipped 而不是 passed。"""

        summary = _workflow_summary(
            {
                "phase": "code_review",
                "status": "in_progress",
                "code_review_repair_result": {
                    "status": "building",
                    "build_checks": [
                        {
                            "id": "backend_build",
                            "name": "后端构建检查",
                            "layer": "backend",
                            "passed": True,
                            "skipped": True,
                        }
                    ],
                },
            },
            [],
        )

        self.assertEqual(
            summary["codeReviewRepair"]["buildChecks"][0]["status"],
            "skipped",
        )

    def test_acceptance_confirmation_routes_before_launch(self) -> None:
        """代码审查完成后可视化下一节点应是验收阶段确认，而不是启动项目。"""

        self.assertEqual(
            _workflow_next_nodes(
                "code_review",
                {"status": "completed"},
            ),
            ["acceptance_phase_confirmation"],
        )
        self.assertEqual(
            _workflow_next_nodes(
                "acceptance_phase_confirmation",
                {"status": "completed"},
            ),
            ["acceptance"],
        )

    def test_acceptance_summary_contains_preview_launch_and_request(self) -> None:
        """验收最终投影必须携带预览地址、启动结果和验收请求。"""

        launch_result = {
            "status": "completed",
            "preview_url": "http://127.0.0.1:3000",
        }
        result = {
            "phase": "acceptance",
            "status": "requires_user_input",
            "preview_url": launch_result["preview_url"],
            "launch_result": launch_result,
            "acceptance_request": {"status": "requires_user_input"},
            "clarification": {
                "mode": "page_acceptance",
                "status": "requires_user_input",
            },
        }
        summary = _workflow_summary(result, [])
        payload = _workflow_visual_payload(
            run_id="acceptance-run",
            thread_id="acceptance-thread",
            summary=summary,
            events=[],
            result=result,
        )

        self.assertEqual(summary["previewUrl"], launch_result["preview_url"])
        self.assertEqual(summary["launchResult"], launch_result)
        self.assertEqual(summary["acceptanceRequest"]["status"], "requires_user_input")
        self.assertEqual(payload["state"]["launchResult"], launch_result)
        self.assertEqual(
            payload["state"]["acceptanceRequest"]["status"], "requires_user_input"
        )

    def test_code_review_build_logs_are_not_exposed_in_public_state(self) -> None:
        """公开状态只保留裁剪后的修复检查，不携带原始构建日志。"""

        summary = _workflow_summary(
            {
                "phase": "code_review",
                "status": "in_progress",
                "code_review_repair_result": {
                    "status": "building",
                    "iteration": 1,
                    "max_iterations": 3,
                    "build_checks": [
                        {
                            "id": "backend_build",
                            "name": "后端构建检查",
                            "passed": False,
                            "evidence": "failed at /Users/example/workspace/backend/src/main/java/App.java",
                        }
                    ],
                },
                "code_review_build_results": [
                    {
                        "id": "backend_build",
                        "execution": {"stdout": "full command output"},
                    }
                ],
                "code_review_events": ["review_build_checks"],
            },
            [],
        )

        public_state = _public_workflow_state(
            {
                "phase": "code_review",
                "code_review_build_results": [{"execution": {"stdout": "full command output"}}],
                "code_review_events": ["review_build_checks"],
                "code_review_repair_result": {
                    "status": "building",
                    "build_checks": [
                        {
                            "id": "backend_build",
                            "passed": False,
                            "evidence": "failed at /Users/example/workspace/backend/src/main/java/App.java",
                        }
                    ],
                },
            },
            phase="code_review",
        )
        self.assertNotIn("code_review_build_results", public_state)
        self.assertNotIn("code_review_events", public_state)
        self.assertEqual(summary["codeReviewRepair"]["buildChecks"][0]["status"], "failed")
        self.assertNotIn("/Users/example", summary["codeReviewRepair"]["buildChecks"][0]["evidence"])

    def test_failed_summary_explains_exhausted_budget_without_stale_preview(self) -> None:
        """验证失败摘要展示修复计数和终止原因，并隐藏旧预览地址。"""

        summary = _workflow_summary(
            {
                "phase": "failed",
                "status": "failed",
                "quality_gate_passed": False,
                "repair_iteration": 3,
                "max_repair_iterations": 3,
                "preview_url": "http://127.0.0.1:3000",
                "repair_task_plan": {
                    "status": "terminal_failure",
                    "reason": "Integration repair iteration budget exhausted.",
                },
            },
            [],
        )

        self.assertIn("修复次数=3/3", summary["message"])
        self.assertIn("Integration repair iteration budget exhausted.", summary["message"])
        self.assertNotIn("预览地址", summary["message"])

    def test_application_planning_summary_omits_unrun_quality_gate(self) -> None:
        """创建规划没有集成测试结果时不得把缺失值显示成质量门禁未通过。"""

        summary = _workflow_summary(
            {
                "phase": "project_planning",
                "status": "completed",
                "workflow_scope": "application_planning",
            },
            [],
        )

        self.assertNotIn("质量门禁", summary["message"])
        self.assertIsNone(summary["qualityGatePassed"])

    def test_main_workflow_summary_keeps_explicit_failed_quality_gate(self) -> None:
        """主 Workflow 明确返回 False 时仍应展示质量门禁未通过。"""

        summary = _workflow_summary(
            {
                "phase": "integration_test",
                "status": "failed",
                "quality_gate_passed": False,
            },
            [],
        )

        self.assertIn("质量门禁=未通过", summary["message"])

    def test_acceptance_summary_describes_preview_without_fake_questions(self) -> None:
        """验证预览验收不再被描述成等待补充零个问题。"""

        summary = _workflow_summary(
            {
                "phase": "launch_project",
                "status": "requires_user_input",
                "preview_url": "http://127.0.0.1:3000",
                "acceptance_request": {"status": "requires_user_input"},
                "clarification": {
                    "mode": "page_acceptance",
                    "status": "requires_user_input",
                },
            },
            [],
        )

        self.assertIn("项目预览已就绪", summary["message"])
        self.assertIn("http://127.0.0.1:3000", summary["message"])
        self.assertNotIn("Workflow", summary["message"])
        self.assertNotIn("待确认问题 0", summary["message"])

    def test_unit_test_confirmation_ignores_stale_preview_state(self) -> None:
        """重试集成测试时单测确认必须覆盖 checkpoint 中的旧预览提示。"""

        summary = _workflow_summary(
            {
                "phase": "integration_test",
                "status": "requires_user_input",
                "preview_url": "http://127.0.0.1:3000",
                "acceptance_request": {"status": "requires_user_input"},
                "clarification": {
                    "mode": "unit_test_confirmation",
                    "status": "requires_user_input",
                    "questions": [{"id": "unit_test_confirmation"}],
                },
            },
            [],
        )

        self.assertEqual(
            summary["message"],
            "构建检查已完成，单元测试不是必须步骤，可以选择跳过。跳过单元测试不会对代码质量产生较大影响。",
        )
        self.assertNotIn("项目预览已就绪", summary["message"])
        self.assertNotIn("预览地址", summary["message"])
        self.assertIsNone(summary["previewUrl"])
        self.assertIsNone(summary["launchResult"])
        self.assertIsNone(summary["acceptanceRequest"])

    def test_clarification_summary_reports_real_question_count(self) -> None:
        """验证确有澄清问题时使用面向用户的数量提示。"""

        summary = _workflow_summary(
            {
                "phase": "requirements",
                "status": "requires_user_input",
                "clarification": {
                    "status": "requires_user_input",
                    "questions": [{"id": "role"}, {"id": "scope"}],
                },
            },
            [],
        )

        self.assertEqual(summary["message"], "还有 2 个问题需要补充，完成后将继续执行。")

    def test_confirmation_summary_names_the_pending_artifact(self) -> None:
        """验证无问题的正式文档确认门禁显示具体待确认对象。"""

        summary = _workflow_summary(
            {
                "phase": "project_planning",
                "status": "requires_user_input",
                "clarification": {
                    "status": "requires_user_input",
                    "mode": "project_plan_confirmation",
                    "questions": [],
                },
            },
            [],
        )

        self.assertEqual(summary["message"], "项目计划已生成，请确认后继续。")

    def test_summary_projects_authoritative_lifecycle_without_deriving_phase(self) -> None:
        """AG-UI 摘要应原样投影 lifecycle，供前端直接消费业务阶段。"""

        lifecycle = {
            "revision": 4,
            "initialization": {
                "stage": "awaiting_requirement_document_confirmation",
                "status": "awaiting_user",
            },
        }
        summary = _workflow_summary(
            {
                "phase": "requirements",
                "status": "requires_user_input",
                "clarification": {"status": "requires_user_input"},
                "lifecycle": lifecycle,
            },
            [],
        )

        self.assertIs(summary["lifecycle"], lifecycle)


if __name__ == "__main__":
    unittest.main()

"""跨阶段重试建议的协议、一次性可见性和模型输入边界。"""

import json
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import HumanMessage

from app.domain.application_planning_interaction import ApplicationPlanningInteraction
from app.domain.execution_recovery import DurableExecutionStatus, RecoveryExecutionError
from app.protocols.execution_recovery import _parse_request, _prepare_recovery_retry_guidance
from app.protocols.workflow.request import workflow_run_inputs
from app.services.page_development_request import PageDevelopmentRequest, _verification_retry_guidance
from app.services.retry_guidance import (
    RetryGuidance, bind_retry_guidance, current_retry_guidance, prepare_retry_guidance, retry_guidance_prompt,
)


class RetryGuidanceTests(unittest.TestCase):
    """建议只在允许的模型重试中进入用户数据区，不污染 Graph 输入。"""

    def test_context_prompt_is_scoped_and_reversible(self):
        """建议包含目标和脱敏证据，退出上下文后提示立即恢复为空。"""
        guidance = prepare_retry_guidance("requirements", " 核对空值 ", "token=synthetic-secret")
        self.assertEqual(guidance.text, "核对空值")
        with bind_retry_guidance(guidance):
            prompt = retry_guidance_prompt()
            self.assertIn("核对空值", prompt)
            self.assertIn("requirements", prompt)
            self.assertIn("[REDACTED]", prompt)
            self.assertEqual(retry_guidance_prompt(target="ui_confirmation"), "")
        self.assertIsNone(current_retry_guidance())
        self.assertEqual(retry_guidance_prompt(), "")

    def test_code_review_guidance_is_not_graph_state(self):
        """扫描重试只新增旁路建议，原审查清理和轮次字段保持不变。"""
        advice = "重点检查空数组分支"
        inputs = workflow_run_inputs({"forwardedProps": {
            "workflowAction": "retry_code_review", "resumeExecutionRunId": "review-run", "retryAdvice": advice,
        }}, server_state={"status": "failed", "code_review_retry": {"available": True, "target": "scan"},
                          "code_review_result": {"issues": [{"id": "old"}]}})
        self.assertEqual(inputs["retry_guidance"].target, "code_review_scan")
        self.assertEqual(inputs["retry_guidance"].text, advice)
        self.assertNotIn(advice, repr(inputs["resume_values"]))
        self.assertEqual(inputs["resume_values"]["code_review_result"], {})
        with self.assertRaisesRegex(ValueError, "只有代码审查"):
            workflow_run_inputs({"forwardedProps": {"retryAdvice": advice}})

    def test_only_real_verification_rerun_accepts_advice(self):
        """功能重验可带建议，首次跳过和人工核对待定报告都不能携带。"""
        request = PageDevelopmentRequest.model_validate({
            "pageId": "orders", "action": "verify", "verificationDecision": "run", "retryAdvice": "核对空状态",
        })
        self.assertEqual(request.retryAdvice, "核对空状态")
        with self.assertRaisesRegex(ValueError, "失败或已有报告"):
            _verification_retry_guidance(request, {"status": "pending"}, {})
        failed_guidance = _verification_retry_guidance(
            request, {"status": "failed", "failureReason": "模型超时"}, {},
        )
        self.assertEqual(failed_guidance.target, "feature_verification")
        report_guidance = _verification_retry_guidance(
            request, {"status": "blocked", "verification": {"id": "report"}}, {},
        )
        self.assertEqual(report_guidance.text, "核对空状态")
        for invalid in (
            {"pageId": "orders", "action": "verify", "verificationDecision": "skip", "retryAdvice": "跳过"},
            {"pageId": "orders", "action": "verify", "reviewVerificationId": "a" * 32, "retryAdvice": "直接通过"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                PageDevelopmentRequest.model_validate(invalid)

    def test_recovery_and_technical_retry_validate_advice(self):
        """纯继续不能带建议，技术规划只有原模型重试协议接受该字段。"""
        parsed = _parse_request({"forwardedProps": {"workspaceRoot": "/workspace", "executionRecovery": {
            "action": "execute", "incidentId": "incident", "actionId": "action", "retryAdvice": "先看错误分支",
        }}})
        self.assertEqual(parsed[-1], "先看错误分支")
        with self.assertRaisesRegex(RecoveryExecutionError, "继续动作"):
            _parse_request({"forwardedProps": {"workspaceRoot": "/workspace", "executionRecovery": {
                "action": "continue", "sourceRunId": "source", "retryAdvice": "无效",
            }}})
        context = SimpleNamespace(
            recovery_plan=SimpleNamespace(target_node="technical_planning"),
            fork_snapshot=SimpleNamespace(values={"error": "上次模型失败"}), retry_guidance=None,
        )
        source = SimpleNamespace(status=DurableExecutionStatus.FAILED, failure=None)
        _prepare_recovery_retry_guidance(context, source, "先核对依赖")
        self.assertEqual(context.retry_guidance.target, "technical_planning")
        self.assertEqual(context.fork_snapshot.values, {"error": "上次模型失败"})
        context.recovery_plan.target_node = "acceptance"
        with self.assertRaisesRegex(RecoveryExecutionError, "不调用模型"):
            _prepare_recovery_retry_guidance(context, source, "不应接受")
        context.recovery_plan.target_node = "technical_planning"
        source.status = DurableExecutionStatus.INTERRUPTED
        with self.assertRaisesRegex(RecoveryExecutionError, "只有失败重试"):
            _prepare_recovery_retry_guidance(context, source, "不应接受")
        control = "请重新生成技术规划"
        interaction = ApplicationPlanningInteraction(
            gateId="gate", artifact="technical_plan", artifactRevision="revision", action="revise",
            request=control, answers={"planning_recovery": control}, retryAdvice="先核对依赖引用",
        )
        self.assertEqual(interaction.retry_advice, "先核对依赖引用")
        with self.assertRaisesRegex(ValueError, "只有技术规划"):
            ApplicationPlanningInteraction(
                gateId="gate", artifact="ui_designs", artifactRevision="revision", action="confirm",
                retryAdvice="不应接受",
            )

    def test_requirement_model_input_appends_only_runtime_guidance(self):
        """检查真正的模型参数，澄清时保存的业务请求不能夹带一次性建议。"""
        from tempfile import TemporaryDirectory
        from app.graph.nodes.merged_prd import generate_document
        from tests.test_merged_prd import setup_workspace

        home = self.enterContext(TemporaryDirectory())
        setup_workspace(home)
        state = {"workspace": home, "workflow_scope": "application_planning", "request": "原始需求"}
        guidance = RetryGuidance("requirements", "先核对页面边界", "上次输出格式错误")
        with bind_retry_guidance(guidance), patch("app.graph.nodes.merged_prd.generate_prd") as generate:
            generate.return_value = ("", {"status": "requires_user_input", "questions": []})
            result = generate_document(state)
        prompt = generate.call_args.args[0]
        self.assertTrue(prompt.startswith("原始需求"))
        self.assertIn("先核对页面边界", prompt)
        self.assertEqual(result["requirement_spec"]["source_request"], "原始需求")
        self.assertEqual(result["requirement_changeset_context"]["request"], "原始需求")
        self.assertNotIn("retry_guidance", state)
        self.assertNotIn("先核对页面边界", repr(state))

    def test_ui_guidance_preserves_text_and_image_message_shapes(self):
        """UI 纯文本直接追加建议，带截图时在同一用户消息中追加文本块。"""
        from app.services.ui_design_generator import _invoke_ui_design_model

        class FakeModel:
            """记录模型实际收到的输入并返回最小流式结果。"""

            def __init__(self):
                """保存本次实际模型输入。"""
                self.received = None

            def stream(self, prompt):
                """记录提示并返回一个最小流式分片。"""
                self.received = prompt
                yield SimpleNamespace(content="export default function Page() { return null }")

        text_model = FakeModel()
        image_model = FakeModel()
        image_input = [HumanMessage(content=[{"type": "text", "text": "原 UI 提示"},
                                                   {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}])]
        with bind_retry_guidance(RetryGuidance("ui_confirmation", "保留原页面布局")):
            _invoke_ui_design_model(text_model, "原 UI 提示", page_id="page", max_retries=0,
                                    business_operation="generate_ui_design_page")
            _invoke_ui_design_model(image_model, image_input, page_id="page", max_retries=0,
                                    business_operation="generate_ui_design_page")
        self.assertIn("保留原页面布局", text_model.received)
        self.assertEqual(len(image_model.received), 1)
        self.assertEqual(len(image_input[0].content), 2, "不得修改调用方原始图文消息")
        self.assertEqual(image_model.received[0].content[:2], image_input[0].content)
        self.assertIn("保留原页面布局", image_model.received[0].content[-1]["text"])

    def test_technical_plan_prompt_receives_only_matching_guidance(self):
        """技术规划真实片段边界收到建议，冻结需求对象保持原样。"""
        from app.agents.main.technical_plan_generation import generate_technical_plan_sections

        requirement = {"confirmed_product_plan": {"pages": [{"pageId": "todos", "actions": []}]}}
        prompts = []

        def fragment(_cache, _key, prompt, *_args, **_kwargs):
            """截取实际交给片段生成器的模型提示。"""
            prompts.append(prompt)
            return {"plan": {"pages": []}, "source": "source"}

        with patch("app.agents.main.technical_plan_generation._fragment", side_effect=fragment):
            with bind_retry_guidance(RetryGuidance("technical_planning", "先修正接口引用")):
                generate_technical_plan_sections(requirement, invoke=lambda _prompt: "")
        self.assertIn("先修正接口引用", prompts[0])
        self.assertNotIn("retry_guidance", requirement)
        self.assertNotIn("先修正接口引用", repr(requirement))

    def test_feature_verification_prompt_contains_scoped_guidance(self):
        """功能验收首个用户消息包含建议，模型提交协议和结论校验保持原样。"""
        from app.agents.feature_verification import verify_features
        from app.services.feature_verification import Check, Report

        class FakeModel:
            """记录首次验收输入并直接提交一项待人工核对结论。"""

            def __init__(self):
                """保存第一轮验收消息。"""
                self.received = None

            def bind_tools(self, _tools):
                """假模型直接复用同一调用边界。"""
                return self

            def invoke(self, messages):
                """记录首轮消息并提交一项合法待核对结论。"""
                if self.received is None:
                    self.received = messages
                return SimpleNamespace(tool_calls=[{
                    "name": "submit_verification", "id": "call-1",
                    "args": {"results": [{"index": 1, "status": "inconclusive", "reason": "保留人工核对", "evidence": []}]},
                }])

        model = FakeModel()
        report = Report(id="report", pageId="orders", buildId="build", productHash="hash",
                        contextHashes={"orders": "hash"}, criterionBuilds={"feature.1": {"orders": "build"}},
                        rows=[Check(id="feature.1", title="核对空状态")])
        with patch("app.agents.feature_verification.source_catalog", return_value=["frontend/src/Orders.tsx"]), patch(
            "app.agents.feature_verification.create_chat_model", return_value=model,
        ), patch("app.agents.feature_verification.Settings.from_env", return_value=object()):
            with bind_retry_guidance(RetryGuidance("feature_verification", "重点核对空数组")):
                verify_features(SimpleNamespace(), report, lambda record=False: None, "订单页")
        self.assertIn("重点核对空数组", model.received[1].content)
        self.assertIn('["feature.1", "核对空状态", ["orders"]]', model.received[1].content)
        self.assertEqual(report.rows[0].status, "review")

    def test_integration_planner_and_small_tasks_receive_matching_guidance(self):
        """测试诊断、集成修复和功能修复分别只消费对应目标的建议。"""
        from app.agents.repair_planner.integration import IntegrationRepairDecision, decide_integration_repair
        from app.agents.small_task.runner import invoke_small_task_agent

        repair_inputs = []
        decision = IntegrationRepairDecision(decision="terminal_failure", escalationKind=None,
                                             strategy="", reason="保留失败", failure_handling="停止修复")

        def repair_result(_model, _schema, **kwargs):
            """记录诊断模型的实际证据输入。"""
            repair_inputs.append(kwargs["evidence"])
            return decision

        with patch("app.agents.repair_planner.integration.integration_repair_evidence", return_value={}), patch(
            "app.agents.repair_planner.integration.create_chat_model", return_value=object(),
        ), patch("app.agents.repair_planner.integration.invoke_repair_result", side_effect=repair_result), patch(
            "app.agents.repair_planner.integration.model_operation", return_value=nullcontext(),
        ), patch("app.agents.repair_planner.integration.integration_repair_trace",
                 return_value=nullcontext(SimpleNamespace(status="", reason=""))), patch(
            "app.agents.repair_planner.integration.run_worker", return_value=nullcontext(),
        ):
            with bind_retry_guidance(RetryGuidance("integration_test", "先核对启动日志根因")):
                decide_integration_repair(workspace=Path("/workspace"), runtime_root=Path("/workspace/runtime"),
                    requests=[], scoped_tasks=[], selected_skills=None, repair_attempt=1, settings=object())
        self.assertIn("先核对启动日志根因", repair_inputs[0])

        task_prompts = []
        bundle = SimpleNamespace(integration_repair="integration", small_task="small",
                                 feature_repair="feature", unit_test_code_repair="unit")

        def task_invoke(_agent, inputs, **_kwargs):
            """记录 SmallTask 实际收到的用户提示。"""
            task_prompts.append(inputs["messages"][0]["content"])
            return "done"

        with patch("app.agents.create_agent_bundle", return_value=bundle), patch(
            "app.agents.small_task.runner.invoke_agent_with_tool_activity", side_effect=task_invoke,
        ), patch("app.agents.small_task.runner.model_operation", return_value=nullcontext()), patch(
            "app.agents.small_task.runner.small_task_path_scope", return_value=nullcontext(),
        ):
            for guidance, source in (
                (RetryGuidance("integration_test", "只修复当前编译错误"), "integration_test.small_task"),
                (RetryGuidance("feature_verification", "只补齐当前验收缺口"), "feature_verification.small_task"),
            ):
                with bind_retry_guidance(guidance):
                    invoke_small_task_agent(packet={"source": source, "owner": "frontend", "allowedPaths": []},
                                            workspace=None)
        self.assertIn("只修复当前编译错误", task_prompts[0])
        self.assertIn("只补齐当前验收缺口", task_prompts[1])

    def test_code_review_scan_and_repair_receive_scoped_rules(self):
        """审查扫描和修复模型各自收到建议及只读或权限边界。"""
        from app.agents.code_analyze.analyzer import REQUIRED_SKILL_PATHS, analyze_workspace_code
        from app.agents.code_review_repair.repairer import invoke_code_review_repair_agent

        prompts = []

        def scan_invoke(_agent, inputs, **kwargs):
            """模拟完成必需 Skill 读取并记录扫描提示。"""
            prompts.append(inputs["messages"][0]["content"])
            for path in REQUIRED_SKILL_PATHS:
                kwargs["on_tool_activity"]({"tool": "read_file", "status": "completed", "path": path})
            return "{}"

        with patch("app.agents.create_agent_bundle", return_value=SimpleNamespace(code_analyze="scanner")), patch(
            "app.agents.code_analyze.analyzer._build_prompt", return_value="原扫描提示",
        ), patch("app.agents.code_analyze.analyzer.invoke_agent_with_tool_activity", side_effect=scan_invoke), patch(
            "app.agents.code_analyze.analyzer.model_operation", return_value=nullcontext(),
        ), patch("app.agents.code_analyze.analyzer.extract_json_object", return_value={}), patch(
            "app.agents.code_analyze.analyzer.normalize_code_review_result",
            return_value={"issue_count": 0, "targets": []},
        ):
            with bind_retry_guidance(RetryGuidance("code_review_scan", "重点检查空值分支")):
                analyze_workspace_code({}, "/workspace")
        self.assertIn("重点检查空值分支", prompts[0])
        self.assertIn("扫描保持只读", prompts[0])

        issue = {"id": "issue", "side": "frontend", "rule_id": "rule", "severity": "high",
                 "title": "问题", "summary": "修复", "file": "frontend/src/App.tsx", "line": 1,
                 "repair_actions": []}

        def repair_invoke(_agent, inputs, **_kwargs):
            """记录修复模型提示并返回最小输出。"""
            prompts.append(inputs["messages"][0]["content"])
            return json.dumps({"status": "completed", "summary": "done"})

        bundle = SimpleNamespace(code_review_repair="repair", code_review_repair_with_pnpm="pnpm")
        with patch("app.agents.create_agent_bundle", return_value=bundle), patch(
            "app.agents.code_review_repair.repairer.invoke_agent_with_tool_activity", side_effect=repair_invoke,
        ):
            with bind_retry_guidance(RetryGuidance("code_review_repair", "保留现有构建检查")):
                invoke_code_review_repair_agent(issues=[issue], build_failures=[], attempt=1,
                                                max_attempts=3, workspace=None)
        self.assertIn("保留现有构建检查", prompts[1])
        self.assertIn("不能增加文件权限或跳过构建检查", prompts[1])


if __name__ == "__main__":
    unittest.main()

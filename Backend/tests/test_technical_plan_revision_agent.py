"""验证 Chat 首次生成及两次重试、错误交接和纠错确认边界。"""

from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from langchain_core.messages import AIMessage
from app.agents.main.technical_plan_revision import (
    generate_technical_plan_revision, plan_technical_plan_changeset, repair_technical_plan_changeset,
)
from app.config import Settings
from app.domain.technical_plan_changeset import MarkdownRevisionBatch, TechnicalPlanChangeSet
from app.agents.main.technical_plan_markdown_edits import apply_markdown_edits
from app.workspace.technical_plan_source import parse_source, render_source
from app.services.technical_plan_content_changes import technical_plan_content_errors
from app.services.run_workers import bind_run_workers
from app.services.workspace_process_registry import workspace_process_registry
from tests.test_technical_plan_content_changes import _base_plan, _markdown_changeset, _ENDPOINT_ID, _OTHER_ENDPOINT_ID
from tests.test_technical_plan_fragment_editor import ScriptedEditorModel, tool_response


class TechnicalPlanRevisionAgentTests(TestCase):
    """真实执行内存回放及原生工具循环，仅替换外部模型。"""

    def setUp(self):
        """准备固定基线与可修复的前置值错误，不建立业务文件。"""
        self.plan = parse_source(render_source(_base_plan()))
        self.document = {"markdown": render_source(self.plan)}
        self.path = "/接口 greeting_contract"
        self.reference = "/页面依赖 home"
        self.request = "修改接口说明并保留其余内容。"
        self.valid = {"op": "replace", "path": self.path, "expectedBefore": "基线说明", "value": "最终说明"}
        self.invalid = {**self.valid, "expectedBefore": "错误旧值"}

    def _batch(self, operations):
        """构造绑定原稿与请求的 Chat 方案。"""
        return TechnicalPlanChangeSet.model_validate(_markdown_changeset(self.plan, self.request, operations))

    def _validate(self, document):
        """保留真实结构及跨对象引用校验。"""
        return technical_plan_content_errors(parse_source(document["markdown"]))

    def _run(self, responses, *, operations=None, requirement=None):
        """用真实 Agent 修复已有失败方案，最终从原始基线独立回放。"""
        model = ScriptedEditorModel(responses=responses)
        with (patch("app.agents.main.technical_plan_revision.create_chat_model", return_value=model), patch(
            "app.agents.main.technical_plan_revision.Settings.from_env", return_value=Settings(model_api_key="unused")),
        ):
            result = repair_technical_plan_changeset(
                requirement or {}, self.document, self.request,
                failed_changeset=self._batch(operations or [self.invalid]),
                failures=[{"errors": ["错误旧值"], "operations": [self.invalid]}], validate_candidate=self._validate,
            )
        patched = parse_source(apply_markdown_edits(self.document, result, request=self.request)["markdown"])
        self.assertTrue(all(set(names) == {"read_plan", "submit_operations", "repair_operation", "validate_plan", "finish_revision"}
                            for names in model.seen_tools))
        return patched, model

    def _finish(self, path=None):
        """成功核对工具直接结束，不再增加一次模型收尾调用。"""
        return tool_response("finish_revision", checks=[{
            "requirement": self.request, "evidence_paths": [path or self.path],
        }])

    def test_failed_slot_is_repaired_and_other_slots_survive(self):
        """仅纠正一个错误槽，保留其他槽，并在核对成功后直接结束。"""
        second = {"op": "replace", "path": "/架构",
                  "expectedBefore": self.plan["architecture"]["data"], "value": "本轮保留的数据说明"}
        original = deepcopy(self.document)
        result, model = self._run([
            tool_response("repair_operation", operation_index=0, error_index=0, operations=[self.valid]),
            self._finish(),
        ], operations=[self.invalid, second])
        self.assertEqual(result["api_contracts"][0]["endpoints"][0]["summary"], "最终说明")
        self.assertEqual(result["architecture"]["data"], "本轮保留的数据说明")
        self.assertEqual(len(model.seen_messages), 2)
        self.assertEqual(self.document, original)

    def test_global_reference_error_is_corrected_in_existing_slot(self):
        """全局引用错误在已有槽中纠正，不重新生成原始业务修改。"""
        invalid = {"op": "replace", "path": self.reference, "expectedBefore": _ENDPOINT_ID, "value": "missing"}
        result, model = self._run([
            tool_response("repair_operation", operation_index=0, error_index=0,
                          operations=[{**invalid, "value": _OTHER_ENDPOINT_ID}]),
            self._finish("/页面依赖 home"),
        ], operations=[invalid])
        self.assertEqual(result["pages"][0]["references"]["endpoint_dependencies"][0]["endpoint_id"], _OTHER_ENDPOINT_ID)
        self.assertIn("不存在的 Endpoint", model.seen_messages[0][0].content)

    def test_loop_preloads_inputs_without_application_secrets(self):
        """原规划、产品事实、失败操作和诊断一次提供，应用秘密不进入上下文。"""
        _, model = self._run([
            tool_response("repair_operation", operation_index=0, error_index=0, operations=[self.valid]),
            self._finish(),
        ], requirement={"application_config": {"secret": "SECRET_SENTINEL"}, "confirmed_product_plan": {"pages": []}})
        prompt = model.seen_messages[0][0].content
        for content in (self.document["markdown"], "只读产品事实", "当前操作槽", "当前诊断", "submit_operations"):
            self.assertIn(content, prompt)
        self.assertNotIn("SECRET_SENTINEL", prompt)

    def test_loop_keeps_original_graph_limit_without_new_model_cap(self):
        """纠错沿用原图上限，超过十二次模型调用后仍可完成修复。"""
        result, model = self._run([
            *[tool_response("validate_plan") for _ in range(13)],
            tool_response("repair_operation", operation_index=0, error_index=0, operations=[self.valid]),
            self._finish(),
        ])
        self.assertEqual(len(model.seen_messages), 15)
        self.assertEqual(result["api_contracts"][0]["endpoints"][0]["summary"], "最终说明")

    def test_consecutive_duplicate_repair_aborts_immediately(self):
        """模型连续重复提交相同无效纠错时立即中止，避免耗尽全部图步数。"""
        responses = [
            tool_response("repair_operation", operation_index=0, error_index=0, operations=[self.invalid])
            for _ in range(10)
        ]
        model = ScriptedEditorModel(responses=responses)
        with (patch("app.agents.main.technical_plan_revision.create_chat_model", return_value=model), patch(
            "app.agents.main.technical_plan_revision.Settings.from_env", return_value=Settings(model_api_key="unused")),
            self.assertRaisesRegex(ValueError, "重复提交相同无效操作"),
        ):
            repair_technical_plan_changeset(
                {}, self.document, self.request, failed_changeset=self._batch([self.invalid]),
                failures=[{"errors": ["错误旧值"], "operations": [self.invalid]}], validate_candidate=self._validate,
            )
        self.assertEqual(len(model.seen_messages), 3)

    def test_reply_without_finish_does_not_commit(self):
        """口头宣称成功不能跳过核对，内存修复不影响原基线。"""
        original = deepcopy(self.document)
        with self.assertRaisesRegex(ValueError, "不能用回复文字"):
            self._run([tool_response("repair_operation", operation_index=0, error_index=0, operations=[self.valid]),
                       AIMessage(content="已成功。")])
        self.assertEqual(self.document, original)

    def test_cancelled_run_cannot_start_repair_model(self):
        """统一停止边界阻止纠错循环调用模型。"""
        run_id = "technical-plan-repair-cancelled"
        workspace_process_registry.cancel_run(run_id)
        try:
            with TemporaryDirectory() as directory, bind_run_workers(run_id, directory):
                with self.assertRaisesRegex(RuntimeError, "当前运行已停止"):
                    self._run([AIMessage(content="不应执行")])
        finally:
            workspace_process_registry.allow_run(run_id)

    def test_cancelled_run_cannot_invoke_direct_chat(self):
        """Chat 生成与重试遵守统一停止边界，不会绕过原 Agent 的取消保护。"""
        run_id = "technical-plan-chat-cancelled"
        model = Mock()
        workspace_process_registry.cancel_run(run_id)
        try:
            with TemporaryDirectory() as directory, bind_run_workers(run_id, directory), patch(
                "app.agents.main.technical_plan_revision.create_chat_model", return_value=model,
            ):
                with self.assertRaisesRegex(RuntimeError, "当前运行已停止"):
                    plan_technical_plan_changeset({}, self.document, self.request)
            model.with_structured_output.assert_not_called()
        finally:
            workspace_process_registry.allow_run(run_id)

    def _generate(self, chat_side_effect, repair_side_effect=None):
        """通过真实生产入口运行重试，仅隔离外部模型与平台物化。"""
        with patch("app.agents.main.technical_plan_revision.plan_technical_plan_changeset",
                   side_effect=chat_side_effect) as chat, patch(
            "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
            side_effect=repair_side_effect,
        ) as repair, patch("app.agents.main.technical_plan_revision._materialize_revision",
            side_effect=lambda state, spec, baseline, document: {**document, "confirmation_status": "pending_user_confirmation"},
        ), patch("app.graph.nodes.planning._project_plan_validation_errors",
                 side_effect=lambda candidate, state: technical_plan_content_errors(candidate)):
            result = generate_technical_plan_revision({}, {}, self.plan, self.request, source=self.document["markdown"], output={})
        return result, chat, repair

    def test_first_chat_success_never_starts_loop(self):
        """简单修改直接通过，仍保持待确认状态。"""
        (candidate, errors), chat, repair = self._generate([self._batch([self.valid])])
        self.assertEqual(errors, [])
        self.assertEqual(candidate["confirmation_status"], "pending_user_confirmation")
        chat.assert_called_once()
        repair.assert_not_called()

    def test_second_chat_receives_operations_and_exact_error(self):
        """第二次 Chat 收到前一版操作及具体错误，不做无上下文重试。"""
        (_, errors), chat, repair = self._generate([self._batch([self.invalid]), self._batch([self.valid])])
        self.assertEqual(errors, [])
        self.assertEqual(chat.call_count, 2)
        feedback = chat.call_args.kwargs["feedback"][0]
        self.assertIn("旧原文不匹配", feedback)
        self.assertIn("错误旧值", feedback)
        repair.assert_not_called()

    def test_second_retry_can_succeed_without_entering_loop(self):
        """首次及第一次重试失败后，第二次重试仍有机会直接完成，不提前降级。"""
        second = self._batch([{**self.invalid, "expectedBefore": "第二个错误旧值"}])
        (_, errors), chat, repair = self._generate(
            [self._batch([self.invalid]), second, self._batch([self.valid])])
        self.assertEqual(errors, [])
        self.assertEqual(chat.call_count, 3)
        self.assertIn("第二个错误旧值", chat.call_args.kwargs["feedback"][0])
        repair.assert_not_called()

    def test_two_retries_fail_before_latest_proposal_and_all_errors_reach_loop(self):
        """首次和两次重试均失败才纠错，交接最后一次方案及全部诊断。"""
        latest = self._batch([{**self.invalid, "expectedBefore": "第二个错误旧值"}])
        (_, errors), chat, repair = self._generate(
            [self._batch([self.invalid]), self._batch([self.invalid]), latest], [self._batch([self.valid])])
        self.assertEqual(errors, [])
        self.assertEqual(chat.call_count, 3)
        repair.assert_called_once()
        self.assertEqual(repair.call_args.kwargs["failed_changeset"], latest)
        self.assertEqual(len(repair.call_args.kwargs["failures"]), 3)

    def test_bad_version_and_format_errors_enter_loop_without_stale_operations(self):
        """版本错误不能作为操作基线，混合格式错误仍交给 Agent 重新生成。"""
        stale = self._batch([self.valid]).model_copy(update={"base_sha256": "0" * 64})
        (candidate, errors), chat, repair = self._generate(
            [ValueError("格式错误"), stale, ValueError("无操作")], [self._batch([self.valid])])
        self.assertEqual(chat.call_count, 3)
        repair.assert_called_once()
        self.assertIsNone(repair.call_args.kwargs["failed_changeset"])
        self.assertEqual(len(repair.call_args.kwargs["failures"]), 3)
        self.assertEqual(errors, [])
        self.assertEqual(candidate["confirmation_status"], "pending_user_confirmation")

    def test_agent_can_replace_failed_batch_and_repair_new_operation(self):
        """原方案不适用时重拟整批操作，后续只修复新批次中的错误项。"""
        result, model = self._run([
            tool_response("submit_operations", operations=[{**self.invalid, "expectedBefore": "另一个错误"}]),
            tool_response("repair_operation", operation_index=0, error_index=0, operations=[self.valid]),
            self._finish(),
        ], operations=[self.invalid, self.invalid])
        self.assertIn("旧原文不匹配", model.seen_messages[1][-1].content)
        self.assertEqual(result["api_contracts"][0]["endpoints"][0]["summary"], "最终说明")

    def test_repair_failure_preserves_original_input(self):
        """纠错耗尽不交付半成品，也不修改原始规划。"""
        original = deepcopy(self.plan)
        (candidate, errors), _, repair = self._generate(
            [self._batch([self.invalid])] * 3, [ValueError("纠错达到上限")])
        self.assertIsNone(candidate)
        self.assertEqual(errors, ["纠错达到上限"])
        self.assertEqual(self.plan, original)
        repair.assert_called_once()

    def test_external_failure_propagates_without_retry_or_loop(self):
        """外部模型故障交回原恢复链，不伪装成可纠错的操作错误。"""
        with patch("app.agents.main.technical_plan_revision.plan_technical_plan_changeset",
                   side_effect=RuntimeError("模型断开")) as chat, patch(
            "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
        ) as repair:
            with self.assertRaisesRegex(RuntimeError, "模型断开"):
                generate_technical_plan_revision({}, {}, self.plan, self.request, source=self.document["markdown"], output={})
        chat.assert_called_once()
        repair.assert_not_called()

    def test_chat_is_one_structured_call_with_full_context(self):
        """直连沿用函数调用，只调用一次模型，不需要 Agent 补读规划。"""
        batch = MarkdownRevisionBatch(schemaVersion=1, baseSha256=self._batch([self.valid]).base_sha256,
                                      operations=[self.valid])
        model = Mock()
        model.with_structured_output.return_value.invoke.return_value = {"raw": AIMessage(content=""), "parsed": batch}
        settings = Settings(model_transport="direct", model_provider="openai")
        with patch("app.agents.main.technical_plan_revision.create_chat_model", return_value=model), patch(
            "app.agents.main.technical_plan_revision.Settings.from_env", return_value=settings,
        ), patch("app.agents.main.technical_plan_revision.create_agent") as agent:
            result = plan_technical_plan_changeset({}, self.document, self.request)
        self.assertEqual(result, batch.bind_request(self.request))
        model.with_structured_output.assert_called_once_with(MarkdownRevisionBatch, include_raw=True, method="function_calling")
        prompt = model.with_structured_output.return_value.invoke.call_args.args[0]
        self.assertIn(self.document["markdown"], prompt)
        agent.assert_not_called()

"""用原生 Agent 和真实内存工具验证技术修订的观察、局部修复与提交边界。"""

from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory

from langchain_core.messages import AIMessage, ToolMessage

from app.agents.main.technical_plan_revision import generate_technical_plan_revision, plan_technical_plan_changeset
from app.config import Settings
from app.services.technical_plan_changeset import apply_technical_plan_changeset, revision_document
from app.services.technical_plan_content_changes import technical_plan_content_errors, technical_plan_revision_binding_errors
from app.services.run_workers import bind_run_workers
from app.services.workspace_process_registry import workspace_process_registry
from tests.test_technical_plan_content_changes import _base_plan, _ENDPOINT_ID, _OTHER_ENDPOINT_ID
from tests.test_technical_plan_fragment_editor import ScriptedEditorModel, tool_response


class TechnicalPlanRevisionAgentTests(TestCase):
    """只替换模型响应，真实执行工具调度、逻辑编辑、完整校验和结束检查。"""

    def setUp(self):
        """准备独立基线，所有测试均不调用外部模型或写入业务文件。"""

        self.plan = _base_plan()
        self.document = revision_document(self.plan)
        self.path = f"/api_contracts/greeting_contract/endpoints/{_ENDPOINT_ID}/summary"
        self.reference = f"/pages/home/references/endpoint_dependencies/{_ENDPOINT_ID}"
        self.request = "修改接口说明并保留其余内容。"

    def _validate(self, document, effects):
        """保留真实全局结构和引用校验，不用固定成功结果掩盖工具失败。"""

        return technical_plan_content_errors({**self.plan, **document})

    def _run(self, responses, *, validate=None, requirement=None):
        """用一个本地模型运行完整 Agent 会话，最终从原基线回放累计操作。"""

        model = ScriptedEditorModel(responses=responses)
        settings = Settings(model_api_key="unused", model_name="test")
        with patch("app.agents.main.technical_plan_revision.create_chat_model", return_value=model) as create, patch(
            "app.agents.main.technical_plan_revision.Settings.from_env", return_value=settings,
        ):
            changeset = plan_technical_plan_changeset(requirement or {}, self.document, self.request,
                validate_candidate=validate or self._validate)
        create.assert_called_once()
        result, _ = apply_technical_plan_changeset(self.document, changeset, request=self.request)
        self.assertEqual(changeset.intents[0].source_text, self.request)
        self.assertTrue(all(set(names) == {"read_plan", "search_plan", "apply_plan_changes", "validate_plan", "finish_revision"}
                            for names in model.seen_tools))
        return result, model

    def _replace(self, path, before, after):
        """构造单次原子编辑调用，前置值始终显式提供。"""

        return tool_response("apply_plan_changes", operations=[{
            "op": "replace", "path": path, "expectedBefore": before, "value": after,
        }])

    def _finish(self, path):
        """提交完整原要求的最终证据路径，之后由模型正常结束。"""

        return [tool_response("validate_plan"), tool_response("finish_revision", checks=[{
            "requirement": self.request, "evidence_paths": [path],
        }]), AIMessage(content="已完成，等待确认。")]

    def test_reads_latest_draft_and_repairs_only_failed_batch(self):
        """一批成功后另一批失败，继续读取仍保留成功值且不会整批重新生成。"""

        original = deepcopy(self.document)
        result, model = self._run([
            tool_response("read_plan", path=self.path),
            self._replace(self.path, "基线说明", "第一项修改"),
            self._replace(self.path, "错误前置值", "失败修改"),
            tool_response("read_plan", path=self.path),
            self._replace(self.path, "第一项修改", "最终修改"),
            *self._finish(self.path),
        ])
        messages = [message for message in model.seen_messages[-1] if isinstance(message, ToolMessage)]
        self.assertIn('"value": "第一项修改"', next(message.content for message in reversed(messages) if message.name == "read_plan"))
        self.assertIn("前置值与当前内容不一致", json.dumps([message.content for message in messages], ensure_ascii=False))
        expected = deepcopy(original)
        expected["api_contracts"][0]["endpoints"][0]["summary"] = "最终修改"
        self.assertEqual(result, expected)
        self.assertEqual(self.document, original)

    def test_reference_identity_error_can_be_observed_and_corrected(self):
        """复现首页替换接口引用报错，Agent 按工具反馈改为显式字段编辑即可继续。"""

        before = {"endpoint_id": _ENDPOINT_ID}
        result, model = self._run([
            tool_response("search_plan", query=_ENDPOINT_ID),
            tool_response("read_plan", path=self.reference),
            self._replace(self.reference, before, {"endpoint_id": _OTHER_ENDPOINT_ID}),
            self._replace(self.reference + "/endpoint_id", _ENDPOINT_ID, _OTHER_ENDPOINT_ID),
            *self._finish(self.reference.rsplit("/", 1)[0]),
        ])
        self.assertEqual(result["pages"][0]["references"]["endpoint_dependencies"], [{"endpoint_id": _OTHER_ENDPOINT_ID}])
        messages = json.dumps([message.content for message in model.seen_messages[-1] if isinstance(message, ToolMessage)], ensure_ascii=False)
        self.assertIn("不能隐式改写稳定身份", messages)
        self.assertIn("endpoint_id", messages)

    def test_global_validation_feedback_returns_to_same_agent(self):
        """结构合法但引用不存在时，全局诊断返回原会话并在当前失败候选上修正。"""

        result, model = self._run([
            self._replace(self.reference + "/endpoint_id", _ENDPOINT_ID, "missing"),
            tool_response("validate_plan"),
            tool_response("read_plan", path="/pages/home/references/endpoint_dependencies/missing"),
            self._replace("/pages/home/references/endpoint_dependencies/missing/endpoint_id", "missing", _OTHER_ENDPOINT_ID),
            *self._finish("/pages/home"),
        ])
        messages = json.dumps([message.content for message in model.seen_messages[-1] if isinstance(message, ToolMessage)], ensure_ascii=False)
        self.assertIn("不存在的 Endpoint", messages)
        self.assertEqual(result["pages"][0]["references"]["endpoint_dependencies"][0]["endpoint_id"], _OTHER_ENDPOINT_ID)

    def test_edits_invalidate_prior_validation_and_early_finish_is_rejected(self):
        """编辑后必须重新校验，不能复用旧校验或最后一条口头成功回复。"""

        result, model = self._run([
            self._replace(self.path, "基线说明", "第一版"),
            tool_response("validate_plan"),
            self._replace(self.path, "第一版", "第二版"),
            tool_response("finish_revision", checks=[{"requirement": self.request, "evidence_paths": [self.path]}]),
            *self._finish(self.path),
        ])
        self.assertEqual(result["api_contracts"][0]["endpoints"][0]["summary"], "第二版")
        self.assertIn("不能跳过校验", json.dumps([message.content for message in model.seen_messages[-1] if isinstance(message, ToolMessage)], ensure_ascii=False))

    def test_upstream_writes_are_rejected_and_secrets_never_enter_context(self):
        """受控工具不能修改产品和配置，模型上下文不包含应用连接秘密。"""

        _, model = self._run([
            self._replace("/roles", [], ["illegal"]),
            tool_response("read_plan", path="/pages", source="product"),
            self._replace(self.path, "基线说明", "新说明"), *self._finish(self.path),
        ], requirement={"application_config": {"secret": "SECRET_SENTINEL"}, "confirmed_product_plan": {"pages": []}})
        content = json.dumps([message.content for message in model.seen_messages[-1]], ensure_ascii=False)
        self.assertNotIn("SECRET_SENTINEL", content)
        self.assertIn("不属于可编辑技术事实", content)

    def test_reply_without_finish_does_not_commit_partial_changes(self):
        """即使已有编辑且模型声称完成，缺少最终校验核对也不能交付候选。"""

        original = deepcopy(self.document)
        with self.assertRaisesRegex(ValueError, "不能用回复文字"):
            self._run([self._replace(self.path, "基线说明", "未完成"), AIMessage(content="成功。")])
        self.assertEqual(self.document, original)

    def test_model_exception_propagates_without_a_new_agent_retry(self):
        """连接失败保留原恢复语义，不重新启动另一个整批生成循环。"""

        with patch("app.agents.main.technical_plan_revision.plan_technical_plan_changeset", side_effect=RuntimeError("模型断开")) as plan:
            with self.assertRaisesRegex(RuntimeError, "模型断开"):
                generate_technical_plan_revision({}, {}, self.plan, self.request)
        plan.assert_called_once()

    def test_cancelled_run_cannot_start_revision_model_or_tools(self):
        """沿用统一停止边界，已停止的规划不会再调用模型或提交内存修改。"""

        run_id = "technical-plan-revision-cancelled"
        workspace_process_registry.cancel_run(run_id)
        try:
            with TemporaryDirectory() as directory, bind_run_workers(run_id, directory):
                with self.assertRaisesRegex(RuntimeError, "当前运行已停止"):
                    self._run([AIMessage(content="不应执行。")])
        finally:
            workspace_process_registry.allow_run(run_id)

    def test_merging_endpoint_must_keep_remote_business_action(self):
        """删除发布接口时必须改绑编辑接口，不能靠本地动作通过修订校验。"""

        reference = self.document["pages"][0]["references"]
        reference["action_implementations"] = [{"actionId": "publish_article", "endpointId": _ENDPOINT_ID}]
        product = {"pages": [{"pageId": "home", "actions": [{"actionId": "publish_article", "behavior": {"type": "business"}}]}]}

        def validate(document, effects):
            """组合真实引用检查与修订保留规则，验证工具能看到业务降级诊断。"""

            return [*self._validate(document, effects), *technical_plan_revision_binding_errors(self.document, document, product)]

        action_path = "/pages/home/references/action_implementations/publish_article"
        result, model = self._run([
            tool_response("apply_plan_changes", operations=[{"op": "remove", "path": action_path,
                "expectedBefore": reference["action_implementations"][0]}]),
            tool_response("validate_plan"),
            tool_response("apply_plan_changes", operations=[{"op": "add", "path": action_path,
                "value": {"actionId": "publish_article", "endpointId": _OTHER_ENDPOINT_ID}}]),
            self._replace(self.reference + "/endpoint_id", _ENDPOINT_ID, _OTHER_ENDPOINT_ID),
            *self._finish(action_path),
        ], validate=validate, requirement={"confirmed_product_plan": product})
        self.assertEqual(result["pages"][0]["references"]["action_implementations"][0]["endpointId"], _OTHER_ENDPOINT_ID)
        content = json.dumps([message.content for message in model.seen_messages[-1] if isinstance(message, ToolMessage)], ensure_ascii=False)
        self.assertIn("不能删除其实现后降为本地操作", content)

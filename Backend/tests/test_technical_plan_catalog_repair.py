"""验证可选业务接口绑定仍保留引用校验、局部重试和持久化。"""

from copy import deepcopy
import json
import tempfile
from unittest import TestCase
from unittest.mock import patch

from app.agents.main import planner
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_generation_validation import validate_catalog, validate_page
from app.graph.nodes.planning import _generate_valid_technical_plan
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from tests.test_technical_plan_modular_generation import modular_fixture, fragment_outputs
from tests.technical_plan_markdown_fixture import model_text
from tests.technical_plan_catalog_fixture import catalog_responses


class TechnicalPlanCatalogRepairTests(TestCase):
    """只替换外部模型输出，执行实际覆盖校验、缓存和重试入口。"""

    def setUp(self):
        """准备三个页面及不应触发目录失效的模型审查报告。"""

        self.requirement, self.catalog, self.contracts, self.pages = modular_fixture()
        self.original = deepcopy(self.requirement)
        self.issue = {"catalog_issue": {"pageId": "customers", "kind": "initial_load",
            "actionId": None, "stepId": None, "reason": "模型认为不应实现该页面操作。"}}

    def _invoke(self, values, calls):
        """记录真实阶段并按队列返回模型输出。"""

        responses = iter(values)

        def invoke(prompt):
            """以受控片段替换远端模型，不替换片段校验。"""

            calls.append(prompt)
            return model_text(next(responses))

        return invoke

    def test_catalog_rejects_invalid_declared_bindings(self):
        """已填写的重复或越界绑定在生成 Contract 前即被拒绝。"""

        for kind in ("duplicate", "unknown_action", "unknown_endpoint", "wrong_page"):
            with self.subTest(kind=kind):
                catalog = deepcopy(self.catalog)
                if kind == "duplicate":
                    catalog["action_bindings"].append(deepcopy(catalog["action_bindings"][0]))
                elif kind == "unknown_action":
                    catalog["action_bindings"][0]["actionId"] = "not_declared"
                elif kind == "unknown_endpoint":
                    catalog["action_bindings"][0]["endpointId"] = "not_declared"
                else:
                    catalog["contracts"][0]["page_ids"] = ["order_detail"]
                with self.assertRaises(ValueError):
                    validate_catalog(catalog, self.requirement["confirmed_product_plan"])

    def test_catalog_allows_empty_or_partial_business_bindings(self):
        """业务动作存在时仍允许空目录和只绑定部分业务步骤。"""

        empty = {"entities": [], "contracts": [], "action_bindings": []}
        self.assertEqual(validate_catalog(empty, self.requirement["confirmed_product_plan"]), empty)
        catalog = deepcopy(self.catalog)
        catalog["action_bindings"] = [b for b in catalog["action_bindings"] if b["stepId"] is None]
        self.assertEqual(validate_catalog(catalog, self.requirement["confirmed_product_plan"]), catalog)

    def test_report_and_page_json_are_rejected_without_replanning(self):
        """审查报告和嵌套 JSON 都没有有效的表格坐标，拒绝后不重发页面。"""
        initial = catalog_responses(self.catalog)
        for output in (self.issue, {"pages": [self.pages[-1]]}):
            with self.subTest(value=output):
                calls, progress = [], {}
                with self.assertRaisesRegex(PlanningFragmentFailed, "无法准确"):
                    generate_technical_plan_sections(self.requirement,
                        invoke=self._invoke([*initial[:-1], output], calls), fragments=progress)
                self.assertEqual(len(calls), len(initial))
                self.assertEqual(progress["pending"]["text"], model_text(output))
                self.assertNotIn("catalog", progress["completed"])
                self.assertEqual(self.requirement, self.original)

    def test_invalid_mapping_keeps_durable_modules_for_explicit_retry(self):
        """映射失败保留前置目录与已完成页面，显式重试从未完成映射继续。"""

        with tempfile.TemporaryDirectory() as workspace:
            requirement = {**self.requirement, "technical_plan_generation_workspace": workspace}
            initial = catalog_responses(self.catalog)
            calls = []
            bad = model_text(initial[-1]).replace("| load |", "| missing |")
            with self.assertRaises(PlanningFragmentFailed) as caught:
                generate_technical_plan_sections(requirement,
                    invoke=self._invoke([*initial[:-1], bad, *[self.issue] * 3], calls))
            self.assertEqual(caught.exception.attempts, 4)
            store = TechnicalPlanFragmentStore(workspace)
            digest = json.loads(store.path.read_text())["inputSha256"]
            retained = store.load(digest)
            self.assertNotIn("catalog", retained)
            self.assertEqual(sum(":bindings:" in key for key in retained), 2)
            self.assertEqual(sum(":endpoints:" in key for key in retained), 2)
            resumed = []
            values = [model_text(initial[-1]).splitlines()[-1], *[{"api_contracts": [contract]} for contract in self.contracts]]
            result = generate_technical_plan_sections(requirement, invoke=self._invoke(values, resumed))
            self.assertEqual(result["pages"], self.pages)
            self.assertEqual(len(resumed), 3)
            self.assertIn("| missing |", resumed[0])

    def test_binding_report_failure_does_not_expand_outer_budget(self):
        """映射报告耗尽原片段预算后停止，不重建接口目录或叠加外层重试。"""

        initial = catalog_responses(self.catalog)
        outputs = [model_text(value) for value in [*initial[:-1], self.issue]]
        progress = {}
        with patch.object(planner, "_invoke_prompt_with_chat_model", side_effect=outputs) as model, patch(
                "app.graph.nodes.planning._planning_token_callback"):
            plan, errors, _ = _generate_valid_technical_plan({}, self.requirement, None,
                generation_fragments=progress)
        self.assertIsNone(plan)
        self.assertIn("已尝试 1 次", errors[0])
        self.assertEqual(model.call_count, len(outputs))
        self.assertNotIn("catalog_repair", progress["completed"])
        self.assertTrue(any(key.startswith("catalog-part:") for key in progress["completed"]))

    def test_confirmed_product_prose_does_not_add_a_separate_semantic_gate(self):
        """已确认动作的文字不触发额外目录审查，也不改变产品事实。"""

        action = self.requirement["confirmed_product_plan"]["pages"][0]["actions"][0]
        action["name"] = "查看详情"
        action["description"] = "仅展示按钮，本期不实现点击逻辑。"
        action["behavior"]["expectedResult"] = "本期不执行点击后的业务逻辑。"
        before = deepcopy(self.requirement)
        calls = []
        values = fragment_outputs(self.catalog, self.contracts, self.pages)
        result = generate_technical_plan_sections(self.requirement, invoke=self._invoke(values, calls))
        self.assertEqual(result["pages"], self.pages)
        self.assertEqual(self.requirement, before)
        self.assertFalse(any("catalog_issue" in prompt for prompt in calls))

    def test_page_allows_missing_binding_but_rejects_unknown_endpoint(self):
        """业务动作未选择接口时允许通过，已填写的未知接口仍被拒绝。"""

        product_page = self.requirement["confirmed_product_plan"]["pages"][0]
        page = deepcopy(self.pages[0])
        page["references"]["action_implementations"] = []
        self.assertEqual(validate_page({"pages": [page]}, product_page, self.contracts), page)
        page = deepcopy(self.pages[0])
        page["references"]["action_implementations"][0]["endpointId"] = "missing.read"
        with self.assertRaisesRegex(ValueError, "不存在的 endpoint"):
            validate_page({"pages": [page]}, product_page, self.contracts)

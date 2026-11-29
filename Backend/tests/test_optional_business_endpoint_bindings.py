"""验证业务动作可由前端实现，并保持已填写接口引用的严格校验。"""

from copy import deepcopy
import json
from unittest import TestCase

from app.agents.main.technical_plan_catalog_parts_validation import validate_registry
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_generation_validation import validate_page
from app.services.page_implementation_contract import (
    build_page_implementation_contracts, validate_page_implementation_contracts,
)
from app.services.project_plan import create_technical_plan
from tests.test_technical_plan_modular_generation import modular_fixture


class OptionalBusinessEndpointBindingsTests(TestCase):
    """覆盖无接口规划、混合业务步骤和错误引用在完整候选中的处理。"""

    def setUp(self):
        """准备已有接口与产品动作，所有模型调用均由本地受控响应替换。"""

        self.requirement, self.catalog, self.contracts, self.pages = modular_fixture()
        self.product = self.requirement["confirmed_product_plan"]

    def test_frontend_filter_completes_generation_and_validation_without_api(self):
        """纯前端筛选保留 business 分类，空目录一路生成到合法的本地运行时绑定。"""

        product_page = deepcopy(self.product["pages"][0])
        product_page["actions"][0]["behavior"]["expectedResult"] = "按名称筛选项目内的固定咖啡数据。"
        self.product["pages"] = [product_page]
        page = {"pageId": product_page["pageId"], "references": {
            "endpoint_dependencies": [], "action_implementations": [],
        }}
        responses = iter([{"entities": []}, {"contracts": []}, {"action_bindings": []}, {"pages": [page]}])
        prompts = []

        def invoke(prompt):
            """记录真实生成阶段，返回无实体、无接口和无接口绑定的模型结果。"""

            prompts.append(prompt)
            return json.dumps(next(responses), ensure_ascii=False)

        sections = generate_technical_plan_sections(self.requirement, invoke=invoke)
        plan = create_technical_plan(self.requirement, agent_plan=sections)
        self.assertEqual(len(prompts), 4)
        self.assertEqual(plan["api_contracts"], [])
        self.assertEqual(validate_page_implementation_contracts(plan, self.product), [])
        binding = build_page_implementation_contracts(plan, self.product, {})[0]["actionBindings"][0]
        self.assertEqual(binding, {"actionId": "refresh", "bindingType": "local",
            "localEffect": "按名称筛选项目内的固定咖啡数据。", "actionName": "刷新", "uiControlRefs": []})
        self.assertEqual(product_page["actions"][0]["behavior"]["type"], "business")
        for prompt in prompts:
            self.assertIn("纯前端动作可以没有接口绑定", prompt)

    def test_registry_can_cover_only_pages_that_use_api(self):
        """部分页面需要接口时，仅覆盖这些页面的分组也可通过。"""

        contract = self.catalog["contracts"][0]
        registry = {"contracts": [{key: deepcopy(contract[key]) for key in (
            "id", "name", "entity_ids", "base_path", "page_ids",
        )}]}
        self.assertEqual(validate_registry(registry, self.product, entities=self.catalog["entities"]), registry)

    def test_sequence_keeps_api_step_and_compiles_unbound_business_step_locally(self):
        """组合动作可同时包含接口步骤、本地业务步骤和原有界面步骤。"""

        product_page = self.product["pages"][-1]
        product_page["actions"][0]["behavior"]["steps"].insert(1, {
            "stepId": "filter", "type": "business", "expectedResult": "在前端按名称筛选客户。",
        })
        plan = {"artifact_type": "technical-plan", "api_contracts": self.contracts, "pages": self.pages}
        self.assertEqual(validate_page_implementation_contracts(plan, self.product), [])
        binding = build_page_implementation_contracts(plan, self.product, {})[-1]["actionBindings"][0]
        self.assertEqual(binding["steps"], [
            {"type": "endpoint", "endpointId": "customers_api.read"},
            {"type": "local", "localEffect": "在前端按名称筛选客户。"},
            {"type": "local", "localEffect": "展开详情区域。"},
        ])
        self.pages[-1]["references"] = {"endpoint_dependencies": [], "action_implementations": []}
        self.assertEqual(validate_page_implementation_contracts(plan, self.product), [])
        steps = build_page_implementation_contracts(plan, self.product, {})[-1]["actionBindings"][0]["steps"]
        self.assertTrue(all(step["type"] == "local" for step in steps))

    def test_declared_sequence_bindings_still_reject_invalid_references(self):
        """接口、动作、步骤、重复项及依赖错误仍在片段和最终候选中被拒绝。"""

        for kind in ("endpoint", "action", "step", "duplicate_step", "dependency", "direct_shape"):
            with self.subTest(kind=kind):
                page = deepcopy(self.pages[-1])
                implementation = page["references"]["action_implementations"][0]
                step = implementation["stepBindings"][0]
                if kind == "endpoint":
                    step["endpointId"] = "missing.read"
                elif kind == "action":
                    implementation["actionId"] = "unknown_action"
                elif kind == "step":
                    step["stepId"] = "show"
                elif kind == "duplicate_step":
                    implementation["stepBindings"].append(deepcopy(step))
                elif kind == "dependency":
                    page["references"]["endpoint_dependencies"] = []
                else:
                    implementation.pop("stepBindings")
                    implementation["endpointId"] = "missing.read"
                with self.assertRaises(ValueError):
                    validate_page({"pages": [page]}, self.product["pages"][-1], self.contracts)
                plan = {"artifact_type": "technical-plan", "api_contracts": self.contracts,
                    "pages": [*self.pages[:-1], page]}
                self.assertTrue(validate_page_implementation_contracts(plan, self.product))

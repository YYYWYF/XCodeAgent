"""复现真实分页 Schema 漏声明共享引用导致三轮字段重试空转的问题。"""

from copy import deepcopy
import json
import tempfile
from unittest import TestCase
from unittest.mock import patch

from app.agents.main import planner
from app.agents.main.technical_plan_contract_batch_validation import SchemaPlanRepairRequired, validate_schema_fields
from app.agents.main.technical_plan_contract_batch_prompts import schema_fields_prompt
from app.agents.main.technical_plan_contract_budget import contract_part_prefix
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.graph.nodes.planning import _generate_valid_technical_plan
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from tests.technical_plan_markdown_fixture import formal_contracts, model_text, plan_text
from tests.test_technical_plan_contract_batches import BatchModel, after_truncation, batch_fixture, truncate_whole_order
from tests.test_technical_plan_modular_generation import modular_fixture


def reference_fixture():
    """订单大契约遗漏已注册引用，客户小契约先完成用于核验无关片段保留。"""

    requirement, catalog, order, page, bad = batch_fixture()
    other_requirement, other_catalog, other_contracts, other_pages = modular_fixture()
    customer = other_contracts[1]
    catalog["entities"].append(other_catalog["entities"][1])
    catalog["contracts"].insert(0, other_catalog["contracts"][1])
    catalog["action_bindings"].extend(binding for binding in other_catalog["action_bindings"] if binding["pageId"] == "customers")
    requirement["confirmed_product_plan"]["pages"].append(other_requirement["confirmed_product_plan"]["pages"][2])
    order["schemas"]["Output"]["properties"]["details"] = {"type": "array", "items": {"$ref": "Detail"}, "description": "订单详情集合。"}
    order["schemas"]["Detail"] = {"type": "object", "properties": {
        "code": {"type": "string", "description": "订单编号。"}}}
    bad["schemas"][0]["fields"].append("details")
    bad["schemas"].append({"name": "Detail", "base": {"type": "object"}, "fields": ["code"], "required": [], "references": []})
    good = deepcopy(bad)
    good["schemas"][0]["references"] = ["Detail"]
    return requirement, catalog, order, page, customer, other_pages[2], bad, good


def routed_model(catalog, order, page, customer, plan):
    """只替换两个模块的模型输出，目录、字段、预算和存储使用生产实现。"""

    model = BatchModel(catalog, order, page, plan)

    def invoke(prompt, **kwargs):
        """按实际目标返回客户契约或订单分批响应，页面映射复用目录生成逻辑。"""

        stage = prompt.splitlines()[0]
        if "单个 API Contract" in stage:
            model.prompts.append(prompt)
            return model_text({"api_contracts": [customer]})
        return model(prompt)

    return model, invoke


class TechnicalPlanSchemaReferenceRepairTests(TestCase):
    """已注册但漏登记的引用重建目录；真正未知的引用仍在原字段阶段拒绝。"""

    def test_invalid_frozen_pagination_is_discarded_and_replanned_after_restart(self):
        """必填目录及字段类型错误都撤下所属候选，磁盘续跑重新生成 Schema 而不重复目录。"""

        for issue in ("required", "type"):
            with self.subTest(issue=issue), tempfile.TemporaryDirectory() as workspace:
                requirement, catalog, contract, page, plan = batch_fixture()
                requirement["technical_plan_generation_workspace"] = workspace
                old_id, new_id = catalog["contracts"][0]["endpoints"][0]["id"], "orders.list"
                catalog["contracts"][0]["endpoints"][0]["id"] = new_id
                contract["endpoints"][0]["id"] = new_id
                plan["endpoint_refs"][0]["endpointId"] = new_id
                for binding in [*catalog["action_bindings"], *page["references"]["action_implementations"]]:
                    if binding["endpointId"] == old_id:
                        binding["endpointId"] = new_id
                for dependency in page["references"]["endpoint_dependencies"]:
                    if dependency["endpoint_id"] == old_id:
                        dependency["endpoint_id"] = new_id
                contract["endpoints"][0]["parameters"] = [
                    {"name": name, "in": "query", "required": False, "schema": {"type": "integer"}}
                    for name in ("current", "pageSize")]
                properties = {name: {"type": "integer", "description": "分页数值。"}
                    for name in ("total", "pageSize", "current")}
                properties["list"] = {"type": "array", "items": {"type": "string"}, "description": "订单结果。"}
                contract["schemas"] = {"Output": {"type": "object", "properties": properties}}
                plan["schemas"][0].update(fields=list(properties), required=[])
                good_contract, good_plan = deepcopy(contract), deepcopy(plan)
                if issue == "required":
                    # 只用于响应的字段不得声明必填，错误目录会在冻结前被拒绝。
                    plan["schemas"][0]["required"] = ["pageSize"]
                else:
                    properties["total"]["type"] = "string"
                model = BatchModel(catalog, contract, page, plan)
                expected = (PlanningFragmentFailed, "未用于请求体") if issue == "required" else (SchemaPlanRepairRequired, "冻结 Schema 响应")
                def invalid(prompt):
                    """模拟目录行连续修正失败，保留首次及当前版本。"""
                    if prompt.startswith("技术规划局部修复"):
                        self.assertIn("| Output |", prompt)
                        return "非法行"
                    return model(prompt)

                with self.assertRaisesRegex(*expected):
                    after_truncation(requirement, invoke=invalid)
                store = TechnicalPlanFragmentStore(workspace)
                digest = json.loads(store.path.read_text())["inputSha256"]
                prefix = contract_part_prefix(contract["id"])
                self.assertEqual(set(store.load(digest)), {"catalog", prefix + "mode"})
                self.assertEqual(model.endpoint_groups, [], "接口阶段没有 Schema 修改权限，不能空转重试")
                resumed = BatchModel(catalog, good_contract, page, good_plan)
                def repair_row(prompt):
                    """恢复时只更正目录中的一行，不重发已生成的类型目录。"""
                    if prompt.startswith("技术规划局部修复"):
                        return next(line for line in plan_text(good_plan).splitlines() if line.startswith("| Output |"))
                    return resumed(prompt)

                result = generate_technical_plan_sections(requirement, invoke=repair_row)
                self.assertEqual(result["api_contracts"], [good_contract])
                self.assertFalse(any("contract_schema_plan" in prompt.splitlines()[0] for prompt in resumed.prompts))
                self.assertFalse(any("catalog" in prompt.splitlines()[0] for prompt in resumed.prompts))

    def test_missing_registered_reference_updates_only_its_directory_entry(self):
        """准确补齐已注册的引用，重启后保留完整字段和其他 Contract。"""

        requirement, catalog, order, page, customer, customer_page, bad, good = reference_fixture()
        model, invoke = routed_model(catalog, order, page, customer, bad)
        prefix = contract_part_prefix(order["id"])
        with tempfile.TemporaryDirectory() as workspace:
            requirement["technical_plan_generation_workspace"] = workspace
            after_truncation(requirement, invoke=invoke)
            store = TechnicalPlanFragmentStore(workspace)
            digest = json.loads(store.path.read_text())["inputSha256"]
            retained = store.load(digest)
            self.assertEqual(retained[prefix + "plan"], good)
            self.assertEqual(retained["contract:customers_api"], customer)
            resumed, invoke = routed_model(catalog, order, page, customer, good)
            result = generate_technical_plan_sections(requirement, invoke=invoke)
            self.assertEqual(result["api_contracts"], [customer, order])
            self.assertEqual(result["pages"], [page, customer_page])
            self.assertFalse(any("catalog" in prompt.splitlines()[0] or "单个 API Contract" in prompt.splitlines()[0]
                for prompt in resumed.prompts))
            self.assertEqual(resumed.prompts, [])
            self.assertEqual(store.load(digest)[prefix + "plan"], good)

    def test_existing_reference_needs_no_model_replay(self):
        """已有的引用不需要模型重写目录。"""

        requirement, catalog, order, page, customer, customer_page, bad, good = reference_fixture()
        model, invoke = routed_model(catalog, order, page, customer, bad)
        plans = []

        def repair(prompt, **kwargs):
            """首份目录遗漏引用，不应再向模型索取整个目录。"""

            truncate_whole_order(prompt)
            if "contract_schema_plan" in prompt.splitlines()[0]:
                plans.append(prompt)
                self.assertEqual(len(plans), 1)
            return invoke(prompt)

        with patch.object(planner, "_invoke_prompt_with_chat_model", side_effect=repair), patch(
                "app.graph.nodes.planning._project_plan_validation_errors", return_value=[]), patch(
                "app.graph.nodes.planning._planning_token_callback"):
            result, errors, _ = _generate_valid_technical_plan({}, requirement, None)
        self.assertIsNotNone(result, errors)
        self.assertEqual(result["api_contracts"], formal_contracts([customer, order]))
        self.assertEqual(len(plans), 1)
        self.assertEqual(sum("单个 API Contract" in prompt.splitlines()[0] for prompt in model.prompts), 1)
        mappings = [prompt for prompt in model.prompts if "catalog_bindings" in prompt.splitlines()[0]]
        self.assertEqual(len(mappings), 2, "修复契约不能重复生成两个页面的接口映射。")
        self.assertEqual(result["pages"], [page, customer_page])
        for prompt in mappings:
            self.assertNotIn("Output.references", prompt)
            self.assertIn(requirement["planning_adjustment_request"], prompt)

    def test_unregistered_reference_does_not_request_directory_rebuild(self):
        """字段捏造名称属于当前字段错误，不能借此撤下整个冻结目录。"""

        _, catalog, order, _, _, _, bad, _ = reference_fixture()
        with self.assertRaisesRegex(ValueError, "未注册名称.*OtherContractSchema") as caught:
            validate_schema_fields({"properties": {"code_0": {"$ref": "OtherContractSchema"}}},
                schema=bad["schemas"][0], fields=["code_0"], catalog=catalog, spec=catalog["contracts"][1], plan=bad)
        self.assertNotIsInstance(caught.exception, SchemaPlanRepairRequired)

    def test_qualified_ref_is_rejected_and_prompt_supplies_exact_bare_examples(self):
        """OpenAPI 前缀不能作为别名接受；提示提供当前注册名供类型列选用。"""

        requirement, catalog, _, _, _, _, bad, _ = reference_fixture()
        spec, schema = catalog["contracts"][1], bad["schemas"][0]
        prompt = schema_fields_prompt(requirement, catalog, spec, bad, schema, ["code_0"])
        context = next(json.loads(line) for line in reversed(prompt.splitlines()) if line.startswith("{"))
        self.assertEqual([item["name"] for item in context["registry"]], [item["name"] for item in bad["schemas"]])
        with self.assertRaisesRegex(ValueError, "禁止 #/components/schemas/") as caught:
            validate_schema_fields({"properties": {"code_0": {"$ref": "#/components/schemas/Detail"}}},
                schema=schema, fields=["code_0"], catalog=catalog, spec=spec, plan=bad)
        self.assertNotIsInstance(caught.exception, SchemaPlanRepairRequired)

"""验证页面只生成一次映射表，首屏、刷新以及组合步骤由程序编译。"""

from copy import deepcopy
from unittest import TestCase

from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_catalog_parts_validation import validate_page_bindings
from app.agents.main.technical_plan_page_bindings import parse_page_bindings, compile_page_bindings
from tests.test_technical_plan_modular_generation import modular_fixture, fragment_outputs


HEADER = """| 操作 | 步骤 | 接口 | 首屏加载 | 其他调用时机 |
| --- | --- | --- | --- | --- |
"""


class PageBindingTests(TestCase):
    """用真实目录和 Markdown 校验器检查绑定语义与模型调用次数。"""

    def setUp(self):
        """准备带有独立模块、共享查询和组合动作的产品。"""
        self.requirement, self.catalog, self.contracts, self.pages = modular_fixture()
        self.product = self.requirement["confirmed_product_plan"]["pages"]
        self.endpoints = {ep["id"]: ep for c in self.contracts for ep in c["endpoints"]}

    def compile(self, index, text):
        """依次完成映射表抽取、目录校验和最终装配。"""
        page = self.product[index]
        value = parse_page_bindings(text, page["pageId"])
        validated = validate_page_bindings(value, page=page, catalog=self.catalog)
        return compile_page_bindings(page, validated["action_bindings"], self.endpoints)["references"]

    def test_real_split_read_and_action_share_one_dependency(self):
        """复现工单首页的首屏查询与动作分行，操作行留空时机也要保留映射。"""
        text = HEADER + """| | | orders_api.read | 是 | 筛选后刷新 |
| refresh | | orders_api.read | 否 | |
| | | customers_api.read | 否 | 打开客户选择框时 |"""
        refs = self.compile(0, text)
        self.assertEqual(refs["action_implementations"], [{"actionId": "refresh", "endpointId": "orders_api.read"}])
        first, second = refs["endpoint_dependencies"]
        self.assertTrue(first["required_for_initial_load"])
        self.assertEqual(first["trigger"], "进入页面时；筛选后刷新；执行「刷新」时")
        self.assertEqual(second, {"endpoint_id": "customers_api.read", "usage": "查询客户",
            "required_for_initial_load": False, "trigger": "打开客户选择框时"})

    def test_shared_endpoint_for_multiple_steps_and_actions(self):
        """多步骤共用接口时按产品顺序保留步骤，去重时机，不绑定界面步骤。"""
        page = self.product[2]
        steps = page["actions"][0]["behavior"]["steps"]
        steps.append({**steps[0], "stepId": "reload"})
        page["actions"].append({**deepcopy(self.product[0]["actions"][0]), "actionId": "search"})
        text = HEADER + """| search | | customers_api.read | 否 | 搜索时 |
| refresh | reload | customers_api.read | 否 | 刷新时 |
| refresh | load | customers_api.read | 是 | 刷新时 |"""
        refs = self.compile(2, "### 客户\n\n" + text.replace("\n", "\r\n"))
        self.assertEqual(refs["action_implementations"], [
            {"actionId": "refresh", "stepBindings": [
                {"stepId": "load", "endpointId": "customers_api.read"},
                {"stepId": "reload", "endpointId": "customers_api.read"}]},
            {"actionId": "search", "endpointId": "customers_api.read"},
        ])
        self.assertEqual(len(refs["endpoint_dependencies"]), 1)
        self.assertEqual(refs["endpoint_dependencies"][0]["trigger"], "进入页面时；搜索时；刷新时")

    def test_read_only_and_local_pages_do_not_need_a_second_model_pass(self):
        """没有业务按钮仍可加载首屏，显式无接口不补读，成功后复用验证过的映射。"""
        self.product[0]["actions"] = []
        outputs = fragment_outputs(self.catalog, self.contracts, self.pages)
        outputs[5:7] = [HEADER + "| | | orders_api.read | 是 | |", "无"]
        prompts, progress = [], {}

        def invoke(prompt):
            """任何额外模型调用都会耗尽队列并使测试失败。"""
            prompts.append(prompt.splitlines()[0])
            return outputs.pop(0)

        result = generate_technical_plan_sections(self.requirement, invoke=invoke, fragments=progress)
        first, second, third = [p["references"] for p in result["pages"]]
        self.assertEqual(first["action_implementations"], [])
        self.assertTrue(first["endpoint_dependencies"][0]["required_for_initial_load"])
        self.assertEqual(second, {"endpoint_dependencies": [], "action_implementations": []})
        self.assertEqual(third, self.pages[2]["references"])
        self.assertEqual(sum("catalog_bindings" in p for p in prompts), 3)
        self.assertFalse(any(p.startswith("生成阶段：page") for p in prompts))
        self.assertEqual(outputs, [])
        self.assertEqual(generate_technical_plan_sections(self.requirement, invoke=invoke, fragments=progress), result)

    def test_invalid_table_or_slot_never_silently_disappears(self):
        """未知引用、错误时机、虚构步骤、重复业务槽位必须在当前映射阶段报错。"""
        row = "| refresh | | orders_api.read | 是 | |"
        for bad in (
            "", "无\n\n" + HEADER + row, HEADER + row + "\n" + row, HEADER + row + "多余 |",
            HEADER + "| | load | orders_api.read | 是 | |", HEADER + "| | | orders_api.read | 否 | |",
            HEADER + row.replace("是", "可能"), HEADER + row.replace("refresh", "unknown"),
            HEADER + row.replace("orders_api.read", "customers_api.read"),
            HEADER + row.replace("orders_api.read", "unknown"), HEADER + row.replace("是", "否").replace("| 否 | |", "| 否 | refresh |"),
        ):
            with self.subTest(text=bad), self.assertRaises(ValueError):
                self.compile(0, bad)
        with self.assertRaises(ValueError):
            self.compile(2, HEADER + "| refresh | show | customers_api.read | 是 | |")
        self.catalog["contracts"][0]["endpoints"][0]["method"] = "DELETE"
        with self.assertRaisesRegex(ValueError, "首屏"):
            self.compile(0, HEADER + row)

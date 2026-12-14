"""覆盖真实模型返回的文档分组、数值说明及其与结构化约束的冲突。"""

from copy import deepcopy
from unittest import TestCase

from app.agents.main.technical_plan_contract_batch_prompts import (
    endpoint_batch_prompt, schema_fields_prompt, schema_plan_prompt,
)
from app.agents.main.technical_plan_contract_markdown import parse_contract, parse_endpoints, parse_fields, parse_plan
from app.agents.main.technical_plan_generation_prompts import contract_prompt
from app.agents.main.technical_plan_markdown_fields import field_schema
from tests.technical_plan_markdown_fixture import endpoints_text, plan_text
from tests.test_technical_plan_contract_batches import batch_fixture
from tests.test_technical_plan_contract_markdown import NESTED, SPEC, SPECIAL, compile_example


class ContractOutlineTests(TestCase):
    """只按业务章节识别边界，额外排版不能改变契约或遮蔽错误。"""

    def test_real_output_with_headings_and_quantity_in_description(self):
        """保留模型的总标题和说明，提取嵌套数组内的最小值。"""
        source = NESTED.replace("必填 | 最小值", "必填 | 说明").replace(
            "quantity | integer | 是 | 1", "quantity | integer | 是 | 数量，最小为 1")
        raw = "## 订单试算 API Contract\n\n分组登录：否\n\n" + source
        expected = compile_example(NESTED)
        expected["schemas"]["Item"]["properties"]["quantity"]["description"] = "数量，最小为 1"
        self.assertEqual(compile_example(raw), expected)
        grouped = "# 试算\n\n## 订单服务\n\n分组登录：否\n\n### 预览\n\n" + source.replace("###", "#####")
        self.assertEqual(compile_example("```md\n" + grouped.replace("\n", "\r\n") + "\n```"), expected)

    def test_grouped_endpoints_with_different_heading_levels(self):
        """章节层级整体移动或接口间出现业务分组都不会合并两个接口。"""
        _, catalog, contract, _, plan = batch_fixture(count=2)
        endpoints = catalog["contracts"][0]["endpoints"]
        first, second = [endpoints_text([item]) for item in contract["endpoints"]]
        text = "# 订单\n## 读取\n" + first.replace("###", "####") + "\n\n## 详情\n" + second.replace("###", "#####")
        self.assertEqual(parse_endpoints(text, endpoints, plan, False)["endpoints"], contract["endpoints"])
        with self.assertRaisesRegex(ValueError, "缺少接口"):
            parse_endpoints(first, endpoints, plan, False)

    def test_batch_plan_and_fields_accept_outline(self):
        """类型目录和分批字段表也按实际内容识别，必填性仍由冻结目录决定。"""
        _, _, _, _, plan = batch_fixture(count=1)
        outline = "# 订单数据\n\n## 定义\n\n" + plan_text(plan).replace("####", "###")
        self.assertEqual(parse_plan(outline, False), plan)
        table = """# 预览
## 金额字段

| 所属对象 | 字段 | 类型 | 说明 |
| --- | --- | --- | --- |
| Output | code_0 | number | 订单金额，最小值 0 |"""
        field = parse_fields(table, plan["schemas"][0])["properties"]["code_0"]
        self.assertEqual(field["minimum"], 0)

    def test_unsupported_payload_and_incomplete_structure_are_rejected(self):
        """忽略排版不能跳过额外正文、业务表、登录声明或错误的接口身份。"""
        for bad in (
            "## 说明\n\n不要校验订单。\n\n" + NESTED,
            "## 请求体 `Lost`\n\n" + NESTED,
            "## 遗漏的内容\n\n| 列 |\n| --- |\n| 数据 |\n\n" + NESTED,
            NESTED.replace("#### 请求体", "#### 其他信息\n\n另一个动作\n\n#### 请求体"),
            NESTED.replace("### 接口", "## 接口 `other` 其他操作\n\n### 接口"),
            NESTED.replace("#### 响应体", "#### 请求体"),
            NESTED + "\n\n## 其他约束",
            "## 前言\n\n分组登录：是\n\n" + NESTED,
            "# 分组登录：是\n\n" + NESTED,
            NESTED.replace("按店铺试算商品小计，不创建订单。", "分组登录：是"),
        ):
            with self.subTest(prefix=bad[:32]), self.assertRaises(ValueError):
                compile_example(bad)
        with self.assertRaisesRegex(ValueError, "分组登录"):
            parse_contract("# 说明\n\n" + NESTED, SPEC, True)

    def test_each_prompt_has_the_actual_first_content(self):
        """首行来自本次冻结目录，启用登录时区分整组与沿用目录的接口批次。"""
        requirement, catalog, contract, _, plan = batch_fixture(count=1)
        spec = catalog["contracts"][0]
        ep = spec["endpoints"][0]
        first = f"### 接口 `{ep['id']}` {ep['name']}"
        for enabled in (False, True):
            requirement["application_config"]["auth"]["enable"] = enabled
            ordinary = contract_prompt(requirement, catalog, spec)
            directory = schema_plan_prompt(requirement, catalog, spec)
            batch = endpoint_batch_prompt(requirement, catalog, spec, plan, contract["schemas"], [ep])
            fields = schema_fields_prompt(requirement, catalog, spec, plan, plan["schemas"][0], ["code_0"])
            for prompt in (ordinary, batch):
                self.assertIn(first, prompt.splitlines()[-1])
                self.assertIn(f"{ep['method']} {ep['path']}", prompt.splitlines()[-1])
            self.assertIn("#### 类型目录", directory.splitlines()[-1])
            self.assertIn("首行直接写字段表头", fields.splitlines()[-1])
            for prompt in (ordinary, directory):
                self.assertEqual("首行写「分组登录" in prompt, enabled)
            self.assertNotIn("首行写「分组登录", batch)
            self.assertIn("| OrderInput | quantity | integer | 是 | 1 |", ordinary)

    def test_prompt_example_compiles_array_bounds_and_exclusive_branches(self):
        """直接解析提示词里的示例，确保数组下限和分支必填项能成为可执行约束。"""
        requirement, catalog, _, _, _ = batch_fixture(count=1)
        prompt = contract_prompt(requirement, catalog, catalog["contracts"][0])
        example = prompt[prompt.index("### 接口 `orders.preview`"):prompt.index("每个接口按需依次写")]
        endpoint = {"id": "orders.preview", "name": "预览订单", "method": "POST", "path": "/orders/{code}/preview"}
        schemas = parse_contract(example, {**SPEC, "endpoints": [endpoint]}, False)["api_contracts"][0]["schemas"]
        fields = schemas["OrderInput"]["properties"]
        self.assertEqual(fields["codes"]["minItems"], 1)
        self.assertEqual(fields["delivery"]["oneOf"], [{"$ref": "Courier"}, {"$ref": "Pickup"}])
        for branch, required in (("Courier", "recipient"), ("Pickup", "siteId")):
            self.assertEqual(set(schemas[branch]["required"]), {"mode", required})
            self.assertEqual(schemas[branch]["properties"]["mode"]["enum"], [branch.upper()])
        status = schemas["OrderOutput"]["properties"]["status"]
        self.assertEqual(status["enum"], ["READY", "CLOSED"])
        self.assertEqual(status["description"], "订单状态")


class SharedSchemaTests(TestCase):
    """整组输出可能在多个接口下重复列出相同的请求、响应及嵌套对象。"""

    def parse_pair(self, first, second):
        """让试算与创建接口分别提供定义，走真实的整组合约解析。"""
        create = {**SPEC["endpoints"][0], "id": "create_order", "name": "创建订单", "path": "/orders/create"}
        spec = {**SPEC, "endpoints": [*SPEC["endpoints"], create]}
        second = second.replace("preview_order", "create_order").replace("预览订单", "创建订单")
        second = second.replace("/orders/preview", "/orders/create")
        return parse_contract(first + "\n\n" + second, spec, False)["api_contracts"][0]

    def test_identical_definitions_keep_both_endpoints_and_one_copy_of_each_type(self):
        """重复定义等价于第二个接口仅引用类型，嵌套请求与响应都保留。"""
        references = NESTED.split("| 所属对象", 1)[0] + "#### 响应体 `PreviewResult`"
        expected = self.parse_pair(NESTED, references)
        actual = self.parse_pair(NESTED, NESTED)
        self.assertEqual(len(actual["endpoints"]), 2)
        self.assertEqual(actual, expected)

    def test_conflicting_definitions_are_never_merged(self):
        """字段集合、类型、必填、可空、枚举或约束不同都要定位到后一个接口及冲突类型。"""
        for source, old, new, name in (
            (NESTED, "| Item | tags | string[] | 否 | |", "", "Item"),
            (NESTED, "amount | number", "amount | integer", "Money"),
            (NESTED, "quantity | integer | 是", "quantity | integer | 否", "Item"),
            (NESTED, "是 | 1 |", "是 | 2 |", "Item"),
            (SPECIAL, "invoiceType | string | 是 | 是", "invoiceType | string | 是 | 否", "PreviewRequest"),
            (SPECIAL, "CNY, USD", "CNY, EUR", "Money"),
        ):
            with self.subTest(change=old), self.assertRaisesRegex(ValueError, f"create_order.*{name}.*冲突"):
                self.parse_pair(source, source.replace(old, new))

    def test_duplicate_row_is_still_rejected(self):
        """同一张表内的重复字段仍然报错。"""
        with self.assertRaisesRegex(ValueError, "重复键.*Money.currency"):
            compile_example(NESTED + "\n| Money | currency | string |")


class NumericBoundsTests(TestCase):
    """上下限只接受明确数字，多个来源必须一致。"""

    def test_bounds_from_columns_and_standalone_phrases(self):
        """带符号小数、零、上下限和可空类型均保留，原始行不变。"""
        for description in ("数量，最小值 1", "数量，最小为 1", "最小值为1。", "最小值：1", "数量，>= 1"):
            row = {"类型": "integer", "说明": description, "可空": "是", "最大值": "5"}
            original = deepcopy(row)
            self.assertEqual(field_schema(row), {"description": description, "anyOf": [
                {"type": "integer", "minimum": 1, "maximum": 5}, {"type": "null"}]})
            self.assertEqual(row, original)
        row = {"类型": "number", "最小值": "-1.25", "说明": "温度，最小值 -1.25，最大为 0"}
        self.assertEqual(field_schema(row), {"type": "number", "minimum": -1.25, "maximum": 0, "description": row["说明"]})

    def test_conflicts_do_not_silently_change_the_limits(self):
        """重复约束冲突或类型错误时反馈到具体字段。"""
        for values in (
            {"最小值": "2", "说明": "数量，最小值 1"},
            {"说明": "最小值 1，最小为 2"},
            {"最小值": "3", "说明": "最大值 2"},
            {"说明": "最小值 1.5"},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                field_schema({"类型": "integer", **values})
        bad = NESTED.replace("必填 | 最小值", "必填 | 说明").replace(
            "quantity | integer | 是 | 1", "quantity | integer | 是 | 最小值 1，最小值 2")
        with self.assertRaisesRegex(ValueError, "Item.quantity.*冲突"):
            compile_example(bad)

    def test_plain_numbers_or_other_subjects_do_not_become_bounds(self):
        """不按字段名猜测，不把示例数字、条件规则或字符串长度当成数值范围。"""
        for kind, text in (("integer", "数量示例 1"), ("number", "示例：最小值 1"),
                           ("integer", "当有库存时最小值 1"), ("string", "最小值 1"), ("number", "最小值 1,000")):
            self.assertEqual(field_schema({"类型": kind, "说明": text}), {"type": kind, "description": text})

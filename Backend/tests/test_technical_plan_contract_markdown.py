"""验证技术规划接口 Markdown 从原稿到契约、页面和映射工作台的完整语义。"""

import json
import tempfile
from unittest import TestCase
from unittest.mock import patch

from app.agents.main.technical_plan_contract_batch_validation import validate_schema_plan
from app.agents.main.technical_plan_contract_markdown import (
    parse_contract, parse_endpoints, parse_fields, parse_plan,
)
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_generation_validation import validate_contract
from app.agents.main.technical_plan_markdown_fields import field_schema
from app.graph.nodes.application_technical_planning import technical_planning_commit, technical_planning_generate
from app.services.api_contracts import normalize_api_contracts, response_field_paths
from app.services.api_design import endpoint_api_fields
from app.workspace.plan_documents import technical_plan_draft_json_path, technical_plan_json_path
from app.workspace.prd_documents import persist_prd, prepare_prd
from app.workspace.technical_plan_documents import read_technical
from app.graph.nodes.technical_plan_edit import save_technical_edit
from tests.test_merged_prd import setup_workspace
from tests.test_technical_plan_contract_batches import BatchModel, after_truncation, batch_context, batch_fixture

SPEC = {"id": "orders", "name": "订单", "entity_ids": [], "base_path": "/orders", "endpoints": [
    {"id": "preview_order", "name": "预览订单", "method": "POST", "path": "/orders/preview", "summary": "按配送方式预览订单。"},
]}
NESTED = """### 接口 `preview_order` 预览订单

POST /orders/preview

按店铺试算商品小计，不创建订单。

#### 请求体 `PreviewRequest`

| 所属对象 | 字段 | 类型 | 必填 | 最小值 |
| --- | --- | --- | --- | --- |
| PreviewRequest | shops | Shop[] | 是 | |
| Shop | shopId | string | 是 | |
| Shop | items | Item[] | 是 | |
| Item | sku | string | 是 | |
| Item | quantity | integer | 是 | 1 |
| Item | tags | string[] | 否 | |

#### 响应体 `PreviewResult`

| 所属对象 | 字段 | 类型 |
| --- | --- | --- |
| PreviewResult | shops | ShopResult[] |
| ShopResult | shopId | string |
| ShopResult | items | ItemResult[] |
| ItemResult | sku | string |
| ItemResult | subtotal | Money |
| Money | amount | number |
| Money | currency | string |"""
SPECIAL = """### 接口 `preview_order` 预览订单

POST /orders/preview

按店铺试算商品小计，不创建订单。

#### 请求体 `PreviewRequest`

| 所属对象 | 字段 | 类型 | 必填 | 可空 | 枚举值 |
| --- | --- | --- | --- | --- | --- |
| PreviewRequest | invoiceType | string | 是 | 是 | PERSONAL, COMPANY |
| PreviewRequest | couponCode | string | 否 | 否 | |
| PreviewRequest | delivery | oneOf(Courier, Pickup) | 是 | 否 | |
| Courier | kind | string | 是 | 否 | COURIER |
| Courier | address | string | 是 | 否 | |
| Pickup | kind | string | 是 | 否 | PICKUP |
| Pickup | storeId | string | 是 | 否 | |

#### 响应体 `PreviewResult`

| 所属对象 | 字段 | 类型 | 可空 | 枚举值 |
| --- | --- | --- | --- | --- |
| PreviewResult | status | string | 否 | READY, SOLD_OUT |
| PreviewResult | discount | Money | 是 | |
| Money | amount | number | 否 | |
| Money | currency | string | 否 | CNY, USD |"""


def compile_example(markdown: str, enabled=False) -> dict:
    """走生产片段校验和正式契约规范化，确认约束不会在后处理时消失。"""
    value = parse_contract(markdown, SPEC, enabled)
    contract = validate_contract(value, {"entities": []}, SPEC)
    return normalize_api_contracts([contract])[0]


class ContractMarkdownTests(TestCase):
    """覆盖复杂请求与响应、冻结目录、字段类型错误以及字段可见性。"""

    def test_product_to_technical_plan_stops_for_review(self):
        """从合并产品文档出发，只替换模型回复，校验真实落盘和原确认门。"""
        folder = tempfile.TemporaryDirectory(prefix="订单预览 ")
        self.addCleanup(folder.cleanup)
        root = setup_workspace(folder.name)
        product = prepare_prd(root, """# 产品概述
录入配送信息，查看订单试算结果。
# 业务参与者
- `member` 顾客：预览订单
# 功能需求
## 模块 `orders` 订单
### 功能 `preview` 预览订单
选择配送方式，提交试算。
验收项
- `preview_total` 显示状态和优惠金额。
# 页面规划
## 页面 `preview_page` 订单预览
页面目标：选择配送方式，查看试算结果。
### 功能 `preview` 预览订单
- 信息 `discount` 优惠金额
- 业务操作 `submit` 提交订单试算
# 权限要求
无
# 业务流程
1. 提交试算查看结果。
# 跨页验收
无""", confirmed=True)
        persist_prd(root, product, promote=True)
        state = {"workspace": folder.name, "workflow_scope": "application_planning", "request": "订单试算",
            "requirement_spec": product.spec, "product_plan": product.plan}
        from app.workspace.technical_plan_source import render_source
        group = compile_example(SPECIAL)
        whole = render_source({"entities": [], "api_contracts": [group], "pages": [{
            "pageId": "preview_page", "references": {
                "endpoint_dependencies": [{"endpoint_id": "preview_order", "usage": "预览订单",
                                           "trigger": "点击提交时试算。", "required_for_initial_load": False}],
                "action_implementations": [{"actionId": "submit", "endpointId": "preview_order"}],
            }}]})
        whole = whole[whole.index("## 实体"):]
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=whole) as model:
            state.update(technical_planning_generate(state))
        model.assert_called_once()
        self.assertIn("whole_plan", model.call_args.args[0])
        self.assertEqual(state["technical_plan_repair_errors"], [])
        state.update(technical_planning_commit(state))
        self.assertEqual(state["status"], "requires_user_input")
        self.assertEqual(state["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        path = technical_plan_draft_json_path(state)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["api_contracts"][0]["schemas"], compile_example(SPECIAL)["schemas"])
        document = read_technical(path)
        self.assertIn("按店铺试算商品小计", document.text)
        self.assertNotIn("summary", saved["api_contracts"][0]["endpoints"][0])
        self.assertNotIn("architecture", saved)
        edited = document.text.replace("PERSONAL, COMPANY", "PERSONAL, COMPANY, OTHER")
        state.update(save_technical_edit(state, edited, document.digest))
        self.assertEqual(state["status"], "requires_user_input")
        updated = read_technical(path)
        invoice = updated.index["api_contracts"][0]["schemas"]["PreviewRequest"]["properties"]["invoiceType"]
        self.assertEqual(invoice["anyOf"][0]["enum"], ["PERSONAL", "COMPANY", "OTHER"])
        self.assertEqual(updated.text, edited)
        self.assertFalse(technical_plan_json_path(state).exists())

    def test_object_array_and_scalar_array(self):
        """多层数组要保留对象归属、必填性和最小值，展开为实际可绑定路径。"""
        contract = compile_example(NESTED)
        definitions = contract["schemas"]
        self.assertEqual(definitions["Shop"]["properties"]["items"], {"type": "array", "items": {"$ref": "Item"}})
        self.assertEqual(definitions["Item"]["required"], ["sku", "quantity"])
        self.assertEqual(definitions["Item"]["properties"]["quantity"], {"type": "integer", "minimum": 1})
        self.assertEqual(definitions["Item"]["properties"]["tags"], {"type": "array", "items": {"type": "string"}})
        self.assertIn("shops[].items[].subtotal.amount", response_field_paths([contract], "preview_order"))
        paths = {field["path"] for field in endpoint_api_fields(contract, contract["endpoints"][0])}
        self.assertIn("shops[].items[].tags[]", paths)
        self.assertIn("shops[].items[].subtotal.currency", paths)

    def test_required_nullable_union_and_enum(self):
        """必填可空与选填非空独立，联合分支共享的身份字段只可映射一次。"""
        contract = compile_example("```markdown\n" + SPECIAL.replace("\n", "\r\n") + "\n```")
        definitions = contract["schemas"]
        request = definitions["PreviewRequest"]
        self.assertEqual(request["required"], ["invoiceType", "delivery"])
        self.assertEqual(request["properties"]["invoiceType"], {"anyOf": [
            {"type": "string", "enum": ["PERSONAL", "COMPANY"]}, {"type": "null"}]})
        self.assertEqual(request["properties"]["couponCode"], {"type": "string"})
        self.assertEqual(request["properties"]["delivery"], {"oneOf": [{"$ref": "Courier"}, {"$ref": "Pickup"}]})
        self.assertEqual(definitions["Pickup"]["properties"]["kind"]["enum"], ["PICKUP"])
        self.assertEqual(definitions["PreviewResult"]["properties"]["discount"],
            {"anyOf": [{"$ref": "Money"}, {"type": "null"}]})
        paths = response_field_paths([contract], "preview_order")
        self.assertIn("discount.amount", paths)
        self.assertIn("discount.currency", paths)
        fields = endpoint_api_fields(contract, contract["endpoints"][0])
        required = {field["path"]: field["required"] for field in fields}
        self.assertEqual(len(fields), len(required))
        self.assertTrue(required["invoiceType"])
        self.assertTrue(required["delivery.kind"])
        for path in ("couponCode", "delivery.address", "delivery.storeId", "discount.amount"):
            self.assertFalse(required[path])

    def test_typed_enums_defaults_and_union_arrays(self):
        """数字、布尔值与字符串保留实际类型，联合数组按括号层级解析。"""
        for kind, text, values in (("integer", "0,1", [0, 1]), ("boolean", "true,false", [True, False]),
                                   ("string", "001，002", ["001", "002"]), ("number", "0.5,1", [0.5, 1])):
            self.assertEqual(field_schema({"类型": kind, "枚举值": text, "默认值": text.split(",")[0].split("，")[0]}),
                {"type": kind, "enum": values, "default": values[0]})
        self.assertEqual(field_schema({"类型": "anyOf(string, oneOf(Courier, Pickup))[][]"}),
            {"type": "array", "items": {"type": "array", "items": {"anyOf": [
                {"type": "string"}, {"oneOf": [{"$ref": "Courier"}, {"$ref": "Pickup"}]}]}}})

    def test_parameter_and_authentication(self):
        """登录来自应用能力、分组与接口声明，分页参数默认值按数字抽取。"""
        text = "分组登录：是\n\n" + SPECIAL.replace("#### 请求体", """需要登录：否
错误码：INVALID_STATE, NOT_FOUND

#### 请求参数

| 参数 | 位置 | 类型 | 必填 | 默认值 | 最小值 |
| --- | --- | --- | --- | --- | --- |
| current | query | integer | 否 | 1 | 1 |

#### 请求体""")
        contract = compile_example(text, True)
        endpoint = contract["endpoints"][0]
        self.assertTrue(contract["authentication"]["required"])
        self.assertFalse(endpoint["authentication"]["required"])
        self.assertEqual(endpoint["error_codes"], ["INVALID_STATE", "NOT_FOUND"])
        self.assertEqual(endpoint["parameters"], [{"name": "current", "in": "query", "required": False,
            "schema": {"type": "integer", "default": 1, "minimum": 1}}])
        with self.assertRaisesRegex(ValueError, "未启用登录"):
            compile_example(text)

    def test_wrong_tables_do_not_silently_drop_fields_or_constraints(self):
        """非法列、错行、缺失引用、重名与丢失整个请求都须触发局部重试。"""
        for bad in (
            SPECIAL.replace("可空", "允许为空"), SPECIAL.replace("是 | 是 | PERSONAL", "是 | PERSONAL"),
            SPECIAL.replace("PERSONAL, COMPANY", "PERSONAL | COMPANY"),
            SPECIAL.replace("oneOf(Courier, Pickup)", "oneOf(Courier, Courier)"),
            SPECIAL.replace("oneOf(Courier, Pickup)", "oneOf(Courier, Missing)"),
            SPECIAL.replace("couponCode", "invoiceType"), SPECIAL.replace("是 | 是", "是 | 可能"),
            SPECIAL.replace("Money | amount", "Other | amount"), SPECIAL.replace("Pickup | storeId", "Pickup | kind"),
            NESTED.replace("integer | 是 | 1", "integer | 是 | 多"), NESTED.replace("所属对象", "类型"),
            SPECIAL.split("#### 请求体")[0] + "#### 响应体" + SPECIAL.split("#### 响应体")[1],
            "```markdown\n" + SPECIAL, '{"api_contracts": []}',
        ):
            with self.subTest(markdown=bad[:60]), self.assertRaises(ValueError):
                compile_example(bad)

    def test_frozen_batch_uses_same_field_rules(self):
        """分批生成复用普通接口的类型表达式，已冻结的请求和响应无需再输出。"""
        plan = parse_plan("""#### 类型目录

| 类型名 | 类型 | 字段 | 必填字段 | 引用 |
| --- | --- | --- | --- | --- |
| Input | object | value | value | 无 |
| Output | object | status | 无 | 无 |

#### 接口引用

| 接口 | 请求体 | 响应体 |
| --- | --- | --- |
| preview_order | Input | Output |""", False)
        table = """| 所属对象 | 字段 | 类型 | 可空 |
| --- | --- | --- | --- |
| Input | value | anyOf(string, integer) | 是 |"""
        fields = parse_fields(table, plan["schemas"][0])
        self.assertEqual(fields["properties"]["value"], {
            "anyOf": [{"anyOf": [{"type": "string"}, {"type": "integer"}]}, {"type": "null"}]})
        endpoint, = parse_endpoints(SPECIAL.split("####")[0], SPEC["endpoints"], plan, False)["endpoints"]
        self.assertEqual((endpoint["request_schema_ref"], endpoint["response_schema_ref"]), ("Input", "Output"))
        validate_schema_plan(plan, SPEC, {"entities": []})
        plan["schemas"][1]["required"] = ["status"]
        with self.assertRaisesRegex(ValueError, "未用于请求体"):
            validate_schema_plan(plan, SPEC, {"entities": []})
        with self.assertRaisesRegex(ValueError, "只允许定义 Input"):
            parse_fields(table.replace("Input", "Output"), plan["schemas"][0])

    def test_same_complex_contract_in_both_generation_paths(self):
        """同一份预览订单走普通和强制分批路径，比较提交页面规划的真实契约。"""
        requirement, catalog, contract, page, plan = batch_fixture(count=1)
        catalog["contracts"][0]["base_path"] = "/orders"
        endpoint = catalog["contracts"][0]["endpoints"][0]
        endpoint.update({**SPEC["endpoints"][0], "id": endpoint["id"]})
        catalog["action_bindings"][0].update(required_for_initial_load=False, trigger="提交订单试算时")
        document = SPECIAL.replace("preview_order", endpoint["id"])
        model = BatchModel(catalog, contract, page, plan)
        prompts = []

        def invoke(prompt):
            """模型只按当前片段填写原始表格，目录和页面继续使用现有测试夹具。"""
            stage = prompt.splitlines()[0]
            if "contract" not in stage:
                return model(prompt)
            prompts.append(prompt)
            if "contract_schema_plan" in stage:
                return f"""#### 类型目录

| 类型名 | 类型 | 字段 | 必填字段 | 引用 |
| --- | --- | --- | --- | --- |
| PreviewRequest | object | invoiceType,couponCode,delivery | invoiceType,delivery | Courier,Pickup |
| Courier | object | kind,address | kind,address | 无 |
| Pickup | object | kind,storeId | kind,storeId | 无 |
| PreviewResult | object | status,discount | 无 | Money |
| Money | object | amount,currency | 无 | 无 |

#### 接口引用

| 接口 | 请求体 | 响应体 |
| --- | --- | --- |
| {endpoint['id']} | PreviewRequest | PreviewResult |"""
            if "contract_schema_fields" in stage:
                owner = batch_context(prompt)["schema"]["name"]
                table = next(part for part in document.split("\n\n") if f"| {owner} |" in part).splitlines()
                return "\n".join(table[:2] + [row for row in table[2:] if row.startswith(f"| {owner} |")])
            return document.split("####")[0] if "contract_endpoints" in stage else document

        ordinary = generate_technical_plan_sections(requirement, invoke=invoke)
        self.assertEqual(len(prompts), 1)
        batched = after_truncation(requirement, invoke=invoke)
        self.assertEqual(len(prompts), 8)
        self.assertEqual(batched, ordinary)
        self.assertTrue(all("Markdown" in prompt and "完整 JSON 根对象" not in prompt for prompt in prompts))
        self.assertIn("discount.currency", response_field_paths(batched["api_contracts"], endpoint["id"]))

    def test_root_array_and_shared_types(self):
        """响应根数组中的具名对象仍能递归获取可空子对象。"""
        contract = compile_example(SPECIAL.replace("响应体 `PreviewResult`", "响应体 `Results` = PreviewResult[]"))
        self.assertEqual(contract["schemas"]["Results"], {"type": "array", "items": {"$ref": "PreviewResult"}})
        self.assertIn("[].discount.amount", response_field_paths([contract], "preview_order"))

    def test_nullable_recursive_array_and_shared_scalar_paths(self):
        """可空递归子项有穷展开，标量联合复用相同字段路径。"""
        text = SPECIAL.replace("Money | currency | string | 否 | CNY, USD", "Money | children | Money[] | 是 |")
        text = text.replace("couponCode | string", "couponCode | anyOf(string, integer)")
        contract = compile_example(text)
        fields = {item["path"]: item for item in endpoint_api_fields(contract, contract["endpoints"][0])}
        self.assertEqual(fields["couponCode"]["type"], "string|integer")
        self.assertIn("discount.amount", fields)
        self.assertIn("discount.children", response_field_paths([contract], "preview_order"))
        self.assertLess(len(fields), 15)

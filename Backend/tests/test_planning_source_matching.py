"""选源 Agent 使用候选编号核对真实结构，规则与契约复用所选依赖。"""

import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.services.planning_source_matching import run_item


class PlanningSourceMatchingTests(TestCase):
    """以商品表和库存服务覆盖三类来源和纯前端约束。"""

    def setUp(self):
        """隔离模型并提供具有相同路径的两个外部服务。"""
        self.state = {"workspace": "workspace", "technical_planning_inputs": {
            "pages": [{"pageId": "list", "name": "商品列表"}],
            "items": [{"name": "查询商品", "pageId": "list", "purpose": "返回商品与库存"},
                      {"name": "无关接口", "pageId": "list", "purpose": "其他接口正文"}],
        }}
        self.config = {"auth": {"enable": False}}
        self.db = SimpleNamespace(id="db", name="商品库", type="database", mode="external", managed_tables=[
            SimpleNamespace(table="product", description="商品"),
            SimpleNamespace(table="category", description="商品分类"),
        ])
        op = SimpleNamespace(id="get", method="GET", path="/stock?token=privateValue", name="库存", description="")
        directory = SimpleNamespace(id="dir", name="仓储", operations=[op])
        self.catalog = SimpleNamespace(sources=[self.db, *[
            SimpleNamespace(type="external_api", name=name, id=key, directories=[directory], runiu_related_key=None)
            for key, name in [("stock", "库存服务"), ("other", "另一个域")]
        ]])
        self.mock("app.services.planning_source_matching.public_catalog", self.catalog)
        self.mock("app.services.data_sources.public_catalog", self.catalog)
        self.columns = self.mock("app.services.api_design.load_database_columns",
                                 {"columns": [{"name": "product_code", "type": "varchar"}]})
        self.operation = self.mock("app.services.api_design.load_external_operation", {
            "sourceName": "库存服务", "operation": {"method": "GET", "path": "/stock?token=privateValue"},
            "fields": [{"section": "header", "name": "privateHeader"},
                       {"section": "response_body", "path": "stock_count", "type": "integer"}],
        })
        self.mock("app.agents.main.planner.Settings.from_env", None)
        self.ask = self.mock("app.agents.main.planner._invoke_prompt_with_chat_model", "")
        self.agent = self.mock("app.agents.main.planning_source_agent.recommend_source", "")
        self.agent.side_effect = self.read_selected
        self.selection = "{}"
        self.tool_results = {}
        self.preview = self.mock("app.services.planning_source_matching.preview", {"question": "请确认关联编码。"})

    def read_selected(self, prompt, read_source_structure):
        """模拟 Agent 先调用工具，再给出测试指定的推荐结果。"""
        for ref in json.loads(self.selection).get("refs", []):
            self.tool_results[ref] = read_source_structure(ref)
        return self.selection

    def mock(self, target, result):
        """用当前用例的固定值代替外部调用。"""
        replacement = patch(target, return_value=result)
        instance = replacement.start()
        self.addCleanup(replacement.stop)
        return instance

    def generate(self, source=None, match_only=False):
        """只处理商品接口。"""
        return run_item(self.state, self.config, "查询商品", source, match_only=match_only, drafts={})

    def test_missing_source_stops_recommendation_and_generation(self):
        """推荐与直接生成都不能把未匹配的结果交给契约模型。"""
        self.selection = '{"question":"T1（product）没有价格字段，请补充价格表。"}'
        for match_only in (True, False):
            result = self.generate(match_only=match_only)
            self.assertEqual(result["problemKind"], "unmatched")
            self.assertIsNone(result["source"])
            self.assertEqual(result["question"], "商品没有价格字段，请补充价格表。")
        self.preview.assert_not_called()

    def test_match_only_compares_source_types_and_omits_unrelated_data(self):
        """仅选择数据库类型时仍可比较外部 API，实际读取的结构来自所选候选。"""
        self.selection = '{"kind":"table","refs":["T1","T2"],"reason":"T1（product）与T2关联，保留 product_T1。"}'
        result = self.generate({"kind": "table", "sourceId": "db"}, match_only=True)
        self.assertEqual(result["reason"], "商品与商品分类关联，保留 product_T1。")
        self.assertEqual({r["table"] for r in result["source"]["tables"]}, {"product", "category"})
        prompt = self.agent.call_args.args[0]
        for token in ("商品列表", "product", "category", "库存服务", "compose、external、table"):
            self.assertIn(token, prompt)
        for token in ("其他接口正文", "privateValue", "不得更改用户指定的来源类型"):
            self.assertNotIn(token, prompt)
        self.assertEqual(self.columns.call_count, 2)
        self.assertIn("product_code", self.tool_results["T1"])
        self.assertNotIn("product_code", prompt)
        self.operation.assert_not_called()
        self.preview.assert_not_called()
        self.selection = '{"kind":"table","refs":["T9"]}'
        with self.assertRaisesRegex(ValueError, "无效"):
            self.generate(match_only=True)
        self.assertIn("不在本轮候选", self.tool_results["T9"])
        self.assertEqual(self.columns.call_count, 2)

    def test_recommendation_can_change_an_unconfigured_type(self):
        """用户只选了数据库类型时，推荐仍可以选中满足需求的外部接口。"""
        self.selection = '{"kind":"external","refs":["A1"]}'
        result = self.generate({"kind": "table", "sourceId": "db"}, match_only=True)
        self.assertEqual(result["source"]["kind"], "external")
        self.assertEqual(result["source"]["sourceId"], "stock")
        self.columns.assert_not_called()

    def test_requires_structure_before_recommending_a_table(self):
        """模型跳过工具时，未核对的候选不能成为推荐结果。"""
        self.agent.side_effect = None
        self.agent.return_value = '{"kind":"table","refs":["T1"]}'
        result = self.generate(match_only=True)
        self.assertEqual(result["problemKind"], "unmatched")
        self.assertIn("未能核对", result["question"])
        self.columns.assert_not_called()

    def test_compose_matches_resources_then_generates_rules_and_contract(self):
        """自动选源后复用规则与契约，已有规则再次生成时不被覆盖。"""
        self.selection = '{"kind":"compose","refs":["T1","A1"]}'
        self.ask.return_value = "用 productCode 查询并合并 stockCount。"
        self.generate()
        match = self.agent.call_args.args[0]
        rules = self.ask.call_args.args[0]
        self.assertNotIn("privateValue", match)
        self.assertNotIn("privateValue", rules)
        self.assertNotIn("privateHeader", rules)
        self.assertIn("product_code", rules)
        self.assertIn("stock_count", rules)
        self.assertEqual(self.columns.call_count, 2)
        self.columns.assert_called_with("workspace", "db", "product")
        self.assertEqual(self.operation.call_count, 2)
        self.operation.assert_called_with("workspace", "stock", "dir", "get")
        self.assertIn("stock_count", self.tool_results["A1"])
        self.assertNotIn("privateHeader", self.tool_results["A1"])
        source = self.preview.call_args.args[1].source
        self.assertEqual(source["rules"], "用 productCode 查询并合并 stockCount。")
        self.generate(source)
        self.assertEqual(self.ask.call_count, 2)
        self.agent.assert_called_once()
        self.assertEqual(self.preview.call_count, 2)
        self.assertNotIn("contracts", self.state["technical_planning_inputs"])

    def test_frontend_uses_only_bound_domain(self):
        """纯前端限定绑定域，不允许模型或手选跨域取数。"""
        self.config["engineering"] = {"type": "frontend", "backendSourceId": "stock"}
        self.selection = '{"kind":"external","refs":["A1"],"reason":"A1（提供库存）满足需求。"}'
        result = self.generate(match_only=True)
        self.assertEqual(result["source"]["sourceId"], "stock")
        self.assertEqual(result["reason"], "库存服务 / 库存（提供库存）满足需求。")
        prompt = self.agent.call_args.args[0]
        self.assertIn("库存服务", prompt)
        self.assertNotIn("另一个域", prompt)
        self.assertNotIn("category", prompt)
        invalid = self.generate({**result["source"], "sourceId": "other"})
        self.assertIn("已绑定", invalid["question"])
        self.assertIn("纯前端", self.generate({"kind": "compose"})["question"])
        self.columns.assert_not_called()
        self.preview.assert_not_called()

    def test_missing_columns_or_rules_pause_only_this_item(self):
        """依赖不可用和编排追问不能变成可确认草稿。"""
        self.columns.return_value = {"columns": []}
        result = self.generate({"kind": "table", "tables": [{"sourceId": "db", "table": "product"}]}, True)
        self.assertIn("表结构", result["question"])
        self.ask.return_value = "问题：请补充关联依据。"
        result = self.generate({"kind": "compose", "operations": [
            {"sourceId": "stock", "directoryId": "dir", "operationId": "get"}]})
        self.assertEqual(result["question"], "请补充关联依据。")
        self.preview.assert_not_called()

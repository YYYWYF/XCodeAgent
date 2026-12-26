"""用真实清单校验检查分步规划的纠错次数和中止边界。"""
import json
from unittest import TestCase
from unittest.mock import patch

from app.agents.main.planning_sources import suggest_inventory
from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.services.run_workers import RunCancelledError


class PlanningOutputRepairTests(TestCase):
    """仅替代模型调用，保留原始提示词和清单解析。"""

    def setUp(self):
        """准备只有一个有效页面的清单。"""
        self.state = {"product_plan": {"pages": [{"pageId": "orders"}]}}
        self.valid = '{"items":[{"pageId":"orders","name":"查订单","purpose":"按编号查询"}]}'
        self.enterContext(patch("app.agents.main.planner.Settings.from_env"))
        self.ask = self.enterContext(patch("app.agents.main.planner._invoke_prompt_with_chat_model"))

    def test_inventory_repairs_only_invalid_output(self):
        """正常清单不补发，格式和引用错误携带原稿、原要求和诊断修一次。"""
        for raw, error in [(self.valid, ""), ("损坏的清单", "items 数组"),
                           (self.valid.replace("orders", "invalid"), "页面归属")]:
            with self.subTest(error=error):
                self.ask.reset_mock()
                self.ask.side_effect = [raw, '{"pageId":"orders"}' if error == "页面归属" else self.valid]
                rows = suggest_inventory(self.state, [], "保留编号")
                self.assertEqual(rows[0]["pageId"], "orders")
                self.assertEqual(self.ask.call_count, 2 if error else 1)
                if error:
                    prompt = self.ask.call_args.args[0]
                    for fragment in ("invalid" if error == "页面归属" else raw, error, "保留编号"):
                        self.assertIn(fragment, prompt)

    def test_inventory_repairs_only_selected_field(self):
        """同页多个接口精确定位，缺字段可补，越权改名、整份重写和二次错误都拒绝。"""
        first = json.loads(self.valid)["items"][0]
        second = {"pageId": "orders", "name": "保存订单"}
        raw = json.dumps({"items": [first, second]})
        self.ask.side_effect = [raw, '{"purpose":"保存修改"}']
        rows = suggest_inventory(self.state, [], "")
        self.assertEqual([(r["name"], r["purpose"]) for r in rows], [("查订单", "按编号查询"), ("保存订单", "保存修改")])
        for answer in (self.valid, '{"purpose":"保存修改","name":"删除订单"}', '{"purpose":""}'):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                self.ask.reset_mock()
                self.ask.side_effect = [raw, answer]
                suggest_inventory(self.state, [], "")
            self.assertEqual(self.ask.call_count, 2)

    def test_stop_on_second_error_or_model_failure(self):
        """模型中断不算内容错误，二次校验仍失败时返回最新诊断。"""
        self.ask.side_effect = ["无效", self.valid.replace("orders", "invalid")]
        with self.assertRaisesRegex(ValueError, "页面归属"):
            suggest_inventory(self.state, [], "")
        self.assertEqual(self.ask.call_count, 2)
        for error in (PlanningOutputTruncated(), RunCancelledError(), TimeoutError()):
            self.ask.reset_mock()
            self.ask.side_effect = error
            with self.assertRaises(type(error)):
                suggest_inventory(self.state, [], "")
            self.ask.assert_called_once()

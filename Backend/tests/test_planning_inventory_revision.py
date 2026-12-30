"""需求修订后的页面引用合并和契约影响范围。"""

import json
from unittest import TestCase
from unittest.mock import patch

from app.agents.main.planning_sources import suggest_inventory
from app.services.planning_inventory_revision import inventory_basis, merge_inventory_delta
from app.services.technical_planning_inputs import ApiItem


class InventoryRevisionTests(TestCase):
    """同名接口跨页复用，模型只可修改指定页面。"""

    def setUp(self):
        """列表和详情共用读取接口，只有列表发生变化。"""
        self.pages = [{"pageId": "list"}, {"pageId": "detail"}]
        self.rows = [ApiItem(pageId=p["pageId"], name="读取商品", purpose="返回名称", requiresLogin=False).model_dump()
                     for p in self.pages]
        self.data = {"pages": self.pages, "items": self.rows, "inventoryReview": {"pageIds": ["list"]}}
        self.state = {"product_plan": {"pages": self.pages}, "technical_planning_inputs": self.data}

    def test_incremental_proposal(self):
        """模型明确解除旧引用、增加新接口，其他页面与原始清单保持不变。"""
        result = {"items": [{"pageId": "list", "name": "分页查询", "purpose": "分页返回名称"}],
                  "removed": [{"pageId": "list", "name": "读取商品"}]}
        with patch("app.agents.main.planning_output_repair.generate_checked",
                   side_effect=lambda prompt, check, *, repair, context: check(json.dumps(result), False)) as generate:
            rows = suggest_inventory(self.state, [], "", incremental=True)
        self.assertIn("本次允许修改的页面 ID：list", generate.call_args.args[0])
        self.assertEqual(rows[0], self.rows[1])
        self.assertEqual(rows[1]["name"], "分页查询")
        self.assertEqual(self.rows[0]["name"], "读取商品")

    def test_saved_contract_coverage_on_revision(self):
        """同一次增量分析核对已保存的契约，返回可沿用的接口。"""
        name = self.rows[0]["name"]
        self.data["contracts"] = {name: {"markdown": "商品响应只返回名称"}}
        result = {"items": [{**self.rows[0], "purpose": "只返回名称"}],
                  "removed": [], "coveredContracts": [name]}
        covered = []
        with patch("app.agents.main.planning_output_repair.generate_checked",
                   side_effect=lambda prompt, check, *, repair, context: check(json.dumps(result), False)) as generate:
            suggest_inventory(self.state, [], "", incremental=True, covered_contracts=covered)
        self.assertIn("商品响应只返回名称", generate.call_args.args[0])
        self.assertEqual(covered, [name])

    def test_shared_purpose_and_page_guard(self):
        """用途跨页同步，禁止模型删除范围外的引用。"""
        update = {**self.rows[0], "purpose": "返回名称与分类"}
        rows = merge_inventory_delta(self.data, {"items": [update], "removed": []})
        self.assertEqual(rows, [update, {**self.rows[1], "purpose": update["purpose"]}])
        with self.assertRaises(ValueError):
            merge_inventory_delta(self.data, {"items": [], "removed": [{"pageId": "detail", "name": "读取商品"}]})

    def test_removed_page_does_not_need_model(self):
        """整页移除只清理该页面引用，保留其他调用方。"""
        self.pages.pop(0)
        with patch("app.agents.main.planning_output_repair.generate_checked") as generate:
            self.assertEqual(suggest_inventory(self.state, [], "", incremental=True), self.rows[1:])
        generate.assert_not_called()

    def test_bound_actions_are_independent(self):
        """同页两个独立操作，只变更一个操作的验收内容或预期结果。"""
        actions = [{"actionId": key, "name": key, "behavior": {"type": "business", "expectedResult": key}}
                   for key in ("save", "delete")]
        self.pages[0]["actions"] = actions
        features = [{"name": key, "links": [{"pageId": "list", "actions": [key + " 操作"]}],
                     "acceptance": [{"text": "成功"}]} for key in ("save", "delete")]
        self.state["requirement_spec"] = {"features": features}
        rows = [{"name": a["name"], "pageId": "list", "bindings": [{"actionId": a["actionId"]}]} for a in actions]
        previous = inventory_basis(self.state, rows)["contracts"]
        features[0]["acceptance"][0]["text"] = "保存后返回编号"
        current = inventory_basis(self.state, rows)["contracts"]
        self.assertNotEqual(previous["save"], current["save"])
        self.assertEqual(previous["delete"], current["delete"])
        actions[1]["behavior"]["expectedResult"] = "逻辑删除"
        updated = inventory_basis(self.state, rows)["contracts"]
        self.assertNotEqual(current["delete"], updated["delete"])
        self.assertEqual(current["save"], updated["save"])

"""API 设计开发前置检查测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from app.domain.api_design import EndpointApiDesign
from app.services.api_design import (
    api_design_readiness, endpoint_field_nodes, initial_api_design_payload, load_confirmed_endpoint_designs,
)
from app.workspace.endpoint_design_documents import technical_plan_sha256, write_endpoint_design
from app.workspace.technical_plan_documents import persist_technical, read_technical
from app.workspace.technical_plan_source import parse_source, render_source


class ApiDesignReadinessTests(unittest.TestCase):
    """验证页面一次返回全部缺失 Endpoint，且来源目录变化不使快照失效。"""

    def test_page_reports_all_missing_designs(self) -> None:
        """页面开发不会自动进入单个设计，而是一次列出全部缺失项。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            _write_plan(workspace, plan)
            readiness = api_design_readiness(workspace, plan, target_type="page", target_id="orders")
            self.assertFalse(readiness["ready"])
            self.assertEqual(
                [item["endpoint_id"] for item in readiness["missing_api_designs"]],
                ["orders.list", "orders.create"],
            )

    def test_endpoint_reports_only_its_own_mapping(self) -> None:
        """接口开发门禁不得把同一 Contract 的兄弟 Endpoint 纳入检测。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            _write_plan(workspace, plan)
            readiness = api_design_readiness(
                workspace,
                plan,
                target_type="endpoint",
                target_id="orders.list",
                api_contract_id="orders-api",
            )
            self.assertEqual(readiness["endpoint_ids"], ["orders.list"])
            self.assertEqual(
                [item["endpoint_id"] for item in readiness["missing_api_designs"]],
                ["orders.list"],
            )

    def test_page_reports_completed_and_missing_designs(self) -> None:
        """页面门禁同时返回已完成状态与仍需处理的缺失子集。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            _write_plan(workspace, plan)
            write_endpoint_design(workspace, _empty_design(workspace, "orders.list"))
            readiness = api_design_readiness(workspace, plan, target_type="page", target_id="orders")
            self.assertEqual(
                [(item["endpoint_id"], item["status"], item["designed"]) for item in readiness["api_designs"]],
                [("orders.list", "confirmed", True), ("orders.create", "pending", False)],
            )
            self.assertEqual(
                [item["endpoint_id"] for item in readiness["missing_api_designs"]],
                ["orders.create"],
            )

    def test_page_without_endpoint_dependencies_is_ready(self) -> None:
        """不依赖 Endpoint 的页面应直接通过字段映射检测。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            plan["pages"].append({"pageId": "empty", "references": {
                "endpoint_dependencies": [], "action_implementations": [],
            }})
            _write_plan(workspace, plan)
            readiness = api_design_readiness(
                workspace,
                plan,
                target_type="page",
                target_id="empty",
            )
            self.assertTrue(readiness["ready"])
            self.assertEqual(readiness["endpoint_ids"], [])

    def test_confirmed_snapshot_survives_source_catalog_change(self) -> None:
        """确认后仅 TechnicalPlan 指纹决定有效性，数据源目录变化不主动失效。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            _write_plan(workspace, plan)
            for endpoint_id in ("orders.list", "orders.create"):
                write_endpoint_design(workspace, _empty_design(workspace, endpoint_id))
            source_path = Path(workspace) / ".devagentstudio" / "data-sources.json"
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_text('{"sources":[]}\n', encoding="utf-8")
            readiness = api_design_readiness(workspace, plan, target_type="page", target_id="orders")
            self.assertTrue(readiness["ready"])

    def test_rewritten_plan_with_same_contract_keeps_mapping_valid(self) -> None:
        """计划被整份重写（措辞变化）时，接口契约没变就继续沿用已确认映射。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            _write_plan(workspace, plan)
            for endpoint_id in ("orders.list", "orders.create"):
                write_endpoint_design(workspace, _empty_design(workspace, endpoint_id))

            rewritten = json.loads(json.dumps(plan))
            # 模拟计划阶段每轮必然发生的变化：顺序调整与措辞润色。
            rewritten["api_contracts"][0]["name"] = "订单接口（表述已调整）"
            rewritten["api_contracts"][0]["endpoints"][0].update(name="订单列表", summary="显示全部订单。")
            rewritten["api_contracts"][0]["endpoints"].reverse()
            _write_plan(workspace, rewritten)

            readiness = api_design_readiness(workspace, rewritten, target_type="page", target_id="orders")
            self.assertTrue(readiness["ready"])
            self.assertEqual(len(load_confirmed_endpoint_designs(workspace, rewritten, ["orders.list"])), 1)

    def test_schema_changes_report_fields_and_only_unlock_affected_editor(self) -> None:
        """同名类型的文案变更不影响使用，增删字段和类型变更在前置检查中一次定位。"""
        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            contract = plan["api_contracts"][0]
            endpoint = contract["endpoints"][0]
            endpoint["response_schema_ref"] = "Result"
            fields = {"amount": {"type": "number"}, "note": {"type": "string"}}
            contract["schemas"]["Result"] = {"type": "object", "required": [], "properties": fields}
            _write_plan(workspace, plan)
            mappings = [{"endpointField": {k: v for k, v in field.items() if k not in {"nodeType", "id"}},
                         "mappingType": "business_description", "businessDescription": "返回订单信息"}
                        for field in endpoint_field_nodes(contract, endpoint)]
            design = _empty_design(workspace, "orders.list").model_dump(by_alias=True)
            write_endpoint_design(workspace, EndpointApiDesign.model_validate({**design, "fieldMappings": mappings}))
            write_endpoint_design(workspace, _empty_design(workspace, "orders.create"))
            fields["amount"]["description"] = "订单总金额。"
            _write_plan(workspace, plan)
            self.assertTrue(api_design_readiness(workspace, plan, target_type="page", target_id="orders")["ready"])
            fields["amount"]["type"] = "string"
            del fields["note"]
            fields["currency"] = {"type": "string"}
            _write_plan(workspace, plan)
            result = api_design_readiness(workspace, plan, target_type="page", target_id="orders")
            self.assertEqual([item["endpoint_id"] for item in result["missing_api_designs"]], ["orders.list"])
            reason = result["missing_api_designs"][0]["reason"]
            for text in ("amount 类型从 number 变为 string", "note 已删除", "currency 缺少映射"):
                self.assertIn(text, reason)
            payload = initial_api_design_payload(workspace, plan, "orders-api", "orders.list")
            self.assertEqual(payload["existingStatus"]["status"], "stale")
            self.assertEqual(payload["existingStatus"]["reason"], reason)
            with self.assertRaisesRegex(ValueError, "currency"):
                load_confirmed_endpoint_designs(workspace, plan, ["orders.list"])
            self.assertEqual(len(load_confirmed_endpoint_designs(workspace, plan, ["orders.create"])), 1)

    def test_request_description_and_order_do_not_invalidate_mapping(self) -> None:
        """请求参数按位置和名称匹配，变化时给出具体参数，避免要求无关接口重配。"""
        from app.services.api_design_mapping_rules import endpoint_change_reason
        before = {"id": "orders.list", "parameters": [
            {"name": "page", "in": "query", "schema": {"type": "integer"}},
            {"name": "filter", "in": "query", "schema": {"type": "string"}},
        ]}
        after = json.loads(json.dumps(before))
        after["parameters"].reverse()
        after["parameters"][0]["schema"]["description"] = "筛选条件。"
        self.assertEqual(endpoint_change_reason(before, after), "")
        after["parameters"][0]["required"] = True
        self.assertIn("filter", endpoint_change_reason(before, after))
        after["parameters"][0]["name"] = "keyword"
        reason = endpoint_change_reason(before, after)
        self.assertIn("新增 query 参数 keyword", reason)
        self.assertIn("已删除 query 参数 filter", reason)

    def test_changed_endpoint_definition_invalidates_only_that_mapping(self) -> None:
        """接口定义真的变了才作废，且不影响同页面其它接口的映射。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            _write_plan(workspace, plan)
            for endpoint_id in ("orders.list", "orders.create"):
                write_endpoint_design(workspace, _empty_design(workspace, endpoint_id))

            changed = json.loads(json.dumps(plan))
            changed["api_contracts"][0]["endpoints"][0]["path"] = "/v2/orders"
            _write_plan(workspace, changed)

            readiness = api_design_readiness(workspace, changed, target_type="page", target_id="orders")
            self.assertFalse(readiness["ready"])
            stale = {
                item["endpoint_id"] for item in readiness["api_designs"] if item["status"] == "stale"
            }
            self.assertEqual(stale, {"orders.list"})
            self.assertIn("接口路径", readiness["missing_api_designs"][0]["reason"])

    def test_invalid_confirmed_mapping_is_stale(self) -> None:
        """正式产物含有草稿态未配置字段时必须回到 stale。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan = _plan()
            _write_plan(workspace, plan)
            paths = write_endpoint_design(workspace, _empty_design(workspace, "orders.list"))
            payload = json.loads(Path(paths["json_path"]).read_text(encoding="utf-8"))
            payload["fieldMappings"] = [{
                "endpointField": {
                    "side": "response",
                    "location": "response_body",
                    "path": "status",
                    "type": "string",
                    "required": False,
                    "description": "",
                },
                "mappingType": "unconfigured",
            }]
            Path(paths["json_path"]).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            readiness = api_design_readiness(
                workspace,
                plan,
                target_type="endpoint",
                target_id="orders.list",
                api_contract_id="orders-api",
            )
            self.assertFalse(readiness["ready"])
            self.assertEqual(readiness["missing_api_designs"][0]["status"], "stale")


def _plan() -> dict:
    """返回一个页面依赖两个 Endpoint 的最小 TechnicalPlan。"""

    sections = parse_source(render_source({
        "entities": [{"id": "Order", "name": "订单", "fields": [{"name": "id", "type": "string"}]}],
        "pages": [{"pageId": "orders", "references": {"endpoint_dependencies": [
            {"endpoint_id": "orders.list"}, {"endpoint_id": "orders.create"},
        ]}}],
        "api_contracts": [
            {
                "id": "orders-api",
                "entity_ids": ["Order"],
                "schemas": {},
                "endpoints": [
                    {"id": "orders.list", "method": "GET", "path": "/orders"},
                    {"id": "orders.create", "method": "POST", "path": "/orders"},
                ],
            }
        ],
    }))
    return {**sections, "artifact_type": "technical-plan", "confirmation_status": "confirmed"}


def _write_plan(workspace: str, plan: dict) -> None:
    """写入用于计算 API 设计上游指纹的规范文件。"""

    path = Path(workspace) / ".devagentstudio" / "plans" / "technical-plan.json"
    persist_technical(path, plan)


def _empty_design(workspace: str, endpoint_id: str) -> EndpointApiDesign:
    """构造无业务字段 Endpoint 的合法确认产物。"""

    plan = read_technical(Path(workspace) / ".devagentstudio/plans/technical-plan.json").plan
    endpoint = next(item for item in plan["api_contracts"][0]["endpoints"] if item["id"] == endpoint_id)
    return EndpointApiDesign.model_validate(
        {
            "apiContractId": "orders-api",
            "endpointId": endpoint_id,
            "endpointContract": endpoint,
            "artifactRevision": "0123456789abcdef0123456789abcdef",
            "fieldMappings": [],
            "basedOn": [{"artifactKey": "technical-plan", "sha256": technical_plan_sha256(workspace)}],
            "confirmedAt": datetime.now(UTC),
        }
    )


if __name__ == "__main__":
    unittest.main()

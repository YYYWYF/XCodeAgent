"""Endpoint API 设计独立配置服务的当前契约测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.endpoint_design_detail import (
    EndpointDesignDetailRequest,
    EndpointDesignPrepareRequest,
    EndpointDesignSaveRequest,
    prepare_endpoint_design,
    read_endpoint_design_detail,
    save_endpoint_design,
)
from app.services.api_design import ApiDesignError


class EndpointDesignDetailTests(unittest.TestCase):
    """验证查询目标隔离、编辑准备、revision 冲突以及 pending/stale 投影。"""

    def test_prepare_planned_sources(self) -> None:
        """首次准备按已确认契约带入来源，暂存草稿优先且不自动确认。"""
        from app.services.application_tables import registry_path
        from types import SimpleNamespace

        endpoint = {"id": "orders.list", "name": "订单列表", "method": "GET", "path": "/orders"}
        table = {"sourceId": "db", "table": "orders"}
        operation = {"sourceId": "api", "directoryId": "catalog", "operationId": "categories"}
        database = SimpleNamespace(id="db", type="database", mode="direct", schema_name="shop")
        with tempfile.TemporaryDirectory() as workspace, patch(
            "app.services.endpoint_design_detail._read_current_technical_plan", return_value={}
        ), patch("app.services.endpoint_design_detail.read_endpoint_design", return_value=None), patch(
            "app.services.endpoint_design_detail.technical_plan_sha256", return_value="c" * 64
        ), patch("app.services.endpoint_design_detail.read_binding_draft", return_value=None) as saved, patch(
            "app.services.endpoint_design_detail.initial_api_design_payload"
        ) as initial, patch("app.services.data_sources.public_catalog", return_value=SimpleNamespace(sources=[database])):
            request = EndpointDesignPrepareRequest(workspaceRoot=workspace, apiContractId="orders", endpointId=endpoint["id"])
            registry = registry_path(workspace)
            registry.parent.mkdir(parents=True)
            registry.touch()

            def prepare(source: dict) -> dict:
                """替换本次清单的来源并重新准备空白映射。"""
                row = {"name": endpoint["name"], "contractId": endpoint["id"], "source": source}
                initial.return_value = {"endpoint": endpoint, "endpointFields": [{}], "draft": {}}
                with patch("app.services.application_tables.read_registry", return_value={
                    "sources": {"orders": {endpoint["id"]: row}}, "binding": None,
                }):
                    return prepare_endpoint_design(request)["payload"]

            single = prepare({"kind": "table", "tables": [table]})["draft"]
            self.assertEqual(single["sourceBinding"], {"sourceType": "database", "schema": "shop", **table})
            self.assertNotIn("databaseJoins", single)
            joined = prepare({"kind": "table", "tables": [table, {**table, "table": "items"}]})["draft"]
            self.assertEqual(joined["databaseJoins"][0]["table"], "items")
            self.assertIsNone(joined["databaseJoins"][0]["kind"])
            external = prepare({"kind": "external", **operation})["draft"]
            self.assertEqual(external["sourceBinding"], {"sourceType": "external_api", **operation})
            composition = {"kind": "compose", "tables": [table], "operations": [operation], "rules": "按分类编码补充名称"}
            payload = prepare(composition)
            self.assertEqual(payload["plannedComposition"], {"tables": [table], "operations": [operation]})
            self.assertEqual(payload["draft"], {"implementationDescription": composition["rules"]})
            deferred = prepare({"kind": "compose"})
            self.assertEqual(deferred["plannedComposition"], {"tables": [], "operations": []})
            self.assertEqual(deferred["draft"], {"implementationDescription": ""})
            saved.return_value = {"draft": {"fieldMappings": []}}
            self.assertNotIn("plannedComposition", prepare(composition))

    def test_missing_json_is_pending_without_writing(self) -> None:
        """缺少 JSON 时返回 pending，查询不会创建目录或产物。"""

        with tempfile.TemporaryDirectory() as workspace:
            detail = read_endpoint_design_detail(
                EndpointDesignDetailRequest(
                    workspaceRoot=workspace,
                    apiContractId="orders-api",
                    endpointId="orders.list",
                )
            )
            self.assertEqual(detail["status"], "pending")
            self.assertIsNone(detail["design"])
            self.assertFalse((Path(workspace) / ".devagentstudio").exists())

    def test_stale_design_remains_readable(self) -> None:
        """上游指纹变化时保留旧设计供只读查看，并返回 stale 原因。"""

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.services.endpoint_design_detail.endpoint_design_status",
                return_value={"status": "stale", "designed": False, "reason": "TechnicalPlan 已变化。"},
            ), patch(
                "app.services.endpoint_design_detail.read_endpoint_design",
                return_value={"apiContractId": "orders-api", "endpointId": "orders.list", "fieldMappings": []},
            ):
                detail = read_endpoint_design_detail(
                    EndpointDesignPrepareRequest(
                        workspaceRoot=workspace,
                        apiContractId="orders-api",
                        endpointId="orders.list",
                    )
                )
            self.assertEqual(detail["status"], "stale")
            self.assertEqual(detail["design"]["endpointId"], "orders.list")
            self.assertNotIn("markdown", detail)

    def test_save_rejects_revision_conflict_before_writing(self) -> None:
        """编辑器基于旧 revision 保存时应拒绝覆盖其他操作的新版本。"""

        with tempfile.TemporaryDirectory() as workspace:
            request = EndpointDesignSaveRequest(
                workspaceRoot=workspace,
                apiContractId="orders-api",
                endpointId="orders.list",
                baseRevision="a" * 32,
                draft={"apiContractId": "orders-api", "endpointId": "orders.list"},
            )
            with patch(
                "app.services.endpoint_design_detail._read_current_technical_plan",
                return_value={"api_contracts": []},
            ), patch(
                "app.services.endpoint_design_detail.read_endpoint_design",
                return_value={"artifactRevision": "b" * 32},
            ), patch(
                "app.services.endpoint_design_detail.confirm_api_design"
            ) as confirm:
                with self.assertRaises(ApiDesignError):
                    save_endpoint_design(request)
            confirm.assert_not_called()

    def test_prepare_returns_existing_revision_and_full_editor_payload(self) -> None:
        """独立编辑器准备阶段同时返回完整字段草稿和当前 artifact revision。"""

        with tempfile.TemporaryDirectory() as workspace:
            with patch(
                "app.services.endpoint_design_detail._read_current_technical_plan",
                return_value={"api_contracts": []},
            ), patch(
                "app.services.endpoint_design_detail.initial_api_design_payload",
                return_value={"endpointFields": [], "draft": {"fieldMappings": []}},
            ), patch(
                "app.services.endpoint_design_detail.read_endpoint_design",
                return_value={"artifactRevision": "revision-1", "fieldMappings": []},
            ), patch(
                "app.services.endpoint_design_detail.technical_plan_sha256", return_value="c" * 64,
            ):
                result = prepare_endpoint_design(
                    EndpointDesignDetailRequest(
                        workspaceRoot=workspace,
                        apiContractId="orders-api",
                        endpointId="orders.list",
                    )
                )
            self.assertEqual(result["artifactRevision"], "revision-1")
            self.assertEqual(result["payload"]["draft"]["fieldMappings"], [])

    def test_save_does_not_invalidate_formal_build_task_plan(self) -> None:
        """保存独立 API 映射时不得改写工作区唯一的 Formal DAG 计划。"""

        with tempfile.TemporaryDirectory() as workspace:
            plan_path = Path(workspace) / ".devagentstudio" / "plans" / "build-task-plan.json"
            plan_path.parent.mkdir(parents=True)
            formal_plan = {
                "status": "ready",
                "confirmation_status": "confirmed",
                "marker": "formal-plan-a",
            }
            plan_path.write_text(json.dumps(formal_plan), encoding="utf-8")
            request = EndpointDesignSaveRequest(
                workspaceRoot=workspace,
                apiContractId="orders-api",
                endpointId="orders.list",
                baseRevision="a" * 32,
                draft={"apiContractId": "orders-api", "endpointId": "orders.list"},
            )
            with patch(
                "app.services.endpoint_design_detail._read_current_technical_plan",
                return_value={"api_contracts": []},
            ), patch(
                "app.services.endpoint_design_detail.read_endpoint_design",
                return_value={"artifactRevision": "a" * 32},
            ), patch(
                "app.services.endpoint_design_detail.confirm_api_design",
                return_value={"design": {"artifactRevision": "b" * 32}, "artifacts": {}},
            ), patch(
                "app.services.endpoint_design_detail.endpoint_design_status",
                return_value={"status": "confirmed", "designed": True, "reason": ""},
            ):
                result = save_endpoint_design(request)

            self.assertEqual(result["status"], "saved")
            self.assertEqual(json.loads(plan_path.read_text(encoding="utf-8")), formal_plan)

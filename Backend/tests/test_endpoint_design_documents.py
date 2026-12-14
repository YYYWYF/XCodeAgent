"""Endpoint API 设计JSON产物测试。"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from app.domain.api_design import EndpointApiDesign
from app.workspace.endpoint_design_documents import (
    endpoint_design_path,
    endpoint_design_stem,
    endpoint_design_status,
    read_endpoint_design,
    technical_plan_sha256,
    write_endpoint_design,
)


class EndpointDesignDocumentsTests(unittest.TestCase):
    """验证当前版 JSON 与 TechnicalPlan 指纹必须共同有效。"""

    def test_endpoint_names_preserve_full_identity_on_windows_safe_paths(self) -> None:
        """中文、大小写、分隔符和长标识不能碰撞，且与 Electron 使用同一固定路径。"""

        contract = "family_account_record_contract"
        identities = [
            (contract, f"{contract}.{name}")
            for name in ("查询家庭账目记录", "记录家庭支出", "编辑账目记录", "删除账目记录")
        ] + [("a--b", "c"), ("a", "b--c"), ("API", "list"), ("api", "list"),
             ("a/b", "c"), ("a:b", "c"), ("长" * 256, "接口" * 128)]
        stems = [endpoint_design_stem(*identity) for identity in identities]
        self.assertEqual(len(set(stems)), len(identities))
        self.assertEqual(stems[0], "endpoint--8533e0d4c4ff8643055b4cc680e9a033094a15ad817e231583b83fb9496a1c7d")
        for stem in stems:
            self.assertRegex(stem, r"^endpoint--[a-f0-9]{64}$")

    def test_chinese_endpoints_remain_readable_after_all_are_saved(self) -> None:
        """连续保存同契约的四个中文接口后，每份映射仍按自身身份可读。"""

        with tempfile.TemporaryDirectory(prefix="家庭账目 ") as workspace:
            _write_technical_plan(workspace, {"artifact_type": "technical-plan"})
            contract = "family_account_record_contract"
            ids = [f"{contract}.{name}" for name in ("查询家庭账目记录", "记录家庭支出", "编辑账目记录", "删除账目记录")]
            for endpoint in ids:
                design = _design(workspace).model_copy(update={
                    "api_contract_id": contract, "endpoint_id": endpoint,
                    "endpoint_contract": {"id": endpoint, "method": "GET", "path": "/records"},
                })
                write_endpoint_design(workspace, design)
            for endpoint in ids:
                saved = read_endpoint_design(workspace, contract, endpoint)
                self.assertIsNotNone(saved)
                self.assertEqual(saved["endpointId"], endpoint)
                self.assertEqual(endpoint_design_status(workspace, contract, endpoint)["status"], "confirmed")

    def test_round_trip_requires_json_and_current_fingerprint(self) -> None:
        """已确认的映射写入后可读，正式规划移除对应接口后变为需重新设计。"""
        from app.workspace.technical_plan_documents import persist_technical
        from app.workspace.technical_plan_source import parse_source, render_source

        with tempfile.TemporaryDirectory() as workspace:
            path = Path(workspace) / ".devagentstudio/plans/technical-plan.json"
            plan = parse_source(render_source({"api_contracts": [{"id": "orders-api", "endpoints": [
                {"id": "orders.list", "method": "GET", "path": "/orders"},
            ]}]}))
            plan.update(artifact_type="technical-plan", confirmation_status="confirmed")
            persist_technical(path, plan)
            design = _design(workspace).model_copy(update={"endpoint_contract": plan["api_contracts"][0]["endpoints"][0]})
            paths = write_endpoint_design(workspace, design)
            self.assertTrue(Path(paths["json_path"]).is_file())
            self.assertEqual(paths["sha256"], hashlib.sha256(Path(paths["json_path"]).read_bytes()).hexdigest())
            self.assertFalse(Path(paths["json_path"]).with_suffix(".md").exists())
            self.assertIsNotNone(read_endpoint_design(workspace, "orders-api", "orders.list"))
            self.assertEqual(endpoint_design_status(workspace, "orders-api", "orders.list")["status"], "confirmed")

            persist_technical(path, {**plan, "api_contracts": []})
            self.assertIsNone(read_endpoint_design(workspace, "orders-api", "orders.list"))
            self.assertEqual(endpoint_design_status(workspace, "orders-api", "orders.list")["status"], "stale")

    def test_invalid_json_is_stale(self) -> None:
        """JSON 结构无效时标记为 stale。"""

        with tempfile.TemporaryDirectory() as workspace:
            _write_technical_plan(workspace, {"artifact_type": "technical-plan"})
            json_path = endpoint_design_path(workspace, "orders-api", "orders.list")
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text("{}\n", encoding="utf-8")
            self.assertEqual(endpoint_design_status(workspace, "orders-api", "orders.list")["status"], "stale")

    def test_legacy_graph_artifact_is_stale_without_conversion(self) -> None:
        """旧 nodes/mappings 图结构只能标记 stale，不能被静默转换。"""

        with tempfile.TemporaryDirectory() as workspace:
            _write_technical_plan(workspace, {"artifact_type": "technical-plan"})
            design = _design(workspace)
            paths = write_endpoint_design(workspace, design)
            json_path = Path(paths["json_path"])
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            payload.pop("fieldMappings", None)
            payload["schemaVersion"] = "endpoint-dynamic-mapping.v1"
            payload["artifactType"] = "endpoint-dynamic-mapping"
            payload["nodes"] = []
            payload["mappings"] = []
            json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            self.assertIsNone(read_endpoint_design(workspace, "orders-api", "orders.list"))
            self.assertEqual(endpoint_design_status(workspace, "orders-api", "orders.list")["status"], "stale")

    def test_v4_artifact_requires_reconfiguration(self) -> None:
        """旧正式版本只报告需重新配置，不能被当前读取器接受。"""

        with tempfile.TemporaryDirectory() as workspace:
            _write_technical_plan(workspace, {"artifact_type": "technical-plan"})
            paths = write_endpoint_design(workspace, _design(workspace))
            json_path = Path(paths["json_path"])
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            payload["schemaVersion"] = "endpoint-field-mapping.v4"
            json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            self.assertIsNone(read_endpoint_design(workspace, "orders-api", "orders.list"))
            self.assertEqual(endpoint_design_status(workspace, "orders-api", "orders.list")["reason"], "API 设计需重新配置。")

    def test_removed_scene_entity_shape_is_not_current_design(self) -> None:
        """已移除的场景实体字段不能被当前 Pydantic 产物模型读取。"""

        with tempfile.TemporaryDirectory() as workspace:
            _write_technical_plan(workspace, {"artifact_type": "technical-plan"})
            design = _design(workspace)
            paths = write_endpoint_design(workspace, design)
            json_path = Path(paths["json_path"])
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            payload["sceneEntities"] = [{"id": "scene", "name": "现场实体", "fields": []}]
            json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            self.assertIsNone(read_endpoint_design(workspace, "orders-api", "orders.list"))
            self.assertEqual(endpoint_design_status(workspace, "orders-api", "orders.list")["status"], "stale")

    def test_publish_failure_preserves_previous_json(self) -> None:
        """替换失败时保留原有 JSON 并清理临时文件。"""

        with tempfile.TemporaryDirectory() as workspace:
            _write_technical_plan(workspace, {"artifact_type": "technical-plan"})
            design = _design(workspace)
            paths = write_endpoint_design(workspace, design)
            old_json = Path(paths["json_path"]).read_text(encoding="utf-8")
            updated = design.model_copy(update={"artifact_revision": "fedcba9876543210fedcba9876543210"})
            with patch(
                "app.workspace.endpoint_design_documents._publish_temporary_file",
                side_effect=OSError("simulated publish failure"),
            ):
                with self.assertRaises(OSError):
                    write_endpoint_design(workspace, updated)
            self.assertEqual(Path(paths["json_path"]).read_text(encoding="utf-8"), old_json)
            self.assertEqual(list(Path(paths["json_path"]).parent.glob(".*.tmp")), [])


def _write_technical_plan(workspace: str, value: dict) -> None:
    """在隔离工作区写入规范 TechnicalPlan。"""

    path = Path(workspace) / ".devagentstudio" / "plans" / "technical-plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _design(workspace: str) -> EndpointApiDesign:
    """构造不依赖真实数据源的当前版已确认设计。"""

    return EndpointApiDesign.model_validate(
        {
            "apiContractId": "orders-api",
            "endpointId": "orders.list",
            "endpointContract": {"id": "orders.list", "method": "GET", "path": "/orders"},
            "artifactRevision": "0123456789abcdef0123456789abcdef",
            "fieldMappings": [],
            "sourceSnapshots": [],
            "basedOn": [{"artifactKey": "technical-plan", "sha256": technical_plan_sha256(workspace)}],
            "confirmedAt": datetime.now(UTC),
        }
    )


if __name__ == "__main__":
    unittest.main()

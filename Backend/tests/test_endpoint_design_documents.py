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
    endpoint_design_status,
    read_endpoint_design,
    technical_plan_sha256,
    write_endpoint_design,
)


class EndpointDesignDocumentsTests(unittest.TestCase):
    """验证当前版 JSON 与 TechnicalPlan 指纹必须共同有效。"""

    def test_round_trip_requires_json_and_current_fingerprint(self) -> None:
        """JSON写入后可读，TechnicalPlan 改变后立即变为需重新设计。"""

        with tempfile.TemporaryDirectory() as workspace:
            _write_technical_plan(workspace, {"artifact_type": "technical-plan", "revision": 1})
            design = _design(workspace)
            paths = write_endpoint_design(workspace, design)
            self.assertTrue(Path(paths["json_path"]).is_file())
            self.assertEqual(paths["sha256"], hashlib.sha256(Path(paths["json_path"]).read_bytes()).hexdigest())
            self.assertFalse(Path(paths["json_path"]).with_suffix(".md").exists())
            self.assertIsNotNone(read_endpoint_design(workspace, "orders-api", "orders.list"))
            self.assertEqual(endpoint_design_status(workspace, "orders-api", "orders.list")["status"], "confirmed")

            _write_technical_plan(workspace, {"artifact_type": "technical-plan", "revision": 2})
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

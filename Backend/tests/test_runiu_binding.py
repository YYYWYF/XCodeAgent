"""孺牛字段映射从目录到正式快照的回归。"""
import json
import unittest
from tempfile import TemporaryDirectory

from app.workspace.endpoint_design_documents import read_endpoint_design
from app.services.data_sources import DataSourceError, mutate_catalog, public_catalog
from app.services.api_design import confirm_api_design, endpoint_api_fields, load_external_operation
from tests.test_application_config_mutation import _write_application
from tests.test_api_design import _configured_mappings, _snapshot, _technical_plan, _write_plan


class RuniuBindingTests(unittest.TestCase):
    """覆盖孺牛能力开关、请求字段以及确认后的关联标识。"""

    def test_confirm_runiu_mapping(self):
        """只有启用能力并完成入参映射后才能生成含流程标识的快照。"""
        with TemporaryDirectory() as workspace:
            path = _write_application(workspace)
            source = {
                "type": "external_api", "id": "r", "name": "申请", "baseUrl": "${RUNIU_CREATE_TICKET_URL}",
                "runiuRelatedKey": "change", "directories": [{"id": "d", "name": "默认目录", "operations": [
                    {"id": "op", "name": "申请", "method": "POST", "path": "/", "requestSample": {"title": ""}}
                ]}],
            }
            with self.assertRaises(DataSourceError):
                mutate_catalog(workspace, action="create", source=source)
            config = json.loads(path.read_text(encoding="utf-8"))
            config["auth"]["enable"] = True
            config["runiu"] = {"enabled": True}
            path.write_text(json.dumps(config), encoding="utf-8")
            mutate_catalog(workspace, action="create", source=source)
            self.assertEqual(public_catalog(workspace).sources[0].runiu_related_key, "change")
            metadata = load_external_operation(workspace, "r", "d", "op")
            self.assertTrue(metadata["fields"][0]["required"])
            plan = _technical_plan()
            _write_plan(workspace, plan)
            contract = plan["api_contracts"][0]
            fields = endpoint_api_fields(contract, contract["endpoints"][0])
            binding = {"sourceType": "external_api", "sourceId": "r", "directoryId": "d", "operationId": "op"}
            draft = {"fieldMappings": _configured_mappings(fields), "sourceBinding": binding, "externalApiBindings": []}
            action = {"action": "confirm", "apiContractId": contract["id"], "endpointId": "orders.create", "draft": draft}
            with self.assertRaisesRegex(ValueError, "必填字段尚未映射"):
                confirm_api_design(workspace, plan, action)
            draft["externalApiBindings"].append({
                "externalField": {**binding, "section": "request_body", "path": "title", "type": "string"},
                "right": {"kind": "endpoint", "endpointField": _snapshot(next(f for f in fields if f["path"] == "orderId"))},
            })
            result = confirm_api_design(workspace, plan, action)
            self.assertIn('"runiuRelatedKey": "change"', json.dumps(result["design"]))
            reopened = read_endpoint_design(workspace, contract["id"], "orders.create")
            self.assertIsNotNone(reopened)
            self.assertEqual(reopened["externalApiBindings"], result["design"]["externalApiBindings"])
            self.assertEqual(reopened["sourceBinding"], binding)

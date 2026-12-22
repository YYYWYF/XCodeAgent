"""孺牛字段映射从目录到正式快照的回归。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.agents.data_source.execution_config import batch_required_builtin_skill_names
from app.agents.data_source.generator import generate_data_sources_with_deep_agent
from app.agents.data_source.prompts import data_source_generation_prompt
from app.agents.data_source.prompt_context import execution_task_packet
from app.services.task_generation_policy import required_bootstrap_source_types
from app.services.unit_generation_requirements import _backend_requirements
from app.services.unit_generation_requirement_targets import endpoint_source_types
from app.workspace.endpoint_design_documents import read_endpoint_design
from app.services.data_sources import DataSourceError, mutate_catalog, public_catalog
from app.services.api_design import (
    ApiDesignError, api_design_readiness, confirm_api_design, endpoint_api_fields,
    initial_api_design_payload, load_confirmed_endpoint_designs, load_external_operation,
)
from app.agents.main.technical_plan_contract_batch_prompts import _context
from app.agents.main.technical_plan_generation_prompts import contract_prompt
from app.agents.main.technical_plan_whole_prompt import whole_prompt
from tests.test_application_config_mutation import _write_application
from tests.test_api_design import _configured_mappings, _snapshot, _technical_plan, _write_plan


class RuniuBindingTests(unittest.TestCase):
    """覆盖孺牛路由、能力开关、请求字段以及确认后的关联标识。"""

    def test_controller_prompt_uses_installed_template_context_path(self):
        """Controller 执行只收到模板配置的路径，支持 Spring Boot 的两种键名。"""
        snapshot = {"backend": {"dir_structure": "backend/"}}
        for source, expected in (
            ("server:\n  port: 8080\n", ""),
            ("server:\n  servlet:\n    context-path: /api\n", "/api"),
            ("server:\r\n  servlet:\r\n    contextPath: /api\r\n", "/api"),
        ):
            with self.subTest(source=source), TemporaryDirectory(prefix="路由配置 ") as workspace:
                config = Path(workspace) / "backend/src/main/resources/application.yml"
                config.parent.mkdir(parents=True)
                config.write_bytes((source + "privateSetting: do-not-project\n").encode("utf-8"))
                prompt = data_source_generation_prompt(
                    project_plan={}, workspace_snapshot=snapshot, tasks=[], controller_workspace=workspace,
                )
                self.assertIn(f'"backend_servlet_context_path": "{expected}"', prompt)
                self.assertNotIn("do-not-project", prompt)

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
            op = source["directories"][0]["operations"][0]
            with self.assertRaisesRegex(DataSourceError, "至少需要一个"):
                mutate_catalog(workspace, action="create", source={
                    **source, "directories": [{"id": "d", "name": "默认目录", "operations": [
                        {**op, "requestSample": {}}
                    ]}],
                })
            mutate_catalog(workspace, action="create", source=source)
            self.assertEqual(public_catalog(workspace).sources[0].runiu_related_key, "change")
            metadata = load_external_operation(workspace, "r", "d", "op")
            self.assertTrue(metadata["fields"][0]["required"])
            self.assertEqual(metadata["fields"][0]["type"], "unknown")
            self.assertEqual(
                {field["path"]: field["type"] for field in metadata["fields"] if field["section"] == "response_body"},
                {"ticketId": "integer", "ticketSn": "string", "status": "integer"},
            )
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
                "externalField": {**binding, "section": "request_body", "path": "title", "type": "unknown"},
                "right": {"kind": "endpoint", "endpointField": _snapshot(next(f for f in fields if f["location"] == "query" and f["type"] == "boolean"))},
            })
            response = next(field for field in fields if field["side"] == "response")
            draft["fieldMappings"] = [
                item if item["endpointField"]["side"] != "response" else {
                    "endpointField": _snapshot(response), "mappingType": "source_mapping",
                    "processingType": "direct", "sourceFields": [
                        {**binding, "section": "response_body", "path": "ticketSn", "type": "string"}
                    ],
                } for item in draft["fieldMappings"]
            ]
            result = confirm_api_design(workspace, plan, action)
            self.assertIn('"runiuRelatedKey": "change"', json.dumps(result["design"]))
            reopened = read_endpoint_design(workspace, contract["id"], "orders.create")
            self.assertIsNotNone(reopened)
            self.assertEqual(reopened["externalApiBindings"], result["design"]["externalApiBindings"])
            self.assertEqual(reopened["sourceBinding"], binding)


            # 同一份已确认产物进入规划、挂载 Skill 和 Java 执行任务包。
            key = (contract["id"], "orders.create")
            sources = endpoint_source_types([reopened], {key: {}})[key]
            self.assertEqual(sources, {"runiu"})
            self.assertFalse(required_bootstrap_source_types({
                "required_unit_ids": ["backend:bootstrap"], "endpoint_designs": [reopened],
            }))
            self.assertEqual(
                {item.source_refs["kind"] for item in _backend_requirements(key, sources)},
                {"backend.objects", "backend.application_service", "backend.endpoint_controller"},
            )
            task = {"source_refs": {"backend_stage": "business", "endpoint_designs": [reopened],
                                    "target": {"api_contract_id": key[0]}, "endpoint_ids": [key[1]]}}
            packet = execution_task_packet(plan, task)
            self.assertIn("springboot-runiu-api", batch_required_builtin_skill_names([task]))
            self.assertTrue(any(path.endswith("/springboot-runiu-api/SKILL.md") for path in packet["instruction_paths"]))
            self.assertFalse(any(path.endswith("/business-external-api.md") for path in packet["instruction_paths"]))
            design = packet["implementation_contract"]["api_design"]
            self.assertEqual(design["runiu"], {"relatedKey": "change", "fields": [{"key": "title", "request": "query.verbose"}]})
            self.assertNotIn("connection", next(iter(design["sources"].values())))

            self.assertEqual(design["fieldMappings"][response["path"]]["source"], "external_api_1.response_body.ticketSn")

            source["runiuRelatedKey"] = "edited"
            mutate_catalog(workspace, action="update", source=source)
            self.assertFalse(api_design_readiness(
                workspace, plan, target_type="endpoint", target_id=key[1], api_contract_id=key[0]
            )["ready"])
            self.assertEqual(initial_api_design_payload(workspace, plan, *key)["existingStatus"]["status"], "stale")
            with self.assertRaisesRegex(ApiDesignError, "关联 Key 已变化"):
                load_confirmed_endpoint_designs(workspace, plan, [key[1]])
            with patch("app.agents.data_source.generator._invoke_live_data_source_agent") as invoke:
                with self.assertRaisesRegex(ApiDesignError, "关联 Key 已变化"):
                    generate_data_sources_with_deep_agent(
                        project_plan=plan, build_task_plan={}, workspace_snapshot={}, tasks=[task], workspace=workspace,
                    )
                invoke.assert_not_called()
            confirm_api_design(workspace, plan, action)
            op["requestSample"]["extra"] = ""
            mutate_catalog(workspace, action="update", source=source)
            with self.assertRaisesRegex(ApiDesignError, "字段已变化"):
                load_confirmed_endpoint_designs(workspace, plan, [key[1]])

            config["runiu"]["enabled"] = False
            path.write_text(json.dumps(config), encoding="utf-8")
            with self.assertRaisesRegex(DataSourceError, "启用一号通和孺牛"):
                load_confirmed_endpoint_designs(workspace, plan, [key[1]])

    def test_technical_plan_batch_only_receives_scoped_runiu_actions(self):
        """技术契约生成只收到当前接口关联的已确认孺牛意图。"""
        integrations = [
            {"system": "runiu", "required": True, "pageId": "orders", "actionId": action, "purpose": purpose}
            for action, purpose in [("submit", "启动发布工单"), ("cancel", "启动撤销工单")]
        ]
        requirement = {
            "application_config": {"runiu": {"enabled": True}},
            "confirmed_product_plan": {
                "pages": [{"pageId": "orders", "actions": [{"actionId": "submit"}, {"actionId": "cancel"}]}],
                "external_integrations": integrations,
            },
        }
        catalog = {"entities": [], "action_bindings": [
            {"pageId": "orders", "actionId": "submit", "endpointId": "orders.submit"}
        ]}
        spec = {"id": "orders", "name": "订单", "page_ids": ["orders"], "entity_ids": [], "base_path": "/api/orders",
                "endpoints": [{"id": "orders.submit", "name": "提交订单", "method": "POST", "path": "/api/orders"}]}
        prompt = _context(requirement, catalog, spec, {"orders.submit"})
        self.assertIn("启动发布工单", prompt)
        self.assertNotIn("启动撤销工单", prompt)
        self.assertIn("启动发布工单", contract_prompt(requirement, catalog, spec))
        # 首版整稿也必须看到孺牛联动，并明确模板工单不需要业务实体。
        whole = whole_prompt(requirement)
        self.assertIn('"external_integrations":', whole)
        self.assertIn("runiu_task 是模板自带的表", whole)
        self.assertIn("接口分组的关联实体留空", whole)
        requirement["application_config"]["runiu"]["enabled"] = False
        self.assertNotIn("启动发布工单", _context(requirement, catalog, spec))
        self.assertNotIn('"external_integrations":', whole_prompt(requirement))

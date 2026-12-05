from __future__ import annotations

import unittest

from app.services.api_contract_validation import (
    validate_api_contract_consistency,
    validate_api_contract_definitions,
)


class ApiContractValidationTests(unittest.TestCase):
    def test_missing_response_reference_identifies_field_and_contract_schema(self) -> None:
        """错误明确指出响应引用字段，补正后通过且 DELETE 的原豁免不变。"""

        endpoint = {"id": "english.random", "method": "GET", "path": "/english/random"}
        plan = {"entities": [], "api_contracts": [{
            "id": "english", "entity_ids": [],
            "schemas": {"EnglishResponse": {"type": "object"}}, "endpoints": [endpoint],
        }]}
        for name in ("responses", "response_schema", "responseSchema"):
            with self.subTest(field=name):
                endpoint[name] = {"$ref": "EnglishResponse"}
                errors = validate_api_contract_consistency(plan)
                self.assertEqual(len(errors), 1)
                self.assertIn("缺少 response_schema_ref", errors[0])
                self.assertIn("api_contracts/english/schemas", errors[0])
                self.assertIn("api_contracts/english/endpoints/english.random/response_schema_ref", errors[0])
                endpoint.pop(name)
        endpoint["response_schema_ref"] = "EnglishResponse"
        self.assertEqual(validate_api_contract_consistency(plan), [])
        endpoint.pop("response_schema_ref")
        endpoint["method"] = "DELETE"
        self.assertEqual(validate_api_contract_consistency(plan), [])

    def test_bodyless_post_command_is_allowed_when_semantics_use_path_and_auth(self) -> None:
        """命令型 POST 由路径参数和登录态表达完整语义时允许没有请求体。"""

        project_plan = {
            "entities": [{"id": "Photo", "name": "Photo", "fields": []}],
            "api_contracts": [
                {
                    "id": "photo_api",
                    "entity_ids": ["Photo"],
                    "schemas": {"PhotoActionOutput": {"type": "object"}},
                    "endpoints": [
                        {
                            "id": "photo_api.like",
                            "method": "POST",
                            "path": "/photos/{photoId}/like",
                            "parameters": [
                                {
                                    "name": "photoId",
                                    "in": "path",
                                    "required": True,
                                    "schema": {"type": "string"},
                                }
                            ],
                            "request_schema_ref": None,
                            "response_schema_ref": "PhotoActionOutput",
                            "authentication": {"required": True, "roles": ["user"]},
                        }
                    ],
                }
            ],
        }

        self.assertEqual(validate_api_contract_consistency(project_plan), [])

    def test_page_contract_endpoint_reference_does_not_require_data_source_dependency(self) -> None:
        """页面只声明 endpoint 依赖时，校验器应通过 ProjectPlan 契约解析数据源。"""

        project_plan = {
            "entities": [
                {
                    "id": "Order",
                    "name": "Order",
                    "fields": [],
                    "data_source": "database",
                }
            ],
            "api_contracts": [
                {
                    "id": "orders-api",
                    "entity_ids": ["Order"],
                    "data_source_id": "database",
                    "schemas": {"OrderList": {"type": "object"}},
                    "endpoints": [
                        {
                            "id": "orders.list",
                            "method": "GET",
                            "path": "/orders",
                            "response_schema_ref": "#/schemas/OrderList",
                        }
                    ],
                }
            ],
            "page_implementation_contracts": [
                {
                    "pageId": "orders",
                    "requiredEndpointIds": ["orders.list"],
                }
            ],
        }

        self.assertEqual(validate_api_contract_consistency(project_plan), [])

    def test_page_contract_unknown_endpoint_is_rejected(self) -> None:
        """endpoint 引用保留为页面唯一依赖时，未知 endpoint 仍必须被阻止。"""

        project_plan = {
            "entities": [],
            "api_contracts": [],
            "page_implementation_contracts": [
                {
                    "pageId": "orders",
                    "requiredEndpointIds": ["orders.list"],
                }
            ],
        }

        self.assertEqual(
            validate_api_contract_consistency(project_plan),
            ["Page orders references unknown endpoint orders.list."],
        )

    def test_contract_definition_validation_excludes_page_reference_errors(self) -> None:
        """页面引用错误不得被归类为 Contract-only 可修复错误。"""

        project_plan = {
            "entities": [],
            "api_contracts": [],
            "page_implementation_contracts": [
                {
                    "pageId": "name_entry",
                    "requiredEndpointIds": ["person_name_api.create"],
                }
            ],
        }

        self.assertEqual(validate_api_contract_definitions(project_plan), [])
        self.assertEqual(
            validate_api_contract_consistency(project_plan),
            [
                "Page name_entry references unknown endpoint "
                "person_name_api.create."
            ],
        )

    def test_data_source_fields_are_not_part_of_contract_validation(self) -> None:
        """全局契约校验忽略 data_source_id、源级 Schema 和悬空 schema_refs。"""

        project_plan = {
            "entities": [{"id": "Order", "name": "Order", "fields": []}],
            "data_sources": [
                {
                    "id": "database",
                    "schema": {"legacy": "field"},
                    "schema_refs": ["missing-api#/schemas/Missing"],
                }
            ],
            "api_contracts": [
                {
                    "id": "orders-api",
                    "entity_ids": ["Order"],
                    "data_source_id": "unknown-source",
                    "schemas": {"OrderList": {"type": "object"}},
                    "endpoints": [
                        {
                            "id": "orders.list",
                            "method": "GET",
                            "path": "/orders",
                            "response_schema_ref": "#/schemas/OrderList",
                        }
                    ],
                }
            ],
        }

        self.assertEqual(validate_api_contract_consistency(project_plan), [])

    def test_unknown_contract_entity_is_still_rejected(self) -> None:
        """移除数据源校验后仍严格检查 Contract 绑定实体是否存在。"""

        project_plan = {
            "entities": [{"id": "Customer", "name": "Customer", "fields": []}],
            "api_contracts": [
                {
                    "id": "orders-api",
                    "entity_ids": ["Order"],
                    "schemas": {"OrderList": {"type": "object"}},
                    "endpoints": [
                        {
                            "id": "orders.list",
                            "method": "GET",
                            "path": "/orders",
                            "response_schema_ref": "#/schemas/OrderList",
                        }
                    ],
                }
            ],
        }

        self.assertIn(
            "API contract orders-api references unknown entity Order.",
            validate_api_contract_consistency(project_plan),
        )


if __name__ == "__main__":
    unittest.main()

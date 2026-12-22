"""验证受控 Build 的模型视图、实际发送边界和保守回退。"""

from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.agents.frontend.generator import _invoke_live_frontend_agent
from app.agents.frontend.model_context import INITIAL_TASKS_ID, project_frontend_model_context, project_frontend_model_packet
from app.agents.frontend.task_packet import API, PAGE, SHARED
from app.services.build_task_retry_queue import BuildTaskRetryAdvice, bind_build_task_retry_advice

ENTRY = "/frontend/src/pages/Orders/index.tsx"
STYLE = "/frontend/src/pages/Orders/style.less"
READ = "/frontend/src/pages/Orders/types.ts"
REUSE = "/frontend/src/pages/Orders/columns.ts"
MODULE = "orders-table"


def _packet(kind=PAGE):
    """构造包含直接和间接接口、冻结文件职责及闭包 Schema 的已验证视图。"""
    return {
        "id": "orders", "kind": kind, "stage": kind.split(".")[-1], "owner": "frontend",
        "unit_id": "page:orders", "future": None,
        "target_files": [ENTRY, STYLE], "allowed_paths": [ENTRY, STYLE],
        "change_scope": [{"path": ENTRY, "operation": "modify"}, {"path": STYLE, "operation": "add"}],
        "execution_steps": ["step_1", "step_2", "step_3", "step_4"],
        "step_contracts": {f"step_{step}": str(step) for step in range(1, 5)},
        "acceptance_rules": ["frontend.page_endpoint_usage"],
        "_verified_shared_api_owners": [{"api_contract_id": "order-api", "endpoint_id": "indirect", "module_ids": [MODULE]}],
        "implementation_contract": {
            "page_entry": ENTRY, "design_read_paths": [REUSE], "frontend_standards": ["FE-JSX"],
            "page_template": {"id": "table", "source": "const sample = [{ id: 1 }];"},
            "pages": [{"pageId": "orders", "path": "/orders", "description": "订单列表"}],
            "page_implementation_contracts": [{"pageId": "orders", "requiredEndpointIds": ["direct", "indirect"]}],
            "frontend_design": {
                "entry": ENTRY.lstrip("/"),
                "files": [{"path": ENTRY.lstrip("/"), "operation": "modify", "responsibility": "页面组装"},
                          {"path": STYLE.lstrip("/"), "operation": "add", "responsibility": "局部样式"},
                          {"path": REUSE.lstrip("/"), "operation": "reuse", "responsibility": "列定义"}],
                "technical_decisions": ["复用订单列表"], "future": [],
                "api_dependencies": [{"identity": "api:order-api:direct", "path": "frontend/src/apis/orderApi.ts"}],
                "shared_dependencies": [{"module_id": MODULE, "paths": ["frontend/src/components/OrdersTable.tsx"],
                                         "exports": [{"path": "frontend/src/components/OrdersTable.tsx", "symbol": "OrdersTable"}]}],
            },
            "api_dependencies": [{"path": "/frontend/src/apis/orderApi.ts",
                                  "endpoints": [{"api_contract_id": "order-api", "endpoint_id": "direct"}]}],
            "api_contracts": [{"id": "order-api", "response_schema_ref": "Metadata", "endpoints": [
                {"id": "direct", "response_schema_ref": "Order"},
                {"id": "indirect", "response_schema_ref": "Hidden"},
            ], "schemas": {
                "Order": {"properties": {"item": {"$ref": "Child"}}},
                "Child": {"items": {"$ref": "Order"}}, "Hidden": {"type": "string"},
                "Metadata": {"allOf": [{"$ref": "MetadataChild"}]}, "MetadataChild": {"type": "object"},
            }}],
            "entities": [{"id": "order", "future": {"formula": None}, "fields": [{"name": "total", "type": "decimal"}]}],
            "data_sources": [{"entities": [{"id": "order", "mapping": {"total": "value"}}], "future": []}],
        },
    }


class FrontendModelContextTests(unittest.TestCase):
    """覆盖角色、权限、引用闭包及模型发送后的平台完整性。"""

    def test_add_modify_files_and_retained_facts(self):
        """保留 add、modify、reuse、模板及字段语义，且不修改原始 packet。"""
        packet = _packet()
        original = deepcopy(packet)
        model = project_frontend_model_packet(packet)
        self.assertEqual(packet, original)
        self.assertEqual(model, project_frontend_model_packet(packet))
        self.assertEqual(model["files"], [
            {"path": ENTRY, "operation": "modify", "responsibility": "页面组装"},
            {"path": STYLE, "operation": "add", "responsibility": "局部样式"},
        ])
        self.assertEqual(model["design_files"], [{"path": REUSE, "design_operation": "reuse", "responsibility": "列定义"}])
        for field in ("target_files", "allowed_paths", "change_scope", "execution_steps", "unit_id", "owner", "stage"):
            self.assertNotIn(field, model)
        for field in ("id", "kind", "step_contracts", "acceptance_rules", "future"):
            self.assertEqual(model[field], packet[field])
        view = model["implementation_contract"]
        self.assertNotIn("files", view["frontend_design"])
        self.assertNotIn("entry", view["frontend_design"])
        for field in ("page_entry", "design_read_paths", "page_template", "frontend_standards", "entities", "data_sources"):
            self.assertEqual(view[field], packet["implementation_contract"][field])
        for field in ("technical_decisions", "shared_dependencies", "future"):
            self.assertEqual(view["frontend_design"][field], packet["implementation_contract"]["frontend_design"][field])

    def test_repair_preserves_current_operation_and_read_only_design(self):
        """Repair 实际写入以当前操作为准，保留原设计和未进修复范围的文件。"""
        packet = _packet()
        contract = packet["implementation_contract"]
        contract["frontend_design"]["entry"] = "/frontend/src/pages/Different/index.tsx"
        contract["frontend_design"]["files"].append({"path": READ, "operation": "modify", "responsibility": "类型"})
        packet["change_scope"][0]["operation"] = "add"
        packet["change_scope"][1]["operation"] = "read"
        contract["approved_revision"] = {"reason": "复核"}
        contract["repair_instructions"] = "保留协议" * 800
        model = project_frontend_model_packet(packet)
        self.assertEqual(model["files"], [{"path": ENTRY, "operation": "add", "design_operation": "modify",
                                         "responsibility": "页面组装"}])
        self.assertEqual({item["path"]: item.get("operation") for item in model["design_files"]},
                         {STYLE: "read", READ: None, REUSE: None})
        for key in ("approved_revision", "repair_instructions", "api_contracts"):
            self.assertEqual(model["implementation_contract"][key], contract[key])
        self.assertEqual(model["implementation_contract"]["frontend_design"]["entry"], contract["frontend_design"]["entry"])

    def test_missing_design_and_conflicting_fields_stay_explicit(self):
        """无设计时不发明职责，存在独立目标或步骤表达时继续保留。"""
        packet = _packet()
        del packet["implementation_contract"]["frontend_design"]
        packet["allowed_paths"].append(READ)
        packet["execution_steps"].reverse()
        packet["stage"] = "custom"
        model = project_frontend_model_packet(packet)
        self.assertEqual(model["files"], packet["change_scope"])
        for key in ("allowed_paths", "stage", "execution_steps"):
            self.assertEqual(model[key], packet[key])
        self.assertEqual(model["implementation_contract"]["api_contracts"], packet["implementation_contract"]["api_contracts"])

    def test_delegated_endpoint_and_schema_closure(self):
        """删除完整委托的接口，仍能解释正式覆盖并保留递归与元数据引用。"""
        view = project_frontend_model_packet(_packet())["implementation_contract"]
        api = view["api_contracts"][0]
        self.assertEqual([item["id"] for item in api["endpoints"]], ["direct"])
        self.assertEqual(list(api["schemas"]), ["Order", "Child", "Metadata", "MetadataChild"])
        self.assertEqual(view["delegated_api_dependencies"], [
            {"api_contract_id": "order-api", "endpoint_id": "indirect", "module_ids": [MODULE]},
        ])
        self.assertEqual(view["page_implementation_contracts"][0]["requiredEndpointIds"], ["direct", "indirect"])

    def test_same_name_other_contract_does_not_match_delegation(self):
        """同名接口分属两份契约时，只按已验证组合身份判断。"""
        packet = _packet()
        view = packet["implementation_contract"]
        view["api_contracts"].append({"id": "other-api", "endpoints": [{"id": "indirect"}], "schemas": {}})
        self.assertEqual(project_frontend_model_packet(packet)["implementation_contract"]["api_contracts"], view["api_contracts"])
        view["api_contracts"][0]["endpoints"].pop()
        self.assertEqual(project_frontend_model_packet(packet)["implementation_contract"]["api_contracts"], view["api_contracts"])

    def test_concrete_page_uses_and_unknown_references_retain_contract(self):
        """绑定、错误、鉴权、未知形状及缺失证据均保留完整 API。"""
        for field, value in (
            ("actionBindings", [{"bindingType": "sequence", "steps": [{"type": "endpoint", "endpointId": "indirect"}]}]),
            ("responseBindings", [{"endpointId": "indirect", "field": "message"}]),
            ("navigationBindings", [{"targetPageId": "detail", "params": {"id": "response.id"}}]),
            ("permissionBindings", [{"targetType": "action", "resourceKey": "edit"}]),
            ("technicalReferences", {"endpointDependencies": [{"endpoint_id": "indirect", "trigger": "进入页面"}]}),
            ("actionBindings", [{"bindingType": "future", "nested": {}}]),
            ("productAcceptance", ["保留服务端返回的错误"]),
        ):
            with self.subTest(field=field, value=value):
                packet = _packet()
                view = packet["implementation_contract"]
                view["page_implementation_contracts"][0][field] = value
                model = project_frontend_model_packet(packet)["implementation_contract"]
                self.assertEqual(model["api_contracts"], view["api_contracts"])
        for condition in ("error_codes", "unresolved_schema", "missing_owner", "mismatched_direct", "authorization"):
            with self.subTest(condition=condition):
                packet = _packet()
                view = packet["implementation_contract"]
                api = view["api_contracts"][0]
                if condition == "error_codes":
                    api["endpoints"][1]["error_codes"] = ["UNAVAILABLE"]
                elif condition == "unresolved_schema":
                    api["schemas"]["MetadataChild"]["$ref"] = "Missing"
                elif condition == "missing_owner":
                    del packet["_verified_shared_api_owners"]
                elif condition == "mismatched_direct":
                    view["api_dependencies"] = []
                else:
                    view["authorization_manifest"] = {"bindings": {"endpoints": [{"endpointId": "indirect"}]}}
                    view["authorization_actions"] = [{"resourceConstant": "RESOURCES.ORDERS"}]
                    view["template_read_dependencies"] = ["/frontend/src/constants/resources.ts"]
                model = project_frontend_model_packet(packet)["implementation_contract"]
                self.assertEqual(model["api_contracts"], view["api_contracts"])
                if condition == "authorization":
                    for key in ("authorization_manifest", "authorization_actions", "template_read_dependencies"):
                        self.assertEqual(model[key], view[key])

    def test_page_reference_copies_preserve_conflicts_and_navigation_targets(self):
        """技术引用按已知映射去重，冲突、未知字段及导航参数继续提供。"""
        packet = _packet()
        view = packet["implementation_contract"]
        target = {"pageId": "detail", "path": "/detail/:id", "routeParams": [{"name": "id"}]}
        view["pages"].append(target)
        view["app"] = {"route_root_path": "/orders-app"}
        view["pages"][0]["references"] = {"endpoint_dependencies": [], "permissions": [{"resourceKey": "edit"}],
                                         "navigation_targets": [{"targetPageId": "detail"}], "extra": []}
        view["page_implementation_contracts"][0]["technicalReferences"] = {
            "permissions": [{"resourceKey": "read"}], "endpointDependencies": [],
            "navigationTargets": [{"targetPageId": "detail"}],
        }
        projected = project_frontend_model_packet(packet)["implementation_contract"]
        self.assertEqual(projected["pages"][0]["references"], {"permissions": [{"resourceKey": "edit"}], "extra": []})
        self.assertEqual(projected["pages"][1], target)
        self.assertEqual(projected["app"], view["app"])
        self.assertEqual(projected["page_implementation_contracts"], view["page_implementation_contracts"])

    def test_generator_sends_only_model_view_and_keeps_scope_on_original(self):
        """从实际派发边界捕获 API、公共模块和页面的用户消息。"""
        for kind in (PAGE, API, SHARED):
            with self.subTest(kind=kind):
                packet = _packet(kind)
                if kind != PAGE:
                    for field in ("execution_steps", "step_contracts"):
                        del packet[field]
                    for field in ("pages", "page_entry", "page_template", "page_implementation_contracts"):
                        del packet["implementation_contract"][field]
                    packet["implementation_contract"].update(pages=[], page_implementation_contracts=[])
                original = deepcopy(packet)
                scope = SimpleNamespace(packets=[packet])
                with patch("app.agents.create_agent_bundle") as bundle, patch(
                    "app.agents.frontend.generator.invoke_agent_with_tool_activity", return_value="done",
                ) as invoke, patch("app.agents.frontend.generator.record_prompt") as record:
                    result = _invoke_live_frontend_agent(project_plan={}, build_task_plan={}, tasks=[], workspace=None,
                                                         selected_skill_names=None, scope=scope)
                self.assertEqual(result, "done")
                bundle.return_value.frontend_build_factory.assert_called_once_with(scope)
                invoke.assert_called_once()
                message = invoke.call_args.args[1]["messages"][0]
                self.assertEqual(message["id"], INITIAL_TASKS_ID)
                prompt, task_text = message["content"].rsplit("\n前端任务包\n", 1)
                self.assertEqual(json.loads(task_text), project_frontend_model_context([packet]))
                self.assertNotIn("change_scope", prompt)
                record.assert_called_once_with(message["content"], task_context=task_text)
                self.assertEqual(packet, original)
                if kind != PAGE:
                    self.assertNotIn("complete_frontend_task", prompt)
                    implementation = json.loads(task_text)[0]["implementation_contract"]
                    self.assertNotIn("pages", implementation)
                    self.assertNotIn("page_implementation_contracts", implementation)
                    self.assertEqual(implementation["api_contracts"], packet["implementation_contract"]["api_contracts"])

    def test_retry_advice_is_appended_only_for_matching_frontend_task(self):
        """仅追加本次建议数据，模型原任务包及派发授权保持不变。"""
        packet = _packet()
        scope = SimpleNamespace(packets=[packet])
        args = dict(project_plan={}, build_task_plan={}, tasks=[{"id": "orders"}], workspace=None,
                    selected_skill_names=None, scope=scope)
        advice = BuildTaskRetryAdvice("orders", "核对空值和错误态", "上次输出截断")
        with patch("app.agents.create_agent_bundle"), patch(
            "app.agents.frontend.generator.invoke_agent_with_tool_activity", return_value="done",
        ) as invoke:
            _invoke_live_frontend_agent(**args)
            with bind_build_task_retry_advice(advice):
                _invoke_live_frontend_agent(**args)
                _invoke_live_frontend_agent(**{**args, "tasks": [{"id": "another"}]})
        baseline, guided, another = [call.args[1]["messages"][0]["content"] for call in invoke.call_args_list]
        self.assertEqual(another, baseline)
        self.assertTrue(guided.startswith(baseline))
        self.assertIn("不相关", guided.replace("无关", "不相关"))
        self.assertEqual(json.loads(guided.splitlines()[-1]), {
            "task_id": "orders", "previous_failure": advice.previous_failure, "user_advice": advice.text,
        })
        self.assertEqual(packet, _packet())

"""验证联合后端规划、纯前端字段上下文及修订后的实体/API 关联。"""

from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

from app.agents.frontend.project_plan_context import project_frontend_task_project_plan
from app.agents.main.technical_plan_catalog_parts_prompts import registry_prompt
from app.agents.main.technical_plan_catalog_parts_validation import validate_backend_registry
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_revision import generate_technical_plan_revision
from app.graph.nodes.planning import _project_plan_validation_errors
from app.services.page_implementation_contract import materialize_technical_plan_runtime
from app.services.project_plan import create_technical_plan
from app.services.technical_plan_changeset import revision_document
from app.services.technical_plan_content_changes import technical_plan_content_errors
from tests.technical_plan_catalog_fixture import catalog_responses
from tests.technical_plan_markdown_fixture import model_text
from tests.test_technical_plan_modular_generation import modular_fixture


class TechnicalPlanBackendScopeTests(TestCase):
    """保留真实编排及完整候选校验，仅替换外部模型输出。"""

    def setUp(self):
        """准备有真实 API 的目录，以及只有固定数据和本地筛选的咖啡页面。"""

        self.requirement, self.catalog, self.contracts, self.pages = modular_fixture()
        self.coffee = {
            "pageId": "coffee", "name": "咖啡图鉴", "path": "/page/coffees",
            "goal": "浏览并按名称筛选咖啡。",
            "description": "前端固定展示三种咖啡的名称、简介和参考价格，不使用服务端存储。",
            "information_items": [{"itemId": "cards", "label": "咖啡卡片",
                "description": "名称、简介和参考价格，数据直接保存在前端。"}],
            "actions": [{"actionId": "filter", "name": "按名称筛选", "description": "本地筛选固定数据。",
                "requiresConfirmation": False,
                "behavior": {"type": "business", "expectedResult": "只展示匹配名称的咖啡卡片。"}}],
            "acceptance_criteria": ["所有展示和筛选均在前端完成，不发起业务 API 请求。"],
            "navigation_targets": [],
        }
        self.local_page = {"pageId": "coffee", "references": {
            "endpoint_dependencies": [], "action_implementations": [],
        }}

    def test_database_configuration_does_not_create_backend_for_fixed_frontend_data(self):
        """数据库模式也能产出双空目录，前端任务继续获得字段与本地交互要求。"""

        self.requirement["application_config"]["datasource"] = {"type": "database"}
        self.requirement["confirmed_product_plan"]["pages"] = [self.coffee]
        outputs = iter([{"entities": [], "contracts": []}])
        prompts = []

        def invoke(prompt):
            """沿真实生成路径返回同一次联合决定及本地页面引用。"""

            prompts.append(prompt)
            return model_text(next(outputs))

        sections = generate_technical_plan_sections(self.requirement, invoke=invoke)
        plan = create_technical_plan(self.requirement, agent_plan=sections, datasource_type="database")
        self.assertEqual((plan["entities"], plan["api_contracts"]), ([], []))
        with patch("app.graph.nodes.planning.read_application_config", return_value=self.requirement["application_config"]):
            self.assertEqual(_project_plan_validation_errors(plan, {
                "workflow_scope": "application_planning", "requirement_spec": self.requirement,
                "product_plan": self.requirement["confirmed_product_plan"],
            }), [])
        self.assertEqual(len(prompts), 1)
        self.assertEqual(sections["pages"], [self.local_page])
        self.assertIn("catalog_registry", prompts[0].splitlines()[0])
        context = json.loads(prompts[0].splitlines()[-1])
        self.assertEqual(context["pages"][0]["information_items"], self.coffee["information_items"])
        self.assertEqual(context["pages"][0]["acceptance_criteria"], self.coffee["acceptance_criteria"])
        runtime = materialize_technical_plan_runtime(plan, {}, self.requirement["confirmed_product_plan"], {})
        view = project_frontend_task_project_plan(runtime, [{
            "id": "coffee-page", "owner": "frontend", "unit_id": "page:coffee",
            "source_refs": {"entity_ids": []}, "deliverables": [{"kind": "frontend.page", "target_id": "coffee"}],
        }])
        self.assertEqual(view["entities"], [])
        self.assertIn("名称、简介和参考价格", view["pages"][0]["description"])
        self.assertEqual(view["page_implementation_contracts"][0]["actionBindings"][0]["bindingType"], "local")

    def test_joint_prompt_explains_persistence_instead_of_inferring_tables_from_names(self):
        """生成前提供后端范围规则及完整业务用途，不注入应用敏感配置。"""

        prompt = registry_prompt(self.requirement)
        for rule in ("同时决定业务 API", "没有后端需求时「实体」和「接口分组」两节均写无",
                "不得仅凭业务名词推导实体", "不为前端类型生成实体", "不能先生成实体再为它补造 CRUD"):
            self.assertIn(rule, prompt)
        self.assertNotIn("SECRET-DO-NOT-PROMPT", prompt)

    def test_page_acceptance_reaches_registry_and_merged_page_mapping_only(self):
        """映射表接收原页面绑定阶段的验收要求，实体字段和接口目录仍不注入验收原文。"""

        from tests.test_technical_plan_catalog_parts import CatalogModel

        for page in self.requirement["confirmed_product_plan"]["pages"]:
            page.update(description="页面数据用途说明。", acceptance_criteria=["页面验收要求。"])
        model = CatalogModel(self.catalog, self.contracts, self.pages)
        generate_technical_plan_sections(self.requirement, invoke=model)
        checked = set()
        for prompt in model.calls:
            stage = prompt.splitlines()[0].split("（", 1)[0]
            if "catalog_" not in stage:
                continue
            context = json.loads(prompt.splitlines()[-1])
            pages = [context["page"]] if "page" in context else context["pages"]
            for page in pages:
                if "catalog_registry" in stage:
                    self.assertEqual(page["description"], "页面数据用途说明。")
                    self.assertEqual(page["acceptance_criteria"], ["页面验收要求。"])
                elif "catalog_bindings" in stage:
                    self.assertNotIn("description", page)
                    self.assertEqual(page["acceptance_criteria"], ["页面验收要求。"])
                else:
                    self.assertNotIn("description", page)
                    self.assertNotIn("acceptance_criteria", page)
                self.assertIn("information_items", page)
            checked.add(stage.removeprefix("生成阶段："))
        self.assertEqual(checked, {"catalog_registry", "catalog_entity", "catalog_endpoints", "catalog_bindings"})

    def test_joint_registry_does_not_add_stricter_owned_entity_checks(self):
        """收回额外的从属引用强校验，保留既有关系处理方式和联合后端范围检查。"""

        for owned in (["missing"], ["Order"], ["Customer", "Customer"]):
            with self.subTest(owned=owned):
                registry = catalog_responses(self.catalog)[0]
                registry["entities"][0]["owned_entity_ids"] = owned
                validated = validate_backend_registry(registry, self.requirement["confirmed_product_plan"])
                self.assertEqual(validated["entities"][0]["owned_entity_ids"], owned)

    def test_orphan_response_without_api_rows_is_preserved(self):
        """目录没有任何接口行，不能猜测缺失的分组，更不能重写整段。"""
        original = model_text({**catalog_responses(self.catalog)[0], "contracts": []})
        calls, progress = [], {}

        def controlled(prompt):
            """返回实体与 API 脱节的目录。"""
            calls.append(prompt)
            return original

        with self.assertRaisesRegex(PlanningFragmentFailed, "没有业务 API 使用的建表实体"):
            generate_technical_plan_sections(self.requirement, invoke=controlled, fragments=progress)
        self.assertEqual(len(calls), 1)
        self.assertEqual(progress["pending"]["original"], original)

    def test_joint_decision_rejects_unreferenced_entity_even_when_other_apis_exist(self):
        """混合应用不能因其他能力有 API 而保留纯前端页面的建表实体。"""

        registry = catalog_responses(self.catalog)[0]
        registry["entities"].append({"id": "coffee", "name": "咖啡", "description": "前端固定展示资料。", "owned_entity_ids": []})
        with self.assertRaisesRegex(ValueError, "coffee"):
            validate_backend_registry(registry, self.requirement["confirmed_product_plan"])

    def test_joint_decision_preserves_child_field_context_and_formal_entity_order(self):
        """合并决策后仍先生成从属实体字段，再把字段提供给主体，正式顺序保持原目录。"""

        from tests.test_technical_plan_catalog_parts import CatalogModel

        registry = catalog_responses(self.catalog)[0]
        registry["entities"][0]["owned_entity_ids"] = ["Customer"]
        model = CatalogModel(self.catalog, self.contracts, self.pages)

        def invoke(prompt):
            """仅替换联合目录的从属关系，其余保持真实分段上下文和受控模型。"""

            if "catalog_registry" in prompt.splitlines()[0]:
                return model_text(registry)
            return model(prompt)

        result = generate_technical_plan_sections(self.requirement, invoke=invoke)
        fields = [json.loads(prompt.splitlines()[-1]) for prompt in model.calls
            if "catalog_entity" in prompt.splitlines()[0]]
        self.assertEqual([item["entity"]["id"] for item in fields], ["Customer", "Order"])
        self.assertEqual(fields[1]["owned_entities"], [self.catalog["entities"][1]])
        self.assertEqual(result["entities"], self.catalog["entities"])

    def test_invalid_joint_decision_exhausts_original_budget_without_publishing_catalog(self):
        """三次不一致后停止，既不生成字段，也不静默删除实体或补造 API。"""

        progress, calls = {}, []
        invalid = {**catalog_responses(self.catalog)[0], "contracts": []}

        def invoke(prompt):
            """始终返回同一个无接口实体候选。"""

            calls.append(prompt)
            return model_text(invalid)

        with self.assertRaisesRegex(PlanningFragmentFailed, "已尝试 1 次.*没有业务 API 使用的建表实体"):
            generate_technical_plan_sections(self.requirement, invoke=invoke, fragments=progress)
        self.assertEqual(len(calls), 1)
        self.assertEqual(progress["completed"], {})

    def test_mixed_application_keeps_backend_entities_and_local_frontend_page(self):
        """真实后端实体与 API 保留，本地咖啡页面不新增实体或接口。"""

        from tests.test_technical_plan_catalog_parts import CatalogModel

        self.requirement["confirmed_product_plan"]["pages"].append(self.coffee)
        self.pages.append(self.local_page)
        model = CatalogModel(self.catalog, self.contracts, self.pages)
        result = generate_technical_plan_sections(self.requirement, invoke=model)
        self.assertEqual(result["entities"], self.catalog["entities"])
        self.assertEqual(result["api_contracts"], self.contracts)
        self.assertEqual(result["pages"][-1], self.local_page)

    def test_revision_removes_unused_entities_in_same_changeset_and_still_awaits_confirmation(self):
        """删去全部后端能力时同批删除实体；漏删先报错，修正后仍为待确认版本。"""

        baseline = create_technical_plan(self.requirement, agent_plan={
            "entities": self.catalog["entities"], "api_contracts": self.contracts, "pages": self.pages,
        })
        from app.workspace.technical_plan_source import render_source
        from app.workspace.technical_plan_tables import section_ranges
        source = render_source(baseline)
        document = {"markdown": source}
        request = "改为前端固定数据和本地筛选，不再需要后端。"
        operations, entity_edits = [], []
        for title, (start, end) in section_ranges(source).items():
            if title == "架构":
                continue
            original = source[start:end].strip()
            if title in {"实体", "接口分组"} or title.startswith("页面依赖 "):
                operation = {"op": "replace", "path": "/" + title,
                             "expectedBefore": original.split("\n", 1)[1].strip(), "value": "无"}
            else:
                operation = {"op": "remove", "path": "/" + title, "expectedBefore": original}
            (entity_edits if title.startswith("实体") else operations).append(operation)
        from app.domain.application_planning_recovery import application_planning_sha256
        from app.domain.technical_plan_changeset import RevisionOperationBatch
        from tests.test_technical_plan_fragment_editor import ScriptedEditorModel, tool_response
        failed = RevisionOperationBatch(schemaVersion=1, baseSha256=application_planning_sha256(document),
                                        operations=operations).bind_request(request)
        model = ScriptedEditorModel(responses=[
            tool_response("repair_operation", operation_index=0, error_index=0, operations=[operations[0], *entity_edits]),
            tool_response("finish_revision", checks=[{"requirement": request, "evidence_paths": ["/实体", "/接口分组"]}]),
        ])
        original = deepcopy(baseline)
        state = {"workflow_scope": "application_planning", "requirement_spec": self.requirement,
            "product_plan": self.requirement["confirmed_product_plan"]}
        with patch("app.agents.main.technical_plan_revision.create_chat_model", return_value=model), patch(
                "app.graph.nodes.planning.read_application_config", return_value=self.requirement["application_config"]), patch(
                "app.agents.main.technical_plan_revision.plan_technical_plan_changeset", return_value=failed) as chat:
            candidate, errors = generate_technical_plan_revision(state, self.requirement, baseline, request,
                                                                  source=source, output={})
        self.assertEqual(errors, [])
        self.assertEqual(chat.call_count, 3)
        self.assertIn("没有业务 API 使用的建表实体", model.seen_messages[0][0].content)
        live = revision_document(candidate)
        self.assertEqual((live["entities"], live["api_contracts"]), ([], []))
        self.assertEqual(candidate["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(baseline, original)

    def test_shared_entity_survives_removal_of_only_one_api_capability(self):
        """仍有 API 使用共享实体时允许保留，移除最后一个接口后必须一并处理实体。"""

        plan = create_technical_plan(self.requirement, agent_plan={
            "entities": self.catalog["entities"][:1], "api_contracts": [self.contracts[0]], "pages": [],
        })
        shared = deepcopy(plan["api_contracts"][0])
        shared.update(id="shared", base_path="/api/shared")
        shared["endpoints"][0].update(id="shared.read", path="/api/shared")
        plan["api_contracts"].append(shared)
        plan["api_contracts"].pop(0)
        plan["pages"] = []
        self.assertEqual(technical_plan_content_errors(plan), [])
        plan["api_contracts"][0]["endpoints"] = []
        self.assertTrue(any("没有业务 API 使用的建表实体" in error for error in technical_plan_content_errors(plan)))

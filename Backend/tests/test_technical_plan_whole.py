"""首版整份 Markdown 生成、截断恢复与原确认边界。"""

import json
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from app.agents.main.technical_plan_fragment_output import PlanningOutputTruncated
from app.agents.main.technical_plan_fragment_retry import PlanningFragmentFailed
from app.agents.main.technical_plan_generation import generate_technical_plan_sections
from app.agents.main.technical_plan_whole import WholePlanDraft
from app.graph.nodes.planning import _generate_valid_technical_plan, _technical_planning_requirement_spec
from app.services.page_implementation_contract import _artifact_hash
from app.domain.application_planning_recovery import application_planning_sha256
from app.graph.nodes.application_technical_planning import (
    technical_planning_generate, technical_planning_commit, technical_planning_confirm,
)
from app.workspace.prd_documents import prepare_prd, persist_prd
from app.workspace.technical_plan_documents import prepare_technical, read_technical
from app.workspace.technical_plan_projection import business
from app.workspace.technical_plan_source import parse_source
from tests.test_merged_prd import setup_workspace
from tests.test_technical_plan_catalog_parts import CatalogModel
from tests.test_technical_plan_modular_generation import modular_fixture
from tests.technical_plan_repair_model import repair_model, replace


TODO_PRD = """# 产品概述
保存个人待办，刷新后保留记录。
# 业务参与者
- `user` 用户：管理待办
# 功能需求
## 模块 `todo` 待办
### 功能 `manage` 管理待办
按创建时间倒序显示待办，新增并标记完成。
验收项
- `title_length` 标题必填且最多 40 个字符。
- `saved` 刷新后仍能看到已完成的待办。
# 页面规划
## 页面 `todos` 待办列表
展示服务器保存的所有待办，按创建时间倒序。
### 功能 `manage` 管理待办
- 信息 `rows` 待办列表，显示标题、创建时间和完成状态
- 业务操作 `add` 输入标题并保存新待办，成功后刷新列表
- 业务操作 `finish` 标记指定待办完成并保存，成功后刷新列表
# 权限要求
无
# 业务流程
新增待办，完成后刷新页面。
# 跨页验收
无"""

DOCUMENT = """## 实体
| 标识 | 名称 | 说明 |
| --- | --- | --- |
| Todo | 待办 | 保存个人待办。 |

## 实体字段 Todo
| 字段 | 名称 | 类型 | 必填 | 枚举值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| id | 记录ID（唯一标识） | number | 是 | | 整数记录编号。 |
| title | 标题 | text | 是 | | 待办标题。 |
| completed | 完成状态 | boolean | 是 | | 是否已经完成。 |
| created_at | 创建时间 | datetime | 是 | | 记录创建时间。 |

## 接口分组
| 标识 | 名称 | 路径前缀 | 关联实体 | 需要登录 |
| --- | --- | --- | --- | --- |
| todo | 待办 | /api/todos | Todo | 否 |

## 接口 todo
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| todo.list | 查询待办 | GET | /api/todos | | TodoList | 否 | | 按创建时间倒序读取待办。 |
| todo.add | 新增待办 | POST | /api/todos | TodoInput | OperationResult | 否 | | 保存新待办。 |
| todo.finish | 标记完成 | PUT | /api/todos/{id}/finish | | OperationResult | 否 | | 标记指定待办完成。 |

## 请求参数 todo
| 接口 | 位置 | 参数 | 类型 | 必填 |
| --- | --- | --- | --- | --- |
| todo.finish | path | id | integer | 是 |

## 数据类型 todo
| 所属对象 | 字段 | 类型 | 必填 | 最大长度 |
| --- | --- | --- | --- | --- |
| TodoList | list | TodoItem[] | 否 | |
| TodoItem | id | integer | 否 | |
| TodoItem | title | string | 否 | |
| TodoItem | completed | boolean | 否 | |
| TodoItem | createdAt | string | 否 | |
| TodoInput | title | string | 是 | 40 |
| OperationResult | success | boolean | 否 | |

## 页面依赖 todos
| 接口 | 首屏加载 | 用途 | 调用时机 |
| --- | --- | --- | --- |
| todo.list | 是 | 查询待办 | 进入页面时；新增或完成后刷新 |
| todo.add | 否 | 保存待办 | 新增时 |
| todo.finish | 否 | 标记完成 | 点击完成时 |

## 页面操作 todos
| 操作 | 步骤 | 接口 |
| --- | --- | --- |
| add | | todo.add |
| finish | | todo.finish |"""


FEASIBLE = '{"status":"feasible"}'


class WholeTechnicalPlanTests(TestCase):
    """用正式需求编译器和技术规划校验器验证整份输出。"""

    def setUp(self):
        """准备包含非 ASCII 路径的隔离应用。"""
        tmp = TemporaryDirectory(prefix="规划 测试 ")
        self.addCleanup(tmp.cleanup)
        self.root = setup_workspace(tmp.name)
        self.bundle = bundle = prepare_prd(self.root, TODO_PRD, confirmed=True)
        ui = {"schema_version": "ui-manifest.v3", "pages": [], "confirmation_status": "confirmed",
              "product_plan_sha256": _artifact_hash(bundle.plan)}
        self.state = dict(workspace=tmp.name, workflow_scope="application_planning", ui_designs=ui,
                          **bundle.fields(self.root))
        self.requirement = _technical_planning_requirement_spec(self.state, bundle.spec)
        self.product = bundle.plan

    def test_single_api_group_without_entities(self):
        """单接口正文仅保留业务列，索引从调用方接收已确认的访问要求。"""
        from app.workspace.technical_plan_source import Tables, _contracts

        body = """# 技术规划

## 接口分组
| 标识 | 名称 | 路径前缀 |
| --- | --- | --- |
| todo | 待办 | /api/todos |

## 接口 todo
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| todo.remove | 删除待办 | DELETE | /api/todos | | | | 删除待办。 |
"""
        doc = Tables(body)
        group, = _contracts(doc, standalone=True, requires_login=True)
        doc.finish()
        self.assertEqual(group["entity_ids"], [])
        self.assertEqual(group["endpoints"][0]["name"], "删除待办")
        self.assertTrue(group["endpoints"][0]["authentication"]["required"])
        self.assertFalse(group["authentication"]["required"])

    def test_single_api_array_response(self):
        """分类选项保留数组根，元素仍引用原对象，不能替换为单个对象。"""
        from app.workspace.technical_plan_source import Tables, _contracts
        from app.services.planning_contracts import parse_contract_markdown, validate_group

        body = """# 技术规划

## 接口分组
| 标识 | 名称 | 路径前缀 |
| --- | --- | --- |
| product | 商品管理 | /api/product |

## 接口 product
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| product.listProductCategories | 查询商品分类选项 | GET | /api/product/categories | | ProductCategoryOption[] | 500 | 返回全部商品分类选项。 |

## 数据类型 product
| 所属对象 | 字段 | 类型 | 必填 | 可空 | 说明 |
| --- | --- | --- | --- | --- | --- |
| ProductCategoryOption | code | string | 否 | 否 | 分类编码 |
| ProductCategoryOption | name | string | 否 | 否 | 分类名称 |
"""
        group, = _contracts(Tables(body), standalone=True)
        result = validate_group(group, "查询商品分类选项", False)
        ref = result["endpoints"][0]["response_schema_ref"]
        self.assertEqual(ref, "ProductCategoryOption[]")
        self.assertEqual(set(result["schemas"]), {"ProductCategoryOption"})
        # 两张表必须同时使用完整的 /api 路径段，禁止近似或重复的前缀。
        markdown = body[body.index("## 接口分组"):]
        for prefix in ("", "/apix", "/api/api"):
            with self.subTest(prefix=prefix), self.assertRaisesRegex(ValueError, "必须以 /api 开头"):
                parse_contract_markdown(markdown.replace("/api/product", prefix + "/product"), "查询商品分类选项", False)

    def test_inventory_revision_keeps_bindings_in_markdown(self):
        """清单修订请求中的首屏布尔值和动作数组通过协议校验，提示词保留业务标识。"""
        from app.agents.main.planning_sources import _inventory_context
        from app.protocols.technical_planning_configuration import TechnicalPlanningConfigurationAction

        request = TechnicalPlanningConfigurationAction.model_validate({
            "action": "inventory", "workspaceRoot": "workspace", "gateId": "gate", "applicationId": "app",
            "items": [{"pageId": "products", "name": "查询列表", "purpose": "按名称查询",
                       "initialLoad": True, "bindings": [{"actionId": "search", "stepId": None}]}],
        })
        context = _inventory_context({}, request.items, "增加分类筛选", True)
        self.assertIn("search / null", context)
        self.assertIn("增加分类筛选", context)
        self.assertNotIn('"bindings":', context)

    def test_suggest_rules_with_mixed_resources(self):
        """多源编排只读取选择的元数据，规则建议不写入已确认清单。"""
        from types import SimpleNamespace
        from pathlib import Path
        from app.services.endpoint_design_composition_assist import CompositionAssistRequest, suggest_composition
        from app.services.technical_planning_inputs import Resource
        from app.workspace.planning_input_documents import _source_fields

        source = {"kind": "compose", "tables": [{"sourceId": "db", "table": "products"}],
                  "operations": [{"sourceId": "erp", "directoryId": "inventory", "operationId": "query"}]}
        original = {"endpoint": {"name": "详情", "summary": "查询商品和库存"}, "endpointFields": [
            {"path": "skuCode"}, {"path": "stockCount"}]}
        request = CompositionAssistRequest(workspaceRoot="workspace", apiContractId="erp", endpointId="detail",
                                           technicalPlanHash="a" * 64, baseRevision=None,
                                           composition={k: source[k] for k in ("tables", "operations")}, feedback="缺货时返回零")
        db = SimpleNamespace(id="db", type="database", mode="external", name="商品库",
                             managed_tables=[SimpleNamespace(table="products")])
        operation = {"sourceName": "库存中心", "operation": {"method": "GET", "path": "/stock"},
                     "fields": [{"section": "header", "name": "privateHeader"},
                                {"section": "query", "path": "sku_code", "type": "string"},
                                {"section": "response_body", "path": "data.items[].stock_count", "type": "integer"}]}
        with (
            patch("app.services.data_sources.public_catalog", return_value=SimpleNamespace(sources=[db])),
            patch("app.services.api_design.load_database_columns", return_value={"columns": [{"name": "sku_code"}]}),
            patch("app.services.api_design.load_external_operation", return_value=operation) as load,
            patch("app.agents.main.planner.Settings.from_env"),
            patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value="按商品编码查库存。") as invoke,
        ):
            with patch("app.services.endpoint_design_composition_assist.prepare_endpoint_design", return_value={
                "technicalPlanHash": "a" * 64, "artifactRevision": None, "payload": original,
            }), patch("app.services.endpoint_design_composition_assist.ApplicationConfigRepository.load", return_value={}):
                result = suggest_composition(request)
        load.assert_called_once_with(str(Path("workspace").resolve()), "erp", "inventory", "query")
        prompt = invoke.call_args.args[0]
        for fact in ("sku_code", "skuCode", "/stock", "data.items[].stock_count", "stockCount",
                     "列名", "查询参数", "响应体", "已确认接口契约", "缺货时返回零"):
            self.assertIn(fact, prompt)
        self.assertNotIn("privateHeader", prompt)
        self.assertEqual(result, {"rules": "按商品编码查库存。"})
        self.assertNotIn("sources", original)
        saved = {**source, **result}
        self.assertEqual(_source_fields(Resource.model_validate(saved).model_dump()), saved)

    def test_composition_options_keep_source_names(self):
        """下拉选项直接返回来源字段，组件属性不能替代接口字段。"""
        from app.services.planning_composition import composition_resources
        from app.services.planning_contracts import source_instructions

        keys = ["code", "name", "value", "label", "category_code"]
        rows = [{"kind": "table", "table": "category", "fields": [{"name": key} for key in keys]}]
        columns = composition_resources(rows)[0]["structure"]["columns"]
        self.assertEqual([f["suggestedName"] for f in columns], ["code", "name", "value", "label", "categoryCode"])
        self.assertIn("禁止改为 value、label", source_instructions({"kind": "compose"}))

    def test_composition_prompt_is_scoped(self):
        """生成只传目标契约的意见，不携带编排规则，追问不写入已确认内容。"""
        from types import SimpleNamespace
        from app.services.planning_contracts import preview

        inputs = {"items": [{"name": "库存", "pageId": "detail"}, {"name": "价格", "pageId": "detail"}],
                  "sources": [None, {"kind": "compose", "rules": "会员折扣规则"}]}
        request = SimpleNamespace(target="库存", feedback="考虑超时", previous=None,
                                  source={"kind": "compose", "rules": "库存为零时返回零"})
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", return_value="问题：超时时是否允许空库存？"
        ) as invoke:
            result = preview({"technical_planning_inputs": inputs, "workspace": "workspace"}, request,
                             {"auth": {"enable": False}})
        prompt = invoke.call_args.args[0]
        self.assertNotIn("库存为零时返回零", prompt)
        self.assertIn("仅根据需求生成契约", prompt)
        self.assertNotIn("# 业务编排规则", prompt)
        self.assertNotIn('"resources":', prompt)
        self.assertIn("考虑超时", prompt)
        self.assertNotIn("会员折扣规则", prompt)
        self.assertNotIn("所有字段须有实际列依据", prompt)
        self.assertEqual(result["question"], "超时时是否允许空库存？")
        self.assertNotIn("contract", result)
        self.assertIsNone(inputs["sources"][0])

    def test_composition_contract_scope(self):
        """跨页共用接口只保留一份资源，规则正文不影响契约指纹或资源附录。"""
        from app.services.planning_contracts import scope
        from app.services.technical_planning_inputs import Resource, evidence
        from app.workspace.technical_plan_documents import append_resource_review

        items = [{"pageId": page, "name": name} for page, name in
                 (("list", "库存"), ("detail", "库存"), ("detail", "价格"))]
        stock = Resource(kind="compose", rules="库存为 0 时返回 0\n超时 | 返回空值").model_dump()
        price = Resource(kind="compose", rules="折扣后保留两位小数").model_dump()
        data = {"items": items, "sources": [stock, stock, price]}
        for text in ("", "【业务目标】\n\n【异常处理】"):
            scope(data, "库存", {**stock, "rules": text}, "workspace")
        with self.assertRaises(ValueError):
            Resource(kind="table", rules="禁止混填")
        rows = evidence("workspace", data)
        self.assertEqual([r["apis"] for r in rows], [["库存"], ["价格"]])
        _, scoped, stamp = scope(data, "库存", stock, "workspace")
        self.assertEqual(scoped, rows[:1])
        self.assertEqual(stamp, scope(data, "库存", {**stock, "rules": "超时返回错误"}, "workspace")[2])
        markdown = append_resource_review("正文", {"resources": rows})
        self.assertNotIn("库存为 0 时返回 0", markdown)
        self.assertNotIn(price["rules"], markdown)

    def test_inventory_multiple_tables_per_api(self):
        """多表接口一次获取完整上下文，另一个接口只看自己选中的共享表。"""
        from types import SimpleNamespace
        from app.services.technical_planning_inputs import advance, evidence
        from app.services.planning_contracts import scope

        items = [{"pageId": "list", "name": n, "purpose": n} for n in ("商品列表", "商品详情")]
        state = {"technical_planning_inputs": {"items": items, "builtin": True}}
        products = {"sourceId": "db", "table": "products"}
        categories = {"sourceId": "db", "table": "categories"}
        for invalid in ([], [products, products]):
            with self.assertRaises(ValueError):
                advance(state, 3, {"sources": [{"kind": "table", "tables": invalid}, {"kind": "compose"}]})
        data = {"items": items, "sources": [{"kind": "table", "tables": [products, categories]},
                                          {"kind": "table", "tables": [products]}]}
        db = SimpleNamespace(id="db", name="商品库", type="database", mode="builtin")
        with patch("app.services.data_sources.public_catalog", return_value=SimpleNamespace(sources=[db])), \
                patch("app.services.api_design.load_database_columns", return_value={"columns": [{"name": "id"}]}) as load:
            resources = evidence("workspace", data)
            self.assertEqual(load.call_count, 2)
            self.assertEqual(resources[0]["apis"], ["商品列表", "商品详情"])
            _, selected, _ = scope(data, "商品详情", data["sources"][1], "workspace")
            self.assertEqual([r["table"] for r in selected], ["products"])

    def test_table_design_usage_covers_selected_interfaces_and_resolves_physical_names(self):
        """同一份方案允许多个接口共用新表，拒绝范围外接口及未知表。"""
        from types import SimpleNamespace
        from app.services.planning_table_actions import _table_usage

        covered = ["商品列表", "商品详情", "商品分类"]
        proposed = [SimpleNamespace(table="product")]
        changes = [{"table": "app_product"}]
        selected = [{"table": "product_category"}]
        usage = [
            {"target": "商品列表", "tables": ["product", "product_category"]},
            {"target": "商品详情", "tables": ["product"]},
            {"target": "商品分类", "tables": ["product_category"]},
        ]
        mapped = _table_usage(usage, covered, proposed, changes, selected)
        self.assertEqual(mapped[0]["tables"], ["app_product", "product_category"])
        self.assertEqual(mapped[2]["tables"], ["product_category"])
        for invalid in (
            usage[:2],
            [*usage[:2], {"target": "未勾选接口", "tables": ["product_category"]}],
            [*usage[:2], {"target": "商品分类", "tables": ["unknown"]}],
        ):
            with self.assertRaises(ValueError):
                _table_usage(invalid, covered, proposed, changes, selected)

    @patch("app.services.planning_tables.read_columns", return_value=[
        {"name": "id", "type": "bigint", "required": True, "primaryKey": True, "description": "实际编号"}])
    @patch("app.services.planning_tables.catalog", return_value=(
        {"sourceId": "shop", "schema": "main", "builtin": False, "sourceName": "业务库"}, {"todos": "待办"}))
    def test_shared_table_review_and_confirmation(self, _catalog, _columns):
        """三个接口共用同一份结构，用户确认后才发布资源引用和 DDL。"""
        persist_prd(self.root, self.bundle, promote=True)
        (self.root / "specs/ui-designs.json").write_text(json.dumps(self.state["ui_designs"]), encoding="utf-8")
        items = [{"pageId": "todos", "name": name, "purpose": name, "initialLoad": action is None,
                  "trigger": "进入页面" if action is None else "页面操作",
                  "bindings": [{"actionId": action, "stepId": None}] if action else []}
                 for name, action in (("查询待办", None), ("新增待办", "add"), ("标记完成", "finish"))]
        self.state["technical_planning_inputs"] = {
            "builtin": False, "items": items, "revision": self.requirement["application_config"]["configRevision"],
            "sources": [{"kind": "table", "table": "", "tables": [{"sourceId": "shop", "table": "todos"}], "sourceId": ""}] * 3,
        }
        body = DOCUMENT.replace("保存个人待办。", "保存个人待办至 todos。")
        from app.services.planning_contracts import fingerprint, parse_contract_markdown
        from app.services.technical_planning_inputs import evidence
        from app.workspace.technical_plan_source import render_single_contract

        data = self.state["technical_planning_inputs"]
        parsed = WholePlanDraft(self.product, False).parse(body)
        group = parsed["api_contracts"][0]
        design = {"table": "todos", "name": "待办", "description": "保存待办", "operation": "create",
                  "sourceId": "shop", "schema": "main", "builtin": False, "sourceName": "业务库",
                  "fields": [{"name": "id", "label": "编号", "type": "number", "required": True, "primaryKey": True}]}
        design["sql"] = ("CREATE TABLE `todos` (`id` BIGINT NOT NULL COMMENT '编号', PRIMARY KEY (`id`)) "
                         "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='待办';")
        data["tablePlans"] = [design]
        resources = evidence(str(self.root), data)
        self.assertEqual(resources[0]["fields"][0]["description"], "实际编号")
        data["contracts"] = {}
        for i, (ep, item) in enumerate(zip(group["endpoints"], items, strict=True)):
            standalone = {**group, "entity_ids": [], "endpoints": [ep]}
            markdown = render_single_contract(standalone)
            data["contracts"][ep["name"]] = {
                **parse_contract_markdown(markdown, ep["name"], False),
                "fingerprint": fingerprint([item], data["sources"][i], resources),
            }
        # 第四步只消费已确认的页面绑定和表设计。
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model") as ask:
            self.state.update(technical_planning_generate(self.state))
        ask.assert_not_called()
        self.assertTrue(self.state.get("technical_plan_candidate"), self.state.get("clarification"))
        references = self.state["technical_plan_candidate"]["pages"][0]["references"]
        self.assertEqual([ref["endpoint_id"] for ref in references["endpoint_dependencies"]
                          if ref["required_for_initial_load"]], ["todo.list"])
        self.assertEqual({ref["actionId"]: ref["endpointId"] for ref in references["action_implementations"]},
                         {"add": "todo.add", "finish": "todo.finish"})
        self.state.update(technical_planning_commit(self.state))
        self.assertFalse((self.root / "plans/technical-plan.json").exists())
        draft = self.state["clarification"]["planningResourceReview"]
        self.assertEqual(len(draft["resources"]), 1)
        self.assertEqual(len(draft["ddl"]), 1)
        self.assertNotIn("frontend", draft)
        self.assertIn("CREATE TABLE `todos`", next(iter(draft["ddl"].values())))
        with patch("app.graph.nodes.application_technical_planning.confirm_application_planning_artifacts", return_value={}):
            self.state.update(technical_planning_confirm(self.state))
        document = read_technical(self.root / "plans/technical-plan.json")
        self.assertNotIn("resource_plan", document.index)
        self.assertIn("CREATE TABLE", document.markdown)

    def test_model_revision_and_confirmation_use_current_json(self):
        """模型修订从当前 JSON 生成内存基线，确认只发布结构化文档。"""
        persist_prd(self.root, self.bundle, promote=True)
        (self.root / "specs/ui-designs.json").write_text(json.dumps(self.state["ui_designs"]), encoding="utf-8")
        body = DOCUMENT.replace("查询待办 | GET", "查询待办    | GET").replace("\n", "\r\n")
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=body):
            self.state.update(technical_planning_generate(self.state))
        self.state.update(technical_planning_commit(self.state))
        draft = self.root / "drafts/plans/technical-plan.json"
        original = read_technical(draft)
        self.assertFalse(draft.with_suffix(".md").exists())
        edited = original.text
        request = "将新增待办标题长度限制改为 50"
        self.state["application_planning_interaction"] = {"action": "revise", "request": request}
        old = next(line for line in edited.splitlines() if line.startswith("| TodoInput | title |"))
        new = old.replace("40", "50")
        response = {"schemaVersion": 1, "baseSha256": application_planning_sha256({"markdown": edited}),
                    "intents": [{"id": "intent-1", "sourceText": request, "operations": [
                        {"op": "replace", "path": "/数据类型 todo", "expectedBefore": old, "value": new}]}]}
        with patch("app.agents.main.technical_plan_editor.create_chat_model", side_effect=AssertionError), patch(
            "app.agents.main.technical_plan_revision.plan_technical_plan_changeset", return_value=response,
        ) as chat:
            self.state.update(technical_planning_generate(self.state))
        chat.assert_called_once()
        self.assertEqual(chat.call_args.args[1], {"markdown": edited})
        self.assertEqual(self.state["technical_plan_repair_errors"], [])
        self.state.update(technical_planning_commit(self.state))
        revised = read_technical(draft)
        self.assertIn(new, revised.text)
        self.assertEqual(revised.plan["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(revised.plan["api_contracts"][0]["schemas"]["TodoInput"]["properties"]["title"]["maxLength"], 50)
        self.assert_plan_files(draft, revised.plan)
        with patch("app.graph.nodes.application_technical_planning.confirm_application_planning_artifacts", return_value={}):
            self.state.update(technical_planning_confirm(self.state))
        formal = self.root / "plans/technical-plan.json"
        self.assertEqual(read_technical(formal).text, revised.text)
        self.assertEqual(read_technical(formal).plan["confirmation_status"], "confirmed")
        self.assertFalse(any(draft.parent.glob("technical-plan.*")))
        self.assert_plan_files(formal, {**revised.plan, "confirmation_status": "confirmed"})
        formal.with_suffix(".md").write_bytes(edited.encode("utf-8"))
        self.assertEqual(read_technical(formal).text, revised.text)

    def assert_plan_files(self, path, plan):
        """检查只发布 JSON，并保留确认状态和上游版本。"""
        self.assertEqual({p.name for p in path.parent.glob("technical-plan.*")},
                         {"technical-plan.json"})
        index = json.loads(path.read_bytes())
        self.assertNotIn("workflow", index)
        for key in ("confirmation_status", "product_plan_sha256", "ui_designs_sha256", "sourceConfigRevision"):
            self.assertEqual(index[key], plan[key])
        self.assertEqual(index, plan)

    def test_missing_index_cannot_restore_confirmation(self):
        """孤立 Markdown 不提供正式规划，也不能影响确认状态。"""
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT):
            self.state.update(technical_planning_generate(self.state))
        self.state.update(technical_planning_commit(self.state))
        with patch("app.graph.nodes.application_technical_planning.confirm_application_planning_artifacts", return_value={}):
            self.state.update(technical_planning_confirm(self.state))
        formal = self.root / "plans/technical-plan.json"
        before = read_technical(formal)
        formal.rename(formal.with_suffix(".moved"))
        formal.with_suffix(".md").write_text(before.text, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "缺失"):
            read_technical(formal)
        self.assertFalse(formal.exists())

    def test_one_call_validates_and_stops_at_draft(self):
        """运行主入口，核对业务约束、敏感配置隔离、声明复用和待确认边界。"""
        self.requirement["application_config"]["privateKey"] = "DO-NOT-EXPOSE"
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT) as model:
            plan, errors, _ = _generate_valid_technical_plan(self.state, self.requirement, None)
        self.assertEqual(errors, [])
        model.assert_called_once()
        prompt = model.call_args.args[0]
        self.assertIn("标题必填且最多 40 个字符", prompt)
        self.assertIn("不调用接口也不写行", prompt)
        self.assertIn("请求体字段只写入数据类型列表", prompt)
        self.assertIn("保存后刷新只在查询依赖的调用时机注明", prompt)
        self.assertIn('{"todos":[["add"],["finish"]]}', prompt)
        self.assertNotIn("save_flow", prompt)
        self.assertEqual([line for line in prompt.splitlines() if line.startswith("| save |")],
                         ["| save | | notes.create |"])
        self.assertNotIn("DO-NOT-EXPOSE", prompt)
        self.assertNotIn(str(self.root), prompt)
        self.assertEqual(plan["confirmation_status"], "pending_user_confirmation")
        self.assertFalse((self.root / "plans/technical-plan.json").exists())
        self.assertEqual(prepare_technical(plan).plan, plan)
        schemas = plan["api_contracts"][0]["schemas"]
        self.assertEqual(schemas["TodoInput"]["properties"]["title"]["maxLength"], 40)
        self.assertEqual(len(plan["pages"][0]["references"]["action_implementations"]), 2)

    def test_default_without_mode_starts_with_whole_plan(self):
        """直接调用生成器时无需指定模式，和应用首版入口共用整份生成。"""
        requirement = deepcopy(self.requirement)
        requirement.pop("technical_plan_generation_mode", None)
        model = Mock(return_value=DOCUMENT)
        plan = generate_technical_plan_sections(requirement, invoke=model)
        model.assert_called_once()
        self.assertTrue(model.call_args.args[0].startswith("生成阶段：whole_plan"))
        self.assertEqual(plan, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_whole_cache_tracks_feature_text_and_rejects_bad_sections(self):
        """同输入可恢复，功能原文变化失效；错误页、表格、授权与重复接口不能发布。"""
        model = Mock(return_value=DOCUMENT.replace("\n", "\r\n"))
        original = deepcopy(self.requirement)
        for _ in range(2):
            generate_technical_plan_sections(self.requirement, invoke=model)
        model.assert_called_once()
        self.assertEqual(original, self.requirement)
        self.requirement["features"][0]["description"] += "新的限制。"
        generate_technical_plan_sections(self.requirement, invoke=model)
        self.assertEqual(model.call_count, 2)
        for bad in (DOCUMENT.replace("页面操作 todos", "页面操作 other"),
                    DOCUMENT.replace("| finish |", "| missing |"),
                    DOCUMENT.replace("Todo | 否", "Todo | 是"),
                    DOCUMENT.replace("todo.finish", "todo.add"),
                    DOCUMENT.replace("todo.add | 否", "todo.add | 是"),
                    DOCUMENT.replace("TodoItem[]", "Unknown[]"),
                    DOCUMENT + "\n\n## 实体\n无", DOCUMENT + "\n\n## 未知\n无"):
            with self.assertRaises(ValueError):
                WholePlanDraft(self.product, False).parse(bad)

    def test_unparseable_parameter_can_be_repaired_in_endpoint_section(self):
        """参数行报错时可修正接口声明，完整业务需求可见，敏感配置不进入模型。"""
        original = DOCUMENT.replace("todo.finish | 标记完成", "todo.wrong | 标记完成")
        self.requirement["application_config"]["privateKey"] = "DO-NOT-EXPOSE"
        model = Mock(return_value=original)
        fragments = {}
        events = []
        with repair_model([replace("接口 todo", "todo.wrong", "todo.finish")]) as prompts, \
             patch("app.services.technical_planning_output.get_stream_writer", return_value=events.append):
            plan = generate_technical_plan_sections(self.requirement, invoke=model, fragments=fragments)
        self.assertEqual([event["step"] for event in events[::2]], ["generate", "validate", "repair", "validate"])
        self.assertEqual([event["id"] for event in events[::2]], [event["id"] for event in events[1::2]])
        self.assertEqual(len({event["id"] for event in events}), 4)
        self.assertEqual([event["status"] for event in events[1::2]], ["completed", "failed", "completed", "completed"])
        self.assertIn("请求参数身份无效", events[3]["detail"])
        self.assertEqual([event for event in events if "detail" in event], [events[3]])
        self.assertNotIn("expectedBefore", str(events))
        model.assert_called_once()
        self.assertEqual(len(prompts), 1)
        for content in (original, "请求参数身份无效", "todo.finish / path / id", "标题必填且最多 40 个字符"):
            self.assertIn(content, prompts[0])
        self.assertNotIn("DO-NOT-EXPOSE", prompts[0])
        self.assertEqual(fragments["body"], DOCUMENT)
        self.assertEqual(plan, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_repair_rejects_document_and_truncation_without_switching_to_segments(self):
        """修复回复必须是结构化操作，截断不得触发首版分段生成。"""
        original = DOCUMENT.replace("| finish |", "| missing |")
        model = Mock(return_value=original)
        with repair_model(DOCUMENT, PlanningOutputTruncated("length"),
                          [replace("页面操作 todos", "| missing |", "| finish |")]) as prompts:
            result = generate_technical_plan_sections(self.requirement, invoke=model)
        model.assert_called_once()
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(original in prompt for prompt in prompts))
        self.assertIn("length", prompts[-1])
        self.assertEqual(result, WholePlanDraft(self.product, False).parse(DOCUMENT))

    def test_resume_reuses_original_after_failed_batch_and_agent(self):
        """每轮复用原稿，错误操作交接给纠错工具，续修不会基于被改坏的版本。"""
        original = DOCUMENT.replace("text | 是", "text | 非法").replace("| finish |", "| 错误 |")
        field = replace("实体字段 Todo", "text | 非法", "text | 是")
        action = replace("页面操作 todos", "| 错误 |", "| finish |")
        progress = {}
        with repair_model([field], [field], [field]) as prompts, patch(
            "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
            side_effect=ValueError("纠错未完成"),
        ) as agent, self.assertRaisesRegex(PlanningFragmentFailed, "纠错未完成"):
            generate_technical_plan_sections(self.requirement, invoke=Mock(return_value=original), fragments=progress)
        agent.assert_called_once()
        self.assertIn("操作或步骤", prompts[1])
        self.assertEqual(progress["pending"], {"key": "whole", "original": original, "text": original})
        self.assertNotIn("whole", progress["completed"])
        fragments = {}
        with repair_model([field, action]) as retry:
            generate_technical_plan_sections(self.requirement, invoke=Mock(side_effect=AssertionError), fragments=fragments)
        self.assertIn(original, retry[0])
        self.assertEqual(fragments["body"], DOCUMENT)

    def test_final_validation_provides_all_errors_and_rechecks(self):
        """最终校验提供所有诊断与全文，重验后仍等确认。"""
        from app.graph.nodes import planning
        validate = planning._project_plan_validation_errors
        target = next(line for line in DOCUMENT.splitlines() if line.startswith("| todo.add | 新增"))
        corrected = target.replace("保存新待办。", "保存新增的待办记录。")

        def check(plan, state):
            """只有原说明触发最终业务诊断。"""
            if plan["api_contracts"][0]["endpoints"][1]["summary"] == "保存新待办。":
                return ["Endpoint todo.add 说明不完整。", "缺少关联业务规则。"]
            return validate(plan, state)

        fragments = {}
        events = []
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT) as model, \
             repair_model([replace("接口 todo", target, corrected)]) as prompts, \
             patch("app.services.technical_planning_output.get_stream_writer", return_value=events.append), \
             patch("app.agents.main.planner.edit_technical_plan_with_agent") as editor, \
             patch.object(planning, "_project_plan_validation_errors", side_effect=check) as checks:
            plan, errors, _ = _generate_valid_technical_plan(self.state, self.requirement, None, generation_fragments=fragments)
        self.assertEqual(errors, [])
        self.assertEqual(checks.call_count, 2)
        self.assertEqual([event["step"] for event in events[-6::2]], ["validate", "repair", "validate"])
        self.assertEqual(events[-5]["detail"], "Endpoint todo.add 说明不完整。\n缺少关联业务规则。")
        self.assertEqual(events[-1]["status"], "completed")
        editor.assert_not_called()
        model.assert_called_once()
        for text in (DOCUMENT, "## 架构", "Endpoint todo.add 说明不完整。", "缺少关联业务规则。"):
            self.assertIn(text, prompts[0])
        self.assertTrue(fragments["source"].endswith(DOCUMENT.replace(target, corrected)))
        self.assertEqual(plan["confirmation_status"], "pending_user_confirmation")

    def test_final_failure_resumes_without_regenerating(self):
        """最终编译报错时也保留原稿，下次继续读完整原文修复。"""
        from app.agents.main import planner

        target = next(row for row in DOCUMENT.splitlines() if row.startswith("| todo.add | 新增"))
        replacement = target.replace("保存新待办。", "保存输入的待办标题。")
        create = planner.create_technical_plan

        def compile_candidate(requirement, *, agent_plan, datasource_type):
            """模拟在平台生成架构以前出现的可定位诊断。"""
            if agent_plan["api_contracts"][0]["endpoints"][1]["summary"] == "保存新待办。":
                raise ValueError("Endpoint todo.add 需要写明保存内容。")
            return create(requirement, agent_plan=agent_plan, datasource_type=datasource_type)

        with patch.object(planner, "create_technical_plan", side_effect=compile_candidate), \
             patch.object(planner, "edit_technical_plan_with_agent") as editor:
            with patch.object(planner, "_invoke_prompt_with_chat_model", return_value=DOCUMENT), \
                 repair_model(DOCUMENT, DOCUMENT), patch(
                     "app.agents.main.technical_plan_revision.repair_technical_plan_changeset",
                     side_effect=ValueError("纠错未完成"),
                 ):
                plan, errors, _ = _generate_valid_technical_plan(self.state, self.requirement, None)
            self.assertIsNone(plan)
            self.assertIn("技术规划修复未通过", errors[0])
            fragments = {}
            with patch.object(planner, "_invoke_prompt_with_chat_model", side_effect=AssertionError) as model, \
                 repair_model([replace("接口 todo", target, replacement)]) as prompts:
                plan, errors, _ = _generate_valid_technical_plan(
                    self.state, self.requirement, None, generation_fragments=fragments)
        self.assertEqual(errors, [])
        editor.assert_not_called()
        model.assert_not_called()
        self.assertIn(DOCUMENT, prompts[0])
        self.assertTrue(fragments["source"].endswith(DOCUMENT.replace(target, replacement)))
        self.assertEqual(prepare_technical(plan, fragments["source"]).plan, plan)

    def test_only_explicit_truncation_switches_to_segments_and_resumes(self):
        """截断后在原工作区恢复，不重发整篇，也不提交被截断的内容。"""
        requirement, catalog, contracts, pages = modular_fixture()
        requirement.update(technical_plan_generation_mode="whole",
                           technical_plan_generation_workspace=str(self.root.parent))
        model = Mock(side_effect=[PlanningOutputTruncated("length"), RuntimeError("断开")])
        with self.assertRaisesRegex(RuntimeError, "断开"):
            generate_technical_plan_sections(requirement, invoke=model)
        self.assertTrue(model.call_args_list[0].args[0].startswith("生成阶段：whole_plan"))
        self.assertTrue(model.call_args_list[1].args[0].startswith("生成阶段：catalog_registry"))
        resumed = CatalogModel(catalog, contracts, pages)
        plan = generate_technical_plan_sections(requirement, invoke=resumed)
        self.assertEqual(plan["api_contracts"], contracts)
        self.assertFalse(any("whole_plan" in prompt for prompt in resumed.calls))

    def test_conflicting_groups_repair_with_full_context(self):
        """跨分组冲突提供所有接口，允许只修改分组。"""
        group = "| todo | 待办 | /api/todos | Todo | 否 |"
        conflict = DOCUMENT.replace(group, group + "\n| other | 其他待办 | /api/todos | Todo | 否 |")
        conflict = conflict.replace("## 页面依赖 todos", """## 接口 other
| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 需要登录 | 错误码 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| other.get | 查询其他 | GET | /api/todos/get | | OtherResult | 否 | | 查询其他待办。 |

## 数据类型 other
| 所属对象 | 字段 | 类型 | 必填 |
| --- | --- | --- | --- |
| OtherResult | count | integer | 否 |

## 页面依赖 todos""").replace("| todo.list | 是", "| other.get | 是 | 其他 | 进入时 |\n| todo.list | 是")
        fixed = group + "\n| other | 其他待办 | /api/todos/get | Todo | 否 |"
        model = Mock(return_value=conflict)
        with repair_model([replace("接口分组", fixed.replace("/todos/get", "/todos"), fixed)]) as prompts:
            plan = generate_technical_plan_sections(self.requirement, invoke=model)
        model.assert_called_once()
        self.assertIn(conflict, prompts[0])
        self.assertEqual(plan["api_contracts"][1]["base_path"], "/api/todos/get")

    def test_invalid_output_stops_without_switching(self):
        """格式错误使用有限预算，网络异常立即停止，无后端页面显式保留空映射。"""
        model = Mock(return_value="## 实体\n无")
        with self.assertRaises(PlanningFragmentFailed):
            generate_technical_plan_sections(self.requirement, invoke=model)
        self.assertEqual(model.call_count, 1)
        self.assertTrue(all("whole_plan" in call.args[0] for call in model.call_args_list))
        self.requirement["planning_adjustment_request"] = "新输入"
        failed = Mock(side_effect=RuntimeError("断开"))
        with self.assertRaisesRegex(RuntimeError, "断开"):
            generate_technical_plan_sections(self.requirement, invoke=failed)
        failed.assert_called_once()
        static = "## 实体\n无\n\n## 接口分组\n无\n\n## 页面依赖 info\n无"
        result = WholePlanDraft({"pages": [{"pageId": "info", "actions": []}]}, False).parse(static)
        self.assertEqual(result["api_contracts"], [])
        self.assertEqual(result["pages"][0]["references"]["endpoint_dependencies"], [])

    def test_no_entity_orphan_fields_section_guides_remove_and_repairs_cleanly(self):
        """无实体应用提示省略实体字段节；误生成占位节时诊断指引 remove 且可一次修复。"""
        placeholder = (
            "## 实体字段\n"
            "| 字段 | 名称 | 类型 | 必填 | 枚举值 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| 无 | 无 | 无 | 否 |  | 无 |"
        )
        broken = (
            "## 实体\n\n无\n\n"
            + placeholder
            + "\n\n## 接口分组\n\n无\n\n## 页面依赖 info\n\n无"
        )
        product = {"pages": [{"pageId": "info", "name": "说明", "actions": []}]}
        with self.assertRaisesRegex(ValueError, "未知章节「实体字段」.*remove"):
            WholePlanDraft(product, False).parse(broken)
        requirement = deepcopy(self.requirement)
        requirement["confirmed_product_plan"] = {**self.product, "pages": product["pages"]}
        requirement["pages"] = product["pages"]
        model = Mock(return_value=broken)
        remove_op = {"op": "remove", "path": "/实体字段", "expectedBefore": placeholder}
        with repair_model([remove_op]) as prompts:
            plan = generate_technical_plan_sections(requirement, invoke=model)
        self.assertIn("无实体时省略全部实体字段节", model.call_args.args[0])
        self.assertIn("remove", prompts[0])
        self.assertEqual(plan["entities"], [])
        self.assertEqual(plan["api_contracts"], [])

    def test_contract_preview_builds_prompt_with_shared_table_rules(self):
        """单接口契约预览直接复用拆分后的表格规则，不再依赖已移除的 FORMAT 常量。"""
        from types import SimpleNamespace
        from app.services.planning_contracts import preview

        state = {
            "workspace": str(self.root),
            "product_plan": self.product,
            "technical_planning_inputs": {
                "builtin": False,
                "revision": 1,
                "items": [{"pageId": "todos", "name": "查询待办", "initialLoad": True,
                           "requiresLogin": True, "purpose": "查询列表"}],
                "sources": [{"kind": "table", "table": "", "tables": [{"sourceId": "shop", "table": "todos"}], "sourceId": ""}],
                "contracts": {},
            },
        }
        request = SimpleNamespace(
            target="查询待办",
            source={"kind": "table", "table": "", "tables": [{"sourceId": "shop", "table": "todos"}], "sourceId": ""},
            feedback="",
            previous=None,
        )
        reply = (
            "## 接口分组\n"
            "| 标识 | 名称 | 路径前缀 |\n"
            "| --- | --- | --- |\n"
            "| todo | 待办 | /api/todos |\n\n"
            "## 接口 todo\n"
            "| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 错误码 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| todo.list | 查询待办 | GET | /api/todos | | TodoItem[] | | 查询待办列表 |\n\n"
            "## 数据类型 todo\n"
            "| 所属对象 | 字段 | 类型 | 必填 | 说明 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| TodoItem | id | integer | 否 | 记录ID |\n\n"
        )
        fields = [{"name": "id", "type": "BIGINT", "primaryKey": True}]
        with patch("app.services.planning_contracts.evidence", return_value=[{"kind": "table", "table": "todos", "fields": fields}]), \
                patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, reply]) as ask:
            result = preview(state, request, {"auth": {"enable": True}})
        prompt = ask.call_args.args[0]
        self.assertTrue(prompt.startswith("# 任务"))
        self.assertNotIn("需要登录", prompt)
        self.assertNotIn("anyOf", prompt)
        self.assertLess(prompt.index("# 输出协议"), prompt.index("# 本次输入"))
        self.assertIn("BIGINT", prompt)
        self.assertIn("## 数据表 todos", prompt)
        self.assertIn("## 业务需求", prompt)
        self.assertNotIn("information_items", prompt)
        self.assertNotIn("# 用户补充意见", prompt)
        self.assertEqual(result["contract"]["group"]["endpoints"][0]["id"], "todo.list")
        self.assertTrue(result["contract"]["group"]["endpoints"][0]["authentication"]["required"])
        self.assertNotIn("需要登录", result["contract"]["markdown"])
        self.assertNotIn("newTable", result["contract"])

    def test_frontend_only_external_contract_keeps_raw_path_and_fields_in_md_and_json(self):
        """纯前端模式仅允许外部 API，且 MD/JSON 契约严格保留真实方法、无 /api 路径与原始字段名。"""
        from types import SimpleNamespace
        from app.services.planning_contracts import confirm_one, preview, verify_contracts
        from app.services.technical_planning_inputs import check_sources, evidence
        from app.workspace.planning_input_documents import (
            planning_capabilities, read_planning_inputs, save_planning_inputs,
        )
        from app.workspace.technical_plan_documents import append_resource_review

        frontend_config = {
            "auth": {"enable": False},
            "engineering": {
                "type": "frontend",
                "backendSourceId": "ext-main",
                "backendUrl": "http://127.0.0.1:9000",
            },
            "datasource": {"db": {"useBuiltin": False}},
            "runiu": {"enabled": False},
        }
        self.assertTrue(planning_capabilities(frontend_config)["frontendOnly"])

        external_source = {
            "kind": "external",
            "sourceId": "ext-sys",
            "directoryId": "dir-default",
            "operationId": "op-randtime",
        }
        # 非外部 API 来源在纯前端模式必须被拒绝。
        with self.assertRaisesRegex(ValueError, "纯前端模式仅支持选择外部 API"):
            check_sources(
                [{"pageId": "todos", "name": "获取系统时间"}],
                [{"kind": "table", "table": "", "sourceId": "application-database", "tables": [], "directoryId": "", "operationId": ""}],
                frontend_only=True,
            )

        external_op = {
            "sourceName": "系统时间",
            "operation": {"name": "返回随机时间", "method": "GET", "path": "/randtime"},
            "fields": [
                {"section": "query", "path": "time_zone", "type": "string", "required": False, "description": "时区"},
                {"section": "response_body", "path": "rand_time", "type": "string", "required": True, "description": "随机时间"},
                {"section": "response_body", "path": "ret_code", "type": "integer", "required": True, "description": "状态码"},
            ],
        }
        state = {
            "workspace": str(self.root),
            "product_plan": self.product,
            "technical_planning_inputs": {
                "builtin": False,
                "runiu": False,
                "frontendOnly": True,
                "pages": [{"pageId": "todos", "name": "系统时间页", "path": "/page/system-time", "actions": []}],
                "items": [{
                    "pageId": "todos", "name": "获取系统时间", "purpose": "获取外部随机时间",
                    "initialLoad": True, "trigger": "进入页面", "bindings": [],
                }],
                "sources": [external_source],
                "contracts": {},
            },
        }
        request = SimpleNamespace(
            target="获取系统时间",
            source=external_source,
            feedback="",
            previous=None,
        )
        valid_reply = (
            "## 接口分组\n"
            "| 标识 | 名称 | 路径前缀 |\n"
            "| --- | --- | --- |\n"
            "| randtime | 系统时间 | /randtime |\n\n"
            "## 接口 randtime\n"
            "| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 错误码 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| randtime.get | 获取系统时间 | GET | /randtime | | RandtimeResponse | | 获取外部随机时间 |\n\n"
            "## 请求参数 randtime\n"
            "| 接口 | 位置 | 参数 | 类型 | 必填 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| randtime.get | query | time_zone | string | 否 | 时区 |\n\n"
            "## 数据类型 randtime\n"
            "| 所属对象 | 字段 | 类型 | 必填 | 说明 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| RandtimeResponse | rand_time | string | 否 | 随机时间 |\n"
            "| RandtimeResponse | ret_code | integer | 否 | 状态码 |"
        )
        with patch("app.services.api_design.load_external_operation", return_value=external_op):
            with patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, valid_reply]) as ask:
                result = preview(state, request, frontend_config)
            prompt = ask.call_args.args[0]
            self.assertIn("GET /randtime", prompt)
            self.assertNotIn("建议名", prompt)
            self.assertIn("添加 /api 前缀", prompt)
            self.assertNotIn("需要登录", prompt)
            self.assertNotIn("PageResult<T>", prompt)
            self.assertNotIn("字段名统一使用 lowerCamelCase", prompt)
            contract = result["contract"]
            self.assertEqual(contract["group"]["base_path"], "/randtime")
            self.assertEqual(contract["group"]["endpoints"][0]["path"], "/randtime")
            self.assertIn("rand_time", contract["group"]["schemas"]["RandtimeResponse"]["properties"])

            # 擅自添加 /api 前缀或改写路径必须被拒绝。
            bad_api_prefix = valid_reply.replace("| /randtime |", "| /api/randtime |")
            with patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, bad_api_prefix, bad_api_prefix]):
                with self.assertRaisesRegex(ValueError, "不得擅自添加 /api 前缀"):
                    preview(state, request, frontend_config)

            # 擅自将下划线字段改写为 Java 驼峰必须被拒绝。
            bad_camel_field = valid_reply.replace("| rand_time |", "| randTime |")
            with patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, bad_camel_field, bad_camel_field]):
                with self.assertRaisesRegex(ValueError, "rand_time"):
                    preview(state, request, frontend_config)

            # 擅自将 query 参数改写为 Java 驼峰必须被拒绝。
            bad_camel_param = valid_reply.replace("| time_zone |", "| timeZone |")
            with patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, bad_camel_param, bad_camel_param]):
                with self.assertRaisesRegex(ValueError, "time_zone"):
                    preview(state, request, frontend_config)

            # 确认单接口并落盘 MD + JSON 双文件，再通过整步复验。
            with patch("app.services.application_config.repository.ApplicationConfigRepository.load", return_value=frontend_config):
                updated = confirm_one(state, state["technical_planning_inputs"], {
                    "step": 3,
                    "target": "获取系统时间",
                    "contract": contract,
                    "sources": [external_source],
                    "usage": "",
                })
                saved = save_planning_inputs(str(self.root), {}, updated)
                reloaded = read_planning_inputs(str(self.root))
            self.assertTrue(reloaded["frontendOnly"])
            contract_dir = self.root / ".devagentstudio/drafts/plans/contracts"
            self.assertTrue((contract_dir / "randtime.get.json").is_file())
            self.assertTrue((contract_dir / "randtime.get.md").is_file())
            self.assertIn("| GET | /randtime |", (contract_dir / "randtime.get.md").read_text(encoding="utf-8"))
            self.assertEqual(saved["contracts"]["获取系统时间"]["group"]["endpoints"][0]["path"], "/randtime")
            resources = evidence(str(self.root), reloaded)
            groups = verify_contracts(reloaded, resources, login=False, frontend_only=True)
            self.assertEqual(groups[0]["endpoints"][0]["path"], "/randtime")
            appendix = append_resource_review("# 技术规划\n\n## 实体\n\n无", {
                "resources": resources, "ddl": {}, "builtin": False, "usage": "", "frontendOnly": True,
            })
            self.assertIn("纯前端（仅外部 API）", appendix)
            self.assertNotIn("自备数据库", appendix)

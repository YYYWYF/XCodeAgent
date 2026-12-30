"""第四步的批量生成、工作区恢复与用户确认。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.protocols.technical_planning_configuration import ContractBatchAction, TechnicalPlanningConfigurationAction
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.planning_contract_batches import batch_action
from app.services.planning_contracts import merge_groups, parse_contract_markdown, scope
from app.services.technical_planning_configuration import validate_step_confirmation
from app.services.technical_planning_inputs import Resource, advance, commit_planning_confirmation
from app.workspace.planning_contract_drafts import batch_store, execution_id
from app.workspace.planning_input_documents import read_planning_inputs, save_planning_inputs
from app.workspace.technical_plan_source import render_single_contract


FEASIBLE = '{"status":"feasible"}'


class ContractBatchTests(TestCase):
    """用真实规划清单、Markdown 编译器与文件写入逻辑检查第四步，隔离模型和网络。"""

    def setUp(self):
        """构造两个页面共享一个接口的清单，临时目录覆盖空格与非 ASCII 路径。"""
        directory = TemporaryDirectory(prefix="规划 测试 ")
        self.addCleanup(directory.cleanup)
        self.workspace = directory.name
        self.config = {"configRevision": 1, "auth": {"enable": False}}
        config = patch.object(ApplicationConfigRepository, "load", return_value=self.config)
        config.start()
        self.addCleanup(config.stop)
        self.names = ["查询商品", "查询库存", "查询分类", "查询价格", "查询详情"]
        self.source = Resource(kind="compose", rules="计算并返回展示标题").model_dump()
        items = [{"pageId": "list", "name": name, "purpose": name} for name in self.names]
        items.append({**items[0], "pageId": "detail"})
        inputs = save_planning_inputs(self.workspace, {}, {
            "pages": [{"pageId": "list", "name": "列表"}, {"pageId": "detail", "name": "详情"}],
            "items": items, "sources": [self.source] * len(items),
        })
        self.state = {"workspace": self.workspace, "project_id": "app", "active_thread_id": "plan",
                      "technical_planning_inputs": inputs}
        self.directory = Path(self.workspace) / WORKSPACE_ARTIFACT_DIR
        self.cache = self.directory / "cache" / "planning-contract-drafts.json"
        self.plans = self.directory / "drafts" / "plans"
        self.model = patch("app.services.planning_contract_batches.run_item", side_effect=self.generate)
        self.ai = self.model.start()
        self.addCleanup(self.model.stop)

    def generate(self, state, _config, target, source, *, match_only, drafts, feedback):
        """为每个接口生成相同分组、不同路由的可编译契约。"""
        if match_only:
            return {"source": self.source}
        if target == "查询库存" and not feedback:
            return {"question": "缺少可用库存字段。"}
        if target == "查询分类" and not feedback:
            raise ValueError("契约格式不正确。")
        key = f"query{self.names.index(target)}"
        auth = {"required": False}
        endpoint = {"id": f"todo.{key}", "name": target, "method": "GET", "path": f"/api/todos/{key}",
                    "summary": target, "authentication": auth, "parameters": [], "error_codes": [],
                    "request_schema_ref": None, "response_schema_ref": "Result"}
        group = {"id": "todo", "name": "待办", "base_path": "/api/todos", "entity_ids": [],
                 "authentication": auth, "endpoints": [endpoint], "schemas": {
                     "Result": {"type": "object", "properties": {"title": {"type": "string"}}, "required": []}}}
        record = parse_contract_markdown(render_single_contract(group), target, False)
        ref = source or self.source
        _, _, record["fingerprint"] = scope(state["technical_planning_inputs"], target, ref, self.workspace, state=state)
        return {"source": ref, "contract": record}

    def action(self, action="readBatch", **kwargs):
        """通过规划协议的真实输入模型调用动作。"""
        model = TechnicalPlanningConfigurationAction if action == "contract" else ContractBatchAction
        request = model(workspaceRoot=self.workspace, applicationId="app", gateId="gate", action=action, **kwargs)
        return batch_action(self.state, request, self.config)[0]["batch"]

    def start(self, *names, mode="generate"):
        """记录执行范围，独立验证此时不会调用模型。"""
        return self.action("startBatch", targets=[{"target": n} for n in names], mode=mode)

    def process(self, batch, name):
        """处理一项并检查增量只包含当前接口。"""
        result = self.action("processBatchItem", batchId=batch["batchId"], target=name)
        self.assertEqual(list(result["entries"]), [name])
        return result["entries"][name]

    def answer(self, *names):
        """用户勾选时只携带所见的草稿标识。"""
        rows = self.action()["entries"]
        return {"step": 4, "usage": "", "selections": [
            {"target": name, "draftId": rows[name]["draftId"]} for name in names
        ]}

    def confirm(self, answer):
        """预检必须只读，写入完成后读取和下一个步骤门相同的工作区输入。"""
        before = self.cache.read_bytes()
        validate_step_confirmation(self.state, 4, {"technicalPlanningStep": answer})
        self.assertEqual(self.cache.read_bytes(), before)
        receipt = commit_planning_confirmation(self.state, answer)
        self.assertTrue(receipt["stayOnStep"])
        self.state["technical_planning_inputs"] = read_planning_inputs(self.workspace)

    def test_requirement_review_keeps_unaffected_contracts_until_and_after_confirmation(self):
        """同作用域跨线程修订验收条件，清单确认后仅共用契约需要更新。"""
        shared, other = self.names[0], self.names[3]
        pages = [{"pageId": "list", "name": "列表"}, {"pageId": "detail", "name": "详情"}]
        self.state.update(planning_scope_id="scope", product_plan={"pages": pages})
        items = self.state["technical_planning_inputs"]["items"]
        commit_planning_confirmation(self.state, {"step": 2, "items": items})
        self.state["technical_planning_inputs"] = read_planning_inputs(self.workspace)
        batch = self.start(shared, other)
        for name in (shared, other):
            self.process(batch, name)
        self.confirm(self.answer(shared, other))
        original = self.state["technical_planning_inputs"]

        pages[1]["acceptance_criteria"] = ["价格以分为单位"]
        self.state.update(active_thread_id="next", technical_planning_inputs={})
        commit_planning_confirmation(self.state, {"step": 1, "configurationChanged": False})
        review = read_planning_inputs(self.workspace)
        self.assertEqual(review["inventoryReview"]["pageIds"], ["detail"])
        self.assertEqual(review["inventoryReview"]["affected"], [shared])
        self.assertEqual(review["contracts"], original["contracts"])
        self.state["technical_planning_inputs"] = review
        commit_planning_confirmation(self.state, {"step": 2, "items": review["items"]})
        updated = read_planning_inputs(self.workspace)
        self.assertNotIn("inventoryReview", updated)
        self.assertEqual(updated["pendingUpdates"], [shared])
        self.assertEqual(updated["inventoryChanges"]["changed"], [shared])
        self.assertIn(other, updated["inventoryChanges"]["unchanged"])
        self.assertEqual(updated["contracts"], {other: original["contracts"][other]})
        self.assertEqual(updated["sources"], original["sources"])
        self.state["technical_planning_inputs"] = updated
        self.process(self.start(shared), shared)
        self.confirm(self.answer(shared))
        self.assertNotIn("pendingUpdates", self.state["technical_planning_inputs"])

    def test_saved_contract_can_follow_requirement_writeback(self):
        """确认沿用契约时更新业务依据，拒绝来源指纹或调用条件不匹配的复用。"""
        name = self.names[0]
        pages = [{"pageId": "list", "name": "列表"}, {"pageId": "detail", "name": "详情"}]
        self.state.update(planning_scope_id="scope", product_plan={"pages": pages})
        items = self.state["technical_planning_inputs"]["items"]
        commit_planning_confirmation(self.state, {"step": 2, "items": items})
        self.state["technical_planning_inputs"] = read_planning_inputs(self.workspace)
        self.process(self.start(name), name)
        self.confirm(self.answer(name))
        pages[0]["acceptance_criteria"] = ["列表显示标题"]
        commit_planning_confirmation(self.state, {"step": 1, "configurationChanged": False})
        review = read_planning_inputs(self.workspace)
        self.state["technical_planning_inputs"] = review
        original = review["contracts"][name].copy()
        rows = [{**row, "purpose": "返回标题"} if row["name"] == name else row for row in review["items"]]
        answer = {"step": 2, "items": rows, "reuseContracts": [name]}
        changed = advance(self.state, 2, {**answer, "items": [{**rows[0], "initialLoad": True}, *rows[1:]]})
        self.assertIn(name, changed["pendingUpdates"])
        unchanged = advance(self.state, 2, {**answer, "items": review["items"]})
        self.assertIn(name, unchanged["inventoryChanges"]["unchanged"])
        self.assertIn(name, unchanged["contracts"])
        review["contracts"][name]["fingerprint"] = "different"
        self.assertIn(name, advance(self.state, 2, answer)["pendingUpdates"])
        review["contracts"][name] = original
        commit_planning_confirmation(self.state, answer)
        result = read_planning_inputs(self.workspace)
        self.assertEqual(result["inventoryChanges"]["reused"], [name])
        self.assertNotIn(name, result.get("pendingUpdates", []))
        self.assertEqual(result["contracts"][name]["markdown"], original["markdown"])
        _, _, stamp = scope(result, name, result["sources"][0], self.workspace, state=self.state)
        self.assertEqual(result["contracts"][name]["fingerprint"], stamp)

    def test_partial_binding_and_contract_confirmation(self):
        """跨页同名接口先生成并确认，未绑定的其他接口仍阻止汇总。"""
        from app.protocols.technical_planning_configuration import _check_contract_bindings

        data = self.state["technical_planning_inputs"]
        data["sources"] = [None] * len(data["items"])
        self.state["technical_planning_inputs"] = save_planning_inputs(self.workspace, {}, data)
        target = self.names[0]
        bind = {"step": 3, "targets": [target], "usage": "", "sources": [self.source]}
        for invalid in ([], ["清单外"], [target, target]):
            with self.assertRaises(ValueError):
                validate_step_confirmation(self.state, 3, {"technicalPlanningStep": {**bind, "targets": invalid}})
        validate_step_confirmation(self.state, 3, {"technicalPlanningStep": bind})
        commit_planning_confirmation(self.state, bind)
        bound = read_planning_inputs(self.workspace)
        self.state["technical_planning_inputs"] = bound
        self.assertEqual(bound["sources"], [self.source, None, None, None, None, self.source])
        request = TechnicalPlanningConfigurationAction(workspaceRoot=self.workspace, applicationId="app",
            gateId="gate", action="contract", target=target, source=self.source, saveDraft=True)
        _check_contract_bindings(bound, request)
        with self.assertRaises(ValueError):
            _check_contract_bindings(bound, request.model_copy(update={"target": self.names[1]}))
        self.process(self.start(target), target)
        self.confirm(self.answer(target))
        self.assertEqual(set(self.state["technical_planning_inputs"]["contracts"]), {target})
        with self.assertRaisesRegex(ValueError, "全部接口"):
            validate_step_confirmation(self.state, 4, {"technicalPlanningStep": {"step": 4}})
        commit_planning_confirmation(self.state, {**bind, "targets": [self.names[1]]})
        self.assertEqual(set(read_planning_inputs(self.workspace)["contracts"]), {target})

    def test_deferred_composition_contract(self):
        """共享接口跳过选源和编排，核对关联需求与动作，确认后可在开发阶段读取。"""
        from app.services.planning_source_matching import run_item
        from app.services.technical_planning_inputs import evidence
        from app.workspace.planning_input_documents import endpoint_planning_source
        from app.workspace.technical_plan_documents import append_resource_review

        target = self.names[0]
        deferred = {"kind": "compose"}
        self.state["requirement_spec"] = {"features": [
            {"name": "库存管理", "description": "查询可售库存", "links": [{"pageId": "list"}],
             "acceptance": [{"text": "缺货商品仍可查看"}]},
            {"name": "其他页面需求", "links": [{"pageId": "other"}]},
        ]}
        self.state["product_plan"] = {"pages": [
            {"pageId": "list", "name": "列表", "goal": "查看在售商品",
             "information_items": [{"label": "库存数量"}, {"label": "废弃字段", "_change_status": "deleted"}],
             "actions": [{"actionId": "search", "name": "搜索", "behavior": {"type": "sequence", "steps": [
                 {"type": "business", "stepId": "query", "expectedResult": "按名称匹配"},
                 {"type": "business", "stepId": "stats", "expectedResult": "无关动作结果"}]}}]},
            {"pageId": "detail", "name": "详情", "goal": "查看商品明细"},
        ]}
        data = self.state["technical_planning_inputs"]
        data["items"][0]["bindings"] = [{"actionId": "search", "stepId": "query"}]
        self.state["technical_planning_inputs"] = save_planning_inputs(self.workspace, {}, data)
        bind = {"step": 3, "targets": [target], "usage": "", "sources": [deferred]}
        commit_planning_confirmation(self.state, bind)
        data = self.state["technical_planning_inputs"] = read_planning_inputs(self.workspace)
        self.assertEqual(data["sources"][0], data["sources"][-1])
        self.assertEqual(data["sources"][0]["kind"], "compose")
        review = append_resource_review("技术规划", {"resources": evidence(self.workspace, data)})
        self.assertNotIn("编排规则", review)
        record = self.generate(self.state, self.config, target, self.source, match_only=False,
                               drafts={}, feedback="")["contract"]
        self.ai.side_effect = run_item
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, record["markdown"]]
        ) as model, patch("app.services.planning_source_matching.match_source") as match:
            entry = self.process(self.start(target), target)
            self.assertEqual(entry["status"], "ready", entry)
            match.assert_not_called()
            self.assertEqual(model.call_count, 2)
            prompt = model.call_args.args[0]
            for text in ("缺货商品仍可查看", "查询可售库存", "按名称匹配", "仅根据需求生成契约"):
                self.assertIn(text, prompt)
            for text in ("库存数量", "查看商品明细", "废弃字段", "无关动作结果", "其他页面需求", "## 编排边界", "使用真实来源复核字段"):
                self.assertNotIn(text, prompt)
        self.assertNotIn(target, read_planning_inputs(self.workspace).get("contracts", {}))
        answer = self.answer(target)
        feature = self.state["requirement_spec"]["features"][0]
        with patch.dict(feature, description="只查缺货商品"), self.assertRaisesRegex(ValueError, "重新生成"):
            validate_step_confirmation(self.state, 4, {"technicalPlanningStep": answer})
        self.confirm(answer)
        group = record["group"]
        self.assertEqual(endpoint_planning_source(self.workspace, group["id"], group["endpoints"][0]), deferred)
        commit_planning_confirmation(self.state, {**bind, "sources": [self.source]})
        self.assertIn(target, read_planning_inputs(self.workspace).get("contracts", {}))

    def test_deferred_contract_repairs_source_gap_and_preserves_questions(self):
        """单项生成纠正虚假的物理来源缺口，同页字段可参考，业务歧义仍需用户回答。"""
        target = self.names[0]
        source = Resource(kind="compose").model_dump()
        data = self.state["technical_planning_inputs"]
        data["sources"][0] = data["sources"][-1] = source
        other = self.names[4]
        data["contracts"] = {other: self.generate(self.state, self.config, other, self.source,
                                                  match_only=False, drafts={}, feedback="")["contract"]}
        gap = '{"gaps":[{"requirement":"商品标题","reason":"未选表","suggestion":"选表"}]}'
        question = '{"questions":[{"question":"需要哪种语言？","evidence":"标题有多种语言"}]}'
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[gap, question]
        ) as model:
            entry = self.action("contract", target=target, source=source, saveDraft=True)["entries"][target]
        self.assertEqual(model.call_count, 2)
        self.assertIn("同页接口字段参考", model.call_args.args[0])
        self.assertIn("title", model.call_args.args[0])
        self.assertIn("无需核对来源", model.call_args.args[0])
        self.assertEqual(entry["status"], "question")
        self.assertEqual(entry["review"]["problems"]["questions"][0]["question"], "需要哪种语言？")
        self.assertFalse(entry.get("draftId"))

    def test_invalid_deferred_sources(self):
        """编排无需填写规则，拒绝已移除的模式字段和纯前端工程。"""
        from app.services.technical_planning_inputs import check_sources

        for extra in ({"kind": "table"}, {"kind": "external"}, {"rules": "已有规则"},
                      {"tables": [{"sourceId": "db", "table": "orders"}]},
                      {"operations": [{"sourceId": "api", "directoryId": "dir", "operationId": "get"}]}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                Resource.model_validate({"kind": "compose", "deferImplementation": True, **extra})
        rows = [{"name": "查询商品"}]
        check_sources(rows, [Resource(kind="compose").model_dump()], frontend_only=False)
        with self.assertRaisesRegex(ValueError, "纯前端"):
            check_sources(rows, [Resource(kind="compose").model_dump()], frontend_only=True)

    def test_feasibility_gate_and_prompt_boundaries(self):
        """来源分析与契约生成使用独立协议，只有明确通过才能生成预览。"""
        target = self.names[0]
        args = dict(target=target, source=self.source, saveDraft=True)
        record = self.generate(self.state, self.config, target, self.source, match_only=False,
                               drafts={}, feedback="")["contract"]
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[record["markdown"], '{"status":"feasible","summary":"通过"}'],
        ) as model:
            with self.assertRaises(ValueError):
                self.action("contract", **args)
            self.assertEqual(model.call_count, 2)
            self.assertNotIn("draftId", self.action()["entries"].get(target, {}))
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, record["markdown"]]
        ) as model:
            self.action("contract", **args)
            analysis, generation = [call.args[0] for call in model.call_args_list]
            self.assertIn('"status":"feasible"', analysis)
            self.assertIn("跳过物理来源核对", analysis)
            self.assertNotIn('"kind":"source"', analysis)
            self.assertNotIn("## 接口分组", analysis)
            self.assertNotIn("数据源可行性分析结果", generation)
            self.assertNotIn("引用页面（pageId", generation)
            self.assertIn("## 接口分组", generation)
            self.assertNotIn('"conflict"', generation)

    def test_direct_price_mixed_result_requires_correction(self):
        """价格可直接返回时纠正混合结论，不能静默丢弃模型报告的问题。"""
        from app.agents.main.planning_contract_feasibility import Feasible, analyze_feasibility

        context = dict(target="查询商品", items=[{"pageId": "list", "purpose": "展示价格"}],
                       pages=[], kind="table", feedback="新增商品价格", history="", inferred=set(),
                       resources=[{"kind": "table", "table": "product", "structure": {"columns": [
                           {"name": "price", "type": "int", "required": False, "description": "商品价格"}
                       ]}}])
        mixed = ('{"status":"feasible","gaps":[{"requirement":"商品价格","reason":"未说明单位",'
                 '"suggestion":"沿用原值","fields":["price"]}]}')
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[mixed, FEASIBLE, mixed, mixed]
        ) as model:
            args = dict(state={}, runiu=False, frontend_only=False, stamp="stamp", data={})
            self.assertIsInstance(analyze_feasibility(context, **args), Feasible)
            self.assertEqual(model.call_count, 2)
            self.assertIn("通过结论不能附加其他字段", model.call_args.args[0])
            with self.assertRaisesRegex(ValueError, "再次同时返回"):
                analyze_feasibility(context, **args)

    def test_direct_field_does_not_need_business_rule_inference(self):
        """已有直取字段被单独列入推断缺口时重新核对，不进入授权对话。"""
        from app.agents.main.planning_contract_feasibility import Feasible, analyze_feasibility

        context = dict(target="查询库存", items=[{"pageId": "list", "purpose": "展示库存数量"}],
                       pages=[], kind="table", feedback="", history="", inferred=set(),
                       resources=[{"kind": "table", "table": "stock", "structure": {"columns": [
                           {"name": "quantity", "type": "int", "required": False, "description": "库存数量"}
                       ]}}])
        gap = '{"gaps":[{"requirement":"库存数量","reason":"可空","suggestion":"确认空值处理","fields":["quantity"]}]}'
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[gap, FEASIBLE]
        ) as model:
            result = analyze_feasibility(context, state={}, runiu=False, frontend_only=False, stamp="stamp", data={})
        self.assertIsInstance(result, Feasible)
        self.assertIn("可直接取值时无需推断", model.call_args.args[0])

    def test_table_analysis_context_is_scoped(self):
        """首次核对只带接口用途和真实列，修订再补正式需求，不重复发送页面全文。"""
        from app.agents.main.planning_contract_feasibility import feasibility_prompt

        state = {"requirement_spec": {"features": [
            {"name": "商品列表", "description": "需展示商品编码", "links": [{"pageId": "list"}]},
        ]}}
        items = [{"pageId": "list", "name": "商品列表", "purpose": "按分类查询商品"}]
        context = dict(target="商品列表", items=items, pages=[{"pageId": "list", "name": "列表"}],
                       kind="table", requirements="整页验收条件", feedback="", history="", inferred=set(),
                       inventory=items + [{"pageId": "list", "name": "详情", "purpose": "查看详情全文"}],
                       resources=[{"kind": "table", "table": "product", "structure": {
                           "columns": [{"name": "product_no", "type": "varchar", "suggestedName": "productNo"}]
                       }}])
        prompt = feasibility_prompt(context, state=state, frontend_only=False, runiu=False)
        self.assertIn("能直接取值的字段，来源即满足", prompt)
        self.assertNotIn("商品价格", prompt)
        self.assertNotIn("列表默认分页", prompt)
        self.assertEqual(prompt.count("按分类查询商品"), 1)
        for text in ("kind=source", "无法确定选哪个", "完整字段路径和含义", "product_no", "varchar", "list → 商品列表"):
            self.assertIn(text, prompt)
        for text in ("查看详情全文", "整页验收条件", "建议名", "需展示商品编码"):
            self.assertNotIn(text, prompt)
        context["feedback"] = "去掉商品编码"
        revised = feasibility_prompt(context, state=state, frontend_only=False, runiu=False)
        for text in ("kind=request", "需展示商品编码", "去掉商品编码"):
            self.assertIn(text, revised)

    def test_generation_rules_and_directory_scope(self):
        """保留跨组路由和两类响应规则，隔离无关类型和推断授权。"""
        from app.agents.main.planning_contract_prompt import contract_prompt

        groups = [{"id": key, "name": name, "base_path": "/api/" + key,
                   "routes": [[key + ".get", "GET", "/api/" + key, name + "详情", "完整用途"]],
                   "schemas": {key + "Info": {"type": "object", "properties": {"code": {"type": "string"}}}}}
                  for key, name in (("product", "商品"), ("order", "订单"))]
        context = dict(target="查询商品列表", items=[{"pageId": "list", "purpose": "按名称筛选"}],
                       pages=[], kind="table", resources=[], directory=groups, feedback="", history="", inferred=set())
        prompt = contract_prompt(context, "")
        for value in ("PageResult", "OperationResult", "productInfo", "/api/order", "order.get", "只加一次"):
            self.assertIn(value, prompt)
        for value in ("orderInfo", "完整用途", "【推断生成】", "多表联查", "纯前端直连", "孺牛"):
            self.assertNotIn(value, prompt)
        direct = contract_prompt(context, "", frontend_only=True)
        self.assertIn("纯前端直连", direct)
        for value in ("PageResult", "OperationResult", "孺牛"):
            self.assertNotIn(value, direct)
        context.update(target="新增商品", inferred={"title"})
        write = contract_prompt(context, "")
        self.assertIn("OperationResult", write)
        self.assertIn("【推断生成】", write)
        self.assertIn("PageResult", write)
        context.update(target="查询商品详情", inferred=set())
        detail = contract_prompt(context, "")
        self.assertIn("PageResult", detail)
        self.assertIn("OperationResult", detail)

    def test_revision_omits_other_contracts_through_repair(self):
        """同页同组的详情接口不进入列表修订的核对、生成或纠错提示。"""
        target, detail = self.names[0], self.names[4]
        batch = self.start(target, detail)
        self.process(batch, target)
        self.process(batch, detail)
        self.confirm(self.answer(target, detail))
        text = self.state["technical_planning_inputs"]["contracts"][target]["markdown"]
        line = next(row for row in text.splitlines() if target in row)
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[FEASIBLE, text.replace(target, "错误名称"), line]
        ) as model:
            self.action("contract", target=target, source=self.source, saveDraft=True, feedback="调整接口说明")
        self.assertEqual(model.call_count, 3)
        for call in model.call_args_list:
            prompt = call.args[0]
            self.assertIn("上一版契约", prompt)
            self.assertIn("todo.query0", prompt)
            for other in (detail, "todo.query4", "/api/todos/query4", "已有 API 契约", "同页接口字段参考"):
                self.assertNotIn(other, prompt)

    def test_business_addition_stays_in_revision_draft(self):
        """业务能力说明只用于保存后的提示，不进入正式契约。"""
        target = self.names[0]
        self.process(self.start(target), target)
        self.confirm(self.answer(target))
        from copy import deepcopy

        group = deepcopy(self.state["technical_planning_inputs"]["contracts"][target]["group"])
        group["schemas"]["Result"]["properties"]["price"] = {"type": "integer", "description": "商品价格"}
        revised = render_single_contract(group)
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[FEASIBLE, revised + "\n<!-- 需求增量：商品列表新增价格展示 -->"]
        ) as model:
            row = self.action("contract", target=target, source=self.source, saveDraft=True,
                              feedback="新增价格展示")["entries"][target]
        self.assertEqual(model.call_count, 2)
        self.assertIn("必须在生成前返回 kind=request", model.call_args_list[0].args[0])
        self.assertEqual(row["requirementAddition"], "商品列表新增价格展示")
        self.assertNotIn("需求增量", row["contract"]["markdown"])

    def test_repair_only_current_contract(self):
        """错误接口名只修当前预览，通过校验后仍须用户确认。"""
        target = self.names[0]
        record = self.generate(self.state, self.config, target, self.source, match_only=False,
                               drafts={}, feedback="")["contract"]
        raw = record["markdown"].replace(target, "错误名称")
        line = next(line for line in record["markdown"].splitlines() if target in line)
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, raw, line]
        ) as ai:
            entry = self.action("contract", target=target, source=self.source, saveDraft=True)["entries"][target]
        self.assertEqual(ai.call_count, 3)
        self.assertIn("与清单", ai.call_args.args[0])
        self.assertNotIn(raw, ai.call_args.args[0])
        self.assertEqual(entry["contract"]["markdown"], record["markdown"])
        self.assertEqual(entry["status"], "ready")
        self.assertNotIn(target, read_planning_inputs(self.workspace).get("contracts", {}))

    def test_single_contract_retries_mixed_endpoints(self):
        """同组详情误入列表时重新提交完整单接口稿，仍混入其他接口则拒绝覆盖。"""
        target = self.names[0]
        group = self.generate(self.state, self.config, target, self.source, match_only=False,
                              drafts={}, feedback="")["contract"]["group"]
        clean = render_single_contract(group)
        detail = {**group["endpoints"][0], "name": "商品详情", "id": "todo.detail",
                  "path": "/api/todos/{code}", "response_schema_ref": "Detail",
                  "parameters": [{"name": "code", "in": "path", "required": True, "schema": {"type": "string"}}]}
        mixed = render_single_contract({**group, "endpoints": [*group["endpoints"], detail],
                                        "schemas": {**group["schemas"], "Detail": group["schemas"]["Result"]}})
        args = dict(target=target, source=self.source, saveDraft=True)
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[FEASIBLE, mixed, clean, FEASIBLE, mixed, mixed]
        ) as ai:
            saved = self.action("contract", **args)["entries"][target]
            self.assertEqual(saved["contract"]["markdown"], clean)
            self.assertIn("完整单接口契约", ai.call_args.args[0])
            with self.assertRaisesRegex(ValueError, "包含 2 个接口"):
                self.action("contract", **args, draftId=saved["draftId"])
            self.assertEqual(ai.call_count, 6)
            self.assertEqual(self.action()["entries"][target]["draftId"], saved["draftId"])

    def test_repair_limits_heading_and_broken_section(self):
        """错误标题只替换标题行，列数不齐的表格只替换本节，不能提交整篇。"""
        target = self.names[0]
        text = self.generate(self.state, self.config, target, self.source, match_only=False,
                             drafts={}, feedback="")["contract"]["markdown"]
        prefix, table = text.split("## 数据类型 todo\n")
        broken = prefix + "## 数据类型 todo\n" + table.replace("| --- | --- |", "| --- |", 1)
        wrong = text.replace("## 接口 todo", "## 接口 <todo>")
        args = dict(target=target, source=self.source, saveDraft=True)
        for raw, reply in ((wrong, "## 接口 todo"), (broken, table)):
            with patch("app.agents.main.planner.Settings.from_env"), patch(
                "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, raw, reply]
            ) as ai:
                entry = self.action("contract", **args)["entries"][target]
                self.assertEqual(entry["contract"]["markdown"], text)
                self.assertEqual(ai.call_count, 3)
                args["draftId"] = entry["draftId"]
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[FEASIBLE, wrong, text]
        ) as ai, self.assertRaisesRegex(ValueError, "局部修复未通过"):
            self.action("contract", **args)
        self.assertEqual(ai.call_count, 3)
        self.assertEqual(self.action()["entries"][target]["draftId"], args["draftId"])
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[FEASIBLE, broken, table + "\n| Extra | name | string | 否 | 否 | |"]
        ) as ai, self.assertRaisesRegex(ValueError, "未引用的类型"):
            self.action("contract", **args)
        self.assertEqual(ai.call_count, 3)

    def test_reused_type_in_preview_and_repair(self):
        """重试仍须独立定义类型，字段顺序和普通说明不同不影响合并或原文保存。"""
        a, d = self.names[0], self.names[3]
        texts = {}
        for name in (a, d):
            group = self.generate(self.state, self.config, name, self.source, match_only=False,
                                  drafts={}, feedback="")["contract"]["group"]
            fields = {"description": {"type": "string", "maxLength": 30, "description": name},
                      "tags": {"type": "array", "items": {"type": "string"}, "nullable": True}}
            if name == d:
                fields = dict(reversed(fields.items()))
            group["schemas"]["Result"].update(properties=fields, required=list(fields))
            texts[name] = render_single_contract(group)
        missing = texts[d].split("## 数据类型")[0]
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[FEASIBLE, texts[a], FEASIBLE, missing, texts[d].split("## 数据类型 todo")[1].strip()]
        ) as ai:
            for name in (a, d):
                self.action("contract", target=name, source=self.source, saveDraft=True)
        self.assertEqual(ai.call_count, 5)
        for call in ai.call_args_list[3:]:
            self.assertIn(texts[a][texts[a].index("## 数据类型"):], call.args[0])
        self.assertIn("unknown schema Result", ai.call_args.args[0])
        self.confirm(self.answer(a, d))
        records = self.state["technical_planning_inputs"]["contracts"]
        self.assertEqual({name: record["markdown"] for name, record in records.items()}, texts)
        self.assertEqual(merge_groups(records)[0]["schemas"], records[a]["group"]["schemas"])

    def test_reused_type_rejects_real_conflicts(self):
        """同名业务字段、约束、推断标记和引用都不能被普通说明的比较规则忽略。"""
        a, d = self.names[0], self.names[3]
        records = {n: self.generate(self.state, self.config, n, self.source, match_only=False,
                                    drafts={}, feedback="")["contract"] for n in (a, d)}
        for change in ({"type": "integer"}, {"nullable": True}, {"maxLength": 12}, {"enum": ["a", "b"]},
                       {"default": "a"}, {"format": "date"}, {"description": "【推断生成】展示所需"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "类型 Result"):
                records[d]["group"]["schemas"]["Result"]["properties"]["title"] = {"type": "string", **change}
                merge_groups(records)
        left, right = (records[n]["group"]["schemas"]["Result"] for n in (a, d))
        left["properties"] = {"description": {"type": "array", "items": {"$ref": "Item"}}}
        right["properties"] = {"description": {"type": "array", "items": {"$ref": "Other"}}}
        with self.assertRaisesRegex(ValueError, "类型 Result"):
            merge_groups(records)
        right.update(properties=left["properties"], required=["description"])
        with self.assertRaisesRegex(ValueError, "类型 Result"):
            merge_groups(records)

    def test_cancel_question_removes_only_current_turn(self):
        """取消不影响其他草稿，刷新后可再次生成，旧轮次不能删除新问题。"""
        other, target = self.names[:2]
        batch = self.start(other, target)
        ready = self.process(batch, other)
        question = self.process(batch, target)
        cancel = {"target": target, "mode": "generate", "questionId": question["questionId"]}
        result = self.action("cancelQuestion", **cancel)
        self.assertNotIn(target, result["order"])
        self.assertNotIn(target, self.action()["entries"])
        self.assertEqual(result["entries"][other]["draftId"], ready["draftId"])
        new = self.process(self.start(target), target)
        self.assertNotEqual(question["questionId"], new["questionId"])
        with self.assertRaisesRegex(ValueError, "澄清已变化"):
            self.action("cancelQuestion", **cancel)
        self.assertEqual(self.action()["entries"][target]["questionId"], new["questionId"])

    def test_cancel_match_question_preserves_contract_question(self):
        """同一接口的来源与契约分开暂存，取消匹配问题不清空契约问题。"""
        target = self.names[1]
        original = self.process(self.start(target), target)
        batch = self.start(target, mode="match")
        self.ai.side_effect = [{"question": "请选择可用库存表"}]
        row = self.action("processBatchItem", mode="match", batchId=batch["batchId"], target=target)["entries"][target]
        self.action("cancelQuestion", mode="match", target=target, questionId=row["questionId"])
        self.assertNotIn(target, self.action(mode="match")["entries"])
        self.assertEqual(self.action()["entries"][target], original)

    def test_revision_source_distinguishes_change_from_requirement(self):
        """新增价格缺少来源时保留修改意图，不可冒充已确认需求。"""
        from app.services.planning_contract_questions import Decisions, Review, read_problems

        raw = ('{"conflict":{"kind":"revision_source","question":"如何获取价格？","change":"新增商品价格",'
               '"evidence":"未提供价格字段","proposal":"商品列表展示价格"}}')
        review = Review.model_validate(read_problems(raw, "stamp", "新增商品价格", "", set())["review"])
        self.assertIsNone(review.problems.conflict.requirement)
        history, _ = review.resolve(Decisions(mode="explain", note="使用销售价"), False)
        self.assertIn("新增商品价格", history)
        self.assertIn("使用销售价", history)
        with self.assertRaises(ValueError):
            read_problems(raw.replace('"change"', '"requirement"'), "stamp", "", "", set())

    def test_retry_revision_source_rechecks_same_selection(self):
        """原表补列无需切换选择，同轮重试重新分析并沿用新增字段的意见。"""
        from app.services.planning_contract_questions import read_problems

        target = self.names[0]
        self.process(self.start(target), target)
        self.confirm(self.answer(target))
        previous = read_planning_inputs(self.workspace)
        args = {"target": target, "source": self.source, "saveDraft": True}
        raw = ('{"conflict":{"kind":"revision_source","question":"价格来源？","change":"新增价格",'
               '"evidence":"缺少价格","proposal":"展示价格"}}')
        results = [read_problems(raw, "old", "增加商品价格", "", set()) for _ in range(2)]
        with patch("app.agents.main.planning_contract_feasibility.analyze_feasibility", side_effect=results) as analyze:
            first = self.action("contract", **args, feedback="增加商品价格")["entries"][target]
            second = self.action("contract", **args, reviewId=first["review"]["id"],
                                 decisions={"mode": "supplement"})["entries"][target]
        self.assertNotEqual(first["questionId"], second["questionId"])
        self.assertEqual(analyze.call_args.args[0]["feedback"], "增加商品价格")
        self.assertEqual(read_planning_inputs(self.workspace), previous)

    def test_explain_after_adding_column_reloads_table(self):
        """同表补列后提交说明，重新分析可见新增列和原修改，不复用旧回答。"""
        target = self.names[0]
        self.process(self.start(target), target)
        self.confirm(self.answer(target))
        source = Resource(kind="table", tables=[{"sourceId": "db", "table": "product"}]).model_dump()
        args = {"target": target, "source": source, "saveDraft": True, "replaceSource": True}
        raw = ('{"conflict":{"kind":"revision_source","question":"价格来源？","change":"新增价格",'
               '"evidence":"缺少价格","proposal":"展示价格"}}')
        table = {"kind": "table", "table": "product", "sourceId": "db", "apis": [target]}
        columns = [{"name": "title", "type": "varchar"}]
        updated = columns + [{"name": "sale_price", "type": "decimal"}]
        with patch("app.services.planning_contracts.evidence", side_effect=[
            [{**table, "fields": columns}], [{**table, "fields": updated}]
        ]), patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", return_value=raw
        ) as model:
            first = self.action("contract", **args, feedback="增加商品价格")["entries"][target]
            self.action("contract", **args, reviewId=first["review"]["id"],
                        decisions={"mode": "explain", "note": "已补充售价列"})
        self.assertNotIn("sale_price", str(model.call_args_list[0]))
        for text in ("sale_price", "增加商品价格", "已补充售价列"):
            self.assertIn(text, str(model.call_args))

    def test_cancel_revision_question_preserves_saved_contract(self):
        """修订产生冲突后取消，原来源和正文保持不变，工作区不再有阻塞问题。"""
        target = self.names[0]
        self.process(self.start(target), target)
        self.confirm(self.answer(target))
        previous = read_planning_inputs(self.workspace)
        conflict = ('{"conflict":{"kind":"source","question":"如何获取标题？","requirement":"商品标题",'
                    '"evidence":"未提供可用字段","proposal":"不显示标题"}}')
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", return_value=conflict
        ):
            row = self.action("contract", target=target, source=self.source, saveDraft=True,
                              feedback="修改标题来源")["entries"][target]
        self.assertEqual(row["questionId"], row["review"]["id"])
        self.action("cancelQuestion", mode="generate", target=target, questionId=row["questionId"])
        self.assertNotIn(target, self.action()["entries"])
        self.assertEqual(read_planning_inputs(self.workspace), previous)

    def test_contract_conflict_is_not_a_draft_or_approval(self):
        """业务冲突不能自动保存，选择修订文档也不能当作需求确认。"""
        target = self.names[0]
        args = {"target": target, "source": self.source, "saveDraft": True}
        conflict = ('{"conflict":{"kind":"request","question":"是否移除标题？","requirement":"列表展示标题",'
                    '"evidence":"用户要求移除标题","proposal":"列表不再展示标题",'
                    '"impacts":[{"action":"update","name":"查询商品","pageId":"list","purpose":"取消标题展示"}]}}')
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", return_value=conflict
        ) as model:
            row = self.action("contract", **args, feedback="去掉标题")["entries"][target]
            self.assertEqual(row["problemKind"], "conflict")
            self.assertNotIn("draftId", row)
            key = row["review"]["id"]
            for mode in ("revise", "keep", "infer", "adjust"):
                with self.assertRaises(ValueError):
                    self.action("contract", **args, reviewId=key, decisions={"mode": mode, "note": "忽略标题"})
            self.assertEqual(model.call_count, 1)
            self.state["requirement_spec"] = {"features": [
                {"name": "商品", "description": "展示商品名称", "links": [{"pageId": "list"}]}]}
            with self.assertRaisesRegex(ValueError, "需求或来源结构已变化"):
                self.action("contract", **args, reviewId=key, decisions={"mode": "explain", "note": "保留标题"})

    def test_source_revision_preserves_baseline_until_success(self):
        """换源冲突保留原稿，用户补充后同一次提交更新所有共用页面的来源和契约。"""
        target = self.names[0]
        self.process(self.start(target), target)
        self.confirm(self.answer(target))
        previous = read_planning_inputs(self.workspace)
        source = Resource(kind="compose", rules="按商品名称生成标题").model_dump()
        args = {"target": target, "source": source, "saveDraft": True, "replaceSource": True}
        conflict = ('{"conflict":{"kind":"source","question":"如何获取标题？","requirement":"商品标题",'
                    '"evidence":"未提供可用字段","proposal":"不显示标题"}}')
        body = previous["contracts"][target]["markdown"]
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[conflict, FEASIBLE, body[body.index("## 接口分组"):]]
        ):
            row = self.action("contract", **args)["entries"][target]
            self.assertEqual(read_planning_inputs(self.workspace), previous)
            self.assertTrue(row["replaceSource"])
            self.action("contract", **args, reviewId=row["review"]["id"],
                        decisions={"mode": "explain", "note": "使用商品名称作为标题"})
            self.assertEqual(read_planning_inputs(self.workspace), previous)
            self.confirm(self.answer(target))
        result = read_planning_inputs(self.workspace)
        self.assertEqual(result["sources"][0], source)
        self.assertEqual(result["sources"][-1], source)
        self.assertEqual(result["sources"][1], self.source)

    def test_review_before_contract(self):
        """缺口与疑问同时暂存，授权并答完才允许生成，预览仍需另行确认。"""
        target = self.names[0]
        args = {"target": target, "source": self.source, "saveDraft": True}
        problems = ('{"gaps":[{"requirement":"标题","reason":"没有标题","suggestion":"补充标题来源",'
                    '"fields":["title"]}],"questions":[{"question":"展示语言？","evidence":"未指定语言"}]}')
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", return_value=problems
        ) as ai:
            entry = self.action("contract", **args)["entries"][target]
            self.assertEqual(entry["problemKind"], "gap")
            self.assertNotIn("draftId", entry)
            key = entry["review"]["id"]
            partial = {"mode": "infer", "answers": [[]]}
            self.action("saveAnswers", target=target, reviewId=key, decisions=partial)
            self.assertEqual(self.action()["entries"][target]["review"]["decisions"]["mode"], "infer")
            with self.assertRaises(ValueError):
                self.action("contract", **args, reviewId="expired", decisions=partial)
            with self.assertRaises(ValueError):
                self.action("contract", **args, reviewId=key, decisions=partial)
            with self.assertRaises(ValueError):
                self.action("contract", **args)
            self.assertEqual(ai.call_count, 1)
            group = self.generate(self.state, self.config, target, self.source, match_only=False,
                                  drafts={}, feedback="")["contract"]["group"]
            group["schemas"]["Result"]["properties"]["title"]["description"] = "标题【推断生成】缺少标题来源"
            body = render_single_contract(group)
            ai.side_effect = [FEASIBLE, body[body.index("## 接口分组"):]]
            ready = self.action("contract", **args, reviewId=key, decisions={"mode": "infer", "answers": [["中文"]]})
            self.assertEqual(ready["entries"][target]["status"], "ready")
            self.assertNotIn(target, self.state["technical_planning_inputs"].get("contracts", {}))
            self.confirm(self.answer(target))
            self.assertIn("【推断生成】", self.state["technical_planning_inputs"]["contracts"][target]["markdown"])

    def test_resume_and_partial_confirmation(self):
        """跨页去重、问题和失败继续、重启只补剩余、选择性确认和最后一步独立推进。"""
        a, b, c, d, e = self.names
        batch = self.start(e, c, a, d, b, a)
        self.assertEqual(batch["order"], self.names)
        self.assertEqual(self.action(), batch)
        with self.assertRaisesRegex(ValueError, "顺序"):
            self.process(batch, b)
        self.ai.assert_not_called()
        for name, status in zip([a, b, c], ["ready", "question", "failed"], strict=True):
            self.assertEqual(self.process(batch, name)["status"], status)
        self.assertEqual(self.process(batch, a)["status"], "ready")
        self.assertEqual(self.ai.call_count, 3)
        with batch_store(self.state, write=True) as cached:
            cached.entries[d].status = "running"
            cached.entries[d].execution = "exited-process"
        restored = self.action()
        self.assertEqual(restored["entries"][d]["status"], "interrupted")
        self.assertEqual(restored["entries"][e]["status"], "queued")
        self.assertEqual(self.ai.call_count, 3)
        self.process(restored, d)
        self.process(restored, e)
        self.assertEqual(self.ai.call_count, 5)
        self.assertFalse((self.plans / "contracts").exists())
        self.assertFalse(read_planning_inputs(self.workspace)["contracts"])
        self.confirm(self.answer(a, d))
        data = self.state["technical_planning_inputs"]
        self.assertEqual(set(data["contracts"]), {a, d})
        self.assertEqual(data["sources"], [self.source] * 6)
        files = {f.name for f in (self.plans / "contracts").iterdir()}
        self.assertEqual(files, {f"todo.query{i}.{ext}" for i in (0, 3) for ext in ("md", "json")})
        remaining = self.action()
        self.assertEqual(remaining["order"], self.names)
        self.assertEqual(set(remaining["entries"]), {b, c, e})
        self.assertEqual(remaining["entries"][b]["question"], "缺少可用库存字段。")
        self.assertEqual(remaining["entries"][c]["error"], "契约格式不正确。")
        for name in (b, c):
            self.action("retryBatchItem", target=name, feedback="来源已补齐")
        self.confirm(self.answer(e))
        self.confirm(self.answer(b, c))
        self.assertFalse(self.cache.exists())
        self.assertEqual(set(read_planning_inputs(self.workspace)["contracts"]), set(self.names))
        receipt = commit_planning_confirmation(self.state, {"step": 3, "sources": [self.source] * 6, "usage": ""})
        self.assertFalse(receipt["stayOnStep"])
        # 未改来源可以直接汇总，变更共用接口后仅该接口需要重做。
        self.state["technical_planning_inputs"] = read_planning_inputs(self.workspace)
        commit_planning_confirmation(self.state, {"step": 4})
        changed = {**self.source, "rules": "按名称返回展示标题。"}
        commit_planning_confirmation(self.state, {"step": 3, "sources": [changed, *([self.source] * 4), changed], "usage": ""})
        self.state["technical_planning_inputs"] = read_planning_inputs(self.workspace)
        self.assertEqual(self.state["technical_planning_inputs"]["sources"][0], changed)
        self.assertEqual(set(self.state["technical_planning_inputs"]["contracts"]), set(self.names[1:]))
        with self.assertRaisesRegex(ValueError, "尚未确认"):
            commit_planning_confirmation(self.state, {"step": 4})

    def test_match_queue_resume_and_retry(self):
        """匹配失败和追问分别保留，恢复队列后仅重试失败项，不触发契约生成。"""
        a, b, c = self.names[:3]
        batch = self.start(a, b, c, a, mode="match")
        self.assertEqual(batch["order"], [a, b, c])
        self.ai.side_effect = [ValueError("匹配失败"), {"question": "需要补充字段"},
                               {"source": self.source}, {"source": self.source}]
        for name in batch["order"]:
            self.action("processBatchItem", mode="match", batchId=batch["batchId"], target=name)
        entries = self.action(mode="match")["entries"]
        self.assertEqual([entries[n]["status"] for n in (a, b, c)], ["failed", "question", "matched"])
        retried = self.action("retryBatchItem", mode="match", target=a)
        self.assertEqual(retried["entries"][a]["status"], "matched")
        self.assertEqual(retried["entries"][b]["question"], "需要补充字段")
        self.assertTrue(all(call.kwargs["match_only"] for call in self.ai.call_args_list))
        self.assertFalse(self.action()["order"])

    def test_single_source_recommendation_and_followup_generation(self):
        """来源推荐仅处理单个接口，批量生成沿用已推荐的来源。"""
        a, b, _, d, _ = self.names
        pending = self.start(a)
        batch = self.action("recommendSource", target=b)
        self.assertEqual(batch["order"], [])
        self.assertEqual(batch["entries"][b]["status"], "matched")
        generation = self.action()
        self.assertEqual(generation["batchId"], pending["batchId"])
        self.assertEqual(generation["entries"][a]["status"], "queued")
        batch = self.start(b, a)
        self.assertEqual(batch["order"], [a, b])
        self.process(batch, a)
        self.confirm(self.answer(a))
        self.process(batch, b)
        self.assertEqual(self.ai.call_args.args[3], self.source)
        self.assertEqual(self.start(a, d)["order"], [d])

    def test_revise_matched_source(self):
        """追问保留已确认来源，修订成功后仅当前接口需要按新版本确认。"""
        name = self.names[0]
        entry = self.action("recommendSource", target=name)["entries"][name]
        approval = {"target": name, "matchId": entry["matchId"], "source": self.source}
        approved = self.action("confirmSources", approvals=[approval])["entries"][name]
        request = {**approval, "matchId": approved["matchId"], "feedback": "修改标题显示方式"}
        self.ai.side_effect = [{"question": "如何计算标题？"}, {"source": {**self.source, "rules": "按编号生成标题"}}]
        with self.assertRaisesRegex(ValueError, "如何计算标题"):
            self.action("reviseSource", **request)
        self.assertEqual(self.action(mode="match")["entries"][name], approved)
        updated = self.action("reviseSource", **request)["entries"][name]
        self.assertNotEqual(updated["matchId"], approved["matchId"])
        self.assertFalse(updated.get("sourceConfirmed"))
        with self.assertRaisesRegex(ValueError, "来源已变化"):
            self.action("reviseSource", **request)
        self.action("confirmSources", approvals=[{**approval, "matchId": updated["matchId"], "source": updated["source"]}])

    def test_confirm_matched_sources_together(self):
        """批量确认必须引用当前推荐版本，规则改动后不能直接提交第三步。"""
        a, b = self.names[:2]
        batch = self.start(a, b, mode="match")
        for name in (a, b):
            self.action("processBatchItem", target=name, mode="match", batchId=batch["batchId"])
        entries = self.action(mode="match")["entries"]
        approvals = [{"target": name, "matchId": entries[name]["matchId"], "source": self.source} for name in (a, b)]
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.action("confirmSources", approvals=[approvals[0], {**approvals[1], "matchId": "stale"}])
        self.assertFalse(self.action(mode="match")["entries"][a].get("sourceConfirmed"))
        approved = self.action("confirmSources", approvals=approvals)
        self.assertTrue(all(approved["entries"][name]["sourceConfirmed"] for name in (a, b)))
        edited = {**self.source, "rules": "调整展示标题"}
        with self.assertRaisesRegex(ValueError, "请先确认"):
            commit_planning_confirmation(self.state, {"step": 3, "sources": [edited, *([self.source] * 4), edited]})

    def test_recommend_source_while_editing_confirmed_contract(self):
        """清空已确认来源后，单项推荐仍需按版本确认。"""
        name = self.names[0]
        self.process(self.start(name), name)
        self.confirm(self.answer(name))
        before = read_planning_inputs(self.workspace)
        choice = Resource(kind="table").model_dump()
        batch = self.action("recommendSource", target=name, source=choice)
        restored = self.action(mode="match")
        self.assertEqual(restored["batchId"], batch["batchId"])
        self.assertEqual(restored["order"], [])
        entry = restored["entries"][name]
        self.assertEqual(entry["status"], "matched")
        self.assertTrue(entry["revision"])
        self.assertEqual(self.ai.call_args.args[3], choice)
        self.assertEqual(read_planning_inputs(self.workspace), before)
        confirmation = {"step": 3, "sources": before["sources"], "usage": ""}
        with self.assertRaisesRegex(ValueError, "请先确认"):
            commit_planning_confirmation(self.state, confirmation)
        approval = {"target": name, "matchId": entry["matchId"], "source": self.source}
        self.action("confirmSources", approvals=[approval])
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.action("confirmSources", approvals=[approval])
        commit_planning_confirmation(self.state, confirmation)
        self.assertNotIn(name, self.action(mode="match")["entries"])
        self.assertEqual(read_planning_inputs(self.workspace), before)

    def test_stale_preview_or_write_error_never_partially_commits(self):
        """草稿被修订或清单写入失败时不发布部分文件，所有预览仍能恢复。"""
        a, _, _, d, _ = self.names
        batch = self.start(a, d)
        for name in (a, d):
            self.process(batch, name)
        stale = self.answer(a, d)
        previous = self.action()["entries"][a]
        with patch("app.services.planning_contract_batches.preview", side_effect=ValueError("输出无效")):
            with self.assertRaisesRegex(ValueError, "输出无效"):
                self.action("contract", target=a, source=self.source, saveDraft=True, draftId=previous["draftId"])
        self.assertEqual(self.action()["entries"][a], previous)
        with patch("app.services.planning_contract_batches.preview", return_value=previous):
            self.action("contract", target=a, source=self.source, saveDraft=True, draftId=previous["draftId"])
            with self.assertRaisesRegex(ValueError, "契约版本已更新"):
                self.action("contract", target=a, source=self.source, saveDraft=True, draftId=previous["draftId"])
        with self.assertRaisesRegex(ValueError, "契约版本已变化"):
            self.confirm(stale)
        from app.workspace.prd_documents import _replace

        def fail_manifest(path, content):
            """模拟 Windows 文件占用导致最后一次替换失败。"""
            if path.name == "planning-inputs.json":
                raise PermissionError("文件被占用")
            _replace(path, content)

        answer = self.answer(a, d)
        with patch("app.workspace.planning_input_documents._replace", side_effect=fail_manifest):
            with self.assertRaises(PermissionError):
                self.confirm(answer)
        self.assertFalse(read_planning_inputs(self.workspace)["contracts"])
        self.assertFalse(list((self.plans / "contracts").iterdir()))
        self.assertEqual(answer, self.answer(a, d))
        with batch_store(self.state, write=True) as cached:
            cached.entries[d].contract["fingerprint"] = "changed"
        with self.assertRaisesRegex(ValueError, d):
            self.confirm(answer)
        self.assertFalse(read_planning_inputs(self.workspace)["contracts"])

    def test_conflicting_routes_leave_all_previews_for_review(self):
        """同批跨接口路由冲突时整批退回，用户仍可单独选择无冲突的契约。"""
        a, _, _, d, _ = self.names
        batch = self.start(a, d)
        self.process(batch, a)
        self.process(batch, d)
        with batch_store(self.state, write=True) as cached:
            contract = cached.entries[d].contract
            contract["markdown"] = contract["markdown"].replace("/api/todos/query3", "/api/todos/query0")
            contract["group"] = parse_contract_markdown(contract["markdown"], d, False)["group"]
        with self.assertRaisesRegex(ValueError, "路由重复"):
            self.confirm(self.answer(a, d))
        self.assertFalse(read_planning_inputs(self.workspace)["contracts"])
        self.confirm(self.answer(a))
        self.assertEqual(self.action()["entries"][d]["status"], "ready")

    def test_running_thread_and_inventory_isolation(self):
        """其他线程不能读到缓存，仍在执行时不可重复派发，改动用途只影响当前行。"""
        a, b, _, d, _ = self.names
        batch = self.start(a, b)
        self.assertNotIn(d, batch["order"])
        with execution_id() as token:
            with batch_store(self.state, write=True) as cached:
                cached.entries[a].status = "running"
                cached.entries[a].execution = token
            self.assertEqual(self.process(batch, a)["status"], "running")
            with self.assertRaisesRegex(ValueError, "正在生成"):
                self.start(d)
            self.ai.assert_not_called()
        self.process(batch, a)
        self.state["active_thread_id"] = "separate"
        self.assertFalse(self.action()["entries"])
        self.state["active_thread_id"] = "plan"
        self.state["technical_planning_inputs"]["items"][0]["purpose"] = "实时查询"
        rows = self.action()["entries"]
        self.assertEqual(rows[a]["status"], "question")
        self.assertNotIn("draftId", rows[a])
        self.assertEqual(rows[b]["status"], "queued")

    def test_reject_cache_junction_and_preserve_previous_write(self):
        """模拟 Windows 目录联接和原子替换失败，不能跳出工作区或抹掉旧结果。"""
        batch = self.start(self.names[0])

        def junction(path):
            """在没有原生目录联接的系统上同样覆盖拒绝分支。"""
            return path.name == "cache"

        with patch.object(Path, "is_junction", new=junction, create=True):
            with self.assertRaisesRegex(ValueError, "链接"):
                self.action()
        with patch("app.workspace.planning_contract_drafts._replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.start(self.names[-1])
        self.assertEqual(self.action(), batch)

    def test_frontend_only_skips_missing_error_definition_gap_while_fullstack_keeps_it(self):
        """纯前端模式下外部 API 未提供错误信息定义不阻断生成，前后端模式保持原检测逻辑。"""
        from app.agents.main.planning_contract_prompt import contract_prompt
        from app.services.data_sources import mutate_catalog
        from app.services.planning_contracts import preview

        base_ctx = {
            "target": "获取随机数",
            "kind": "external",
            "items": [{"pageId": "list", "name": "获取随机数", "purpose": "获取随机数，失败时返回错误信息"}],
            "pages": [{"pageId": "list", "name": "随机数页面"}],
            "resources": [],
            "directory": [],
            "feedback": "",
            "history": "",
            "inferred": set(),
        }
        fe_prompt = contract_prompt(base_ctx, "", frontend_only=True)
        fs_prompt = contract_prompt(base_ctx, "", frontend_only=False)
        self.assertIn("未提供错误响应结构", fe_prompt)
        self.assertNotIn("未提供错误响应结构", fs_prompt)

        mutate_catalog(
            self.workspace,
            action="create",
            source={
                "type": "external_api",
                "id": "ext-rand",
                "name": "随机数",
                "baseUrl": "http://127.0.0.1:9000",
                "directories": [
                    {
                        "id": "dir-default",
                        "name": "默认目录",
                        "operations": [
                            {
                                "id": "op-rand",
                                "name": "返回随机数",
                                "method": "GET",
                                "path": "/randnum",
                                "responseSample": {"number": 1},
                            }
                        ],
                    }
                ],
            },
        )
        ext_source = {
            "kind": "external",
            "sourceId": "ext-rand",
            "directoryId": "dir-default",
            "operationId": "op-rand",
        }
        fe_inputs = {
            "pages": [{"pageId": "list", "name": "随机数页面"}],
            "items": [{"pageId": "list", "name": "获取随机数", "purpose": "获取随机数；失败时返回错误信息", "requiresLogin": False}],
            "sources": [ext_source],
            "contracts": {},
            "frontendOnly": True,
            "backendSourceId": "ext-rand",
        }
        fe_state = {**self.state, "technical_planning_inputs": fe_inputs}
        fe_config = {
            "configRevision": 1,
            "auth": {"enable": False},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "engineering": {"type": "frontend", "backendSourceId": "ext-rand", "backendUrl": "http://127.0.0.1:9000"},
        }
        request = TechnicalPlanningConfigurationAction(
            workspaceRoot=self.workspace,
            applicationId="app",
            gateId="gate",
            action="contract",
            target="获取随机数",
            source=ext_source,
        )
        error_only_gap = (
            '{"gaps":[{"requirement":"失败时返回错误信息",'
            '"reason":"上游 GET /randnum 仅给出成功响应字段 number，未提供任何错误响应结构、HTTP 状态码或业务错误码定义",'
            '"suggestion":"补充上游接口的错误响应结构及业务错误码清单","fields":[]}]}'
        )
        valid_markdown = (
            "## 接口分组\n"
            "| 标识 | 名称 | 路径前缀 |\n"
            "| --- | --- | --- |\n"
            "| randnum | 随机数 | /randnum |\n\n"
            "## 接口 randnum\n"
            "| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 错误码 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| randnum.getRandnum | 获取随机数 | GET | /randnum |  | RandnumResponse |  | 获取随机数 |\n\n"
            "## 数据类型 randnum\n"
            "| 所属对象 | 字段 | 类型 | 必填 | 可空 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| RandnumResponse | number | number | 否 | 否 | 随机数 |\n"
        )
        # 纯前端模式：若模型首轮误报纯错误信息缺口，重新核对通过后再生成契约。
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[error_only_gap, FEASIBLE, valid_markdown],
        ) as ai:
            result = preview(fe_state, request, fe_config)
            self.assertEqual(ai.call_count, 3)
            self.assertIn("contract", result)
            self.assertEqual(result["contract"]["group"]["endpoints"][0]["error_codes"], [])

        # 分析修正后仍误报错误定义时，禁止生成契约，不能额外发起第三次调用。
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=["无效契约", error_only_gap]
        ) as ai:
            with self.assertRaisesRegex(ValueError, "不要求上游提供错误定义"):
                preview(fe_state, request, fe_config)
            self.assertEqual(ai.call_count, 2)

        # 前后端模式：保持原检测逻辑，遇到该缺口仍返回来源不足。
        fs_config = {
            "configRevision": 1,
            "auth": {"enable": False},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []},
        }
        fs_state = {**self.state, "technical_planning_inputs": {**fe_inputs, "frontendOnly": False, "backendSourceId": ""}}
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            return_value=error_only_gap,
        ) as ai:
            result = preview(fs_state, request, fs_config)
            self.assertEqual(ai.call_count, 1)
            self.assertEqual(result["question"], "来源不足")

    def test_frontend_only_normalizes_root_base_path_to_avoid_group_conflict(self):
        """纯前端单段外部 API 若输出根路径 /，自动归一化为一级路径段并与已有 / 分组不冲突。"""
        from app.agents.main.planning_contract_prompt import contract_prompt
        from app.services.data_sources import mutate_catalog
        from app.services.planning_contracts import parse_contract_markdown, preview

        base_ctx = {
            "target": "获取随机数",
            "kind": "external",
            "items": [{"pageId": "list", "name": "获取随机数", "purpose": "获取随机数"}],
            "pages": [{"pageId": "list", "name": "随机数页"}],
            "resources": [],
            "directory": [],
            "feedback": "",
            "history": "",
            "inferred": set(),
        }
        fe_prompt = contract_prompt(base_ctx, "", frontend_only=True)
        self.assertIn("严禁填写根路径 /", fe_prompt)

        mutate_catalog(
            self.workspace,
            action="create",
            source={
                "type": "external_api",
                "id": "ext-multi",
                "name": "后端",
                "baseUrl": "http://127.0.0.1:9000",
                "directories": [
                    {
                        "id": "dir-default",
                        "name": "默认目录",
                        "operations": [
                            {
                                "id": "op-time",
                                "name": "获取系统时间",
                                "method": "GET",
                                "path": "/time",
                                "responseSample": {"time": "2026-12-23"},
                            },
                            {
                                "id": "op-rand",
                                "name": "获取随机数",
                                "method": "GET",
                                "path": "/randnum",
                                "responseSample": {"number": 1},
                            },
                        ],
                    }
                ],
            },
        )
        time_source = {
            "kind": "external", "sourceId": "ext-multi", "directoryId": "dir-default", "operationId": "op-time",
        }
        rand_source = {
            "kind": "external", "sourceId": "ext-multi", "directoryId": "dir-default", "operationId": "op-rand",
        }
        existing_time_md = (
            "## 接口分组\n| 标识 | 名称 | 路径前缀 |\n| --- | --- | --- |\n| time | 系统时间 | / |\n\n"
            "## 接口 time\n| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 错误码 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| time.getTime | 获取系统时间 | GET | /time |  | TimeResp |  | 获取系统时间 |\n\n"
            "## 数据类型 time\n| 所属对象 | 字段 | 类型 | 必填 | 可空 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- |\n| TimeResp | time | string | 否 | 否 | 时间 |\n"
        )
        existing_time = parse_contract_markdown(existing_time_md, "获取系统时间", False)
        fe_inputs = {
            "pages": [{"pageId": "list", "name": "随机数页"}],
            "items": [
                {"pageId": "list", "name": "获取系统时间", "purpose": "获取系统时间", "requiresLogin": False},
                {"pageId": "list", "name": "获取随机数", "purpose": "获取随机数", "requiresLogin": False},
            ],
            "sources": [time_source, rand_source],
            "contracts": {"获取系统时间": existing_time},
            "frontendOnly": True,
            "backendSourceId": "ext-multi",
        }
        fe_state = {**self.state, "technical_planning_inputs": fe_inputs}
        fe_config = {
            "configRevision": 1,
            "auth": {"enable": False},
            "authorization": {"enabled": False, "initialAdministratorSubjects": []},
            "engineering": {"type": "frontend", "backendSourceId": "ext-multi", "backendUrl": "http://127.0.0.1:9000"},
        }
        request = TechnicalPlanningConfigurationAction(
            workspaceRoot=self.workspace,
            applicationId="app",
            gateId="gate",
            action="contract",
            target="获取随机数",
            source=rand_source,
        )
        root_base_path_md = (
            "## 接口分组\n| 标识 | 名称 | 路径前缀 |\n| --- | --- | --- |\n| randnum | 随机数 | / |\n\n"
            "## 接口 randnum\n| 接口 | 名称 | 方法 | 路径 | 请求体 | 响应体 | 错误码 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
            "| randnum.getRandnum | 获取随机数 | GET | /randnum |  | RandResp |  | 获取随机数 |\n\n"
            "## 数据类型 randnum\n| 所属对象 | 字段 | 类型 | 必填 | 可空 | 说明 |\n"
            "| --- | --- | --- | --- | --- | --- |\n| RandResp | number | number | 否 | 否 | 随机数 |\n"
        )
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[FEASIBLE, root_base_path_md],
        ):
            result = preview(fe_state, request, fe_config)
        self.assertIn("contract", result)
        self.assertEqual(result["contract"]["group"]["base_path"], "/randnum")
        self.assertIn("| /randnum |", result["contract"]["markdown"])
        # 验证回读重编 Markdown 与索引完全一致。
        recompiled = parse_contract_markdown(result["contract"]["markdown"], "获取随机数", False)
        self.assertEqual(recompiled["group"], result["contract"]["group"])

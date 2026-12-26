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
from app.services.technical_planning_inputs import Resource, commit_planning_confirmation
from app.workspace.planning_contract_drafts import batch_store, execution_id
from app.workspace.planning_input_documents import read_planning_inputs, save_planning_inputs
from app.workspace.technical_plan_source import render_single_contract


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
        _, _, record["fingerprint"] = scope(state["technical_planning_inputs"], target, ref, self.workspace)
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

    def test_repair_only_current_contract(self):
        """错误接口名只修当前预览，通过校验后仍须用户确认。"""
        target = self.names[0]
        record = self.generate(self.state, self.config, target, self.source, match_only=False,
                               drafts={}, feedback="")["contract"]
        raw = record["markdown"].replace(target, "错误名称")
        line = next(line for line in record["markdown"].splitlines() if target in line)
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[raw, line]
        ) as ai:
            entry = self.action("contract", target=target, source=self.source, saveDraft=True)["entries"][target]
        self.assertEqual(ai.call_count, 2)
        self.assertIn("与清单", ai.call_args.args[0])
        self.assertNotIn(raw, ai.call_args.args[0])
        self.assertEqual(entry["contract"]["markdown"], record["markdown"])
        self.assertEqual(entry["status"], "ready")
        self.assertNotIn(target, read_planning_inputs(self.workspace).get("contracts", {}))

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
                "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[raw, reply]
            ) as ai:
                entry = self.action("contract", **args)["entries"][target]
                self.assertEqual(entry["contract"]["markdown"], text)
                self.assertEqual(ai.call_count, 2)
                args["draftId"] = entry["draftId"]
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=[wrong, text]
        ) as ai, self.assertRaisesRegex(ValueError, "局部修复未通过"):
            self.action("contract", **args)
        self.assertEqual(ai.call_count, 2)
        self.assertEqual(self.action()["entries"][target]["draftId"], args["draftId"])
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[broken, table + "\n| Extra | name | string | 否 | 否 | |"]
        ) as ai, self.assertRaisesRegex(ValueError, "未引用的类型"):
            self.action("contract", **args)
        self.assertEqual(ai.call_count, 2)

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
            side_effect=[texts[a], missing, texts[d].split("## 数据类型 todo")[1].strip()]
        ) as ai:
            for name in (a, d):
                self.action("contract", target=name, source=self.source, saveDraft=True)
        self.assertEqual(ai.call_count, 3)
        for call in ai.call_args_list[1:]:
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
            ai.return_value = body[body.index("## 接口分组"):]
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
            with self.assertRaisesRegex(ValueError, "草稿已更新"):
                self.action("contract", target=a, source=self.source, saveDraft=True, draftId=previous["draftId"])
        with self.assertRaisesRegex(ValueError, "草稿已变化"):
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
        from app.services.planning_contract_questions import review_prompt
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
        fe_prompt = contract_prompt(base_ctx, "", review_prompt(True), frontend_only=True)
        fs_prompt = contract_prompt(base_ctx, "", review_prompt(False), frontend_only=False)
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
        # 纯前端模式：若模型首轮误报纯错误信息缺口，自动补发一次直出指令并返回有效契约。
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model",
            side_effect=[error_only_gap, valid_markdown],
        ) as ai:
            result = preview(fe_state, request, fe_config)
            self.assertEqual(ai.call_count, 2)
            self.assertIn("contract", result)
            self.assertEqual(result["contract"]["group"]["endpoints"][0]["error_codes"], [])

        # 修正格式后若又遇到该缺口，交回原问题流程，不能额外发起第三次调用。
        with patch("app.agents.main.planner.Settings.from_env"), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=["无效契约", error_only_gap]
        ) as ai:
            self.assertEqual(preview(fe_state, request, fe_config)["question"], "来源不足")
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
        from app.services.planning_contract_questions import review_prompt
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
        fe_prompt = contract_prompt(base_ctx, "", review_prompt(True), frontend_only=True)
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
            return_value=root_base_path_md,
        ):
            result = preview(fe_state, request, fe_config)
        self.assertIn("contract", result)
        self.assertEqual(result["contract"]["group"]["base_path"], "/randnum")
        self.assertIn("| /randnum |", result["contract"]["markdown"])
        # 验证回读重编 Markdown 与索引完全一致。
        recompiled = parse_contract_markdown(result["contract"]["markdown"], "获取随机数", False)
        self.assertEqual(recompiled["group"], result["contract"]["group"])

"""第三步的批量生成、工作区恢复与用户确认。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.branding import WORKSPACE_ARTIFACT_DIR
from app.protocols.technical_planning_configuration import ContractBatchAction, TechnicalPlanningConfigurationAction
from app.services.application_config.repository import ApplicationConfigRepository
from app.services.planning_contract_batches import batch_action
from app.services.planning_contracts import parse_contract_markdown, scope
from app.services.technical_planning_configuration import validate_step_confirmation
from app.services.technical_planning_inputs import Resource, commit_planning_confirmation
from app.workspace.planning_contract_drafts import batch_store, execution_id
from app.workspace.planning_input_documents import read_planning_inputs, save_planning_inputs
from app.workspace.technical_plan_source import render_single_contract


class ContractBatchTests(TestCase):
    """用真实规划清单、Markdown 编译器与文件写入逻辑检查第三步，隔离模型和网络。"""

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
            "items": items,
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
        return {"step": 3, "usage": "", "selections": [
            {"target": name, "draftId": rows[name]["draftId"]} for name in names
        ]}

    def confirm(self, answer):
        """预检必须只读，写入完成后读取和下一个步骤门相同的工作区输入。"""
        before = self.cache.read_bytes()
        validate_step_confirmation(self.state, 3, {"technicalPlanningStep": answer})
        self.assertEqual(self.cache.read_bytes(), before)
        receipt = commit_planning_confirmation(self.state, answer)
        self.assertTrue(receipt["stayOnStep"])
        self.state["technical_planning_inputs"] = read_planning_inputs(self.workspace)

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
        self.assertEqual(data["sources"], [self.source, None, None, self.source, None, self.source])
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

    def test_single_source_recommendation_and_followup_generation(self):
        """来源推荐仅处理单个接口，批量生成沿用已推荐的来源。"""
        a, b, _, d, _ = self.names
        pending = self.start(a)
        batch = self.action("recommendSource", target=b)
        self.assertEqual(batch["order"], [a])
        self.assertEqual(batch["batchId"], pending["batchId"])
        self.assertEqual(batch["entries"][a]["status"], "queued")
        self.assertEqual(batch["entries"][b]["status"], "matched")
        batch = self.start(b, a)
        self.assertEqual(batch["order"], [a, b])
        self.process(batch, a)
        self.confirm(self.answer(a))
        self.process(batch, b)
        self.assertEqual(self.ai.call_args.args[3], self.source)
        self.assertEqual(self.start(a, d)["order"], [d])

    def test_recommend_source_while_editing_confirmed_contract(self):
        """清空已确认来源后，单项推荐创建修订且可取消。"""
        name = self.names[0]
        self.process(self.start(name), name)
        self.confirm(self.answer(name))
        before = read_planning_inputs(self.workspace)
        choice = Resource(kind="table").model_dump()
        batch = self.action("recommendSource", target=name, source=choice)
        restored = self.action()
        self.assertEqual(restored["batchId"], batch["batchId"])
        self.assertEqual(restored["order"], [])
        entry = restored["entries"][name]
        self.assertEqual(entry["status"], "matched")
        self.assertTrue(entry["revision"])
        self.assertEqual(self.ai.call_args.args[3], choice)
        self.assertEqual(read_planning_inputs(self.workspace), before)
        result = self.action("discardRevision", target=name)
        self.assertNotIn(name, result["entries"])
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

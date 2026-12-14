"""从生产 AG-UI Graph 验证分段生成仍提交单份文档并停在原确认门。"""

from copy import deepcopy
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from app.graph.application_planning_workflow import application_planning_graph_for_request
from app.graph.nodes.application_technical_planning import technical_planning_generate
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.technical_planning_retry import prepare_technical_planning_retry
from app.services.technical_plan_merger import strip_change_status
from app.services.technical_plan_fragments import TechnicalPlanFragmentStore
from app.services.api_design import api_design_readiness
from app.services.page_implementation_contract import materialize_technical_plan_runtime
from app.workspace.technical_plan_documents import read_technical
from app.workspace.plan_documents import (
    commit_technical_plan_document, technical_plan_json_path, technical_plan_draft_json_path,
)
from app.workspace.product_plan_documents import write_confirmed_product_plan_documents
from tests.test_technical_plan_modular_generation import fragment_outputs, catalog_bindings
from tests.technical_plan_catalog_fixture import catalog_responses
from tests.technical_plan_markdown_fixture import model_text
from tests.test_technical_planning_recovery_journey import TechnicalPlanningRecoveryJourneyHarness


class TechnicalPlanModularWorkflowTests(IsolatedAsyncioTestCase):
    """仅替换外部模型响应，保留真实编译、校验、落盘、checkpoint 和确认生命周期。"""

    async def asyncSetUp(self):
        """创建正式上游均已确认的隔离应用。"""

        self.h = TechnicalPlanningRecoveryJourneyHarness()
        await self.h.initialize_graph()
        plan = self.h.candidate
        specs = []
        for contract in plan["api_contracts"]:
            endpoint_ids = {item["id"] for item in contract["endpoints"]}
            specs.append({
                **{key: deepcopy(contract[key]) for key in ("id", "name", "entity_ids", "base_path")},
                "page_ids": [page["pageId"] for page in plan["pages"] if any(
                    dependency["endpoint_id"] in endpoint_ids
                    for dependency in page["references"]["endpoint_dependencies"]
                )],
                "endpoints": [{key: deepcopy(endpoint[key]) for key in ("id", "name", "method", "path", "summary")}
                    for endpoint in contract["endpoints"]],
            })
        self.catalog = {"entities": [
            {key: deepcopy(entity[key]) for key in ("id", "name", "description", "fields")}
            for entity in plan["entities"]
        ], "contracts": specs, "action_bindings": catalog_bindings(plan["pages"])}
        self.outputs = fragment_outputs(self.catalog, plan["api_contracts"], plan["pages"])
        self.catalog_count = len(catalog_responses(self.catalog))

    async def asyncTearDown(self):
        """关闭工作区 checkpoint，随后释放隔离文件。"""

        await close_workflow_checkpointer_for_workspace(workspace=str(self.h.workspace), project_id=self.h.project_id)
        self.h.close()

    async def _run(self, outputs):
        """从原 AG-UI 工作流运行入口执行拆分生成，并投递真实 token 回调。"""

        responses = iter(outputs)

        def invoke(prompt, *, settings, on_token=None, thinking_enabled=False):
            """将受控响应送入真实分段解析，并沿原 token 回调投射进度。"""

            response = next(responses)
            if isinstance(response, Exception):
                raise response
            if on_token:
                on_token(response)
            return response

        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=invoke,
        ) as model:
            frames = [frame async for frame in build_workflow_ag_ui_stream(
                graph=self.h.graph,
                payload={"threadId": self.h.thread_id, "runId": self.h.source_run_id,
                    "request": self.h.request, "resume_from": "technical_planning_begin",
                    "forwardedProps": {"workspaceRoot": str(self.h.workspace), "workflowScope": "application_planning"}},
            )]
        snapshot = await self.h.graph.aget_state({"configurable": {"thread_id": self.h.thread_id}})
        return snapshot, frames, model.call_count

    async def test_assembled_plan_writes_json_and_stops_at_original_confirmation(self):
        """首版拆分后完整校验通过，仍只有单份待确认计划且没有自动进入模板或开发。"""

        config_path = self.h.workspace / ".devagentstudio/application.json"
        config_before = config_path.read_bytes()
        snapshot, frames, count = await self._run(self.outputs)
        self.assertEqual(count, len(self.outputs))
        self.assertEqual(snapshot.next, ("technical_planning_review",), "\n".join(frames))
        self.assertTrue(any(task.interrupts for task in snapshot.tasks))
        plan = strip_change_status(snapshot.values["technical_plan"])
        self.assertEqual(plan["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(plan["api_contracts"], self.h.candidate["api_contracts"])
        self.assertEqual(plan["pages"], self.h.candidate["pages"])
        self.assertEqual(snapshot.values["technical_plan_generation_input_sha256"], "")
        self.assertFalse(TechnicalPlanFragmentStore(self.h.workspace).path.exists())
        self.assertTrue(technical_plan_draft_json_path(snapshot.values).is_file())
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())
        self.assertEqual(read_technical(technical_plan_draft_json_path(snapshot.values)).plan, plan)
        self.assertEqual(config_path.read_bytes(), config_before)
        self.assertTrue(any('"RUN_FINISHED"' in frame for frame in frames))
        self.assertFalse(any('"RUN_ERROR"' in frame for frame in frames))
        self.assertFalse(any("technical_plan_generation_input_sha256" in frame for frame in frames))

    async def test_upstream_page_replacement_retry_ignores_old_technical_draft(self):
        """删页重用路由后，内置重试按当前产品页生成，并等待新的技术确认。"""

        state = {"workspace": str(self.h.workspace)}
        active = self.h.product_plan["pages"][0]
        old_id = "previous_page"
        self.h.product_plan["pages"].append({**active, "pageId": old_id, "_change_status": "deleted"})
        write_confirmed_product_plan_documents(state, self.h.product_plan)
        old_plan = {**deepcopy(self.h.candidate), "pages": [{"pageId": old_id, "references": {}}]}
        commit_technical_plan_document(state, {**old_plan, "confirmation_status": "confirmed"})
        commit_technical_plan_document(state, old_plan)
        draft_path = technical_plan_draft_json_path(state)
        formal_path = technical_plan_json_path(state)
        old_draft, old_formal = draft_path.read_bytes(), formal_path.read_bytes()
        config = {"configurable": {"thread_id": self.h.thread_id}}
        generation_request = "按已确认的产品和 UI 事实更新技术规划。"
        await self.h.graph.aupdate_state(config, {
            "design_change_generation_request": generation_request,
            "technical_plan": old_plan,
            "phase": "technical_planning_generate",
            "status": "requires_user_input",
            "clarification": {"mode": "technical_plan_generation_error", "status": "requires_user_input"},
        }, as_node="technical_planning_generate")
        await self.h.graph.ainvoke(None, config)
        failed = await self.h.graph.aget_state(config)
        pending = failed.tasks[0].interrupts[0].value
        self.assertEqual(pending["clarification"]["mode"], "technical_plan_generation_error")
        retry_request = "请重新生成技术规划，并修复全部结构和契约错误。"
        with (
            patch("app.config.Settings.from_env", side_effect=self.h.current_settings),
            patch("app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=self.outputs) as model,
            patch("app.graph.nodes.application_technical_planning.generate_technical_plan_revision") as revision,
        ):
            frames = [frame async for frame in build_workflow_ag_ui_stream(
                graph=self.h.graph,
                payload={"threadId": self.h.thread_id, "runId": "technical-page-replacement-retry",
                    "message": retry_request,
                    "forwardedProps": {"workspaceRoot": str(self.h.workspace), "workflowScope": "application_planning",
                        "applicationPlanningInteraction": {
                            "gateId": pending["gateId"], "artifact": pending["artifact"],
                            "artifactRevision": pending["artifactRevision"], "action": "revise", "request": retry_request,
                            "answers": {"planning_recovery": retry_request},
                        }},
                },
            )]
        revision.assert_not_called()
        self.assertEqual(model.call_count, len(self.outputs), "\n".join(frames))
        for call in model.call_args_list:
            self.assertIn(generation_request, call.args[0])
            self.assertNotIn(old_id, call.args[0])
        snapshot = await self.h.graph.aget_state(config)
        self.assertEqual(snapshot.next, ("technical_planning_review",))
        self.assertEqual(snapshot.tasks[0].interrupts[0].value["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(formal_path.read_bytes(), old_formal)
        self.assertNotEqual(draft_path.read_bytes(), old_draft)
        saved = read_technical(draft_path).plan
        self.assertEqual(saved["confirmation_status"], "pending_user_confirmation")
        self.assertEqual([page for page in saved["pages"] if page.get("_change_status") != "deleted"], self.h.candidate["pages"])
        self.assertIn((old_id, "deleted"), [(page["pageId"], page.get("_change_status")) for page in saved["pages"]])
        self.assertFalse(any('"RUN_ERROR"' in frame for frame in frames))

    async def test_empty_backend_catalog_keeps_confirmation_and_page_readiness(self):
        """无后端需求时实体和 API 同时为空，真实 Graph 仍保留确认门与页面开发入口。"""

        catalog = {"entities": [], "contracts": [], "action_bindings": []}
        pages = [{"pageId": page["pageId"], "references": {
            "endpoint_dependencies": [], "action_implementations": [],
        }} for page in self.h.candidate["pages"]]
        snapshot, frames, _ = await self._run(fragment_outputs(catalog, [], pages))
        self.assertEqual(snapshot.next, ("technical_planning_review",), "\n".join(frames))
        self.assertTrue(any(task.interrupts for task in snapshot.tasks))
        plan = strip_change_status(snapshot.values["technical_plan"])
        self.assertEqual(plan["entities"], [])
        self.assertEqual(plan["api_contracts"], [])
        saved = json.loads(technical_plan_draft_json_path(snapshot.values).read_text(encoding="utf-8"))
        self.assertEqual(saved["entities"], [])
        self.assertEqual(saved["api_contracts"], [])
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())
        runtime = materialize_technical_plan_runtime(
            plan, self.h.requirement_spec, self.h.product_plan, self.h.ui_designs,
        )
        for page in pages:
            readiness = api_design_readiness(
                self.h.workspace, runtime, target_type="page", target_id=page["pageId"],
            )
            self.assertTrue(readiness["ready"])
            self.assertEqual(readiness["endpoint_ids"], [])
        self.assertFalse(any('"RUN_ERROR"' in frame for frame in frames))

    async def test_page_report_retries_locally_and_waits_for_confirmation(self):
        """模型审查报告只作为页面错误输出重试，目录不变也能完成并保留原确认门。"""

        pages = self.h.candidate["pages"]
        target_page = next(page for page in pages if page["references"]["endpoint_dependencies"])
        issue = {"catalog_issue": {"pageId": target_page["pageId"], "kind": "initial_load",
            "actionId": None, "stepId": None, "reason": "模型认为当前目录需要另行审查。"}}
        index = next(i for i, part in enumerate(catalog_responses(self.catalog))
            if part.get("action_bindings") and part["action_bindings"][0]["pageId"] == target_page["pageId"])
        outputs = [*self.outputs[:index], json.dumps(issue), *self.outputs[index:]]
        snapshot, frames, count = await self._run(outputs)
        self.assertEqual(count, len(outputs))
        self.assertEqual(snapshot.next, ("technical_planning_review",), "\n".join(frames))
        self.assertEqual(snapshot.values["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(strip_change_status(snapshot.values["technical_plan"])["api_contracts"], self.h.candidate["api_contracts"])
        self.assertEqual(strip_change_status(snapshot.values["technical_plan"])["pages"], pages)
        self.assertTrue(any(task.interrupts for task in snapshot.tasks))
        self.assertTrue(technical_plan_draft_json_path(snapshot.values).is_file())
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())
        self.assertFalse(TechnicalPlanFragmentStore(self.h.workspace).path.exists())
        self.assertFalse(any('"RUN_ERROR"' in frame for frame in frames))

    async def test_joint_group_repair_keeps_original_ag_ui_confirmation_gate(self):
        """联合修正仅替换冲突目录，真实流程仍产出待确认草稿并停在原审阅门。"""

        registry = catalog_responses(self.catalog)[0]
        original = deepcopy(registry["contracts"][0])
        registry["contracts"].insert(1, {**deepcopy(original), "id": original["id"] + "_display", "name": original["name"] + "展示"})
        outputs = [model_text(registry), model_text({"contracts": [original]}), *self.outputs[1:]]
        snapshot, frames, count = await self._run(outputs)
        self.assertEqual(count, len(outputs), "\n".join(frames))
        self.assertEqual(snapshot.next, ("technical_planning_review",))
        self.assertTrue(any(task.interrupts for task in snapshot.tasks))
        self.assertEqual(snapshot.values["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(strip_change_status(snapshot.values["technical_plan"])["api_contracts"], self.h.candidate["api_contracts"])
        self.assertTrue(technical_plan_draft_json_path(snapshot.values).is_file())
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())
        self.assertFalse(any('"RUN_ERROR"' in frame for frame in frames))

    async def test_each_fragment_succeeds_on_third_attempt_and_keeps_confirmation_gate(self):
        """每个模块前两次失败仍能沿真实 AG-UI 完成，最终只提交一份待确认产物。"""

        outputs = [value for output in self.outputs for value in ('{"broken":', '{}', output)]
        snapshot, frames, count = await self._run(outputs)
        self.assertEqual(count, len(self.outputs) * 3)
        self.assertEqual(snapshot.next, ("technical_planning_review",), "\n".join(frames))
        self.assertTrue(any(task.interrupts for task in snapshot.tasks))
        self.assertEqual(snapshot.values["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(strip_change_status(snapshot.values["technical_plan"])["pages"], self.h.candidate["pages"])
        self.assertTrue(technical_plan_draft_json_path(snapshot.values).is_file())
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())
        self.assertFalse(TechnicalPlanFragmentStore(self.h.workspace).path.exists())
        self.assertTrue(any('"RUN_FINISHED"' in frame for frame in frames))
        self.assertFalse(any('"RUN_ERROR"' in frame for frame in frames))

    async def test_fragment_failure_checkpoint_preserves_modules_and_current_input_retry(self):
        """失败审阅保存成功片段，重新读取 checkpoint 后从失败模块继续，不写半份正式产物。"""

        completed = self.catalog_count + 1
        outputs = self.outputs[:completed] + ['{"api_contracts": ['] * 3
        snapshot, frames, count = await self._run(outputs)
        self.assertEqual(count, completed + 3)
        self.assertEqual(snapshot.next, ("technical_planning_review",), "\n".join(frames))
        self.assertEqual(snapshot.values["clarification"]["mode"], "technical_plan_generation_error")
        self.assertFalse(any("technical_plan_generation_input_sha256" in frame for frame in frames))
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())
        self.assertEqual(set(TechnicalPlanFragmentStore(self.h.workspace).load(snapshot.values["technical_plan_generation_input_sha256"])), {
            "catalog", "contract:" + self.catalog["contracts"][0]["id"],
        })
        await close_workflow_checkpointer_for_workspace(workspace=str(self.h.workspace), project_id=self.h.project_id)
        self.h.graph = await application_planning_graph_for_request(workspace=str(self.h.workspace), project_id=self.h.project_id)
        persisted = await self.h.graph.aget_state({"configurable": {"thread_id": self.h.thread_id}})
        update = prepare_technical_planning_retry(persisted.values, target_node="technical_planning_generate")
        state = {**persisted.values, **update}
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=['{"broken":'] * 2 + self.outputs[completed:],
        ) as model:
            generated = technical_planning_generate(state)
        self.assertEqual(model.call_count, len(self.outputs) - completed + 2)
        self.assertEqual(generated["technical_plan_candidate"]["confirmation_status"], "pending_user_confirmation")
        self.assertTrue(generated["technical_plan_generation_input_sha256"])
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())

    async def test_connection_error_preserves_fragments_before_node_checkpoint(self):
        """真实节点连接异常未提交增量时，业务节点重执行仍能读取已持久化的成功模块。"""

        completed = self.catalog_count + 1
        snapshot, frames, count = await self._run(self.outputs[:completed] + [ConnectionError("模型连接断开")])
        self.assertEqual(count, completed + 1)
        self.assertTrue(any('"RUN_ERROR"' in frame for frame in frames))
        self.assertFalse(technical_plan_json_path(snapshot.values).exists())
        store = TechnicalPlanFragmentStore(self.h.workspace)
        digest = json.loads(store.path.read_text())["inputSha256"]
        self.assertEqual(set(store.load(digest)), {"catalog", "contract:" + self.catalog["contracts"][0]["id"]})
        update = prepare_technical_planning_retry(snapshot.values, target_node="technical_planning_generate")
        with patch("app.config.Settings.from_env", side_effect=self.h.current_settings), patch(
            "app.agents.main.planner._invoke_prompt_with_chat_model", side_effect=self.outputs[completed:],
        ) as model:
            generated = technical_planning_generate({**snapshot.values, **update})
        self.assertEqual(model.call_count, len(self.outputs) - completed)
        self.assertEqual(generated["technical_plan_candidate"]["confirmation_status"], "pending_user_confirmation")

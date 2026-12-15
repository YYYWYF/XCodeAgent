"""技术修订一次读取完整原稿并按需澄清，覆盖原子编辑与正式确认。"""

import json
import unittest
from unittest.mock import Mock, patch

from langchain_core.messages import AIMessage
from pydantic import ValidationError

from app.domain.application_planning_interaction import ApplicationPlanningInteraction
from app.domain.application_planning_recovery import application_planning_sha256
from app.domain.technical_plan_changeset import CLARIFICATION_MODE, InteractiveRevisionBatch
from app.graph.application_planning_interrupts import validate_application_planning_review_action
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.page_implementation_contract import _artifact_hash
from app.services.technical_planning_retry import prepare_technical_planning_retry
from app.workspace.plan_documents import technical_plan_draft_json_path
from app.workspace.prd_documents import persist_prd, prepare_prd
from app.workspace.spec_documents import write_ui_designs_json
from app.workspace.technical_plan_documents import read_technical
from tests.test_technical_plan_fragment_editor import ScriptedEditorModel, tool_response
from tests.test_technical_planning_recovery_journey import TechnicalPlanningRecoveryJourneyHarness
from tests.test_technical_plan_whole import DOCUMENT, TODO_PRD


class RevisionHarness(TechnicalPlanningRecoveryJourneyHarness):
    """使用当前联合确认的产品文档和有同名字段的技术规划。"""

    def _seed_formal_artifacts(self):
        """保存真实需求及 UI 确认记录，首次规划由测试中的 Markdown 响应生成。"""
        root = self.workspace / ".devagentstudio"
        bundle = prepare_prd(root, TODO_PRD, confirmed=True)
        persist_prd(root, bundle, promote=True)
        self.requirement_spec, self.product_plan = bundle.spec, bundle.plan
        self.ui_designs = {
            "schema_version": "ui-manifest.v3", "pages": [], "confirmation_status": "confirmed",
            "product_plan_sha256": _artifact_hash(bundle.plan),
        }
        write_ui_designs_json({"workspace": str(self.workspace)}, self.ui_designs)


class TechnicalPlanRevisionScopeTests(unittest.TestCase):
    """业务提问与修改操作互斥，不允许片面执行。"""

    def test_exclusive_response(self):
        """混合回复、空问题和无操作的空回复均不进入编辑器。"""
        change = {"op": "replace", "path": "/接口 todo", "expectedBefore": "新增待办", "value": "创建待办"}
        for operations, questions in (([change], ["修改查询还是新增？"]), ([], []), ([], ["  "])):
            with self.subTest(questions=questions), self.assertRaises(ValidationError):
                InteractiveRevisionBatch(schemaVersion=1, baseSha256="a" * 64, operations=operations, questions=questions)

    def test_bottom_supplement_keeps_original_change_and_questions(self):
        """底部只补一句 GET 时仍保留原字段改名目的及本轮问题。"""

        state = {"request": "把 id 改成 diaryId", "technical_plan": {"artifact_type": "technical-plan"}, "clarification": {
            "mode": CLARIFICATION_MODE, "questions": [{"header": "修改范围1", "question": "GET 还是 POST？"}],
        }}
        with patch("app.services.technical_planning_retry.current_technical_plan_json_path") as path:
            path.return_value.is_file.return_value = False
            path.return_value.with_suffix.return_value.is_file.return_value = False
            update = prepare_technical_planning_retry(state, new_request="GET")
            with self.assertRaisesRegex(ValueError, "不能为空"):
                prepare_technical_planning_retry(state, new_request="   ")
        self.assertIn("把 id 改成 diaryId", update["request"])
        self.assertIn("GET", update["request"])
        self.assertEqual(update["request"], update["design_change_generation_request"])


class TechnicalPlanClarificationJourneyTests(unittest.IsolatedAsyncioTestCase):
    """通过真实 SQLite、Graph 和 AG-UI 检查歧义卡及两种补充入口。"""

    async def asyncSetUp(self):
        """准备包含请求与响应同名字段的待确认计划。"""

        self.h = RevisionHarness()
        self.settings = patch("app.config.Settings.from_env", side_effect=self.h.current_settings)
        self.settings.start()
        self.addCleanup(self.settings.stop)
        await self.h.initialize_graph()
        with patch("app.agents.main.planner._invoke_prompt_with_chat_model", return_value=DOCUMENT):
            await self.h.run_initial()
        self.config = {"configurable": {"thread_id": self.h.thread_id}}
        self.draft_path = technical_plan_draft_json_path({"workspace": str(self.h.workspace)})
        self.draft = self.draft_path.read_bytes()
        self.source = read_technical(self.draft_path).text
        self.original = "调整待办标题的长度限制为 50"

    async def _ask_question(self):
        """模拟模型通读完整原文后仍需要业务选择，验证只提问且保留原稿。"""
        self.question = "只调整新增待办的限制，还是同时限制列表显示长度？"
        with (
            patch("app.graph.nodes.planning._generate_valid_technical_plan") as generate,
            patch("app.agents.main.technical_plan_revision.create_chat_model") as model,
            patch("app.agents.main.technical_plan_revision.apply_markdown_edits") as apply,
        ):
            invoke = model.return_value.with_structured_output.return_value.invoke
            invoke.return_value = self._response([], [self.question])
            events = await self._submit_card("revise", self.original)
        model.assert_called_once()
        invoke.assert_called_once()
        self.assertIn(self.source, invoke.call_args.args[0])
        self.assertIn(self.original, invoke.call_args.args[0])
        self.assertIs(model.return_value.with_structured_output.call_args.args[0], InteractiveRevisionBatch)
        apply.assert_not_called()
        generate.assert_not_called()
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        self.pending = await self.h.graph.aget_state(self.config)
        self.assertEqual(self.pending.values["clarification"]["mode"], CLARIFICATION_MODE)
        self.assertEqual(self.pending.values["clarification"]["questions"][0]["question"], self.question)
        self.assertEqual(read_technical(self.draft_path).text, self.source)
        self.assertEqual(self.draft_path.read_bytes(), self.draft)

    async def asyncTearDown(self):
        """释放测试工作区和 checkpoint，不触及真实应用。"""

        await close_workflow_checkpointer_for_workspace(workspace=str(self.h.workspace))
        self.h.close()

    async def _submit_card(self, action: str, request: str = "", answers: dict | None = None):
        """绑定真实当前审阅门提交卡片动作并返回完整 AG-UI 事件。"""

        snapshot = await self.h.graph.aget_state(self.config)
        pending = snapshot.tasks[0].interrupts[0].value
        frames = [frame async for frame in build_workflow_ag_ui_stream(graph=self.h.graph, payload={
            "threadId": self.h.thread_id, "runId": f"card-{action}", "request": request or "补充修改信息",
            "forwardedProps": {"workspaceRoot": str(self.h.workspace), "workflowScope": "application_planning",
                "applicationPlanningInteraction": {
                    "gateId": pending["gateId"], "artifact": pending["artifact"],
                    "artifactRevision": pending["artifactRevision"], "action": action,
                    "request": request, "answers": answers or {},
                }},
        })]
        return [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith("data:")]

    def _response(self, operations, questions):
        """模拟结构化回复，保留真实版本核验与业务校验。"""
        return {"raw": AIMessage(content=""), "parsed": InteractiveRevisionBatch(
            schemaVersion=1, baseSha256=application_planning_sha256({"markdown": self.source}),
            operations=operations, questions=questions,
        )}

    def _edit(self):
        """只改新增请求的 title，列表中同名字段必须原样保留。"""
        before = "| TodoInput | title | string | 是 | 40 |"
        return self._response([{"op": "replace", "path": "/数据类型 todo",
                                "expectedBefore": before, "value": before.replace("40", "50")}], [])

    async def _assert_new_confirmation(self, model, *, answered=True):
        """一次调用收到完整原稿与本轮要求，修改后须再次停回正式确认卡。"""
        model.assert_called_once()
        invoke = model.return_value.with_structured_output.return_value.invoke
        invoke.assert_called_once()
        prompt = invoke.call_args.args[0]
        self.assertEqual(prompt.count(self.original), 1)
        self.assertIn(self.source, prompt)
        if answered:
            self.assertIn(self.question, prompt)
            self.assertIn("只改新增", prompt)
        snapshot = await self.h.graph.aget_state(self.config)
        self.assertEqual(snapshot.tasks[0].interrupts[0].value["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(snapshot.values["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertNotEqual(self.draft_path.read_bytes(), self.draft)
        self.assertEqual(read_technical(self.draft_path).text, self.source.replace(
            "| TodoInput | title | string | 是 | 40 |", "| TodoInput | title | string | 是 | 50 |"))

    async def test_one_model_call_edits_field_by_business_context(self):
        """用户只指定新增业务，修订 AI 一次拿到请求和响应字段并只改请求。"""
        self.original = "把新增待办的标题长度限制改成 50"
        with patch("app.agents.main.technical_plan_revision.create_chat_model") as model:
            model.return_value.with_structured_output.return_value.invoke.return_value = self._edit()
            events = await self._submit_card("revise", self.original)
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        await self._assert_new_confirmation(model, answered=False)

    async def test_three_format_failures_then_agent_edits_and_waits_for_confirmation(self):
        """三次都没有操作时，真实工具循环从原稿提交修改，流程停回新确认卡。"""
        request = "把新增待办的标题长度限制改成 50"
        chat = Mock()
        invoke = chat.with_structured_output.return_value.invoke
        invoke.side_effect = [
            {"raw": AIMessage(content=""), "parsed": None, "parsing_error": ValueError(reason)}
            for reason in ("第一次格式错误", "第二次无操作", "第三次解析失败")
        ]
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=self._edit()["parsed"].model_dump(by_alias=True)["operations"]),
            tool_response("finish_revision", checks=[{"requirement": request, "evidence_paths": ["/数据类型 todo"]}]),
        ])
        with patch("app.agents.main.technical_plan_revision.create_chat_model", side_effect=[chat, chat, chat, agent]):
            events = await self._submit_card("revise", request)
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events))
        self.assertEqual(invoke.call_count, 3)
        self.assertEqual(len(agent.seen_messages), 2)
        for text in (request, self.source, "第一次格式错误", "第二次无操作", "第三次解析失败"):
            self.assertIn(text, agent.seen_messages[0][0].content)
        snapshot = await self.h.graph.aget_state(self.config)
        self.assertEqual(snapshot.tasks[0].interrupts[0].value["clarification"]["mode"], "technical_plan_confirmation")
        self.assertEqual(snapshot.values["technical_plan"]["confirmation_status"], "pending_user_confirmation")
        self.assertEqual(read_technical(self.draft_path).text, self.source.replace(
            "| TodoInput | title | string | 是 | 40 |", "| TodoInput | title | string | 是 | 50 |"))

    async def test_failed_takeover_keeps_markdown_and_index(self):
        """三次格式失败后，Agent 提交无效操作并口头结束，磁盘原稿与索引均不变。"""
        chat = Mock()
        chat.with_structured_output.return_value.invoke.return_value = {"raw": AIMessage(content=""), "parsed": None}
        agent = ScriptedEditorModel(responses=[
            tool_response("submit_operations", operations=[{
                "op": "replace", "path": "/数据类型 todo", "expectedBefore": "不存在的字段", "value": "标题",
            }]),
            AIMessage(content="已完成"),
        ])
        with patch("app.agents.main.technical_plan_revision.create_chat_model", side_effect=[chat, chat, chat, agent]):
            await self._submit_card("revise", self.original)
        self.assertEqual(len(agent.seen_messages), 2)
        self.assertIn("旧原文不匹配", agent.seen_messages[1][-1].content)
        self.assertEqual(self.draft_path.read_bytes(), self.draft)
        self.assertEqual(read_technical(self.draft_path).text, self.source)

    async def test_existing_card_answer_reanalyzes_and_requires_new_confirmation(self):
        """卡片回答直接交给修订模型，生成新待确认版本。"""

        await self._ask_question()
        with patch("app.agents.main.technical_plan_revision.create_chat_model") as model:
            model.return_value.with_structured_output.return_value.invoke.return_value = self._edit()
            events = await self._submit_card("answer", answers={"修改范围1": "只改新增"})
        self.assertFalse(any(event["type"] == "RUN_ERROR" for event in events), events[-1])
        output = [event["value"] for event in events if event.get("name") == "technical-planning.output"]
        self.assertEqual([item["text"] for item in output], [
            "正在生成技术修改（第 1/3 次）",
            "技术修改操作已生成",
            "正在应用并校验技术修改",
            "技术修改已应用并通过校验，正在准备待确认版本",
        ])
        self.assertEqual([item["status"] for item in output], ["running", "completed", "running", "completed"])
        self.assertEqual(output[0]["id"], output[1]["id"])
        self.assertEqual(output[2]["id"], output[3]["id"])
        self.assertNotEqual(output[0]["id"], output[2]["id"])
        self.assertNotIn("expectedBefore", json.dumps(output))
        await self._assert_new_confirmation(model)

    async def test_bottom_input_reanalyzes_with_original_request(self):
        """底部新输入走原对话端点，清除歧义后正常进入原修改和确认链路。"""

        await self._ask_question()
        snapshot = await self.h.graph.aget_state(self.config)
        with patch("app.agents.main.technical_plan_revision.create_chat_model") as model:
            model.return_value.with_structured_output.return_value.invoke.return_value = self._edit()
            frames = [frame async for frame in build_application_page_planning_ag_ui_stream(graph=self.h.graph, payload={
                "threadId": self.h.thread_id, "runId": "bottom-supplement", "forwardedProps": {
                    "technicalPlanningConversation": {
                        "action": "revise", "workspaceRoot": str(self.h.workspace), "applicationId": self.h.project_id,
                        "planningThreadId": self.h.thread_id, "request": "只改新增",
                        "sourceRunId": snapshot.values["active_run_id"],
                        "checkpointId": snapshot.config["configurable"]["checkpoint_id"],
                    }},
            })]
        self.assertNotIn('"type":"RUN_ERROR"', "".join(frames))
        await self._assert_new_confirmation(model)

    async def test_clarification_cannot_be_submitted_as_formal_confirmation(self):
        """澄清卡只补充事实，不能提交 confirm 绕过新产物生成。"""

        await self._ask_question()
        pending = self.pending.tasks[0].interrupts[0].value
        submission = ApplicationPlanningInteraction.model_validate({
            "gateId": pending["gateId"], "artifact": pending["artifact"],
            "artifactRevision": pending["artifactRevision"], "action": "confirm",
        })
        with self.assertRaises(ValueError):
            validate_application_planning_review_action(self.pending.values, "technical_planning", submission)
        self.assertEqual(self.draft_path.read_bytes(), self.draft)

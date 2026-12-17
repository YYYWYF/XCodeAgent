"""技术规划模型转换与 JSON 文档审阅门。"""

import json
import unittest

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.graph.application_planning_workflow import build_application_planning_graph
from app.graph.nodes.technical_plan_edit import current_technical_draft
from app.protocols.workflow.projection import _workflow_confirmation_artifact
from app.workspace.technical_plan_documents import read_technical, prepare_technical
from app.workspace.technical_plan_source import parse_source, render_source
from tests.test_technical_plan_json_storage import TechnicalWorkspace


class TechnicalPlanEditorTest(unittest.IsolatedAsyncioTestCase):
    """测试真实编译器和原生中断，不调用模型。"""

    def test_nested_rules_and_descriptions(self):
        """类型、必填、枚举、可空和引用保留，编辑一处后其他规则及所有说明可完整往返。"""
        plan = {
            "architecture": {"frontend": "前端 | 说明\r\n包含 `代码` 和 & 符号"},
            "entities": [{"id": "order", "name": "订单", "description": "订单记录", "fields": [
                {"name": "status", "required": True, "type": "enum", "enum_values": ["on", "off"],
                 "label": "订单状态", "description": "状态说明"}]}],
            "api_contracts": [{"id": "orders", "name": "订单服务", "base_path": "/orders",
                "endpoints": [{"id": "submit", "method": "POST", "path": "/submit", "name": "提交",
                               "summary": "提交订单", "request_schema_ref": "Input"}],
                "schemas": {"Input": {"type": "object", "properties": {
                    "nested": {"type": "array", "items": {"oneOf": [{"$ref": "A"}, {"$ref": "B"}]}, "minItems": 1},
                    "state": {"anyOf": [{"type": "string", "enum": ["NEW", "OK"]}, {"type": "null"}],
                              "description": "审批状态"},
                }, "required": ["state"]}}}],
            "pages": [{"pageId": "create", "references": {"endpoint_dependencies": [
                {"endpoint_id": "submit", "required_for_initial_load": False, "trigger": "点击时", "usage": "下单"}]}}],
            "authorization_manifest": {"resources": [{"resourceKey": "submit", "name": "订单权限", "description": "可提交"}]},
        }
        from app.services.api_contracts import normalize_api_contracts
        group = normalize_api_contracts(plan["api_contracts"])[0]
        group.pop("resource")
        plan["api_contracts"] = [group]
        plan["pages"][0]["references"]["action_implementations"] = []
        doc = prepare_technical(plan)
        self.assertEqual(doc.plan, plan)
        raw = json.dumps(doc.plan, ensure_ascii=False)
        for phrase in ("前端", "订单", "审批状态", "点击时", "下单", "状态说明"):
            self.assertIn(phrase, raw)
            self.assertIn(phrase, doc.text)
        self.assertEqual(doc.plan["authorization_manifest"], plan["authorization_manifest"])
        source = doc.text.replace("NEW, OK", "NEW, OK, CLOSED").replace("点击时", "验证通过后")
        source = source.replace("state | string | 是 | 是", "state | string | 否 | 是")
        edited = parse_source(source)
        saved = prepare_technical(edited, source)
        schema = saved.plan["api_contracts"][0]["schemas"]["Input"]
        self.assertEqual(schema["required"], [])
        self.assertEqual(schema["properties"]["state"]["anyOf"],
                         [{"type": "string", "enum": ["NEW", "OK", "CLOSED"]}, {"type": "null"}])
        self.assertEqual(schema["properties"]["nested"], plan["api_contracts"][0]["schemas"]["Input"]["properties"]["nested"])
        self.assertEqual(saved.plan["pages"][0]["references"]["endpoint_dependencies"][0]["trigger"], "验证通过后")
        with self.assertRaisesRegex(ValueError, "重复"):
            parse_source(source.replace("NEW, OK, CLOSED", "NEW, NEW"))

    def test_candidate_is_private_and_publishes_only_json(self):
        """中间原稿只在内部节点交接，正式草稿只保留结构化版本。"""
        from app.graph.nodes.application_technical_planning import technical_planning_commit
        from app.protocols.workflow.projection import _public_workflow_state
        harness = TechnicalWorkspace()
        self.addCleanup(harness.close)
        state = {"technical_plan_candidate": harness.candidate,
                 "technical_plan_candidate_markdown": render_source(harness.candidate)}
        public = _public_workflow_state(state)
        self.assertNotIn("technical_plan_candidate_markdown", public)
        self.assertNotIn("technical_plan_candidate", public)
        technical_planning_commit({**harness.state, "technical_plan_candidate": harness.candidate})
        self.assertFalse((harness.workspace / ".devagentstudio/drafts/plans/technical-plan.md").exists())

    def test_original_defines_columns_and_new_parameters_without_index(self):
        """原稿独立定义增删行、列顺序、可空、默认值和含竖线的正则。"""
        from app.workspace.technical_plan_source import preamble
        from tests.test_technical_plan_whole import DOCUMENT
        source = preamble({}) + DOCUMENT
        updated = source.replace(
            "| 接口 | 位置 | 参数 | 类型 | 必填 |",
            "| 接口 | 参数 | 位置 | 必填 | 类型 | 默认值 | 正则表达式 |",
        ).replace(
            "| --- | --- | --- | --- | --- |\n| todo.finish | path | id | integer | 是 |",
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| todo.finish | id | path | 是 | integer | | |\n"
            "| todo.list | status | query | 否 | string | open | ^(open&#124;done)$ |",
        )
        endpoint = parse_source(updated)["api_contracts"][0]["endpoints"][0]
        self.assertEqual(endpoint["parameters"], [{"name": "status", "in": "query", "required": False,
                         "schema": {"type": "string", "default": "open", "pattern": "^(open|done)$"}}])
        self.assertEqual(parse_source(source)["api_contracts"][0]["endpoints"][0]["parameters"], [])
        with self.assertRaisesRegex(ValueError, "重复"):
            parse_source(updated.replace("| todo.list | status |", "| todo.list | status | query | 否 | string | | |\n"
                                        "| todo.list | status |"))

    async def test_reopen_review_and_read_ag_ui_document(self):
        """重新打开待确认稿应能取到同版的 JSON 摘要和展示数据。"""
        from app.graph.nodes.application_technical_planning import technical_planning_commit
        from app.services.document_review_assets import find_document_review
        from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream

        harness = TechnicalWorkspace()
        self.addCleanup(harness.close)
        workspace = str(harness.workspace)
        state = technical_planning_commit({**harness.state, "technical_plan_candidate_markdown": render_source(harness.candidate),
                             "technical_plan_candidate": harness.candidate})
        review = find_document_review(workspace, planning=True, document_only=True)
        self.assertEqual(review.node, "technical_planning_review")
        self.assertEqual(review.state["technical_plan_source_sha256"], state["technical_plan_source_sha256"])
        doc = _workflow_confirmation_artifact(review.state)
        for confirmed in (False, True):
            request = {"action": "read", "workspaceRoot": workspace, "confirmed": confirmed}
            frames = [frame async for frame in build_application_page_planning_ag_ui_stream(
                graph=None, payload={"threadId": "read", "runId": "read",
                                     "forwardedProps": {"technicalPlanDocument": request}})]
            self.assertIn("RUN_STARTED", frames[0])
            self.assertIn("STATE_SNAPSHOT", "".join(frames))
            self.assertIn("RUN_FINISHED", frames[-1])
            action = json.loads(frames[-1].removeprefix("data: "))["result"]["technicalPlanDocument"]
            if confirmed:
                self.assertEqual(action["status"], "failed")
            else:
                self.assertEqual(action["status"], "completed")
                self.assertNotIn("markdown", action)
                self.assertEqual(action["sourceSha256"], doc["sourceSha256"])
                self.assertEqual(action["technicalPlan"], harness.candidate)

    async def test_stale_json_cannot_confirm_and_current_draft_can_publish(self):
        """只接受已审阅的 JSON 字节版本，正式确认后清理本轮 JSON 草稿。"""
        harness = TechnicalWorkspace()
        self.addCleanup(harness.close)
        graph = build_application_planning_graph(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "technical-json-review"},
                  "metadata": {"workflow_scope": "application_planning", "workspace": str(harness.workspace)}}
        root = harness.workspace / ".devagentstudio"
        path = root / "drafts/plans/technical-plan.json"
        formal = root / "plans/technical-plan.json"
        await graph.ainvoke({**harness.state, "technical_plan_candidate": harness.candidate,
                             "resume_from": "technical_planning_commit"}, config)
        snapshot = await graph.aget_state(config)
        gate = snapshot.tasks[0].interrupts[0].value
        receipt = _workflow_confirmation_artifact(dict(snapshot.values))
        original = path.read_bytes()
        self.assertEqual(receipt["format"], "json")
        self.assertEqual(receipt["sourceSha256"], read_technical(path).digest)
        path.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "草稿已更新"):
            current_technical_draft(dict(snapshot.values))
        self.assertFalse(formal.exists())
        path.write_bytes(original)
        request = {key: gate[key] for key in ("artifact", "gateId", "artifactRevision")}
        result = await graph.ainvoke(Command(resume={**request, "action": "confirm"}), config)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(read_technical(formal).plan["confirmation_status"], "confirmed")
        self.assertFalse(path.exists())
        self.assertFalse(formal.with_suffix(".md").exists())

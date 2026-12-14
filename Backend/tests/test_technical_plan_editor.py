"""技术规划原稿保存只回到当前审阅门，确认后才允许开发读取。"""

import json
import unittest

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.graph.application_planning_workflow import build_application_planning_graph
from app.graph.nodes.technical_plan_edit import save_technical_edit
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
        raw = json.dumps({k:v for k,v in doc.index.items() if k!="authorization_manifest"}, ensure_ascii=False)
        self.assertNotIn('"description":', json.dumps(doc.index["api_contracts"]))
        for phrase in ("前端", "订单", "审批状态", "点击时", "下单", "状态说明"):
            self.assertNotIn(phrase, raw)
            self.assertIn(phrase, doc.text)
        self.assertEqual(doc.index["authorization_manifest"], plan["authorization_manifest"])
        source = doc.text.replace("NEW, OK", "NEW, OK, CLOSED").replace("点击时", "验证通过后")
        source = source.replace("state | string | 是 | 是", "state | string | 否 | 是")
        edited = parse_source(source)
        saved = prepare_technical(edited, source)
        schema = saved.index["api_contracts"][0]["schemas"]["Input"]
        self.assertEqual(schema["required"], [])
        self.assertEqual(schema["properties"]["state"]["anyOf"],
                         [{"type": "string", "enum": ["NEW", "OK", "CLOSED"]}, {"type": "null"}])
        self.assertEqual(schema["properties"]["nested"], plan["api_contracts"][0]["schemas"]["Input"]["properties"]["nested"])
        self.assertEqual(saved.plan["pages"][0]["references"]["endpoint_dependencies"][0]["trigger"], "验证通过后")
        with self.assertRaisesRegex(ValueError, "重复"):
            parse_source(source.replace("NEW, OK, CLOSED", "NEW, NEW"))

    def test_candidate_is_private_and_missing_manuscript_cannot_publish(self):
        """中间原稿只在内部节点交接，单独的结构化候选不能覆盖草稿。"""
        from app.graph.nodes.application_technical_planning import technical_planning_commit
        from app.protocols.workflow.projection import _public_workflow_state
        harness = TechnicalWorkspace()
        self.addCleanup(harness.close)
        state = {"technical_plan_candidate": harness.candidate,
                 "technical_plan_candidate_markdown": render_source(harness.candidate)}
        public = _public_workflow_state(state)
        self.assertNotIn("technical_plan_candidate_markdown", public)
        self.assertNotIn("technical_plan_candidate", public)
        with self.assertRaisesRegex(ValueError, "缺少原文"):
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
        """重新打开待确认稿应能取到同版的编辑原文、摘要和展示数据。"""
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
                self.assertEqual(action["markdown"], doc["content"])
                self.assertEqual(action["sourceSha256"], doc["sourceSha256"])
                self.assertEqual(action["technicalPlan"], harness.candidate)

    async def test_failed_edit_new_gate_and_explicit_confirm(self):
        """错误编辑不消耗草稿，正确编辑更新版本，提交与确认均校验旧版本。"""
        harness = TechnicalWorkspace()
        self.addCleanup(harness.close)
        graph = build_application_planning_graph(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "manual-tech-edit"},
                  "metadata": {"workflow_scope": "application_planning", "workspace": str(harness.workspace)}}
        root = harness.workspace / ".devagentstudio"
        path = root / "drafts/plans/technical-plan.json"
        formal = root / "plans/technical-plan.json"
        await graph.ainvoke({**harness.state, "technical_plan_candidate_markdown": render_source(harness.candidate),
                             "technical_plan_candidate": harness.candidate,
                             "resume_from": "technical_planning_commit"}, config)
        initial = read_technical(path)
        changed = initial.text.replace("基于单页应用", "基于 React 单页应用").replace("\n", "\r\n")
        self.assertNotEqual(changed.strip(), initial.text.strip())
        old_gate = None
        for step in ("invalid", "save", "confirm"):
            snap = await graph.aget_state(config)
            gate = snap.tasks[0].interrupts[0].value
            artifact = _workflow_confirmation_artifact(dict(snap.values))
            self.assertEqual(artifact["content"], read_technical(path).text)
            self.assertFalse(formal.exists())
            request = {key: gate[key] for key in ("artifact", "gateId", "artifactRevision")}
            if step == "confirm":
                self.assertNotEqual(old_gate, gate["gateId"])
                self.assertFalse(snap.values.get("technical_plan_edit_error"))
                self.assertEqual(read_technical(path).text, changed)
                with self.assertRaisesRegex(ValueError, "草稿已更新"):
                    save_technical_edit(dict(snap.values), initial.text, initial.digest)
                request["action"] = "confirm"
            else:
                if step == "save":
                    self.assertEqual(old_gate, gate["gateId"])
                    self.assertTrue(snap.values["technical_plan_edit_error"])
                    self.assertEqual(read_technical(path), initial)
                old_gate = gate["gateId"]
                request.update(action="edit_technical_plan", answers={
                    "sourceSha256": artifact["sourceSha256"],
                    "markdown": changed if step == "save" else changed.replace("## 架构", "## 未知")})
            result = await graph.ainvoke(Command(resume=request), config)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(read_technical(formal).plan["confirmation_status"], "confirmed")
        self.assertEqual(formal.with_suffix(".md").read_bytes(), changed.encode("utf-8"))
        self.assertFalse(path.exists())
        self.assertFalse(path.with_suffix(".md").exists())

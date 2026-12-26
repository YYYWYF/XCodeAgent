"""接口概览及动作复用页面成果链路，完整目标身份与显式确认仍然有效。"""

import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes.page_artifacts import page_artifacts_router
from app.services.development_outline import development_outline
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.services.page_development_request import page_development_inputs
from app.workspace.task_documents import load_pending_build_task_plan
from tests import test_page_development


class EndpointDevelopmentTests(unittest.IsolatedAsyncioTestCase):
    """使用真实正式文档、规划器、AG-UI 与 Graph，只替换模型及 Build 执行。"""

    async def fixture(self):
        """按接口范围生成生产草稿，不改写页面草稿来冒充接口产物。"""
        scope = {"type": "endpoint", "targetId": "orders.list", "apiContractId": "orders-api"}
        fixture, pending, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self, scope)
        identity = pending["draft_identity"]
        payload["forwardedProps"]["pageDevelopment"] = {
            "apiContractId": "orders-api", "endpointId": "orders.list", "action": "confirm",
            "planningRunId": identity["planning_run_id"], "draftDigest": identity["draft_digest"]}
        return fixture, pending, payload, scope

    async def test_overview_readonly_scope_and_agui_lifecycle(self):
        """只读原草稿及正式接口定义，成功与错误均发出完整 AG-UI 生命周期。"""
        fixture, _, _, _ = await self.fixture()
        before = {p: p.read_bytes() for p in fixture.workspace.rglob("*") if p.is_file()}
        target = {"apiContractId": "orders-api", "endpointId": "orders.list"}
        self.assertIn({"target": target, "flow": {"stage": "planning", "status": "awaiting_confirmation",
                                                 "action": "confirm"}}, development_outline(str(fixture.workspace)))
        result = endpoint_artifact_overview(str(fixture.workspace), "orders-api", "orders.list")
        self.assertEqual(result["endpoint"]["path"], "/orders")
        self.assertEqual(result["flow"]["status"], "awaiting_confirmation")
        other = endpoint_artifact_overview(str(fixture.workspace), "customers-api", "customers.list")
        self.assertNotIn("confirmation", other["flow"])
        self.assertEqual(before, {p: p.read_bytes() for p in fixture.workspace.rglob("*") if p.is_file()})
        app = FastAPI()
        app.include_router(page_artifacts_router)
        with TestClient(app) as client:
            for target, status in [({"apiContractId": "orders-api", "endpointId": "orders.list"}, "completed"),
                                   ({"apiContractId": "customers-api", "endpointId": "orders.list"}, "failed"),
                                   ({"endpointId": "orders.list"}, "failed"),
                                   ({"pageId": "orders", "apiContractId": "orders-api", "endpointId": "orders.list"}, "failed")]:
                response = client.post("/page-artifacts/run", json={"threadId": "read", "runId": "view",
                    "forwardedProps": {"pageArtifact": {"action": "get", "workspaceRoot": str(fixture.workspace), **target}}})
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                types = [event["type"] for event in events]
                self.assertEqual(types[0], "RUN_STARTED")
                self.assertEqual(types[-1], "RUN_FINISHED")
                for kind in ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "CUSTOM", "STATE_SNAPSHOT"]:
                    self.assertIn(kind, types)
                self.assertEqual(events[-1]["result"]["pageArtifact"]["status"], status)

    async def test_confirmation_starts_build_with_exact_endpoint_and_no_regeneration(self):
        """接口确认直接 Build 原草稿，不重跑前置、扫描或生成，也不串到页面任务。"""
        from app.graph.workflow import build_graph
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from langgraph.checkpoint.memory import InMemorySaver
        fixture, pending, payload, scope = await self.fixture()
        visited = []

        def build(state):
            """核对真实 Graph 收到的目标和已确认计划，阻止调用外部代码模型。"""
            visited.append("build")
            self.assertEqual(state["build_execution_scope"], scope)
            self.assertEqual(state["selected_endpoint_id"], "orders.list")
            self.assertEqual(state["selected_api_contract_id"], "orders-api")
            self.assertEqual(state["selectedPageId"], "")
            self.assertEqual(state["build_task_plan"]["task_registry"], pending["task_registry"])
            return {"phase": "build", "status": "requires_user_input", "clarification": {"message": "测试停止"}}

        with patch("app.graph.workflow.nodes.build", new=build), \
                patch("app.graph.workflow.nodes.inspect_workspace", side_effect=AssertionError("不能扫描")), \
                patch("app.graph.workflow.nodes.api_design_readiness_gate", side_effect=AssertionError("不能重新检查")):
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=lambda state: self.fail("不能重新生成"))
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertEqual(visited, ["build"], frames[-2500:])
        self.assertIsNone(load_pending_build_task_plan({"workspace": str(fixture.workspace)}))
        overview = endpoint_artifact_overview(str(fixture.workspace), "orders-api", "orders.list")
        self.assertTrue(overview["tasks"])
        self.assertTrue(any(task["scope"] == "endpoint" for task in overview["tasks"]))
        self.assertFalse(any(task["unitId"].startswith("page:") for task in overview["tasks"]))

    async def test_restart_rechecks_and_waits_for_new_confirmation(self):
        """从头开发接口同样重新检查，生成的新草稿必须再次确认。"""
        from app.graph.workflow import build_graph
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from app.graph.nodes.api_design import api_design_readiness_gate
        from langgraph.checkpoint.memory import InMemorySaver
        fixture, pending, payload, scope = await self.fixture()
        payload["forwardedProps"]["pageDevelopment"] = {"apiContractId": "orders-api", "endpointId": "orders.list", "action": "restart"}
        with patch("app.graph.workflow.nodes.build", side_effect=AssertionError("必须等待确认")), \
                patch("app.graph.workflow.nodes.api_design_readiness_gate", wraps=api_design_readiness_gate) as gate:
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=fixture.adapter)
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertGreater(gate.call_count, 0, frames[-2500:])
        generated = load_pending_build_task_plan({"workspace": str(fixture.workspace)})
        self.assertIsNotNone(generated, frames[-2500:])
        self.assertEqual(generated["build_execution_scope"], scope)
        self.assertNotEqual(generated["draft_identity"]["planning_run_id"], pending["draft_identity"]["planning_run_id"])
        self.assertEqual(endpoint_artifact_overview(str(fixture.workspace), "orders-api", "orders.list")["flow"]["action"], "confirm")

    async def test_live_execution_and_stale_identity_preserve_pending(self):
        """真实运行及过期草稿身份都在写盘前拒绝，不隐式丢弃或确认计划。"""
        fixture, _, payload, _ = await self.fixture()
        request = payload["forwardedProps"]["pageDevelopment"]
        before = load_pending_build_task_plan({"workspace": str(fixture.workspace)})
        with patch("app.protocols.workflow.run_control.workflow_run_registry.workspace_active_runs", return_value=["live"]):
            with self.assertRaisesRegex(ValueError, "正在执行"):
                page_development_inputs(str(fixture.workspace), {**request, "action": "restart"})
        with self.assertRaisesRegex(ValueError, "已变化"):
            page_development_inputs(str(fixture.workspace), {**request, "draftDigest": "wrong"})
        self.assertEqual(load_pending_build_task_plan({"workspace": str(fixture.workspace)}), before)

    async def test_retry_advice_reaches_backend_model_without_entering_checkpoint(self):
        """从接口 AG-UI 入口跑过真实调度及后端 Prompt，仅替换外部模型。"""
        from app.graph.workflow import build_graph
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from app.services.page_development_request import confirm_page_development_plan
        from app.workspace.task_documents import (
            build_task_plan_sha256, load_build_execution_record, write_build_execution_record, write_build_run_task_plan_json,
        )
        from langgraph.checkpoint.memory import InMemorySaver

        fixture, _, payload, scope = await self.fixture()
        # 文件入口会重扫当前工程；补齐最小后端目录，让真实派发到达被替换的模型边界。
        manifest = fixture.workspace / "backend/pom.xml"
        manifest.parent.mkdir()
        manifest.write_text("<project />\n", encoding="utf-8")
        target = {"apiContractId": "orders-api", "endpointId": "orders.list"}
        _, fields = page_development_inputs(str(fixture.workspace), payload["forwardedProps"]["pageDevelopment"])
        state = {"workspace": str(fixture.workspace), **fields, "owner_session_id": "session",
                 "active_thread_id": "confirm-thread", "active_run_id": "confirm-run"}
        confirmed = confirm_page_development_plan(state)["build_task_plan"]
        task = next(task for task in confirmed["task_registry"].values()
                    if task["owner"] == "backend" and not task["dependencies"])
        task_id = task["id"]
        build_id = "build-" + "c" * 32
        digest = build_task_plan_sha256(confirmed)
        path = write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=confirmed)
        previous_failure = {"task_id": task_id, "owner": "backend", "status": "failed",
                            "failure_category": "network_error", "failure_reason": "上次模型连接中断"}
        binding = {"build_run_id": build_id, "build_run_plan_path": path, "build_run_plan_sha256": digest}
        write_build_execution_record(state, {**binding, "execution_run_id": "source", "thread_id": "removed-thread",
            "build_execution_scope": scope, "execution_stage": "finalized", "progress": {**binding,
                "active_run_id": "source", "build_execution_scope": scope, "build_summary": {"status": "awaiting_task_retry"},
                "tasks": [{**item, "status": "failed" if item["id"] == task_id else "pending"}
                          for item in confirmed["task_registry"].values()], "build_results": [previous_failure]}})
        advice = "先核对查询的空值处理"
        request = {"runId": "retry", "threadId": "independent-retry-thread", "request": "重试接口任务",
                   "forwardedProps": {"workspaceRoot": str(fixture.workspace), "pageDevelopment": {**target,
                       "action": "retry_task", "sourceRunId": "source", "taskId": task_id, "retryAdvice": advice}}}
        self.assertTrue(next(item for item in endpoint_artifact_overview(str(fixture.workspace), *target.values())["tasks"]
                             if item["id"] == task_id)["retryAdviceAvailable"])
        with patch("app.agents.create_agent_bundle"), \
                patch("app.graph.nodes.workspace_inspection.get_code_graph_manager", return_value=None), \
                patch("app.agents.data_source.generator.invoke_agent_with_tool_activity", return_value=json.dumps({
                    "task_results": [{**previous_failure, "failure_reason": "模型仍不可用", "summary": "重试未完成"}]})) as invoke:
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=lambda _: self.fail("不能重生成"))
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=request)])
        self.assertEqual(invoke.call_count, 1, frames[-3000:])
        content = invoke.call_args.args[1]["messages"][0]["content"]
        self.assertIn(advice, content)
        self.assertIn(previous_failure["failure_reason"], content)
        self.assertNotIn(advice, frames)
        self.assertNotIn(advice, repr(load_build_execution_record(state, "retry")))
        checkpoint = await graph.aget_state({"configurable": {"thread_id": request["threadId"]}})
        self.assertNotIn(advice, repr(checkpoint.values))
        self.assertEqual(checkpoint.values["build_execution_scope"], scope)

    async def completed_endpoint(self):
        """生成并确认本接口计划，保存一份等待单测的构建结果。"""
        from app.services.page_development_request import confirm_page_development_plan
        from app.workspace.task_documents import (
            write_build_execution_record, write_build_run_task_plan_json, build_task_plan_sha256,
        )
        fixture, _, payload, scope = await self.fixture()
        _, fields = page_development_inputs(str(fixture.workspace), payload["forwardedProps"]["pageDevelopment"])
        state = {"workspace": str(fixture.workspace), **fields, "owner_session_id": "session",
                 "active_thread_id": "new-thread", "active_run_id": "new-run"}
        confirmed = confirm_page_development_plan(state)["build_task_plan"]
        build_id = "build-" + "b" * 32
        write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=confirmed)
        write_build_execution_record(state, {"execution_run_id": "finished", "thread_id": "removed-thread",
            "build_execution_scope": scope, "build_run_id": build_id,
            "build_run_plan_sha256": build_task_plan_sha256(confirmed), "execution_stage": "finalized",
            "progress": {"build_summary": {"status": "completed"}, "tasks": list(confirmed["task_registry"].values())}})
        return fixture, state, scope, confirmed

    async def test_completed_endpoint_build_keeps_own_plan_for_unit_test(self):
        """接口 Build 完成后继续单测消费原计划与结果，不能借用另一接口或页面计划。"""
        from app.services.page_development_files import completed_page_build
        fixture, state, scope, confirmed = await self.completed_endpoint()
        overview = endpoint_artifact_overview(str(fixture.workspace), "orders-api", "orders.list")
        self.assertEqual((overview["flow"]["stage"], overview["flow"]["action"]), ("unit_test", "unit_test"))
        request = {"apiContractId": "orders-api", "endpointId": "orders.list", "action": "unit_test"}
        node, values = page_development_inputs(str(fixture.workspace), request)
        self.assertEqual(node, "unit_test")
        self.assertEqual(values["retry_source_run_id"], "finished")
        self.assertEqual(values["build_task_plan"]["task_registry"], confirmed["task_registry"])
        self.assertEqual(completed_page_build(state, "unit_test")[0], confirmed)
        self.assertIsNone(completed_page_build({**state, "build_execution_scope": {**scope, "targetId": "customers.list"}}, "unit_test"))

    async def test_finished_endpoint_must_replan_after_design_change(self):
        """仅修改本接口正式实现规则，原单测入口与旧执行均不得继续。"""
        from app.domain.api_design import EndpointApiDesign
        from app.workspace.endpoint_design_documents import read_endpoint_design, write_endpoint_design
        fixture, _, _, _ = await self.completed_endpoint()
        root = fixture.workspace
        target = {"apiContractId": "orders-api", "endpointId": "orders.list"}
        self.assertIn({"target": target, "flow": {"stage": "unit_test", "status": "pending",
                                                 "action": "unit_test"}}, development_outline(str(root)))
        design = read_endpoint_design(root, "orders-api", "orders.list")
        design["implementationDescription"] = "只查询尚未完成的订单。"
        write_endpoint_design(root, EndpointApiDesign.model_validate(design))
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        overview = endpoint_artifact_overview(str(root), "orders-api", "orders.list")
        self.assertEqual(overview["flow"], {"stage": "planning", "status": "needs_regeneration", "action": "redevelop"})
        self.assertIn({"target": target, "flow": overview["flow"]}, development_outline(str(root)))
        for decision in ("skip", "run"):
            with self.assertRaisesRegex(ValueError, "已失效"):
                page_development_inputs(str(root), {**target, "action": "unit_test", "unitTestDecision": decision})
        self.assertEqual(before, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()})
        node, fields = page_development_inputs(str(root), {**target, "action": "redevelop"})
        self.assertEqual(node, "inspect_workspace")
        self.assertNotIn("retry_source_run_id", fields)

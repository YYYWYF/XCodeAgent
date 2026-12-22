"""在隔离工作区验证设计、技术计划和两种错误输出，不访问真实模型或 OPS。"""

import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.agents.model_business_context import bind_model_action_run
from app.agents.main.technical_plan_fragment_retry import generate_fragment
from app.branding import WORKSPACE_ARTIFACT_DIR
from app.error_reporting import design, planning, sender
from app.graph.state import ProjectState
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
from app.services.run_workers import RunCancelledError
from app.services.ui_design_generation_task import generate_page_entry
from tests.test_application_planning_interrupts import _planning_stage_entry_test_graph, _resume_payload
from tests.test_ui_design_generation_pool import _task


class ReportingCase(unittest.TestCase):
    """各阶段共用本地模式配置和报文读取方法。"""

    def setUp(self):
        """隔离当前进程配置，禁止本地模式意外联网。"""
        self.enterContext(patch.dict(os.environ, {
            "DEVAGENTSTUDIO_ERROR_REPORT_ENABLED": "true",
            "DEVAGENTSTUDIO_ERROR_REPORT_MODE": "local",
            "DEVAGENTSTUDIO_ERROR_REPORT_URL": "https://ops.invalid/ops/error-log/report",
            "DEVAGENTSTUDIO_MOCK_USER_ID": "user-1",
            "DEVAGENTSTUDIO_MOCK_USER_NAME": "测试用户",
        }))
        self.enterContext(patch.object(sender, "_sender", None))
        self.addCleanup(sender.close)
        self.workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.state = {"workflow_scope": "application_planning", "project_id": "app-1",
                      "application_name": "测试应用", "active_run_id": "run-1", "active_thread_id": "thread-1"}

    def collect(self, operation):
        """等待后台队列输出，读取控制台中的单行 JSON。"""
        with self.assertLogs("uvicorn.error", level="INFO") as logs, patch.object(httpx.Client, "post") as post:
            sender.start()
            operation()
            sender.close()
            post.assert_not_called()
        return [json.loads(line.split("studio_error_report_local ", 1)[1]) for line in logs.output
                if "studio_error_report_local " in line]


class ErrorReportingTests(ReportingCase):
    """验证设计与计划采集入口及两种输出模式。"""

    def stream(self, node: str, operation):
        """通过真实 LangGraph 和 AG-UI 执行一个隔离的节点。"""
        builder = StateGraph(ProjectState)
        builder.add_node(node, operation)
        if node == "technical_planning_generate":
            def begin(_state):
                """保留真实计划的前置节点，以核对下一节点抛错时的归属。"""
                return {"phase": "technical_planning_begin", "status": "running"}

            builder.add_node("technical_planning_begin", begin)
            builder.add_edge(START, "technical_planning_begin")
            builder.add_edge("technical_planning_begin", node)
        else:
            builder.add_edge(START, node)
        builder.add_edge(node, END)
        graph = builder.compile(checkpointer=InMemorySaver())
        payload = {"runId": "run-1", "threadId": "thread-1", "message": "创建应用",
                   "forwardedProps": {"workspaceRoot": self.workspace, "editorMode": "frontend",
                                      "application": {"id": "app-1", "appName": "测试应用"}}}

        async def consume():
            """消费到终帧以触发工作流收尾。"""
            stream = build_application_page_planning_ag_ui_stream(graph=graph, payload=payload)
            try:
                return "".join([frame async for frame in stream])
            finally:
                await close_workflow_checkpointer_for_workspace(workspace=self.workspace, project_id="app-1")

        return asyncio.run(consume())

    def test_occurred_at_beijing_time(self):
        """同一个时间点按东八区展示，毫秒和时区偏移都保留。"""
        instant = datetime.fromisoformat("2026-12-18T03:20:46.526Z")
        with patch.object(design, "datetime") as clock:
            clock.now.side_effect = instant.astimezone
            record, = self.collect(lambda: design.report(
                design.capture_context(self.state, "requirements"), "workflow.run.failed", message="测试失败",
            ))
        self.assertEqual(record["occurredAt"], "2026-12-18T11:20:46.526+08:00")

    def test_design_workflow_failure(self):
        """模型异常仍生成失败事件，错误通道只记录一次。"""
        def fail(_state):
            """用本地异常代替模型请求。"""
            raise RuntimeError("模型访问失败 token=invalid-secret")

        def run():
            """检查工作流原有失败事件仍可消费。"""
            self.assertIn("workflow.run.failed", self.stream("requirements", fail))

        record, = self.collect(run)
        self.assertEqual(record["source"], "workflow.run.failed")
        self.assertEqual(record["nodeName"], "requirements")
        self.assertEqual(record["userId"], "user-1")
        self.assertEqual(record["projectId"], "app-1")
        self.assertEqual(record["applicationName"], "测试应用")
        self.assertEqual(record["runId"], "run-1")
        self.assertEqual(record["errorType"], "RuntimeError")
        self.assertIn("模型访问失败", record["errorMessage"])
        self.assertIn("in fail", record["stackTrace"])
        self.assertNotIn("invalid-secret", str(record))

    def test_plan_generation_failure(self):
        """在节点返回修复错误和展示错误时只生成一份完整报文。"""
        errors = [f"计划校验失败 {n}" for n in range(10)]

        def generate(_state):
            """以真实技术计划错误结构模拟修复失败。"""
            return {"phase": "technical_planning_generate", "status": "requires_user_input",
                    "technical_plan_repair_errors": errors, "clarification": {
                        "mode": "technical_plan_generation_error", "errors": errors[:8], "message": "技术规划校验失败"}}

        record, = self.collect(lambda: self.stream("technical_planning_generate", generate))
        self.assertEqual(record["nodeName"], "technical_planning_generate")
        self.assertEqual(record["errors"], errors)
        self.assertEqual(record["source"], "clarification.errors")

    def test_plan_generation_exception(self):
        """技术计划抛出的异常应归属生成节点，不能沿用上一节点名称。"""
        def fail(_state):
            """模拟生成任务在返回结果前失败。"""
            raise RuntimeError("技术计划模型不可用")

        record, = self.collect(lambda: self.stream("technical_planning_generate", fail))
        self.assertEqual(record["nodeName"], "technical_planning_generate")
        self.assertIn("技术计划模型不可用", record["errorMessage"])

    def test_plan_retry_recovers_before_node_returns(self):
        """技术规划片段第一次校验失败、第二次成功时，不生成中间失败报文。"""
        invoke = Mock(side_effect=["invalid", "{}"])

        def generate(_state):
            """执行真实的冲突行重试循环，只模拟模型返回和存储。"""
            generate_fragment({}, "page", "修改冲突行\n", invoke, dict, Mock(), label="测试",
                              parse=json.loads, context={"conflict_rows": [1]})
            return {"phase": "technical_planning_generate", "status": "running"}

        self.assertEqual(self.collect(lambda: self.stream("technical_planning_generate", generate)), [])
        self.assertEqual(invoke.call_count, 2)

    def test_fresh_errors_only(self):
        """区分文档确认、计划校验、编辑失败和正常问答、旧状态、取消及开发阶段。"""
        def submit():
            """向同一工作流提交不同节点增量。"""
            def update(node, **delta):
                """模拟当前节点的一次真实返回。"""
                delta.setdefault("status", "requires_user_input")
                planning.report_update(self.state, node, delta, thread_id="t", run_id="r")

            update("product_planning", clarification={"errors": ["配置不匹配"]})
            update("technical_planning_confirm", clarification={"errors": ["缺少依赖"]})
            update("technical_planning_review", technical_plan_edit_error="草稿已更新")
            update("technical_planning_generate", clarification={"questions": ["请补充修改范围"]})
            update("technical_planning_generate", status="running", technical_plan_repair_errors=["自动修复中"])
            update("technical_planning_generate", status="completed", technical_plan_repair_errors=["已自动修复"])
            update("design_chat_response", clarification={"errors": ["历史错误"]})
            design.report(design.capture_context(self.state, "requirements"), "workflow.run.failed",
                          exc=RunCancelledError("已取消"))
            self.state["workflow_scope"] = ""
            update("product_planning", clarification={"errors": ["其他阶段"]})

        self.assertEqual([r["errorMessage"] for r in self.collect(submit)], ["配置不匹配", "缺少依赖", "草稿已更新"])

    def test_ui_task(self):
        """后台生成保留提交者和生成代次，无上报上下文的任务仍可正常返回失败。"""
        def submit():
            """用同一异常分别执行带上下文和无上下文的任务。"""
            context = design.capture_context(self.state, "ui_confirmation")
            with bind_model_action_run("generation-1"), patch(
                "app.services.ui_design_generation_task.generate_page_react_code", side_effect=ValueError("页面生成失败")
            ), patch("app.services.ui_design_generation_task.logger.exception"):
                for snapshot in (context, None):
                    task = _task(self.workspace, self.workspace, design_report_context=snapshot)
                    self.assertEqual(generate_page_entry(task)["status"], "generation_failed")

        record, = self.collect(submit)
        self.assertEqual((record["pageId"], record["runId"], record["generationId"]), ("orders", "run-1", "generation-1"))

    async def read_missing_plan(self, run_id, *, confirmed=False, workspace=None):
        """即使跳过埋点，读取接口也应保留原失败响应。"""
        stream = build_application_page_planning_ag_ui_stream(
            graph=None, payload={"runId": run_id, "threadId": "read-thread", "forwardedProps": {
                "technicalPlanDocument": {"action": "read", "confirmed": confirmed,
                                          "workspaceRoot": workspace or self.workspace}}})
        self.assertIn("failed", "".join([frame async for frame in stream]))

    def test_action_failure(self):
        """独立技术文档读取失败可关联请求，动作失败响应保持原样。"""
        record, = self.collect(lambda: asyncio.run(self.read_missing_plan("read-1")))
        self.assertEqual(record["source"], "technical-plan-document")
        self.assertEqual(record["workspaceRoot"], self.workspace)
        self.assertEqual(record["action"], "read")

    def test_initial_plan_probe(self):
        """通过真实入口恢复规划；同一工作区首次生成期间的空文档探测才免报。"""
        async def run():
            """在生成请求的开始帧与结束帧之间插入独立的读取请求。"""
            graph = _planning_stage_entry_test_graph()
            thread = "plan-thread"
            config = {"configurable": {"thread_id": thread}}
            await graph.ainvoke({"active_thread_id": thread, "active_run_id": "first",
                                 "ui_designs": {"confirmation_status": "skipped"}}, config)
            pending = (await graph.aget_state(config)).tasks[0].interrupts[0].value
            payload = _resume_payload(thread_id=thread, run_id="generate", workspace=self.workspace,
                                      pending=pending, action="enter_planning")
            stream = build_application_page_planning_ag_ui_stream(graph=graph, payload=payload)
            probed = False
            try:
                async for frame in stream:
                    self.assertNotIn("RUN_ERROR", frame)
                    if not probed and "workflow.node.started" in frame:
                        probed = True
                        await self.read_missing_plan("probe")
                        await self.read_missing_plan("confirmed", confirmed=True)
                        with tempfile.TemporaryDirectory() as other:
                            await self.read_missing_plan("other", workspace=other)
                self.assertTrue(probed)
                await self.read_missing_plan("after")
            finally:
                await close_workflow_checkpointer_for_workspace(workspace=self.workspace)

        (Path(self.workspace) / WORKSPACE_ARTIFACT_DIR).mkdir()
        records = self.collect(lambda: asyncio.run(run()))
        self.assertEqual([row["runId"] for row in records], ["confirmed", "other", "after"])

    def test_plan_probe_preserves_real_failures(self):
        """生成期间权限错误、残缺文件、损坏索引以及提交后文件丢失仍上报。"""
        async def run():
            """模拟尚未生成、部分落盘、提交后丢失几种读取状态。"""
            state = {**self.state, "workspace": self.workspace}
            token = planning.begin_initial_plan(state, {"action": "enter_planning"}, "generate")
            self.assertIsNotNone(token)
            try:
                with patch.object(Path, "read_bytes", side_effect=PermissionError("拒绝访问")):
                    await self.read_missing_plan("denied")
                markdown = directory / "technical-plan.md"
                markdown.write_text("原文", encoding="utf-8")
                await self.read_missing_plan("partial")
                index = directory / "technical-plan.json"
                index.write_text("{", encoding="utf-8")
                await self.read_missing_plan("invalid")
                planning.end_initial_plan(token)
                markdown.unlink()
                index.unlink()
                await self.read_missing_plan("lost")
            finally:
                planning.end_initial_plan(token)

        directory = Path(self.workspace) / WORKSPACE_ARTIFACT_DIR / "drafts" / "plans"
        directory.mkdir(parents=True)
        records = self.collect(lambda: asyncio.run(run()))
        self.assertEqual([row["runId"] for row in records], ["denied", "partial", "invalid", "lost"])

    def test_identical_http_body_and_local_output(self):
        """HTTP 重试沿用同一份 JSON，控制台只打印一次完整报文。"""
        sample = {"recordId": "record-1", "source": "workflow.run.failed", "errorMessage": "模拟请求失败\n第二行"}
        self.assertEqual(self.collect(lambda: sender.submit(sample)), [sample])
        os.environ["DEVAGENTSTUDIO_ERROR_REPORT_MODE"] = "http"
        with self.assertLogs("uvicorn.error", level="INFO") as logs, patch.object(
            httpx.Client, "post", side_effect=[httpx.ConnectTimeout("connect"), httpx.Response(204)]
        ) as post:
            sender.start()
            sender.submit(sample)
            sender.close()
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0], post.call_args_list[1])
        self.assertEqual(post.call_args.args[0], os.environ["DEVAGENTSTUDIO_ERROR_REPORT_URL"])
        self.assertEqual(json.loads(post.call_args.kwargs["content"]), sample)
        self.assertIn("studio_error_report_sent", str(logs.output))
        bodies = [line.split("studio_error_report_local ", 1)[1] for line in logs.output
                  if "studio_error_report_local " in line]
        self.assertEqual(bodies, [post.call_args.kwargs["content"].decode("utf-8")])

    def test_model_diagnostics(self):
        """模型调用失败保留现有错误码和状态，后台任务可独立提取诊断。"""
        failure = RuntimeError("转发请求失败")
        failure.code = "REQUEST_AUTH_ERROR"
        failure.status_code = 401
        record, = self.collect(lambda: design.report(
            design.capture_context(self.state, "ui_confirmation"), "ui_design_generation_failed", exc=failure,
        ))
        self.assertEqual(record["errorCode"], "REQUEST_AUTH_ERROR")
        self.assertEqual(record["httpStatus"], 401)

    def test_http_configuration_failure_preserves_local_output(self):
        """HTTP 地址缺失时明确告警，继续打印且不发起网络请求。"""
        os.environ["DEVAGENTSTUDIO_ERROR_REPORT_MODE"] = "http"
        os.environ["DEVAGENTSTUDIO_ERROR_REPORT_URL"] = ""
        sample = {"recordId": "no-url", "errorMessage": "构建失败"}
        self.assertEqual(self.collect(lambda: sender.submit(sample)), [sample])

    def test_disabled_and_invalid_mode(self):
        """关闭或配置错误时不隐式切换到其他输出。"""
        os.environ["DEVAGENTSTUDIO_ERROR_REPORT_ENABLED"] = "false"
        sender.start()
        self.assertFalse(sender.enabled())
        os.environ["DEVAGENTSTUDIO_ERROR_REPORT_ENABLED"] = "true"
        os.environ["DEVAGENTSTUDIO_ERROR_REPORT_MODE"] = ""
        with self.assertLogs("uvicorn.error", level="WARNING"):
            sender.start()
        self.assertFalse(sender.enabled())

"""从工作台和独立协议的运行时边界验证错误报文。"""

import asyncio
from pathlib import Path
from threading import Event

from app.error_reporting import workbench
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.ag_ui_action_stream import AgUiActionResult, build_ag_ui_action_stream
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services import builtin_authorization_orchestrator as authorization
from app.services.builtin_authorization_task_store import AuthorizationTask, read_task, save_task
from tests.test_error_reporting import ReportingCase
from tests.test_workflow_run_control import _write_ready_workbench_lifecycle


class WorkbenchReportingTests(ReportingCase):
    """验证开发、测试、审查、验收和独立动作。"""

    def run_stream(self, *updates):
        """通过真实工作流协议消费模拟节点的增量结果。"""
        _write_ready_workbench_lifecycle(self.workspace)

        class Graph:
            """只替代耗时的业务执行，保留原协议和生命周期。"""

            async def astream(self, state, **kwargs):
                """输出节点增量或抛出未被节点处理的异常。"""
                for update in updates:
                    if isinstance(update, Exception):
                        raise update
                    yield "updates", update

        async def consume():
            """消费完整 SSE，确保原有失败帧仍被发送。"""
            payload = {"threadId": "t", "runId": "r", "messages": [{"role": "user", "content": "开发应用"}],
                       "forwardedProps": {"workspaceRoot": self.workspace}}
            try:
                return "".join([frame async for frame in build_workflow_ag_ui_stream(graph=Graph(), payload=payload)])
            finally:
                await close_workflow_checkpointer_for_workspace(workspace=self.workspace)

        frames = []
        records = self.collect(lambda: frames.append(asyncio.run(consume())))
        return records, frames[0]

    def test_build_and_failure_summary(self):
        """真实失败节点与汇总节点合计一条，定位到失败的任务。"""
        records, frames = self.run_stream(
            {"build": {"phase": "build", "status": "failed", "error": "构建失败",
                       "build_summary": {"status": "failed"},
                       "build_execution_slice": {"tasks": [
                           {"id": "task-1", "status": "failed", "failure_reason": "接口写入失败"},
                           {"id": "task-2", "status": "completed"},
                       ]}}},
            {"handle_failure": {"phase": "failed", "status": "failed", "error": "构建失败"}},
        )
        self.assertIn("RUN_FINISHED", frames)
        record, = records
        self.assertEqual(record["nodeName"], "build")
        self.assertEqual(record["projectId"], "app-control-tests")
        self.assertEqual(record["errors"], ["task-1 | 接口写入失败"])

    def test_failure_message_from_summary(self):
        """节点仅返回失败状态时，使用汇总的错误说明并保留实际节点名称。"""
        records, _ = self.run_stream(
            {"feature_verification": {"phase": "feature_verification", "status": "failed"}},
            {"handle_failure": {"phase": "failed", "status": "failed", "error": "功能验收未完成"}},
        )
        record, = records
        self.assertEqual((record["nodeName"], record["errorMessage"]), ("feature_verification", "功能验收未完成"))

    def test_runtime_exception(self):
        """工作台异常保留异常类型、线程、运行和原失败帧。"""
        records, frames = self.run_stream(RuntimeError("工作台执行中断"))
        self.assertIn("RUN_ERROR", frames)
        record, = records
        self.assertEqual((record["threadId"], record["runId"], record["errorType"]), ("t", "r", "RuntimeError"))
        self.assertIn("工作台执行中断", record["errorMessage"])

    def test_automatic_repair_succeeds(self):
        """同一 Run 自动修复成功时，保留协议结果，丢弃最初的失败埋点。"""
        records, frames = self.run_stream(
            {"unit_test": {"phase": "unit_test", "status": "failed", "error": "编译失败"}},
            {"unit_test_repair": {"phase": "unit_test_repair", "status": "in_progress"}},
            {"unit_test": {"phase": "unit_test", "status": "completed"}},
        )
        self.assertIn("RUN_FINISHED", frames)
        self.assertEqual(records, [])

    def test_waiting_for_manual_retry(self):
        """自动重试用尽转为人工重试时，记录最后一次实际失败原因。"""
        records, frames = self.run_stream(
            {"build": {"phase": "build", "status": "failed", "error": "首次失败"}},
            {"build": {"phase": "build", "status": "requires_user_input",
                       "tasks": [{"id": "task-a", "status": "failed", "failure_reason": "无法写入接口"}],
                       "build_summary": {"status": "awaiting_task_retry"}}},
        )
        self.assertIn("RUN_FINISHED", frames)
        record, = records
        self.assertEqual(record["source"], "build_summary")
        self.assertEqual(record["errors"], ["task-a | 无法写入接口"])

    def node(self, name, **update):
        """直接提交本次节点返回值，不使用历史状态补充错误。"""
        workbench.report_update(self.state, name, update, thread_id="t", run_id="r")

    def test_retry_and_preparation(self):
        """等待手动重试仍记录失败，局部重试只记录本次执行的失败任务。"""
        tasks = [{"id": key, "status": "failed", "failure_reason": "未写入"} for key in ("a", "b")]
        self.state = {"tasks": tasks}

        def run():
            """前置校验、正常确认和重试等待按各自语义处理。"""
            self.node("prepare_build_tasks", status="requires_user_input", clarification={
                "errors": ["TechnicalPlan 未确认"], "code": "build_prerequisite_not_ready"})
            self.node("prepare_build_tasks", status="requires_user_input", clarification={"message": "请确认"})
            self.node("build", phase="build", status="requires_user_input", tasks=tasks, build_summary={
                "status": "awaiting_task_retry", "retry_requested": True, "retry_task_ids": ["b"]})

        gate, retry = self.collect(run)
        self.assertEqual(gate["errorCode"], "build_prerequisite_not_ready")
        self.assertEqual(retry["errors"], ["b | 未写入"])

    def test_background_authorization_timeout(self):
        """权限任务超时都保存原业务状态，只有主动操作失败时上报一次。"""
        root = Path(self.workspace)

        def run():
            """让任务直接到达超时分支，不调用外部权限服务。"""
            for generation, manual in (("a" * 32, False), ("b" * 32, True)):
                task = AuthorizationTask(generation=generation, inputFingerprint="1" * 64, status="running",
                                         updatedAt="2026-12-18T10:00:00+08:00")
                save_task(root, task)
                clock = iter([0, 601])
                authorization._worker(root, generation, Event(), report_errors=manual, clock=lambda: next(clock))
                self.assertEqual(read_task(root).failureCategory, "timeout")

        record, = self.collect(run)
        self.assertEqual(record["generationId"], "b" * 32)
        self.assertEqual(record["errorCode"], "timeout")

    def test_degraded_authorization(self):
        """权限初始化允许继续构建时跳过埋点，节点实际失败仍保留页面及原因。"""
        self.state = {"build_execution_scope": {"type": "page", "targetId": "orders"}}
        failure = {"status": "failed", "message": "初始化失败", "failure_category": "schema_failed"}

        def run():
            """同一条子任务错误分别出现在可继续和不可继续的状态。"""
            self.node("authorization_bootstrap", status="completed", authorization_bootstrap_result=failure)
            self.node("builtin_authorization_bootstrap", status="completed", builtin_authorization_bootstrap_result=failure)
            self.node("authorization_bootstrap", status="failed", authorization_bootstrap_result=failure)

        record, = self.collect(run)
        self.assertEqual((record["errorCode"], record["pageId"]), ("schema_failed", "orders"))

    def test_checks_review_and_acceptance(self):
        """测试失败保留未通过的检查证据，审查和验收使用原节点原因。"""
        checks = [{"passed": True, "name": "正常检查"}, {"passed": False, "name": "后端编译", "evidence": "缺少模块"}]

        def run():
            """按阶段提供各自的实际结果结构。"""
            self.node("unit_test", status="failed", unit_test_results=checks, error="无法自动修复")
            self.node("integration_test", status="failed", test_results=checks, repair_task_plan={"reason": "已达上限"})
            self.node("small_task_repair", status="failed", message="修复失败")
            self.node("code_review", status="failed", code_review_repair_result={"failure": "审查模型不可用"})
            self.node("acceptance", phase="launch_project", status="failed",
                      launch_result={"status": "failed", "message": "启动超时"})

        unit, integration, repair, review, launch = self.collect(run)
        self.assertEqual(unit["errors"], ["后端编译 | 缺少模块"])
        self.assertEqual(integration["errors"], unit["errors"])
        self.assertEqual(integration["errorMessage"], "已达上限")
        self.assertEqual(repair["errorMessage"], "修复失败")
        self.assertEqual(review["errorMessage"], "审查模型不可用")
        self.assertEqual((launch["nodeName"], launch["errorMessage"]), ("launch_project", "启动超时"))

    def test_no_recovered_or_paused_failure(self):
        """自动修复后通过、暂停和等待验收均不生成错误。"""
        def run():
            """保留旧的失败字段，验证不会把它当成本轮错误。"""
            self.node("unit_test", status="in_progress", unit_test_next_action="unit_test_repair",
                      unit_test_results=[{"passed": False, "name": "编译"}])
            self.node("unit_test", status="completed", error="历史错误")
            self.node("build", status="requires_user_input", build_summary={"status": "paused"})
            self.node("acceptance", status="requires_user_input", message="等待验收")

        self.assertEqual(self.collect(run), [])

    async def action(self, name, key, action, result):
        """经过协议层调用一个独立动作，保留正常返回及异常两条路径。"""
        async def operation():
            """模拟已形成的业务结果。"""
            if isinstance(result, Exception):
                raise result
            return AgUiActionResult(data=result, message="完成")

        payload = {"threadId": "t", "runId": "r", "forwardedProps": {
            key: {"workspace": self.workspace, "action": action}}}
        stream = build_ag_ui_action_stream(payload=payload, event_name=name, state_key=key,
                                           run_id_prefix=name, operation=operation, error_message_prefix="失败",
                                           register_workspace_run=False)
        return "".join([frame async for frame in stream])

    def test_independent_actions(self):
        """新预览失败、对话返回失败、发布异常各一条，查询历史结果不重报。"""
        async def run():
            """连续读取和执行动作，确认异常不会污染正常响应。"""
            launch = {"launchResult": {"status": "failed", "message": "端口占用"}}
            await self.action("preview-runtime", "previewRuntime", "restart", launch)
            await self.action("preview-runtime", "previewRuntime", "get", launch)
            await self.action("conversation", "conversation", "send", {
                "status": "failed", "summary": {"phase": "conversation", "message": "执行失败"}})
            frames = await self.action("version-publish", "versionPublish", "publish", ValueError("推送失败"))
            self.assertIn("RUN_FINISHED", frames)
            await self.action("backend-logs", "backendLogs", "read", ValueError("调试接口"))

        launch, conversation, publish = self.collect(lambda: asyncio.run(run()))
        self.assertEqual((launch["action"], launch["errorMessage"]), ("restart", "端口占用"))
        self.assertEqual(conversation["errorMessage"], "执行失败")
        self.assertEqual(publish["workspaceRoot"], self.workspace)
        self.assertEqual(publish["source"], "version-publish")
        self.assertEqual(publish["errorMessage"], "推送失败")

    def test_automatic_queries_and_blocking_check(self):
        """后台探测失败仍返回原失败帧，创建时的分支检查失败才上报。"""
        async def run():
            """用同一异常区分自动读取和主动提交。"""
            for event, key, action in (
                ("repository-branch", "repositoryBranch", "list"),
                ("application-lifecycle", "applicationLifecycle", "get"),
                ("ui-design-generation", "uiDesignGeneration", "get"),
                ("preview-runtime", "previewRuntime", "watch"),
                ("repository-branch", "repositoryBranch", "check"),
            ):
                frames = await self.action(event, key, action, ValueError("读取失败"))
                self.assertIn('"failed"', frames)

        record, = self.collect(lambda: asyncio.run(run()))
        self.assertEqual((record["source"], record["action"]), ("repository-branch", "check"))

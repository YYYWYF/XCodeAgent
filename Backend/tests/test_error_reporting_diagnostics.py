"""在现有错误报文上验证结构化规划问题、异常链和节点诊断。"""

import asyncio
from unittest.mock import AsyncMock

from app.error_reporting import actions, design, workbench
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services import planning_run
from app.services.dag_planning_orchestrator import DagPlanningError
from app.services.global_repair_orchestrator import run_global_repair_loop
from app.services.model_transmit_client import ModelTransmitError
from app.services.planning_failure_diagnostic import planning_failure_evidence
from app.services.planning_run_controller import PlanningRunController
from app.services.unit_generation_requirements_contracts import GenerationRequirementsError
from tests.planning_run_fixtures import AT, UNIT, issue, ready, repair_decision, run
from tests.test_error_reporting import ReportingCase
from tests.test_workflow_run_control import _write_ready_workbench_lifecycle


class ErrorDiagnosticsTests(ReportingCase):
    """通过真实报文构造与本地输出检查诊断，不请求模型或 OPS。"""

    def blocked(self):
        """让生产修复循环在同一批次遇到可修复项和不可修复项。"""
        state = ready(planning_run.begin_generation(run(), at=AT))
        controller = PlanningRunController(state, {"workspace": self.workspace})
        blocker = issue(level="global", retryable=False).model_copy(update={
            "code": "GLOBAL_TASK_ID_COLLISION", "unit_ids": (UNIT,), "task_ids": ("orders-1",),
            "message": "任务标识重复", "details": {"conflicts": ["orders-1"], "token": "secret-example"},
        })
        retry = issue(UNIT, level="global").model_copy(update={"code": "GLOBAL_CONTRACT_VIOLATION"})
        regenerate = AsyncMock()
        decision = asyncio.run(run_global_repair_loop(
            controller, validate_global=AsyncMock(return_value=repair_decision(retry, blocker)),
            regenerate_round=regenerate,
        ))
        regenerate.assert_not_awaited()
        return DagPlanningError(decision.issues, controller.snapshot)

    def test_blocked_uses_real_final_batch_once(self):
        """保留原始中文提示和主码，具体原因、任务和重试轮次只从当次校验提取。"""
        exc = self.blocked()
        snapshot = exc.snapshot
        before = snapshot.model_dump(mode="json")
        evidence = planning_failure_evidence(snapshot, source_run_id=snapshot.workflow_run_id,
                                             source_thread_id=snapshot.thread_id)
        _write_ready_workbench_lifecycle(self.workspace)

        class FailingGraph:
            """将修复循环产生的真实异常交给工作流协议。"""

            async def astream(self, *_args, **_kwargs):
                """模拟规划无法通过全局校验的终态。"""
                raise exc
                yield

        async def consume():
            """核对原有前端响应仍只包含业务提示，具体诊断仅进入错误报文。"""
            payload = {"threadId": snapshot.thread_id, "runId": snapshot.workflow_run_id,
                       "messages": [{"role": "user", "content": "生成执行计划"}],
                       "forwardedProps": {"workspaceRoot": self.workspace}}
            try:
                stream = build_workflow_ag_ui_stream(graph=FailingGraph(), payload=payload)
                frames = "".join([frame async for frame in stream])
                self.assertIn("RUN_ERROR", frames)
                self.assertIn(evidence.user_message, frames)
                self.assertNotIn("允许自动修复=否", frames)
                self.assertNotIn("secret-example", frames)
            finally:
                await close_workflow_checkpointer_for_workspace(workspace=self.workspace)

        record, = self.collect(lambda: asyncio.run(consume()))
        self.assertEqual(snapshot.model_dump(mode="json"), before)
        self.assertEqual(record["errorCode"], "GLOBAL_REPAIR_BLOCKED")
        self.assertEqual(record["errorMessage"], evidence.user_message)
        self.assertIn("GLOBAL_TASK_ID_COLLISION", record["diagnosticMessage"])
        self.assertIn("任务标识重复", record["diagnosticMessage"])
        self.assertIn("全局修复轮次=0", record["diagnosticMessage"])
        self.assertEqual(len(record["errors"]), 2)
        item, = [text for text in record["errors"] if "GLOBAL_TASK_ID_COLLISION" in text]
        for text in (UNIT, "orders-1", "允许自动修复=否", "conflicts", "[REDACTED]"):
            self.assertIn(text, item)
        self.assertNotIn("secret-example", str(record))

    def test_snapshot_only_and_identity(self):
        """仅快照携带最终问题时也能展开，同时排除此前修复轮次以及其他运行。"""
        snapshot = self.blocked().snapshot.model_copy(update={"global_issues": (
            issue(level="global").model_copy(update={"code": "PAST_ISSUE"}),)})
        exc = DagPlanningError((snapshot.failure,), snapshot)

        def emit():
            """相同快照分别传给本次运行及两个不匹配的上下文。"""
            for run_id, thread_id in [(snapshot.workflow_run_id, snapshot.thread_id),
                                      ("other", snapshot.thread_id), (snapshot.workflow_run_id, "other")]:
                design.report({"runId": run_id, "threadId": thread_id}, "workflow.run.failed",
                              exc=exc, message="执行计划生成失败")

        first, *others = self.collect(emit)
        self.assertEqual(len(first["errors"]), 2)
        self.assertNotIn("PAST_ISSUE", str(first))
        for other in others:
            self.assertNotIn("errors", other)
            self.assertNotIn("orders-1", str(other))

    def test_new_issue_code_without_snapshot(self):
        """前置校验没有运行快照，新错误码及同码不同任务仍可区分。"""
        first = issue(level="pre_generation", retryable=False).model_copy(update={
            "code": "NEW_RULE", "task_ids": ("task-a",), "message": "输入不满足规则"})
        second = first.model_copy(update={"task_ids": ("task-b",)})
        error = GenerationRequirementsError((first, second))
        record, = self.collect(lambda: design.report({"runId": "r"}, "workflow.run.failed", exc=error))
        self.assertIn("NEW_RULE", record["diagnosticMessage"])
        self.assertEqual(len(record["errors"]), 2)
        self.assertIn("task-a", record["errors"][0])
        self.assertIn("task-b", record["errors"][1])

    def test_wrapped_model_failure(self):
        """外层业务描述不变，底层模型错误补齐状态码和来源。"""
        def emit():
            """模拟业务代码保留原始异常并转换提示。"""
            try:
                try:
                    raise ModelTransmitError("认证被拒绝", code="REQUEST_AUTH_ERROR", status_code=401)
                except ModelTransmitError as error:
                    raise RuntimeError("文档生成失败") from error
            except RuntimeError as exc:
                design.report({"runId": "r"}, "workflow.run.failed", exc=exc)

        record, = self.collect(emit)
        self.assertEqual(record["errorMessage"], "文档生成失败")
        self.assertEqual(record["errorType"], "RuntimeError")
        self.assertEqual((record["provider"], record["model"], record["httpStatus"]), ("transmit", "studio-model", 401))
        self.assertIn("REQUEST_AUTH_ERROR", record["diagnosticMessage"])
        self.assertIn("认证被拒绝", record["diagnosticMessage"])
        self.assertIn("in emit", record["stackTrace"])

    def test_returned_node_diagnostics(self):
        """只有本轮修复失败进入报文，预览异常与工作流启动失败共用同一份证据。"""
        old = {"taskId": "old", "status": "failed", "failureReason": "旧失败"}
        current = {"taskId": "new", "status": "failed", "failureReason": "写入失败"}
        launch = {"status": "failed", "failed_stage": "frontend_start", "message": "启动失败", "diagnostics": [
            {"stage": "frontend_start", "category": "compile", "message": "缺少模块",
             "location": {"path": "index.ts", "line": 12}, "command": {"exitCode": 1}}]}

        def emit():
            """模拟节点和独立动作已经形成的失败响应。"""
            workbench.report_update({"small_task_results": [old]}, "small_task_repair",
                                    {"status": "failed", "small_task_results": [old, current]}, thread_id="t", run_id="r")
            workbench.report_update({}, "acceptance", {"status": "failed", "launch_result": launch},
                                    thread_id="t", run_id="r")
            actions.report_action({}, "preview-runtime", "previewRuntime", {"action": "restart", "launchResult": launch})

        repair, acceptance, preview = self.collect(emit)
        self.assertEqual(repair["errors"], ["new | 写入失败"])
        self.assertEqual(acceptance["errors"], preview["errors"])
        self.assertIn("index.ts:12", preview["errors"][1])
        self.assertIn("exitCode=1", preview["errors"][1])

    def test_build_and_gate_diagnostics(self):
        """开发前置校验保留原提示和规则，构建仅补齐当前失败任务的执行原因。"""
        def emit():
            """通过工作台入口提交节点已有的校验对象与构建结果。"""
            workbench.report_update({}, "prepare_build_tasks", {
                "status": "requires_user_input",
                "clarification": {"message": "基线校验失败", "errors": ["缺少文件"],
                                  "issues": [issue(retryable=False).model_dump(mode="json")]},
            }, thread_id="t", run_id="r")
            workbench.report_update({}, "build", {
                "status": "failed", "error": "构建失败",
                "build_execution_slice": {"tasks": [{"id": "a", "status": "failed"}]},
                "build_results": [
                    {"task_id": "other", "status": "failed", "failure_reason": "其他页面"},
                    {"task_id": "a", "status": "failed", "failure_reason": "写入失败", "message": "写入失败"},
                ],
            }, thread_id="t", run_id="r")

        gate, build = self.collect(emit)
        self.assertEqual(gate["errorMessage"], "基线校验失败")
        self.assertEqual(gate["errors"][0], "缺少文件")
        self.assertIn("TEST_FATAL", gate["errors"][1])
        self.assertEqual(build["errors"], ["a | 写入失败"])

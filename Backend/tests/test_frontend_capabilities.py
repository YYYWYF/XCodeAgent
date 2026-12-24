"""当前工具能力、执行授权及拒绝恢复的离线功能验证。"""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deepagents.backends import StateBackend
from langchain_core.messages import AIMessage, ToolMessage

from app.agents.frontend.agent import create_frontend_agent
from app.agents.frontend.capabilities import current_tool_names, registered_tool_names
from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.retry_guard import FRONTEND_MAX_TASK_FAILURES, FrontendTaskRetryExhausted
from app.agents.frontend.task_packet import PAGE
from tests import test_frontend_build_harness as harness
from tests.test_frontend_fixed_history import ToolCaptureModel
from tests.test_frontend_build_execution import _packet, _PAGE, _create_file


class FrontendCapabilityTests(unittest.TestCase):
    """共用真实图与中间件，不运行模型服务或性能测试。"""

    def setUp(self):
        """建立独立页面作用域 fixture。"""
        self.fixture = harness.FrontendBuildHarnessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_each_real_model_request_binds_only_current_capabilities(self):
        """实际绑定随四步变化，晚期控制工具和早期写入均不提前暴露。"""
        for mode in ("sync", "async"):
            scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
            model = ToolCaptureModel(responses=[
                *[harness.turn(harness.call("advance_frontend_step", str(i), task_id=PAGE,
                                           completion_evidence="职责已核对")) for i in range(3)],
                AIMessage(content="核对中")], cache=False)
            agent = create_frontend_agent(model, str(self.fixture.root), build_scope=scope,
                                          user_skills_backend=StateBackend(), agent_memory_backend=StateBackend())
            with patch.object(scope.checks, "run", return_value=[]):
                self.fixture.invoke(agent, mode)
            for step, schemas in enumerate(model.schemas, 1):
                scope.step = step
                names = {tool["function"]["name"] for tool in schemas}
                self.assertEqual(names, current_tool_names(scope))
                self.assertLessEqual(names, registered_tool_names(scope))
                self.assertEqual("write_file" in names, step in {2, 3})
                self.assertEqual("grep" in names, step == 1)
                self.assertEqual("complete_frontend_task" in names, step == 4)
                self.assertEqual("advance_frontend_step" in names, step < 4)
                if step in {1, 4}:
                    with self.assertRaisesRegex(ValueError, "当前步骤不允许"):
                        scope.authorize("write_file", _PAGE)

    def test_authorized_alternative_read_resolves_only_corresponding_denial(self):
        """同路径 read_file 成功关闭 grep 拒绝，但保留独立依赖与写入失败。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.step = 2
        path = "/.devagentstudio/builtin-skills/frontend-engineering-standards/references/component-patterns.md"
        request = SimpleNamespace(tool_call=harness.call("grep", "denied", path=path, pattern="pagination"))
        denied = scope.retry.process(request, ToolMessage(content="本步不允许 grep", status="error", tool_call_id="denied"), denied=True)
        feedback = json.loads(denied.content.split("\n")[-1])
        self.assertIn("read_file", feedback["next_action"])
        independent = (PAGE, "file_version_conflict", _PAGE)
        scope.retry.fail(independent, "版本变化")
        request.tool_call = harness.call("read_file", "recovery", file_path=path)
        scope.retry.process(request, ToolMessage(content="1\tverified", tool_call_id="recovery"))
        self.assertEqual(set(scope.retry.failures), {independent})
        self.assertFalse(scope.retry.recovery_targets)

    def test_recovery_path_changes_cannot_escape_task_budget(self):
        """独立失败链仍有整任务上限，换路径不能无限重试。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        scope.step = 2
        for i in range(FRONTEND_MAX_TASK_FAILURES - 1):
            scope.retry.fail((PAGE, "permission_denied", "read_file", f"/different-{i}"), "拒绝", tool="read_file")
        with self.assertRaises(FrontendTaskRetryExhausted):
            scope.retry.fail((PAGE, "permission_denied", "read_file", "/last"), "拒绝", tool="read_file")
        self.assertEqual(scope.retry.termination["code"], "task_recovery_exhausted")

    def test_text_control_claim_is_corrected_without_fabricating_receipt(self):
        """模型文字宣称推进后必须真实调用，成功推进才解除协议纠正链。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        agent, model = self.fixture.agent(scope, [AIMessage(content="我将调用 advance_frontend_step。"),
            harness.turn(harness.call("advance_frontend_step", "actual", task_id=PAGE, completion_evidence="核对完成")),
            AIMessage(content="继续实施")])
        result = self.fixture.invoke(agent)
        self.assertEqual(len(model.inputs), 3)
        self.assertEqual(scope.step, 2)
        self.assertFalse(scope.retry.failures)
        self.assertEqual(sum(isinstance(m, ToolMessage) and m.tool_call_id == "actual" for m in result["messages"]), 1)

    def test_repeated_text_control_claim_stops_with_bounded_budget(self):
        """连续假称控制调用不会无限生成模型请求。"""
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
        agent, model = self.fixture.agent(scope, [AIMessage(content="调用 advance_frontend_step") for _ in range(5)])
        with self.assertRaises(FrontendTaskRetryExhausted):
            self.fixture.invoke(agent)
        self.assertEqual(len(model.inputs), 4)
        self.assertEqual(scope.step, 1)
        self.assertFalse(scope.completed_reports)

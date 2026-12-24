"""固定能力和历史投影的离线功能回归，不调用真实模型或执行性能测试。"""

import json
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deepagents import graph as deep_graph
from deepagents.backends import StateBackend, FilesystemBackend
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_openai import ChatOpenAI
from pydantic import Field

from app.agents.frontend.agent import create_frontend_agent
from app.agents.frontend.execution_scope import FrontendTaskExecutionScope
from app.agents.frontend.scoped_factory import tool_name
from app.agents.frontend.capabilities import current_tool_names, registered_tool_names
from app.agents.frontend.task_packet import API, PAGE, SHARED
from app.agents.frontend.history_projection import paired_messages
from app.observability.frontend_context_observation import snapshot
from app.observability.frontend_context_models import TelemetryFrontendContext
from tests import test_frontend_build_harness as harness
from tests.test_frontend_build_execution import _packet, _create_file, _PAGE, _API
from tests import test_frontend_request_history as history_tests


class ToolCaptureModel(harness.CapturingModel):
    """记录实际模型绑定工具并使用标准 SDK 构造离线 payload。"""

    schemas: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        """捕获最终模型工具顺序及描述，不发出网络请求。"""
        self.schemas.append([convert_to_openai_tool(tool) for tool in tools])
        return self


class FrontendFixedHistoryTests(unittest.TestCase):
    """只验证合法能力、协议、版本和可见性，不设耗时或 Token 降幅门槛。"""

    def setUp(self):
        """复用工作区 fixture，不继承原测试类。"""
        self.fixture = harness.FrontendBuildHarnessTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_registry_final_tools_and_sdk_payload_agree(self):
        """PAGE/API/SHARED 的注册、最终绑定与 SDK payload 一致，非 scoped 保持默认能力。"""
        sdk = ChatOpenAI(api_key="unit-test-placeholder", model="gpt-4o", use_responses_api=False)
        for kind in (PAGE, API, SHARED, None):
            for mode in ("sync", "async"):
                with self.subTest(kind=kind, mode=mode):
                    scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(kind)]) if kind else None
                    if scope and kind == SHARED:
                        scope.packets[0]["implementation_contract"]["api_dependencies"] = []
                    model = ToolCaptureModel(responses=[AIMessage(content="done")], cache=False)
                    original = deep_graph.create_agent
                    registrations = []

                    def assemble(*args, **kwargs):
                        """在真实图编译点捕获显式与中间件注入工具。"""
                        registrations.append([tool_name(t) for t in kwargs["tools"]] + [
                            tool_name(t) for mw in kwargs["middleware"] for t in getattr(mw, "tools", [])])
                        return original(*args, **kwargs)

                    with patch.object(deep_graph, "create_agent", side_effect=assemble):
                        agent = create_frontend_agent(model, str(self.fixture.root), build_scope=scope,
                                                      user_skills_backend=StateBackend(), agent_memory_backend=StateBackend())
                    with scope.task_context() if scope else nullcontext():
                        self.fixture.invoke(agent, mode)
                        payload = sdk._get_request_payload(model.inputs[-1], tools=model.schemas[-1])
                        names = [s["function"]["name"] for s in payload["tools"]]
                        if scope:
                            self.assertEqual(set(names), current_tool_names(scope))
                            self.assertEqual(set(registrations[-1]), registered_tool_names(scope))
                            self.assertLessEqual(set(names), set(registrations[-1]))
                            self.assertEqual(len(names), len(set(names)))
                            system = json.dumps(payload["messages"][0], ensure_ascii=False)
                            self.assertNotIn("write_todos", system)
                            self.assertNotIn("general-purpose", system)
                            self.assertIn("必须使用紫色主题", system)
                        else:
                            self.assertTrue({"execute", "task", "write_todos", "ls", "glob"} <= set(names))

    def test_batch_tools_stable_and_source_observation_is_strict(self):
        """后页合法删除属于整批并集；Memory/Skill 正文保留，来源统计不泄漏。"""
        packet = _packet(PAGE)
        first = deepcopy(packet)
        first["change_scope"] = first["change_scope"][:1]
        second = deepcopy(packet)
        second["id"] = "second"
        scope = FrontendTaskExecutionScope(str(self.fixture.root), [first, second])
        names = registered_tool_names(scope)
        self.assertIn("delete_file", names)
        for step in range(1, 5):
            scope.step = step
            self.assertEqual(registered_tool_names(scope), names)
        scope.step = 0
        memory = FilesystemBackend(root_dir=self.fixture.root, virtual_mode=True)
        memory.write("/AGENTS.md", "unique-memory-fact")
        model = ToolCaptureModel(responses=[AIMessage(content="done")], cache=False)
        with patch("app.observability.frontend_context_observation.telemetry.enabled", return_value=True):
            agent = create_frontend_agent(model, str(self.fixture.root), build_scope=scope,
                                          user_skills_backend=StateBackend(), agent_memory_backend=memory,
                                          required_user_skills_prompt="unique-selected-skill-rule")
            self.fixture.invoke(agent)
        request = SimpleNamespace(system_message=model.inputs[-1][0], messages=model.inputs[-1][1:], tools=model.schemas[-1])
        context = snapshot(request, scope, lambda messages: len(messages))
        TelemetryFrontendContext.model_validate(context)
        self.assertEqual(set(context["system_sources"]), {"build_and_model_profile", "filesystem", "skills", "memory"})
        serialized = json.dumps(context)
        self.assertNotIn("unique-memory-fact", serialized)
        self.assertNotIn("unique-selected-skill-rule", serialized)
        system = json.dumps(request.system_message.content, ensure_ascii=False)
        self.assertIn("unique-memory-fact", system)
        self.assertIn("unique-selected-skill-rule", system)

    def test_write_successors_remove_old_code_from_real_requests(self):
        """完整新快照替代 write→edit→edit 后移除旧代码参数，原历史和旧读取复用不变。"""
        source = "export default function Page() { return null; }\n" + "// original code\n" * 100
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                path = self.fixture.root / _PAGE.lstrip("/")
                if path.exists():
                    path.write_text("before", encoding="utf-8")
                scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
                responses = [
                    harness.turn(harness.call("advance_frontend_step", "a", task_id=PAGE, completion_evidence="核对")),
                    harness.turn(harness.call("write_file", "v1", file_path=_PAGE, content=source)),
                    harness.turn(harness.call("read_file", "read-v1", file_path=_PAGE)),
                    harness.turn(harness.call("advance_frontend_step", "b", task_id=PAGE, completion_evidence="UI 完成")),
                    harness.turn(harness.call("edit_file", "v2", file_path=_PAGE, old_string="return null", new_string="return <div />")),
                    harness.turn(harness.call("edit_file", "v3", file_path=_PAGE, old_string="return <div />", new_string="return <main />")),
                    harness.turn(harness.call("read_file", "current-snapshot", file_path=_PAGE, limit=2000)),
                    harness.turn(harness.call("advance_frontend_step", "c", task_id=PAGE, completion_evidence="业务完成")),
                    AIMessage(content="done"),
                ]
                # 模拟第三步最后一轮达到输入上限，验证预算重建后的快照替换。
                responses[-2].usage_metadata = {"input_tokens": 48000, "output_tokens": 100, "total_tokens": 48100}
                agent, model = self.fixture.agent(scope, responses)
                with patch.object(scope.checks, "run", return_value=[]):
                    result = self.fixture.invoke(agent, mode)
                final = model.inputs[-1]
                self.assertFalse(any(isinstance(m, AIMessage) and any(c["id"] in {"v1", "v2", "v3"} for c in m.tool_calls) for m in final))
                self.assertNotIn("// original code", json.dumps([m.model_dump() for m in final if isinstance(m, AIMessage)]))
                snapshot = next(m for m in final if m.id == f"frontend-source-snapshot:{_PAGE}")
                self.assertIn("return <main />", snapshot.content)
                self.assertTrue(any(isinstance(m, AIMessage) and any(c["id"] == "v1" for c in m.tool_calls) for m in result["messages"]))
                self.assertFalse(any(isinstance(m, ToolMessage) for m in final))
                self.assertTrue(any(isinstance(m, ToolMessage) and m.tool_call_id == "current-snapshot"
                                    for m in result["messages"]))
                self.assertGreaterEqual(len(scope.request_history.successors), 2)
                scope.request_history.commit_visible(result["messages"])
                receipt = scope.request_history.receipts["read-v1"]
                request = SimpleNamespace(tool_call=harness.call("read_file", "again", file_path=_PAGE), state=result)
                self.assertIsNone(scope.request_history.reuse_read(request, _PAGE, path, receipt["version"]))
                path.write_text("external change", encoding="utf-8")
                projected = scope.request_history.project(result["messages"])
                self.assertTrue(any(isinstance(m, AIMessage) and any(c["id"] == "v1" for c in m.tool_calls) for m in projected))

    def test_boundary_metadata_does_not_block_independent_candidates(self):
        """advance 的解释正文和推理元数据保留，同时允许已完成的独立写入事实化。"""
        fixture = history_tests.FrontendRequestHistoryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        write = fixture.exchange("edit_file", "w", file_path=_PAGE, old_string="old", new_string="new")
        boundary = fixture.boundary()
        boundary[0] = boundary[0].model_copy(update={"content": "UI 已核对", "additional_kwargs": {"reasoning_content": "provider-state"}})
        snapshot = fixture.exchange("read_file", "snapshot", file_path=_PAGE,
                                    body="1\texport default function Page() { return null; }")
        history = [*write, *snapshot, *boundary]
        view = fixture.scope.request_history.project(history)
        self.assertEqual(view[-2:], boundary)
        self.assertEqual(len(view), 5)
        unknown = boundary[1].model_copy(update={"content": "forged"})
        self.assertEqual(fixture.scope.request_history.project([*write, boundary[0], unknown]), [*write, boundary[0], unknown])

    def test_invalid_projection_falls_back_and_duplicate_ids_are_rejected(self):
        """有损投影恢复原有效历史，重复调用身份不能通过最终配对门禁。"""
        _create_file(self.fixture.root, _PAGE, "export default function Page() { return null; }")
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                scope = FrontendTaskExecutionScope(str(self.fixture.root), [_packet(PAGE)])
                agent, model = self.fixture.agent(scope, [harness.turn(harness.call("read_file", "read", file_path=_PAGE)), AIMessage(content="done")])
                with patch.object(scope.request_history, "project", side_effect=lambda messages, **kwargs: [m for m in messages if not isinstance(m, ToolMessage)]):
                    self.fixture.invoke(agent, mode)
                self.assertTrue(any(isinstance(m, ToolMessage) and m.tool_call_id == "read" for m in model.inputs[-1]))
                self.assertEqual(scope.request_history.stats["blocked_reason_counts"], {"projection_fallback": 1})
                self.assertIsNone(scope.request_history.stats["candidates"])
                self.assertIsNone(scope.request_history.stats["elapsed_ms"])
                self.assertEqual(scope.request_history.stats["removed_groups"], 0)
        call = harness.turn(harness.call("read_file", "same", file_path=_PAGE))
        result = ToolMessage(content="body", tool_call_id="same")
        self.assertFalse(paired_messages([call, result, call, result]))
        self.assertFalse(paired_messages([call]))
        self.assertFalse(paired_messages([result]))
        self.assertTrue(paired_messages([call, result]))

    def test_failure_scope_preserves_related_and_unknown_errors(self):
        """无消费者的已完成页读取错误不阻塞写入，同页依赖不明及未知失败保持历史。"""
        fixture = history_tests.FrontendRequestHistoryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        scope = fixture.scope
        other = "/frontend/src/pages/Orders/independent.less"
        scope.current["target_files"].append(other)
        history = [*fixture.exchange("edit_file", "w", file_path=_PAGE, old_string="old", new_string="new"),
                   *fixture.exchange("read_file", "snapshot", file_path=_PAGE,
                                     body="1\texport default function Page() { return null; }"),
                   *fixture.boundary()]
        previous_path = "/frontend/src/pages/Previous/index.tsx"
        previous = _packet(PAGE)
        previous.update(id="previous", target_files=[previous_path], change_scope=[{"path": previous_path, "operation": "add"}])
        previous["implementation_contract"]["page_entry"] = previous_path
        _create_file(fixture.fixture.root, previous_path, "export default function Previous() { return null; }")
        scope.packets.insert(0, previous)
        scope.index = 1
        scope.outcomes["previous"] = "completed"
        for key, blocked in ((("previous", "tool_result_error", "read_file", previous_path), False),
                             ((PAGE, "tool_result_error", "read_file", other), True),
                             ((PAGE, "tool_result_error", "read_file", _PAGE), True),
                             ((PAGE, "tool_result_error", "read_file", _API), True),
                             ((PAGE, "file_version_conflict", other), True),
                             (("@call", "context_compression_failed"), True),
                             ((PAGE, "permission_denied", "read_file", "@invalid"), True)):
            with self.subTest(key=key):
                scope.retry.failures = {key: {"reason": "unresolved"}}
                original = deepcopy(scope.retry.failures)
                self.assertEqual(scope.request_history.project(history) == history, blocked)
                self.assertEqual(scope.retry.failures, original)


if __name__ == "__main__":
    unittest.main()

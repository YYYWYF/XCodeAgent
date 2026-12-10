"""按产物提交单测选择，不依赖原会话或 checkpoint。"""

import unittest
from unittest.mock import patch

from pydantic import ValidationError
from langgraph.checkpoint.memory import InMemorySaver

from app.graph.workflow import build_graph
from app.graph.subgraphs.testing import unit_test_confirmation, _route_unit_test_confirmation
from app.protocols.workflow.definition import workflow_capabilities
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.application_lifecycle import load_application_lifecycle
from app.services.code_graph.models import CodeGraphProgress
from app.services.page_development_request import PageDevelopmentRequest, confirm_page_development_plan, page_development_inputs
from app.services.workspace_inspector import inspect_workspace as inspect_workspace_service
from app.workspace.task_documents import write_build_execution_record, write_build_run_task_plan_json, build_task_plan_sha256
from tests import test_page_development
from tests.test_workflow_ag_ui import _decode_agent_process_frames, _decode_workflow_run_frames


class ArtifactUnitTestDecisionTests(unittest.IsolatedAsyncioTestCase):
    """使用真实当前成果、AG-UI 和 Graph，仅替换模型及单测命令执行。"""

    async def test_page_and_endpoint_decisions_start_original_unit_gate_without_old_session(self):
        """执行与跳过按完整目标提交，原单测门禁直接消费决定，节点结束后才写稳定结论。"""
        for target, scope in [({"pageId": "orders"}, {"type": "page", "targetId": "orders"}),
                              ({"apiContractId": "orders-api", "endpointId": "orders.list"},
                               {"type": "endpoint", "targetId": "orders.list", "apiContractId": "orders-api"})]:
            for decision in ("run", "skip"):
                with self.subTest(target=target, decision=decision):
                    fixture, pending, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self, scope)
                    identity = pending["draft_identity"]
                    state = confirm_page_development_plan({"workspace": str(fixture.workspace),
                        "build_execution_scope": scope, "selectedPageId": target.get("pageId", ""),
                        "selected_endpoint_id": target.get("endpointId", ""),
                        "selected_api_contract_id": target.get("apiContractId", ""),
                        "owner_session_id": "old-owner", "active_run_id": "finished-build", "active_thread_id": "old-thread",
                        "build_task_plan_confirmation": {"action": "confirm", "planning_run_id": identity["planning_run_id"],
                                                         "draft_digest": identity["draft_digest"]}})
                    build_id = "build-" + "b" * 32
                    write_build_run_task_plan_json(state, build_run_id=build_id, build_task_plan=state["build_task_plan"])
                    write_build_execution_record(state, {"execution_run_id": "finished-build", "thread_id": "removed-thread",
                        "build_execution_scope": scope, "build_run_id": build_id,
                        "build_run_plan_sha256": build_task_plan_sha256(state["build_task_plan"]),
                        "execution_stage": "finalized", "progress": {"build_summary": {"status": "completed"}}})
                    request = {**target, "action": "unit_test", "unitTestDecision": decision}
                    node, values = page_development_inputs(str(fixture.workspace), request)
                    self.assertEqual(node, "unit_test")
                    self.assertEqual(values["unit_test_decision"], decision)
                    self.assertFalse(values["unit_test_gate_passed"])
                    visited = []

                    def unit_test(current):
                        """核对正式资料重读后的决定，调用真实确认分支，仅省略模型及测试命令。"""
                        visited.append("unit_test")
                        self.assertEqual(current["build_execution_scope"], scope)
                        self.assertEqual(current["unit_test_decision"], decision)
                        gate = unit_test_confirmation(current)
                        self.assertNotEqual(gate["status"], "requires_user_input")
                        self.assertEqual(_route_unit_test_confirmation({**current, **gate}),
                                         "skip_unit_tests" if decision == "skip" else "generate_unit_tests")
                        return {"phase": "unit_test", "status": "completed", "unit_test_decision": decision,
                                "unit_test_gate_passed": True, "unit_test_report": {"passed": True}}

                    def stop_at_completion(_state):
                        """在应用完成门禁前停止，避免本测试推进无关目标。"""
                        return {"phase": "test_phase_confirmation", "status": "requires_user_input",
                                "clarification": {"message": "测试结束"}}

                    payload["forwardedProps"]["pageDevelopment"] = request
                    def scan_with_progress(*args, **kwargs):
                        """确保真实扫描一定产生内部活动，避免缓存或缺少 Provider 掩盖阶段退回。"""
                        kwargs["on_progress"](CodeGraphProgress(
                            stage="index", status="indexing", message="单测正在扫描源码"))
                        return inspect_workspace_service(*args, **kwargs)

                    with patch("app.graph.workflow.nodes.unit_test", new=unit_test), \
                            patch("app.graph.workflow.nodes.test_phase_confirmation", new=stop_at_completion), \
                            patch("app.graph.nodes.workspace_inspection.inspect_workspace_service", side_effect=scan_with_progress), \
                            patch("app.graph.workflow.nodes.build", side_effect=AssertionError("不能重新 Build")):
                        graph = build_graph(checkpointer=InMemorySaver())
                        raw_frames = [frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)]
                        frames = "".join(raw_frames)
                    self.assertEqual(visited, ["unit_test"], frames[-2500:])
                    workflow_frames = _decode_workflow_run_frames(raw_frames)
                    scan_events = [event for frame in workflow_frames for event in frame.get("events", [])
                                   if event.get("message") == "单测正在扫描源码"]
                    self.assertTrue(scan_events, "必须实际收到扫描进度，不能只验证最终单测结果")
                    self.assertEqual({event["nodeName"] for event in scan_events}, {"unit_test"})
                    self.assertTrue(all(frame.get("summary", {}).get("phase") not in
                        {"inspect_workspace", "prepare_build_tasks", "build"} for frame in workflow_frames))
                    scan_steps = [step for step in _decode_agent_process_frames(raw_frames)
                                  if step.get("detail") == "单测正在扫描源码"]
                    self.assertTrue(scan_steps)
                    self.assertEqual({step["nodeName"] for step in scan_steps}, {"unit_test"})
                    lifecycle = load_application_lifecycle(fixture.workspace)
                    progress = (lifecycle.development_artifacts.pages["orders"] if "pageId" in target else
                                lifecycle.development_artifacts.endpoints["orders-api"]["orders.list"])
                    expected = "skipped" if decision == "skip" else "completed"
                    self.assertEqual(progress.unit_test_status, expected, frames[-2500:])
                    self.assertIn(f'"unitTestStatus":"{expected}"', frames)

    def test_decision_contract_rejects_invalid_or_unrelated_actions(self):
        """拒绝未知值和跨动作夹带，当前能力元数据同步公布选择字段。"""
        for request in [{"pageId": "orders", "action": "unit_test", "unitTestDecision": "yes"},
                        {"pageId": "orders", "action": "generate", "unitTestDecision": "skip"}]:
            with self.assertRaises(ValidationError):
                PageDevelopmentRequest.model_validate(request)
        capabilities = workflow_capabilities()["pageDevelopment"]
        self.assertIn("unitTestDecision", capabilities["fields"])
        self.assertEqual(capabilities["unitTestDecisions"], ["run", "skip"])

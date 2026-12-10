"""常驻开发入口从头检查、重新生成，并保留原任务确认门。"""

import unittest
from unittest.mock import patch

from app.domain.development_artifacts import DevelopmentArtifactTarget
from app.services.application_lifecycle import application_lifecycle_path, load_application_lifecycle
from app.services.development_stage_status import update_development_stage_status
from app.services.page_development_request import page_development_inputs
from app.workspace.task_documents import build_task_plan_pending_json_path, load_pending_build_task_plan
from tests import test_page_development


class PageDevelopmentRestartTests(unittest.IsolatedAsyncioTestCase):
    """使用生产 AG-UI、Graph 和原草稿写入器，仅替换外部规划模型。"""

    async def test_restart_always_runs_prerequisites_and_waits_for_new_confirmation(self):
        """已有草稿或已完成页面都能从头启动，新草稿不能沿用旧确认直接 Build。"""
        from app.graph.workflow import build_graph
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
        from app.protocols.workflow.request import workflow_run_inputs
        from app.services.page_artifact_overview import page_artifact_overview
        from app.services.development_artifacts import complete_scope_target_development
        from langgraph.checkpoint.memory import InMemorySaver
        from app.graph.nodes.api_design import api_design_readiness_gate

        for completed in (False, True):
            with self.subTest(completed=completed):
                fixture, old_pending, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
                target = DevelopmentArtifactTarget(type="page", pageId="orders")
                update_development_stage_status(fixture.workspace, target, prerequisite_status="passed", unit_test_status="completed")
                if completed:
                    complete_scope_target_development(fixture.workspace, scope={"type": "page", "targetId": "orders"},
                        run_id="finished", thread_id="finished-thread")
                    self.assertEqual(page_artifact_overview(str(fixture.workspace), "orders")["flow"]["stage"], "completed")
                payload["forwardedProps"]["pageDevelopment"] = {"pageId": "orders", "action": "restart"}
                # 与真实概览一致：重开发起独立请求，不能夹带夹具的聊天 sessionId。
                payload["forwardedProps"].pop("sessionId")
                parsed = workflow_run_inputs(payload)
                self.assertEqual(parsed["resume_from"], "api_design_readiness_gate")
                self.assertFalse(parsed["resume_values"].get("retry_source_run_id"))
                self.assertFalse(parsed["resume_values"].get("build_task_plan_confirmation"))
                self.assertIsNone(load_pending_build_task_plan({"workspace": str(fixture.workspace)}))
                progress = load_application_lifecycle(fixture.workspace).development_artifacts.pages["orders"]
                self.assertEqual((progress.prerequisite_status, progress.unit_test_status), ("pending", "pending"))
                with patch("app.graph.workflow.nodes.api_design_readiness_gate", wraps=api_design_readiness_gate) as gate, \
                        patch("app.graph.workflow.nodes.build", side_effect=AssertionError("新计划必须等待确认")):
                    graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=fixture.adapter)
                    frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
                self.assertGreater(gate.call_count, 0, frames[-2500:])
                self.assertNotIn('"type":"RUN_ERROR"', frames)
                new_pending = load_pending_build_task_plan({"workspace": str(fixture.workspace)})
                self.assertIsNotNone(new_pending, frames[-2500:])
                self.assertNotEqual(new_pending["draft_identity"]["planning_run_id"], old_pending["draft_identity"]["planning_run_id"])
                self.assertIsNone(new_pending["draft_identity"]["owner_session_id"])
                self.assertTrue(fixture.generated_jobs)
                overview = page_artifact_overview(str(fixture.workspace), "orders")
                self.assertEqual((overview["flow"]["stage"], overview["flow"]["status"]), ("planning", "awaiting_confirmation"))
                self.assertEqual(overview["progress"]["prerequisiteStatus"], "passed")
                self.assertEqual(overview["progress"]["unitTestStatus"], "pending")
                if completed:
                    self.assertEqual(overview["progress"]["completedRunId"], "finished")
                # 用户另行确认这份无 owner 的新草稿后，只能直接进入 Build，不能再次生成。
                payload["runId"] = "confirm-restarted-plan"
                payload["threadId"] = "confirm-restarted-thread"
                identity = new_pending["draft_identity"]
                payload["forwardedProps"]["pageDevelopment"] = {
                    "pageId": "orders", "action": "confirm",
                    "planningRunId": identity["planning_run_id"], "draftDigest": identity["draft_digest"],
                }
                calls = len(fixture.generated_jobs)

                def build(state):
                    """只核对真实确认交接，避免本回归写入业务代码或启动外部模型。"""
                    self.assertFalse(state.get("owner_session_id"))
                    self.assertEqual(state["build_task_plan"]["task_registry"], new_pending["task_registry"])
                    return {"phase": "build", "status": "requires_user_input",
                            "clarification": {"message": "测试停在确认后的 Build 入口"}}

                with patch("app.graph.workflow.nodes.build", side_effect=build) as build_node:
                    graph = build_graph(checkpointer=InMemorySaver(),
                        prepare_build_tasks_node=lambda state: self.fail("确认后不能再生成任务"))
                    frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
                self.assertEqual(build_node.call_count, 1, frames[-2500:])
                self.assertEqual(len(fixture.generated_jobs), calls)
                self.assertIsNone(load_pending_build_task_plan({"workspace": str(fixture.workspace)}))

    async def test_live_execution_blocks_restart_before_any_artifact_is_changed(self):
        """应用有真实运行时不删除草稿、不重置状态，保留既有应用级互斥。"""
        fixture, _, _ = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
        lifecycle = application_lifecycle_path(fixture.workspace)
        pending = build_task_plan_pending_json_path({"workspace": str(fixture.workspace)})
        before = (lifecycle.read_bytes(), pending.read_bytes())
        with patch("app.protocols.workflow.run_control.workflow_run_registry.workspace_active_runs", return_value=["running"]):
            with self.assertRaisesRegex(ValueError, "正在执行"):
                page_development_inputs(str(fixture.workspace), {"pageId": "orders", "action": "restart"})
        self.assertEqual((lifecycle.read_bytes(), pending.read_bytes()), before)

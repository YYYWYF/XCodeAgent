"""验证关闭 Electron 只丢弃开发会话，重新进入仍能确认原页面或 API 任务计划。"""

import itertools
import json
import unittest
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver

from app.domain.application_lifecycle import WorkbenchExecutionStatus
from app.graph.workflow import build_graph
from app.persistence.checkpoints import close_workflow_checkpointer, workflow_checkpointer
from app.protocols.application_lifecycle import build_application_lifecycle_ag_ui_stream
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.application_lifecycle import (
    load_application_lifecycle, start_workbench_execution, update_workbench_execution,
)
from app.services.development_artifacts import complete_scope_target_development
from app.services.endpoint_artifact_overview import endpoint_artifact_overview
from app.services.page_artifact_overview import page_artifact_overview
from app.workspace.frontend_design_documents import read_design
from app.workspace.task_documents import (
    build_task_plan_pending_json_path, load_confirmed_build_task_plan, load_pending_build_task_plan,
)
from tests import test_page_development


class DevelopmentSessionCleanupTests(unittest.IsolatedAsyncioTestCase):
    """覆盖旧会话拥有计划、退出补清和无会话确认之间的完整边界。"""

    async def lifecycle(self, root, action, **fields):
        """沿 Electron 使用的 AG-UI 动作收集完成回执，拒绝把业务失败视作清理成功。"""
        stream = build_application_lifecycle_ag_ui_stream(payload={
            "threadId": "control", "runId": action,
            "forwardedProps": {"applicationLifecycle": {
                "workspaceRoot": root, "action": action, **fields,
            }},
        })
        frames = "".join([frame async for frame in stream])
        events = [json.loads(line[6:]) for line in frames.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        result = events[-1]["result"]["applicationLifecycle"]
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(result["action"], action)

    async def test_confirm_original_plan_without_previous_session_after_reopen(self):
        """退出不丢业务进度、设计候选或草稿，不自动确认；重开后明确确认才直接进入 Build。"""
        scopes = ({"type": "page", "targetId": "orders"},
                  {"type": "endpoint", "targetId": "orders.list", "apiContractId": "orders-api"})
        for scope, owner in itertools.product(scopes, ("old-session", None)):
            with self.subTest(scope=scope, owner=owner):
                fixture, pending, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(
                    self, scope, owner_session_id=owner)
                root = str(fixture.workspace)
                target = scope["targetId"]
                contract = scope.get("apiContractId")
                identity = pending["draft_identity"]
                self.assertEqual(identity["owner_session_id"], owner)
                # 只有正在执行时才会显示 in_progress，比较退出前后的稳定业务事实。
                before = complete_scope_target_development(
                    root, scope={"type": "page", "targetId": "customers"},
                    run_id="completed-run", thread_id="completed-thread",
                )
                self.assertEqual(before.development_artifacts.pages["customers"].initial_development_status,
                                 "completed")
                start_workbench_execution(
                    root, scope=scope["type"], target_id=target, page_id=None if contract else target,
                    api_contract_id=contract, run_id="old-run", thread_id="old-thread",
                    owner_session_id=owner, phase="prepare_build_tasks",
                )
                update_workbench_execution(
                    root, run_id="old-run", phase="prepare_build_tasks",
                    status=WorkbenchExecutionStatus.AWAITING_USER,
                )
                draft = build_task_plan_pending_json_path({"workspace": root})
                original = draft.read_bytes()
                design = read_design(root, pending=True)
                if not contract:
                    self.assertTrue(design)
                calls = len(fixture.generated_jobs)
                saver = await workflow_checkpointer(workspace=root)
                tag, blob = saver.serde.dumps_typed({"channel_values": {"workspace": root}})
                await saver.conn.execute(
                    "INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, type, checkpoint, metadata) "
                    "VALUES ('old-thread', '', 'one', ?, ?, '{}')", (tag, blob))
                await saver.conn.commit()

                await self.lifecycle(root, "clear_development_session", sessionThreadId="old-thread",
                                     **({"sessionId": owner} if owner else {}))
                await close_workflow_checkpointer()
                await self.lifecycle(root, "workspace_attach")
                after = load_application_lifecycle(root)
                self.assertEqual(after.development_artifacts, before.development_artifacts)
                self.assertFalse(after.active_executions)
                self.assertNotIn("planningResultLifecycle", after.extensions)
                self.assertEqual(draft.read_bytes(), original)
                self.assertEqual(read_design(root, pending=True), design)
                saver = await workflow_checkpointer(workspace=root)
                self.assertIsNone(await saver.aget_tuple({"configurable": {"thread_id": "old-thread"}}))

                overview = (endpoint_artifact_overview(root, contract, target) if contract
                            else page_artifact_overview(root, target))
                flow = overview["flow"]
                self.assertEqual(flow["status"], "awaiting_confirmation")
                self.assertEqual(flow["action"], "confirm")
                props = payload["forwardedProps"]
                props.pop("sessionId")
                selection = {"apiContractId": contract, "endpointId": target} if contract else {"pageId": target}
                props["pageDevelopment"] = {**selection, "action": "confirm", **flow["confirmation"]["draftIdentity"]}

                def build(state):
                    """只替换代码生成，核对确认后的任务内容和目标仍与退出前完全相同。"""
                    self.assertEqual(state["build_execution_scope"], scope)
                    self.assertEqual(state["build_task_plan"]["task_registry"], pending["task_registry"])
                    return {"phase": "build", "status": "requires_user_input", "clarification": {"message": "测试停止"}}

                with patch("app.graph.workflow.nodes.build", side_effect=build) as node:
                    graph = build_graph(checkpointer=InMemorySaver(),
                                        prepare_build_tasks_node=lambda _: self.fail("不能重新生成任务"))
                    frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
                self.assertEqual(node.call_count, 1, frames[-1600:])
                self.assertEqual(len(fixture.generated_jobs), calls)
                self.assertIsNone(load_pending_build_task_plan({"workspace": root}))
                self.assertEqual(load_confirmed_build_task_plan(root)["confirmed_from"]["draft_digest"],
                                 identity["draft_digest"])

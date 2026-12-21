"""验证真实页面与接口草稿经过 AG-UI 调整后仍需要确认。"""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import InMemorySaver

from app.graph.workflow import build_graph
from app.protocols.workflow.runtime import build_workflow_ag_ui_stream
from app.services.page_development_request import page_development_inputs, confirm_page_development_plan
from app.workspace.task_documents import load_pending_build_task_plan, validate_pending_self_digest
from tests import test_endpoint_development, test_page_development


class RevisionTests(unittest.IsolatedAsyncioTestCase):
    """使用真实规划、磁盘和工作流，只模拟外部模型。"""

    async def run_revision(self, fixture, payload, edits, *, valid=True):
        """禁止调整分支进入 Build，并捕获发送给模型的本轮上下文。"""
        payload["forwardedProps"].pop("sessionId", None)
        request = payload["forwardedProps"]["pageDevelopment"]
        request.update(action="revise", revisionInstruction="拆分查询步骤，补充异常提示")
        response = SimpleNamespace(content=json.dumps({"revision_type": "task_edit", "summary": "调整查询", "edits": edits}))
        model = AsyncMock()
        model.ainvoke.return_value = response
        with patch("app.services.dag_planning_revision.create_chat_model", return_value=model), \
                patch("app.graph.workflow.nodes.build", side_effect=AssertionError("不允许自动开发")):
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=fixture.adapter)
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertNotIn('"nodeName":"build"', frames)
        self.assertTrue('"type":"RUN_FINISHED"' in frames or '"type":"RUN_ERROR"' in frames, frames[-1500:])
        if valid:
            self.assertTrue('"type":"RUN_FINISHED"' in frames, frames[-1500:])
        model.ainvoke.assert_awaited_once()
        return frames, model.ainvoke.call_args.args[0][-1].content

    async def test_page_and_endpoint_revision(self):
        """验证新身份、连续修改、旧稿拒绝以及最终手工确认。"""
        for endpoint in (False, True):
            if endpoint:
                fixture, old, payload, _ = await test_endpoint_development.EndpointDevelopmentTests.fixture(self)
            else:
                fixture, old, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
            workspace = str(fixture.workspace)
            state = {"workspace": workspace}
            task_id = old["planning_provenance"]["review_task_ids"][-1]
            frames, _ = await self.run_revision(fixture, payload, [
                {"id": task_id, "title": "调整查询交互", "steps": ["查询", "空结果提示"]}])
            new = load_pending_build_task_plan(state)
            identity = validate_pending_self_digest(new)
            self.assertNotEqual(identity.draft_digest, old["draft_identity"]["draft_digest"], frames[-2000:])
            self.assertEqual(new["confirmation_status"], "pending")
            if not endpoint:
                self.assertEqual(new["frontend_design_binding"], old["frontend_design_binding"])
                for field in ("frontend_design", "allowed_paths", "acceptance_checks"):
                    self.assertEqual(new["task_registry"][task_id][field], old["task_registry"][task_id][field])
                self.assertEqual(len(fixture.design_model.calls), 1)
            from app.services.page_development_files import page_development_flow
            scope = new["build_execution_scope"]
            flow = page_development_flow(fixture.workspace, scope["targetId"], None, None, scope.get("apiContractId"))
            self.assertEqual(flow["status"], "awaiting_confirmation")
            self.assertEqual(flow["confirmation"]["taskPlan"]["revision"]["changed"], [task_id])
            request = payload["forwardedProps"]["pageDevelopment"]
            with self.assertRaisesRegex(ValueError, "已变化"):
                page_development_inputs(workspace, request)
            request.update(planningRunId=identity.planning_run_id, draftDigest=identity.draft_digest)
            payload.update(runId="revise-again", threadId="revise-again")
            frames, prompt = await self.run_revision(fixture, payload, [{"id": task_id, "acceptance": ["异常提示"]}])
            self.assertIn("调整查询交互", prompt)
            revised = load_pending_build_task_plan(state)
            task = revised["task_registry"][task_id]
            self.assertEqual(task["approved_revision"]["acceptance"], ["异常提示"], frames[-2000:])
            self.assertEqual(task["approved_revision"]["steps"], ["查询", "空结果提示"])
            identity = validate_pending_self_digest(revised)
            request.pop("revisionInstruction")
            request.update(action="confirm", planningRunId=identity.planning_run_id, draftDigest=identity.draft_digest)
            _, fields = page_development_inputs(workspace, request)
            confirmed = confirm_page_development_plan({**state, **fields, "active_thread_id": "t", "active_run_id": "c"})
            self.assertEqual(confirmed["build_task_plan"]["task_registry"][task_id], task)
            self.assertNotIn("revision", confirmed["build_task_plan"])

    async def test_invalid_revision_preserves_draft(self):
        """越界输出不能改变原草稿，空修改要求在入口拒绝。"""
        fixture, old, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
        workspace = str(fixture.workspace)
        request = payload["forwardedProps"]["pageDevelopment"]
        with self.assertRaises(ValueError):
            page_development_inputs(workspace, {**request, "action": "revise", "revisionInstruction": " "})
        frames, _ = await self.run_revision(fixture, payload, [{"id": "foreign", "title": "越界"}], valid=False)
        self.assertIn("不属于当前目标", frames)
        self.assertEqual(load_pending_build_task_plan({"workspace": workspace}), old)

    async def test_cycle_and_no_change_keep_version(self):
        """同一份草稿多次失败后仍可提交，不写入环形依赖和空变更。"""
        fixture, old, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
        ids = old["planning_provenance"]["review_task_ids"]
        task_id = ids[-1]
        edits = [{"id": task_id, "title": old["task_registry"][task_id]["title"]}]
        frames, _ = await self.run_revision(fixture, payload, edits, valid=False)
        self.assertIn("未产生实际变化", frames)
        payload.update(runId="cycle", threadId="cycle")
        edits = [{"id": key, "additional_dependencies": [next_id]} for key, next_id in
                 [(ids[0], ids[-1]), (ids[-1], ids[0])] if next_id not in old["task_registry"][key]["dependencies"]]
        frames, _ = await self.run_revision(fixture, payload, edits, valid=False)
        self.assertIn("未通过校验", frames)
        self.assertEqual(load_pending_build_task_plan({"workspace": str(fixture.workspace)}), old)

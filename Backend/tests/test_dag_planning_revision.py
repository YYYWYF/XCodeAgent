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

    async def run_revision(self, fixture, payload, edits, *, valid=True, kind="task_edit", rejected=()):
        """禁止调整分支进入 Build，并捕获发送给模型的本轮上下文。"""
        payload["forwardedProps"].pop("sessionId", None)
        request = payload["forwardedProps"]["pageDevelopment"]
        request.update(action="revise", revisionInstruction="拆分查询步骤，补充异常提示")
        result = {"revision_type": kind, "summary": "调整查询", "edits": edits}
        if kind == "frontend_design_edit":
            result["design_instruction"] = "拆分页面私有列配置"
        response = SimpleNamespace(content=json.dumps(result))
        model = AsyncMock()
        model.ainvoke.side_effect = [
            *(SimpleNamespace(content=json.dumps({**result, "revision_type": "task_edit", "edits": attempt}))
              for attempt in rejected), response,
        ]
        with patch("app.services.dag_planning_revision.create_chat_model", return_value=model), \
                patch("app.graph.workflow.nodes.build", side_effect=AssertionError("不允许自动开发")):
            graph = build_graph(checkpointer=InMemorySaver(), prepare_build_tasks_node=fixture.adapter)
            frames = "".join([frame async for frame in build_workflow_ag_ui_stream(graph=graph, payload=payload)])
        self.assertNotIn('"nodeName":"build"', frames)
        self.assertTrue('"type":"RUN_FINISHED"' in frames or '"type":"RUN_ERROR"' in frames, frames[-1500:])
        if valid:
            self.assertTrue('"type":"RUN_FINISHED"' in frames, frames[-1500:])
        self.assertEqual(model.ainvoke.await_count, len(rejected) + 1)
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
            self.assertIn("文件范围和操作未变", new["revision"]["summary"]["message"])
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

    async def test_changed_files_block_confirmation_until_real_edit(self):
        """页面客户端和后端引导的新增文件已出现时，说明不能代替操作，修改会重建验收。"""
        for unit in ("frontend:api-client", "backend:bootstrap"):
            if unit == "frontend:api-client":
                fixture, old, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
            else:
                fixture, old, payload, _ = await test_endpoint_development.EndpointDevelopmentTests.fixture(self)
            task = next(t for t in old["task_registry"].values() if t["unit_id"] == unit)
            name = task["target_files"][0]
            target = fixture.workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
            workspace = str(fixture.workspace)
            request = payload["forwardedProps"]["pageDevelopment"]
            _, fields = page_development_inputs(workspace, request)
            state = {"workspace": workspace, **fields, "active_thread_id": "t", "active_run_id": "c"}
            with self.assertRaisesRegex(ValueError, "文件已存在"):
                confirm_page_development_plan(state)
            rejected = [{"id": task["id"], "description": "已改为修改文件"}]
            self.assertEqual(load_pending_build_task_plan(state), old)
            _, prompt = await self.run_revision(fixture, payload, [
                {"id": task["id"], "file_changes": [{"path": name, "operation": "modify"}]}],
                kind="file_edit", rejected=[rejected, rejected])
            self.assertIn("validationErrors", prompt)
            self.assertIn("文件已存在", prompt)
            plan = load_pending_build_task_plan(state)
            edited = plan["task_registry"][task["id"]]
            self.assertEqual(edited["change_scope"][0]["operation"], "modify")
            check = next(c for c in edited["acceptance_checks"] if c["kind"] == "file_operation")
            self.assertEqual(check["expected"]["operation"], "modify")
            self.assertIn("新增 → 修改", plan["revision"]["summary"]["message"])
            self.assertEqual(edited.get("approved_revision"), task.get("approved_revision"))
            identity = validate_pending_self_digest(plan)
            _, fields = page_development_inputs(workspace, {**request, "action": "confirm", "revisionInstruction": None,
                "planningRunId": identity.planning_run_id, "draftDigest": identity.draft_digest})
            self.assertEqual(confirm_page_development_plan({**state, **fields})["task_registry"][task["id"]], edited)

    async def test_design_bound_edit_cannot_bypass_design(self):
        """直接指定页面实现文件不能替代详细设计修订。"""
        fixture, old, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
        task = next(t for t in old["task_registry"].values() if t.get("frontend_design"))
        frames, _ = await self.run_revision(fixture, payload, [
            {"id": task["id"], "file_changes": [{"path": task["target_files"][0], "operation": "modify"}]}],
            kind="file_edit", valid=False)
        self.assertIn("详细设计绑定", frames)
        self.assertEqual(load_pending_build_task_plan({"workspace": str(fixture.workspace)}), old)

    async def test_design_revision_keeps_corrected_client_operations(self):
        """连续修订时，重新编译页面不能恢复旧客户端候选的文件操作。"""
        from tests.frontend_design_fixtures import page_design_fields

        fixture, old, payload = await test_page_development.PageDevelopmentConfirmationTests.pending_page(self)
        task = next(t for t in old["task_registry"].values() if t["unit_id"] == "frontend:api-client")
        name = task["target_files"][0]
        target = fixture.workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        await self.run_revision(fixture, payload, [{"id": task["id"], "file_changes": [
            {"path": name, "operation": "modify"}]}], kind="file_edit")
        state = {"workspace": str(fixture.workspace)}
        identity = validate_pending_self_digest(load_pending_build_task_plan(state))
        payload["forwardedProps"]["pageDevelopment"].update(
            planningRunId=identity.planning_run_id, draftDigest=identity.draft_digest)
        payload.update(runId="new-design", threadId="new-design")

        def split_columns(sections, data):
            """输出页面私有文件，保持正式业务输入不变。"""
            key, page = next(iter(data["pages"].items()))
            entry = page["entry"]
            sections[("Page", key)] = page_design_fields(entry, private=entry.replace("index.tsx", "columns.ts"))

        fixture.design_model.custom = split_columns
        fixture.generated_jobs.clear()
        await self.run_revision(fixture, payload, [], kind="frontend_design_edit")
        new = load_pending_build_task_plan(state)
        self.assertEqual(new["task_registry"][task["id"]]["change_scope"][0]["operation"], "modify")
        self.assertEqual([job.context.unit_id for job in fixture.generated_jobs], ["page:orders"])
        self.assertIn("columns.ts", new["revision"]["summary"]["message"])

    async def test_correct_path_rebinds_delivery_and_acceptance(self):
        """纠正基础文件时同步交付、工程验收、业务验收及下游只读引用。"""
        fixture, old, payload, _ = await test_endpoint_development.EndpointDevelopmentTests.fixture(self)
        task = next(t for t in old["task_registry"].values() if t["source_refs"].get("backend_stage") == "foundation")
        original = task["target_files"][0]
        name = original.replace("/example/", "/example/domain/")
        target = fixture.workspace / name
        target.parent.mkdir(parents=True)
        target.touch()
        await self.run_revision(fixture, payload, [{"id": task["id"], "file_changes": [
            {"path": original, "new_path": name, "operation": "modify"}]}], kind="file_edit")
        plan = load_pending_build_task_plan({"workspace": str(fixture.workspace)})
        current = plan["task_registry"][task["id"]]
        for field in ("target_files", "allowed_paths", "change_scope", "deliverables",
                      "acceptance_checks", "business_acceptance_checks"):
            self.assertIn(name, str(current[field]), field)
            self.assertNotIn(original, str(current[field]), field)
        self.assertNotIn(original, str(plan["task_registry"]))
        self.assertIn(name, plan["revision"]["summary"]["message"])
        self.assertNotIn("调整查询", plan["revision"]["summary"]["message"])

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

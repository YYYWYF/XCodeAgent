"""开发前真实节点、恢复与模板任务不得依赖 lifecycle 进度。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import InMemorySaver

from app.config import Settings
from app.graph.application_planning_workflow import build_application_planning_graph, application_planning_graph_for_request
from app.persistence.checkpoints import close_workflow_checkpointer_for_workspace
from app.services.planning_recovery_facts import read_planning_facts, planning_fact_payload
from app.services.planning_template_checkpoint import save_template_task_state
from app.services.workspace_bootstrap.service import WorkspaceBootstrapService


class PlanningWithoutLifecycleTests(unittest.IsolatedAsyncioTestCase):
    """保留真实 Graph、原生确认中断和 SQLite，只隔离模型及模板下载边界。"""

    def setUp(self):
        """故意放置不可读取的旧元数据，任何恢复或节点读取都会使测试失败。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        self.root = Path(self.workspace) / '.devagentstudio'
        self.root.mkdir()
        self.metadata = self.root / 'application-lifecycle.json'
        self.metadata.write_text('禁止将旧生命周期作为规划事实', encoding='utf-8')
        self.before = self.metadata.read_bytes()
        self.thread = 'actual-planning-thread'
        self.config = {'configurable': {'thread_id': self.thread}}

    async def asyncTearDown(self):
        """关闭生产 SQLite 连接，确保重开用例没有借用测试内存。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    def assert_metadata_untouched(self):
        """元数据原始字节必须完全不变，而不是写入后又恢复。"""
        self.assertEqual(self.metadata.read_bytes(), self.before)

    async def test_stop_waits_until_ai_task_has_exited(self):
        """取消信号已发出但 AI 尚在退出时，停止接口必须继续等待。"""
        from app.protocols.workflow.run_control import workflow_run_registry
        from app.services.planning_execution_end import end_planning_execution

        started, cancelling, exited = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def ai_task():
            """用可控的实际 Task 模拟取消后仍需排空的 AI 请求。"""
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelling.set()
                await exited.wait()

        task = asyncio.create_task(ai_task())
        workflow_run_registry.register('stopping-ai-test', task, workspace=self.workspace, thread_id=self.thread)
        stopping = None
        try:
            await started.wait()
            stopping = asyncio.create_task(end_planning_execution(self.workspace, self.thread))
            await asyncio.wait_for(cancelling.wait(), 5)
            self.assertFalse(stopping.done())
            exited.set()
            await asyncio.wait_for(stopping, 5)
            self.assertTrue(task.done())
            self.assert_metadata_untouched()
        finally:
            exited.set()
            await asyncio.gather(task, *([stopping] if stopping else []), return_exceptions=True)
            workflow_run_registry.unregister('stopping-ai-test')

    def input(self):
        """构造普通新输入和它实际所属的规划 Thread。"""
        return {'workspace': self.workspace, 'project_id': 'cake-app', 'workflow_scope': 'application_planning',
                'active_thread_id': self.thread, 'active_run_id': 'new-run', 'request': '增加按价格排序',
                'resume_from': 'requirements'}

    async def test_real_requirement_node_restores_original_clarification_without_metadata(self):
        """停止后补充需求能进入真实包装节点，重读仍显示原澄清卡。"""
        graph = build_application_planning_graph(checkpointer=InMemorySaver())
        clarification = {'status': 'requires_user_input', 'mode': 'ask_user_question',
                         'questions': [{'id': 'price', 'header': '价格', 'question': '价格如何展示？', 'type': 'text'}]}
        result = {'phase': 'requirements', 'status': 'requires_user_input',
                  'requirement_spec': {'confirmation_status': 'pending_user_input'}, 'clarification': clarification}
        with patch('app.graph.application_planning_workflow.nodes.requirements', return_value=result) as generate:
            await graph.ainvoke(self.input(), self.config)
        self.assertEqual(generate.call_args.args[0]['request'], '增加按价格排序')
        snapshot = await graph.aget_state(self.config)
        facts = await read_planning_facts(self.workspace, self.thread, graph, snapshot=snapshot)
        self.assertTrue(facts.waiting)
        self.assertEqual(facts.node, 'requirements_review')
        payload = planning_fact_payload(facts, self.thread)
        self.assertEqual(payload['clarification'], clarification)
        self.assertNotIn('lifecycle', payload)
        self.assert_metadata_untouched()

    async def test_template_failure_survives_checkpoint_close_and_reopen(self):
        """首次模板失败和报错保存到原 Thread，关闭再打开也能恢复失败卡事实。"""
        service = WorkspaceBootstrapService(Settings())
        with patch.object(service, '_run_bootstrap', AsyncMock(side_effect=RuntimeError('模板下载连接失败'))):
            with self.assertRaisesRegex(RuntimeError, '模板下载连接失败'):
                await service._run(Path(self.workspace), self.thread)
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        graph = await application_planning_graph_for_request(workspace=self.workspace)
        facts = await read_planning_facts(self.workspace, self.thread, graph)
        self.assertEqual(facts.node, 'template_preparation')
        self.assertEqual(facts.values['template_bootstrap'], {'status': 'failed', 'error': '模板下载连接失败'})
        payload = planning_fact_payload(facts, self.thread)
        self.assertEqual(payload['status'], 'failed')
        self.assertEqual(payload['error'], '模板下载连接失败')
        self.assert_metadata_untouched()

    async def test_template_stop_saves_stopped_fact_without_error(self):
        """用户停止模板任务后保留继续节点，停止不能伪装成生成错误。"""
        service = WorkspaceBootstrapService(Settings())
        started = asyncio.Event()

        async def wait_for_stop(*_args):
            """在模型和下载之外挂起独立任务，模拟明确的用户停止。"""
            started.set()
            await asyncio.Event().wait()

        with patch.object(service, '_run_bootstrap', wait_for_stop):
            task = await service.trigger(self.workspace, thread_id=self.thread)
            await started.wait()
            await service.stop(self.workspace)
            self.assertTrue(task.cancelled())
        graph = await application_planning_graph_for_request(workspace=self.workspace)
        facts = await read_planning_facts(self.workspace, self.thread, graph)
        self.assertEqual(facts.node, 'template_preparation')
        self.assertEqual(facts.values['template_bootstrap'], {'status': 'stopped', 'error': ''})
        self.assertEqual(planning_fact_payload(facts, self.thread)['status'], 'stopped')
        self.assert_metadata_untouched()

    async def test_template_success_records_completion_only_in_checkpoint(self):
        """模板成功结果不要求 lifecycle READY，也不写入进度镜像。"""
        service = WorkspaceBootstrapService(Settings())
        with patch.object(service, '_run_bootstrap', AsyncMock(return_value={'templateReady': True})):
            result = await service._run(Path(self.workspace), self.thread)
        self.assertTrue(result['templateReady'])
        graph = await application_planning_graph_for_request(workspace=self.workspace)
        snapshot = await graph.aget_state(self.config)
        self.assertEqual(snapshot.values['template_bootstrap']['status'], 'completed')
        self.assert_metadata_untouched()

    async def test_new_computer_with_only_application_document_starts_at_requirements(self):
        """没有本机 checkpoint 时读取工程文档，不读取另一台机器的生命周期进度。"""
        (self.root / 'application.json').write_text(json.dumps({'senario': '展示蛋糕图片与价格'}), encoding='utf-8')
        facts = await read_planning_facts(self.workspace, 'new-computer-thread', None)
        self.assertEqual(facts.origin, 'documents')
        self.assertEqual(facts.node, 'requirements')
        self.assertIn('蛋糕', facts.values['request'])
        self.assert_metadata_untouched()

    async def test_template_checkpoint_is_not_another_threads_state(self):
        """每次模板记录只更新明确的对应 Thread，不污染其他应用阶段会话。"""
        await save_template_task_state(self.workspace, self.thread, status='failed', error='原失败')
        await save_template_task_state(self.workspace, 'another-thread', status='stopped')
        graph = await application_planning_graph_for_request(workspace=self.workspace)
        original = await graph.aget_state(self.config)
        self.assertEqual(original.values['template_bootstrap']['error'], '原失败')
        self.assert_metadata_untouched()

    async def test_real_ag_ui_continue_does_not_read_or_write_metadata(self):
        """真实 AG-UI 继续原需求节点，成功停在原澄清卡且元数据完全不变。"""
        from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
        graph = await application_planning_graph_for_request(workspace=self.workspace)
        await graph.aupdate_state(self.config, {**self.input(), "status": "stopped", "phase": "requirements"}, as_node="workflow_entry")
        clarification = {"status": "requires_user_input", "mode": "ask_user_question", "questions": [{"id": "price", "question": "价格如何展示？", "header": "价格", "type": "text"}]}
        with patch('app.graph.application_planning_workflow.nodes.requirements', return_value={
            "phase": "requirements", "status": "requires_user_input", "requirement_spec": {"confirmation_status": "pending_user_input"}, "clarification": clarification}):
            frames = [frame async for frame in build_application_page_planning_ag_ui_stream(graph=graph,
                payload={"threadId": self.thread, "runId": "continued", "forwardedProps": {
                    "applicationPlanningRecovery": {"action": "continue", "workspaceRoot": self.workspace, "applicationId": "cake-app"}}})]
        events = [json.loads(line[6:]) for frame in frames for line in frame.splitlines() if line.startswith('data: ')]
        self.assertEqual(events[-1]['type'], 'RUN_FINISHED')
        workflows = [event['value'] for event in events if event.get('name') == 'workflow-run']
        self.assertEqual(workflows[-1]['summary']['status'], 'requires_user_input', workflows[-1]['summary'])
        self.assertIsNotNone(workflows[-1]['state'].get('application_planning_interrupt'))
        self.assert_metadata_untouched()

    async def test_ui_completion_stream_matches_real_planning_entry_checkpoint(self):
        """UI 完成后的真实 AG-UI 流只展示计划入口，原确认卡不能被提前生成的预告覆盖。"""
        from app.protocols.application_page_planning import build_application_page_planning_ag_ui_stream
        from tests.test_application_page_planning import _confirmed_state

        state = _confirmed_state(Path(self.workspace))
        state.update({**self.input(), "resume_from": "ui_confirmation", "phase": "ui_confirmation", "status": "stopped"})
        graph = await application_planning_graph_for_request(workspace=self.workspace)
        await graph.aupdate_state(self.config, state, as_node="workflow_entry")
        with patch('app.graph.application_planning_workflow.nodes.ui_confirmation', AsyncMock(return_value={
            "phase": "ui_confirmation", "status": "completed", "ui_designs": state["ui_designs"],
            "clarification": {"status": "clear"},
        })), patch('app.graph.nodes.planning.plan_project_with_chat_model',
                    side_effect=AssertionError("尚未确认进入计划，不能调用技术规划模型")) as generate:
            frames = [frame async for frame in build_application_page_planning_ag_ui_stream(graph=graph,
                payload={"threadId": self.thread, "runId": "ui-completed", "forwardedProps": {
                    "applicationPlanningRecovery": {"action": "continue", "workspaceRoot": self.workspace, "applicationId": "cake-app"}}})]
        events = [json.loads(line[6:]) for frame in frames for line in frame.splitlines() if line.startswith('data: ')]
        self.assertEqual(events[-1]['type'], 'RUN_FINISHED')
        workflows = [event['value'] for event in events if event.get('name') == 'workflow-run']
        started = {item.get('nodeName') for workflow in workflows for item in workflow.get('events', [])
                   if item.get('type') == 'workflow.node.started'}
        self.assertIn('planning_stage_entry', started)
        self.assertNotIn('technical_planning_begin', started)
        self.assertNotIn('technical_planning_generate', started)
        self.assertEqual(workflows[-1]['summary']['status'], 'requires_user_input')
        self.assertEqual(workflows[-1]['state']['application_planning_interrupt']['phase'], 'planning_stage_entry')
        facts = await read_planning_facts(self.workspace, self.thread, graph)
        self.assertTrue(facts.waiting)
        self.assertEqual(facts.node, 'planning_stage_entry')
        generate.assert_not_called()
        self.assert_metadata_untouched()

    async def test_initial_input_card_is_persisted_in_its_thread(self):
        """新迭代重开仍显示原初始输入卡，而不是制造继续生成按钮。"""
        from app.services.planning_initial_request import save_initial_request_state
        await save_initial_request_state(self.workspace, self.thread, "cake-app")
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        graph = await application_planning_graph_for_request(workspace=self.workspace)
        facts = await read_planning_facts(self.workspace, self.thread, graph)
        self.assertTrue(facts.waiting)
        self.assertEqual(facts.node, "initial_request")
        self.assertTrue(facts.values['awaiting_initial_request'])
        self.assert_metadata_untouched()

    def test_metadata_serialization_has_no_initialization_progress(self):
        """共享元数据不包含开发前会话、阶段或以 Thread 为值的迭代身份。"""
        from app.services.application_lifecycle import create_application_lifecycle
        state = create_application_lifecycle(application_id="cake-app", application_name="蛋糕册")
        self.assertNotIn('initialization', state.model_dump(mode="json", by_alias=True))

    def test_shared_snapshot_never_round_trips_planning_session_fields(self):
        """协作者读取含原电脑会话的文件时忽略这些字段，后续开发写盘也不会带回。"""
        from app.services.application_lifecycle import (
            application_lifecycle_payload, create_application_lifecycle,
            load_application_lifecycle, start_workbench_execution,
        )
        payload = create_application_lifecycle(application_id="cake-app", application_name="蛋糕册").model_dump(mode="json", by_alias=True)
        payload["initialization"] = {
            "stage": "analyzing_requirement", "status": "stopped",
            "threadId": "computer-A-thread", "iterationId": "computer-A-thread",
        }
        self.metadata.write_text(json.dumps(payload), encoding="utf-8")
        loaded = load_application_lifecycle(self.workspace)
        self.assertFalse(hasattr(loaded, "initialization"))
        self.assertNotIn("initialization", application_lifecycle_payload(loaded))
        start_workbench_execution(self.workspace, scope="application", target_id="application", page_id=None,
            thread_id="computer-B-development", run_id="computer-B-run", phase="build")
        saved = json.loads(self.metadata.read_text())
        self.assertNotIn("initialization", saved)
        self.assertNotIn("computer-A-thread", self.metadata.read_text())
        self.assertEqual(saved["activeExecutions"]["computer-B-run"]["threadId"], "computer-B-development")

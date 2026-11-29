"""真实 SQLite 验证无凭据开发交接、重复请求及原生确认门。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command

from app.graph.state import ProjectState
from app.persistence.checkpoints import workflow_checkpointer, close_workflow_checkpointer_for_workspace
from app.services.revision_continuation_handoff import (
    build_revision_handoff_stream, persist_revision_build_entry, read_revision_build_entries, revision_continuation,
)
from app.protocols.workflow.request import workflow_run_inputs


def review(state):
    """真实原生确认中断；只有明确确认后才产出开发交接。"""
    interrupt({'artifact': 'technical_plan', 'kind': 'confirmation'})
    return {'revision_continuation': revision_continuation(state), 'status': 'completed'}


def template(state):
    """测试的模板末节点不运行模型或修改工程文件。"""
    return {}


def entry(state):
    """真实入口按请求选择开发节点。"""
    return {}


def gate(state):
    """开发确认门用于证明重复交接不会消费或抹掉原确认。"""
    interrupt({'kind': 'development_confirmation'})
    return {}


def graphs(saver):
    """将规划和开发编译在相同 SQLite 保存器上，保留独立 Thread。"""
    planning = StateGraph(ProjectState)
    planning.add_node('technical_planning_review', review)
    planning.add_node('template_reconcile', template)
    planning.add_edge(START, 'technical_planning_review')
    planning.add_edge('technical_planning_review', 'template_reconcile')
    planning.add_edge('template_reconcile', END)
    development = StateGraph(ProjectState)
    development.add_node('workflow_entry', entry)
    development.add_node('api_design_readiness_gate', gate)
    development.add_edge(START, 'workflow_entry')
    development.add_edge('workflow_entry', 'api_design_readiness_gate')
    development.add_edge('api_design_readiness_gate', END)
    return planning.compile(checkpointer=saver), development.compile(checkpointer=saver)


class RevisionContinuationHandoffTests(unittest.IsolatedAsyncioTestCase):
    """只操作隔离工作区；当前用户应用和运行不参与测试。"""

    async def asyncSetUp(self):
        """建立真实待确认规划，生命周期文件刻意不可读。"""
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = self.directory.name
        saver = await workflow_checkpointer(workspace=self.workspace)
        self.planning, self.development = graphs(saver)
        self.planning_config = {'configurable': {'thread_id': 'planning'}}
        self.development_config = {'configurable': {'thread_id': 'development'}}
        self.state = {'workspace': self.workspace, 'workflow_scope': 'application_planning', 'active_thread_id': 'planning', 'phase': 'technical_planning',
            'status': 'requires_user_input', 'request': '把列表按名称筛选', 'formal_revision': {
                'changeId': 'change', 'formalBranch': 'workbench_plan_revision', 'request': '把列表按名称筛选',
                'sourceThreadId': 'source', 'target': {'type': 'application'}},
            'technical_plan': {'confirmation_status': 'pending_user_confirmation'}}
        await self.planning.ainvoke(self.state, self.planning_config)
        self.metadata = Path(self.workspace) / '.devagentstudio/application-lifecycle.json'
        self.metadata.write_text('不可读的共享 lifecycle')
        self.payload = {'threadId': 'development', 'runId': 'new-development-run', 'request': '继续开发',
            'forwardedProps': {'workspaceRoot': self.workspace, 'workflowAction': 'continue_revision_build',
                'revisionContinuation': {'changeId': 'change', 'planningThreadId': 'planning'}}}
        self.calls = 0
        self.fail_before_entry = False

    async def asyncTearDown(self):
        """关闭测试保存器并清理隔离数据。"""
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.directory.cleanup()

    async def execute(self, **kwargs):
        """模拟已登记开发执行后的生产持久化边界，不启动外部 Agent。"""
        self.calls += 1
        inputs = workflow_run_inputs(self.payload, server_state=kwargs['_server_resume_state'])
        self.assertEqual(inputs['request'], '把列表按名称筛选')
        self.assertEqual(inputs['workflow_scope'], '')
        if not self.fail_before_entry:
            state = {**inputs['resume_values'], 'active_run_id': 'new-development-run', 'active_thread_id': 'development',
                'request': inputs['request']}
            await persist_revision_build_entry(self.development, inputs=inputs, state=state,
                thread_id='development', run_id='new-development-run')
            await self.development.ainvoke(None, self.development_config)
        yield 'data: {"type":"RUN_FINISHED"}\n\n'

    async def handoff(self):
        """使用生产交接入口，替换真正的模型执行而保留原生 Graph 和 SQLite。"""
        with patch('app.graph.application_planning_workflow.build_application_planning_graph', return_value=self.planning), \
             patch('app.protocols.workflow.runtime.build_workflow_ag_ui_stream', self.execute):
            return await self.frames()

    async def frames(self):
        """收集生产事件流；并发测试共用外层替身，避免嵌套 patch 互相覆盖。"""
        return [frame async for frame in build_revision_handoff_stream(graph=self.development,
            payload=self.payload, accept='text/event-stream')]

    async def test_confirmation_is_preserved(self):
        """没有确认时返回原节点，不记录交接，也不改掉原确认门。"""
        before = await self.planning.aget_state(self.planning_config)
        await self.handoff()
        after = await self.planning.aget_state(self.planning_config)
        self.assertEqual(after.next, before.next)
        self.assertTrue(after.tasks[0].interrupts)
        self.assertEqual(after.values['technical_plan']['confirmation_status'], 'pending_user_confirmation')
        self.assertEqual(self.calls, 0)
        self.assertEqual(await read_revision_build_entries(self.workspace, 'development'), {})

    async def test_duplicate_and_cold_restart_preserve_development_confirmation(self):
        """并发重复和关闭重开都只执行一次，已有开发确认门完整保留。"""
        await self.planning.ainvoke(Command(resume=True), self.planning_config)
        with patch('app.graph.application_planning_workflow.build_application_planning_graph', return_value=self.planning), \
             patch('app.protocols.workflow.runtime.build_workflow_ag_ui_stream', self.execute):
            await asyncio.gather(self.frames(), self.frames())
        self.assertEqual(self.calls, 1)
        before = await self.development.aget_state(self.development_config)
        self.assertTrue(before.tasks[0].interrupts)
        await close_workflow_checkpointer_for_workspace(workspace=self.workspace)
        self.planning, self.development = graphs(await workflow_checkpointer(workspace=self.workspace))
        await self.handoff()
        after = await self.development.aget_state(self.development_config)
        self.assertEqual(self.calls, 1)
        self.assertEqual(after.next, before.next)
        self.assertTrue(after.tasks[0].interrupts)
        self.assertIn('change', await read_revision_build_entries(self.workspace, 'development'))
        self.assertEqual(self.metadata.read_text(), '不可读的共享 lifecycle')
        self.assertNotIn('token', str(after.values))

    async def test_failure_before_entry_can_retry(self):
        """尚未接纳的失败可重试，不因曾经点击过就失去继续入口。"""
        await self.planning.ainvoke(Command(resume=True), self.planning_config)
        self.fail_before_entry = True
        await self.handoff()
        self.assertEqual(await read_revision_build_entries(self.workspace, 'development'), {})
        self.fail_before_entry = False
        await self.handoff()
        self.assertEqual(self.calls, 2)
        self.assertIn('change', await read_revision_build_entries(self.workspace, 'development'))

    async def test_production_runtime_registers_once_with_original_request(self):
        """实际 Runtime、请求解析和执行登记完整贯通，只有 Agent 节点替换为原生确认。"""
        from tests.test_application_page_planning import _confirmed_state
        from app.services.application_lifecycle import create_application_lifecycle, write_application_lifecycle, load_application_lifecycle
        from app.protocols.workflow.runtime import build_workflow_ag_ui_stream

        _confirmed_state(Path(self.workspace))
        write_application_lifecycle(self.workspace, create_application_lifecycle(application_id='app', application_name='隔离交接'))
        await self.planning.ainvoke(Command(resume=True), self.planning_config)
        with patch('app.graph.application_planning_workflow.build_application_planning_graph', return_value=self.planning):
            frames = [frame async for frame in build_workflow_ag_ui_stream(graph=self.development, payload=self.payload)]
            events = [json.loads(line[5:]) for frame in frames for line in frame.splitlines() if line.startswith('data:')]
            self.assertFalse([event for event in events if event['type'] == 'RUN_ERROR'])
            before = await self.development.aget_state(self.development_config)
            self.assertEqual(before.values['request'], '把列表按名称筛选')
            self.assertTrue(before.tasks[0].interrupts)
            self.assertIn('change', before.values['revision_build_entries'])
            again = [frame async for frame in build_workflow_ag_ui_stream(graph=self.development,
                payload={**self.payload, 'runId': 'duplicate-run'})]
        self.assertTrue(again)
        after = await self.development.aget_state(self.development_config)
        self.assertEqual(after.config, before.config)
        self.assertIsNone(load_application_lifecycle(self.workspace).active_formal_revision)

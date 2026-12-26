import assert from 'node:assert/strict'
import './planningTaskAdmission.test'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ChatComposer from '../src/renderer/src/components/AiChatPanel/components/ChatComposer'
import { chatCopy } from '../src/renderer/src/components/AiChatPanel/constants'
import { isConversationWorkflow } from '../src/renderer/src/components/AiChatPanel/conversationMode'
import {
  generationControlOwner,
  planningGenerationRunning,
  ownedWorkbenchExecution,
  restoreWorkbenchPresentation,
  resolveCurrentWorkbenchWorkflow,
  workbenchExecutionRunning,
  workbenchWorkflowRunning
} from '../src/renderer/src/components/AiChatPanel/workbenchRunPresentation'
import { latestApplicationLifecycle } from '../src/renderer/src/service/activeApplicationPlanning'
import { workflowInteractionAvailability, workflowMessageInteractionAvailability, deriveDisplayedPlanExecutionMode } from '../src/renderer/src/components/AiChatPanel/planExecutionMode'
import type { AgentChatMessage } from '../src/renderer/src/components/AiChatPanel/types'
import { workflowShouldShowCodeReview } from '../src/renderer/src/components/AiChatPanel/utils'
import type { ApplicationLifecycle, WorkbenchExecution, ExecutionRecoveryCandidate } from '../src/renderer/src/typings'
import type { SessionIdentity } from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import type { DagGenerationSnapshot } from '../src/renderer/src/service/agUiAgent'
import type { ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'

/** 验证禁用验收输入时，即使已经有草稿也无法编辑或发送。 */
test('禁用的工作台输入框保留草稿并阻止发送，恢复后可继续编辑', (): void => {
  /** 以相同草稿对照自由输入和节点调试的控件状态。 */
  const renderComposer = (inputDisabled: boolean, debugOnly = false): string =>
    renderToStaticMarkup(createElement(ChatComposer, {
      copy: chatCopy.frontend,
      debugOnly,
      draft: '尚未发送的草稿',
      initialResumeFrom: 'acceptance',
      inputDisabled,
      loading: false,
      onDraftChange: (): void => undefined,
      onSelectedSkillsChange: (): void => undefined,
      onSend: async (): Promise<void> => undefined,
      onStopGenerating: (): void => undefined,
      selectedSkills: [],
      stopping: false,
      workspaceBusy: false,
      workspaceRoot: '/workspace'
    }))

  for (const inputDisabled of [true, false]) {
    const html = renderComposer(inputDisabled)
    const textarea = html.match(/<textarea[^>]*>/)?.[0]
    const sendButton = html.match(/<button[^>]*aria-label="发送给 Workflow"[^>]*>/)?.[0]
    const debugButton = html.match(/<button[^>]*aria-label="Workflow 调试"[^>]*>/)?.[0]
    assert.ok(textarea)
    assert.ok(sendButton)
    assert.ok(debugButton)
    assert.match(html, /尚未发送的草稿<\/textarea>/)
    assert.equal(textarea.includes('disabled=""'), inputDisabled)
    assert.equal(sendButton.includes('disabled=""'), inputDisabled)
    assert.doesNotMatch(debugButton, /disabled=""/)
  }

  const debugMarkup = renderComposer(true, true)
  const executeButton = debugMarkup.match(/<button[^>]*aria-label="从指定节点执行"[^>]*>/)?.[0]
  assert.ok(executeButton)
  assert.doesNotMatch(executeButton, /disabled=""/)
})

test('规划冷重入无本地流时仍能停止，后台待确认及终态不会被旧 running 消息误判', () => {
  const state = { transportState: 'idle', workflow: {
    summary: { status: 'running', phase: 'technical_planning' }
  }, recovery: { classification: 'running' } } as ApplicationPlanningCurrentState
  assert.equal(generationControlOwner(false, false, planningGenerationRunning(state)), 'planning')
  const html = renderToStaticMarkup(createElement(ChatComposer, {
    copy: { title: '规划 Agent', placeholder: '修改技术规划' } as any,
    draft: '', loading: planningGenerationRunning(state), stopping: false, workspaceBusy: false,
    workspaceRoot: '/tmp/planning-reentry', selectedSkills: [],
    onDraftChange: () => undefined, onSelectedSkillsChange: () => undefined,
    onSend: async () => undefined, onStopGenerating: () => undefined
  }))
  assert.match(html, /<button[^>]*aria-label="结束任务"/)
  assert.doesNotMatch(html, /<button[^>]*aria-label="结束任务"[^>]*disabled/)
  for (const classification of ['awaiting_user', 'completed', 'failed', 'stopped', 'cancelled'] as const) {
    assert.equal(planningGenerationRunning({ ...state,
      recovery: { ...state.recovery!, classification } }), false)
  }
  assert.equal(planningGenerationRunning({ ...state, checkpointMissing: true }), false)
  assert.equal(planningGenerationRunning({ ...state, recovery: undefined }), true)
  assert.equal(planningGenerationRunning({ ...state, recovery: undefined,
    workflow: { ...state.workflow!, summary: { status: 'requires_user_input' } } }), false)
  assert.equal(planningGenerationRunning(undefined), false)
})

const session = { sessionId: 'session-1', workflowId: 'app-1' } as SessionIdentity

/** 构造无本地流连接、但后端仍在生成任务的重入状态。 */
function fixture(revision = 1): ApplicationLifecycle {
  const execution: WorkbenchExecution = {
    runId: 'run-1',
    threadId: 'graph-thread',
    ownerSessionId: session.sessionId,
    scope: 'page',
    targetId: 'orders',
    phase: 'prepare_build_tasks',
    status: 'running',
    startedAt: '2026-10-05T00:00:00Z',
    updatedAt: '2026-10-05T00:00:00Z'
  }
  const dag = {
    schemaVersion: 'dag-generation.v1',
    planningRunId: 'plan-1',
    revision,
    status: 'active',
    phase: 'generating_units',
    units: [],
    globalIssues: [],
    summary: {}
  } as DagGenerationSnapshot
  return {
    application: { id: 'app-1' },
    revision: 1,
    activeExecutions: { 'run-1': execution },
    extensions: { workbenchProgress: { 'run-1': { ...execution, dagGeneration: dag } } }
  } as ApplicationLifecycle
}

test('重入恢复运行状态和已有任务进度，重复读取不增加消息', () => {
  const lifecycle = fixture()
  assert.equal(workbenchExecutionRunning(ownedWorkbenchExecution(lifecycle, session)), true)
  const first = restoreWorkbenchPresentation([], lifecycle, session)
  assert.equal(first.workflow?.runId, 'run-1')
  assert.equal(first.messages[0].processSteps?.[0].dagGeneration?.revision, 1)
  const second = restoreWorkbenchPresentation(first.messages, fixture(2), session)
  assert.equal(second.messages.length, 1)
  assert.equal(second.messages[0].processSteps?.[0].dagGeneration?.revision, 2)
})

test('二次修改重开后无本地流，恢复的真实执行仍显示可用结束任务按钮', () => {
  const lifecycle = fixture()
  const messages = [{ id: 1, role: 'assistant', content: '', workflow: {
    runId: 'run-1', threadId: 'graph-thread', events: [],
    summary: { status: 'running', intent: 'implementation_fix' },
    state: { workflow_scope: 'conversation' }
  } }] as AgentChatMessage[]
  const restored = restoreWorkbenchPresentation(messages, lifecycle, session)
  assert.equal(isConversationWorkflow(restored.workflow), true)
  const owner = generationControlOwner(false,
    workbenchExecutionRunning(ownedWorkbenchExecution(lifecycle, session)), false)
  assert.equal(owner, 'workflow')
  const html = renderToStaticMarkup(createElement(ChatComposer, {
    activeWorkflow: restored.workflow,
    copy: { title: '应用开发助手', placeholder: '描述需求' } as any,
    draft: '', loading: Boolean(owner), stopping: false, workspaceBusy: false,
    workspaceRoot: '/tmp/reopen-end-control', selectedSkills: [],
    onDraftChange: () => undefined, onSelectedSkillsChange: () => undefined,
    onSend: async () => undefined, onStopGenerating: () => undefined
  }))
  assert.match(html, /<button[^>]*aria-label="结束任务"/)
  assert.doesNotMatch(html, /<button[^>]*aria-label="结束任务"[^>]*disabled/)
  assert.doesNotMatch(html, /暂停执行|aria-label="发送给 Workflow"/)
  lifecycle.activeExecutions = {}
  assert.equal(generationControlOwner(false,
    workbenchExecutionRunning(ownedWorkbenchExecution(lifecycle, session)), false), undefined)
  assert.equal(generationControlOwner(false, false, true), 'planning')
})

test('冷进入以 checkpoint 的真实确认覆盖旧暂停，不从 lifecycle 待确认镜像恢复', () => {
  const lifecycle = fixture()
  const execution = lifecycle.activeExecutions['run-1']
  execution.status = 'awaiting_user'
  execution.phase = 'test_phase_confirmation'
  execution.pendingInteraction = { id: 'current-gate', type: 'test_phase_confirmation', basedOnRevision: 10,
    payload: { mode: 'test_phase_confirmation', message: '进入测试阶段' }, artifactRefs: [], createdAt: '', submittedAt: null }
  const messages = [{ id: 99, role: 'assistant', content: '已停止生成。',
    workflow: { runId: execution.runId, threadId: execution.threadId, events: [],
      summary: { status: 'stopped', phase: execution.phase } } }] as AgentChatMessage[]
  assert.equal(restoreWorkbenchPresentation(messages, lifecycle, session).workflow, undefined)
  lifecycle.extensions.sessionWorkflow = {
    runId: execution.runId, threadId: execution.threadId, events: [],
    summary: { status: 'requires_user_input', phase: execution.phase, lifecycle },
    state: { clarification: { mode: 'test_phase_confirmation', message: '进入测试阶段' } }
  }
  const restored = restoreWorkbenchPresentation(messages, lifecycle, session)
  assert.equal(restored.messages.length, 1)
  assert.equal(restored.messages[0].id, 99)
  assert.equal(restored.workflow?.summary.status, 'requires_user_input')
  assert.equal(restored.workflow?.state?.clarification?.message, '进入测试阶段')
  assert.equal(workflowInteractionAvailability(restored.workflow!, lifecycle), 'active')
  assert.equal(workflowMessageInteractionAvailability(restored.workflow!, lifecycle, true, false), 'active')
  assert.equal(deriveDisplayedPlanExecutionMode(restored.workflow, false), 'awaiting_test_phase_confirmation')
  assert.equal(messages[0].workflow?.summary.status, 'stopped')
})

test('旧来源确认不能覆盖当前 Runtime 或 checkpoint 的开发目标选择结果', () => {
  const lifecycle = fixture()
  lifecycle.activeExecutions['run-1'].status = 'awaiting_user'
  lifecycle.activeExecutions['run-1'].phase = 'conversation'
  lifecycle.activeExecutions['run-1'].pendingInteraction = {
    id: 'old-impact', type: 'impact_confirmation', basedOnRevision: 1,
    payload: { mode: 'revision_impact_confirmation' }, artifactRefs: [], createdAt: '', submittedAt: null
  }
  const selected = { runId: 'development', threadId: 'graph-thread', events: [],
    summary: { status: 'completed', phase: 'api_design_readiness_gate' },
    state: { clarification: { mode: 'development_target_selection', message: '你想开发哪个页面或 API？' } }
  }
  const messages = [{ id: 101, role: 'assistant', content: '', workflow: selected }] as AgentChatMessage[]
  assert.equal(resolveCurrentWorkbenchWorkflow(undefined, lifecycle), undefined)
  assert.equal(deriveDisplayedPlanExecutionMode(resolveCurrentWorkbenchWorkflow(undefined, lifecycle), false), 'idle')
  const live = restoreWorkbenchPresentation(messages, lifecycle, session, selected)
  assert.equal(live.workflow, selected)
  assert.equal(live.messages, messages)
  lifecycle.extensions.sessionWorkflow = selected
  const cold = restoreWorkbenchPresentation(messages, lifecycle, session)
  assert.equal(cold.workflow?.state?.clarification?.mode, 'development_target_selection')
  assert.equal(cold.messages, messages)
  for (const restored of [live, cold]) {
    assert.equal(workbenchWorkflowRunning(restored.workflow), false)
    assert.equal(deriveDisplayedPlanExecutionMode(restored.workflow, false), 'idle')
    assert.equal(generationControlOwner(false, workbenchWorkflowRunning(restored.workflow), false), undefined)
    const html = renderToStaticMarkup(createElement(ChatComposer, {
      activeWorkflow: restored.workflow, copy: { title: '应用开发助手', placeholder: '描述需求' } as any,
      draft: '', loading: workbenchWorkflowRunning(restored.workflow), stopping: false, workspaceBusy: false,
      workspaceRoot: '/tmp/completed-revision-input', selectedSkills: [],
      onDraftChange: () => undefined, onSelectedSkillsChange: () => undefined,
      onSend: async () => undefined, onStopGenerating: () => undefined
    }))
    assert.match(html, /textarea/)
    assert.doesNotMatch(html, /aria-label="结束任务"/)
  }
  // 旧来源仍登记为 running 时，当前 checkpoint 的完成事实也不能被反向改写为 loading。
  lifecycle.activeExecutions['run-1'].status = 'running'
  const completed = restoreWorkbenchPresentation(messages, lifecycle, session)
  assert.equal(workbenchWorkflowRunning(completed.workflow), false)
  assert.equal(deriveDisplayedPlanExecutionMode(completed.workflow, false), 'idle')
  lifecycle.extensions.sessionWorkflow = undefined
  assert.equal(workbenchWorkflowRunning(resolveCurrentWorkbenchWorkflow(undefined, lifecycle)), false)
})

test('重入真正运行及停止中的 checkpoint 保留原停止等待入口', () => {
  const lifecycle = fixture()
  lifecycle.activeExecutions['run-1'].status = 'stopping'
  const draining = restoreWorkbenchPresentation([], lifecycle, session)
  assert.equal(workbenchWorkflowRunning(draining.workflow), true)
  assert.equal(deriveDisplayedPlanExecutionMode(draining.workflow, true), 'stopping')
  lifecycle.extensions.sessionWorkflow = {
    runId: 'current', threadId: 'graph-thread', events: [], summary: { status: 'stopped', phase: 'build' }
  }
  const stopped = restoreWorkbenchPresentation([], lifecycle, session)
  assert.equal(workbenchWorkflowRunning(stopped.workflow), false)
  assert.equal(deriveDisplayedPlanExecutionMode(stopped.workflow, false), 'stopped')
})

test('其它会话和错线程进度不能借用', () => {
  const lifecycle = fixture()
  assert.equal(
    restoreWorkbenchPresentation([], lifecycle, { sessionId: 'other' } as SessionIdentity).workflow,
    undefined
  )
  lifecycle.extensions.workbenchProgress!['run-1'].threadId = 'other-thread'
  assert.equal(
    restoreWorkbenchPresentation([], lifecycle, session).messages[0].processSteps?.[0]
      .dagGeneration,
    undefined
  )
})

test('失败收口运行态，已完成任务不重新显示执行中', () => {
  const lifecycle = fixture()
  lifecycle.activeExecutions!['run-1'].status = 'failed'
  assert.equal(workbenchExecutionRunning(ownedWorkbenchExecution(lifecycle, session)), false)
  assert.equal(
    restoreWorkbenchPresentation([], lifecycle, session).workflow?.summary.status,
    'failed'
  )
  lifecycle.activeExecutions!['run-1'].status = 'completed'
  assert.equal(restoreWorkbenchPresentation([], lifecycle, session).workflow, undefined)
})

test('Durable 已确认中断时，旧 running 不得继续阻塞恢复入口', () => {
  const lifecycle = fixture()
  lifecycle.extensions.executionRecovery = {
    schemaVersion: 'execution-recovery.v1', generatedAt: '2026-10-05T00:01:00Z',
    candidates: [{ executionKind: 'workbench', sourceRunId: 'run-1', ownerSessionId: session.sessionId, threadId: 'graph-thread', executionStatus: 'interrupted' } as ExecutionRecoveryCandidate]
  }
  assert.equal(workbenchExecutionRunning(ownedWorkbenchExecution(lifecycle, session)), false)
  assert.equal(restoreWorkbenchPresentation([], lifecycle, session).workflow, undefined)
})

/** 已终止的测试在本地消息中可能还带着后端启动检查的最后一帧。 */
test('中断测试保留前三项检查，旧运行帧不再阻塞重测或影响新 Run', () => {
  const lifecycle = fixture()
  lifecycle.activeExecutions['run-1'].phase = 'integration_test'
  lifecycle.extensions.executionRecovery = {
    schemaVersion: 'execution-recovery.v1', generatedAt: '2026-10-05T00:01:00Z',
    candidates: [{ executionKind: 'workbench', sourceRunId: 'run-1', ownerSessionId: session.sessionId,
      threadId: 'graph-thread', executionStatus: 'interrupted', message: '从第一项开始',
      recoveryActionPlan: { primaryAction: { kind: 'restart_stage', targetNode: 'integration_test' } }
    } as ExecutionRecoveryCandidate]
  }
  const messages = [{ id: 99, role: 'assistant', content: '',
    workflow: { runId: 'run-1', threadId: 'graph-thread', events: [],
      summary: { status: 'running', phase: 'integration_test' } },
    processSteps: [{ id: 'tests', kind: 'workflow', nodeName: 'integration_test', status: 'running',
      title: '测试', detail: '', sequence: 1, checks: ['a', 'b', 'c', 'backend_startup'].map((id) => ({
        id, name: id, required: true, status: id === 'backend_startup' ? 'running' : 'passed'
      })) }]
  }] as AgentChatMessage[]
  const old = messages[0].workflow!
  assert.equal(resolveCurrentWorkbenchWorkflow(old, lifecycle), undefined)
  const restored = restoreWorkbenchPresentation(messages, lifecycle, session)
  assert.equal(restored.messages[0].processSteps?.[0].checks?.length, 3)
  assert.equal(messages[0].processSteps?.[0].checks?.length, 4)
  assert.equal(resolveCurrentWorkbenchWorkflow({ ...old, runId: 'new' }, lifecycle)?.runId, 'new')
})

/** 展示副本撤下过期的扫描动画和旧动作，同时保留历史与新一轮进度。 */
test('中断审查不再显示旧运行帧，新扫描和其他会话不受影响', () => {
  const lifecycle = fixture()
  lifecycle.activeExecutions['run-1'].phase = 'code_review'
  lifecycle.extensions.executionRecovery = {
    schemaVersion: 'execution-recovery.v1', generatedAt: '2026-10-05T00:01:00Z',
    candidates: [{ executionKind: 'workbench', sourceRunId: 'run-1', ownerSessionId: session.sessionId,
      threadId: 'graph-thread', executionStatus: 'interrupted', message: '重新审查',
      recoveryActionPlan: { primaryAction: { kind: 'restart_stage', targetNode: 'code_review' } }
    } as ExecutionRecoveryCandidate]
  }
  const messages = [{ id: 100, role: 'assistant', content: '审查历史',
    workflow: { runId: 'run-1', threadId: 'graph-thread', events: [],
      summary: { status: 'running', phase: 'code_review', codeReviewScan: { status: 'running', currentFile: 'a.ts' } } },
    processSteps: [{ id: 'scan', kind: 'workflow', nodeName: 'code_review', status: 'running',
      title: '代码审查', detail: '', sequence: 1 }]
  }] as AgentChatMessage[]
  const old = messages[0].workflow!
  const restored = restoreWorkbenchPresentation(messages, lifecycle, session, old)
  assert.equal(restored.workflow, undefined)
  assert.equal(workflowShouldShowCodeReview(restored.messages[0].workflow), false)
  assert.equal(restored.messages[0].processSteps?.[0].title, '上次审查已中断')
  assert.equal(restored.messages[0].content, '审查历史')
  assert.equal(old.summary.status, 'running')
  assert.equal(resolveCurrentWorkbenchWorkflow({ ...old, runId: 'new' }, lifecycle)?.runId, 'new')
  assert.equal(resolveCurrentWorkbenchWorkflow({ ...old, threadId: 'other' }, lifecycle)?.threadId, 'other')
})

test('相同 lifecycle revision 的进度可更新，迟到读取不能倒退或复活旧 Run', () => {
  const merged = latestApplicationLifecycle(fixture(1), fixture(4))
  assert.equal(merged.extensions.workbenchProgress!['run-1'].dagGeneration?.revision, 4)
  const late = latestApplicationLifecycle(merged, fixture(2))
  assert.equal(late.extensions.workbenchProgress!['run-1'].dagGeneration?.revision, 4)
  const ended = { ...fixture(), revision: 2, activeExecutions: {}, extensions: {} }
  assert.deepEqual(latestApplicationLifecycle(late, ended).extensions.workbenchProgress, {})
  assert.equal(latestApplicationLifecycle(ended, fixture()), ended)
})

test('checkpoint 会话投影独立更新，不受 lifecycle revision 限制，也能明确撤下旧结果', () => {
  const current = fixture()
  const previous = { runId: 'source', threadId: 'graph-thread', events: [],
    summary: { status: 'completed', phase: 'conversation' } }
  const selected = { runId: 'development', threadId: 'graph-thread', events: [],
    summary: { status: 'completed', phase: 'api_design_readiness_gate' },
    state: { clarification: { mode: 'development_target_selection' } } }
  current.extensions.sessionWorkflow = previous
  const result = { runId: selected.runId, threadId: selected.threadId, ownerSessionId: session.sessionId,
    startedAt: '2026-11-29T00:00:00Z', workflow: selected }
  for (const revision of [current.revision, current.revision - 1]) {
    const incoming = { ...current, revision, extensions: { sessionWorkflow: selected, workbenchResult: result } }
    const merged = latestApplicationLifecycle(current, incoming)
    assert.equal(merged.revision, current.revision)
    assert.equal(resolveCurrentWorkbenchWorkflow(undefined, merged)?.runId, selected.runId)
    assert.equal(merged.extensions.workbenchResult, result)
    const cleared = latestApplicationLifecycle(merged, { ...incoming,
      extensions: { sessionWorkflow: null, workbenchResult: undefined } })
    assert.equal(resolveCurrentWorkbenchWorkflow(undefined, cleared), undefined)
    assert.equal(cleared.extensions.workbenchResult, undefined)
  }
})

test('重复或较旧的同运行进度保留生命周期引用，真实新进度仍更新', () => {
  const current = fixture(4)
  assert.equal(latestApplicationLifecycle(current, fixture(4)), current)
  assert.equal(latestApplicationLifecycle(current, fixture(2)), current)
  const newer = latestApplicationLifecycle(current, fixture(5))
  assert.notEqual(newer, current)
  assert.equal(newer.extensions.workbenchProgress!['run-1'].dagGeneration?.revision, 5)
})

test('其他会话的迟到进度不能清掉当前运行的有效进度', () => {
  const current = fixture(4)
  const foreign = fixture(5)
  foreign.extensions.workbenchProgress!['run-1'].ownerSessionId = 'other-session'
  assert.equal(latestApplicationLifecycle(current, foreign), current)
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement, useEffect, useState } from 'react'
import { act, create } from 'react-test-renderer'
import { renderToStaticMarkup } from 'react-dom/server'
import { WorkbenchPhaseProvider } from '../src/renderer/src/context/WorkbenchPhaseContext'
import { useWorkbenchPhase } from '../src/renderer/src/context/workbenchPhaseState'
import { reduceApplicationPlanningCurrentState, type ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import { planningWorkflowScope } from '../src/renderer/src/service/applicationPlanningWorkflowState'
import { branchIterationScope } from '../src/renderer/src/service/applicationBranches'
import { technicalRevisionStageEntryReady } from '../src/renderer/src/components/AiChatPanel/formalRevisionStartRetry'
import type { SessionIdentity } from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import type { WorkflowRunPayload, WorkflowDesignStageRevisionStart } from '../src/renderer/src/typings'
import { useApplicationPlanningRuntimes } from '../src/renderer/src/hooks/useApplicationPlanningRuntimes'
import { planningStageAccess, runningDevelopmentSession } from '../src/renderer/src/components/AiChatPanel/planningStageAccess'
import PlanningHistoryNotice from '../src/renderer/src/components/AiChatPanel/components/PlanningHistoryNotice'
import { SessionRuntimeProvider, useSessionRuntimeStore, type SessionRuntimeStore } from '../src/renderer/src/components/AiChatPanel/hooks/useSessionRuntimeStore'

test('技术修改交接后的稀疏首帧不重挂工作台，实际技术节点到达后自动切到目标计划会话', async () => {
  const originalWindow = globalThis.window
  const storage = new Map<string, string>()
  globalThis.window = { localStorage: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => { storage.set(key, value) }
  } } as unknown as Window & typeof globalThis
  const target = { sessionId: 'revision-session', threadId: 'revision-thread', workbenchPhase: 'planning' } as SessionIdentity
  const workflow: WorkflowRunPayload = { runId: 'handoff-run', threadId: target.threadId, events: [],
    summary: { phase: 'template_preparation', status: 'completed' }, state: {
      phase: 'template_preparation', planningScopeId: 'design-scope', planning_development_entered: true
    } }
  let current = { application: { id: 'navigation-app' }, threadId: target.threadId, workflow,
    transportState: 'idle', connection: { status: 'healthy', requestGeneration: 0 }
  } as ApplicationPlanningCurrentState
  let prepareEntry!: (session: SessionIdentity) => void
  let visiblePhase = ''
  let visibleThread: string | undefined
  let mounts = 0
  /** 保留确认点击产生的待跳转身份，使用产品现有节点判定与真实阶段 Provider。 */
  function PendingEntry(): null {
    const [pending, setPending] = useState<SessionIdentity>()
    const { phase, switchPhase } = useWorkbenchPhase()
    prepareEntry = setPending
    visiblePhase = phase
    useEffect(() => { mounts++ }, [])
    useEffect(() => {
      if (!pending || !technicalRevisionStageEntryReady(pending, current.workflow)) return
      visibleThread = pending.threadId
      setPending(undefined)
      switchPhase('planning', 'auto')
    }, [pending, current.workflow, switchPhase])
    return null
  }
  /** 按工作台实际的作用域键渲染，捕获进度消息导致的意外重挂载。 */
  function renderWorkbench(): ReturnType<typeof createElement> {
    const scope = planningWorkflowScope(current.workflow, current.threadId)
    return createElement(WorkbenchPhaseProvider, {
      key: branchIterationScope('v1_34', scope), applicationId: current.application.id,
      versionId: 'v1_34', planningThreadId: scope, planningWorkflow: current.workflow,
      children: createElement(PendingEntry)
    })
  }
  let root: ReturnType<typeof create> | undefined
  try {
    await act(async () => { root = create(renderWorkbench()) })
    await act(async () => { prepareEntry(target) })
    assert.equal(visiblePhase, 'development')
    const sparse: WorkflowRunPayload = { runId: 'new-run', threadId: target.threadId, events: [],
      summary: { status: 'running' }, state: {} }
    current = reduceApplicationPlanningCurrentState(current, { type: 'workflow_received',
      applicationId: current.application.id, threadId: target.threadId, workflow: sparse })
    await act(async () => { root!.update(renderWorkbench()) })
    assert.equal(mounts, 1, '新 Run 的首帧不能清掉本次待跳转状态')
    assert.equal(visiblePhase, 'development', '尚未进入技术节点时保留来源界面')
    const begun: WorkflowRunPayload = { ...sparse, summary: { phase: 'technical_planning_begin', status: 'running' },
      state: { phase: 'technical_planning_begin', change_id: 'current-change', planningScopeId: 'design-scope' } }
    current = reduceApplicationPlanningCurrentState(current, { type: 'workflow_received',
      applicationId: current.application.id, threadId: target.threadId, workflow: begun })
    await act(async () => { root!.update(renderWorkbench()) })
    assert.equal(mounts, 1)
    assert.equal(visiblePhase, 'planning')
    assert.equal(visibleThread, target.threadId)
    assert.equal(current.workflow?.runId, 'new-run', '新运行的进度仍正常接管')
    assert.equal(sparse.state?.planningScopeId, undefined, '不改写原始消息')
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.window = originalWindow
  }
})

test('开发运行中回看设计或计划只显示原只读卡，停止收口后按当前规划现场展示', async () => {
  const application = { id: 'navigation-app', workspaceRoot: '/workspace/cakes' }
  const identity = { key: 'development-key', sessionId: 'development-session', threadId: 'development-thread',
    workflowId: application.id, workspaceRoot: application.workspaceRoot, workbenchPhase: 'development',
    editorMode: 'frontend' } as SessionIdentity
  const unfinished: WorkflowRunPayload = { runId: 'old-planning-run', threadId: 'plan-thread', events: [],
    summary: { phase: 'technical_planning_generate', status: 'stopped' }, state: { phase: 'technical_planning_generate' } }
  let view: 'product' | 'planning' | 'development' = 'planning'
  let store!: SessionRuntimeStore
  /** 用真实运行登记和原只读组件验证跨阶段浏览，不启动 AI 或读取共享 lifecycle。 */
  function Probe(): ReturnType<typeof createElement> {
    store = useSessionRuntimeStore()
    const execution = runningDevelopmentSession(store.sessionExecutions, application)
    const access = planningStageAccess({ phase: view, workflow: unfinished, enteredDevelopment: false,
      developmentRunning: Boolean(execution), sessionThreadId: unfinished.threadId })
    return access.historyOnly
      ? createElement('section', { dangerouslySetInnerHTML: { __html: renderToStaticMarkup(
        createElement(PlanningHistoryNotice, { access, onReturn: () => undefined })) } })
      : createElement('textarea', { 'aria-label': '当前阶段输入' })
  }
  let root: ReturnType<typeof create> | undefined
  /** 读取真实底栏渲染内容，断言不存在结束、调试或输入控件。 */
  const assertReadonly = (): void => {
    const content = JSON.stringify(root!.toJSON())
    assert.match(content, /开发阶段正在运行/)
    assert.match(content, /暂时不能对话/)
    assert.match(content, /前往开发阶段/)
    assert.doesNotMatch(content, /textarea|结束任务|Workflow 调试/)
  }
  try {
    await act(async () => { root = create(createElement(SessionRuntimeProvider, null, createElement(Probe))) })
    assert.equal(root.root.findAllByType('textarea').length, 1, '未运行时不能凭旧规划节点锁开发任务')
    await act(async () => { assert.equal(store.acquireSessionExecution(identity, false, 'build'), undefined) })
    assertReadonly()
    await act(async () => { store.updateSessionExecutionStatus(identity.key, 'running') })
    assertReadonly()
    assert.equal(runningDevelopmentSession(store.sessionExecutions, application)?.identity.sessionId,
      identity.sessionId, '返回原开发会话，不使用旧规划 Thread')
    view = 'product'
    await act(async () => { root!.update(createElement(SessionRuntimeProvider, null, createElement(Probe))) })
    assertReadonly()
    view = 'development'
    await act(async () => { root!.update(createElement(SessionRuntimeProvider, null, createElement(Probe))) })
    assert.equal(root.root.findAllByType('textarea').length, 1, '开发会话自身保留原控制')
    view = 'planning'
    await act(async () => {
      store.updateSessionExecutionStatus(identity.key, 'stopping')
      root!.update(createElement(SessionRuntimeProvider, null, createElement(Probe)))
    })
    assertReadonly()
    await act(async () => { store.releaseSessionExecution(identity.key) })
    assert.equal(root.root.findAllByType('textarea').length, 1, '真实收口后不留下运行锁')
    for (const other of [{ ...identity, key: 'other-app', workflowId: 'another-app' },
      { ...identity, key: 'other-clone', workspaceRoot: '/workspace/another-clone' }]) {
      await act(async () => { store.acquireSessionExecution(other, false, 'build') })
      assert.equal(root.root.findAllByType('textarea').length, 1, '其它应用或克隆目录不能形成运行提示')
    }
  } finally {
    await act(async () => { root?.unmount() })
  }
})

test('开发新发起修订直接启动新 Thread，不读取或复制旧规划确认卡', async () => {
  const savedFetch = globalThis.fetch
  let current = { application: { id: 'revision-app', workspaceRoot: '/workspace/revision' },
    threadId: 'old-plan', transportState: 'idle', connection: { status: 'healthy', requestGeneration: 0 },
    workflow: { runId: 'old-run', threadId: 'old-plan', events: [],
      summary: { status: 'requires_user_input', phase: 'technical_planning' },
      state: { planningScopeId: 'original-scope', application_planning_interrupt: { gateId: 'old-gate' },
        clarification: { mode: 'technical_plan_revision_clarification', questions: [{ question: '旧问题' }] } } },
    recovery: { classification: 'awaiting_user' }
  } as ApplicationPlanningCurrentState
  let controller!: ReturnType<typeof useApplicationPlanningRuntimes>
  const published: WorkflowRunPayload[] = []
  const calls: string[] = []
  const incoming: WorkflowRunPayload = { runId: 'new-run', threadId: 'new-plan', events: [],
    summary: { status: 'requires_user_input', phase: 'technical_planning' },
    state: { phase: 'technical_planning', application_planning_interrupt: { gateId: 'new-gate' } } }
  /** 挂载真实管理器，禁止发生旧 checkpoint 读取和阶段交接请求。 */
  function Probe(): null {
    controller = useApplicationPlanningRuntimes({ activePlannings: [current], getPlanningState: () => current,
      dispatchPlanningEvent: event => { current = reduceApplicationPlanningCurrentState(current, event) },
      publishContent: () => {}, publishReply: () => {}, publishWorkflow: (_applicationId, workflow) => { published.push(workflow) },
      onTechnicalPlanConfirmed: async () => false, onRevisionContinuation: async () => {},
      createSession: thread => ({ hasActiveRun: () => false, stop: async () => {},
        sendMessage: async (text, options) => {
          calls.push(thread)
          assert.equal(thread, 'new-plan')
          assert.equal(text, '本次新的修改要求')
          assert.equal(options.workflowAction, 'start_technical_revision')
          assert.equal(current.workflow?.state?.clarification, undefined)
          assert.equal(current.workflow?.state?.application_planning_interrupt, undefined)
          assert.equal(current.workflow?.state?.planningScopeId, 'original-scope')
          options.onWorkflow?.(incoming)
          return { answer: '', workflow: incoming, toolCalls: [] }
        } }) })
    return null
  }
  globalThis.fetch = async () => { throw new Error('新修改不应读取或交接旧规划') }
  let root: ReturnType<typeof create> | undefined
  try {
    await act(async () => { root = create(createElement(Probe)) })
    const input = { request: '本次新的修改要求', target: { type: 'application' },
      impact: { formalBranch: 'workbench_plan_revision', interactionId: 'new-impact' },
      sourceSessionId: 'development', sourceConversationThreadId: 'development-thread', sourceRunId: 'source-run'
    } as WorkflowDesignStageRevisionStart
    await act(async () => { await controller.startDesignRevision(current.application.id, input,
      { threadId: 'new-plan', phase: 'planning' }) })
    assert.deepEqual(calls, ['new-plan'])
    assert.ok(published.length)
    assert.ok(published.every(workflow => workflow.threadId === 'new-plan'), JSON.stringify(published))
    assert.ok(published.every(workflow => !JSON.stringify(workflow).includes('old-gate')))
    await act(async () => { root!.update(createElement(Probe)) })
    assert.deepEqual(calls, ['new-plan'], '显式启动不会被挂载 effect 再启动一次')
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = savedFetch
  }
})

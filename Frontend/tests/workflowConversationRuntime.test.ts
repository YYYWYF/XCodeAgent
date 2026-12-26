import { workspaceRecoveryAttachments } from '../src/renderer/src/service/workspaceRecoveryAttachments'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement, type MutableRefObject, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import type { AgUiChatSession } from '../src/renderer/src/service/agUiAgent'
import type { AgentChatMessage } from '../src/renderer/src/components/AiChatPanel/types'
import {
  currentDagConfirmationPlan,
  pendingDagConfirmationExecution,
  pendingDagConfirmationWorkflow,
  pendingDagOwnerSessionId
} from '../src/renderer/src/components/AiChatPanel/stageOutputState'
import {
  applicationMutationReadonlyForSession,
  resolveApplicationMutationOwnership
} from '../src/renderer/src/components/AiChatPanel/applicationOwnership'
import {
  createSessionIdentity,
  type SessionExecutionEntry,
  type SessionIdentity
} from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import { useWorkflowConversation } from '../src/renderer/src/components/AiChatPanel/hooks/useWorkflowConversation'
import { useWorkbenchRunRefresh } from '../src/renderer/src/components/AiChatPanel/hooks/useWorkbenchRunRefresh'
import { mergeWorkbenchResult } from '../src/renderer/src/components/AiChatPanel/workbenchResultRecovery'
import NextDevelopmentGuide from '../src/renderer/src/components/AiChatPanel/components/NextDevelopmentGuide'
import { canRestorePendingWorkflowInput, type PendingWorkflowInput } from '../src/renderer/src/components/AiChatPanel/pendingWorkflowInput'
import { workflowClarification } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/workflowClarification'
import { deriveDisplayedPlanExecutionMode, resolveWorkflowForDisplay } from '../src/renderer/src/components/AiChatPanel/planExecutionMode'
import { resolveCurrentWorkbenchWorkflow } from '../src/renderer/src/components/AiChatPanel/workbenchRunPresentation'
import { acceptancePreviewRequestForWorkflow } from '../src/renderer/src/components/AiChatPanel/acceptancePreview'
import { latestApplicationLifecycle } from '../src/renderer/src/service/activeApplicationPlanning'
import type {
  ApplicationConfig,
  ApplicationLifecycle,
  ExecutionRecoveryCandidate,
  WorkflowBuildTaskPlanConfirmation,
  WorkflowRunPayload
} from '../src/renderer/src/typings'

const WORKSPACE_ROOT = '/tmp/devagentstudio-workflow-runtime-test'
const APPLICATION_ID = 'application-workflow-runtime-test'
const OWNER_SESSION_ID = 'session-owner'
const OWNER_THREAD_ID = 'thread-owner'
const WORKFLOW_EXECUTION_THREAD_ID = 'workflow-thread-regenerate'
const DRAFT_DIGEST = 'a'.repeat(64)

test('底部读取的 Runtime 不借用历史确认，冷读取后采用当前 checkpoint 的完成结果', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  const identity = buildSessionIdentity()
  const history = { runId: 'source', threadId: identity.threadId, events: [],
    summary: { status: 'requires_user_input', phase: 'conversation' }
  } as WorkflowRunPayload
  const current = { runId: 'development', threadId: identity.threadId, events: [],
    summary: { status: 'completed', phase: 'api_design_readiness_gate',
      clarification: { mode: 'development_target_selection' } }
  } as WorkflowRunPayload
  const lifecycle = buildIdleLifecycle()
  lifecycle.extensions.sessionWorkflow = current
  let scopedReads = 0
  let finishRead!: () => void
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let root: ReactTestRenderer | undefined
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  params.getSessionMessages = () => [{ id: 1, role: 'assistant', content: '', workflow: history }]
  /** 挂载真实 Hook，区分读取前的历史回看与读取后的当前执行投影。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    useWorkbenchRunRefresh(runtime.runtimeWorkflow?.summary.status === 'running' ? current.runId : undefined,
      identity.key, runtime.refreshExecutionRecoveryLifecycle)
    return createElement('div')
  }
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body))
    if (request.forwardedProps.applicationLifecycle.sessionId) {
      scopedReads++
      if (scopedReads === 1) {
        await new Promise<void>((resolve) => { finishRead = resolve })
        return sseResponse(request.threadId, request.runId, { applicationLifecycle: {
          ...lifecycle, extensions: { ...lifecycle.extensions, sessionWorkflow: {
            ...current, summary: { status: 'running', phase: 'api_design_readiness_gate' }
          } }
        } })
      }
    }
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    assert.equal(runtime.activeWorkflow, history)
    assert.equal(runtime.runtimeWorkflow, undefined)
    await act(async () => { finishRead() })
    assert.equal(runtime.runtimeWorkflow?.runId, current.runId)
    assert.equal(runtime.runtimeWorkflow?.summary.status, 'completed')
    assert.equal(runtime.loading, false)
    assert.equal(scopedReads, 2, '冷重入轮询必须重新读取同一会话的 checkpoint 才能释放输入区')
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('验收请求收尾后仍可自动预览，重入时按原审查线程读取并提交验收', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: Object.assign(new EventTarget(), {
      devAgentStudio: { agentBaseUrl: 'http://agent.test' }
    })
  })
  const identity: SessionIdentity = {
    ...buildSessionIdentity('acceptance-session', 'acceptance-chat'),
    workbenchPhase: 'acceptance'
  }
  const threadId = 'reused-review-thread'
  const initial = buildIdleLifecycle()
  const waiting: WorkflowRunPayload = {
    runId: 'acceptance-run',
    threadId,
    events: [],
    summary: {
      phase: 'acceptance',
      status: 'requires_user_input',
      previewUrl: 'http://127.0.0.1:3000',
      clarification: { mode: 'page_acceptance' },
      launchResult: { attempt_id: 'launch-attempt' },
      lifecycle: initial
    }
  }
  const lifecycle: ApplicationLifecycle = {
    ...initial,
    revision: 2,
    activeExecutions: {
      [waiting.runId]: {
        runId: waiting.runId,
        threadId,
        ownerSessionId: identity.sessionId,
        phase: 'acceptance',
        status: 'awaiting_user',
        scope: 'application',
        startedAt: initial.updatedAt,
        updatedAt: initial.updatedAt,
        pendingInteraction: {
          id: 'acceptance',
          type: 'page_acceptance',
          basedOnRevision: 2,
          createdAt: initial.updatedAt,
          artifactRefs: [],
          payload: {}
        }
      }
    }
  }
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let root: ReactTestRenderer | undefined
  let coldRead = false
  let submitted: unknown
  const scopedThreads: string[] = []
  const session = {
    threadId,
    endpointUrl: 'http://agent.test/workflow/run',
    /** 返回同一验收运行的待确认回执，用户提交后返回完成结果。 */
    sendMessage: async (
      _message: string,
      options: Parameters<AgUiChatSession['sendMessage']>[1]
    ) => {
      submitted = options?.clarificationAnswers?.page_acceptance
      const workflow = submitted
        ? { ...waiting, summary: { phase: 'acceptance', status: 'completed' } }
        : waiting
      options?.onWorkflow?.(workflow)
      return { answer: '验收结果', workflow, toolCalls: [] }
    }
  } as unknown as AgUiChatSession
  const params = buildRuntimeParams({
    activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: initial,
    agUiSessionsRef: { current: { [identity.key]: session } },
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined
  })
  params.getSessionMessages = () => [
    {
      id: 1,
      role: 'assistant',
      content: '',
      workflow: {
        ...waiting,
        summary: { phase: 'launch_project', status: 'failed' }
      }
    }
  ]
  /** 将底部与预览使用的实际 Hook 运行快照暴露给测试。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    return createElement('div')
  }
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body))
    const scope = request.forwardedProps.applicationLifecycle
    if (scope.sessionId) scopedThreads.push(scope.sessionThreadId)
    const snapshot =
      coldRead && scope.sessionThreadId === threadId
        ? { ...lifecycle, extensions: { ...lifecycle.extensions, sessionWorkflow: waiting } }
        : initial
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: snapshot })
  }
  try {
    await act(async () => {
      root = create(createElement(Probe))
    })
    await act(async () => {
      await runtime.handleResumePlan({ enabled: true, resumeFrom: 'launch_project' })
    })
    assert.equal(runtime.loading, false)
    assert.equal(
      deriveDisplayedPlanExecutionMode(runtime.runtimeWorkflow, runtime.loading),
      'awaiting_acceptance'
    )
    assert.equal(
      acceptancePreviewRequestForWorkflow(runtime.runtimeWorkflow, lifecycle, identity)?.attemptId,
      'launch-attempt'
    )

    await act(async () => {
      root?.unmount()
    })
    coldRead = true
    params.applicationLifecycle = lifecycle
    await act(async () => {
      root = create(createElement(Probe))
    })
    assert.deepEqual(scopedThreads, [identity.threadId, threadId])
    assert.equal(
      deriveDisplayedPlanExecutionMode(runtime.runtimeWorkflow, runtime.loading),
      'awaiting_acceptance'
    )
    assert.equal(
      acceptancePreviewRequestForWorkflow(runtime.runtimeWorkflow, lifecycle, identity)?.attemptId,
      'launch-attempt'
    )
    await act(async () => {
      assert.equal(await runtime.handleAcceptPreview(), true)
    })
    assert.equal(submitted, 'accepted')
    assert.equal(runtime.runtimeWorkflow, undefined)
  } finally {
    await act(async () => {
      root?.unmount()
    })
    workspaceRecoveryAttachments.invalidate()
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('无生命周期冷启动收口连接：业务失败展示真实错误，显式同步成功后清除', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  const fakeWindow = Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } })
  Object.defineProperty(globalThis, 'window', { configurable: true, value: fakeWindow })
  let root: ReactTestRenderer | undefined
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let failed = true
  const actions: string[] = []
  const params = buildRuntimeParams({ activeSession: buildSessionIdentity(),
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  params.applicationLifecycle = undefined
  /** 挂载真实 Hook，覆盖静态渲染无法执行的初始连接 effect。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (input, init) => {
    assert.ok(String(input).endsWith('/application-lifecycle/run'))
    const body = JSON.parse(String(init?.body))
    actions.push(body.forwardedProps.applicationLifecycle.action)
    if (!failed) return sseResponse(body.threadId, body.runId, { applicationLifecycle: buildIdleLifecycle() })
    const result = { applicationLifecycle: { schemaVersion: 1, threadId: body.threadId,
      runId: body.runId, status: 'failed', error: { type: 'ApplicationLifecycleCorruptedError',
        message: '生命周期状态文件未通过 schema 校验。' } } }
    const events = [{ type: 'RUN_STARTED', threadId: body.threadId, runId: body.runId },
      { type: 'STATE_SNAPSHOT', snapshot: result },
      { type: 'RUN_FINISHED', threadId: body.threadId, runId: body.runId, result }]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''),
      { headers: { 'content-type': 'text/event-stream' } })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    assert.equal(runtime.connectionState.status, 'healthy')
    assert.equal(runtime.lifecycleSyncError, '生命周期状态文件未通过 schema 校验。')
    assert.equal(runtime.sessionStatusReady, false)
    assert.equal(runtime.sessionStatusError, '生命周期状态文件未通过 schema 校验。')
    assert.deepEqual(actions, ['workspace_attach'])
    failed = false
    await act(async () => { assert.equal(await runtime.refreshExecutionRecoveryLifecycle(), true) })
    assert.equal(runtime.connectionState.status, 'healthy')
    assert.equal(runtime.lifecycleSyncError, undefined)
    assert.equal(runtime.sessionStatusReady, true)
    assert.equal(runtime.sessionStatusError, undefined)
    assert.deepEqual(actions, ['workspace_attach', 'workspace_attach', 'workspace_attach'])
    // 真正的网络失败仍走连接提示，不能被业务错误分类吞掉。
    globalThis.fetch = async () => { throw new TypeError('Failed to fetch') }
    await act(async () => { assert.equal(await runtime.refreshExecutionRecoveryLifecycle(), false) })
    assert.equal(runtime.connectionState.status, 'unavailable')
    assert.equal(runtime.lifecycleSyncError, undefined)
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

/** 通过真实 AG-UI 读取延迟重现反复进入和切换会话，旧请求不能提前放行新会话。 */
test('冷重入先等 scoped 状态返回，迟到旧会话回执不能标记新会话就绪', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  workspaceRecoveryAttachments.invalidate()
  const first = buildSessionIdentity()
  const second = buildSessionIdentity('second-session', 'second-thread')
  const waiting = new Map<string, () => void>()
  const params = buildRuntimeParams({ activeSession: first,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let root: ReactTestRenderer | undefined
  /** 重渲染真实 Hook，确保 session key 改变时立即撤下上一会话的就绪事实。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body))
    const sessionId = request.forwardedProps.applicationLifecycle.sessionId
    if (sessionId) await new Promise<void>((resolve) => { waiting.set(sessionId, resolve) })
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: buildIdleLifecycle() })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    assert.ok(waiting.has(first.sessionId))
    assert.equal(runtime.sessionStatusReady, false, '缓存 lifecycle 和历史均不代表 scoped 读取完成')
    params.activeSession = second
    params.draftKey = second.key
    await act(async () => { root!.update(createElement(Probe)) })
    assert.equal(runtime.sessionStatusReady, false)
    assert.ok(waiting.has(second.sessionId))
    await act(async () => { waiting.get(first.sessionId)!() })
    assert.equal(runtime.sessionStatusReady, false, '第一会话的迟到回执不能放行第二会话')
    await act(async () => { waiting.get(second.sessionId)!() })
    assert.equal(runtime.sessionStatusReady, true)
    params.activeSession = first
    params.draftKey = first.key
    await act(async () => { root!.update(createElement(Probe)) })
    assert.equal(runtime.sessionStatusReady, false)
    params.activeSession = second
    params.draftKey = second.key
    await act(async () => { root!.update(createElement(Probe)) })
    assert.equal(runtime.sessionStatusReady, false, '快速切回已读过的会话也必须等本次读取')
    await act(async () => { waiting.get(first.sessionId)!() })
    assert.equal(runtime.sessionStatusReady, false)
    await act(async () => { waiting.get(second.sessionId)!() })
    assert.equal(runtime.sessionStatusReady, true)
    await act(async () => { root!.unmount() })
    waiting.clear()
    await act(async () => { root = create(createElement(Probe)) })
    assert.equal(runtime.sessionStatusReady, false, '再次进入必须重新读取，不能复用上次就绪标记')
    await act(async () => { waiting.get(second.sessionId)!() })
    assert.equal(runtime.sessionStatusReady, true)
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    workspaceRecoveryAttachments.invalidate()
  }
})

test('阶段切换新建会话并立即执行工作流时，即使初始状态读取被代次覆盖，执行完成后会话仍应就绪', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  workspaceRecoveryAttachments.invalidate()
  const testSession = buildSessionIdentity('test-session', 'test-thread')
  const reviewSession = buildSessionIdentity('review-session', 'review-thread')
  let resolveInitialReviewRead: (() => void) | undefined
  let resolveReviewRun!: () => void
  let reviewRunStarted!: () => void
  const reviewRunReady = new Promise<void>((resolve) => { reviewRunStarted = resolve })
  const testWorkflow: WorkflowRunPayload = {
    runId: 'run-test-1',
    threadId: 'test-thread',
    events: [],
    summary: {
      phase: 'review_phase_confirmation',
      status: 'requires_user_input',
      message: '测试已完成，是否进入审查阶段？'
    },
    state: {
      clarification: {
        mode: 'review_phase_confirmation',
        status: 'requires_user_input',
        message: '测试已完成，是否进入审查阶段？',
        questions: []
      }
    }
  }
  const reviewWorkflow: WorkflowRunPayload = {
    runId: 'run-review-1',
    threadId: 'test-thread',
    events: [],
    summary: {
      phase: 'acceptance_phase_confirmation',
      status: 'requires_user_input',
      message: '代码审查已完成，是否进入验收阶段？'
    },
    state: {
      clarification: {
        mode: 'acceptance_phase_confirmation',
        status: 'requires_user_input',
        message: '代码审查已完成，是否进入验收阶段？',
        questions: []
      }
    }
  }
  const reviewAgUiSession = {
    threadId: testWorkflow.threadId,
    endpointUrl: 'http://agent.test/workflow/run',
    /** 模拟审查阶段工作流在切会话后立即运行并返回待确认进入验收阶段。 */
    sendMessage: async (_message: string, options: {
      onWorkflow?: (workflow: WorkflowRunPayload) => void
      onApplicationLifecycle?: (lifecycle: ApplicationLifecycle) => void
    }) => {
      options.onWorkflow?.({ ...reviewWorkflow, summary: { phase: 'code_review', status: 'running' }, state: {} })
      reviewRunStarted()
      await new Promise<void>((resolve) => { resolveReviewRun = resolve })
      options.onApplicationLifecycle?.(buildIdleLifecycle())
      options.onWorkflow?.(reviewWorkflow)
      return { answer: reviewWorkflow.summary.message || '', toolCalls: [], workflow: reviewWorkflow }
    }
  } as unknown as AgUiChatSession
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let root: ReactTestRenderer | undefined
  const reviewPhaseLifecycle: ApplicationLifecycle = {
    ...buildIdleLifecycle(),
    activeRunId: testWorkflow.runId,
    activeExecutions: {
      [testWorkflow.runId]: {
        scope: 'application',
        targetId: 'application',
        pageId: null,
        threadId: testWorkflow.threadId,
        ownerSessionId: testSession.sessionId,
        runId: testWorkflow.runId,
        phase: 'review_phase_confirmation',
        status: 'awaiting_user',
        resourceKeys: ['application:application'],
        pendingInteraction: {
          id: 'interaction-review-1',
          type: 'review_phase_confirmation',
          basedOnRevision: 1,
          payload: { mode: 'review_phase_confirmation', status: 'requires_user_input', questions: [] },
          artifactRefs: [],
          createdAt: '2026-09-11T00:00:00.000Z',
          submittedAt: null
        },
        startedAt: '2026-09-11T00:00:00.000Z',
        updatedAt: '2026-09-11T00:00:00.000Z'
      }
    }
  }
  testWorkflow.summary.lifecycle = reviewPhaseLifecycle
  const params = buildRuntimeParams({
    activeSession: testSession,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: reviewPhaseLifecycle,
    agUiSessionsRef: { current: { [reviewSession.key]: reviewAgUiSession } },
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined
  })
  params.createReviewSession = async () => {
    // 模拟真实进入审查阶段：创建审查会话后 React 切换到新会话并触发初始 lifecycle 读取。
    params.activeSession = reviewSession
    params.draftKey = reviewSession.key
    root!.update(createElement(Probe))
    return reviewSession
  }
  /** 渲染真实 Hook 验证从测试会话切到新审查会话后的就绪状态。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (_input, init) => {
    const request = JSON.parse(String(init?.body))
    const sessionId = request.forwardedProps.applicationLifecycle.sessionId
    if (sessionId === reviewSession.sessionId) {
      await new Promise<void>((resolve) => { resolveInitialReviewRead = resolve })
    }
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: reviewPhaseLifecycle })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    assert.equal(runtime.sessionStatusReady, true)
    let transitionPromise!: Promise<boolean>
    await act(async () => {
      transitionPromise = runtime.handleSubmitClarification(testWorkflow, {
        review_phase_confirmation: { action: 'confirm', reviewMode: 'diff' }
      })
      await reviewRunReady
    })
    assert.equal(runtime.sessionStatusReady, false, '审查运行期间初始状态读取尚未收口')
    assert.ok(resolveInitialReviewRead, '切换审查会话应已发起初始 lifecycle 读取')
    // 被代次覆盖的初始 lifecycle 读取此时才返回，按原逻辑会直接早退。
    await act(async () => { resolveInitialReviewRead?.() })
    // 审查工作流完成并返回 acceptance_phase_confirmation，会话就绪标记必须恢复为 true，不锁死进入验收按钮。
    await act(async () => {
      resolveReviewRun()
      assert.equal(await transitionPromise, true)
    })
    assert.equal(runtime.sessionStatusReady, true)
    assert.equal(runtime.sessionStatusError, undefined)
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    workspaceRecoveryAttachments.invalidate()
  }
})

test('恢复投影读取成功即清除旧读取错误，不要求聊天输出变化', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  let root: ReactTestRenderer | undefined
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let failed = true
  const params = buildRuntimeParams({ activeSession: buildSessionIdentity(),
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  /** 使用真实 Hook 验证没有新增聊天输出时的只读恢复收口。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (_input, init) => {
    const body = JSON.parse(String(init?.body))
    const lifecycle = buildIdleLifecycle()
    if (failed) lifecycle.extensions.executionRecovery = {
      schemaVersion: 'execution-recovery.v1', generatedAt: lifecycle.updatedAt, candidates: [],
      error: { code: 'RECOVERY_PROJECTION_READ_FAILED', message: '恢复状态读取失败：状态校验失败。' }
    }
    return sseResponse(body.threadId, body.runId, { applicationLifecycle: lifecycle })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    assert.equal(runtime.recoveryError, '恢复状态读取失败：状态校验失败。')
    failed = false
    await act(async () => { assert.equal(await runtime.refreshExecutionRecoveryLifecycle(true), true) })
    assert.equal(runtime.recoveryError, undefined)
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('规划来源只读时，正式续接按显式开发 owner 判断；其他目标仍被阻止', async () => {
  const previousWindow = globalThis.window
  const restoreFetch = mockReadyContinuationReads()
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  try {
    const target = buildSessionIdentity()
    const source = { ...target, key: 'planning-key', sessionId: 'planning-session', threadId: 'planning-thread' }
    const lifecycle = buildPendingLifecycle()
    const ownership = resolveApplicationMutationOwnership(lifecycle, [], [], {
      applicationId: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT
    })
    let sent = 0
    const session = { threadId: target.threadId, endpointUrl: 'http://agent.test/workflow/run',
      /** 真实 Hook 必须向开发线程发出请求，不能在来源会话的只读快照处退出。 */
      sendMessage: async (_message: string, options: Record<string, unknown>) => {
        sent += 1
        assert.equal(options.workflowAction, 'continue_revision_build')
        return { answer: '已接管', toolCalls: [], workflow: {
          runId: 'new-development', threadId: target.threadId, events: [],
          summary: { status: 'completed', phase: 'api_design_readiness_gate' }
        } }
      }
    } as unknown as AgUiChatSession
    const params = buildRuntimeParams({ activeSession: source,
      application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
      applicationLifecycle: lifecycle, agUiSessionsRef: { current: { [target.key]: session } },
      acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
      onApplicationLifecycleChange: () => undefined })
    params.applicationMutationReadonly = applicationMutationReadonlyForSession(ownership, source)
    params.mutationReadonlyForSession = (identity) => applicationMutationReadonlyForSession(ownership, identity)
    assert.equal(params.applicationMutationReadonly, true)
    let runtime: ReturnType<typeof useWorkflowConversation> | undefined
    /** 运行生产 Hook 的续接入口，覆盖来源与目标不是同一会话的实际情况。 */
    function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
    renderToStaticMarkup(createElement(Probe))
    const continuation = { action: 'continue_revision_build', formalBranch: 'workbench_plan_revision',
      changeId: 'change', planningThreadId: 'planning-thread' } as const
    assert.equal(await runtime!.handleContinueRevisionBuild(continuation, target), true)
    assert.equal(sent, 1)
    assert.equal(await runtime!.handleContinueRevisionBuild(continuation, source), false)
    assert.equal(sent, 1)
  } finally {
    restoreFetch()
    Object.defineProperty(globalThis, 'window', { configurable: true, value: previousWindow })
  }
})

test('运行中前插历史后，最终回复保存包含新读入的历史而不回退到开跑快照', async () => {
  const oldWindow = globalThis.window
  const restoreFetch = mockReadyContinuationReads()
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  const identity = buildSessionIdentity()
  let messages: AgentChatMessage[] = [{ id: 20, role: 'assistant', content: '尾页', createdAt: 20 }]
  const saved: AgentChatMessage[][] = []
  const historical = { id: 1, role: 'user' as const, content: '运行期间读入的旧历史', createdAt: 1 }
  const session = { threadId: identity.threadId, endpointUrl: 'http://agent.test/workflow/run',
    /** 在流式回调前模拟上滚完成，保存不得漏掉这条后来读入的历史。 */
    sendMessage: async (_message: string, options: { onContent?: (content: string) => void }) => {
      messages = [historical, ...messages]
      options.onContent?.('流式回复')
      return { answer: '已完成', toolCalls: [], workflow: {
        runId: 'history-run', threadId: identity.threadId, events: [], summary: { status: 'completed' }
      } }
    }
  } as unknown as AgUiChatSession
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: { [identity.key]: session } },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined,
    persistSession: async (input) => { saved.push(input.messages) } })
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, value) => { messages = typeof value === 'function' ? value(messages) : value }
  let runtime!: ReturnType<typeof useWorkflowConversation>
  /** 使用生产发送和完成路径，保留同步 cache 更新契约。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  try {
    renderToStaticMarkup(createElement(Probe))
    assert.equal(await runtime.handleContinueRevisionBuild({ action: 'continue_revision_build',
      formalBranch: 'workbench_plan_revision', changeId: 'change', planningThreadId: 'planning-thread' }, identity), true)
    assert.equal(saved.at(-1)?.find((message) => message.id === 1)?.content, historical.content)
    assert.equal(messages.find((message) => message.id === 1)?.content, historical.content)
    assert.equal(saved.at(-1)?.at(-1)?.content, '已完成')
  } finally {
    restoreFetch()
    Object.defineProperty(globalThis, 'window', { configurable: true, value: oldWindow })
  }
})

/** 正式续接仅读取开发 checkpoint 接纳回执，生命周期读取仍供其他开发功能使用。 */
function mockReadyContinuationReads(): () => void {
  const previous = globalThis.fetch
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body))
    if (String(input).endsWith('/application-page-planning/run')) {
      assert.equal(request.forwardedProps.applicationPlanningRecovery.action, 'development_entry')
      const result = { status: 'completed', entries: {} }
      const events = [{ type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
        { type: 'CUSTOM', name: 'revision-development-entry', value: result },
        { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId }]
      return new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''),
        { headers: { 'content-type': 'text/event-stream' } })
    }
    assert.ok(String(input).endsWith('/application-lifecycle/run'))
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: buildIdleLifecycle() })
  }
  return () => { globalThis.fetch = previous }
}

test('续接完成不切阶段立即显示开发选择，checkpoint 读取未返回时保留本次 Runtime 结果', async () => {
  const oldWindow = globalThis.window
  const restoreFetch = mockReadyContinuationReads()
  const entryFetch = globalThis.fetch
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  const identity = buildSessionIdentity()
  const previous = { runId: 'old-source', threadId: identity.threadId, events: [],
    summary: { status: 'completed', phase: 'conversation' }, state: { clarification: {} }
  } as WorkflowRunPayload
  const completed = { runId: 'direct-selection', threadId: identity.threadId, events: [],
    summary: { status: 'completed', phase: 'api_design_readiness_gate', message: '你想开发哪个页面或 API？' },
    state: { clarification: { mode: 'development_target_selection', message: '你想开发哪个页面或 API？' } }
  } as WorkflowRunPayload
  const lifecycle = buildIdleLifecycle()
  lifecycle.extensions.sessionWorkflow = previous
  let messages: AgentChatMessage[] = []
  let finishRun!: () => void
  let runStarted!: () => void
  const started = new Promise<void>((resolve) => { runStarted = resolve })
  let finishRead!: () => void
  let readStarted!: () => void
  const reading = new Promise<void>((resolve) => { readStarted = resolve })
  let waitingForFinalRead = false
  const session = { threadId: identity.threadId, endpointUrl: 'http://agent.test/workflow/run',
    /** 实时执行结束后延迟 checkpoint 响应，复现收尾清空 Runtime 的实际空档。 */
    sendMessage: async (_message: string, options: { onWorkflow?: (workflow: WorkflowRunPayload) => void }) => {
      options.onWorkflow?.({ ...completed, summary: { status: 'running', phase: 'api_design_readiness_gate' }, state: {} })
      runStarted()
      await new Promise<void>((resolve) => { finishRun = resolve })
      options.onWorkflow?.(completed)
      waitingForFinalRead = true
      return { answer: completed.summary.message, toolCalls: [], workflow: completed }
    }
  } as unknown as AgUiChatSession
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let displayed: WorkflowRunPayload | undefined
  let root: ReactTestRenderer | undefined
  let sent: Promise<boolean> | undefined
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle, agUiSessionsRef: { current: { [identity.key]: session } },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: (incoming) => {
      params.applicationLifecycle = latestApplicationLifecycle(params.applicationLifecycle, incoming)
    } })
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, value) => { messages = typeof value === 'function' ? value(messages) : value }
  /** 使用面板的真实快照选择链，测试期间始终保持同一会话与阶段。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    const current = resolveCurrentWorkbenchWorkflow(runtime.runtimeWorkflow, params.applicationLifecycle)
    displayed = resolveWorkflowForDisplay(current || runtime.activeWorkflow, messages)
    return createElement('div')
  }
  globalThis.fetch = async (input, init) => {
    if (String(input).endsWith('/application-page-planning/run')) return entryFetch(input, init)
    const request = JSON.parse(String(init?.body))
    if (waitingForFinalRead) {
      readStarted()
      await new Promise<void>((resolve) => { finishRead = resolve })
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: {
        ...lifecycle, extensions: { ...lifecycle.extensions, sessionWorkflow: completed }
      } })
    }
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    await act(async () => {
      sent = runtime.handleContinueRevisionBuild({ action: 'continue_revision_build',
        formalBranch: 'workbench_plan_revision', changeId: 'direct-selection', planningThreadId: 'planning-thread' }, identity)
      await started
    })
    await act(async () => { finishRun(); await reading })
    assert.equal(displayed?.runId, completed.runId)
    assert.equal(workflowClarification(displayed!)?.mode, 'development_target_selection')
    assert.equal(deriveDisplayedPlanExecutionMode(displayed, runtime.loading), 'idle')
    const html = renderToStaticMarkup(createElement(NextDevelopmentGuide, {
      step: { key: displayed!.runId, reason: 'selection', message: workflowClarification(displayed!)?.message },
      tasks: [], disabled: false, loading: false, onStart: async () => undefined
    }))
    assert.match(html, /等待选择开发目标/)
    await act(async () => { finishRead(); assert.equal(await sent, true) })
    assert.equal(displayed?.runId, completed.runId)
    assert.equal((params.applicationLifecycle?.extensions.sessionWorkflow as WorkflowRunPayload)?.runId, completed.runId)
    assert.equal(messages.filter((message) => message.workflow?.runId === completed.runId).length, 1)
  } finally {
    finishRun?.()
    finishRead?.()
    if (sent) await act(async () => { await sent })
    await act(async () => { root?.unmount() })
    restoreFetch()
    Object.defineProperty(globalThis, 'window', { configurable: true, value: oldWindow })
  }
})

test('断连续接完成后 scoped Get 恢复并保存页面选择，重新挂载不重复回复或续接', async () => {
  const oldFetch = globalThis.fetch
  const oldWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  const identity = buildSessionIdentity()
  const workflow = { runId: 'completed-selection', threadId: identity.threadId, events: [],
    summary: { status: 'completed', phase: 'api_design_readiness_gate', message: '你想开发哪个页面或 API？',
      clarification: { mode: 'development_target_selection', message: '你想开发哪个页面或 API？' } }
  } as WorkflowRunPayload
  const lifecycle = buildIdleLifecycle()
  lifecycle.extensions.workbenchResult = { runId: workflow.runId, threadId: identity.threadId,
    ownerSessionId: identity.sessionId, startedAt: '2026-11-03T00:00:01Z', workflow }
  const runningLifecycle = { ...buildIdleLifecycle(), activeExecutions: {
    [workflow.runId]: { runId: workflow.runId, threadId: identity.threadId, ownerSessionId: identity.sessionId,
      phase: 'api_design_readiness_gate', status: 'running', startedAt: '2026-11-03T00:00:01Z' }
  } } as unknown as ApplicationLifecycle
  let responseLifecycle = runningLifecycle
  let messages: AgentChatMessage[] = [
    { id: 1, role: 'user', content: '技术规划已确认，正在衔接开发流程。', createdAt: 1 },
    { id: 2, role: 'assistant', content: '', createdAt: 2 }
  ]
  let saves = 0
  let root: ReactTestRenderer | undefined
  let runtime!: ReturnType<typeof useWorkflowConversation>
  const actions: string[] = []
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: runningLifecycle, agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined,
    persistSession: async (input) => { saves++; assert.equal(input.messages.at(-1)?.workflow?.runId, workflow.runId) }
  })
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, value) => { messages = typeof value === 'function' ? value(messages) : value }
  /** 使用真实 Hook 的挂载 effect 和重入读取，不能直接调用 merge 冒充恢复成功。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (input, init) => {
    assert.ok(String(input).endsWith('/application-lifecycle/run'), '恢复不能发送任何 Workflow 或 continuation')
    const request = JSON.parse(String(init?.body))
    const action = request.forwardedProps.applicationLifecycle
    actions.push(action.action)
    if (action.action === 'get') {
      assert.equal(action.sessionId, identity.sessionId)
      assert.equal(action.sessionThreadId, identity.threadId)
    }
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: responseLifecycle })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    assert.equal(saves, 0, '后台仍运行时不能提前伪造选择结果')
    // 模拟已有状态轮询证明 Run 已收口：真实 effect 应补读最终结果，不能永久停在无卡片状态。
    responseLifecycle = lifecycle
    params.applicationLifecycle = buildIdleLifecycle()
    await act(async () => { root?.update(createElement(Probe)) })
    assert.equal(messages.length, 2)
    assert.equal(messages[1].id, 2)
    assert.equal(runtime.activeWorkflow?.runId, workflow.runId)
    const html = renderToStaticMarkup(createElement(NextDevelopmentGuide, {
      step: { key: workflow.runId, reason: 'selection', message: workflow.summary.message },
      tasks: [{ id: 'page:notice', kind: 'page', pageId: 'notice', pageLabel: '公告页',
        title: '公告页', description: '静态公告', meta: '/page/notice', hasDetailPlan: false,
        progress: { initialDevelopmentStatus: 'pending', changeStatus: 'unchanged' } }],
      disabled: false, loading: false, onStart: async () => undefined
    }))
    assert.match(html, /你想开发哪个页面或 API/)
    assert.match(html, /等待选择开发目标/)
    assert.doesNotMatch(html, /API 设计前置检查已完成/)
    assert.match(html, /开发「公告页」/)
    assert.equal(saves, 1)
    await act(async () => { await runtime.refreshExecutionRecoveryLifecycle() })
    await act(async () => { root?.unmount() })
    await act(async () => { root = create(createElement(Probe)) })
    assert.equal(messages.length, 2)
    assert.equal(saves, 1)
    assert.ok(actions.every((action) => ['get', 'workspace_attach'].includes(action)))
    assert.equal(mergeWorkbenchResult(messages, { ...lifecycle, extensions: {
      ...lifecycle.extensions, workbenchResult: { ...lifecycle.extensions.workbenchResult!, ownerSessionId: 'other' }
    } }, identity), messages)
    const newerInput = [...messages, { id: 3, role: 'user' as const, content: '新的修改', createdAt: Date.now() }]
    assert.equal(mergeWorkbenchResult(newerInput, lifecycle, identity), newerInput)
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = oldFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: oldWindow })
  }
})

/** 恢复结果写入历史失败仍可进入；再次打开从后端重读，不依赖上次保存成功。 */
test('恢复会话保存失败静默处理，重新挂载仍读取当前状态', async () => {
  const oldFetch = globalThis.fetch
  const oldWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  workspaceRecoveryAttachments.invalidate()
  const identity = buildSessionIdentity()
  const workflow = { runId: 'unsaved-selection', threadId: identity.threadId, events: [],
    summary: { status: 'completed', phase: 'api_design_readiness_gate',
      clarification: { mode: 'development_target_selection', message: '请选择开发目标。' } }
  } as WorkflowRunPayload
  const lifecycle = buildIdleLifecycle()
  lifecycle.extensions.workbenchResult = { runId: workflow.runId, threadId: identity.threadId,
    ownerSessionId: identity.sessionId, startedAt: '2026-11-03T00:00:01Z', workflow }
  let messages: AgentChatMessage[] = []
  let saves = 0
  let reads = 0
  let root: ReactTestRenderer | undefined
  let runtime!: ReturnType<typeof useWorkflowConversation>
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle, agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined,
    persistSession: async () => { saves++; throw new Error('历史文件暂时不可写') } })
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, value) => { messages = typeof value === 'function' ? value(messages) : value }
  /** 执行生产挂载读取与保存路径，校验失败不会污染入口就绪或连接状态。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (_input, init) => {
    reads++
    const request = JSON.parse(String(init?.body))
    return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
  }
  try {
    for (let attempt = 1; attempt <= 2; attempt++) {
      messages = []
      const previousReads = reads
      await act(async () => { root = create(createElement(Probe)) })
      assert.ok(reads > previousReads, '再次进入必须实际读取，不能复用上次就绪状态')
      assert.equal(saves, attempt)
      assert.equal(messages.at(-1)?.workflow?.runId, workflow.runId)
      assert.equal(runtime.sessionStatusReady, true)
      assert.equal(runtime.sessionStatusError, undefined)
      assert.equal(runtime.lifecycleSyncError, undefined)
      assert.equal(runtime.recoveryError, undefined)
      assert.equal(runtime.connectionState.status, 'healthy')
      await act(async () => { root?.unmount() })
      root = undefined
    }
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.fetch = oldFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: oldWindow })
    workspaceRecoveryAttachments.invalidate()
  }
})

test('设计稿发送和确认都走普通对话，绑定原页面设计稿，不附加正在浏览的元素', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  const identity = { ...buildSessionIdentity(), entryKey: 'modification:ui-design:orders',
    developmentTarget: { type: 'page', pageId: 'orders', label: '订单' } as const }
  const requestText = '我想把背景改成红色'
  const target = { type: 'page', pageId: 'orders', artifact: 'ui-design' } as const
  const workflow = { runId: 'design-feedback', threadId: identity.threadId, events: [],
    summary: { phase: 'conversation', status: 'requires_user_input', intent: 'implementation_fix',
      request: requestText, target, clarification: { mode: 'implementation_fix_confirmation',
        status: 'requires_user_input', confirmScopeBeforeExecution: true } },
    state: { workflow_scope: 'conversation' } } as WorkflowRunPayload
  const requests: Array<{ threadId: string, forwardedProps: any, messages: Array<{ content: string }> }> = []
  let root: ReactTestRenderer | undefined
  let runtime!: ReturnType<typeof useWorkflowConversation>
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  params.selectedPageId = 'a-different-browsed-page'
  params.inspectedElementContext = { tagName: 'div', sourcePath: 'frontend/src/Other.tsx', line: 1, column: 3 }
  params.draft = requestText
  params.conversationEnabled = true
  params.inputMode = 'conversation'
  /** 实际执行原发送与确认入口，避免只检查上下文字段拼装。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (input, init) => {
    const body = JSON.parse(String(init?.body))
    if (String(input).endsWith('/application-lifecycle/run')) {
      return sseResponse(body.threadId, body.runId, { applicationLifecycle: buildIdleLifecycle() })
    }
    assert.match(String(input), /\/conversation\/run$/)
    requests.push(body)
    return sseResponse(body.threadId, body.runId, { workflow: requests.length === 1 ? workflow :
      { ...workflow, summary: { phase: 'conversation', status: 'completed', message: '已提交本页设计稿修改。' } } })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    await act(async () => { await runtime.handleSend(undefined, true) })
    assert.equal(requests.length, 1)
    assert.equal(requests[0].messages.at(-1)?.content, requestText)
    assert.equal(requests[0].forwardedProps.conversation.confirmScopeBeforeExecution, true)
    await act(async () => { assert.equal(await runtime.handleSubmitClarification(workflow,
      { implementation_fix_confirmation: '是' }), true) })
    assert.equal(requests.length, 2)
    assert.equal(requests[1].forwardedProps.conversation.handoffDecision, 'approved')
    for (const request of requests) {
      assert.equal(request.threadId, identity.threadId)
      assert.deepEqual(request.forwardedProps.conversation.target, target)
      assert.equal(request.forwardedProps.selectedPageId, 'orders')
      assert.equal(request.forwardedProps.conversation.elementContext, undefined)
      assert.equal(request.forwardedProps.pageDevelopment, undefined)
    }
  } finally {
    await act(async () => root?.unmount())
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    workspaceRecoveryAttachments.invalidate()
  }
})

test('页面修改由原 Conversation 携带绑定上下文识别，正式修订仍等待用户确认', () => verifyRevisionHandoff('page'))
test('契约修改绑定原接口，确认后才转交技术规划', () => verifyRevisionHandoff('api-contract'))

/** 复用真实发送与确认入口，检查两种开发会话的目标和正式修订分支。 */
async function verifyRevisionHandoff(kind: 'page' | 'api-contract'): Promise<void> {
  const contract = kind === 'api-contract'
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  const target = contract
    ? { type: 'endpoint', apiContractId: 'orders', endpointId: 'list', artifact: 'api-contract' } as const
    : { type: 'page', pageId: 'orders' } as const
  const identity = { ...buildSessionIdentity(),
    ...(contract ? { entryKey: 'modification:api-contract:orders' } : {}),
    developmentTarget: { ...target, label: '订单' } }
  const requestText = contract ? '增加状态查询参数' : '让这个页面支持导出订单'
  const workflow = { runId: 'page-modification', threadId: identity.threadId, events: [],
    summary: { phase: 'conversation', status: 'requires_user_input', intent: 'formal_revision',
      request: requestText, target,
      revisionImpact: { interactionId: 'page-impact', formalBranch: contract ? 'workbench_plan_revision' : 'design_stage_revision' },
      clarification: { mode: 'revision_impact_confirmation', status: 'requires_user_input' } },
    state: { workflow_scope: 'conversation' } } as WorkflowRunPayload
  let requests = 0
  let transferred: unknown
  let root: ReactTestRenderer | undefined
  let runtime!: ReturnType<typeof useWorkflowConversation>
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  params.draft = requestText
  params.selectedPageId = 'orders'
  if (contract) {
    params.selectedApiContractId = 'unrelated'
    params.selectedEndpointId = 'other'
    params.inspectedElementContext = { tagName: 'div', sourcePath: 'frontend/src/Other.tsx', line: 1, column: 3 }
    params.onStartWorkbenchPlanRevision = async (input) => { transferred = input }
  }
  params.conversationEnabled = true
  params.inputMode = 'conversation'
  if (!contract) params.onStartDesignStageRevision = async (input) => { transferred = input }
  /** 实际执行原发送与确认入口，避免只检查上下文字段拼装。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (input, init) => {
    const body = JSON.parse(String(init?.body))
    if (String(input).endsWith('/application-lifecycle/run')) {
      return sseResponse(body.threadId, body.runId, { applicationLifecycle: buildIdleLifecycle() })
    }
    assert.match(String(input), /\/conversation\/run$/)
    requests++
    assert.deepEqual(body.forwardedProps.conversation.target, target)
    if (contract) {
      assert.equal(body.forwardedProps.selectedApiContractId, 'orders')
      assert.equal(body.forwardedProps.selectedEndpointId, 'list')
      assert.equal(body.forwardedProps.selectedPageId, undefined)
      assert.equal(body.forwardedProps.buildExecutionScope, undefined)
      assert.equal(body.forwardedProps.conversation.elementContext, undefined)
    }
    assert.equal(body.forwardedProps.pageDevelopment, undefined)
    assert.equal(body.messages.at(-1).content, requestText)
    return sseResponse(body.threadId, body.runId, { workflow })
  }
  try {
    await act(async () => { root = create(createElement(Probe)) })
    await act(async () => { await runtime.handleSend(undefined, true) })
    assert.equal(requests, 1)
    assert.equal(transferred, undefined, '意图识别后不能自行跳回前序阶段')
    await act(async () => { assert.equal(await runtime.handleSubmitClarification(workflow,
      { revision_impact_confirmation: 'approved' }), true) })
    assert.deepEqual(transferred, { request: requestText, target,
      impact: workflow.summary.revisionImpact, sourceSessionId: identity.sessionId,
      sourceConversationThreadId: identity.threadId, sourceRunId: workflow.runId })
    assert.equal(requests, 1, '批准后复用原 Planning Runtime 交接，不另发聊天')
  } finally {
    await act(async () => root?.unmount())
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    workspaceRecoveryAttachments.invalidate()
  }
}

test('正式修订确认沿用卡片目标并交给应用 Planning Runtime，不另发聊天请求', async () => {
 for (const branch of ['design_stage_revision', 'workbench_plan_revision']) {
  for (const target of [{ type: 'page', pageId: 'bound-page' }, { type: 'application' }]) {
    let submitted: Record<string, unknown> | undefined
    const params = buildRuntimeParams({ activeSession: buildSessionIdentity(),
      application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
      applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
      acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
      onApplicationLifecycleChange: () => undefined })
    params.selectedPageId = target.type === 'application' ? 'unrelated-selected-page' : undefined
    params.onStartDesignStageRevision = async (input) => { submitted = input.target }
    params.onStartWorkbenchPlanRevision = async (input) => { submitted = input.target }
    let runtime: ReturnType<typeof useWorkflowConversation> | undefined
    /** 通过生产确认入口验证缺失页面选择与切换页面两个真实交接场景。 */
    function Probe(): ReactElement {
      runtime = useWorkflowConversation(params)
      return createElement('div')
    }
    renderToStaticMarkup(createElement(Probe))
    const workflow: WorkflowRunPayload = { runId: 'source', threadId: OWNER_THREAD_ID, events: [],
      summary: { phase: 'conversation', status: 'requires_user_input', intent: 'formal_revision',
        request: '增加说明', target, revisionImpact: { interactionId: 'impact', formalBranch: branch } as any,
        clarification: { mode: 'revision_impact_confirmation', status: 'requires_user_input' } },
      state: { workflow_scope: 'conversation' } }
    assert.equal(await runtime!.handleSubmitClarification(workflow, { revision_impact_confirmation: 'approved' }), true)
    assert.deepEqual(submitted, target)
  }
 }
})
test('正式需求与计划交接成功后撤下来源会话上次交接失败的错误', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: Object.assign(new EventTarget(), { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }) })
  globalThis.fetch = async (_input, init) => {
    const body = JSON.parse(String(init?.body))
    return sseResponse(body.threadId, body.runId, { applicationLifecycle: buildIdleLifecycle() })
  }
  try {
    for (const branch of ['design_stage_revision', 'workbench_plan_revision']) {
      let runtime!: ReturnType<typeof useWorkflowConversation>
      let root: ReactTestRenderer | undefined
      let failed = true
      const params = buildRuntimeParams({ activeSession: buildSessionIdentity(),
        application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
        applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
        acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
        onApplicationLifecycleChange: () => undefined })
      /** 第一次交接失败，第二次沿同一确认入口成功。 */
      const startRevision = async (): Promise<void> => { if (failed) throw new Error('恢复状态读取失败：执行状态校验失败。') }
      params.onStartDesignStageRevision = startRevision
      params.onStartWorkbenchPlanRevision = startRevision
      /** 挂载生产 Hook，验证来源会话的错误实际撤下。 */
      function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
      const workflow: WorkflowRunPayload = { runId: 'handoff-source', threadId: OWNER_THREAD_ID, events: [],
        summary: { phase: 'conversation', status: 'requires_user_input', intent: 'formal_revision',
          request: '新增公告说明', target: { type: 'application' },
          revisionImpact: { interactionId: 'handoff-impact', formalBranch: branch } as any,
          clarification: { mode: 'revision_impact_confirmation', status: 'requires_user_input' } },
        state: { workflow_scope: 'conversation' } }
      try {
        await act(async () => { root = create(createElement(Probe)) })
        await act(async () => { assert.equal(await runtime.handleSubmitClarification(workflow,
          { revision_impact_confirmation: 'approved' }), false) })
        assert.equal(runtime.error, '恢复状态读取失败：执行状态校验失败。')
        failed = false
        await act(async () => { assert.equal(await runtime.handleSubmitClarification(workflow,
          { revision_impact_confirmation: 'approved' }), true) })
        assert.equal(runtime.error, undefined)
      } finally { await act(async () => { root?.unmount() }) }
    }
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

type WorkflowConversationParams = Parameters<typeof useWorkflowConversation>[0]

test('结束的性能确认可重新测试原页面，并用新 Run 提交执行或跳过', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  const oldSession = { ...buildSessionIdentity('old-test-session', 'old-test-thread'), workbenchPhase: 'test' } as const
  const newSession = { ...buildSessionIdentity('new-test-session', 'new-test-thread'), workbenchPhase: 'test' } as const
  const idle = { ...buildIdleLifecycle(), revision: 8, extensions: { testExecutionStatus: 'pending' } }
  const clarification = { mode: 'frontend_performance_confirmation', status: 'requires_user_input',
    questions: [{ id: 'frontend_performance_confirmation', question: '是否执行性能测试？' }] }
  /** 构造卡片与生命周期共同绑定的待确认事实，验证新旧执行的权限边界。 */
  function waitingTest(runId: string, owner: SessionIdentity, revision: number): WorkflowRunPayload {
    const threadId = owner.threadId
    const lifecycle: ApplicationLifecycle = { ...idle, revision, activeExecutions: {
      [runId]: { runId, threadId, ownerSessionId: owner.sessionId, scope: 'page', targetId: 'home',
        phase: 'integration_test', status: 'awaiting_user', startedAt: idle.updatedAt, updatedAt: idle.updatedAt,
        pendingInteraction: { id: `performance-${runId}`, type: 'frontend_performance_confirmation',
          basedOnRevision: revision, createdAt: idle.updatedAt, artifactRefs: [], payload: clarification } }
    } }
    return { runId, threadId, events: [], summary: {
      status: 'requires_user_input', phase: 'integration_test', request: '测试页面'
    }, state: {
      lifecycle, clarification, selectedPageId: 'home',
      buildExecutionScope: { type: 'page', targetId: 'home' },
      testTarget: { type: 'page', id: 'home', label: '时间展示页' }
    } }
  }
  const previous = waitingTest('ended-test', oldSession, 6)
  try {
    for (const decision of ['run', 'skip'] as const) {
      let runtime!: ReturnType<typeof useWorkflowConversation>
      let fresh: WorkflowRunPayload | undefined
      let enteredTest = 0
      const params = buildRuntimeParams({ activeSession: oldSession,
        application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
        applicationLifecycle: idle, agUiSessionsRef: { current: {} },
        acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
        onApplicationLifecycleChange: (lifecycle) => { params.applicationLifecycle = lifecycle } })
      params.selectedPageId = 'other-page'
      params.ensureActiveSession = async () => params.activeSession!
      params.onEnterTestPhase = () => { enteredTest += 1 }
      params.createTestSession = async (target) => {
        assert.equal(target.pageId, 'home')
        assert.equal(target.targetLabel, '时间展示页')
        return newSession
      }
      params.onRollbackTestSession = async () => { assert.fail('后端已接管，不应回退会话') }
      /** 经原工作台 Hook 和标准 AG-UI 客户端提交两段操作。 */
      function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
      globalThis.fetch = async (input, init) => {
        const request = JSON.parse(String(init?.body))
        if (String(input).endsWith('/application-lifecycle/run')) {
          return sseResponse(request.threadId, request.runId, { applicationLifecycle: params.applicationLifecycle! })
        }
        assert.ok(String(input).endsWith('/workflow/run'), String(input))
        assert.equal(request.threadId, newSession.threadId)
        const forwarded = request.forwardedProps
        assert.equal(forwarded.sessionId, newSession.sessionId, fresh ? '续接会话' : '新测试会话')
        assert.equal(forwarded.selectedPageId, 'home')
        if (!fresh) {
          assert.equal(forwarded.workflowAction, 'start_modified_testing')
          assert.deepEqual(forwarded.buildExecutionScope, { type: 'page', targetId: 'home' })
          assert.equal(forwarded.resumeReference, undefined)
          assert.equal(forwarded.resumeExecutionRunId, undefined)
          assert.equal(forwarded.clarificationAnswers?.frontend_performance_confirmation, undefined)
          fresh = waitingTest(request.runId, newSession, 9)
          return sseResponse(request.threadId, request.runId, { workflow: fresh })
        }
        assert.deepEqual(forwarded.resumeReference, { runId: fresh.runId, threadId: fresh.threadId })
        assert.equal(forwarded.resumeExecutionRunId, fresh.runId)
        assert.equal(forwarded.clarificationAnswers.frontend_performance_confirmation, decision)
        return sseResponse(request.threadId, request.runId, { workflow: {
          ...fresh, runId: request.runId, summary: { status: 'completed', phase: 'integration_test' }, state: {}
        } })
      }
      renderToStaticMarkup(createElement(Probe))
      assert.equal(await runtime.handleSubmitClarification(previous, { frontend_performance_confirmation: decision }), false)
      assert.equal(await runtime.handleSubmitClarification(previous, { modified_test_entry: { action: 'restart' } }), true)
      assert.equal(enteredTest, 1)
      assert.ok(fresh)
      params.activeSession = newSession
      renderToStaticMarkup(createElement(Probe))
      assert.equal(await runtime.handleSubmitClarification(fresh, { frontend_performance_confirmation: decision }), true)
    }
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: originalWindow })
  }
})

test('API 概览动作经原 Hook 发送完整接口目标，并清除其他页面选择', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  const identity = buildSessionIdentity()
  const target = { type: 'endpoint' as const, apiContractId: 'articles', endpointId: 'list', label: '查询文章' }
  identity.developmentTarget = target
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  params.selectedPageId = 'unrelated-page'
  let sent = false
  params.ensureDevelopmentSession = async (selected) => {
    assert.deepEqual(selected, target)
    return identity
  }
  let runtime: ReturnType<typeof useWorkflowConversation> | undefined
  /** 挂载生产 Hook，断言最终官方客户端发出的请求而非只验证参数构造器。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      threadId: string; runId: string; forwardedProps: Record<string, unknown>
    }
    assert.ok(String(input).endsWith('/workflow/run'))
    assert.notEqual(request.threadId, identity.threadId)
    const props = request.forwardedProps
    assert.deepEqual(props.pageDevelopment, { apiContractId: 'articles', endpointId: 'list', action: 'restart' })
    assert.deepEqual(props.buildExecutionScope, { type: 'endpoint', targetId: 'list', apiContractId: 'articles' })
    assert.equal(props.selectedPageId, '')
    assert.equal(props.selectedApiContractId, 'articles')
    assert.equal(props.selectedEndpointId, 'list')
    assert.equal(props.resumeReference, undefined)
    sent = true
    return sseResponse(request.threadId, request.runId, { workflow: {
      runId: request.runId, threadId: request.threadId, events: [], summary: { status: 'completed', phase: 'api_design_readiness_gate' }
    } })
  }
  try {
    renderToStaticMarkup(createElement(Probe))
    assert.equal(await runtime!.handlePageDevelopment({ apiContractId: 'articles', endpointId: 'list', action: 'restart' }, '查询文章'), true)
    assert.equal(sent, true)
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: originalWindow })
  }
})

test('完成引导在同一可见会话开始新页面和 API，使用新 Graph 并清除旧目标参数', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  const identity = buildSessionIdentity()
  identity.developmentTarget = { type: 'endpoint', apiContractId: 'old-api', endpointId: 'old-endpoint', label: '旧接口' }
  const messages: AgentChatMessage[] = []
  const requests: Record<string, any>[] = []
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: buildIdleLifecycle(), agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  params.ensureDevelopmentSession = async () => { throw new Error('不应新建可见会话') }
  params.selectedApiContractId = 'old-api'
  params.selectedEndpointId = 'old-endpoint'
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, update) => {
    const next = typeof update === 'function' ? update(messages) : update
    messages.splice(0, messages.length, ...next)
  }
  let runtime: ReturnType<typeof useWorkflowConversation> | undefined
  /** 真实 Hook/AG-UI 回归验证多目标任务追加和再次发送的目标上下文。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body))
    assert.ok(String(input).endsWith('/workflow/run'))
    requests.push(request)
    return sseResponse(request.threadId, request.runId, { workflow: { runId: request.runId,
      threadId: request.threadId, events: [], summary: { status: 'requires_user_input', phase: 'api_design_readiness_gate',
        buildExecutionScope: request.forwardedProps.buildExecutionScope } } })
  }
  try {
    renderToStaticMarkup(createElement(Probe))
    await runtime!.handleStartDetailConfirmation('new-page', '第二页', true, undefined, true)
    assert.equal(requests[0].forwardedProps.sessionId, identity.sessionId)
    assert.notEqual(requests[0].threadId, identity.threadId)
    assert.equal(requests[0].forwardedProps.selectedApiContractId, '')
    assert.equal(requests[0].forwardedProps.selectedEndpointId, '')
    assert.deepEqual(requests[0].forwardedProps.buildExecutionScope, { type: 'page', targetId: 'new-page' })
    // 重开会话时尚未选中大纲叶子，仍应从最新正式运行恢复第二页，而不是创建时的旧接口。
    params.selectedApiContractId = undefined
    params.selectedEndpointId = undefined
    renderToStaticMarkup(createElement(Probe))
    await runtime!.handleSend()
    assert.equal(requests[1].forwardedProps.selectedPageId, 'new-page')
    assert.equal(requests[1].forwardedProps.selectedEndpointId, '')
    renderToStaticMarkup(createElement(Probe))
    await runtime!.handleStartEndpointDevelopment({ apiContractId: 'new-api', endpointId: 'get', endpointLabel: '查询', reuseCurrentSession: true })
    assert.equal(requests[2].forwardedProps.sessionId, identity.sessionId)
    assert.notEqual(requests[2].threadId, requests[0].threadId)
    assert.equal(requests[2].forwardedProps.selectedPageId, '')
    assert.deepEqual(requests[2].forwardedProps.buildExecutionScope, { type: 'endpoint', targetId: 'get', apiContractId: 'new-api' })
    assert.equal(messages.filter(message => message.role === 'user').length, 3)
    assert.equal(new Set(messages.map(message => message.id)).size, messages.length)
    assert.equal(identity.developmentTarget.endpointId, 'old-endpoint')
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: originalWindow })
  }
})

/** 验证验收中的节点调试使用节点指令，且自由输入草稿不会随请求提交。 */
test('验收调试保留草稿，首次执行和已有工作流续接均使用节点指令', async (): Promise<void> => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  const identity: SessionIdentity = {
    ...buildSessionIdentity('acceptance-debug', 'acceptance-debug-thread'),
    workbenchPhase: 'acceptance'
  }
  const lifecycle = buildIdleLifecycle()
  const params = buildRuntimeParams({
    activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle,
    agUiSessionsRef: { current: {} },
    acquireSessionExecution: (): undefined => undefined,
    releaseSessionExecution: (): void => undefined,
    onApplicationLifecycleChange: (): void => undefined
  })
  const requests: { content?: string; node?: string }[] = []
  let messages: AgentChatMessage[] = []
  let draftChanges = 0
  params.conversationInputDisabled = true
  params.draft = '之前的自由输入草稿'
  params.getSessionMessages = (): AgentChatMessage[] => messages
  params.setSessionMessages = (_key, update): void => {
    messages = typeof update === 'function' ? update(messages) : update
  }
  params.setDraftByKey = (): void => { draftChanges++ }

  let runtime!: ReturnType<typeof useWorkflowConversation>
  /** 读取当前阶段的 Hook，使第二次提交能使用已返回的工作流。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    return createElement('div')
  }
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }
  })
  globalThis.fetch = async (input, init): Promise<Response> => {
    const request = JSON.parse(String(init?.body)) as {
      threadId: string
      runId: string
      messages: { role: string; content?: string }[]
      forwardedProps: { resumeFrom?: string }
    }
    if (String(input).endsWith('/application-lifecycle/run')) {
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
    }
    assert.ok(String(input).endsWith('/workflow/run'))
    requests.push({
      content: request.messages.filter((message) => message.role === 'user').at(-1)?.content,
      node: request.forwardedProps.resumeFrom
    })
    return sseResponse(request.threadId, request.runId, {
      workflow: {
        runId: request.runId,
        threadId: request.threadId,
        events: [],
        summary: { phase: 'acceptance', status: 'completed', lifecycle }
      }
    })
  }
  try {
    renderToStaticMarkup(createElement(Probe))
    await runtime.handleSend()
    assert.deepEqual(requests, [])
    for (const resumeFrom of ['acceptance', 'launch_project']) {
      renderToStaticMarkup(createElement(Probe))
      await runtime.handleSend({ enabled: true, resumeFrom })
      assert.deepEqual(requests.at(-1), {
        content: `从 ${resumeFrom} 节点继续执行 workflow 调试。`,
        node: resumeFrom
      })
    }
    assert.equal(requests.length, 2)
    assert.equal(draftChanges, 0)
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('结束局部修复后首次调试入场拒绝，再次调试仍新建执行并保留原 Graph 线程', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }
  })
  const identity = buildSessionIdentity()
  const source: WorkflowRunPayload = {
    runId: 'repair-run',
    threadId: 'test-graph-thread',
    events: [],
    summary: { status: 'stopped', phase: 'small_task_repair' }
  }
  let messages: AgentChatMessage[] = [
    { id: 1, role: 'assistant', content: '已停止生成。', workflow: source }
  ]
  const lifecycle = buildIdleLifecycle()
  lifecycle.activeExecutions = {
    'repair-run': {
      runId: source.runId,
      threadId: source.threadId,
      ownerSessionId: identity.sessionId,
      phase: 'small_task_repair',
      status: 'stopped',
      scope: 'application',
      targetId: 'application',
      type: 'workbench',
      startedAt: '2026-10-13T00:00:00Z'
    }
  } as ApplicationLifecycle['activeExecutions']
  const requests: Record<string, any>[] = []
  const params = buildRuntimeParams({
    activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle,
    agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: (incoming) => {
      Object.assign(lifecycle, incoming)
    }
  })
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, update) => {
    messages = typeof update === 'function' ? update(messages) : update
  }
  let runtime: ReturnType<typeof useWorkflowConversation> | undefined
  /** 模拟结束回执落盘后重渲染，使用真实 Hook 和 AG-UI 客户端捕获调试请求。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    return createElement('div')
  }
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body))
    if (String(input).endsWith('/application-lifecycle/run')) {
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
    }
    assert.ok(String(input).endsWith('/workflow/run'))
    requests.push(request)
    if (request.forwardedProps.planControlAction === 'end') {
      lifecycle.activeExecutions = {}
      return sseResponse(request.threadId, request.runId, {
        workflow: {
          runId: request.runId,
          threadId: request.threadId,
          events: [],
          summary: {
            status: 'completed',
            phase: 'plan_control',
            lifecycle,
            planControl: { action: 'end', status: 'ended', targetRunId: source.runId }
          }
        }
      })
    }
    assert.equal(request.threadId, source.threadId)
    assert.equal(request.forwardedProps.resumeFrom, 'integration_test')
    assert.equal(request.forwardedProps.resumeExecutionRunId, undefined)
    assert.equal(request.forwardedProps.resumeState, undefined)
    assert.equal(request.forwardedProps.executionRecovery, undefined)
    assert.notEqual(request.runId, source.runId)
    if (requests.length === 2) {
      const workflow: WorkflowRunPayload = {
        runId: request.runId,
        threadId: request.threadId,
        summary: { status: 'failed', phase: 'failed' },
        events: [
          {
            type: 'workflow.run.failed',
            status: 'failed',
            message: '调试入场被拒绝，业务节点尚未开始。'
          }
        ]
      }
      return new Response(
        [
          { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
          { type: 'STATE_SNAPSHOT', snapshot: { workflow } },
          { type: 'RUN_ERROR', message: '调试入场被拒绝，业务节点尚未开始。' }
        ]
          .map((event) => `data: ${JSON.stringify(event)}\n\n`)
          .join(''),
        {
          headers: { 'content-type': 'text/event-stream' }
        }
      )
    }
    return sseResponse(request.threadId, request.runId, {
      workflow: {
        runId: request.runId,
        threadId: request.threadId,
        events: [],
        summary: { status: 'completed', phase: 'integration_test', lifecycle }
      }
    })
  }
  try {
    renderToStaticMarkup(createElement(Probe))
    // 其他 DAG 会话的只读投影不能阻止本次精确 Run 的终止性清理。
    params.applicationMutationReadonly = true
    renderToStaticMarkup(createElement(Probe))
    assert.equal(await runtime!.handleEndPlan(source.runId), true)
    assert.equal(requests[0].forwardedProps.planControlRunId, source.runId)
    assert.equal(messages.at(-1)?.workflow?.summary.phase, 'plan_control')
    params.applicationMutationReadonly = false
    renderToStaticMarkup(createElement(Probe))
    await runtime!.handleSend({ enabled: true, resumeFrom: 'integration_test' })
    assert.equal(requests.length, 2)
    assert.equal(messages.at(-1)?.workflow?.summary.status, 'failed')
    // 模拟冷重入后的再次显式调试，失败的请求 ID 不能成为续接令牌或改变业务 thread。
    messages = JSON.parse(JSON.stringify(messages))
    renderToStaticMarkup(createElement(Probe))
    await runtime!.handleSend({ enabled: true, resumeFrom: 'integration_test' })
    assert.equal(requests.length, 3)
    assert.notEqual(requests[2].runId, requests[1].runId)
    assert.equal(messages.at(-1)?.error, undefined)
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: originalWindow })
  }
})

test('重开后没有本地流，结束当前二次修改仍向后端发送精确 Run 的 End', async () => {
  const savedWindow = globalThis.window
  const savedFetch = globalThis.fetch
  Object.defineProperty(globalThis, 'window', { configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  const identity = buildSessionIdentity()
  const lifecycle = buildIdleLifecycle()
  lifecycle.activeExecutions = { 'restored-run': {
    runId: 'restored-run', threadId: 'backend-thread', ownerSessionId: identity.sessionId,
    scope: 'application', targetId: 'application', status: 'running', phase: 'direct_modification',
    startedAt: '2026-10-18T00:00:00Z'
  } } as ApplicationLifecycle['activeExecutions']
  const params = buildRuntimeParams({ activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle, agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined })
  const requests: any[] = []
  let runtime: ReturnType<typeof useWorkflowConversation> | undefined
  /** 模拟重开后只有后端登记，无旧 transport 的真实 Hook 入口。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  try {
    globalThis.fetch = async (input, init) => {
      assert.ok(String(input).endsWith('/workflow/run'))
      const request = JSON.parse(String(init?.body))
      requests.push(request)
      return sseResponse(request.threadId, request.runId, { workflow: {
        runId: request.runId, threadId: request.threadId, events: [], summary: {
          status: 'completed', phase: 'plan_control', lifecycle: { ...lifecycle, activeExecutions: {} },
          planControl: { action: 'end', status: 'ended', targetRunId: 'restored-run' }
        }
      } })
    }
    renderToStaticMarkup(createElement(Probe))
    assert.equal(await runtime!.handleEndPlan('restored-run'), true)
    assert.equal(requests.length, 1)
    assert.equal(requests[0].forwardedProps.planControlAction, 'end')
    assert.equal(requests[0].forwardedProps.planControlRunId, 'restored-run')
    // 左侧指定隐藏会话时，不借用当前对话的会话身份或向当前对话追加消息。
    const hiddenIdentity = buildSessionIdentity('hidden-development', 'hidden-thread')
    assert.equal(await runtime!.handleEndPlan('restored-run', hiddenIdentity), true)
    assert.equal(requests.length, 2)
    assert.equal(requests[1].threadId, hiddenIdentity.threadId)
    assert.equal(requests[1].forwardedProps.planControlAction, 'end')
    assert.equal(requests[1].forwardedProps.planControlRunId, 'restored-run')
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('验收 End 回执完成后，同页面的其他执行不能阻止返回开发', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: Object.assign(new EventTarget(), {
      devAgentStudio: { agentBaseUrl: 'http://agent.test' }
    })
  })
  const identity = createSessionIdentity({
    ...buildSessionIdentity('acceptance-session', 'acceptance-chat'),
    workbenchPhase: 'acceptance'
  })
  const pageId = 'home'
  const targetRunId = 'acceptance-run'
  const initial = buildIdleLifecycle()
  const otherExecution: ApplicationLifecycle['activeExecutions'][string] = {
    runId: 'other-run',
    threadId: 'other-thread',
    ownerSessionId: 'other-session',
    scope: 'page',
    phase: 'page_build',
    status: 'failed',
    pageId,
    targetId: pageId,
    startedAt: initial.updatedAt,
    updatedAt: initial.updatedAt
  }
  const ended: ApplicationLifecycle = {
    ...initial,
    revision: 2,
    activeExecutions: { [otherExecution.runId]: otherExecution }
  }
  const lifecycle: ApplicationLifecycle = {
    ...initial,
    activeExecutions: {
      ...ended.activeExecutions,
      [targetRunId]: {
        ...otherExecution,
        runId: targetRunId,
        threadId: 'review-graph',
        ownerSessionId: identity.sessionId,
        phase: 'page_acceptance',
        status: 'awaiting_user',
        pendingInteraction: {
          id: 'acceptance',
          type: 'page_acceptance',
          basedOnRevision: initial.revision,
          createdAt: initial.updatedAt,
          artifactRefs: [],
          payload: {}
        }
      }
    }
  }
  const waiting: WorkflowRunPayload = {
    runId: targetRunId,
    threadId: 'review-graph',
    events: [],
    summary: { phase: 'page_acceptance', status: 'requires_user_input', lifecycle }
  }
  let messages: AgentChatMessage[] = [{ id: 1, role: 'assistant', content: '', workflow: waiting }]
  let runtime!: ReturnType<typeof useWorkflowConversation>
  let root: ReactTestRenderer | undefined
  let acknowledgePersistence!: () => void
  let resumePersistence!: () => void
  const persisting = new Promise<void>((resolve) => {
    acknowledgePersistence = resolve
  })
  const persisted = new Promise<void>((resolve) => {
    resumePersistence = resolve
  })
  const params = buildRuntimeParams({
    activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle,
    agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: (incoming) => {
      params.applicationLifecycle = incoming
    },
    persistSession: async (input) => {
      if (input.messages.at(-1)?.workflow?.summary.phase !== 'plan_control') return
      acknowledgePersistence()
      await persisted
    }
  })
  params.selectedPageId = pageId
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, update) => {
    messages = typeof update === 'function' ? update(messages) : update
  }
  /** 以真实 React 渲染调度处理分帧回执与保存之间的状态变化。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    return createElement('div')
  }
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body))
    if (String(input).endsWith('/application-lifecycle/run')) {
      return sseResponse(request.threadId, request.runId, {
        applicationLifecycle: params.applicationLifecycle ?? lifecycle
      })
    }
    assert.ok(String(input).endsWith('/workflow/run'))
    assert.equal(request.forwardedProps.planControlAction, 'end')
    assert.equal(request.forwardedProps.planControlRunId, targetRunId)
    return sseResponse(request.threadId, request.runId, {
      workflow: {
        runId: request.runId,
        threadId: request.threadId,
        events: [],
        summary: {
          status: 'completed',
          phase: 'plan_control',
          lifecycle: ended,
          message: '任务已结束，相关后台执行已停止。',
          planControl: { action: 'end', status: 'ended', targetRunId }
        }
      }
    })
  }
  try {
    await act(async () => {
      root = create(createElement(Probe))
    })
    let result!: Promise<boolean>
    await act(async () => {
      result = runtime.handleEndPlan(targetRunId)
    })
    assert.equal(await Promise.race([persisting.then(() => 'persisting'), result]), 'persisting')
    assert.equal(runtime.activeWorkflow?.summary.phase, 'plan_control')
    await act(async () => {
      resumePersistence()
    })
    assert.equal(await result, true)
    assert.equal(runtime.planEnded, true)
    assert.deepEqual(Object.keys(params.applicationLifecycle?.activeExecutions || {}), [
      'other-run'
    ])
  } finally {
    resumePersistence()
    await act(async () => {
      root?.unmount()
    })
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('结束正在运行的修复必须等待旧流落盘和释放登记，再发送 End', async () => {
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }
  })
  const identity = buildSessionIdentity()
  const lifecycle = buildIdleLifecycle()
  const events: string[] = []
  let messages: AgentChatMessage[] = []
  let locked = false
  let finishRepair!: (result: {
    answer: string
    workflow: WorkflowRunPayload
    toolCalls: []
  }) => void
  let notifyStarted!: () => void
  let notifyPersisting!: () => void
  let releasePersistence!: () => void
  const started = new Promise<void>((resolve) => {
    notifyStarted = resolve
  })
  const persisting = new Promise<void>((resolve) => {
    notifyPersisting = resolve
  })
  const persisted = new Promise<void>((resolve) => {
    releasePersistence = resolve
  })
  const session = {
    threadId: identity.threadId,
    endpointUrl: 'http://agent.test/workflow/run',
    /** 首次模拟修复流，第二次必须已释放本地登记才允许发送结束控制。 */
    sendMessage: async (_message: string, options: { planControlAction?: string }) => {
      if (!options.planControlAction) {
        notifyStarted()
        return new Promise((resolve) => {
          finishRepair = resolve
        })
      }
      events.push('end')
      return {
        answer: '计划已结束',
        toolCalls: [],
        workflow: {
          runId: 'end-control',
          threadId: identity.threadId,
          events: [],
          summary: {
            status: 'completed',
            phase: 'plan_control',
            lifecycle,
            planControl: { action: 'end', status: 'ended', targetRunId: 'repair-run' }
          }
        }
      }
    },
    /** 模拟取消确认后 transport 返回，但会话持久化尚未完成。 */
    stop: async (): Promise<void> => {
      events.push('stop')
      finishRepair({
        answer: '已暂停',
        toolCalls: [],
        workflow: {
          runId: 'repair-run',
          threadId: identity.threadId,
          events: [],
          summary: { status: 'stopped', phase: 'small_task_repair' }
        }
      })
    }
  } as unknown as AgUiChatSession
  const params = buildRuntimeParams({
    activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle,
    agUiSessionsRef: { current: { [identity.key]: session } },
    acquireSessionExecution: () => {
      assert.equal(locked, false, '旧流收口前不能再次占用同一会话')
      locked = true
      events.push('acquire')
      return undefined
    },
    releaseSessionExecution: () => {
      locked = false
      events.push('release')
    },
    persistSession: async (input) => {
      if (input.messages.at(-1)?.workflow?.summary.phase === 'small_task_repair') {
        notifyPersisting()
        await persisted
      }
    },
    onApplicationLifecycleChange: () => undefined
  })
  params.getSessionMessages = () => messages
  params.setSessionMessages = (_key, update) => {
    messages = typeof update === 'function' ? update(messages) : update
  }
  let runtime: ReturnType<typeof useWorkflowConversation> | undefined
  /** 调用真实 Hook，覆盖点击发生在 React 尚未重渲染的边界。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    return createElement('div')
  }
  try {
    renderToStaticMarkup(createElement(Probe))
    const sending = runtime!.handleSend()
    await started
    const ending = runtime!.handleEndPlan('repair-run')
    await persisting
    assert.deepEqual(events, ['acquire', 'stop'])
    releasePersistence()
    await Promise.all([sending, ending])
    assert.deepEqual(events, ['acquire', 'stop', 'release', 'acquire', 'end', 'release'])
    assert.equal(messages.at(-1)?.workflow?.summary.phase, 'plan_control')
  } finally {
    releasePersistence()
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('兜底同步正常待确认执行不报缺少恢复入口，也不提交验收或重发任务', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  try {
    for (const owner of [OWNER_SESSION_ID, 'another-session', 'completed', 'failed-after-completed']) {
      workspaceRecoveryAttachments.invalidate()
      const identity = buildSessionIdentity()
      const lifecycle = buildIdleLifecycle()
      lifecycle.activeExecutions = { acceptance: {
        runId: 'acceptance-run', threadId: 'acceptance-graph', ownerSessionId: owner,
        phase: 'acceptance', status: 'awaiting_user', startedAt: '2026-10-07T00:00:00Z'
      } } as ApplicationLifecycle['activeExecutions']
      let runtime: ReturnType<typeof useWorkflowConversation> | undefined
      let reads = 0
      const params = buildRuntimeParams({ activeSession: identity,
        application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
        applicationLifecycle: lifecycle, agUiSessionsRef: { current: {} },
        acquireSessionExecution: () => { throw new Error('同步不得启动任务') },
        releaseSessionExecution: () => undefined, onApplicationLifecycleChange: () => undefined })
      if (owner === 'completed' || owner === 'failed-after-completed') {
        if (owner === 'completed') lifecycle.activeExecutions = {}
        else {
          lifecycle.activeExecutions.acceptance.ownerSessionId = OWNER_SESSION_ID
          lifecycle.activeExecutions.acceptance.status = 'failed'
        }
        params.getSessionMessages = () => [{
          id: 1, role: 'assistant', content: '当前计划已完成。', createdAt: Date.now(),
          workflow: { runId: 'completed-run', threadId: identity.threadId, events: [], summary: { status: 'completed', phase: 'finalize_project' } }
        }]
      }
      /** 使用真实 Hook 与 AG-UI 客户端验证只读同步和会话归属，不自动提交确认。 */
      function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
      globalThis.fetch = async (input, init) => {
        assert.ok(String(input).endsWith('/application-lifecycle/run'))
        reads++
        const request = JSON.parse(String(init?.body))
        return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
      }
      renderToStaticMarkup(createElement(Probe))
      assert.equal(await runtime!.retryCurrentRecovery(), [OWNER_SESSION_ID, 'completed'].includes(owner))
      assert.equal(reads, 2) // 工作区与会话各校准一次，不派发恢复或验收写动作。
    }
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('底部重试保持恢复身份直到真实异步流结束，期间不能再次发起恢复', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  const identity = buildSessionIdentity()
  const lifecycle = buildRecoveryLifecycle('incident-A', 'action-A')
  let runtime: ReturnType<typeof useWorkflowConversation> | undefined
  let release: (() => void) | undefined
  let signalStarted: (() => void) | undefined
  const started = new Promise<void>(resolve => { signalStarted = resolve })
  const pending = new Promise<void>(resolve => { release = resolve })
  let mutations = 0
  const params = buildRuntimeParams({ activeSession: identity, application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig, applicationLifecycle: lifecycle, agUiSessionsRef: { current: {} }, acquireSessionExecution: () => undefined, releaseSessionExecution: () => undefined, onApplicationLifecycleChange: () => undefined })
  /** 保留实际 Hook 的 request ref，验证 finally 不能在 Promise 收口前解锁。 */
  function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body))
    if (String(input).endsWith('/application-lifecycle/run')) return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
    assert.ok(String(input).endsWith('/execution-recovery/execute'))
    mutations++
    signalStarted!()
    await pending
    return sseResponse(request.threadId, request.runId, { workflow: { runId: 'recovery-child', threadId: request.threadId, events: [], summary: { status: 'completed' } } })
  }
  try {
    renderToStaticMarkup(createElement(Probe))
    const first = runtime!.retryCurrentRecovery()
    await started
    assert.equal(await runtime!.retryCurrentRecovery(), false)
    assert.equal(mutations, 1)
    release!()
    await first
  } finally { release?.(); globalThis.fetch = savedFetch; Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow }) }
})

test('无新执行事实才允许恢复同会话输入，已接收和其他会话均不能借空候选重发', () => {
  const identity = buildSessionIdentity()
  const lifecycle = buildIdleLifecycle()
  const pending: PendingWorkflowInput = { identity, draft: '原请求', skills: [], baselineRunIds: [], restored: false, submit: async () => true }
  assert.equal(canRestorePendingWorkflowInput(pending, identity, lifecycle), true)
  assert.equal(canRestorePendingWorkflowInput(pending, buildSessionIdentity('other', 'other-thread'), lifecycle), false)
  assert.equal(canRestorePendingWorkflowInput(pending, identity, undefined), false)
  lifecycle.activeExecutions = { received: { runId: 'received', ownerSessionId: identity.sessionId, status: 'completed' } } as ApplicationLifecycle['activeExecutions']
  assert.equal(canRestorePendingWorkflowInput(pending, identity, lifecycle), false)
  pending.baselineRunIds = ['received']
  assert.equal(canRestorePendingWorkflowInput(pending, identity, lifecycle), true)
})

test('Run 建立前失败的底部重试只恢复输入；再次发送保留原目标，读取失败和已接收时不重发', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  try {
    for (const scenario of ['transport', 'persistence', 'read-failed', 'received', 'late-received'] as const) {
      workspaceRecoveryAttachments.invalidate()
      const identity = buildSessionIdentity()
      const lifecycle = buildIdleLifecycle()
      let runtime: ReturnType<typeof useWorkflowConversation> | undefined
      let workflowWrites = 0
      let reads = 0
      let failPersistence = scenario === 'persistence'
      const restoredDrafts: string[] = []
      const requests: Record<string, any>[] = []
      const params = buildRuntimeParams({ activeSession: identity,
        application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
        applicationLifecycle: lifecycle, agUiSessionsRef: { current: {} }, acquireSessionExecution: () => undefined,
        releaseSessionExecution: () => undefined, onApplicationLifecycleChange: () => undefined,
        persistSession: async () => { if (failPersistence) throw new Error('local save failed') } })
      params.selectedPageId = 'original-page'
      params.setDraftByKey = (key, value) => { assert.equal(key, identity.key); restoredDrafts.push(value) }
      /** 捕获生产编排并使用实际 AG-UI 客户端，验证底部重试的读写边界。 */
      function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
      globalThis.fetch = async (input, init) => {
        const request = JSON.parse(String(init?.body))
        if (String(input).endsWith('/application-lifecycle/run')) {
          reads++
          if (scenario === 'read-failed') throw new TypeError('still offline')
          const fresh = buildIdleLifecycle()
          if (scenario === 'received' || (scenario === 'late-received' && reads > 2)) fresh.activeExecutions = {
            'received-run': { runId: 'received-run', ownerSessionId: identity.sessionId, threadId: identity.threadId,
              status: 'running', phase: 'build', scope: 'page', targetId: 'original-page' }
          } as ApplicationLifecycle['activeExecutions']
          return sseResponse(request.threadId, request.runId, { applicationLifecycle: fresh })
        }
        workflowWrites++
        requests.push(request)
        if (workflowWrites === 1 && scenario !== 'persistence') throw new TypeError('offline before response')
        return sseResponse(request.threadId, request.runId, { workflow: { runId: request.runId,
          threadId: request.threadId, events: [], summary: { status: 'completed' } } })
      }
      renderToStaticMarkup(createElement(Probe))
      await runtime!.handleSend()
      const beforeRetry = workflowWrites
      failPersistence = false
      const result = await runtime!.retryCurrentRecovery()
      assert.equal(workflowWrites, beforeRetry, '底部重试不能重复提交原请求')
      assert.equal(reads, scenario === 'read-failed' ? 1 : 2, `${scenario}: 工作区与会话各自校准`)
      if (scenario === 'transport' || scenario === 'persistence' || scenario === 'late-received') {
        assert.equal(result, true)
        assert.equal(restoredDrafts.at(-1), params.draft)
        await runtime!.handleSend()
        if (scenario === 'late-received') {
          assert.equal(workflowWrites, beforeRetry, '输入恢复之后落盘的原 Run 也不能被再次启动')
          continue
        }
        assert.equal(workflowWrites, beforeRetry + 1, `${scenario}: explicit sends`)
        assert.equal(requests.at(-1)?.threadId, identity.threadId)
        assert.equal(requests.at(-1)?.forwardedProps.selectedPageId, 'original-page')
      } else {
        assert.notEqual(restoredDrafts.at(-1), params.draft)
        if (scenario === 'read-failed') assert.equal(result, false)
        else { await runtime!.handleSend(); assert.equal(workflowWrites, beforeRetry) }
      }
    }
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

test('重入丢失本地登记时，仍运行的 Backend Run 阻止重复发送', async () => {
  const identity = createSessionIdentity({ workspaceRoot: WORKSPACE_ROOT, editorMode: 'frontend', sessionId: OWNER_SESSION_ID, threadId: OWNER_THREAD_ID, workflowId: APPLICATION_ID, workbenchPhase: 'development' })
  const lifecycle = buildPendingLifecycle()
  lifecycle.activeExecutions = { 'ongoing-run': {
    runId: 'ongoing-run', threadId: WORKFLOW_EXECUTION_THREAD_ID, ownerSessionId: OWNER_SESSION_ID,
    scope: 'page', targetId: 'runtime-test-page', phase: 'prepare_build_tasks', status: 'running',
    startedAt: '2026-10-05T00:00:00Z', updatedAt: '2026-10-05T00:00:00Z'
  } }
  const params = buildRuntimeParams({
    activeSession: identity,
    application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
    applicationLifecycle: lifecycle,
    agUiSessionsRef: { current: {} },
    acquireSessionExecution: () => { throw new Error('不得重新登记执行') },
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined
  })
  let runtime: ReturnType<typeof useWorkflowConversation> | undefined
  /** 捕获生产发送入口，模拟 Renderer 已重载且内存登记为空。 */
  function Probe(): ReactElement {
    runtime = useWorkflowConversation(params)
    return createElement('div')
  }
  renderToStaticMarkup(createElement(Probe))
  assert.ok(runtime)
  await runtime.handleSend()
})

for (const failure of ['http', 'sdk', 'eof', 'persist', 'success'] as const) {
  test(`API 映射检测 ${failure} 通过原 Run 提交，成功展示后续计划、失败保留错误和原确认门`, async () => {
    const savedWindow = globalThis.window
    const savedFetch = globalThis.fetch
    Object.defineProperty(globalThis, 'window', { configurable: true,
      value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
    const identity = buildSessionIdentity()
    const lifecycle = buildIdleLifecycle()
    const clarification = { mode: 'api_design_required', status: 'requires_user_input',
      developmentTarget: { type: 'endpoint', id: 'animals.list', apiContractId: 'animals' } }
    lifecycle.activeExecutions = { 'mapping-run': {
      runId: 'mapping-run', threadId: 'mapping-thread', ownerSessionId: identity.sessionId,
      phase: 'api_design_readiness_gate', status: 'awaiting_user', scope: 'endpoint',
      targetId: 'animals.list', pendingInteraction: { id: 'mapping-confirmation',
        type: 'api_design', basedOnRevision: 1, payload: clarification }
    } } as unknown as ApplicationLifecycle['activeExecutions']
    const source = { runId: 'mapping-run', threadId: 'mapping-thread', events: [],
      summary: { status: 'requires_user_input', phase: 'api_design_readiness_gate',
        clarification, lifecycle, buildExecutionScope: {
          type: 'endpoint', targetId: 'animals.list', apiContractId: 'animals' } }
    } as unknown as WorkflowRunPayload
    let messages: AgentChatMessage[] = [{ id: 1, role: 'assistant', content: '', workflow: source }]
    let savedMessages: AgentChatMessage[] = []
    let released = 0
    let workflowRequests = 0
    const params = buildRuntimeParams({ activeSession: identity,
      application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
      applicationLifecycle: lifecycle, agUiSessionsRef: { current: {} },
      acquireSessionExecution: () => undefined, releaseSessionExecution: () => { released += 1 },
      onApplicationLifecycleChange: () => undefined,
      persistSession: async (input) => {
        if (failure === 'persist') throw new Error('会话文件写入失败')
        savedMessages = input.messages
      } })
    params.getSessionMessages = () => messages
    params.setSessionMessages = (_key, value) => {
      messages = typeof value === 'function' ? value(messages) : value
    }
    let runtime!: ReturnType<typeof useWorkflowConversation>
    /** 经真实 Hook 和官方客户端提交原确认，覆盖无业务错误事件的异常出口。 */
    function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
    globalThis.fetch = async (input, init) => {
      const request = JSON.parse(String(init?.body))
      assert.ok(String(input).endsWith('/workflow/run'))
      workflowRequests += 1
      assert.equal(request.threadId, source.threadId)
      assert.deepEqual(request.forwardedProps.resumeReference, { runId: source.runId, threadId: source.threadId })
      assert.deepEqual(request.forwardedProps.clarificationAnswers.api_design_gate,
        { action: 'refresh', targetType: 'endpoint', targetId: 'animals.list', apiContractId: 'animals' })
      if (failure === 'http') return new Response('服务暂时不可用', { status: 503 })
      if (failure === 'sdk') throw new Error('客户端请求失败')
      if (failure === 'success') return sseResponse(request.threadId, request.runId, {
        workflow: { ...buildGenerationWorkflow(request.threadId), runId: request.runId,
          summary: { ...buildGenerationWorkflow(request.threadId).summary,
            message: '映射检测通过，开发任务计划已生成。' } } })
      return new Response(`data: ${JSON.stringify({ type: 'RUN_STARTED',
        threadId: request.threadId, runId: request.runId })}\n\n`,
        { headers: { 'content-type': 'text/event-stream' } })
    }
    try {
      renderToStaticMarkup(createElement(Probe))
      assert.equal(await runtime.handleSubmitClarification(source, { api_design_gate: {
        action: 'refresh', targetType: 'endpoint', targetId: 'animals.list', apiContractId: 'animals'
      } }), failure === 'success')
      assert.equal(workflowRequests, failure === 'persist' ? 0 : 1, '不能自动重发检测')
      const failedMessage = messages.at(-1)
      assert.equal(failedMessage?.role, 'assistant')
      if (failure === 'success') {
        assert.equal(failedMessage?.error, undefined)
        assert.equal(failedMessage?.workflow?.summary.phase, 'prepare_build_tasks')
        assert.match(failedMessage?.content || '', /映射检测通过/)
      } else {
        assert.ok(failedMessage?.error, '错误不能变成不可见的空助手消息')
        if (failure === 'eof') assert.match(failedMessage.error, /未收到运行结束回执/)
        if (failure === 'persist') assert.match(failedMessage.error, /会话文件写入失败/)
        if (failure === 'sdk') assert.match(failedMessage.error, /客户端请求失败/)
      }
      assert.equal(released, 1)
      assert.equal(messages[0].workflow, source)
      assert.equal(lifecycle.activeExecutions['mapping-run'].pendingInteraction?.submittedAt, undefined)
      if (failure !== 'persist') assert.equal(savedMessages.at(-1)?.error, failedMessage.error)
    } finally {
      globalThis.fetch = savedFetch
      Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    }
  })
}

/** 构造 generation 完成后服务端签发的 DAG 确认载荷。 */
function buildDagConfirmation(): Record<string, unknown> {
  return {
    mode: 'build_task_plan_confirmation',
    status: 'requires_user_input',
    actionValues: ['confirm', 'abandon', 'regenerate'],
    draftIdentity: {
      ownerSessionId: OWNER_SESSION_ID,
      planningRunId: 'planning-runtime-test',
      draftDigest: DRAFT_DIGEST
    },
    taskPlan: {
      confirmationStatus: 'pending',
      reviewTasks: [{ id: 'task-runtime-test', title: '测试任务' }]
    }
  }
}

/** 构造实际 Workflow 终态，确保 production sendWorkflowMessage 能识别 DAG confirmation。 */
function buildGenerationWorkflow(threadId = OWNER_THREAD_ID): WorkflowRunPayload {
  const clarification = buildDagConfirmation()
  return {
    runId: 'workflow-runtime-test',
    threadId,
    events: [],
    summary: {
      status: 'requires_user_input',
      phase: 'prepare_build_tasks',
      clarification,
      buildTaskPlanConfirmation: clarification,
      buildExecutionScope: { type: 'page', targetId: 'runtime-test-page' }
    }
  } as unknown as WorkflowRunPayload
}

/** 构造 GET application lifecycle 返回的 PendingPlan 权威投影。 */
function buildPendingLifecycle(): ApplicationLifecycle {
  const confirmation = buildDagConfirmation()
  return {
    application: { id: APPLICATION_ID },
    updatedAt: '2026-09-11T00:00:02.000Z',
    revision: 2,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: {},
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-runtime-test',
        workflowRunId: 'workflow-runtime-test',
        ownerSessionId: OWNER_SESSION_ID,
        draftDigest: DRAFT_DIGEST,
        confirmation,
        message: '已读取当前 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
}

/** 构造无 PendingPlan 的初始 lifecycle，模拟 generation 开始前的 none/idle 状态。 */
function buildIdleLifecycle(): ApplicationLifecycle {
  return {
    application: { id: APPLICATION_ID },
    updatedAt: '2026-09-11T00:00:00.000Z',
    revision: 1,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: {},
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
}

/** 创建测试用的 development session identity，保持和生产运行态键一致。 */
function buildSessionIdentity(
  sessionId = OWNER_SESSION_ID,
  threadId = OWNER_THREAD_ID
): SessionIdentity {
  return createSessionIdentity({
    workspaceRoot: WORKSPACE_ROOT,
    editorMode: 'frontend',
    sessionId,
    threadId,
    workflowId: APPLICATION_ID,
    workbenchPhase: 'development'
  })
}

/** 生成 AG-UI SSE 响应，分别承载 Workflow 结果或 lifecycle GET 结果。 */
function sseResponse(
  threadId: string,
  runId: string,
  payload: { workflow: WorkflowRunPayload } | { applicationLifecycle: ApplicationLifecycle }
): Response {
  const result =
    'workflow' in payload
      ? { workflow: payload.workflow }
      : {
          applicationLifecycle: {
            schemaVersion: 1,
            runId,
            threadId,
            status: 'completed',
            action: 'get',
            workspaceAttach: { workspaceReconciled: true, sessionDeferred: false },
            lifecycle: payload.applicationLifecycle
          }
        }
  const events = [
    { type: 'RUN_STARTED', threadId, runId },
    { type: 'STATE_SNAPSHOT', snapshot: result },
    { type: 'RUN_FINISHED', threadId, runId, result }
  ]
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
    headers: { 'content-type': 'text/event-stream' },
    status: 200
  })
}

/** 生成恢复端点返回 stale action 的最小 AG-UI RUN_ERROR 流。 */
function sseErrorResponse(threadId: string, runId: string): Response {
  const events = [
    { type: 'RUN_STARTED', threadId, runId },
    {
      type: 'RUN_ERROR',
      message: '恢复动作已经过期，请刷新当前 Recovery Incident。',
      code: 'STALE_RECOVERY_ACTION'
    }
  ]
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
    headers: { 'content-type': 'text/event-stream' },
    status: 200
  })
}

/** 构造 stale 后由 Backend 投影的新 Incident。 */
function buildRecoveryLifecycle(incidentId: string, actionId: string): ApplicationLifecycle {
  return {
    application: { id: APPLICATION_ID },
    updatedAt: `2026-09-11T00:00:${incidentId.endsWith('B') ? '03' : '02'}.000Z`,
    revision: incidentId.endsWith('B') ? 3 : 2,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: {},
    extensions: {
      executionRecovery: {
        schemaVersion: 'execution-recovery.v1',
        generatedAt: '2026-09-11T00:00:03.000Z',
        candidates: [
          {
            sourceRunId: incidentId === 'incident-B' ? 'run-B' : 'run-A',
            ownerSessionId: OWNER_SESSION_ID,
            threadId: OWNER_THREAD_ID,
            executionKind: 'workbench',
            executionStatus: 'failed',
            availability: 'ready',
            canContinue: true,
            reasonCode: 'RETRY_FAILED_NODE',
            message: '当前失败可以安全重试。',
            failureDiagnostic: {
              sourceRunId: incidentId === 'incident-B' ? 'run-B' : 'run-A',
              origin: 'model_call',
              code: 'MODEL_ERROR',
              httpStatus: 404,
              message: 'model not found'
            },
            recoveryActionPlan: {
              schemaVersion: 'recovery-action-plan.v1',
              incidentId,
              sourceRunId: incidentId === 'incident-B' ? 'run-B' : 'run-A',
              threadId: OWNER_THREAD_ID,
              executionKind: 'workbench',
              status: 'recoverable',
              reasonCode: 'RETRY_FAILED_NODE',
              message: '当前失败可以安全重试。',
              primaryAction: {
                actionId,
                kind: 'retry_failed_node',
                label: '重试当前失败操作',
                description: '重新执行当前失败操作。',
                requiresConfirmation: false
              },
              alternateActions: []
            },
            updatedAt: '2026-09-11T00:00:03.000Z'
          }
        ]
      }
    }
  } as unknown as ApplicationLifecycle
}

/** 取得可直接提交给 hook 的当前恢复候选。 */
function recoveryCandidate(): ExecutionRecoveryCandidate {
  const lifecycle = buildRecoveryLifecycle('incident-A', 'action-A')
  return lifecycle.extensions?.executionRecovery?.candidates?.[0] as ExecutionRecoveryCandidate
}

/** 通过服务端 SSE 伪造生产 hook 所需的最小会话依赖。 */
function buildRuntimeParams(input: {
  activeSession: SessionIdentity
  application: ApplicationConfig
  applicationLifecycle: ApplicationLifecycle
  agUiSessionsRef: MutableRefObject<Record<string, AgUiChatSession>>
  acquireSessionExecution: WorkflowConversationParams['acquireSessionExecution']
  releaseSessionExecution: (sessionKey: string) => void
  onApplicationLifecycleChange: (lifecycle: ApplicationLifecycle) => void
  persistSession?: WorkflowConversationParams['persistSession']
}): WorkflowConversationParams {
  const noopAsync = async (): Promise<void> => undefined
  const noopIdentity = async (): Promise<SessionIdentity> => input.activeSession
  return {
    acquireSessionExecution: input.acquireSessionExecution,
    activeSession: input.activeSession,
    agUiSessionsRef: input.agUiSessionsRef,
    application: input.application,
    applicationLifecycle: input.applicationLifecycle,
    draft: '生成 DAG',
    draftKey: input.activeSession.key,
    selectedSkills: [],
    conversationEnabled: false,
    inputMode: 'design',
    editorMode: 'frontend',
    createTestSession: noopIdentity,
    onRollbackTestSession: noopAsync,
    createReviewSession: noopIdentity,
    createAcceptanceSession: noopIdentity,
    ensureActiveSession: noopIdentity,
    ensureDevelopmentSession: async () => input.activeSession,
    getSessionMessages: () => [],
    persistSession: input.persistSession || noopAsync,
    onApplicationLifecycleChange: input.onApplicationLifecycleChange,
    onStartDesignStageRevision: noopAsync,
    onStartWorkbenchPlanRevision: noopAsync,
    onRevisionContinuation: noopAsync,
    onEnterTestPhase: () => undefined,
    onEnterReviewPhase: () => undefined,
    onEnterAcceptancePhase: () => undefined,
    onElementContextConsumed: () => undefined,
    onPreviewReady: () => undefined,
    publishAiMessage: () => undefined,
    releaseSessionExecution: input.releaseSessionExecution,
    sessionExecutions: [],
    setDraftByKey: () => undefined,
    setSelectedSkillsByKey: () => undefined,
    setSessionMessages: () => undefined,
    updateSessionExecutionPhase: () => undefined,
    updateSessionExecutionStatus: () => undefined
  }
}

test('DAG generation 完成后 production hook 先收口 runtime，再发布 PendingPlan 并允许 owner actions', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const ownerIdentity = buildSessionIdentity()
  const otherIdentity = buildSessionIdentity('session-other', 'thread-other')
  const application = {
    id: APPLICATION_ID,
    appName: 'Runtime test application',
    workspaceRoot: WORKSPACE_ROOT,
    source: 'existing-workspace'
  } as unknown as ApplicationConfig
  const generationWorkflow = buildGenerationWorkflow()
  const pendingLifecycle = buildPendingLifecycle()
  const lifecycleState = buildIdleLifecycle()
  const executionLog: Array<{ type: 'acquire' | 'release'; sessionKey: string }> = []
  const acquiredExecutionThreadIds: string[] = []
  const lifecyclePublishExecutionCounts: number[] = []
  let activeExecution: SessionExecutionEntry | undefined
  let lifecycleGetCount = 0
  let workflowRequestCount = 0
  let lifecycleAfterWorkflow: ApplicationLifecycle = pendingLifecycle

  const acquireSessionExecution: WorkflowConversationParams['acquireSessionExecution'] = (
    identity,
    conversation,
    _phase,
    executionThreadId
  ) => {
    if (activeExecution) return activeExecution
    activeExecution = { identity, conversation, executionThreadId, status: 'starting' }
    acquiredExecutionThreadIds.push(executionThreadId || '')
    executionLog.push({ type: 'acquire', sessionKey: identity.key })
    return undefined
  }
  const releaseSessionExecution = (sessionKey: string): void => {
    if (activeExecution?.identity.key !== sessionKey) return
    activeExecution = undefined
    executionLog.push({ type: 'release', sessionKey })
  }

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } }
  })
  globalThis.fetch = async (input, init) => {
    const url = String(input)
    const request = JSON.parse(String(init?.body)) as {
      threadId: string
      runId: string
      forwardedProps?: {
        planControlAction?: string
        applicationLifecycle?: {
          action?: string
          sessionId?: string
        }
      }
    }
    if (url.endsWith('/application-lifecycle/run')) {
      lifecycleGetCount += 1 // 首次 Attach 和后续 Get 都直接返回完整生命周期投影。
      return sseResponse(request.threadId, request.runId, {
        applicationLifecycle: lifecycleAfterWorkflow
      })
    }
    workflowRequestCount += 1
    lifecycleAfterWorkflow =
      request.forwardedProps?.planControlAction === 'abandon'
        ? buildIdleLifecycle()
        : pendingLifecycle
    return sseResponse(request.threadId, request.runId, { workflow: generationWorkflow })
  }

  let captured: ReturnType<typeof useWorkflowConversation> | undefined
  const agUiSessionsRef = { current: {} as Record<string, AgUiChatSession> }
  const params = buildRuntimeParams({
    activeSession: ownerIdentity,
    application,
    applicationLifecycle: lifecycleState,
    agUiSessionsRef,
    acquireSessionExecution,
    releaseSessionExecution,
    onApplicationLifecycleChange: (incoming) => {
      lifecyclePublishExecutionCounts.push(activeExecution ? 1 : 0)
      Object.assign(lifecycleState, incoming)
      lifecycleState.extensions = incoming.extensions
    }
  })

  function Probe(): ReactElement {
    captured = useWorkflowConversation(params)
    return createElement('div')
  }

  try {
    renderToStaticMarkup(createElement(Probe))
    assert.ok(captured)

    await captured.handleSend()

    // GET projection 已经发布时，旧 generation 不得再表现为 loading/sessionExecution。
    assert.deepEqual(lifecyclePublishExecutionCounts, [0])
    assert.equal(activeExecution, undefined)
    assert.deepEqual(
      executionLog.map((entry) => entry.type),
      ['acquire', 'release']
    )
    assert.equal(workflowRequestCount, 1)
    assert.equal(lifecycleGetCount, 1)
    assert.equal(acquiredExecutionThreadIds[0], OWNER_THREAD_ID)

    const pendingExecution = pendingDagConfirmationExecution(pendingLifecycle, OWNER_THREAD_ID)
    const pendingWorkflow = pendingDagConfirmationWorkflow([], pendingExecution, pendingLifecycle)
    assert.ok(pendingExecution)
    assert.ok(pendingWorkflow)
    assert.equal(pendingDagOwnerSessionId(pendingLifecycle), ownerIdentity.sessionId)
    assert.equal(workflowClarification(pendingWorkflow)?.mode, 'build_task_plan_confirmation')
    assert.equal(workflowClarification(pendingWorkflow)?.status, 'requires_user_input')
    assert.equal(currentDagConfirmationPlan(pendingWorkflow)?.reviewTasks?.length, 1)
    assert.equal(lifecycleState.extensions?.planningRefresh?.source, 'pending_plan')
    assert.equal(lifecycleState.extensions?.planningRefresh?.status, 'awaiting_confirmation')

    // PendingPlan owner 仍是唯一可操作会话，其他会话不能借 lifecycle guard 绕过归属。
    const ownership = resolveApplicationMutationOwnership(pendingLifecycle, [
      {
        id: ownerIdentity.sessionId,
        title: 'Owner',
        threadId: ownerIdentity.threadId,
        workbenchPhase: 'development'
      },
      {
        id: otherIdentity.sessionId,
        title: 'Other',
        threadId: otherIdentity.threadId,
        workbenchPhase: 'development'
      }
    ])
    assert.equal(ownership.state, 'owned')
    assert.equal(ownership.pendingPlan?.ownerSessionId, ownerIdentity.sessionId)
    assert.equal(ownership.pendingPlan?.workflowRunId, 'workflow-runtime-test')
    assert.equal(ownership.owner?.sessionId, ownerIdentity.sessionId)
    assert.equal(ownership.owner?.sessionId === otherIdentity.sessionId, false)
    assert.equal(
      ownership.owner?.sessionId !== otherIdentity.sessionId,
      true,
      '非 owner session 必须继续受到 PendingPlan guard 保护'
    )

    const actions: WorkflowBuildTaskPlanConfirmation['action'][] = [
      'confirm',
      'regenerate',
      'abandon'
    ]
    for (const action of actions) {
      const actionWorkflow =
        action === 'regenerate'
          ? buildGenerationWorkflow(WORKFLOW_EXECUTION_THREAD_ID)
          : generationWorkflow
      const result = await captured.handleSubmitClarification(
        actionWorkflow,
        {
          build_task_plan_confirmation: {
            mode: 'build_task_plan_confirmation',
            action,
            planningRunId: 'planning-runtime-test',
            draftDigest: DRAFT_DIGEST
          }
        },
        { sessionIdentity: ownerIdentity }
      )
      assert.equal(result, true, `${action} 不应被旧 generation execution 静默拦截`)
      assert.equal(activeExecution, undefined)
    }

    assert.equal(workflowRequestCount, 4)
    // Regenerate/Confirm/Abandon 使用 resumeReference.threadId 作为真实 Graph execution thread，
    // 不得把当前可见会话的 threadId 写入本地 DAG execution。
    assert.deepEqual(acquiredExecutionThreadIds.slice(1, 4), [
      OWNER_THREAD_ID,
      WORKFLOW_EXECUTION_THREAD_ID,
      OWNER_THREAD_ID
    ])
    // 首次 generation 1 次，三个 action 各沿已有 action wrapper 刷新 1 次；没有额外 generation refresh。
    assert.equal(lifecycleGetCount, 4)
    assert.equal(executionLog.filter((entry) => entry.type === 'acquire').length, 4)
    assert.equal(executionLog.filter((entry) => entry.type === 'release').length, 4)

    // Abandon 后回到普通生成入口，第二次 generation 仍须经过同一 generation-complete refresh。
    await captured.handleSend()
    assert.equal(workflowRequestCount, 5)
    assert.equal(lifecycleGetCount, 5)
    assert.equal(activeExecution, undefined)
    assert.equal(lifecycleState.extensions?.planningRefresh?.source, 'pending_plan')
    assert.equal(lifecycleState.extensions?.planningRefresh?.status, 'awaiting_confirmation')
    assert.deepEqual(lifecyclePublishExecutionCounts, [0, 0, 0, 0, 0])
    assert.equal(executionLog.filter((entry) => entry.type === 'acquire').length, 5)
    assert.equal(executionLog.filter((entry) => entry.type === 'release').length, 5)
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: originalWindow
    })
  }
})

test('STALE_RECOVERY_ACTION 会读取并替换最新 Incident，且不写入历史错误消息', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const ownerIdentity = buildSessionIdentity()
  const application = {
    id: APPLICATION_ID,
    appName: 'Recovery runtime test application',
    workspaceRoot: WORKSPACE_ROOT,
    source: 'existing-workspace'
  } as unknown as ApplicationConfig
  const lifecycleA = buildRecoveryLifecycle('incident-A', 'action-A')
  const lifecycleB = buildRecoveryLifecycle('incident-B', 'action-B')
  const lifecycleUpdates: ApplicationLifecycle[] = []
  const persistedMessages: Array<{ messages: unknown[] }> = []
  let lifecycleGetCount = 0
  let captured: ReturnType<typeof useWorkflowConversation> | undefined
  const agUiSessionsRef = { current: {} as Record<string, AgUiChatSession> }

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { xcodeAgent: { agentBaseUrl: 'http://agent.test' } }
  })
  globalThis.fetch = async (input, init) => {
    const url = String(input)
    const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
    if (url.endsWith('/application-lifecycle/run')) {
      lifecycleGetCount += 1
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycleB })
    }
    return sseErrorResponse(request.threadId, request.runId)
  }

  const params = buildRuntimeParams({
    activeSession: ownerIdentity,
    application,
    applicationLifecycle: lifecycleA,
    agUiSessionsRef,
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    persistSession: async ({ messages }) => {
      persistedMessages.push({ messages })
    },
    onApplicationLifecycleChange: (lifecycle) => lifecycleUpdates.push(lifecycle)
  })

  function Probe(): ReactElement {
    captured = useWorkflowConversation(params)
    return createElement('div')
  }

  try {
    renderToStaticMarkup(createElement(Probe))
    assert.ok(captured)

    const result = await captured.handleExecuteRecoveryAction(recoveryCandidate())

    assert.equal(result, false)
    assert.ok(lifecycleGetCount >= 1)
    assert.equal(lifecycleUpdates.at(-1)?.extensions?.executionRecovery?.candidates?.[0]?.recoveryActionPlan?.incidentId, 'incident-B')
    assert.equal(captured.recoveryError, undefined)
    assert.equal(
      persistedMessages.some(({ messages }) => JSON.stringify(messages).includes('当前恢复操作已过期')),
      false
    )
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: originalWindow
    })
  }
})

test('J13 needs_attention rejects direct execute but Retry re-resolves current failure', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const ownerIdentity = buildSessionIdentity()
  const application = {
    id: APPLICATION_ID,
    appName: 'Recovery fail-closed application',
    workspaceRoot: WORKSPACE_ROOT,
    source: 'existing-workspace'
  } as unknown as ApplicationConfig
  const lifecycle = buildRecoveryLifecycle('incident-A', 'action-A')
  const baseCandidate = recoveryCandidate()
  const candidate: ExecutionRecoveryCandidate = {
    ...baseCandidate,
    availability: 'blocked',
    canContinue: false,
    reasonCode: 'NO_RECOVERY_POINT',
    recoveryActionPlan: {
      ...baseCandidate.recoveryActionPlan,
      status: 'needs_attention',
      reasonCode: 'NO_RECOVERY_POINT',
      primaryAction: null
    }
  }
  if (lifecycle.extensions.executionRecovery) {
    lifecycle.extensions.executionRecovery.candidates = [candidate]
  }
  let recoveryRequest: Record<string, unknown> | undefined
  let captured: ReturnType<typeof useWorkflowConversation> | undefined

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { xcodeAgent: { agentBaseUrl: 'http://agent.test' } }
  })
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      threadId: string
      runId: string
      forwardedProps?: { executionRecovery?: Record<string, unknown> }
    }
    if (String(input).endsWith('/application-lifecycle/run')) {
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
    }
    recoveryRequest = request.forwardedProps?.executionRecovery
    return sseErrorResponse(request.threadId, request.runId)
  }

  const params = buildRuntimeParams({
    activeSession: ownerIdentity,
    application,
    applicationLifecycle: lifecycle,
    agUiSessionsRef: { current: {} as Record<string, AgUiChatSession> },
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined
  })

  /** 捕获 Hook 暴露的当前恢复执行入口。 */
  function Probe(): ReactElement {
    captured = useWorkflowConversation(params)
    return createElement('div')
  }

  try {
    renderToStaticMarkup(createElement(Probe))
    assert.ok(captured)
    const result = await captured.handleExecuteRecoveryAction(candidate)
    assert.equal(result, false)
    assert.equal(recoveryRequest, undefined)
    await captured.retryCurrentRecovery()
    assert.deepEqual(recoveryRequest, {
      action: 'retry_current_failure',
      sourceRunId: candidate.sourceRunId
    })
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: originalWindow
    })
  }
})

test('J14 one Retry refreshes then sends only Backend incidentId and actionId', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const ownerIdentity = buildSessionIdentity()
  const application = {
    id: APPLICATION_ID,
    appName: 'Recovery action identity application',
    workspaceRoot: WORKSPACE_ROOT,
    source: 'existing-workspace'
  } as unknown as ApplicationConfig
  const lifecycle = buildRecoveryLifecycle('incident-J14', 'action-J14')
  let recoveryRequest: Record<string, unknown> | undefined
  let lifecycleReads = 0
  let captured: ReturnType<typeof useWorkflowConversation> | undefined

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { xcodeAgent: { agentBaseUrl: 'http://agent.test' } }
  })
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body)) as {
      threadId: string
      runId: string
      forwardedProps?: { executionRecovery?: Record<string, unknown> }
    }
    if (String(input).endsWith('/application-lifecycle/run')) {
      lifecycleReads += 1
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
    }
    recoveryRequest = request.forwardedProps?.executionRecovery
    return sseErrorResponse(request.threadId, request.runId)
  }

  const params = buildRuntimeParams({
    activeSession: ownerIdentity,
    application,
    applicationLifecycle: lifecycle,
    agUiSessionsRef: { current: {} as Record<string, AgUiChatSession> },
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined
  })

  /** 捕获 Hook 暴露的 Backend action identity 执行入口。 */
  function Probe(): ReactElement {
    captured = useWorkflowConversation(params)
    return createElement('div')
  }

  try {
    renderToStaticMarkup(createElement(Probe))
    assert.ok(captured)
    await captured.retryCurrentRecovery()
    assert.ok(lifecycleReads >= 1)
    assert.deepEqual(recoveryRequest, {
      action: 'execute',
      incidentId: 'incident-J14',
      actionId: 'action-J14'
    })
    assert.equal('sourceRunId' in (recoveryRequest || {}), false)
    assert.equal('targetNode' in (recoveryRequest || {}), false)
    assert.equal('currentNode' in (recoveryRequest || {}), false)
    assert.equal('phase' in (recoveryRequest || {}), false)
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: originalWindow
    })
  }
})

test('Recovery Retry refreshes an empty projection without sending a mutation', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const activeSession = buildSessionIdentity()
  const application = {
    id: APPLICATION_ID,
    appName: 'Recovery empty projection application',
    workspaceRoot: WORKSPACE_ROOT,
    source: 'existing-workspace'
  } as unknown as ApplicationConfig
  const lifecycle = buildIdleLifecycle()
  lifecycle.extensions = {
    ...lifecycle.extensions,
    executionRecovery: {
      schemaVersion: 'execution-recovery.v1',
      generatedAt: '2026-09-11T00:00:03.000Z',
      candidates: []
    }
  }
  let lifecycleReads = 0
  let mutationRequests = 0
  let captured: ReturnType<typeof useWorkflowConversation> | undefined

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { xcodeAgent: { agentBaseUrl: 'http://agent.test' } }
  })
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
    if (String(input).endsWith('/application-lifecycle/run')) {
      lifecycleReads += 1
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
    }
    mutationRequests += 1
    return sseErrorResponse(request.threadId, request.runId)
  }

  const params = buildRuntimeParams({
    activeSession,
    application,
    applicationLifecycle: buildRecoveryLifecycle('incident-A', 'action-A'),
    agUiSessionsRef: { current: {} as Record<string, AgUiChatSession> },
    acquireSessionExecution: () => undefined,
    releaseSessionExecution: () => undefined,
    onApplicationLifecycleChange: () => undefined
  })

  /** 捕获真实 Hook 的只读刷新入口。 */
  function Probe(): ReactElement {
    captured = useWorkflowConversation(params)
    return createElement('div')
  }

  try {
    renderToStaticMarkup(createElement(Probe))
    assert.ok(captured)
    assert.equal(await captured.retryCurrentRecovery(), false)
    assert.ok(lifecycleReads >= 1)
    assert.equal(mutationRequests, 0)
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: originalWindow
    })
  }
})

test('stale workspace ownership allows Recovery GET but blocks mutation after refresh', async () => {
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const activeSession = buildSessionIdentity()
  const application = {
    id: APPLICATION_ID,
    appName: 'Recovery stale ownership application',
    workspaceRoot: WORKSPACE_ROOT,
    source: 'existing-workspace'
  } as unknown as ApplicationConfig
  const lifecycle = buildRecoveryLifecycle('incident-A', 'action-A')
  lifecycle.activeExecutions = {
    'run-other-owner': {
      scope: 'page',
      targetId: 'page-other',
      threadId: 'thread-other',
      runId: 'run-other-owner',
      ownerSessionId: 'session-other',
      phase: 'prepare_build_tasks',
      status: 'running',
      startedAt: '2026-09-11T00:00:00.000Z',
      updatedAt: '2026-09-11T00:00:03.000Z'
    }
  } as ApplicationLifecycle['activeExecutions']
  let lifecycleReads = 0
  let mutationRequests = 0
  let ownershipChecks = 0
  let captured: ReturnType<typeof useWorkflowConversation> | undefined

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { xcodeAgent: { agentBaseUrl: 'http://agent.test' } }
  })
  globalThis.fetch = async (input, init) => {
    const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
    if (String(input).endsWith('/application-lifecycle/run')) {
      lifecycleReads += 1
      return sseResponse(request.threadId, request.runId, { applicationLifecycle: lifecycle })
    }
    mutationRequests += 1
    return sseErrorResponse(request.threadId, request.runId)
  }

  const params = {
    ...buildRuntimeParams({
      activeSession,
      application,
      applicationLifecycle: lifecycle,
      agUiSessionsRef: { current: {} as Record<string, AgUiChatSession> },
      acquireSessionExecution: () => undefined,
      releaseSessionExecution: () => undefined,
      onApplicationLifecycleChange: () => undefined
    }),
    applicationMutationReadonly: true,
    recoveryMutationReadonlyForLifecycle: (fresh: ApplicationLifecycle): boolean => {
      ownershipChecks += 1
      assert.equal(fresh.extensions?.executionRecovery?.candidates?.[0]?.sourceRunId, 'run-A')
      return applicationMutationReadonlyForSession(
        resolveApplicationMutationOwnership(fresh, [], [], {
          applicationId: APPLICATION_ID,
          workspaceRoot: WORKSPACE_ROOT
        }),
        activeSession
      )
    }
  }

  /** 捕获带 stale owner 的真实 Hook 重试入口。 */
  function Probe(): ReactElement {
    captured = useWorkflowConversation(params)
    return createElement('div')
  }

  try {
    renderToStaticMarkup(createElement(Probe))
    assert.ok(captured)
    assert.equal(await captured.retryCurrentRecovery(), false)
    assert.ok(lifecycleReads >= 1)
    assert.equal(ownershipChecks, 1)
    assert.equal(mutationRequests, 0)
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: originalWindow
    })
  }
})

/** 底部恢复投影错误的同步仅走 Attach/Get；读取失败及成功都不直接执行旧动作。 */
test('恢复投影读取失败重试只同步状态，不执行旧候选或其他节点', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  try {
    const identity = buildSessionIdentity()
    const lifecycle = buildRecoveryLifecycle('incident-read', 'action-read')
    let runtime: ReturnType<typeof useWorkflowConversation> | undefined
    let failed = true
    const actions: string[] = []
    const params = buildRuntimeParams({ activeSession: identity,
      application: { id: APPLICATION_ID, workspaceRoot: WORKSPACE_ROOT } as ApplicationConfig,
      applicationLifecycle: lifecycle, agUiSessionsRef: { current: {} }, acquireSessionExecution: () => undefined,
      releaseSessionExecution: () => undefined, onApplicationLifecycleChange: () => undefined })
    /** 捕获实际会话编排供只读同步验证。 */
    function Probe(): ReactElement { runtime = useWorkflowConversation(params); return createElement('div') }
    globalThis.fetch = async (input, init) => {
      assert.ok(String(input).endsWith('/application-lifecycle/run'), '投影同步不能调用恢复执行或业务节点')
      const body = JSON.parse(String(init?.body))
      actions.push(body.forwardedProps.applicationLifecycle.action)
      const fresh = buildRecoveryLifecycle('incident-fresh', 'action-fresh')
      if (failed) fresh.extensions.executionRecovery!.error = { code: 'RECOVERY_PROJECTION_READ_FAILED', message: '读取失败' }
      return sseResponse(body.threadId, body.runId, { applicationLifecycle: fresh })
    }
    renderToStaticMarkup(createElement(Probe))
    assert.equal(await runtime!.refreshExecutionRecoveryLifecycle(), false)
    failed = false
    assert.equal(await runtime!.refreshExecutionRecoveryLifecycle(), true)
    assert.deepEqual(actions, ['workspace_attach', 'workspace_attach', 'workspace_attach', 'workspace_attach'])
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
  }
})

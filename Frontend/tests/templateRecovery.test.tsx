import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement, Fragment } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { message } from 'antd'
import { useApplicationTemplateGeneration } from '../src/renderer/src/hooks/useApplicationTemplateGeneration'
import { reduceApplicationPlanningCurrentState, type ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import { failConnectionRequest, initialConnectionState } from '../src/renderer/src/service/connectionState'
import { workspaceRecoveryAttachments } from '../src/renderer/src/service/workspaceRecoveryAttachments'
import TemplatePreparingCard from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/TemplatePreparingCard'
import RecoverySurface from '../src/renderer/src/components/AiChatPanel/recoverySurface'
import { readApplicationPlanningAuthoritativeSnapshot } from '../src/renderer/src/service/applicationPlanningRecovery'
import { UncommittedChangesProvider } from '../src/renderer/src/context/UncommittedChangesContext'

/** 构造已确认正式规划后的模板失败现场，不制造新的 Graph 运行。 */
function currentTemplate(): ApplicationPlanningCurrentState {
  return {
    application: { id: 'template-test', appName: 'test', workspaceRoot: '/tmp/template-recovery-test' } as ApplicationPlanningCurrentState['application'],
    threadId: 'template-thread', transportState: 'idle', connection: initialConnectionState(true),
    workflow: { runId: 'template-run', threadId: 'template-thread', events: [], summary: { status: 'failed', phase: 'template_preparation' }, state: { workflow_scope: 'application_planning', phase: 'template_preparation', status: 'failed', template_bootstrap: { status: 'failed', error: '模板物化失败' } } },
    lifecycle: {
      application: { id: 'template-test', name: 'test' }, revision: 2, updatedAt: '2026-10-06T00:00:00Z',
      initialization: {},
      activeExecutions: {}, extensions: {}
    }
  }
}

/** 返回标准 AG-UI 生命周期事件流，测试经过真实客户端解析。 */
function lifecycleResponse(request: Record<string, any>, lifecycle: ApplicationPlanningCurrentState['lifecycle'], failed = false): Response {
  const payload = { schemaVersion: 1, runId: request.runId, threadId: request.threadId, status: failed ? 'failed' : 'completed', lifecycle,
    workspaceAttach: { workspaceReconciled: true, sessionDeferred: false },
    ...(failed ? { error: { type: 'BootstrapFailure', message: '模板物化失败' } } : {}) }
  const frames = [
    { type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId },
    { type: 'CUSTOM', name: 'application-lifecycle', value: payload },
    { type: 'STATE_SNAPSHOT', snapshot: { applicationLifecycle: payload } },
    { type: 'RUN_FINISHED', runId: request.runId, threadId: request.threadId }
  ]
  return new Response(frames.map(frame => `data: ${JSON.stringify(frame)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } })
}

test('模板任务失败事件保留断线状态，不改变规划及恢复事实', () => {
  const current = currentTemplate()
  current.connection = failConnectionRequest(current.connection, 1, 'Backend 不可达')
  const next = reduceApplicationPlanningCurrentState(current, { type: 'template_generation_failed',
    applicationId: current.application.id, threadId: current.threadId, error: '模板初始化失败' })
  assert.equal(next.connection.status, 'unavailable')
  assert.equal(next.lifecycle, current.lifecycle)
  assert.equal(next.workflow, current.workflow)
  assert.equal(next.recovery, current.recovery)
  const wrongThread = reduceApplicationPlanningCurrentState(current, { type: 'template_generation_failed',
    applicationId: current.application.id, threadId: 'old-thread', error: '旧错误', connectionError: '旧断线' })
  assert.equal(wrongThread, current)
})

test('模板重试与停止回执只使用对应 Thread 的状态，失败恢复仍保留原入口', async () => {
  const savedFetch = globalThis.fetch
  const savedWindow = globalThis.window
  const savedError = message.error
  message.error = (() => undefined) as typeof message.error
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { devAgentStudio: { agentBaseUrl: 'http://agent.test' } } })
  try {
    for (const scenario of ['business', 'transport', 'switched', 'stopped']) {
      let current = currentTemplate()
      const originalMetadata = current.lifecycle
      const actions: string[] = []
      globalThis.fetch = async (url, init) => {
        const request = JSON.parse(String(init?.body))
        if (String(url).endsWith('/application-page-planning/run')) {
          actions.push('checkpoint')
          const workflow = { schemaVersion: 1, status: 'completed', runId: 'template-run', threadId: 'template-thread', events: [],
            summary: { status: 'failed', phase: 'template_preparation' }, state: { workflow_scope: 'application_planning',
              phase: 'template_preparation', status: 'failed', template_bootstrap: { status: 'failed', error: '模板物化失败' },
              applicationPlanningRecovery: { schemaVersion: 'application-planning-recovery.v1', classification: 'ready_to_continue',
                threadId: 'template-thread', canContinue: true, userActionRequired: false, inputCommitted: true,
                reasonCode: 'PLANNING_CHECKPOINT', message: '生成已停止' } } }
          return new Response([
            { type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId },
            { type: 'CUSTOM', name: 'workflow-run', value: workflow },
            { type: 'RUN_FINISHED', runId: request.runId, threadId: request.threadId }
          ].map(frame => `data: ${JSON.stringify(frame)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } })
        }
        actions.push(request.forwardedProps.applicationLifecycle.action)
        if (scenario === 'transport') throw new TypeError('Failed to fetch')
        if (scenario === 'switched') current = { ...current, application: { ...current.application, workspaceRoot: '/tmp/clone' } }
        if (scenario === 'stopped') {
          current = reduceApplicationPlanningCurrentState(current, { type: 'planning_end_started', applicationId: current.application.id, threadId: current.threadId })
          current = { ...current, endRequested: false }
        }
        return lifecycleResponse(request, originalMetadata, true)
      }
      let controller!: ReturnType<typeof useApplicationTemplateGeneration>
      /** 调用真实 Hook、官方 AG-UI 客户端和原 reducer，后端只替换传输边界。 */
      function Probe() {
        controller = useApplicationTemplateGeneration({ getPlanningState: () => current,
          dispatchPlanningEvent: event => { current = reduceApplicationPlanningCurrentState(current, event) },
          hidePlanning: () => { throw new Error('失败不能导航') }, getVisiblePlanningId: () => current.application.id,
          onOpenWorkbench: () => { throw new Error('失败不能进入工作台') } })
        return createElement('div')
      }
      renderToStaticMarkup(createElement(Probe))
      assert.equal(await controller.retryApplicationTemplateFiles(current), false)
      assert.equal(actions[0], 'retry_bootstrap_template_generation')
      assert.equal(actions.includes('workspace_attach'), false)
      assert.equal(current.lifecycle, originalMetadata)
      if (scenario === 'business' || scenario === 'transport') {
        assert.equal(current.workflow?.state?.template_bootstrap?.error, '模板物化失败')
        assert.ok(current.error)
      } else assert.equal(current.error, undefined)
    }
  } finally {
    globalThis.fetch = savedFetch
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    message.error = savedError
  }
})

test('模板更新完成后沿原成功流程保存并打开工作台，不再次启动 Bootstrap', async () => {
  const savedWindow = globalThis.window
  const savedFetch = globalThis.fetch
  const savedSuccess = message.success
  let current = currentTemplate()
  current = { ...current, application: { ...current.application, datasource: { type: 'database' } },
    workflow: { runId: 'reconciled', threadId: current.threadId, events: [], summary: { status: 'completed', phase: 'template_reconcile' }, state: { workflow_scope: 'application_planning', phase: 'template_reconcile', status: 'completed' } } }
  let writes = 0
  let opens = 0
  let hides = 0
  const schema = { appName: 'test', appIcon: 'AppstoreOutlined', auth: { enable: false },
    authorization: { enabled: false }, theme: { primaryColor: '#722ed1' }, configRevision: 1 }
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    localStorage: { setItem: () => undefined }, dispatchEvent: () => true,
    devAgentStudio: {
      applications: { load: async () => ({ applications: [] }), save: async () => undefined },
      workspace: {
        readApplication: async () => ({ application: schema }),
        writeApplication: async () => { writes++; return { application: schema } }
      }
    }
  } })
  globalThis.fetch = async () => { throw new Error('模板已完成，不得再次调用模板接口') }
  message.success = (() => undefined) as typeof message.success
  try {
    let controller!: ReturnType<typeof useApplicationTemplateGeneration>
    /** 运行生产 Hook 的成功收尾，验证不会重新请求模板服务。 */
    function Probe() {
      controller = useApplicationTemplateGeneration({
        getPlanningState: () => current,
        dispatchPlanningEvent: event => { current = reduceApplicationPlanningCurrentState(current, event) },
        hidePlanning: () => { hides++ }, getVisiblePlanningId: () => current.application.id,
        onOpenWorkbench: () => { opens++ }
      })
      return createElement('div')
    }
    renderToStaticMarkup(createElement(Probe))
    assert.equal(await controller.generateApplicationTemplateFiles(current), true)
    assert.equal(writes, 1)
    assert.equal(opens, 1)
    assert.equal(hides, 1)
  } finally {
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    globalThis.fetch = savedFetch
    message.success = savedSuccess
  }
})

test('模板重试完成及冷打开都只显示原进入开发卡片，完成帧不继承旧中断', async () => {
  const savedWindow = globalThis.window
  const savedFetch = globalThis.fetch
  const savedSuccess = message.success
  let current = currentTemplate()
  current.application = { ...current.application, datasource: { type: 'database' }, branchName: 'v1_0', branches: [] }
  current.recovery = {
    schemaVersion: 'application-planning-recovery.v1', classification: 'ready_to_continue',
    sourceRunId: current.workflow!.runId, threadId: current.threadId, canContinue: true,
    userActionRequired: false, inputCommitted: false, reasonCode: 'PLANNING_CHECKPOINT', message: '生成已停止',
    recoveryActionPlan: {
      schemaVersion: 'recovery-action-plan.v1', incidentId: 'planning:template-thread',
      sourceRunId: current.workflow!.runId, threadId: current.threadId, executionKind: 'application_planning',
      status: 'recoverable', reasonCode: 'PLANNING_NODE_CONTINUE', message: '生成已停止',
      primaryAction: { actionId: 'continue-planning', kind: 'retry_business_node',
        targetNode: 'template_preparation', label: '继续生成', description: '继续模板准备', requiresConfirmation: false },
      alternateActions: []
    }
  }
  const stopped = current
  const completedRecovery = { ...current.recovery, classification: 'completed' as const,
    canContinue: false, message: '当前规划已经完成。', recoveryActionPlan: null }
  // 模板任务沿用同一 Thread 和 Run，完成事实必须独立更新恢复状态。
  const completed = { ...current.workflow!, summary: { status: 'completed', phase: 'completed' },
    state: { workflow_scope: 'application_planning', phase: 'completed', planning_node: 'completed', status: 'completed',
      template_bootstrap: { status: 'completed', error: '' }, applicationPlanningRecovery: completedRecovery } }
  let persistedBranch = ''
  const schema = { branchName: 'v1_34', branches: [], appName: 'test', appIcon: 'AppstoreOutlined', auth: { enable: false },
    authorization: { enabled: false }, theme: { primaryColor: '#722ed1' }, configRevision: 1 }
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    localStorage: { setItem: () => undefined }, dispatchEvent: () => true,
    devAgentStudio: { agentBaseUrl: 'http://agent.test',
      applications: { load: async () => ({ applications: [] }), save: async () => undefined },
      workspace: { readApplication: async () => ({ application: schema }),
        writeApplication: async ({ application }: { application: typeof schema }) => {
          persistedBranch = application.branchName
          return { application }
        } }
    }
  } })
  const actions: string[] = []
  globalThis.fetch = async (url, init) => {
    const request = JSON.parse(String(init?.body))
    if (!String(url).endsWith('/application-page-planning/run')) {
      actions.push(request.forwardedProps.applicationLifecycle.action)
      return lifecycleResponse(request, current.lifecycle)
    }
    actions.push('checkpoint')
    return new Response([
      { type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId },
      { type: 'CUSTOM', name: 'workflow-run', value: { schemaVersion: 1, status: 'completed', ...completed } },
      { type: 'RUN_FINISHED', runId: request.runId, threadId: request.threadId }
    ].map(frame => `data: ${JSON.stringify(frame)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } })
  }
  message.success = (() => undefined) as typeof message.success
  let enteredDevelopment = 0
  /** 并列渲染生产卡片，验证原入口存在且没有多余中断或继续入口。 */
  const renderCards = (state: ApplicationPlanningCurrentState): string => renderToStaticMarkup(
    createElement(UncommittedChangesProvider, { workspaceRoot: '', children: createElement(Fragment, null,
      createElement(TemplatePreparingCard, { workflow: state.workflow, onEnterDevelopment: () => { enteredDevelopment++ } }),
      createElement(RecoverySurface, { isApplicationPlanningPhase: true, planningState: state,
        recoveryRunning: false, onExecuteRecoveryAction: () => undefined })) })
  )
  try {
    assert.match(renderCards(stopped), /执行已中断/)
    let controller!: ReturnType<typeof useApplicationTemplateGeneration>
    /** 用真实模板 Hook、AG-UI 客户端和 reducer 完成成功收尾。 */
    function Probe() {
      controller = useApplicationTemplateGeneration({ getPlanningState: () => current,
        dispatchPlanningEvent: event => { current = reduceApplicationPlanningCurrentState(current, event) },
        hidePlanning: () => undefined, getVisiblePlanningId: () => current.application.id,
        onOpenWorkbench: () => undefined })
      return createElement('div')
    }
    renderToStaticMarkup(createElement(Probe))
    assert.equal(await controller.retryApplicationTemplateFiles(current), true)
    assert.deepEqual(actions, ['retry_bootstrap_template_generation', 'checkpoint'])
    assert.equal(current.recovery?.classification, 'completed')
    assert.equal(persistedBranch, 'v1_34')
    assert.equal(current.application.branchName, 'v1_34')
    assert.equal(current.lifecycle, stopped.lifecycle)
    // 冷打开通过原只读接口读取同一完成现场，不启动模板或 Graph 任务。
    const snapshot = await readApplicationPlanningAuthoritativeSnapshot(current.application, current.threadId)
    const reopened = reduceApplicationPlanningCurrentState(stopped, { type: 'reconcile_received',
      applicationId: current.application.id, threadId: current.threadId, workflow: snapshot!.workflow,
      recovery: snapshot!.recovery, requestGeneration: 0 })
    // 实时完成帧未携带恢复投影时，也不允许旧的继续入口遗留。
    const { applicationPlanningRecovery: _projection, ...state } = completed.state
    const streamed = reduceApplicationPlanningCurrentState(stopped, { type: 'workflow_received',
      applicationId: current.application.id, threadId: current.threadId, workflow: { ...completed, state } })
    for (const finished of [current, reopened, streamed]) {
      const html = renderCards(finished)
      assert.match(html, /应用模板已就绪/)
      assert.equal((html.match(/进入开发阶段/g) || []).length, 1)
      assert.doesNotMatch(html, /执行已中断|已停止任务|继续生成/)
    }
    assert.equal(enteredDevelopment, 0)
  } finally {
    Object.defineProperty(globalThis, 'window', { configurable: true, value: savedWindow })
    globalThis.fetch = savedFetch
    message.success = savedSuccess
  }
})

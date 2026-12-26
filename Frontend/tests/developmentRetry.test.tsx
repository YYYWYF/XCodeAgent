import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { renderToStaticMarkup } from 'react-dom/server'
import { useDevelopmentRetry } from '../src/renderer/src/components/AiChatPanel/hooks/useDevelopmentRetry'
import PageArtifactTasks from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactTasks'
import { PageTaskFailureCard } from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageTaskFailurePopover'
import { AgUiChatSession, AgUiRunError, type SendWorkflowMessageOptions } from '../src/renderer/src/service/agUiAgent'
import type { PageDevelopmentRequest } from '../src/renderer/src/service/pageArtifacts'
import type { ApplicationConfig, WorkflowRunPayload } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'

test('计划确认成功即通知关闭，开发继续运行；拒绝确认或其他动作不关闭', async () => {
  const restore = installRendererDom()
  const original = AgUiChatSession.prototype.sendMessage
  let controller!: ReturnType<typeof useDevelopmentRetry>
  let mounted: ReactTestRenderer | undefined
  let receive!: NonNullable<SendWorkflowMessageOptions['onWorkflow']>
  let finish!: () => void
  let closed = 0
  const tracked = new Set<string>()
  Object.assign(window, { devAgentStudio: { sessions: {
    /** 记录实际提交前已登记的无会话开发线程。 */
    trackDevelopmentThread: async ({ threadId }: { threadId: string }) => { tracked.add(threadId) }
  } } })
  // Build 首帧的摘要可能尚未带入正式计划，开始事件已证明确定性确认通过。
  const workflow: WorkflowRunPayload = { runId: 'new-run', threadId: 'new-thread',
    events: [{ type: 'workflow.node.started', nodeName: 'build', status: 'running' }], summary: {} }
  AgUiChatSession.prototype.sendMessage = async function (_message, options) {
    assert.ok(tracked.has(this.threadId))
    receive = options.onWorkflow!
    await new Promise<void>((resolve) => { finish = resolve })
    return { threadId: this.threadId, runId: 'new-run', answer: '', toolCalls: [], processSteps: [] }
  }
  /** 挂载真实开发 Hook，控制服务端回执与流结束的先后顺序。 */
  function Harness() {
    controller = useDevelopmentRetry({ workspaceRoot: '/workspace' } as ApplicationConfig, 'frontend', () => undefined)
    return null
  }
  try {
    await act(async () => { mounted = create(createElement(Harness)) })
    for (const target of [{ pageId: 'orders' }, { apiContractId: 'sales', endpointId: 'list' }]) {
      const before = closed
      let result!: Promise<boolean>
      await act(async () => { result = controller.retry({ ...target, action: 'confirm',
        planningRunId: 'plan', draftDigest: 'digest' }, '订单', undefined, () => { closed += 1 }) })
      assert.equal(closed, before, '发送确认请求本身不代表确认成功')
      assert.equal(controller.state?.stage, 'planning')
      assert.equal(controller.state?.planConfirmation, 'pending')
      await act(async () => {
        receive({ ...workflow, events: [], summary: { phase: 'build', status: 'running' } })
      })
      assert.equal(controller.state?.stage, 'planning', '入口摘要不能提前切换到开发')
      assert.equal(closed, before)
      await act(async () => {
        receive({ ...workflow, events: [], summary: { phase: 'build', status: 'failed' } })
        receive({ ...workflow, events: [], summary: { phase: 'prepare_build_tasks', status: 'requires_user_input',
          buildTaskPlanPersisted: true } })
      })
      assert.equal(closed, before, '失败和仍待确认的状态不能关闭计划')
      assert.equal(controller.state?.stage, 'planning')
      assert.equal(controller.state?.planConfirmation, 'pending')
      await act(async () => { receive(workflow); receive(workflow) })
      assert.equal(closed, before + 1)
      assert.equal(controller.state?.running, true, '关闭计划后开发流仍在运行')
      assert.equal(controller.state?.stage, 'build')
      assert.equal(controller.state?.planConfirmation, 'confirmed')
      await act(async () => {
        receive({ ...workflow, events: [], summary: { phase: 'unit_test', status: 'running' } })
      })
      assert.equal(controller.state?.stage, 'unit_test', '确认回执不阻碍后续真实阶段推进')
      await act(async () => { finish(); await result })
      assert.equal(closed, before + 1, '流收尾不重复关闭标签')
    }
    let result!: Promise<boolean>
    await act(async () => { result = controller.retry({ pageId: 'orders', action: 'regenerate' },
      '订单', undefined, () => { closed += 1 }) })
    await act(async () => { receive(workflow); finish(); await result })
    assert.equal(closed, 2, '重新生成不会触发确认成功回调')
    await act(async () => { result = controller.retry({ pageId: 'orders', action: 'revise',
      revisionInstruction: '补充异常状态', planningRunId: 'plan', draftDigest: 'digest' },
      '订单', undefined, () => { closed += 1 }) })
    assert.equal(controller.state?.stage, 'planning')
    await act(async () => { finish(); await result })
    assert.equal(closed, 2, '调整完成后继续等待用户确认')
  } finally {
    finish?.()
    await act(async () => mounted?.unmount())
    AgUiChatSession.prototype.sendMessage = original
    restore()
  }
})

test('没有聊天会话也能提交任务重试，运行状态保留在工作台内存并阻止重复提交', async () => {
  const restore = installRendererDom()
  const original = AgUiChatSession.prototype.sendMessage
  const requests: SendWorkflowMessageOptions[] = []
  let finish!: () => void
  const pending = new Promise<void>((resolve) => { finish = resolve })
  let controller!: ReturnType<typeof useDevelopmentRetry>
  let mounted: ReactTestRenderer | undefined
  AgUiChatSession.prototype.sendMessage = async function (_message, options) {
    requests.push(options)
    await pending
    return { threadId: this.threadId, runId: 'new-run', answer: '', toolCalls: [], processSteps: [] }
  }
  /** 挂载真实 Hook，执行请求不安装任何聊天服务或消息存储。 */
  function Harness() {
    controller = useDevelopmentRetry({ workspaceRoot: '/workspace' } as ApplicationConfig, 'frontend', () => undefined)
    return null
  }
  const request: PageDevelopmentRequest = { pageId: 'orders', action: 'retry_task',
    taskId: 'orders.ui', sourceRunId: 'old-run', retryAdvice: '先核对可选字段' }
  try {
    await act(async () => { mounted = create(createElement(Harness)) })
    let result!: Promise<boolean>
    await act(async () => { result = controller.retry(request, '订单') })
    assert.equal(controller.state?.running, true)
    await assert.rejects(controller.retry({ pageId: 'other', action: 'continue_build' }, '其他'), /正在执行/)
    assert.equal(requests.length, 1)
    assert.equal(requests[0].sessionId, undefined)
    assert.equal(requests[0].resumeReference, undefined)
    assert.deepEqual(requests[0].pageDevelopment, request)
    await act(async () => { finish(); assert.equal(await result, true) })
    assert.equal(controller.state?.running, false)
  } finally {
    if (mounted) await act(async () => { mounted?.unmount() })
    AgUiChatSession.prototype.sendMessage = original
    restore()
  }
})

test('独立开发停止先等待原流收口，再发送原 End 合同且阻止重复点击', async () => {
  const restore = installRendererDom()
  const originalSend = AgUiChatSession.prototype.sendMessage
  const originalStop = AgUiChatSession.prototype.stop
  const calls: string[] = []
  let finish!: () => void
  const pending = new Promise<void>((resolve) => { finish = resolve })
  let controller!: ReturnType<typeof useDevelopmentRetry>
  let mounted: ReactTestRenderer | undefined
  AgUiChatSession.prototype.sendMessage = async function (_message, options) {
    calls.push(options.planControlAction || 'build')
    if (!options.planControlAction) await pending
    else {
      assert.equal(options.planControlAction, 'end')
      assert.equal(options.planControlRunId, 'exact-build-run')
      assert.equal(options.sessionId, undefined)
    }
    return { threadId: this.threadId, runId: 'control-run', answer: '', toolCalls: [], processSteps: [],
      workflow: options.planControlAction ? { runId: 'control-run', threadId: this.threadId,
        events: [], summary: { status: 'completed', phase: 'plan_control' } } : undefined }
  }
  AgUiChatSession.prototype.stop = async function () { calls.push('stop'); finish() }
  /** 挂载真实独立开发入口，不需要任何聊天会话或持久化服务。 */
  function Harness() {
    controller = useDevelopmentRetry({ workspaceRoot: '/workspace' } as ApplicationConfig, 'frontend', () => undefined)
    return null
  }
  try {
    await act(async () => { mounted = create(createElement(Harness)) })
    let running!: Promise<boolean>
    await act(async () => { running = controller.retry({ pageId: 'orders', action: 'continue_build' }, '订单') })
    await act(async () => {
      const stopping = controller.stop('exact-build-run')
      assert.equal(await controller.stop('exact-build-run'), false)
      assert.equal(await stopping, true)
      await running
    })
    assert.deepEqual(calls, ['build', 'stop', 'end'])
    assert.equal(controller.state?.running, false)
    assert.equal(controller.state?.stopping, false)
  } finally {
    finish()
    await act(async () => mounted?.unmount())
    AgUiChatSession.prototype.sendMessage = originalSend
    AgUiChatSession.prototype.stop = originalStop
    restore()
  }
})

test('任务失败原因仅作悬停提示，重试入口属于对应行且保留不可重试任务的原因', () => {
  const task = { id: 'one', title: '订单页面', description: '', owner: '', unitId: '', scope: 'page' as const,
    status: 'failed', failureReason: '模型连接断开', retryable: true, updatedAt: '', dependencies: [] }
  const html = renderToStaticMarkup(createElement(PageArtifactTasks, {
    overview: { issues: {}, tasks: [task, { ...task, id: 'two', title: '依赖接口', retryable: false }] },
    onReload: () => undefined, onRetry: async () => true
  }))
  assert.match(html, /订单页面[\s\S]*?aria-label="失败，查看原因与处理建议"[\s\S]*?重试任务：订单页面/)
  assert.equal((html.match(/aria-label="失败，查看原因与处理建议"/g) || []).length, 2)
  assert.equal((html.match(/aria-label="重试任务：/g) || []).length, 1)
  assert.match(html, /page-artifact-task-failure-summary[^>]*>模型连接断开/)
})

test('失败卡片精简原因和下一步，完整错误默认折叠且不重复建议', () => {
  const task = {
      id: 'database', title: '数据库配置', description: '', owner: '', unitId: '', scope: 'endpoint',
      status: 'failed', failureReason: '数据源配置要求冲突', retryable: false,
      retryUnavailableReason: '任务要求与现有实现存在冲突，需要先修复。请根据失败原因处理问题，再点击上方“开发”重新发起。',
      updatedAt: '', dependencies: []
  } as const
  const props = { task: { ...task, dependencies: [] },
    flow: { stage: 'build', status: 'invalid_plan', action: 'redevelop' } as const, hasRetryAction: false }
  const html = renderToStaticMarkup(createElement(PageTaskFailureCard, props))
  assert.match(html, /暂不可重试/)
  assert.match(html, /<li>任务要求与现有实现存在冲突，需要先修复<\/li>/)
  assert.match(html, /<li>当前任务计划已变化<\/li>/)
  assert.match(html, /下一步[\s\S]*处理错误后[\s\S]*重新生成并确认任务/)
  assert.match(html, /<details[^>]*>[\s\S]*查看错误详情[\s\S]*数据源配置要求冲突/)
  assert.doesNotMatch(html, /<details[^>]*\bopen[=> ]/)
  assert.doesNotMatch(html, /请根据失败原因处理问题/)
  const row = renderToStaticMarkup(createElement(PageArtifactTasks, {
    overview: { issues: {}, flow: props.flow, tasks: [props.task] }, onReload: () => undefined
  }))
  assert.match(row, /tabindex="0"/)
  assert.doesNotMatch(row, /aria-label="重试任务：/)
})

test('可重试卡片不把冗长错误展开到摘要，确认门仍有明确的下一步', () => {
  const task = { id: 'one', title: '任务', description: '', owner: '', unitId: '', scope: 'page' as const,
    status: 'failed', failureReason: '很长的技术错误'.repeat(40), retryable: true, updatedAt: '', dependencies: [] }
  const html = renderToStaticMarkup(createElement(PageTaskFailureCard, { task, hasRetryAction: true }))
  assert.match(html, /可重试/)
  assert.match(html, /任务未能完成，可以再次尝试/)
  assert.match(html, /点击任务旁的“重试”/)
  assert.doesNotMatch(html.slice(0, html.indexOf('<details')), /很长的技术错误/)
  const waiting = renderToStaticMarkup(createElement(PageTaskFailureCard, { task, hasRetryAction: false,
    flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' } }))
  assert.match(waiting, /当前任务计划尚待确认/)
  assert.match(waiting, /先确认任务计划，再继续开发/)
})

test('生成、继续生成和计划确认都新建独立请求，不携带原会话或 checkpoint 续接凭据', async () => {
  const restore = installRendererDom()
  const original = AgUiChatSession.prototype.sendMessage
  const requests: Array<{ threadId: string; options: SendWorkflowMessageOptions }> = []
  let controller!: ReturnType<typeof useDevelopmentRetry>
  let mounted: ReactTestRenderer | undefined
  AgUiChatSession.prototype.sendMessage = async function (_message, options) {
    requests.push({ threadId: this.threadId, options })
    return { threadId: this.threadId, runId: 'new-run', answer: '', toolCalls: [], processSteps: [] }
  }
  /** 入口测试不安装任何聊天、会话或磁盘消息服务。 */
  function Harness() {
    controller = useDevelopmentRetry({ workspaceRoot: '/workspace' } as ApplicationConfig, 'frontend', () => undefined)
    return null
  }
  try {
    await act(async () => { mounted = create(createElement(Harness)) })
    const actions: PageDevelopmentRequest[] = [
      { pageId: 'orders', action: 'generate' }, { pageId: 'orders', action: 'continue_generation' },
      { pageId: 'orders', action: 'confirm', planningRunId: 'saved-plan', draftDigest: 'digest' },
      { apiContractId: 'orders', endpointId: 'list', action: 'continue_build' },
      { pageId: 'orders', action: 'unit_test', unitTestDecision: 'skip' }
    ]
    for (const request of actions) {
      await act(async () => { assert.equal(await controller.retry(request, '订单', 'planning'), true) })
    }
    assert.equal(new Set(requests.map((item) => item.threadId)).size, actions.length)
    assert.deepEqual(requests.map((item) => item.options.pageDevelopment), actions)
    for (const { options } of requests) {
      assert.equal(options.sessionId, undefined)
      assert.equal(options.resumeReference, undefined)
      assert.equal(options.resumeExecutionRunId, undefined)
    }
  } finally {
    await act(async () => mounted?.unmount())
    AgUiChatSession.prototype.sendMessage = original
    restore()
  }
})

test('独立请求把实际失败原因和步骤交回调用方，避免失败被布尔值和通用文案掩盖', async () => {
  const restore = installRendererDom()
  const original = AgUiChatSession.prototype.sendMessage
  let controller!: ReturnType<typeof useDevelopmentRetry>
  let mounted: ReactTestRenderer | undefined
  const failure = new AgUiRunError('任务 orders.ui 模型连接断开', { workflow: {
    runId: 'new-run', threadId: 'new-thread', events: [], summary: { status: 'failed', phase: 'build' }
  } })
  AgUiChatSession.prototype.sendMessage = async function () { throw failure }
  /** 挂载真实 Hook 验证失败后的锁释放和具体错误归属。 */
  function Harness() {
    controller = useDevelopmentRetry({ workspaceRoot: '/workspace' } as ApplicationConfig, 'frontend', () => undefined)
    return null
  }
  try {
    await act(async () => { mounted = create(createElement(Harness)) })
    await act(async () => {
      await assert.rejects(controller.retry({ pageId: 'orders', action: 'continue_build' }, '订单'),
        (error: unknown) => error === failure)
    })
    assert.equal(controller.state?.issue?.message, failure.message)
    assert.equal(controller.state?.issue?.stage, 'build')
    assert.equal(controller.state?.running, false)
    assert.equal(controller.state?.stage, 'build')
  } finally {
    await act(async () => mounted?.unmount())
    AgUiChatSession.prototype.sendMessage = original
    restore()
  }
})

test('任务重试丢失回执后，重新读取的成功成果会清除该行旧请求错误', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const task = { id: 'orders.ui', title: '订单页面', description: '', owner: '', unitId: '', scope: 'page' as const,
    status: 'failed', failureReason: '模型连接断开', retryable: true, updatedAt: '', dependencies: [] }
  const props = { overview: { issues: {}, tasks: [task] }, onReload: () => undefined,
    onRetry: async () => { throw new Error('旧请求未收到结束回执') } }
  try {
    await act(async () => { mounted = create(createElement(PageArtifactTasks, props)) })
    await act(async () => mounted!.root.findAllByProps({ 'aria-label': '重试任务：订单页面' })[0].props.onClick())
    await act(async () => mounted!.update(createElement(PageArtifactTasks, {
      ...props, overview: { issues: {}, tasks: [{ ...task, status: 'completed', failureReason: '', retryable: false }] }
    })))
    const result = JSON.stringify(mounted!.toJSON())
    assert.match(result, /已完成/)
    assert.doesNotMatch(result, /旧请求未收到结束回执|失败，查看原因|has-reason/)
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

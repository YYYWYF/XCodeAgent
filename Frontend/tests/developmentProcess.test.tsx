import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { installRendererDom } from './rendererDomHarness'
import { beginDevelopmentProcess, developmentProcessSnapshot, endDevelopmentProcess,
  receiveDevelopmentProcess, type DevelopmentProcessTarget } from '../src/renderer/src/service/developmentProcess'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import { AgUiChatSession } from '../src/renderer/src/service/agUiAgent'
import { normalizePersistentSessionMessage } from '../src/main/sessionMessageNormalization'

const target: DevelopmentProcessTarget = { workspaceRoot: '/workspace', type: 'page', targetId: 'orders' }

/** 构造当前协议现场，便于验证节点边界、身份和迟到帧的真实处理。 */
function frame(runId: string, nodeName = 'prepare_build_tasks', overrides: Record<string, unknown> = {}) {
  return { runId, nodeName, attempt: 1, status: 'running',
    scope: { type: 'page', targetId: 'orders' }, message: '正在生成订单任务', summary: '已生成 2 项候选任务',
    rows: [{ id: 'orders', title: '订单页面', status: 'generating', detail: '已生成 2 项候选任务' }], ...overrides }
}

test('仅真实请求可创建现场，待确认后清空且拒收迟到帧，下一轮重新开始', () => {
  const runId = 'process-boundary'
  receiveDevelopmentProcess(runId, frame(runId))
  assert.equal(developmentProcessSnapshot(target), undefined)
  beginDevelopmentProcess(runId, target.workspaceRoot)
  try {
    receiveDevelopmentProcess(runId, frame(runId))
    assert.equal(developmentProcessSnapshot(target)?.stage, 'planning')
    receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { status: 'cleared' }))
    receiveDevelopmentProcess(runId, frame(runId))
    assert.equal(developmentProcessSnapshot(target), undefined)
    receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { attempt: 2 }))
    assert.equal(developmentProcessSnapshot(target)?.attempt, 2)
    assert.equal(developmentProcessSnapshot(target)?.recent.length, 2)
    receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { attempt: 1, status: 'cleared' }))
    assert.equal(developmentProcessSnapshot(target)?.attempt, 2)
  } finally { endDevelopmentProcess(runId) }
  assert.equal(developmentProcessSnapshot(target), undefined)
})

test('工程和完整接口身份隔离，节点切换丢弃旧记录，旧运行收尾不会清掉新现场', () => {
  beginDevelopmentProcess('old', target.workspaceRoot)
  beginDevelopmentProcess('other-workspace', '/other')
  beginDevelopmentProcess('new', target.workspaceRoot)
  const endpoint: DevelopmentProcessTarget = { ...target, type: 'endpoint', apiContractId: 'orders-api', targetId: 'get' }
  try {
    receiveDevelopmentProcess('old', frame('old'))
    receiveDevelopmentProcess('other-workspace', frame('other-workspace'))
    assert.equal(developmentProcessSnapshot({ ...target, workspaceRoot: '/other' })?.runId, 'other-workspace')
    receiveDevelopmentProcess('new', frame('new', 'build', { message: '正在修改页面',
      scope: { type: 'endpoint', targetId: 'get', apiContractId: 'orders-api' } }))
    assert.equal(developmentProcessSnapshot(endpoint)?.stage, 'build')
    assert.equal(developmentProcessSnapshot({ ...endpoint, apiContractId: 'other-api' }), undefined)
    receiveDevelopmentProcess('new', frame('new', 'build'))
    receiveDevelopmentProcess('old', frame('old', 'build', { message: '旧请求迟到动作' }))
    assert.equal(developmentProcessSnapshot(endpoint), undefined)
    assert.equal(developmentProcessSnapshot(target)?.recent.length, 2)
    assert.equal(developmentProcessSnapshot(target)?.runId, 'new')
    endDevelopmentProcess('old')
    assert.equal(developmentProcessSnapshot(target)?.runId, 'new')
    for (let index = 0; index < 100; index++)
      receiveDevelopmentProcess('new', frame('new', 'build', { message: `实际动作 ${index}` }))
    assert.equal(developmentProcessSnapshot(target)?.recent.length, 60)
  } finally {
    for (const id of ['old', 'new', 'other-workspace']) endDevelopmentProcess(id)
  }
})

test('过程在五步条下实时显示，节点返回后卸载，确认操作仍保留', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const runId = 'render-process'
  beginDevelopmentProcess(runId, target.workspaceRoot)
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
      flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' },
      processTarget: target, onAction: () => undefined
    })) })
    await act(async () => receiveDevelopmentProcess(runId, frame(runId)))
    assert.match(JSON.stringify(mounted!.toJSON()), /正在生成订单任务/)
    assert.equal(mounted!.root.findByProps({ 'aria-label': '当前开发过程' }).type, 'section')
    assert.equal(mounted!.root.findAllByType('ol')[0].findAllByType('li').length, 5)
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, 'prepare_build_tasks', { status: 'cleared' })))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 0)
    assert.match(JSON.stringify(mounted!.toJSON()), /任务已生成，等待确认/)
  } finally {
    await act(async () => { endDevelopmentProcess(runId); mounted?.unmount() })
    restore()
  }
})

test('构建现场列全本轮任务，并按右侧规则区分前后端及保留独立状态', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const runId = 'render-build-groups'
  beginDevelopmentProcess(runId, target.workspaceRoot)
  try {
    receiveDevelopmentProcess(runId, frame(runId, 'build', { rows: [
      { id: 'client', title: '实现列表客户端', owner: 'frontend', status: 'running' },
      { id: 'page', title: '实现查询页面', unit_id: 'page:orders', status: 'pending' },
      { id: 'api', title: '实现查询接口', owner: 'data_source', status: 'already_satisfied' },
      { id: 'db', title: '准备数据库', unit_id: 'backend:database', status: 'failed' },
      { id: 'other', title: '补充说明', status: 'skipped' }
    ] }))
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
      flow: { stage: 'build', status: 'ready', action: 'continue_build' },
      processTarget: target, onAction: () => undefined
    })) })
    const process = mounted!.root.findByProps({ 'aria-label': '当前开发过程' })
    const groups = process.findAllByType('h4')
    assert.deepEqual(groups.map((heading) => heading.children[0]), ['前端任务', '后端任务', '其他任务'])
    const lists = process.findAllByType('ul')
    assert.deepEqual(lists.map((list) => list.findAllByType('li').length), [2, 2, 1])
    assert.deepEqual(lists.flatMap((list) => list.findAllByType('small').map((status) => status.children[0])),
      ['执行中', '待执行', '已满足', '失败', '已跳过'])
    await act(async () => receiveDevelopmentProcess(runId, frame(runId, 'build', { status: 'cleared' })))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 0)
  } finally {
    await act(async () => { endDevelopmentProcess(runId); mounted?.unmount() })
    restore()
  }
})

test('停止按钮仅在下方执行过程显示，携带当前 Run 并等待停止回执', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  let resolveStop!: (stopped: boolean) => void
  const calls: Array<string | undefined> = []
  const props = {
    flow: { stage: 'build', status: 'paused', action: 'continue_build' } as const,
    processTarget: target,
    onAction: () => undefined,
    onStop: (runId?: string) => {
      calls.push(runId)
      return new Promise<boolean>((resolve) => { resolveStop = resolve })
    }
  }
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, props)) })
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行/)
    await act(async () => mounted!.update(createElement(PageDevelopmentFlow, {
      ...props, runtime: { stage: 'build', runId: 'current-build' }
    })))
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行/)
    beginDevelopmentProcess('current-build', target.workspaceRoot)
    await act(async () => receiveDevelopmentProcess('current-build', frame('current-build', 'build')))
    assert.equal(mounted!.root.findAllByType('button').filter((item) =>
      String(item.props.className).includes('page-development-stop')).length, 1)
    assert.equal(mounted!.root.findAllByType('header')[0].findAllByType('button').length, 0)
    const button = mounted!.root.findAllByType('button').find((item) => String(item.props.className).includes('page-development-stop'))!
    assert.match(button.props.className, /ant-btn-text/)
    await act(async () => { button.props.onClick(); button.props.onClick() })
    assert.deepEqual(calls, ['current-build'])
    assert.equal(button.props.disabled, true)
    assert.match(JSON.stringify(mounted!.toJSON()), /正在停止/)
    await act(async () => resolveStop(false))
    assert.match(JSON.stringify(mounted!.toJSON()), /尚未确认任务停止/)
    assert.equal(button.props.disabled, false)
    await act(async () => button.props.onClick())
    await act(async () => {
      resolveStop(true)
      endDevelopmentProcess('current-build')
      mounted!.update(createElement(PageDevelopmentFlow, props))
    })
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /停止执行/)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /正在停止/)
  } finally {
    await act(async () => { endDevelopmentProcess('current-build'); mounted?.unmount() })
    restore()
  }
})

test('官方 SDK 将临时事件分流到内存，等待确认后不进入返回值或聊天保存', async () => {
  const restore = installRendererDom()
  const original = globalThis.fetch
  let sawLive = false
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body)) as { runId: string; threadId: string }
      const encoder = new TextEncoder()
      return new Response(new ReadableStream({
        async start(controller) {
          /** 按官方 AG-UI SSE 合同发送测试帧，并为 SDK 回调留出处理时序。 */
          const send = (event: unknown): void => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
          send({ type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId })
          send({ type: 'CUSTOM', name: 'development-process', value: frame(request.runId) })
          await new Promise((resolve) => setTimeout(resolve, 20))
          sawLive = developmentProcessSnapshot(target)?.runId === request.runId
          send({ type: 'CUSTOM', name: 'development-process', value: frame(request.runId, 'prepare_build_tasks', { status: 'cleared' }) })
          send({ type: 'RUN_FINISHED', runId: request.runId, threadId: request.threadId })
          controller.close()
        }
      }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    const result = await new AgUiChatSession('temporary-thread').sendMessage('生成任务', {
      workspaceRoot: target.workspaceRoot, editorMode: 'frontend', pageDevelopment: { pageId: 'orders', action: 'generate' }
    })
    assert.equal(sawLive, true)
    assert.equal(result.processSteps.length, 0)
    assert.doesNotMatch(JSON.stringify(result), /候选任务|正在生成订单任务/)
    assert.equal(developmentProcessSnapshot(target), undefined)
  } finally { globalThis.fetch = original; restore() }
})

test('保存任务结果时排除生成现场和工具活动，但保留任务状态', () => {
  const saved = normalizePersistentSessionMessage({ id: 1, role: 'assistant', content: '', processSteps: [
    { id: 'planning', kind: 'workflow', status: 'completed', nodeName: 'prepare_build_tasks',
      dagGeneration: { units: [{ id: 'unit', status: 'generating' }] } },
    { id: 'build', kind: 'workflow', status: 'completed', nodeName: 'build', buildExecutionSlice: {
      tasks: [{ id: 'task', status: 'completed', activeToolActivity: { message: 'temporary-file-operation' } }]
    } }
  ] })
  assert.doesNotMatch(JSON.stringify(saved), /dagGeneration|activeToolActivity|temporary-file-operation/)
  assert.match(JSON.stringify(saved), /completed/)
})

test('失败回执或提前断流都会清空 SDK 请求内的过程，不能依赖正常完成事件', async () => {
  const restore = installRendererDom()
  const original = globalThis.fetch
  try {
    for (const failedEvent of [true, false]) {
      let sawLive = false
      globalThis.fetch = async (_url, init) => {
        const request = JSON.parse(String(init?.body)) as { runId: string; threadId: string }
        const encoder = new TextEncoder()
        return new Response(new ReadableStream({
          async start(controller) {
            /** 保留一帧在途现场，然后分别模拟业务失败与没有完成标记的断流。 */
            const send = (event: unknown): void => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
            send({ type: 'RUN_STARTED', runId: request.runId, threadId: request.threadId })
            send({ type: 'CUSTOM', name: 'development-process', value: frame(request.runId, 'build') })
            await new Promise((resolve) => setTimeout(resolve, 20))
            sawLive = Boolean(developmentProcessSnapshot(target))
            if (failedEvent) send({ type: 'RUN_ERROR', message: '执行失败' })
            controller.close()
          }
        }), { headers: { 'Content-Type': 'text/event-stream' } })
      }
      await assert.rejects(new AgUiChatSession().sendMessage('开发', {
        workspaceRoot: target.workspaceRoot, editorMode: 'frontend',
        pageDevelopment: { pageId: 'orders', action: 'continue_build' }
      }))
      assert.equal(sawLive, true)
      assert.equal(developmentProcessSnapshot(target), undefined)
    }
  } finally { globalThis.fetch = original; restore() }
})

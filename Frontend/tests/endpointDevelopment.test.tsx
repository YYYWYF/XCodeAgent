import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { renderToStaticMarkup } from 'react-dom/server'
import { installRendererDom } from './rendererDomHarness'
import EndpointArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/EndpointArtifactOverview'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import PageTaskPlanPanel from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageTaskPlanPanel'
import { pageDevelopmentPresentation, pageUnitTestConfirmationWorkflow } from '../src/renderer/src/components/AiChatPanel/pageDevelopmentPresentation'
import { readEndpointArtifactOverview, type PageDevelopmentRequest } from '../src/renderer/src/service/pageArtifacts'
import { buildWorkflowForwardedProps } from '../src/renderer/src/service/agUiAgent'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'

const target = { apiContractId: 'articles', endpointId: 'list' }
const overview = {
  endpoint: { ...target, name: '查询文章', contractName: '文章', method: 'GET', path: '/api/articles', summary: '查询文章列表' },
  tasks: [], files: [], issues: {}, taskPlanAvailable: false,
  flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' } as const
}

/** 通过真实官方客户端读取标准 AG-UI 回执，同时记录请求的完整产物身份。 */
function mockStream(calls: unknown[], result: unknown = overview): typeof fetch {
  return async (url, init) => {
    const request = JSON.parse(String(init?.body)) as {
      threadId: string; runId: string; forwardedProps: Record<string, unknown>
    }
    calls.push(request.forwardedProps)
    const mapping = String(url).includes('endpoint-designs')
    const key = mapping ? 'endpointDesigns' : 'pageArtifact'
    const payload = mapping ? {
      schemaVersion: 1, threadId: request.threadId, runId: request.runId, status: 'completed',
      detail: { ...target, status: 'confirmed', design: {
        implementationDescription: '返回全部文章的编号和标题。', databaseOperation: 'select', requestMappings: [], responseMappings: []
      } }
    } : { status: 'completed', overview: result }
    const events = [
      { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
      { type: 'STATE_SNAPSHOT', snapshot: { [key]: payload } },
      { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { [key]: payload } }
    ]
    return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
      headers: { 'Content-Type': 'text/event-stream' }
    })
  }
}

test('接口概览使用页面五步流程，文案指向接口并保留显式确认', () => {
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    subject: '接口', flow: { stage: 'planning', status: 'needs_regeneration', action: 'regenerate' },
    onAction: () => undefined
  }))
  assert.equal((html.match(/<li /g) || []).length, 5)
  assert.match(html, /接口开发流程|拆解接口开发任务|接口要求已更新/)
  assert.match(html, /重新生成后仍需你确认/)
  assert.doesNotMatch(html, /页面/)
})

test('API 功能来自真实映射，两个入口是标题按钮，开发和确认携带完整接口身份', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const requests: unknown[] = []
  const actions: PageDevelopmentRequest[] = []
  const opened: unknown[] = []
  let mounted: ReactTestRenderer | undefined
  const props = {
    workspaceRoot: '/workspace', target, changeStatus: 'added' as const,
    onAction: async (request: PageDevelopmentRequest) => { actions.push(request); return true },
    onConfirmPlan: (next: typeof target) => { opened.push(['confirm', next]) },
    onModify: async (next: typeof target) => { opened.push(['modify', next]) },
    onShowDetails: (next: typeof target) => { opened.push(['details', next]) },
    onConfigure: (next: typeof target) => { opened.push(['mapping', next]) },
    onDebug: (next: typeof target) => { opened.push(['debug', next]) },
    onShowFiles: () => undefined
  }
  try {
    globalThis.fetch = mockStream(requests)
    await act(async () => { mounted = create(createElement(EndpointArtifactOverview, props)) })
    /** 从当前宿主按钮取文字，确保测试真正触发页面暴露的操作。 */
    const button = (label: string) => mounted!.root.findAllByType('button')
      .find((node) => node.children.some((child) => typeof child === 'object' && child && child.children.includes(label)))!
    const text = JSON.stringify(mounted!.toJSON())
    assert.match(text, /返回全部文章的编号和标题。/)
    const badge = mounted!.root.findAllByType('span').find((node) =>
      String(node.props.className || '').includes('workbench-change-badge'))
    // 待确认只显示静态待办图标和文字。
    assert.deepEqual(badge?.children.filter((child) => typeof child === 'string'), ['待确认任务'])
    assert.match(String(badge?.props.className), /is-action/)
    assert.match(String(badge?.props.title), /本轮迭代新增/)
    assert.match(text, /暂未生成开发任务/)
    assert.doesNotMatch(text, /接口工具/)
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
    for (const label of ['打开调试', '打开字段映射', '去确认', '修改', '开发']) {
      await act(async () => { button(label).props.onClick() })
    }
    assert.deepEqual(actions, [{ ...target, action: 'restart' }])
    assert.deepEqual(opened.slice(0, 3), [['debug', target], ['mapping', { ...target, label: '查询文章' }], ['confirm', target]])
    assert.ok(requests.some((value) => JSON.stringify(value).includes('pageArtifact')))
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, runtime: { stage: 'build' } })))
    assert.equal(mounted!.root.findByProps({ 'aria-label': '从头开发当前接口' }).props.disabled, true)
    assert.equal(mounted!.root.findByProps({ 'aria-label': '修改当前接口' }).props.disabled, true)
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, runtime: { stage: 'planning' } })))
    await act(async () => mounted!.root.findByProps({ 'aria-label': '查看生成详情' }).props.onClick())
    assert.deepEqual(opened.at(-1), ['details', target])
    for (const stage of ['build', 'unit_test', 'prerequisites'] as const) {
      await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, runtime: { stage } })))
      assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0, stage)
    }
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, props)))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
    // 上次随页面完成的接口按当前接口身份提交，差异只在概览展示。
    globalThis.fetch = mockStream(requests, {
      ...overview, progress: { initialDevelopmentStatus: 'completed', changeStatus: 'changed', unitTestStatus: 'skipped' },
      flow: { stage: 'completed', status: 'completed', action: 'redevelop',
        changes: [{ label: '返回字段「内容描述」更名', before: 'contentDescription', after: 'description' }] }
    })
    await act(async () => mounted!.update(createElement(EndpointArtifactOverview, { ...props, refreshKey: 'changed' })))
    const changed = JSON.stringify(mounted!.toJSON())
    assert.match(changed, /上次开发进度.*返回字段「内容描述」更名.*contentDescription.*→.*description.*开始修改.*上次开发任务/)
    assert.doesNotMatch(changed, /接口开发已完成|重新开发/)
    assert.equal(button('开始修改').findAllByProps({ role: 'img' }).length, 0)
    await act(async () => { button('开始修改').props.onClick() })
    assert.deepEqual(actions.at(-1), { ...target, action: 'redevelop' })
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restoreDom()
  }
})

test('API 请求与右侧计划读取完整接口身份，不使用 pageId 或 checkpoint', async () => {
  const restoreDom = installRendererDom()
  const originalFetch = globalThis.fetch
  const calls: unknown[] = []
  let mounted: ReactTestRenderer | undefined
  try {
    globalThis.fetch = mockStream(calls)
    await readEndpointArtifactOverview('/workspace', target)
    await act(async () => { mounted = create(createElement(PageTaskPlanPanel, {
      workspaceRoot: '/workspace', pageId: target.endpointId, apiContractId: target.apiContractId, label: '查询文章',
      onExit: () => undefined, onAction: async () => true, onAbandon: async () => undefined
    })) })
    for (const call of calls) assert.deepEqual(call, { pageArtifact: { action: 'get', workspaceRoot: '/workspace', ...target } })
    const props = buildWorkflowForwardedProps({ editorMode: 'backend', pageDevelopment: { ...target, action: 'confirm' } })
    assert.deepEqual(props.pageDevelopment, { ...target, action: 'confirm' })
    assert.equal(props.resumeReference, undefined)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restoreDom()
  }
})

test('修改后的接口计划显示调整摘要和修改入口，提交继续携带当前版本', async () => {
  const restore = installRendererDom()
  const original = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const draftIdentity = { planningRunId: 'new-plan', draftDigest: 'new-digest' }
  const taskPlan = {
    reviewTasks: [{ id: 'query', title: '查询文章', status: 'pending', description: '分页查询' }],
    revision: { message: '补充空结果提示', changed: ['query'], addedSteps: [{ taskId: 'query', text: '空状态' }], removedSteps: [] }
  }
  try {
    globalThis.fetch = mockStream([], { ...overview, flow: { ...overview.flow, confirmation: { draftIdentity, taskPlan } } })
    await act(async () => { mounted = create(createElement(PageTaskPlanPanel, {
      workspaceRoot: '/workspace', pageId: target.endpointId, apiContractId: target.apiContractId, label: '查询文章',
      onExit: () => assert.fail('不得退出计划'), onAction: async () => assert.fail('不得自动确认'),
      onAbandon: async () => assert.fail('不得放弃草稿')
    })) })
    const text = JSON.stringify(mounted!.toJSON())
    assert.match(text, /补充空结果提示/)
    assert.match(text, /已修改/)
    assert.ok(mounted!.root.findAllByType('button').some(node =>
      !node.props.disabled && node.children.some(child => typeof child === 'object' && child.children.includes('修改'))))
    const request = { ...target, ...draftIdentity, action: 'revise' as const, revisionInstruction: '添加分页' }
    assert.deepEqual(buildWorkflowForwardedProps({ pageDevelopment: request }).pageDevelopment, request)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = original
    restore()
  }
})

test('接口运行与原生门禁按分组隔离，同名接口及页面不能借用', () => {
  const workflow: WorkflowRunPayload = { runId: 'run', threadId: 'thread', events: [], summary: { status: 'requires_user_input' }, state: {
    clarification: { mode: 'unit_test_confirmation' }
  } }
  const selected = { type: 'endpoint' as const, ...target, label: '查询文章' }
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, selected, '', target), workflow)
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, selected, '', { ...target, apiContractId: 'other' }), undefined)
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, selected, target.endpointId), undefined)
  const entries = [{ identity: { key: 'key', sessionId: 'session', workflowId: 'workflow', threadId: 'thread',
    workbenchPhase: 'development' as const, editorMode: 'backend' as const, workspaceRoot: '/workspace', developmentTarget: selected },
    status: 'running' as const, conversation: false, phase: 'build' }]
  assert.equal(pageDevelopmentPresentation(entries, '/workspace', '', () => [], target).runtime?.stage, 'build')
  assert.ok(pageDevelopmentPresentation(entries, '/workspace', '', () => [], { ...target, apiContractId: 'other' }).disabledReason)
})

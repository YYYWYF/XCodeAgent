import { emptyPageDetails, emptyPageCatalog } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { Button, message } from 'antd'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import PageArtifactTasks from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactTasks'
import PageArtifactOverviewPanel from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import PageArtifactEndpoints from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactEndpoints'
import { installRendererDom } from './rendererDomHarness'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { usePageArtifactOverview } from '../src/renderer/src/components/AiChatPanel/hooks/usePageArtifactOverview'
import {
  readPageArtifactOverview,
  type PageArtifactOverview
} from '../src/renderer/src/service/pageArtifacts'

/** 构造只包含测试身份的概览，不提供任何模拟开发任务。 */
function overview(id: string): PageArtifactOverview {
  return {
    page: {
      id,
      name: id,
      path: `/${id}`,
      description: '',
      goal: '',
      ...emptyPageDetails(),
      confirmationStatus: 'confirmed'
    },
    tasks: [],
    endpoints: [], entities: [],
    files: [],
    taskPlanAvailable: false,
    issues: {},
    progress: null
  }
}

test('关联接口展示技术规划的用途与触发时机，保留跳转且不展示开发或首次加载标签', () => {
  const endpoint = {
    apiContractId: 'articles', endpointId: 'articles.list', name: '查询文章列表',
    method: 'GET', path: '/api/articles', summary: '',
    usage: '获取文章列表，展示在当前页面中。', trigger: '页面首次加载及刷新列表时调用。'
  }
  let selected: unknown
  const props = {
    endpoints: [endpoint], onSelect: (value: typeof endpoint) => { selected = value },
    onReload: () => undefined
  }
  const html = renderToStaticMarkup(createElement(PageArtifactEndpoints, props))
  assert.match(html, /查询文章列表/)
  assert.match(html, /GET \/api\/articles/)
  assert.match(html, /关联用途[\s\S]*获取文章列表，展示在当前页面中。/)
  assert.match(html, /调用时机[\s\S]*页面首次加载及刷新列表时调用。/)
  assert.doesNotMatch(html, /ant-tag|已初次完成|开发状态|首次加载需要/)
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  try {
    act(() => { mounted = create(createElement(PageArtifactEndpoints, props)) })
    act(() => { mounted!.root.findByProps({ 'aria-label': '展开关联接口' }).props.onClick() })
    assert.equal(mounted!.root.findByType('ul').props.hidden, false)
    act(() => { mounted!.root.findByType('ul').findByType('button').props.onClick() })
    assert.equal(selected, endpoint)
  } finally {
    act(() => mounted?.unmount())
    restore()
  }
})

test('关联接口缺少说明明确显示未记录，读取失败不伪装成无关联', () => {
  const props = { endpoints: [{ apiContractId: 'a', endpointId: 'e', name: '接口', method: 'GET',
    path: '/api/a', summary: '', usage: '', trigger: '' }],
    onSelect: () => undefined, onReload: () => undefined }
  const html = renderToStaticMarkup(createElement(PageArtifactEndpoints, props))
  assert.match(html, /技术规划未记录关联用途/)
  assert.match(html, /技术规划未记录调用时机/)
  const failed = renderToStaticMarkup(createElement(PageArtifactEndpoints, {
    ...props, error: '技术规划文件损坏'
  }))
  assert.match(failed, /技术规划文件损坏/)
  assert.doesNotMatch(failed, /技术规划未声明此页面的关联接口/)
})

/** 用标准 AG-UI 事件测试真实客户端，产品代码不自行解析 SSE。 */
function response(threadId: string, runId: string, id: string, failed = false, name = id): Response {
  const data = overview(id)
  data.page.name = name
  const payload = failed
    ? { status: 'failed', error: { message: '真实来源不可读' } }
    : { status: 'completed', overview: data }
  const events = [
    { type: 'RUN_STARTED', threadId, runId },
    { type: 'STATE_SNAPSHOT', snapshot: { pageArtifact: payload } },
    { type: 'RUN_FINISHED', threadId, runId, result: { pageArtifact: payload } }
  ]
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
    headers: { 'Content-Type': 'text/event-stream' }
  })
}

test('任务来源失败不显示完成比率，已满足和跳过保持不同语义', () => {
  const data = overview('notice')
  data.issues.tasks = '正式开发计划校验失败'
  let html = renderToStaticMarkup(createElement(PageArtifactTasks, { overview: data, onReload: () => undefined }))
  assert.match(html, /正式开发计划校验失败/)
  assert.doesNotMatch(html, /暂未|暂无|0 \/ 0|ant-progress/)
  data.issues = {}
  data.tasks = ['already_satisfied', 'skipped'].map((status) => ({
    id: status, title: '任务-' + status, description: '来源原文-' + status,
    owner: 'frontend', unitId: 'notice', scope: 'page', status,
    failureReason: '', updatedAt: '', dependencies: []
  }))
  html = renderToStaticMarkup(createElement(PageArtifactTasks, { overview: data, onReload: () => undefined }))
  assert.match(html, /1 \/ 2/)
  assert.match(html, /已满足/)
  assert.match(html, /已跳过/)
  assert.match(html, /<table/)
  assert.doesNotMatch(html, /aria-expanded|<button|ant-progress/)
  assert.doesNotMatch(html, /来源原文-skipped/)
})

test('任务表格合并当前 Build 状态和页面运行提示，拒绝跨单元覆盖且不扩大任务范围', () => {
  const data = overview('orders')
  data.tasks = ['running', 'failed', 'foreign'].map((id) => ({
    id, title: '任务-' + id, description: '', owner: 'frontend', unitId: 'page:orders',
    scope: 'page', status: 'pending', failureReason: '', updatedAt: '', dependencies: []
  }))
  const html = renderToStaticMarkup(createElement(PageArtifactTasks, {
    overview: data, onReload: () => undefined,
    liveBuild: { tasks: [
      { id: 'running', unit_id: 'page:orders', status: 'running' },
      { id: 'failed', unit_id: 'page:orders', status: 'failed', failure_reason: '本轮实际失败原因' },
      { id: 'foreign', unit_id: 'page:other', status: 'completed' },
      { id: 'outside', unit_id: 'page:orders', status: 'completed', title: '范围外任务' }
    ] },
    runtime: { stage: 'build', tasks: [{ id: 'running', status: 'completed' }] }
  }))
  assert.match(html, /<table/)
  assert.match(html, /1 \/ 3/)
  assert.match(html, /本轮实际失败原因/)
  assert.match(html, /任务-foreign[\s\S]*?待开始/)
  assert.doesNotMatch(html, /范围外任务|进行中/)
  assert.equal(data.tasks[0].status, 'pending')
})

test('尚未生成任务时所有步骤都保留简洁空态，不伪造完成数量', () => {
  for (const stage of ['prerequisites', 'planning', 'build', 'unit_test', 'completed'] as const) {
    const data = overview('empty')
    data.flow = { stage, status: 'pending', action: null }
    const html = renderToStaticMarkup(createElement(PageArtifactTasks, { overview: data, onReload: () => undefined }))
    assert.match(html, /开发任务列表/)
    assert.match(html, /暂未生成开发任务/)
    assert.doesNotMatch(html, /0 \/ 0|ant-progress|已完成/)
  }
})

test('页面概览使用独立 AG-UI 身份，失败不伪装成没有任务', async () => {
  const fetch = globalThis.fetch
  const window = Object.getOwnPropertyDescriptor(globalThis, 'window')
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {} })
  const requests: Array<Record<string, any>> = []
  try {
    globalThis.fetch = async (url, init) => {
      assert.match(String(url), /\/page-artifacts\/run$/)
      const request = JSON.parse(String(init?.body))
      requests.push(request)
      return response(
        request.threadId,
        request.runId,
        request.forwardedProps.pageArtifact.pageId,
        requests.length === 2
      )
    }
    assert.equal((await readPageArtifactOverview('/one', 'orders')).page.id, 'orders')
    await assert.rejects(readPageArtifactOverview('/one', 'orders'), /真实来源不可读/)
    assert.notEqual(requests[0].threadId, requests[1].threadId)
    assert.deepEqual(requests[0].forwardedProps, {
      pageArtifact: { action: 'get', workspaceRoot: '/one', pageId: 'orders' }
    })
  } finally {
    globalThis.fetch = fetch
    if (window) Object.defineProperty(globalThis, 'window', window)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})

test('切换工作区或页面后不显示旧事实，迟到回执和卸载不会回写', async () => {
  const fetch = globalThis.fetch
  const window = Object.getOwnPropertyDescriptor(globalThis, 'window')
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { setTimeout, clearTimeout }
  })
  const requests: Array<{ id: string; release: () => void }> = []
  let mounted: ReactTestRenderer | undefined
  let current!: ReturnType<typeof usePageArtifactOverview>
  /** 挂载生产 Hook，保留真实取消、错误和身份隔离逻辑。 */
  function Probe({
    workspace,
    page,
    refresh = '',
    catalogLoading = false
  }: {
    workspace: string
    page: string
    refresh?: string
    catalogLoading?: boolean
  }): null {
    current = usePageArtifactOverview(workspace, page, refresh, catalogLoading)
    return null
  }
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body))
      const id = request.forwardedProps.pageArtifact.pageId
      return new Promise<Response>((resolve) => {
        requests.push({ id, release: () => resolve(response(request.threadId, request.runId, id)) })
      })
    }
    await act(async () => {
      mounted = create(createElement(Probe, { workspace: '/one', page: 'first' }))
    })
    await act(async () => {
      mounted!.update(createElement(Probe, { workspace: '/two', page: 'second' }))
    })
    assert.equal(current.loading, true)
    assert.equal(current.overview, undefined)
    await act(async () => requests[1].release())
    assert.equal(current.overview?.page.id, 'second')
    await act(async () => requests[0].release())
    assert.equal(current.overview?.page.id, 'second')
    await act(async () => current.reload())
    assert.equal(current.overview?.page.id, 'second')
    assert.equal(current.loading, false)
    await act(async () => requests[2].release())
    assert.equal(current.overview?.page.id, 'second')
    await act(async () => {
      mounted!.update(
        createElement(Probe, { workspace: '/two', page: 'second', refresh: 'new-task-state' })
      )
    })
    assert.equal(current.loading, false)
    assert.equal(current.overview?.page.id, 'second')
    await act(async () => {
      mounted!.update(createElement(Probe, { workspace: '/two', page: 'second',
        refresh: 'new-task-state', catalogLoading: true }))
    })
    assert.equal(current.loading, false)
    assert.equal(current.overview?.page.id, 'second')
    assert.equal(requests.length, 4, '目录读取期间保留内容，但不抢先读取概览')
    await act(async () => {
      mounted!.update(createElement(Probe, { workspace: '/two', page: 'second',
        refresh: 'new-task-state', catalogLoading: false }))
    })
    await act(async () => requests[3].release())
    assert.equal(current.overview?.page.id, 'second')
    await act(async () => mounted!.unmount())
    await act(async () => requests[4].release())
    assert.equal(requests.length, 5)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = fetch
    if (window) Object.defineProperty(globalThis, 'window', window)
    else Reflect.deleteProperty(globalThis, 'window')
  }
})

test('查看完整说明在当前页内下钻，返回概览不重新读取或打开设计稿', async () => {
  const originalFetch = globalThis.fetch
  const restore = installRendererDom()
  let reads = 0
  let mounted: ReactTestRenderer | undefined
  try {
    globalThis.fetch = async (_url, init) => {
      const { threadId, runId } = JSON.parse(String(init?.body))
      reads++
      return response(threadId, runId, 'orders', false, '订单')
    }
    await act(async () => {
      mounted = create(createElement(PageArtifactOverviewPanel, {
        workspaceRoot: '/workspace', pageId: 'orders', catalog: emptyPageCatalog,
        onShowDesign: () => assert.fail('不能打开设计稿'), onShowFiles: () => undefined,
        onEndpointSelect: () => undefined, onConfirmPlan: () => undefined,
        onShowGenerationDetails: () => undefined, onModifyPage: async () => undefined,
        onDevelopmentAction: async () => true
      }))
    })
    const root = mounted!.root
    assert.equal(root.findAllByType('details').length, 0)
    const open = root.findByProps({ 'aria-label': '页面摘要' }).findByType('button')
    act(() => open.props.onClick())
    assert.equal(root.findByType('article').props['aria-label'], '订单 · 页面说明')
    assert.equal(root.findAllByType(PageArtifactTasks).length, 0)
    assert.equal(root.findAllByType('details').length, 3)
    const back = root.findByType(Button)
    assert.equal(back.props.children, '返回页面概览')
    act(() => back.props.onClick())
    assert.equal(root.findByType('article').props['aria-label'], '订单开发概览')
    assert.equal(root.findAllByType(PageArtifactTasks).length, 1)
    assert.equal(reads, 1)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

test('同页后台刷新不卸载正文，失败只短暂提示一次，成功后原位更新', async (context) => {
  const originalFetch = globalThis.fetch
  const restore = installRendererDom()
  const requests: Array<(failed?: boolean, name?: string) => void> = []
  let mounted: ReactTestRenderer | undefined
  const notices: unknown[] = []
  context.mock.method(message, 'error', (content: unknown) => { notices.push(content) })
  const props = {
    workspaceRoot: '/workspace', pageId: 'orders',
    onShowDesign: () => undefined, onShowFiles: () => undefined,
    catalog: emptyPageCatalog, onEndpointSelect: () => undefined, onConfirmPlan: () => undefined,
    onShowGenerationDetails: () => undefined, onModifyPage: async () => undefined,
    onDevelopmentAction: async () => true
  }
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
      return new Promise<Response>((resolve) => {
        requests.push((failed = false, name = '订单') =>
          resolve(response(request.threadId, request.runId, 'orders', failed, name)))
      })
    }
    await act(async () => { mounted = create(createElement(PageArtifactOverviewPanel, props)) })
    assert.match(JSON.stringify(mounted!.toJSON()), /正在读取页面开发概览/)
    await act(async () => requests[0]())
    const heading = mounted!.root.findByType('h2')
    const labels = mounted!.root.findAllByType('section').map((section) => section.props['aria-label'])
    assert.deepEqual(labels.slice(labels.indexOf('开发任务'), labels.indexOf('关联文件') + 1),
      ['开发任务', '验收标准', '关联接口', '关联实体', '关联文件'])
    assert.deepEqual(heading.children, ['订单'])
    await act(async () => {
      mounted!.update(createElement(PageArtifactOverviewPanel, { ...props, refreshKey: 'status-update' }))
    })
    assert.equal(mounted!.root.findByType('h2'), heading, '不能用加载占位卸载整页内容')
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /正在读取页面开发概览/)
    await act(async () => requests[1](true))
    assert.equal(mounted!.root.findByType('h2'), heading)
    assert.deepEqual(heading.children, ['订单'])
    assert.deepEqual(notices, ['真实来源不可读'])
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /页面状态更新失败|当前显示上次读取的内容|真实来源不可读|重新读取/)
    const retry = mounted!.root.findByProps({ 'aria-label': '刷新页面开发概览' })
    await act(async () => retry.props.onClick())
    assert.equal(mounted!.root.findByType('h2'), heading)
    assert.equal(notices.length, 1, '重渲染不应重复提示同一错误')
    await act(async () => requests[2](false, '订单列表'))
    assert.equal(mounted!.root.findByType('h2'), heading)
    assert.deepEqual(heading.children, ['订单列表'])
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /页面状态更新失败|真实来源不可读/)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

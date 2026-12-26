import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement, useEffect } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import type { HttpAgent } from '@ag-ui/client'
import { Button, Input } from 'antd'
import DocumentOutline from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/DocumentOutline'
import PageArtifactDesign from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactDesign'
import { usePageDesign } from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/usePageDesign'
import { WorkbenchPhaseContext } from '../src/renderer/src/context/workbenchPhaseState'
import { WORKBENCH_PHASE_AGENTS } from '../src/renderer/src/workbenchPhase'
import type { DevelopmentPlanningPageOption } from '../src/renderer/src/typings'
import UiDesignPreviewPanel from '../src/renderer/src/components/AiChatPanel/components/UiDesignPreviewPanel'
import { submitUiDesignPageAction } from '../src/renderer/src/service/uiDesignPageAction'
import { UiDesignPageSource } from '../src/renderer/src/hooks/uiDesignPageSource'
import { installRendererDom } from './rendererDomHarness'

/** 挂载真实左侧预览，通过统一的会话入口打开指定页面。 */
function DesignView({ workspaceRoot, page, onModify }: {
  workspaceRoot: string
  page: DevelopmentPlanningPageOption
  onModify?: (pageId: string, label: string) => Promise<void>
}) {
  const design = usePageDesign({ workspaceRoot, scope: workspaceRoot, pages: [page], selectedPageId: page.pageId,
    editing: false, onModify: onModify || (async () => undefined) })
  useEffect(() => { design.show(page.pageId) }, [page.pageId])
  return <WorkbenchPhaseContext.Provider value={{
    phase: 'development', derivedPhase: 'development', reachedPhase: 'development', manualOverride: null,
    agent: WORKBENCH_PHASE_AGENTS.development, canEdit: () => true, locked: false,
    recordReachedPhase: () => undefined, switchPhase: () => undefined
  }}>
    {design.previewing && <PageArtifactDesign design={design} />}
  </WorkbenchPhaseContext.Provider>
}

const orders = { pageId: 'orders', key: 'orders', label: '订单', path: '/orders', purpose: '', designed: true, hasDetailPlan: true }

test('文档目录移除统一设计稿，保留其余正式文档', () => {
  const html = renderToStaticMarkup(createElement(DocumentOutline, { query: '', onSelect: () => {} }))
  assert.doesNotMatch(html, /UI 设计稿/)
  assert.match(html, /需求文档/)
  assert.match(html, /产品规划/)
  assert.match(html, /技术规划/)
})

test('单页操作使用原 AG-UI 动作，拒绝业务失败、其他页面及缺少回执', async () => {
  const restore = installRendererDom()
  try {
    for (const value of [
      { status: 'completed', pageId: 'orders' },
      { status: 'completed', pageId: 'other' },
      { status: 'failed', error: { message: '修改失败' } },
      { status: 'in_progress' }
    ]) {
      const request = { workspaceRoot: '/工作区 with spaces', pageId: 'orders',
        action: 'adjust_pages' as const, instruction: '缩小留白' }
      const transport: Pick<HttpAgent, 'runAgent'> = { runAgent: async (input, callbacks) => {
        assert.deepEqual(input.forwardedProps?.uiDesignGeneration, request)
        callbacks?.onCustomEvent?.({ event: { name: 'ui-design-generation', value } } as never)
        return {} as never
      } }
      const result = submitUiDesignPageAction(request, transport)
      if (value.status === 'completed' && value.pageId === 'orders') await result
      else await assert.rejects(result)
    }
  } finally { restore() }
})

test('提交后的刷新等待下一次实际读取，旧回执和相同内容均能正确收口', async () => {
  const releases: Array<(pages: []) => void> = []
  const source = new UiDesignPageSource(() => new Promise((resolve) => { releases.push(resolve) }), () => true)
  try {
    const first = source.refresh()
    let finished = false
    const second = source.refresh().then(() => { finished = true })
    releases[0]([])
    await first
    assert.equal(finished, false)
    assert.equal(releases.length, 2)
    releases[1]([])
    await second
    assert.equal(finished, true)
  } finally { source.dispose() }
})

test('页面内浏览不生成，显式提交沿用原 loading，失败后可重试', async () => {
  const restore = installRendererDom()
  const savedFetch = globalThis.fetch
  Reflect.deleteProperty(globalThis, 'Element')
  const createNode = document.createElement.bind(document)
  document.createElement = ((tag: string) => Object.assign(createNode(tag), {
    removeAttribute: () => {}, scrollHeight: 24, style: {}
  })) as typeof document.createElement
  Object.assign(window, { getComputedStyle: () => ({
    getPropertyValue: (name: string) => name === 'box-sizing' ? 'border-box' : '0px'
  }), devAgentStudio: { workspace: { readUiDesigns: async () => ({ uiDesigns: { pages: [] } }) } } })
  let requests = 0
  let release!: (response: Response) => void
  globalThis.fetch = async (_input, init) => {
    requests++
    const request = JSON.parse(String(init?.body))
    assert.equal(request.forwardedProps.uiDesignGeneration.pageId, 'orders')
    assert.equal(request.forwardedProps.uiDesignGeneration.action, 'regenerate')
    return new Promise((resolve) => { release = resolve })
  }
  let view: ReactTestRenderer | undefined
  try {
    await act(async () => { view = create(createElement(DesignView, {
      workspaceRoot: '/page-artifact-design-test', page: orders
    }), { createNodeMock: () => Object.assign(new HTMLElement(), {
      getAttribute: () => null, value: '', placeholder: '', style: {},
      setSelectionRange: () => {}, focus: () => {}, scrollIntoView: () => {}
    }) }) })
    assert.equal(requests, 0)
    assert.equal(view!.root.findAllByType(Input.TextArea).length, 0, '未生成时不常驻修改输入框')
    const button = view!.root.findAllByType(Button).find((item) => item.props.children === '生成设计稿')!
    assert.equal(button.props.disabled, false)
    await act(async () => { button.props.onClick() })
    assert.equal(requests, 1)
    assert.deepEqual(view!.root.findByType(UiDesignPreviewPanel).props.actingPageIds, ['orders'])
    assert.match(JSON.stringify(view!.toJSON()), /正在生成设计稿/)
    await act(async () => { release(new Response('模型暂时不可用', { status: 503 })) })
    assert.deepEqual(view!.root.findByType(UiDesignPreviewPanel).props.actingPageIds, [])
    assert.equal(view!.root.findAllByType(Button).find((item) => item.props.children === '生成设计稿')!.props.disabled, false)
  } finally {
    if (view) await act(async () => { view!.unmount() })
    globalThis.fetch = savedFetch
    restore()
  }
})

test('修改设计稿只打开本页普通会话，不展示底部输入框或提前提交意图识别', async () => {
  for (const status of ['pending', 'confirmed']) {
    const restore = installRendererDom()
    const savedFetch = globalThis.fetch
    const code = 'export default () => <div>原稿</div>'
    Object.assign(window, { requestAnimationFrame: () => 1, cancelAnimationFrame: () => undefined,
      devAgentStudio: { workspace: { readUiDesigns: async () => ({ uiDesigns: {
        pages: [{ pageId: 'orders', status, code }, { pageId: 'users', status: 'confirmed', code }]
      } }) } } })
    let requests = 0
    globalThis.fetch = async () => { requests++; throw new Error('打开会话不应提交请求') }
    const opened: string[][] = []
    let view: ReactTestRenderer | undefined
    /** 按用户可见文案定位实际按钮。 */
    const button = (label: string) => view!.root.findAllByType(Button).find((item) =>
      item.props.children === label || item.props['aria-label'] === label)!
    try {
      const page = { ...orders, changeStatus: 'unchanged' as const }
      await act(async () => { view = create(createElement(DesignView, {
        workspaceRoot: `/page-artifact-modification-${status}`, page,
        onModify: async (...args) => { opened.push(args) }
      })) })
      assert.equal(button('换一换').props.disabled, false)
      assert.equal(button('修改设计稿').props.disabled, false)
      assert.deepEqual(opened, [])
      await act(async () => { button('修改设计稿').props.onClick() })
      assert.deepEqual(opened, [['orders', '订单']])
      assert.equal(requests, 0)
      assert.equal(view!.root.findAllByType(Input.TextArea).length, 0)
      assert.doesNotMatch(JSON.stringify(view!.toJSON()), /正在理解修改意图|同意并返回/)
    } finally {
      await act(async () => { view?.unmount() })
      globalThis.fetch = savedFetch
      restore()
    }
  }
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import type { HttpAgent } from '@ag-ui/client'
import { Button, Input } from 'antd'
import DocumentOutline from '../src/renderer/src/components/AiChatPanel/components/ApplicationOutline/DocumentOutline'
import PageArtifactDesign from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactDesign'
import UiDesignPreviewPanel from '../src/renderer/src/components/AiChatPanel/components/UiDesignPreviewPanel'
import { submitUiDesignPageAction } from '../src/renderer/src/service/uiDesignPageAction'
import { UiDesignPageSource } from '../src/renderer/src/hooks/uiDesignPageSource'
import { installRendererDom } from './rendererDomHarness'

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
    const page = { pageId: 'orders', label: '订单', path: '/orders', hasDetailPlan: true }
    await act(async () => { view = create(createElement(PageArtifactDesign, {
      workspaceRoot: '/page-artifact-design-test', page, pages: [page], onBack: () => {}
    }), { createNodeMock: () => Object.assign(new HTMLElement(), {
      getAttribute: () => null, value: '', placeholder: '', style: {},
      setSelectionRange: () => {}, focus: () => {}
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

test('修改先在底部思考，纯 UI 才进入生成，需求转交等待用户同意且受原门禁限制', async () => {
  for (const { status, transfer, changeStatus } of [
    { status: 'pending', transfer: false, changeStatus: undefined },
    { status: 'confirmed', transfer: false, changeStatus: undefined },
    { status: 'confirmed', transfer: true, changeStatus: undefined },
    { status: 'confirmed', transfer: false, changeStatus: 'unchanged' as const },
    { status: 'confirmed', transfer: true, changeStatus: 'unchanged' as const }
  ]) {
    const restore = installRendererDom()
    const savedFetch = globalThis.fetch
    Reflect.deleteProperty(globalThis, 'Element')
    const createNode = document.createElement.bind(document)
    document.createElement = ((tag: string) => Object.assign(createNode(tag), {
      removeAttribute: () => {}, scrollHeight: 24, style: {}
    })) as typeof document.createElement
    let code = 'export default () => <div>原稿</div>'
    Object.assign(window, { getComputedStyle: () => ({
      getPropertyValue: (name: string) => name === 'box-sizing' ? 'border-box' : '0px'
    }), devAgentStudio: { workspace: { readUiDesigns: async () => ({ uiDesigns: {
      pages: [{ pageId: 'orders', status, code }]
    } }) } } })
    let requests = 0
    const transferred: string[] = []
    let release!: () => void
    let markUi!: () => void
    globalThis.fetch = async (_input, init) => {
      requests++
      const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string;
        forwardedProps: { uiDesignGeneration: { pageId: string; action: string; instruction: string } } }
      assert.equal(request.forwardedProps.uiDesignGeneration.pageId, 'orders')
      assert.equal(request.forwardedProps.uiDesignGeneration.action, 'adjust_pages')
      assert.equal(request.forwardedProps.uiDesignGeneration.instruction, '缩小页面留白')
      // 仅替换 HTTP 与 IPC 边界，分步发送真实 AG-UI 生命周期以验证识别中间态。
      return new Response(new ReadableStream({ start(controller) {
        const encoder = new TextEncoder()
        const emit = (event: unknown): void => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
        emit({ type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId })
        markUi = () => {
          const value = { status: 'in_progress', pageId: 'orders', progress: { stage: 'generating' } }
          emit({ type: 'CUSTOM', name: 'ui-design-generation', value })
          emit({ type: 'STATE_SNAPSHOT', snapshot: { uiDesignGeneration: value } })
        }
        release = () => {
          if (!transfer) code = 'export default () => <div>修改后</div>'
          const events = [
            { type: 'STATE_SNAPSHOT', snapshot: { uiDesignGeneration: { status: 'completed', pageId: 'orders', transferToProduct: transfer,
              transferTargetLabel: '需求文档阶段' } } },
            { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId }
          ]
          events.forEach(emit)
          controller.close()
        }
      } }), { headers: { 'Content-Type': 'text/event-stream' } })
    }
    let view: ReactTestRenderer | undefined
    /** 按用户可见文案定位实际按钮，避免直接修改组件内部状态。 */
    const button = (label: string) => view!.root.findAllByType(Button).find((item) => item.props.children === label)!
    try {
      const page = { pageId: 'orders', label: '订单', path: '/orders', hasDetailPlan: true, changeStatus }
      await act(async () => { view = create(createElement(PageArtifactDesign, {
        workspaceRoot: `/page-artifact-modification-${status}-${transfer}-${changeStatus}`, page, pages: [page], onBack: () => {},
        onTransferToProductAgent: async (...args) => {
          assert.equal(args.length, 1, '转交只携带原文，不绑定设计稿页面身份')
          transferred.push(args[0])
        }
      }), {
        /** 只测修改交互；iframe 握手由运行时测试负责，文本框保留真实 ref 测量宿主。 */
        createNodeMock: (element) => element.type === 'iframe' ? null : Object.assign(new HTMLElement(), {
          getAttribute: () => null, value: '', placeholder: '', style: {},
          setSelectionRange: () => {}, focus: () => {}
        })
      }) })
      assert.equal(requests, 0)
      assert.ok(button('换一换'))
      assert.ok(button('修改设计稿'), `${status} 有源码即可修改，不以确认状态隐藏按钮`)
      assert.equal(button('修改设计稿').props.disabled, false, '未变更标记不能阻止修改意见提交')
      assert.equal(button('换一换').props.disabled, false, '未变更标记不能阻止重新生成')
      assert.equal(view!.root.findAllByType(Input.TextArea).length, 0)
      await act(async () => { button('修改设计稿').props.onClick() })
      assert.equal(view!.root.findAllByType(Input.TextArea).length, 1)
      assert.equal(button('提交修改').props.disabled, true)
      await act(async () => { view!.root.findByType(Input.TextArea).props.onChange({ target: { value: '  缩小页面留白  ' } }) })
      const close = view!.root.findAllByType(Button).find((item) => item.props['aria-label'] === '关闭修改意见')!
      await act(async () => { close.props.onClick() })
      assert.equal(view!.root.findAllByType(Input.TextArea).length, 0)
      await act(async () => { button('修改设计稿').props.onClick() })
      assert.equal(view!.root.findByType(Input.TextArea).props.value, '  缩小页面留白  ')
      await act(async () => { button('提交修改').props.onClick() })
      assert.equal(requests, 1)
      assert.equal(view!.root.findAllByType(Input.TextArea).length, 1, '识别期间保留底部输入框')
      assert.match(JSON.stringify(view!.toJSON()), /正在理解修改意图/)
      assert.ok(button('思考中'))
      assert.equal(button('思考中').props.loading, undefined, '思考状态只在底部状态行转圈，不重复显示 loading')
      assert.doesNotMatch(JSON.stringify(view!.toJSON()), /正在生成设计稿/)
      assert.deepEqual(view!.root.findByType(UiDesignPreviewPanel).props.actingPageIds, [])
      assert.equal(button('修改设计稿').props.disabled, true, '原有稿的按钮在 loading 期间仍保留')
      assert.equal(button('换一换').props.disabled, true)
      if (!transfer) {
        await act(async () => { markUi(); await new Promise((resolve) => setTimeout(resolve, 10)) })
        assert.equal(view!.root.findAllByType(Input.TextArea).length, 0, '识别成 UI 后才收起')
        assert.match(JSON.stringify(view!.toJSON()), /正在生成设计稿/)
        assert.deepEqual(view!.root.findByType(UiDesignPreviewPanel).props.actingPageIds, ['orders'])
      }
      await act(async () => { release(); await new Promise((resolve) => setTimeout(resolve, 10)) })
      assert.deepEqual(view!.root.findByType(UiDesignPreviewPanel).props.actingPageIds, [])
      assert.equal(view!.root.findByType(UiDesignPreviewPanel).props.code, code)
      assert.deepEqual(transferred, [], '识别后不能自动转交')
      if (transfer) {
        assert.equal(view!.root.findAllByType(Input.TextArea).length, 1)
        assert.match(JSON.stringify(view!.toJSON()), /设计阶段/)
        assert.match(JSON.stringify(view!.toJSON()), /需求文档/)
        assert.doesNotMatch(JSON.stringify(view!.toJSON()), /需求文档阶段|需求阶段|需求设计阶段/)
        assert.doesNotMatch(JSON.stringify(view!.toJSON()), /正在生成设计稿/)
        const originalProps = view!.root.findByType(PageArtifactDesign).props
        await act(async () => { view!.update(createElement(PageArtifactDesign, {
          ...originalProps, transferDisabledReason: '当前有计划或流程待确认，请先处理后再返回。'
        })) })
        assert.equal(button('同意并返回').props.disabled, true)
        assert.match(JSON.stringify(view!.toJSON()), /当前有计划或流程待确认/)
        await act(async () => { button('同意并返回').props.onClick() })
        assert.deepEqual(transferred, [], '处理函数同样拒绝门禁阻止的转交')
        await act(async () => { view!.update(createElement(PageArtifactDesign, {
          ...originalProps, transferDisabledReason: '当前有流程正在进行，请等待流程结束后再返回。'
        })) })
        assert.match(JSON.stringify(view!.toJSON()), /当前有流程正在进行/)
        await act(async () => { view!.update(createElement(PageArtifactDesign, originalProps)) })
        await act(async () => { button('同意并返回').props.onClick() })
        assert.deepEqual(transferred, ['缩小页面留白'])
        assert.equal(requests, 1, '同意只转交原文，不重新识别或生成 UI')
      }
      assert.equal(view!.root.findAllByType(Input.TextArea).length, 0)
      await act(async () => { button('修改设计稿').props.onClick() })
      assert.equal(view!.root.findByType(Input.TextArea).props.value, '', '成功提交后仍沿用原清空草稿逻辑')
    } finally {
      if (view) await act(async () => { view!.unmount() })
      globalThis.fetch = savedFetch
      restore()
    }
  }
})

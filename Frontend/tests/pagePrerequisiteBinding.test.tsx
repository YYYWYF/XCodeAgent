import { emptyPageDetails, emptyPageCatalog } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { Button, message } from 'antd'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import type { PagePrerequisiteBindingProps } from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PagePrerequisiteBinding'
import type { WorkflowApiDesignGateAction } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'
import PageArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import EndpointArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/EndpointArtifactOverview'
import type { PageDevelopmentRequest, PageDevelopmentRuntime } from '../src/renderer/src/service/pageArtifacts'

const binding: PagePrerequisiteBindingProps = {
  scopeKey: 'binding-thread:binding-run', target: { type: 'page', id: 'orders' },
  designs: [{ api_contract_id: 'orders-api', endpoint_id: 'list', method: 'GET', path: '/api/orders',
    designed: false, status: 'pending', reason: '订单接口尚未绑定数据源字段。' }],
  onConfirm: async () => true
}
const flow = { stage: 'prerequisites', status: 'blocked', action: 'generate' } as const

/** 失效接口显示后端定位到的字段，只有当前接口保存后才收起旧原因。 */
test('前置检查展示失效字段和重新配置入口', () => {
  const reason = '返回字段 currency 缺少映射，请补充配置。返回字段 amount 类型从 string 变为 number，请重新配置。'
  const prerequisiteBinding = { ...binding, designs: [{ ...binding.designs[0], status: 'stale', reason }] }
  const props = { flow, prerequisiteBinding, onAction: () => undefined }
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, props))
  for (const label of ['/api/orders', '接口映射需要更新', reason, '重新配置', '重新检测']) {
    assert.ok(html.includes(label), label)
  }
  const saved = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, prerequisiteBinding: { ...prerequisiteBinding,
      savedMappingKeys: new Set(['binding-thread:binding-run:orders-api:list']) }
  }))
  assert.doesNotMatch(saved, /currency|amount/)
  assert.match(saved, /等待统一检测/)
})

test('步骤条下集中显示映射提示与配置入口，保存后待检测，检查运行中隐藏操作', () => {
  const props = { flow, prerequisiteBinding: binding, onAction: () => undefined }
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, props))
  for (const label of ['前置条件需要处理', '/api/orders', '接口映射需要检测', '配置映射', '重新检测']) {
    assert.ok(html.includes(label), label)
  }
  assert.ok(html.indexOf('page-development-current') < html.indexOf('接口映射需要检测'))
  assert.match(html, /ant-alert-warning/)
  assert.doesNotMatch(html, /任务计划需经你确认|>开发<|workflow-run-card|agent-error-card|复制完整错误|错误详情/)
  const saved = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, prerequisiteBinding: { ...binding,
      savedMappingKeys: new Set(['binding-thread:binding-run:orders-api:list']) }
  }))
  assert.match(saved, /映射已保存，等待统一检测|已配置，待检测/)
  assert.match(saved, /查看映射/)
  const live = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, runtime: { stage: 'prerequisites' }
  }))
  assert.match(live, /正在检查/)
  assert.doesNotMatch(live, /配置映射|重新检测/)
  // 新一轮门禁不能被上一轮已完成的文件成果盖住。
  const previous = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, flow: { stage: 'completed', status: 'completed', action: null },
    progress: { prerequisiteStatus: 'passed', unitTestStatus: 'completed' }
  }))
  assert.match(previous, /前置条件需要处理/)
  assert.match(previous, /当前步骤 · 前置检查/)
})

test('配置沿原接口目标打开，重新检测保留原目标，失败可重试', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  try {
    const configured: string[] = []
    const actions: WorkflowApiDesignGateAction[] = []
    let finish!: (result: boolean) => void
    const pending = new Promise<boolean>((resolve) => { finish = resolve })
    await act(async () => {
      mounted = create(createElement(PageDevelopmentFlow, {
        flow, onAction: () => { throw new Error('不能重新开始开发') },
        prerequisiteBinding: { ...binding,
          onConfigure: (target) => { configured.push(`${target.apiContractId}:${target.endpointId}`) },
          onConfirm: (action) => { actions.push(action); return pending }
        }
      }))
    })
    const configure = mounted!.root.findAllByType(Button).find((node) => node.props.children === '配置映射')!
    await act(async () => configure.props.onClick())
    assert.deepEqual(configured, ['orders-api:list'])
    const confirm = mounted!.root.findAllByType(Button).find((node) => node.props.children === '重新检测')!
    await act(async () => confirm.props.onClick())
    await act(async () => confirm.props.onClick())
    assert.deepEqual(actions, [{ action: 'refresh', targetType: 'page', targetId: 'orders', apiContractId: undefined }])
    assert.equal(confirm.props.disabled, true)
    await act(async () => { finish(false) })
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /继续检查未提交成功/)
    assert.equal(confirm.props.disabled, false)
    await act(async () => confirm.props.onClick())
    assert.equal(actions.length, 2)
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('页面和接口无会话重开仍显示当前缺项，操作失败仅提示一次 error 且可重试', async (context) => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  const notices: unknown[] = []
  context.mock.method(message, 'error', (content: unknown) => { notices.push(content) })
  let mounted: ReactTestRenderer | undefined
  const api = { apiContractId: 'orders-api', endpointId: 'list' }
  const cases = [{ pageId: 'orders' }, api] as const
  try {
    for (const target of cases) {
      const actions: Array<{ request: PageDevelopmentRequest; stage?: PageDevelopmentRuntime['stage'] }> = []
      const configured: unknown[] = []
      let saved = false
      let readFailure = false
      let actionFailure = false
      let releaseAfterCheck = false
      let awaitingConfirmation = false
      const checks: unknown[] = []
      globalThis.fetch = async (url, init) => {
        const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string;
          forwardedProps: { pageArtifact?: { action: string } } }
        const checking = request.forwardedProps.pageArtifact?.action === 'check_prerequisites'
        if (checking) checks.push(request.forwardedProps.pageArtifact)
        if (checking && actionFailure) throw new Error('当前应用正在执行任务，请等待停止或完成后重新检测。')
        const designs = [{ ...binding.designs[0], designed: saved,
          status: saved ? 'confirmed' : 'pending', reason: saved ? '' : '订单接口尚未绑定数据源字段。' }]
        const payload = String(url).includes('endpoint-designs')
          ? { status: 'completed', detail: { ...api, status: 'pending' } }
          : { status: 'completed', overview: {
            ...('pageId' in target ? { page: { id: 'orders', name: '订单', path: '/orders',
              description: '', goal: '', ...emptyPageDetails(), confirmationStatus: 'confirmed' }, endpoints: [], entities: [] }
              : { endpoint: { ...api, name: '订单接口', contractName: '订单', method: 'GET', path: '/orders', summary: '' } }),
            tasks: [], files: [], taskPlanAvailable: false,
            flow: releaseAfterCheck ? (awaitingConfirmation
              ? { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' }
              : { stage: 'planning', status: 'needs_regeneration', action: 'redevelop' }) : flow,
            progress: { prerequisiteStatus: releaseAfterCheck ? 'passed' : 'blocked', unitTestStatus: 'pending' },
            prerequisites: readFailure || releaseAfterCheck ? undefined : { designs },
            issues: readFailure ? { prerequisites: '真实读取错误' } : {}
          } }
        const key = String(url).includes('endpoint-designs') ? 'endpointDesigns' : 'pageArtifact'
        const events = [
          { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
          { type: 'STATE_SNAPSHOT', snapshot: { [key]: payload } },
          { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { [key]: payload } }
        ]
        return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
          headers: { 'Content-Type': 'text/event-stream' }
        })
      }
      /** 仅提供工作区和产物身份，整个重开过程没有会话或 Workflow 输入。 */
      const view = (refreshKey = '') => {
        const onAction = async (request: PageDevelopmentRequest, _label: string, stage?: PageDevelopmentRuntime['stage']) => {
          if (actionFailure) throw new Error('当前应用正在执行任务，请等待停止或完成后再开发其他页面或 API。')
          actions.push({ request, stage }); return true
        }
        const onConfigure = (next: unknown) => { configured.push(next) }
        return 'pageId' in target ? createElement(PageArtifactOverview, {
          workspaceRoot: '/workspace', pageId: target.pageId, refreshKey,
          onDevelopmentAction: onAction, onConfigureApi: onConfigure,
          onShowDesign: () => undefined, onShowFiles: () => undefined, catalog: emptyPageCatalog, onEndpointSelect: () => undefined,
          onConfirmPlan: () => undefined, onShowGenerationDetails: () => undefined, onModifyPage: async () => undefined
        }) : createElement(EndpointArtifactOverview, {
          workspaceRoot: '/workspace', target, refreshKey,
          onAction, onConfigure, onConfirmPlan: () => undefined, onModify: async () => undefined,
          onShowDetails: () => undefined, onDebug: () => undefined, onShowFiles: () => undefined
        })
      }
      for (let reopen = 0; reopen < 2; reopen++) {
        await act(async () => { mounted = create(view()) })
        assert.match(JSON.stringify(mounted!.toJSON()), /接口映射需要检测/)
        assert.deepEqual(actions, [], '读取和重开不应启动开发')
        if (!reopen) await act(async () => mounted?.unmount())
      }
      const configure = mounted!.root.findAllByType(Button).find((node) => node.props.children === '配置映射')!
      await act(async () => configure.props.onClick())
      assert.deepEqual(configured, [{ ...api, label: 'GET /api/orders', method: 'GET', path: '/api/orders',
        designed: false, reason: '订单接口尚未绑定数据源字段。', status: 'pending' }])
      saved = true
      await act(async () => mounted!.update(view('mapping-saved')))
      assert.match(JSON.stringify(mounted!.toJSON()), /字段映射已完成，可在右侧查看/)
      assert.deepEqual(actions, [], '映射保存刷新不替用户确认并继续')
      const confirm = mounted!.root.findAllByType(Button).find((node) => node.props.children === '重新检测')!
      await act(async () => { await confirm.props.onClick() })
      assert.deepEqual(actions, [], '检测仍受阻时不能生成任务')
      assert.deepEqual(checks, [{ ...target, workspaceRoot: '/workspace', action: 'check_prerequisites' }])
      actionFailure = true
      const noticeCount = notices.length
      await act(async () => { await confirm.props.onClick() })
      assert.equal(notices.length, noticeCount + 1, '失败只提示一次，不能再追加确认失败提示')
      assert.equal(notices.at(-1), '当前应用正在执行任务，请等待停止或完成后重新检测。')
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /当前应用正在执行任务|继续检查未提交成功/)
      assert.equal(mounted!.root.findAllByType(Button).find((node) => node.props.children === '重新检测')!.props.disabled, false)
      actionFailure = false
      readFailure = true
      await act(async () => mounted!.update(view('read-failed')))
      assert.match(JSON.stringify(mounted!.toJSON()), /前置检查详情读取失败|真实读取错误/)
      readFailure = false
      const retry = mounted!.root.findAllByType(Button).find((node) => node.props.children === '重新读取')!
      await act(async () => retry.props.onClick())
      assert.match(JSON.stringify(mounted!.toJSON()), /重新检测/)
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /真实读取错误/)
      releaseAfterCheck = true
      await act(async () => mounted!.update(view('mapping-ready')))
      assert.match(JSON.stringify(mounted!.toJSON()), /当前步骤 · .*前置检查/)
      assert.match(JSON.stringify(mounted!.toJSON()), /待检测/)
      assert.deepEqual(actions, [], '保存映射不能自动生成或继续开发')
      awaitingConfirmation = true
      await act(async () => { await mounted!.root.findAllByType(Button)
        .find((node) => node.props.children === '重新检测')!.props.onClick() })
      assert.deepEqual(actions, [], '检测发现已有待确认计划时不能自动确认或开始 Build')
      assert.match(JSON.stringify(mounted!.toJSON()), /确认并执行任务/)
      await act(async () => mounted?.unmount())
      releaseAfterCheck = false
      awaitingConfirmation = false
      await act(async () => { mounted = create(view()) })
      releaseAfterCheck = true
      await act(async () => { await mounted!.root.findAllByType(Button)
        .find((node) => node.props.children === '重新检测')!.props.onClick() })
      assert.match(JSON.stringify(mounted!.toJSON()), /重新生成任务/)
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /接口映射需要检测/)
      assert.deepEqual(actions, [{ request: { ...target, action: 'redevelop' }, stage: 'planning' }],
        '明确检测通过后使用最新流程动作直接生成任务，不能使用检测前的 generate 动作')
      await act(async () => mounted?.unmount())
      mounted = undefined
    }
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

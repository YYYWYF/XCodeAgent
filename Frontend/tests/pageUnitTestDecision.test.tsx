import { emptyPageDetails, emptyPageCatalog } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import UnitTestConfirmationPanel from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/UnitTestConfirmationPanel'
import { pageUnitTestConfirmationWorkflow } from '../src/renderer/src/components/AiChatPanel/pageDevelopmentPresentation'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'
import { Button } from 'antd'
import AgentErrorCard from '../src/renderer/src/components/AgentErrorCard'
import PageArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import EndpointArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/EndpointArtifactOverview'
import type { PageDevelopmentRequest, PageDevelopmentRuntime } from '../src/renderer/src/service/pageArtifacts'
import { buildWorkflowForwardedProps } from '../src/renderer/src/service/agUiAgent'
import RetryAdviceControls from '../src/renderer/src/components/AiChatPanel/components/RetryAdviceControls'

const workflow: WorkflowRunPayload = {
  runId: 'unit-test-run', threadId: 'unit-test-thread', events: [],
  summary: { phase: 'unit_test', status: 'requires_user_input',
    clarification: { mode: 'unit_test_confirmation', message: '构建检查已完成，可执行单测或跳过。' } }
}
const flow = { stage: 'unit_test', status: 'pending', action: 'unit_test' } as const

/** 只检查步骤条中的功能验收，避免把代码开发的勾或下方清单的通过文字当成步骤结果。 */
function verificationStep(html: string): string {
  const step = html.match(/<li\b[^>]*>[\s\S]*?<\/li>/g)?.find((item) => item.includes('<strong>功能验收</strong>'))
  assert.ok(step)
  return step
}

test('重复消息只按当前目标和原生门禁隐藏，不把其他会话的确认一起隐藏', () => {
  const target = { type: 'page', pageId: 'orders', label: '订单' } as const
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, target, 'orders'), workflow)
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, target, 'other'), undefined)
  assert.equal(pageUnitTestConfirmationWorkflow(workflow, undefined, 'orders'), undefined)
  for (const status of ['running', 'completed', 'stopped']) {
    assert.equal(pageUnitTestConfirmationWorkflow({ ...workflow,
      summary: { ...workflow.summary, status } }, target, 'orders'), undefined)
  }
})

test('没有会话也能重开页面验收和页面或接口的单测选择，提交各自独立的决定', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const api = { apiContractId: 'orders-api', endpointId: 'list' }
  try {
    for (const target of [{ pageId: 'orders' }, api] as const) {
      for (const decision of ['run', 'skip'] as const) {
        const actions: Array<{ request: PageDevelopmentRequest; stage?: PageDevelopmentRuntime['stage'] }> = []
        let status = 'pending'
        let awaitingVerification = 'pageId' in target
        globalThis.fetch = async (url, init) => {
          const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
          const mapping = String(url).includes('endpoint-designs')
          const key = mapping ? 'endpointDesigns' : 'pageArtifact'
          const payload = mapping ? { status: 'completed', detail: { ...api, status: 'pending' } }
            : { status: 'completed', overview: {
              ...('pageId' in target ? { page: { id: target.pageId, name: '订单', path: '/orders',
                description: '', goal: '', ...emptyPageDetails(), confirmationStatus: 'confirmed' }, endpoints: [], entities: [] }
                : { endpoint: { ...api, name: '订单接口', contractName: '订单', method: 'GET', path: '/orders', summary: '' } }),
              tasks: [], files: [], taskPlanAvailable: false, issues: {},
              flow: awaitingVerification ? { stage: 'feature_verification', action: 'verify', status }
                : { ...flow, status }, progress: { prerequisiteStatus: 'passed',
                unitTestStatus: status === 'passed' ? 'completed' : status }
            } }
          const events = [
            { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
            { type: 'STATE_SNAPSHOT', snapshot: { [key]: payload } },
            { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { [key]: payload } }
          ]
          return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
            headers: { 'Content-Type': 'text/event-stream' }
          })
        }
        /** 无会话或工作流输入，概览从独立 AG-UI 读取本产物的文件状态。 */
        const view = (refreshKey = '') => {
          const onAction = async (request: PageDevelopmentRequest, _label: string, stage?: PageDevelopmentRuntime['stage']) => {
            actions.push({ request, stage }); return true
          }
          return 'pageId' in target ? createElement(PageArtifactOverview, {
            workspaceRoot: '/workspace', pageId: target.pageId, refreshKey,
            onDevelopmentAction: onAction, onShowDesign: () => undefined, onShowFiles: () => undefined,
            catalog: emptyPageCatalog, onEndpointSelect: () => undefined, onConfirmPlan: () => undefined,
            onShowGenerationDetails: () => undefined, onModifyPage: async () => undefined
          }) : createElement(EndpointArtifactOverview, {
            workspaceRoot: '/workspace', target, refreshKey, onAction, onConfigure: () => undefined,
            onConfirmPlan: () => undefined, onModify: async () => undefined, onShowDetails: () => undefined,
            onDebug: () => undefined, onShowFiles: () => undefined
          })
        }
        if (awaitingVerification) {
          await act(async () => { mounted = create(view()) })
          const panel = mounted!.root.findByType(UnitTestConfirmationPanel)
          assert.deepEqual(panel.findAllByType(Button).map((button) => button.props.children),
            ['执行功能验收', '跳过功能验收'])
          assert.deepEqual(actions, [])
          await act(async () => panel.props.onSubmit(decision))
          assert.deepEqual(actions.splice(0), [{
            request: { ...target, action: 'verify', verificationDecision: decision }, stage: 'feature_verification'
          }])
          await act(async () => mounted?.unmount())
          awaitingVerification = false
        }
        for (let reopen = 0; reopen < 2; reopen++) {
          await act(async () => { mounted = create(view()) })
          assert.equal(mounted!.root.findAllByType(UnitTestConfirmationPanel).length, 1)
          assert.deepEqual(actions, [], '重开卡片不能执行或跳过测试')
          if (!reopen) await act(async () => mounted?.unmount())
        }
        await act(async () => mounted!.root.findByType(UnitTestConfirmationPanel).props.onSubmit(decision))
        assert.deepEqual(actions, [{ request: { ...target, action: 'unit_test', unitTestDecision: decision }, stage: 'unit_test' }])
        const forwarded = buildWorkflowForwardedProps({ editorMode: 'frontend', pageDevelopment: actions[0].request })
        assert.deepEqual(forwarded.pageDevelopment, actions[0].request)
        assert.equal(forwarded.resumeReference, undefined)
        assert.equal(forwarded.clarificationAnswers, undefined)
        for (const completed of ['passed', 'skipped']) {
          status = completed
          await act(async () => mounted!.update(view(completed)))
          assert.equal(mounted!.root.findAllByType(UnitTestConfirmationPanel).length, 0)
          assert.match(JSON.stringify(mounted!.toJSON()), /完成开发/)
        }
        await act(async () => mounted?.unmount())
        mounted = undefined
      }
    }
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

test('停止后展示已保存的进度，继续验收仍沿原执行动作提交', async () => {
  const restore = installRendererDom()
  const decisions: string[] = []
  const row = { id: 'browse.list', title: '显示列表', status: 'passed' as const, detail: '已核对', evidence: [] }
  const view = createElement(PageDevelopmentFlow, {
    flow: { stage: 'feature_verification', action: 'verify', status: 'pending',
      verification: { id: 'report', pageId: 'orders', elapsedMs: 23000, reviewed: false, error: '',
        rows: [row, { ...row, id: 'browse.count', title: '显示数量', status: 'pending', detail: '' }] } },
    onAction: () => assert.fail('不能重新发起整页验收'),
    onVerificationDecision: async (decision) => { decisions.push(decision); return true }
  })
  let mounted: ReactTestRenderer | undefined
  try {
    const html = renderToStaticMarkup(view)
    assert.match(html, /已检查 1 \/ 2 项/)
    assert.match(html, /已通过[\s\S]*等待中[\s\S]*已保存验收进度/)
    assert.doesNotMatch(html, /执行功能验收|重新验收|执行单元测试/)
    await act(async () => { mounted = create(view) })
    const panel = mounted!.root.findByType(UnitTestConfirmationPanel)
    const buttons = panel.findAllByType(Button)
    assert.deepEqual(buttons.map((button) => button.props.children), ['继续验收', '跳过功能验收'])
    assert.deepEqual(decisions, [])
    await act(async () => { buttons[0].props.onClick() })
    assert.deepEqual(decisions, ['run'])
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('跳过功能验收保留独立状态，未通过或没有验收记录时不能显示为通过', () => {
  const props = { onAction: () => undefined, onUnitTestDecision: async () => true,
    onVerificationDecision: async () => true }
  for (const stage of ['unit_test', 'completed'] as const) {
    const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, { ...props,
      flow: { ...flow, stage, verificationSkipped: true, action: stage === 'completed' ? null : 'unit_test' }
    }))
    assert.match(html, /功能验收[\s\S]*?已跳过/)
    assert.doesNotMatch(html, /已通过|功能验收清单|执行功能验收/)
    if (stage === 'unit_test') assert.match(html, /执行单元测试/)
  }
  const failed = renderToStaticMarkup(createElement(PageDevelopmentFlow, { ...props,
    flow: { stage: 'feature_verification', action: 'verify', status: 'failed', failureReason: '验收中断' }
  }))
  assert.match(failed, /重试/)
  assert.match(failed, /跳过功能验收/)
})

test('功能验收失败建议只用于本次重验，原快速重试与首次选择不携带建议', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const decisions: Array<{ decision: string; advice?: string }> = []
  let quickRetries = 0
  try {
    await act(async () => {
      mounted = create(createElement(PageDevelopmentFlow, {
        flow: { stage: 'feature_verification', action: 'verify', status: 'failed', failureReason: '验收中断' },
        onAction: () => { quickRetries++ },
        onVerificationDecision: async (decision, advice) => { decisions.push({ decision, advice }); return true },
        onUnitTestDecision: async () => true
      }))
    })
    await act(async () => mounted!.root.findByType(RetryAdviceControls).props.onSubmit('核对空状态'))
    assert.deepEqual(decisions, [{ decision: 'run', advice: '核对空状态' }])
    await act(async () => mounted!.root.findByType(AgentErrorCard).props.onRetry())
    assert.equal(quickRetries, 0, '验收快速重试仍走原 run 决策')
    assert.deepEqual(decisions, [
      { decision: 'run', advice: '核对空状态' }, { decision: 'run', advice: undefined }
    ])
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
  const initial = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'feature_verification', action: 'verify', status: 'pending' },
    onAction: () => undefined, onVerificationDecision: async () => true
  }))
  assert.doesNotMatch(initial, /补充建议/)
})

test('本次已验完即显示完成勾，其他页面的等待状态不覆盖本次通过、核对或跳过', () => {
  const row = { id: 'browse.list', title: '显示列表', status: 'passed' as const, detail: '已核对', evidence: [] }
  const report = { id: 'report', pageId: 'orders', elapsedMs: 23000, reviewed: false, error: '', rows: [row] }
  const props = { onAction: () => undefined, onUnitTestDecision: async () => true,
    criteria: [row, { id: 'view.detail', title: '展示订单', waitingFor: ['订单详情页'] }] }
  for (const next of [flow, { stage: 'completed', status: 'completed', action: null } as const]) {
    const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
      ...props, flow: { ...next, verification: report }
    }))
    const step = verificationStep(html)
    assert.match(step, /anticon-check/)
    assert.match(step, /本次已通过/)
    assert.doesNotMatch(step, /部分暂缓/)
    assert.doesNotMatch(html, /功能验收清单|仅看问题|显示列表/)
    if (next.stage === 'unit_test') assert.match(html, /执行单元测试/)
  }
  const reviewed = { ...report, reviewed: true, rows: [{ ...row, status: 'review' as const }] }
  const manual = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, flow: { ...flow, verification: reviewed }
  }))
  assert.match(verificationStep(manual), /anticon-check[\s\S]*已人工核对/)
  assert.doesNotMatch(manual, /已通过|功能验收清单|仅看问题/)
  const skipped = verificationStep(renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, flow: { ...flow, verificationSkipped: true }
  })))
  assert.match(skipped, /anticon-minus[\s\S]*已跳过/)
  assert.doesNotMatch(skipped, /anticon-check/)
  const blocked = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, flow: { stage: 'feature_verification', status: 'blocked', action: 'verify',
      verification: { ...reviewed, reviewed: false } }
  }))
  assert.doesNotMatch(verificationStep(blocked), /anticon-check/)
  assert.match(blocked, /功能验收清单[\s\S]*显示列表[\s\S]*重新验收/)
  assert.doesNotMatch(blocked, /执行单元测试/)
})

test('整页功能暂缓时直接选择单测，关联页完成验收后同步步骤状态', () => {
  const props = { flow, onAction: () => undefined, onUnitTestDecision: async () => true }
  const row = { id: 'view.detail', title: '展示订单' }
  const waiting = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, criteria: [{ ...row, waitingFor: ['订单详情页'] }]
  }))
  assert.match(waiting, /暂缓验收[\s\S]*执行单元测试/)
  assert.match(verificationStep(waiting), /anticon-minus/)
  assert.doesNotMatch(verificationStep(waiting), /anticon-check/)
  assert.doesNotMatch(waiting, /已通过|已跳过|执行功能验收|无有效记录/)
  const passed = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, criteria: [{ ...row, verificationPage: '订单详情页', result: 'passed' }]
  }))
  assert.match(passed, /功能验收[\s\S]*已通过/)
  assert.match(verificationStep(passed), /anticon-check/)
})

test('左侧单测步骤展示原说明和执行／跳过按钮，不搬卡片外框或重复继续按钮', () => {
  const props = { flow, onAction: () => undefined,
    onUnitTestDecision: async () => true }
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, props))
  for (const label of ['构建检查已完成', '执行单元测试', '不执行单元测试']) {
    assert.ok(html.includes(label), label)
  }
  assert.doesNotMatch(html, /workflow-run-card|工作流执行|待确认事项|继续单元测试/)
  const live = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    ...props, runtime: { stage: 'unit_test' }
  }))
  assert.match(live, /正在测试/)
  assert.doesNotMatch(live, /不执行单元测试/)
})

test('单测失败重开同时显示错误重试卡和跳过按钮，分别提交执行和跳过决定', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const decisions: string[] = []
  const props = {
    flow: { ...flow, status: 'failed' as const },
    onAction: () => { throw new Error('单测重试必须明确提交执行决定') },
    onUnitTestDecision: async (decision: 'run' | 'skip') => { decisions.push(decision); return true }
  }
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, props)) })
    const card = mounted!.root.findByType(AgentErrorCard)
    assert.equal(card.props.title, '单元测试失败')
    assert.match(card.props.error, /单元测试未通过或执行中断/)
    assert.equal(mounted!.root.findAllByType(UnitTestConfirmationPanel).length, 0)
    await act(async () => card.props.onRetry())
    const skip = mounted!.root.findAllByType(Button).find((button) => button.props.children === '不执行单元测试')
    assert.ok(skip)
    await act(async () => skip.props.onClick())
    assert.deepEqual(decisions, ['run', 'skip'])
    await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props,
      issue: { stage: 'unit_test', message: '修复规划失败：Connection error.' },
      submitting: true
    })))
    assert.match(mounted!.root.findByType(AgentErrorCard).props.error, /Connection error/)
    assert.equal(mounted!.root.findByType(AgentErrorCard).props.retryDisabled, true)
    assert.equal(mounted!.root.findAllByType(Button).find((button) =>
      button.props.children === '不执行单元测试')?.props.disabled, true)
    assert.equal(mounted!.root.findAllByType(Button).find((button) =>
      button.props.children === '不执行单元测试')?.props.loading, true)
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /可以选择跳过/)
    await act(async () => mounted!.update(createElement(PageDevelopmentFlow, { ...props,
      flow: { ...flow, status: 'passed' }
    })))
    assert.equal(mounted!.root.findAllByType(AgentErrorCard).length, 0)
    assert.match(JSON.stringify(mounted!.toJSON()), /完成开发/)
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('执行和跳过沿用原决定值，提交中锁住双按钮，失败保留选择且不改稳定状态', async () => {
  const restore = installRendererDom()
  try {
    for (const decision of ['run', 'skip'] as const) {
      let mounted: ReactTestRenderer | undefined
      let finish!: (result: boolean) => void
      const result = new Promise<boolean>((resolve) => { finish = resolve })
      const calls: string[] = []
      const placement: boolean[] = []
      /** 稳定回调只记录选择面板的实际挂载和卸载。 */
      const visibility = (visible: boolean): void => { placement.push(visible) }
      const progress = { prerequisiteStatus: 'passed', unitTestStatus: 'pending' } as const
      try {
        await act(async () => {
          mounted = create(createElement(PageDevelopmentFlow, {
            flow, progress, onAction: () => { throw new Error('单测选择不能重开页面开发') },
            onUnitTestDecisionVisibilityChange: visibility,
            onUnitTestDecision: (value) => { calls.push(value); return result }
          }))
        })
        assert.deepEqual(placement, [true])
        await act(async () => {
          mounted!.root.findByType(UnitTestConfirmationPanel).props.onSubmit(decision)
        })
        assert.deepEqual(calls, [decision])
        assert.equal(mounted!.root.findByType(UnitTestConfirmationPanel).props.disabled, true)
        assert.equal(mounted!.root.findByType(UnitTestConfirmationPanel).props.submittingDecision, decision)
        await act(async () => {
          mounted!.root.findByType(UnitTestConfirmationPanel).props.onSubmit(decision)
        })
        assert.equal(calls.length, 1)
        await act(async () => { finish(false) })
        assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /单元测试选择未提交成功/)
        assert.equal(mounted!.root.findByType(UnitTestConfirmationPanel).props.disabled, false)
        assert.equal(progress.unitTestStatus, 'pending')
        await act(async () => mounted!.update(createElement(PageDevelopmentFlow, {
          flow, progress, onAction: () => undefined,
          onUnitTestDecisionVisibilityChange: visibility,
          onUnitTestDecision: async () => { throw new Error('单测命令启动失败：测试依赖缺失') }
        })))
        await act(async () => mounted!.root.findByType(UnitTestConfirmationPanel).props.onSubmit(decision))
        assert.match(JSON.stringify(mounted!.toJSON()), /测试依赖缺失/)
        assert.equal(progress.unitTestStatus, 'pending')
      } finally {
        finish(false)
        await act(async () => mounted?.unmount())
        assert.deepEqual(placement, [true, false])
      }
    }
  } finally {
    restore()
  }
})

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

const workflow: WorkflowRunPayload = {
  runId: 'unit-test-run', threadId: 'unit-test-thread', events: [],
  summary: { phase: 'unit_test', status: 'requires_user_input',
    clarification: { mode: 'unit_test_confirmation', message: '构建检查已完成，可执行单测或跳过。' } }
}
const flow = { stage: 'unit_test', status: 'pending', action: 'unit_test' } as const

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

test('没有会话也能重开页面和接口的单测选择，提交包含完整产物身份和明确决定', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const api = { apiContractId: 'orders-api', endpointId: 'list' }
  try {
    for (const target of [{ pageId: 'orders' }, api] as const) {
      for (const decision of ['run', 'skip'] as const) {
        const actions: Array<{ request: PageDevelopmentRequest; stage?: PageDevelopmentRuntime['stage'] }> = []
        let status = 'pending'
        globalThis.fetch = async (url, init) => {
          const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
          const mapping = String(url).includes('endpoint-designs')
          const key = mapping ? 'endpointDesigns' : 'pageArtifact'
          const payload = mapping ? { status: 'completed', detail: { ...api, status: 'pending' } }
            : { status: 'completed', overview: {
              ...('pageId' in target ? { page: { id: target.pageId, name: '订单', path: '/orders',
                description: '', goal: '', informationItems: [], confirmationStatus: 'confirmed' }, endpoints: [] }
                : { endpoint: { ...api, name: '订单接口', contractName: '订单', method: 'GET', path: '/orders', summary: '' } }),
              tasks: [], files: [], taskPlanAvailable: false, issues: {},
              flow: { ...flow, status }, progress: { prerequisiteStatus: 'passed',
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
            onEndpointSelect: () => undefined, onConfirmPlan: () => undefined,
            onShowGenerationDetails: () => undefined, onModifyPage: async () => undefined
          }) : createElement(EndpointArtifactOverview, {
            workspaceRoot: '/workspace', target, refreshKey, onAction, onConfigure: () => undefined,
            onConfirmPlan: () => undefined, onModify: async () => undefined, onShowDetails: () => undefined,
            onDebug: () => undefined, onShowFiles: () => undefined
          })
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

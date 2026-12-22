import { emptyPageDetails, emptyPageCatalog } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { Input } from 'antd'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import PageArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import EndpointArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/EndpointArtifactOverview'
import AgentErrorCard from '../src/renderer/src/components/AgentErrorCard'
import { pageDevelopmentEntryPhase } from '../src/renderer/src/components/AiChatPanel/pageDevelopmentPresentation'
import type { PageDevelopmentRequest } from '../src/renderer/src/service/pageArtifacts'
import { installRendererDom } from './rendererDomHarness'

test('页面与接口错误卡仅提交原批量动作，计数排除成功与不可重试任务并保留提交锁', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const endpoint = { apiContractId: 'sales', endpointId: 'orders' }
  try {
    for (const subject of ['page', 'endpoint'] as const) {
      const requests: PageDevelopmentRequest[] = []
      let retryable = true
      let finish: (value: boolean) => void = () => undefined
      /** 记录真实概览组件提交的产物身份，不执行开发模型。 */
      const execute = async (request: PageDevelopmentRequest): Promise<boolean> => {
        requests.push(request)
        return new Promise<boolean>((resolve) => { finish = resolve })
      }
      globalThis.fetch = async (url, init) => {
        const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
        const mapping = String(url).includes('endpoint-designs')
        const key = mapping ? 'endpointDesigns' : 'pageArtifact'
        const payload = mapping ? { status: 'completed', detail: null } : {
          status: 'completed', overview: {
            page: { id: 'orders', name: '订单', path: '/orders', ...emptyPageDetails(), confirmationStatus: 'confirmed' },
            endpoint: { ...endpoint, name: '订单接口', contractName: '订单', method: 'GET', path: '/orders' },
            buildExecutionRunId: 'source', taskPlanAvailable: true, files: [], endpoints: [], entities: [], issues: {},
            tasks: [
              { id: 'first', title: '第一个失败任务', status: 'failed', retryable, retryAdviceAvailable: true },
              { id: 'second', title: '第二个失败任务', status: 'failed', retryable },
              { id: 'blocked', title: '待确认任务', status: 'failed', retryable: false },
              { id: 'done', title: '成功任务', status: 'completed', retryable: true }
            ],
            flow: { stage: 'build', status: 'failed', action: 'continue_build', failureReason: '任务失败' }
          }
        }
        const events = [
          { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
          { type: 'STATE_SNAPSHOT', snapshot: { [key]: payload } },
          { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { [key]: payload } }
        ]
        return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
          headers: { 'Content-Type': 'text/event-stream' }
        })
      }
      /** 页面和接口都挂载生产概览，刷新仍读取当前文件投影。 */
      const render = (refreshKey = '') => subject === 'page' ? createElement(PageArtifactOverview, {
        workspaceRoot: '/workspace', pageId: 'orders', refreshKey, onDevelopmentAction: execute,
        onShowDesign: () => undefined, onShowFiles: () => undefined, catalog: emptyPageCatalog, onEndpointSelect: () => undefined,
        onConfirmPlan: () => undefined, onShowGenerationDetails: () => undefined, onModifyPage: async () => undefined
      }) : createElement(EndpointArtifactOverview, {
        workspaceRoot: '/workspace', target: endpoint, refreshKey, onAction: execute,
        onConfirmPlan: () => undefined, onModify: async () => undefined, onShowDetails: () => undefined,
        onConfigure: () => undefined, onDebug: () => undefined, onShowFiles: () => undefined
      })
      await act(async () => { mounted = create(render()) })
      assert.equal(mounted!.root.findByType(AgentErrorCard).props.retryLabel, '重试全部失败任务（2）')
      await act(async () => mounted!.root.findByType(AgentErrorCard).props.onRetry())
      assert.deepEqual(requests, [{ ...(subject === 'page' ? { pageId: 'orders' } : endpoint),
        action: 'retry_failed_tasks', sourceRunId: 'source' }])
      assert.equal(mounted!.root.findByType(AgentErrorCard).props.retryDisabled, true)
      assert.equal(pageDevelopmentEntryPhase(requests[0]), 'build')
      await act(async () => { finish(true) })
      const identity = subject === 'page' ? { pageId: 'orders' } : endpoint
      /** 仅使用任务行自己的按钮，不把建议混入错误卡的批量重试。 */
      const taskButton = (label: string) => mounted!.root.findAllByType('button')
        .find((item) => item.props['aria-label'] === label)!
      const adviceButton = taskButton('补充重试建议：第一个失败任务')
      assert.equal(taskButton('补充重试建议：第二个失败任务'), undefined)
      await act(async () => adviceButton.props.onClick())
      /** 定位共用建议表单，验证提交前仅修改本地输入。 */
      const input = () => mounted!.root.findByType(Input.TextArea)
      assert.equal(input().props.maxLength, 4000)
      await act(async () => input().props.onChange({ target: { value: ' 核对空值处理 ' } }))
      assert.equal(requests.length, 1)
      /** 按表单中的提交文字查找实际宿主按钮。 */
      const submit = () => mounted!.root.findAllByType('button').find((item) =>
        item.findAllByType('span').some((span) => span.children.join('') === '重试任务'))!
      await act(async () => submit().props.onClick())
      assert.deepEqual(requests.at(-1), { ...identity, action: 'retry_task', taskId: 'first',
        sourceRunId: 'source', retryAdvice: '核对空值处理' })
      await act(async () => { finish(true) })
      await act(async () => taskButton('补充重试建议：第一个失败任务').props.onClick())
      assert.equal(input().props.value, '')
      await act(async () => input().props.onChange({ target: { value: ' \n ' } }))
      await act(async () => submit().props.onClick())
      assert.deepEqual(requests.at(-1), { ...identity, action: 'retry_task', taskId: 'first', sourceRunId: 'source' })
      await act(async () => { finish(true) })
      retryable = false
      await act(async () => mounted!.update(render('no-retryable-tasks')))
      assert.equal(mounted!.root.findByType(AgentErrorCard).props.retryLabel, '继续开发')
      await act(async () => mounted!.root.findByType(AgentErrorCard).props.onRetry())
      assert.equal(requests.at(-1)?.action, 'continue_build')
      await act(async () => { finish(true) })
      await act(async () => mounted!.unmount())
      mounted = undefined
    }
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

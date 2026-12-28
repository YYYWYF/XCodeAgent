import { emptyPageDetails, emptyPageCatalog } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import { developmentIssue } from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentIssue'
import { AgUiRunError } from '../src/renderer/src/service/agUiAgent'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { installRendererDom } from './rendererDomHarness'
import PageArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import EndpointArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/EndpointArtifactOverview'
import AgentErrorCard from '../src/renderer/src/components/AgentErrorCard'

test('页面和接口的生成及单测失败保留 HTTP 错误，重读不清除、再次执行清除', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  let mounted: ReactTestRenderer | undefined
  const target = { apiContractId: 'articles', endpointId: 'list' }
  const cases = (['page', 'endpoint'] as const).flatMap((subject) =>
    (['planning', 'unit_test'] as const).map((stage) => ({ subject, stage })))
  let fail!: (reason: Error) => void
  let calls = 0
  /** 延迟失败模拟真实请求，让测试观察重新执行期间旧错误已经清除。 */
  const execute = (): Promise<boolean> => {
    calls += 1
    return new Promise((_resolve, reject) => { fail = reject })
  }
  try {
    for (const { subject, stage } of cases) {
      const failure = new AgUiRunError('模型服务返回 HTTP 521。', { workflow: {
        runId: 'failed-run', threadId: 'thread',
        events: [{ type: 'workflow.node.started', nodeName: stage === 'planning' ? 'prepare_build_tasks' : 'unit_test' }],
        summary: { status: 'failed', phase: 'failed' }
      } })
      globalThis.fetch = async (url, init) => {
        const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
        const mapping = String(url).includes('endpoint-designs')
        const key = mapping ? 'endpointDesigns' : 'pageArtifact'
        const payload = mapping ? {
          schemaVersion: 1, threadId: request.threadId, runId: request.runId, status: 'completed',
          detail: { ...target, status: 'confirmed', design: {
            implementationDescription: '查询文章', databaseOperation: 'select', requestMappings: [], responseMappings: []
          } }
        } : { status: 'completed', overview: {
          ...(subject === 'page' ? { page: { id: 'articles', name: '文章', path: '/articles',
            description: '', goal: '', ...emptyPageDetails(), confirmationStatus: 'confirmed' }, endpoints: [], entities: [] }
            : { endpoint: { ...target, name: '查询文章', contractName: '文章', method: 'GET', path: '/api/articles', summary: '' } }),
          tasks: [], files: [], issues: {}, taskPlanAvailable: false,
          flow: { stage, status: 'pending', action: stage === 'planning' ? 'generate' : 'unit_test' }
        } }
        const events = [
          { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
          { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { [key]: payload } }
        ]
        return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
          headers: { 'Content-Type': 'text/event-stream' }
        })
      }
      const component = subject === 'page' ? createElement(PageArtifactOverview, {
        workspaceRoot: '/workspace', pageId: 'articles', onDevelopmentAction: execute,
        onShowDesign: () => undefined, onShowFiles: () => undefined, catalog: emptyPageCatalog, onEndpointSelect: () => undefined,
        onConfirmPlan: () => undefined, onShowGenerationDetails: () => undefined, onModifyPage: async () => undefined
      }) : createElement(EndpointArtifactOverview, {
        workspaceRoot: '/workspace', target, onAction: execute,
        onConfirmPlan: () => undefined, onModify: async () => undefined, onShowDetails: () => undefined,
        onConfigure: () => undefined, onDebug: () => undefined, onShowFiles: () => undefined
      })
      await act(async () => { mounted = create(component) })
      await act(async () => mounted!.root.findByType(PageDevelopmentFlow).props.onAction())
      await act(async () => fail(failure))
      // 请求结束会自动重读文件；错误仍留在当前步骤，不依赖全局浮层寿命。
      const card = mounted!.root.findByType(AgentErrorCard)
      assert.equal(card.props.title, stage === 'planning' ? '生成任务失败' : '单元测试失败')
      assert.match(card.props.error, /HTTP 521/)
      // 概览重读仍为待处理时，当前步骤的失败徽标应与错误卡同步。
      assert.match(JSON.stringify(mounted!.toJSON()), /workbench-change-badge [^"]*is-failed/)
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /任务尚未生成完成，可以继续生成/)
      if (stage === 'unit_test') {
        assert.match(JSON.stringify(mounted!.toJSON()), /不执行单元测试/)
        assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /可以选择跳过/)
      }
      assert.equal(mounted!.root.findAllByType('button').filter((node) =>
        String(node.props.className).includes('agent-error-card-retry')).length, 1)
      await act(async () => card.props.onRetry())
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /HTTP 521/)
      assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /workbench-change-badge [^"]*is-failed/)
      await act(async () => fail(failure))
      await act(async () => mounted?.unmount())
    }
    assert.equal(calls, 8)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

test('已完成代码成果推进到单测后，不再展示旧 Build 请求的中断错误', () => {
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'unit_test', status: 'pending', action: 'unit_test' },
    issue: { stage: 'build', message: '旧请求未收到结束回执' },
    progress: { prerequisiteStatus: 'passed', unitTestStatus: 'pending' },
    onAction: () => undefined
  }))
  assert.match(html, /代码开发[\s\S]*?已完成/)
  assert.match(html, /等待单元测试/)
  assert.doesNotMatch(html, /旧请求|开发操作未完成/)
})

test('同一步骤请求失败保留实际原因与当前重试操作，详情位于步骤区域内', () => {
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'planning', status: 'partial', action: 'continue_generation' },
    issue: { stage: 'planning', message: '订单页面任务生成失败：模型连接超时' },
    onAction: () => undefined
  }))
  assert.match(html, /page-development-current[\s\S]*?agent-error-card[\s\S]*模型连接超时/)
  assert.match(html, /重试/)
  assert.doesNotMatch(html, />继续生成<|任务尚未生成完成，可以继续生成/)
  assert.doesNotMatch(html, /ant-alert|开发操作未完成/)
})

test('任务计划成功落盘等待确认后，旧生成请求的错误不覆盖确认成果', () => {
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' },
    issue: { stage: 'planning', message: '请求传输中断' }, onAction: () => undefined
  }))
  assert.match(html, /确认并执行任务/)
  assert.doesNotMatch(html, /请求传输中断/)
})

test('确认计划后 Build 失败使用失败快照的真实步骤，不归错到生成任务', () => {
  const issue = developmentIssue(new AgUiRunError('订单页面编译失败', { workflow: {
    runId: 'new-run', threadId: 'new-thread', events: [], summary: { status: 'failed', phase: 'build' }
  } }), 'planning')
  assert.equal(issue.stage, 'build')
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'build', status: 'failed', action: 'continue_build' }, issue,
    onAction: () => undefined
  }))
  assert.match(html, /订单页面编译失败/)
  assert.match(html, /继续开发/)
})

test('从头开发生成失败不能被旧 Build 的单测入口遮住，最终失败帧仍定位真实节点', () => {
  const issue = developmentIssue(new AgUiRunError('任务生成失败：模型连接超时', { workflow: {
    runId: 'restart-run', threadId: 'restart-thread',
    events: [{ type: 'workflow.node.started', nodeName: 'prepare_build_tasks' }],
    summary: { status: 'failed', phase: 'failed' }
  } }), 'prerequisites', true)
  assert.equal(issue.stage, 'planning')
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'unit_test', status: 'pending', action: 'unit_test' }, issue,
    progress: { prerequisiteStatus: 'passed', unitTestStatus: 'pending' },
    onUnitTestDecision: async () => true, onAction: () => undefined
  }))
  assert.match(html, /当前步骤 · 生成任务/)
  assert.match(html, /任务生成失败：模型连接超时/)
  assert.doesNotMatch(html, /等待单元测试|执行单元测试|不执行单元测试/)
  const build = [...html.matchAll(/<li\b[^>]*>[\s\S]*?<\/li>/g)]
    .find((match) => match[0].includes('<strong>代码开发</strong>'))?.[0]
  assert.ok(build)
  assert.match(build, /未开始/)
})

test('请求已开始下一步时，不提前把尚未确认的步骤画成已完成', () => {
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'planning', status: 'awaiting_confirmation', action: 'confirm' },
    progress: { prerequisiteStatus: 'passed', unitTestStatus: 'pending' },
    runtime: { stage: 'build' }, onAction: () => undefined
  }))
  const planning = [...html.matchAll(/<li\b[^>]*>[\s\S]*?<\/li>/g)]
    .find((match) => match[0].includes('<strong>生成任务</strong>'))?.[0]
  assert.ok(planning)
  const classes = planning.match(/^<li[^>]*class="([^"]*)"/)?.[1] || ''
  assert.equal(classes.split(' ').some((name) => name.endsWith('-done')), false)
  assert.match(html, /正在开发/)
})

test('从旧单测步骤重新开始生成时，旧代码完成勾选不属于本轮', () => {
  const html = renderToStaticMarkup(createElement(PageDevelopmentFlow, {
    flow: { stage: 'unit_test', status: 'pending', action: 'unit_test' },
    progress: { prerequisiteStatus: 'passed', unitTestStatus: 'pending' },
    runtime: { stage: 'planning' }, onAction: () => undefined
  }))
  const steps = [...html.matchAll(/<li\b[^>]*>[\s\S]*?<\/li>/g)]
  const build = steps.find((match) => match[0].includes('<strong>代码开发</strong>'))?.[0]
  assert.ok(build)
  assert.match(build, /未开始/)
  assert.doesNotMatch(build.match(/^<li[^>]*>/)?.[0] || '', /-done/)
  assert.match(html, /正在生成/)
  assert.doesNotMatch(html, /等待单元测试/)
})

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { act, create, type ReactTestRenderer } from 'react-test-renderer'
import { AgUiChatSession, type IntegrationTestCheckRecord, type ProcessStepRecord } from '../src/renderer/src/service/agUiAgent'
import { beginDevelopmentProcess, developmentProcessSnapshot, endDevelopmentProcess,
  receiveDevelopmentTestProcess } from '../src/renderer/src/service/developmentProcess'
import PageDevelopmentFlow from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageDevelopmentFlow'
import { installRendererDom } from './rendererDomHarness'

const target = { workspaceRoot: '/workspace', type: 'page' as const, targetId: 'orders' }
const scope = { type: 'page', targetId: 'orders' }

/** 构造原 agent-process 单测检查项，测试不引入另一套事件或任务结构。 */
function step(overrides: Partial<ProcessStepRecord> = {}): ProcessStepRecord {
  return { id: 'workflow:unit_test', kind: 'workflow', nodeName: 'unit_test', attempt: 1,
    status: 'running', title: '执行单元测试', detail: '正在生成单元测试', sequence: 1, ...overrides }
}

const checks: IntegrationTestCheckRecord[] = [
  { id: 'frontend_test_generation', name: '前端单元测试生成', status: 'running', required: true,
    activeToolActivity: { callId: 'read-source', tool: 'read_file', status: 'running',
      message: '读取页面源码', path: '/frontend/src/Orders.tsx', category: 'read' } },
  { id: 'frontend_unit_tests', name: '前端单元测试', status: 'passed', required: true, passedTests: 8, totalTests: 8 },
  { id: 'backend_unit_tests', name: '后端单元测试', status: 'failed', required: true, evidence: '断言不匹配' }
]

test('单测检查按完整目标隔离，扫描不抹掉检查，修复和下一轮不会沿用旧检查', () => {
  beginDevelopmentProcess('unit-live', target.workspaceRoot)
  try {
    receiveDevelopmentTestProcess('unit-live', step({ checks }), scope)
    assert.equal(developmentProcessSnapshot(target)?.stage, 'unit_test')
    receiveDevelopmentTestProcess('unit-live', step({ detail: '正在扫描源码' }), scope)
    assert.equal(developmentProcessSnapshot(target)?.checks?.[1].passedTests, 8)
    assert.equal(developmentProcessSnapshot({ ...target, targetId: 'other' }), undefined)
    receiveDevelopmentTestProcess('unit-live', step({ status: 'completed' }), scope)
    assert.equal(developmentProcessSnapshot(target), undefined)
    receiveDevelopmentTestProcess('unit-live', step({ checks }), scope)
    assert.equal(developmentProcessSnapshot(target), undefined)
    receiveDevelopmentTestProcess('unit-live', step({ nodeName: 'unit_test_repair', detail: '正在修复测试' }), scope)
    assert.equal(developmentProcessSnapshot(target)?.checks, undefined)
    receiveDevelopmentTestProcess('unit-live', step({ attempt: 2 }), scope)
    assert.equal(developmentProcessSnapshot(target)?.attempt, 2)
    assert.equal(developmentProcessSnapshot(target)?.checks, undefined)
  } finally { endDevelopmentProcess('unit-live') }
  assert.equal(developmentProcessSnapshot(target), undefined)
})

test('同名接口按 Contract 隔离，只有当前请求能产生单测过程', () => {
  const endpoint = { workspaceRoot: '/workspace', type: 'endpoint' as const, targetId: 'list', apiContractId: 'orders' }
  const endpointScope = { type: 'endpoint', targetId: 'list', apiContractId: 'orders' }
  receiveDevelopmentTestProcess('unit-endpoint', step({ checks }), endpointScope)
  assert.equal(developmentProcessSnapshot(endpoint), undefined)
  beginDevelopmentProcess('unit-endpoint', endpoint.workspaceRoot)
  try {
    receiveDevelopmentTestProcess('unit-endpoint', step({ checks }), endpointScope)
    assert.equal(developmentProcessSnapshot(endpoint)?.checks?.length, 3)
    assert.equal(developmentProcessSnapshot({ ...endpoint, apiContractId: 'other' }), undefined)
    assert.equal(developmentProcessSnapshot({ ...endpoint, workspaceRoot: '/another' }), undefined)
    receiveDevelopmentTestProcess('unit-endpoint', step({ nodeName: 'integration_test', checks }), endpointScope)
    assert.equal(developmentProcessSnapshot(endpoint)?.nodeName, 'unit_test')
    receiveDevelopmentTestProcess('unit-endpoint', step({ status: 'requires_user_input' }), endpointScope)
    assert.equal(developmentProcessSnapshot(endpoint), undefined)
  } finally { endDevelopmentProcess('unit-endpoint') }
})

test('左侧五步条下复用原检查卡片，展示统计、工具活动和错误摘要入口', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  beginDevelopmentProcess('unit-render', target.workspaceRoot)
  try {
    await act(async () => { mounted = create(createElement(PageDevelopmentFlow, {
      flow: { stage: 'unit_test', status: 'pending', action: 'unit_test' },
      progress: { prerequisiteStatus: 'passed', unitTestStatus: 'pending' },
      runtime: { stage: 'unit_test', runId: 'unit-render' }, processTarget: target, onAction: () => undefined
    })) })
    await act(async () => receiveDevelopmentTestProcess('unit-render', step({ checks,
      detail: '检查项：命令执行失败，完整诊断不应重复成为上方大标题' }), scope))
    const rendered = JSON.stringify(mounted!.toJSON())
    assert.match(rendered, /当前步骤 · [\s\S]*单元测试/)
    assert.match(rendered, /测试检查步骤/)
    assert.match(rendered, /通过 8\/8 个测试/)
    assert.match(rendered, /读取页面源码/)
    assert.match(rendered, /复制错误[\s\S]*摘要/)
    assert.equal(mounted!.root.findAllByProps({ 'aria-current': 'step' })[0].findByType('strong').children[0], '单元测试')
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 1)
    const processHeader = mounted!.root.findByProps({ 'aria-label': '当前开发过程' }).findByType('header')
    assert.equal(processHeader.findAllByType('h3').length, 0)
    assert.equal(processHeader.findByType('p').children.join(''), '当前步骤 · 单元测试')
    await act(async () => receiveDevelopmentTestProcess('unit-render', step({ status: 'failed' }), scope))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '当前开发过程' }).length, 0)
  } finally {
    await act(async () => { endDevelopmentProcess('unit-render'); mounted?.unmount() })
    restore()
  }
})

test('官方 SDK 单测事件直接驱动左侧内存，结束、报错和断流均清空', async () => {
  const restore = installRendererDom()
  const originalFetch = globalThis.fetch
  try {
    for (const ending of ['finished', 'error', 'disconnect'] as const) {
      let sawLive = false
      globalThis.fetch = async (_url, init) => {
        const request = JSON.parse(String(init?.body)) as { runId: string; threadId: string }
        const encoder = new TextEncoder()
        return new Response(new ReadableStream({
          async start(controller) {
            /** 用标准 AG-UI 事件喂给官方客户端，不直接调用被测的内存接收器。 */
            const send = (event: unknown): void => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
            send({ type: 'RUN_STARTED', ...request })
            send({ type: 'CUSTOM', name: 'workflow-run', value: { ...request,
              summary: { phase: 'unit_test', status: 'running' }, events: [], state: {} } })
            send({ type: 'CUSTOM', name: 'agent-process', value: step({ checks }) })
            await new Promise((resolve) => setTimeout(resolve, 20))
            sawLive = developmentProcessSnapshot(target)?.checks?.[1].passedTests === 8
            if (ending === 'finished') send({ type: 'RUN_FINISHED', runId: request.runId, threadId: request.threadId })
            if (ending === 'error') send({ type: 'RUN_ERROR', message: '测试服务失败' })
            controller.close()
          }
        }), { headers: { 'Content-Type': 'text/event-stream' } })
      }
      const run = new AgUiChatSession().sendMessage('执行单元测试', {
        workspaceRoot: target.workspaceRoot, editorMode: 'frontend',
        pageDevelopment: { pageId: 'orders', action: 'unit_test', unitTestDecision: 'run' }
      })
      if (ending === 'finished') await run
      else await assert.rejects(run)
      assert.equal(sawLive, true, ending)
      assert.equal(developmentProcessSnapshot(target), undefined, ending)
    }
  } finally { globalThis.fetch = originalFetch; restore() }
})

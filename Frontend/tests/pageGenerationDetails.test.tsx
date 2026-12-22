import { emptyPageDetails, emptyPageCatalog } from './pageArtifactFixtures'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { Input } from 'antd'
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer'
import PageArtifactOverview from '../src/renderer/src/components/AiChatPanel/components/DevelopmentArtifactsPanel/PageArtifactOverview'
import { BuildExecutionTaskList } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/BuildExecutionTaskList'
import { BuildTaskRetryProvider, canRetryBuildTask } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/BuildTaskRetryButton'
import { BuildTaskRetryNotice } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/BuildTaskRetryNotice'
import { pageDevelopmentSession } from '../src/renderer/src/components/AiChatPanel/pageDevelopmentPresentation'
import type { ChatSessionSummary } from '../src/renderer/src/service/chatSessions'
import type { BuildTaskRepairDraft, RepairTaskAction } from '../src/renderer/src/service/buildTaskRepair'
import type { WorkflowBuildExecutionTask } from '../src/renderer/src/typings'
import { installRendererDom } from './rendererDomHarness'

/** 为原会话选择规则构造当前格式元数据，不以任务文件推造会话。 */
function session(id: string, pageId: string, updatedAt: number): ChatSessionSummary {
  return { id, title: id, editorMode: 'frontend', workbenchPhase: 'development',
    workflowId: 'app', threadId: `thread:${id}`, createdAt: 1, updatedAt, messageCount: 2,
    developmentTarget: { type: 'page', pageId, label: pageId } }
}

/** 读取真实宿主按钮的文字，避免依赖 Ant Design 的内部元素层数。 */
function textContent(node: ReactTestInstance): string {
  return node.children.map((child) => typeof child === 'string' ? child : textContent(child)).join('')
}

test('任务结果缺失提供批量重试入口，只统计失败任务并沿原批量动作提交', async () => {
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  const retried: Array<string | undefined> = []
  const tasks: WorkflowBuildExecutionTask[] = ['edit', 'members'].map((id) => ({
    id, title: id, status: 'failed', failure_category: 'runner_protocol_error'
  }))
  const completed: WorkflowBuildExecutionTask = { ...tasks[0], id: 'done', status: 'completed' }
  assert.ok(tasks.every(canRetryBuildTask))
  assert.equal(canRetryBuildTask(completed), false)
  assert.equal(canRetryBuildTask({ ...tasks[0], failure_category: 'database_approval_required' }), false)
  try {
    await act(async () => {
      mounted = create(createElement(BuildTaskRetryProvider, {
        retry: async (id) => { retried.push(id) },
        children: createElement(BuildTaskRetryNotice, { tasks: [...tasks, completed], waiting: true })
      }))
    })
    const button = mounted!.root.findAllByType('button').find((item) =>
      textContent(item).includes('重试全部失败任务（2）'))!
    assert.ok(button)
    await act(async () => button.props.onClick())
    assert.deepEqual(retried, [undefined], '沿原入口提交批量请求，由服务端筛选任务')
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

test('生成详情定位该页最近开发会话，不打开别页、自由会话或其他阶段', () => {
  const latest = session('new', 'orders', 20)
  const records = [session('other', 'other', 90), session('old', 'orders', 10), latest,
    { ...session('free', 'orders', 100), developmentTarget: undefined },
    { ...session('test', 'orders', 200), workbenchPhase: 'test' as const }]
  assert.equal(pageDevelopmentSession(records, 'orders'), latest)
  assert.equal(pageDevelopmentSession(records, 'missing'), undefined)
})

test('查看生成详情仅在页面生成任务步骤显示，进入其他步骤立即隐藏', async () => {
  const originalFetch = globalThis.fetch
  const restore = installRendererDom()
  let mounted: ReactTestRenderer | undefined
  let opened = 0
  const props = {
    workspaceRoot: '/workspace', pageId: 'orders',
    onShowDesign: () => undefined, onShowFiles: () => undefined,
    catalog: emptyPageCatalog, onEndpointSelect: () => undefined, onConfirmPlan: () => undefined,
    onShowGenerationDetails: () => { opened += 1 },
    onModifyPage: async () => undefined,
    onDevelopmentAction: async (): Promise<boolean> => { throw new Error('查看详情不能启动工作流') }
  }
  try {
    globalThis.fetch = async (_url, init) => {
      const request = JSON.parse(String(init?.body)) as { threadId: string; runId: string }
      const payload = { status: 'completed', overview: {
        page: { id: 'orders', name: '订单', path: '/orders', description: '', goal: '', ...emptyPageDetails(), confirmationStatus: 'confirmed' },
        tasks: [{ id: 'pending', title: '已生成的页面任务', status: 'pending' }], files: [], endpoints: [], entities: [], issues: {},
        taskPlanAvailable: true, flow: { stage: 'build', status: 'paused', action: 'continue_build' }
      } }
      const events = [
        { type: 'RUN_STARTED', threadId: request.threadId, runId: request.runId },
        { type: 'STATE_SNAPSHOT', snapshot: { pageArtifact: payload } },
        { type: 'RUN_FINISHED', threadId: request.threadId, runId: request.runId, result: { pageArtifact: payload } }
      ]
      return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(''), {
        headers: { 'Content-Type': 'text/event-stream' }
      })
    }
    await act(async () => { mounted = create(createElement(PageArtifactOverview, props)) })
    assert.doesNotMatch(JSON.stringify(mounted!.toJSON()), /重试开发/)
    assert.match(JSON.stringify(mounted!.toJSON()), /已生成的页面任务|开发任务列表/)
    assert.equal(mounted!.root.findAllByType('section').findIndex((section) => section.props['aria-label'] === '开发任务') >
      mounted!.root.findAllByType('section').findIndex((section) => section.props['aria-label'] === '页面开发流程'), true)
    const sections = mounted!.root.findAllByType('section')
    assert.equal(sections.at(-1)?.props['aria-label'], '关联文件')
    assert.equal(mounted!.root.findByProps({ 'aria-label': '展开关联文件' }).props['aria-expanded'], false)
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
    await act(async () => mounted!.update(createElement(PageArtifactOverview, {
      ...props, runtime: { stage: 'planning' }
    })))
    const entry = mounted!.root.findByProps({ 'aria-label': '查看生成详情' })
    assert.equal(entry.props.disabled, false)
    await act(async () => entry.props.onClick())
    assert.equal(opened, 1)
    await act(async () => {
      mounted!.update(createElement(PageArtifactOverview, { ...props,
        runtime: { stage: 'planning' },
        generationDetailsDisabledReason: '当前页面暂无开发会话。' }))
    })
    assert.equal(mounted!.root.findByProps({ 'aria-label': '查看生成详情' }).props.disabled, true)
    for (const stage of ['build', 'unit_test', 'prerequisites'] as const) {
      await act(async () => mounted!.update(createElement(PageArtifactOverview, {
        ...props, runtime: { stage }
      })))
      assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0, stage)
    }
    await act(async () => mounted!.update(createElement(PageArtifactOverview, props)))
    assert.equal(mounted!.root.findAllByProps({ 'aria-label': '查看生成详情' }).length, 0)
  } finally {
    await act(async () => mounted?.unmount())
    globalThis.fetch = originalFetch
    restore()
  }
})

test('原完整卡片保留文件和验收详情，重试只传任务 ID，修复仍需明确确认', async () => {
  const restore = installRendererDom()
  // 虚拟渲染器没有真实元素尺寸，沿用现有测试的非浏览器测量方式。
  Reflect.deleteProperty(globalThis, 'Element')
  let mounted: ReactTestRenderer | undefined
  const retried: Array<string | undefined> = []
  const repairs: Array<Parameters<RepairTaskAction>> = []
  const tasks: WorkflowBuildExecutionTask[] = [
    { id: 'done', title: '已完成依赖', owner: 'frontend', status: 'completed', dependencies: [] },
    { id: 'failed', title: '页面任务', owner: 'frontend', status: 'failed', unit_id: 'page:orders',
      description: '保留原任务说明', dependencies: ['done'], failure_category: 'runner_crash',
      failure_reason: '执行器异常', target_files: ['frontend/src/orders.tsx'],
      change_scope: [{ path: 'frontend/src/orders.tsx', operation: 'modify', description: '修改订单页面' }],
      engineering_acceptance_checks: [{ kind: 'typecheck', description: '类型检查通过' }],
      business_acceptance_checks: [{ id: 'list', description: '订单列表正确显示' }] }
  ]
  const draft: BuildTaskRepairDraft = {
    status: 'pending', sourceRunId: 'run', sourceThreadId: 'thread', sessionId: 'session',
    taskId: 'failed', draftDigest: 'a'.repeat(64), reason: '修复原任务', feedback: '',
    before: { title: '页面任务', description: '原任务说明', files: [], checks: [] },
    after: { title: '页面任务', description: '原任务说明\n\n修复补充：修复类型问题', files: [], checks: [] }
  }
  /** 使用原 Provider 的动作协议记录单任务选择和草稿确认身份。 */
  const repair: RepairTaskAction = async (...args) => {
    repairs.push(args)
    return args[1] === 'generate' ? draft : args[1] === 'regenerate'
      ? { ...draft, draftDigest: 'b'.repeat(64) } : null
  }
  /** 从当前原卡片中查找可见操作，不能用页面级继续开发替代。 */
  const button = (label: string): ReactTestInstance => mounted!.root.findAllByType('button')
    .find((item) => textContent(item) === label)!
  try {
    await act(async () => {
      mounted = create(createElement(BuildTaskRetryProvider, {
        sourceRunId: 'run', retry: async (id) => { retried.push(id) }, repair,
        children: createElement(BuildExecutionTaskList, { tasks })
      }))
    })
    await act(async () => {
      mounted!.root.findByProps({ 'aria-label': '展开任务详情：页面任务，失败' }).props.onClick()
    })
    const html = JSON.stringify(mounted!.toJSON())
    for (const label of ['任务补充说明', '文件改动', '依赖任务', '工程检查', '业务检查', '执行信息']) {
      assert.ok(html.includes(label), label)
    }
    await act(async () => button('重试任务').props.onClick({ stopPropagation: () => undefined }))
    assert.deepEqual(retried, ['failed'])
    await act(async () => button('修复任务').props.onClick({ stopPropagation: () => undefined }))
    assert.equal(repairs.length, 1)
    assert.equal(repairs[0][0], 'failed')
    assert.equal(repairs[0][1], 'generate')
    assert.ok(JSON.stringify(mounted!.toJSON()).includes('修复方案 · 等待确认'))
    await act(async () => button('放弃修复').props.onClick())
    assert.deepEqual(repairs[1], ['failed', 'discard', undefined, draft.draftDigest])
    await act(async () => button('补充建议').props.onClick())
    /** 只在已展开的修复方案编辑器中输入本次建议。 */
    const input = () => mounted!.root.findByType(Input.TextArea)
    await act(async () => input().props.onChange({ target: { value: ' 核对空值 ' } }))
    await act(async () => button('生成修复方案').props.onClick())
    assert.deepEqual(repairs[2], ['failed', 'generate', '核对空值', undefined])
    await act(async () => button('补充建议').props.onClick())
    await act(async () => input().props.onChange({ target: { value: ' 再核对边界条件 ' } }))
    await act(async () => button('重新生成修复方案').props.onClick())
    assert.deepEqual(repairs[3], ['failed', 'regenerate', '再核对边界条件', draft.draftDigest])
    assert.equal(repairs.length, 4, '生成和重新生成都不会自动确认')
    await act(async () => button('确认并执行').props.onClick())
    assert.deepEqual(repairs[4], ['failed', 'confirm', undefined, 'b'.repeat(64)])
    assert.equal(tasks[0].status, 'completed')
  } finally {
    await act(async () => mounted?.unmount())
    restore()
  }
})

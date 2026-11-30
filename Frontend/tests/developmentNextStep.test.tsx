
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { renderToStaticMarkup } from 'react-dom/server'
import { act, create } from 'react-test-renderer'
import type { ApplicationLifecycle, WorkflowRunPayload } from '../src/renderer/src/typings'
import type { AgentChatMessage, DebugSelectionRequest } from '../src/renderer/src/components/AiChatPanel/types'
import {
  developmentCompletionShortcut,
  developmentNextStep,
  latestDevelopmentTarget,
  nextDevelopmentTask
} from '../src/renderer/src/components/AiChatPanel/developmentNextStep'
import { useDebugSelection } from '../src/renderer/src/components/AiChatPanel/hooks/useDebugSelection'
import {
  allDevelopmentTargetsCompleted,
  filterDevelopmentTargets
} from '../src/renderer/src/components/AiChatPanel/components/NextDevelopmentGuide/pickerTasks'
import DevelopmentTargetPicker from '../src/renderer/src/components/AiChatPanel/components/NextDevelopmentGuide/DevelopmentTargetPicker'
import NextDevelopmentGuide from '../src/renderer/src/components/AiChatPanel/components/NextDevelopmentGuide'
import { buildQuickTasks } from '../src/renderer/src/components/AiChatPanel/components/QuickTaskGuide/quickTasks'

/** 构造服务端已经确认当前页初次完成的真实结构。 */
function completion(): WorkflowRunPayload {
  return {
    runId: 'run-one',
    threadId: 'graph-one',
    events: [],
    summary: {
      status: 'requires_user_input',
      phase: 'test_phase_confirmation',
      buildExecutionScope: { type: 'page', targetId: 'one' },
      testTarget: { type: 'page', id: 'one', label: '介绍页' }
    }
  }
}
/** 只包装结构化 Workflow，避免测试借用消息自然语言判断完成。 */
function message(workflow: WorkflowRunPayload): AgentChatMessage {
  return { id: 1, role: 'assistant', content: '当前步骤执行完成', workflow }
}
const lifecycle = {
  developmentArtifacts: {
    pages: {
      one: {
        initialDevelopmentStatus: 'completed',
        completedRunId: 'run-one',
        completedThreadId: 'graph-one'
      },
      two: { initialDevelopmentStatus: 'pending' },
      busy: { initialDevelopmentStatus: 'in_progress' }
    },
    endpoints: { api: { get: { initialDevelopmentStatus: 'pending' } } }
  }
} as ApplicationLifecycle
const planningPages = [
  { pageId: 'one', key: 'one', label: '介绍页', path: '/one', purpose: '', designed: true },
  { pageId: 'two', key: 'two', label: '我的回检', path: '/two', purpose: '', designed: true },
  {
    pageId: 'busy',
    key: 'busy',
    label: '开发中的页面',
    path: '/busy',
    purpose: '',
    designed: true
  }
]
const planningContracts = [
  {
    id: 'api',
    label: '回检',
    endpoints: [{ id: 'get', name: '查询回检', method: 'GET', path: '/api', summary: '' }]
  }
]
const tasks = buildQuickTasks(planningPages, planningContracts, [], lifecycle.developmentArtifacts)

test('完成提示使用正式页面路由，接口仍按契约与接口 ID 定位', () => {
  const completed = developmentNextStep([message(completion())], lifecycle)!
  const developmentArtifacts = lifecycle.developmentArtifacts!
  assert.deepEqual(
    developmentCompletionShortcut(completed, planningPages, planningContracts, developmentArtifacts),
    { type: 'preview', path: '/one' }
  )
  for (const step of [
    { ...completed, reason: 'selection' as const },
    { ...completed, reason: 'ended' as const },
    { ...completed, target: { type: 'page' as const, pageId: 'two', label: '我的回检' } }
  ]) {
    assert.equal(developmentCompletionShortcut(step, planningPages, planningContracts, developmentArtifacts), undefined)
  }
  const deletedPages = planningPages.map((page) => page.pageId === 'one'
    ? { ...page, changeStatus: 'deleted' as const } : page)
  assert.equal(developmentCompletionShortcut(completed, deletedPages, planningContracts, developmentArtifacts), undefined)
  const missingRoute = planningPages.map((page) => page.pageId === 'one' ? { ...page, path: '' } : page)
  assert.equal(developmentCompletionShortcut(completed, missingRoute, planningContracts, developmentArtifacts), undefined)

  const apiStep = {
    ...completed,
    target: { type: 'endpoint' as const, apiContractId: 'other', endpointId: 'get', label: '另一契约查询' }
  }
  const contracts = [...planningContracts, { ...planningContracts[0], id: 'other' }]
  const artifacts = {
    ...developmentArtifacts,
    endpoints: {
      api: { get: { initialDevelopmentStatus: 'completed' as const } },
      other: { get: { initialDevelopmentStatus: 'completed' as const } }
    }
  }
  assert.deepEqual(developmentCompletionShortcut(apiStep, planningPages, contracts, artifacts), {
    type: 'internal-api-debug', optionKey: JSON.stringify(['other', 'get'])
  })
  assert.equal(developmentCompletionShortcut(apiStep, planningPages, planningContracts, artifacts), undefined)

  const markup = renderToStaticMarkup(<>
    {[completed, apiStep, { ...completed, reason: 'selection' as const }, { ...completed, reason: 'ended' as const }].map(
      (step) => <NextDevelopmentGuide key={`${step.reason}:${step.target?.label}`} step={step} tasks={tasks} disabled={false} loading={false}
        onStart={async () => assert.fail('渲染时不能发起开发')}
        onOpenCompletedTarget={() => assert.fail('渲染时不能打开完成产物')} />
    )}
  </>)
  assert.match(markup, /aria-label="页面预览「介绍页」"/)
  assert.match(markup, /aria-label="调试接口「另一契约查询」"/)
  assert.equal((markup.match(/aria-label="(?:页面预览|调试接口)/g) || []).length, 2)
})

test('接口调试响应重复跳转，并保留之后的手动选择', () => {
  /** 模拟一个可以从快捷入口进入并手动选项的调试面板。 */
  function DebugSelectionProbe({ request }: { request?: DebugSelectionRequest }) {
    const [optionKey, setOptionKey, requestKey] = useDebugSelection(request)
    return <button data-request-key={requestKey} onClick={() => setOptionKey('manual')}>{optionKey}</button>
  }

  const request = { scope: 'iteration', optionKey: 'completed', requestKey: 'first' }
  const mounted = create(<DebugSelectionProbe request={request} />)
  assert.equal(mounted.root.findByType('button').props.children, 'completed')
  act(() => mounted.root.findByType('button').props.onClick())
  act(() => mounted.update(<DebugSelectionProbe request={{ ...request }} />))
  assert.equal(mounted.root.findByType('button').props.children, 'manual')
  act(() => mounted.update(<DebugSelectionProbe request={{ ...request, requestKey: 'second' }} />))
  assert.equal(mounted.root.findByType('button').props.children, 'completed')
  assert.equal(mounted.root.findByType('button').props['data-request-key'], 'second')
  act(() => mounted.update(<DebugSelectionProbe />))
  assert.equal(mounted.root.findByType('button').props.children, 'completed')
  assert.equal(mounted.root.findByType('button').props['data-request-key'], 'second')
  act(() => mounted.unmount())
})

test('只有本次正式运行的初次完成事实触发引导，普通节点 completed 不触发', () => {
  assert.equal(developmentNextStep([message(completion())], lifecycle)?.reason, 'completed')
  for (const [phase, status] of [
    ['build', 'completed'],
    ['unit_test', 'completed'],
    ['test_phase_confirmation', 'stopped'],
    ['test_phase_confirmation', 'failed'],
    ['test_phase_confirmation', 'running']
  ]) {
    const workflow = completion()
    Object.assign(workflow.summary, { phase, status })
    assert.equal(developmentNextStep([message(workflow)], lifecycle), undefined)
  }
  const otherCompletion = completion()
  otherCompletion.runId = 'another-run'
  otherCompletion.threadId = 'another-thread'
  assert.equal(developmentNextStep([message(otherCompletion)], lifecycle), undefined)
  assert.equal(developmentNextStep([message(completion())]), undefined)
})

test('End 成功才出现结束引导，保留未完成目标状态，不把 stop 或失败 End 算成结束', () => {
  const source = completion()
  source.summary.buildExecutionScope = { type: 'page', targetId: 'two' }
  source.summary.status = 'stopped'
  const control: WorkflowRunPayload = {
    runId: 'control',
    threadId: 'visible-thread',
    events: [],
    summary: {
      phase: 'plan_control',
      status: 'completed',
      planControl: { action: 'end', status: 'ended', targetRunId: source.runId }
    }
  }
  const step = developmentNextStep([message(source), message(control)], lifecycle)
  assert.equal(step?.reason, 'ended')
  assert.equal(step?.target?.type === 'page' && step.target.pageId, 'two')
  assert.equal(lifecycle.developmentArtifacts?.pages.two.initialDevelopmentStatus, 'pending')
  control.summary.status = 'failed'
  assert.equal(developmentNextStep([message(source), message(control)], lifecycle), undefined)
  control.summary.status = 'completed'
  control.summary.planControl = { action: 'stop', status: 'stopped', targetRunId: source.runId }
  assert.equal(developmentNextStep([message(source), message(control)], lifecycle), undefined)
})

test('删除页完成后继续引导待删除接口，不能把旧版完成状态当成本轮删除完成', () => {
  const workflow = completion()
  workflow.summary.status = 'completed'
  workflow.summary.phase = 'delete_development_page'
  const currentLifecycle = {
    ...lifecycle,
    developmentArtifacts: {
      ...lifecycle.developmentArtifacts,
      pages: { one: { initialDevelopmentStatus: 'completed', changeStatus: 'unchanged', lastCompletedRunId: 'run-one' } },
      endpoints: { api: { remove: { initialDevelopmentStatus: 'completed', changeStatus: 'changed', completedRunId: 'baseline-run' } } }
    }
  } as ApplicationLifecycle
  const step = developmentNextStep([message(workflow)], currentLifecycle)
  assert.equal(step?.reason, 'completed')
  const deletionTasks = buildQuickTasks([], [{ id: 'api', label: '注销', endpoints: [
    { id: 'remove', name: '注销接口', method: 'POST', path: '/api/deactivation-submissions', summary: '', changeStatus: 'deleted' }
  ] }], [], currentLifecycle.developmentArtifacts)
  assert.equal(nextDevelopmentTask(deletionTasks, step?.target)?.id, 'endpoint:api:remove')
  assert.equal(allDevelopmentTargetsCompleted(deletionTasks, false), false)
})

test('新任务取代上一张引导，推荐跳过当前目标、已完成和开发中目标', () => {
  const first = message(completion())
  assert.equal(
    nextDevelopmentTask(tasks, developmentNextStep([first], lifecycle)?.target)?.id,
    'page:two'
  )
  const next = completion()
  next.runId = 'run-two'
  next.summary = {
    status: 'requires_user_input',
    phase: 'api_design_readiness_gate',
    buildExecutionScope: { type: 'page', targetId: 'two' }
  }
  assert.equal(developmentNextStep([first, message(next)], lifecycle), undefined)
  assert.equal(
    latestDevelopmentTarget([first, message(next)])?.type === 'page' &&
      (latestDevelopmentTarget([first, message(next)]) as { pageId: string }).pageId,
    'two'
  )
  assert.equal(
    nextDevelopmentTask(tasks.filter((task) => task.kind !== 'page'))?.id,
    'endpoint:api:get'
  )
})

test('显式放弃规划成功后展示结束引导，无草稿和过期拒绝不展示', () => {
  const control: WorkflowRunPayload = {
    runId: 'abandon',
    threadId: 'thread',
    events: [],
    summary: { status: 'completed', phase: 'build_task_plan_abandon' },
    state: { buildTaskPlanAbandon: { status: 'abandoned', planningRunId: 'planning' } }
  }
  assert.equal(developmentNextStep([message(control)], lifecycle)?.reason, 'ended')
  for (const status of ['no_pending', 'stale_draft', 'already_confirmed']) {
    control.state!.buildTaskPlanAbandon = { status }
    assert.equal(developmentNextStep([message(control)], lifecycle), undefined)
  }
})

test('完成后的闲聊不消费引导，新的修改确认、失败或暂停不回显旧卡', () => {
  const conversation: WorkflowRunPayload = {
    runId: 'chat',
    threadId: 'chat-thread',
    events: [],
    summary: { phase: 'conversation', status: 'completed', intent: 'casual_chat' }
  }
  assert.equal(
    developmentNextStep([message(completion()), message(conversation)], lifecycle)?.reason,
    'completed'
  )
  for (const status of ['requires_user_input', 'failed', 'stopped']) {
    conversation.summary.status = status
    assert.equal(
      developmentNextStep([message(completion()), message(conversation)], lifecycle),
      undefined
    )
  }
})

test('API 检查后复用会话末尾卡片并保留检查结果与推荐入口', () => {
  const html = renderToStaticMarkup(
    <NextDevelopmentGuide
      step={{ key: 'selection', reason: 'selection', message: '已检查 1 个已完成页面/API，1 个有变更。' }}
      tasks={tasks}
      disabled={false}
      loading={false}
      onStart={async () => undefined}
    />
  )
  assert.match(html, /继续开发引导/)
  assert.match(html, /已检查 1 个已完成页面\/API，1 个有变更/)
  assert.match(html, /推荐下一项/)
  assert.match(html, /查看全部页面 \/ API/)
  assert.doesNotMatch(html, /本轮开发已完成|本轮开发已结束|quick-task-grid/)
})

test('全部完成显示暂无可开发任务，目录错误和锁定仍禁止发起新任务', () => {
  const step = developmentNextStep([message(completion())], lifecycle)!
  const html = renderToStaticMarkup(
    <NextDevelopmentGuide
      step={step}
      tasks={tasks.slice(0, 1)}
      disabled={false}
      loading={false}
      onStart={async () => undefined}
    />
  )
  assert.match(html, /暂无可开发任务/)
  assert.doesNotMatch(html, /aria-label="开发「/)
  const locked = renderToStaticMarkup(
    <NextDevelopmentGuide
      step={step}
      tasks={tasks}
      disabled
      disabledHint="请先处理待确认计划"
      loading={false}
      onStart={async () => undefined}
    />
  )
  assert.match(locked, /disabled=""/)
  assert.match(locked, /请先处理待确认计划/)
  const failed = renderToStaticMarkup(
    <NextDevelopmentGuide
      step={step}
      tasks={tasks}
      disabled={false}
      catalogError="目录读取失败"
      loading={false}
      onStart={async () => undefined}
    />
  )
  assert.match(failed, /目录读取失败/)
  assert.doesNotMatch(failed, /aria-label="开发「/)
})

test('卡片区分完成与主动结束，推荐操作可见且没有自动提交', () => {
  const completed = developmentNextStep([message(completion())], lifecycle)!
  const html = renderToStaticMarkup(
    <NextDevelopmentGuide
      step={completed}
      tasks={tasks}
      disabled={false}
      loading={false}
      onStart={async () => assert.fail('渲染不能发起开发')}
    />
  )
  assert.match(html, /介绍页初次开发已完成/)
  assert.match(html, /开发「我的回检」/)
  assert.match(html, /查看全部页面 \/ API/)
  const endedHtml = renderToStaticMarkup(
    <NextDevelopmentGuide
      step={{
        ...completed,
        reason: 'ended',
        target: { type: 'page', pageId: 'two', label: '我的回检' }
      }}
      tasks={tasks}
      disabled
      loading={false}
      onStart={async () => undefined}
    />
  )
  assert.match(endedHtml, /本次开发已结束/)
  assert.match(endedHtml, /2 个页面/)
  assert.doesNotMatch(endedHtml, /我的回检初次开发已完成/)
})

test('完成判断覆盖页面和 API，未加载、空目录、目录错误和未知进度不误判', () => {
  assert.equal(allDevelopmentTargetsCompleted(tasks, false), false)
  assert.equal(allDevelopmentTargetsCompleted(tasks.slice(0, 1), false), true)
  assert.equal(allDevelopmentTargetsCompleted(tasks.slice(0, 1), true), false)
  assert.equal(allDevelopmentTargetsCompleted(tasks.slice(0, 1), false, '目录错误'), false)
  assert.equal(allDevelopmentTargetsCompleted([], false), false)
  const empty = renderToStaticMarkup(
    <NextDevelopmentGuide step={{ key: 'end', reason: 'ended' }} tasks={[]} disabled={false}
      loading={false} onStart={async () => undefined} />
  )
  assert.match(empty, /暂无可开发任务/)
  assert.doesNotMatch(empty, /全部开发完成|全部页面和 API 已完成/)
  assert.equal(allDevelopmentTargetsCompleted([{ ...tasks[0], progress: undefined }], false), false)
  const finished = tasks.map((task) => ({
    ...task,
    progress: { initialDevelopmentStatus: 'completed' as const }
  }))
  assert.equal(allDevelopmentTargetsCompleted(finished, false), true)
  finished[finished.length - 1] = tasks[tasks.length - 1] as (typeof finished)[number]
  assert.equal(allDevelopmentTargetsCompleted(finished, false), false)
})

test('完整目录支持状态类型搜索联合筛选，并且只给未开发目标提供启动操作', () => {
  assert.equal(filterDevelopmentTargets(tasks, 'all', 'all', '').length, 4)
  assert.deepEqual(
    filterDevelopmentTargets(tasks, 'pending', 'endpoint', '/API').map((task) => task.id),
    ['endpoint:api:get']
  )
  assert.equal(filterDevelopmentTargets(tasks, 'completed', 'page', '').length, 1)
  assert.equal(filterDevelopmentTargets(tasks, 'in_progress', 'all', '').length, 1)
  assert.equal(filterDevelopmentTargets(tasks, 'pending', 'page', '没有这个目标').length, 0)
  const html = renderToStaticMarkup(
    <DevelopmentTargetPicker
      tasks={tasks}
      blocked={false}
      startingId=""
      onStart={async () => assert.fail('筛选不能发起开发')}
    />
  )
  assert.match(html, /全部页面与 API/)
  assert.match(html, /按开发状态筛选/)
  assert.match(html, /开始开发「我的回检」/)
  assert.doesNotMatch(html, /开始开发「介绍页」|开始开发「开发中的页面」|data-recommended/)
})

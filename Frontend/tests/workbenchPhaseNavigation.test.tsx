import assert from 'node:assert/strict'
import './workbenchEntry.test'
import './workbenchPlanningCatalog.test'
import './planningContinuationNavigation.test'
import './planningPhaseStability.test'
import { test } from 'node:test'
import { renderToStaticMarkup } from 'react-dom/server'
import WorkbenchTopBar from '../src/renderer/src/components/WorkbenchTopBar'
import { planningStageAccess, planningStageEntryTransferred, planningHistoryNoticeVisible } from '../src/renderer/src/components/AiChatPanel/planningStageAccess'
import { planningMessageAgentPhase } from '../src/renderer/src/components/AiChatPanel/components/MessageList/planningMessageWorkflow'
import { latestApplicationLifecycle } from '../src/renderer/src/service/activeApplicationPlanning'
import PlanningHistoryNotice from '../src/renderer/src/components/AiChatPanel/components/PlanningHistoryNotice'
import { WorkbenchPhaseProvider } from '../src/renderer/src/context/WorkbenchPhaseContext'
import {
  useWorkbenchPhase,
  type WorkbenchPhaseContextValue
} from '../src/renderer/src/context/workbenchPhaseState'
import { clearApplicationWorkbenchState } from '../src/renderer/src/workbenchPhase'
import { ensureApplicationPlanningAction, planningWorkflowClarification, planningWorkflowStage } from '../src/renderer/src/service/applicationPlanningWorkflowState'
import {
  getReachedWorkbenchPhase,
  reachedPhaseFromSessions
} from '../src/renderer/src/workbenchPhaseNavigation'
import type { ApplicationLifecycle, TestEntryGate, WorkflowRunPayload } from '../src/renderer/src/typings'

test('入口交接后断网及冷启动仍在当前计划线程开放原门，来源会话保持只读', () => {
  const lifecycle: ApplicationLifecycle = {
    application: { id: 'app', name: 'app' }, revision: 6, updatedAt: '',
    initialization: { stage: 'awaiting_planning_stage_entry', status: 'awaiting_user', threadId: 'plan' },
    activeExecutions: {}, extensions: {}
  }
  const workflow = { threadId: 'plan', summary: { phase: 'planning_stage_entry' },
    state: { planning_stage_handoff: { targetPhase: 'planning' } } } as WorkflowRunPayload
  const transferred = planningStageEntryTransferred(workflow)
  assert.equal(transferred, true)
  const access = planningStageAccess({ phase: 'planning', lifecycle, workflow, enteredDevelopment: false,
    sessionThreadId: 'plan', pendingStageEntryTransferred: transferred })
  assert.equal(access.stageActive, true)
  assert.equal(access.historyOnly, false)
  assert.equal(access.transitioning, undefined)
  assert.equal(planningMessageAgentPhase(workflow, 'planning'), 'planning')
  assert.equal(planningMessageAgentPhase({ ...workflow, state: {} }, 'planning'), 'product')
  const history = planningStageAccess({ phase: 'product', lifecycle, workflow, enteredDevelopment: false,
    sessionThreadId: 'design', pendingStageEntryTransferred: transferred })
  assert.equal(history.historyOnly, true)
  assert.equal(history.destination, 'planning')
  assert.equal(planningStageAccess({ phase: 'planning', lifecycle, workflow, enteredDevelopment: false, sessionThreadId: 'old', pendingStageEntryTransferred: true }).historyOnly, true)
  assert.equal(planningStageEntryTransferred({ ...workflow, state: {} }), false)
  assert.equal(planningStageEntryTransferred(workflow), true)
})

const allowed: TestEntryGate = {
  allowed: true,
  total: 2,
  completed: 2,
  pending: 0,
  inProgress: 0,
  blockers: []
}

/** 阶段覆盖与浏览进度都按「应用 + 版本」作用域，测试统一用这个版本。 */
const VERSION = 'v1'

/** 隔离本地存储，覆盖多个应用与组件重新挂载时的真实持久化行为。 */
function withStorage(run: () => void): void {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const values = new Map<string, string>()
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      localStorage: {
        getItem: (key: string) => values.get(key) ?? null,
        setItem: (key: string, value: string) => values.set(key, value),
        removeItem: (key: string) => values.delete(key),
        // 按前缀批量清理需要完整的 Storage 语义（length + key(index)）。
        get length(): number {
          return values.size
        },
        key: (index: number) => Array.from(values.keys())[index] ?? null
      }
    }
  })
  try {
    run()
  } finally {
    if (previous) Object.defineProperty(globalThis, 'window', previous)
    else Reflect.deleteProperty(globalThis, 'window')
  }
}

/** 渲染真实顶部按钮并取得 Provider 操作，模拟切阶段后的重新打开。 */
function renderNavigation(
  applicationId = 'one',
  executionPhase?: string,
  gate = allowed,
  locked = false,
  versionReadOnly = false,
  planningWorkflow?: WorkflowRunPayload,
  theme: 'light' | 'dark' = 'light'
): { html: string; context: WorkbenchPhaseContextValue } {
  const lifecycle: ApplicationLifecycle = {
    application: { id: applicationId, name: applicationId },
    updatedAt: '',
    revision: 1,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    testEntryGate: gate,
    activeExecutions: executionPhase
      ? {
          run: {
            scope: 'application',
            targetId: applicationId,
            threadId: 'thread',
            runId: 'run',
            phase: executionPhase,
            status: 'awaiting_user',
            startedAt: '',
            updatedAt: ''
          }
        }
      : {}
  }
  let context: WorkbenchPhaseContextValue | undefined
  /** 捕获真实 Context，避免用手工构造的入口权限绕过被测逻辑。 */
  function Navigation(): JSX.Element {
    context = useWorkbenchPhase()
    return (
      <WorkbenchTopBar
        application={lifecycle.application}
        workspaceRoot="/workspace"
        onReturnWelcome={() => assert.fail('不应切换应用')}
        theme={theme}
        onThemeChange={() => assert.fail('不应切换主题')}
        rightPanelOpen
        onToggleRightPanel={() => assert.fail('不应切换预览')}
        versionReadOnly={versionReadOnly}
      />
    )
  }
  const html = renderToStaticMarkup(
    <WorkbenchPhaseProvider
      applicationId={applicationId}
      versionId={VERSION}
      lifecycle={lifecycle}
      planningWorkflow={planningWorkflow}
      locked={locked}
    >
      <Navigation />
    </WorkbenchPhaseProvider>
  )
  assert.ok(context)
  return { html, context }
}

/** 检查实际步骤条按钮可点击性，不依赖展示颜色或内部阶段排序实现。 */
function assertPhaseEnabled(html: string, label: string, enabled: boolean): void {
  const button = html
    .match(/<button\b[^>]*role="tab"[^>]*>[\s\S]*?<\/button>/g)
    ?.find((entry) => entry.includes(`${label}阶段`))
  assert.ok(button, `缺少${label}按钮`)
  assert.equal(!button.includes('disabled=""'), enabled, `${label}按钮状态`)
}

/** 检查步骤条高亮位置；已生成版本也要指明它停在哪个阶段。 */
function assertPhaseActive(html: string, label: string): void {
  const buttons = html.match(/<button\b[^>]*role="tab"[^>]*>[\s\S]*?<\/button>/g) ?? []
  const active = buttons.filter((entry) => entry.includes('aria-selected="true"'))
  assert.equal(active.length, 1, `应恰好高亮一个阶段，实际 ${active.length} 个`)
  assert.ok(active[0].includes(`${label}阶段`), `高亮阶段应为${label}`)
}

test('主窗口按主题、设置、最小化、最大化、关闭的顺序呈现顶栏入口', () =>
  withStorage(() => {
    assert.doesNotMatch(renderNavigation().html, /aria-label="窗口控制"/)
    // 静态渲染只判断主窗口是否暴露专用桥接，实际窗口动作由 Electron 执行。
    Object.defineProperty(window, 'devAgentStudio', { value: { windowControls: {} } })
    const html = renderNavigation().html
    assert.match(
      html,
      /aria-label="切换为深色主题".*aria-label="设置".*aria-label="最小化窗口".*aria-label="最大化窗口".*aria-label="关闭窗口"/s
    )
  }))

test('顶部开发进度与测试门禁只统计页面和 Endpoint，规划实体不参与', () =>
  withStorage(() => {
    const lifecycle: ApplicationLifecycle = {
      application: { id: 'three-artifacts', name: 'three-artifacts' },
      updatedAt: '',
      revision: 1,
      initialization: { stage: 'ready_for_workbench', status: 'completed' },
      activeExecutions: {},
      testEntryGate: { ...allowed, total: 2, completed: 2 },
      developmentArtifacts: {
        pages: { home: { initialDevelopmentStatus: 'completed' } },
        endpoints: { age: { save: { initialDevelopmentStatus: 'completed' } } },
        entities: { AgeRecord: { initialDevelopmentStatus: 'pending' } }
      }
    }
    const html = renderToStaticMarkup(
      <WorkbenchPhaseProvider
        applicationId="three-artifacts"
        versionId={VERSION}
        lifecycle={lifecycle}
      >
        <WorkbenchTopBar
          application={lifecycle.application}
          lifecycle={lifecycle}
          workspaceRoot="/workspace"
          onReturnWelcome={() => {}}
          rightPanelOpen={false}
          onToggleRightPanel={() => {}}
        />
      </WorkbenchPhaseProvider>
    )
    assert.match(html, /开发阶段<span>2\/2<\/span>/)
    assert.equal(lifecycle.testEntryGate?.total, 2)

    const newVersionHtml = renderToStaticMarkup(
      <WorkbenchPhaseProvider applicationId="new-version" versionId="v2" lifecycle={lifecycle}>
        <WorkbenchTopBar
          application={{ ...lifecycle.application, id: 'new-version' }}
          lifecycle={lifecycle}
          developmentTotals={{ completed: 0, total: 0 }}
          workspaceRoot="/workspace"
          onReturnWelcome={() => {}}
          rightPanelOpen={false}
          onToggleRightPanel={() => {}}
        />
      </WorkbenchPhaseProvider>
    )
    assert.match(newVersionHtml, /开发阶段<span>0\/0<\/span>/)
  }))

test('已生成版本（locked）高亮冻结阶段且全部阶段不可点', () =>
  withStorage(() => {
    // 历史版本冻结在验收：其 lifecycle 的 execution 停在 acceptance。
    const released = renderNavigation('one', 'acceptance_review', allowed, true)

    assert.equal(released.context.locked, true)
    assert.equal(released.context.phase, 'acceptance')
    // 高亮必须落在验收：否则阶段条上没有任何"这个版本停在哪"的提示。
    assertPhaseActive(released.html, '验收')
    // 只读定位不等于可点：六个阶段全部禁用。
    for (const label of ['设计', '计划', '开发', '测试', '审查', '验收']) {
      assertPhaseEnabled(released.html, label, false)
    }
  }))

test('当前迭代（未锁定）仍按生命周期高亮且可点', () =>
  withStorage(() => {
    const iterating = renderNavigation('one', 'acceptance_review')

    assert.equal(iterating.context.locked, false)
    assertPhaseActive(iterating.html, '验收')
    assertPhaseEnabled(iterating.html, '验收', true)
  }))

test('首次规划的顶部按钮按真实节点点亮，不沿用误记的开发浏览范围', () =>
  withStorage(() => {
    renderNavigation('stale-planning').context.recordReachedPhase('development')
    const design = { threadId: 'planning-thread', summary: { status: 'running', phase: 'requirements' }, state: {} } as WorkflowRunPayload
    const current = renderNavigation('stale-planning', undefined, allowed, false, false, design)
    assertPhaseActive(current.html, '设计')
    assertPhaseEnabled(current.html, '计划', false)
    assertPhaseEnabled(current.html, '开发', false)
    const plan = renderNavigation('stale-planning', undefined, allowed, false, false,
      { ...design, summary: { status: 'running', phase: 'technical_planning_generate' } })
    assertPhaseActive(plan.html, '计划')
    assertPhaseEnabled(plan.html, '设计', true)
    assertPhaseEnabled(plan.html, '计划', true)
    assertPhaseEnabled(plan.html, '开发', false)
    const revision = renderNavigation('stale-planning', undefined, allowed, false, false,
      { ...design, summary: { phase: 'technical_planning_generate' }, state: { formal_revision: { sourceThreadId: 'development' } } })
    assertPhaseEnabled(revision.html, '开发', true)
  }))

for (const theme of ['light', 'dark'] as const) {
  test(`新迭代等待首次需求时恢复设计输入，重开仍禁止计划和开发（${theme}）`, () =>
    withStorage(() => {
      const applicationId = `initial-request-${theme}`
      const workflow = {
        threadId: 'iteration-design', runId: 'documents:iteration-design', events: [],
        summary: { phase: 'requirements', status: 'requires_user_input' },
        state: { planning_node: 'initial_request', phase: 'requirements', awaiting_initial_request: true }
      } as WorkflowRunPayload
      renderNavigation(applicationId).context.recordReachedPhase('development')
      const current = renderNavigation(applicationId, undefined, allowed, false, false, workflow, theme)
      assert.equal(current.context.derivedPhase, 'product')
      assert.equal(current.context.reachedPhase, 'product')
      assert.equal(planningWorkflowStage(workflow), 'collecting_requirement')
      assertPhaseActive(current.html, '设计')
      assertPhaseEnabled(current.html, '计划', false)
      assertPhaseEnabled(current.html, '开发', false)
      const access = planningStageAccess({ phase: current.context.phase, workflow,
        sessionThreadId: workflow.threadId, enteredDevelopment: false })
      assert.equal(access.stageActive, true)
      assert.equal(access.historyOnly, false)
      const reopened = renderNavigation(applicationId, undefined, allowed, false, false, workflow, theme)
      assertPhaseActive(reopened.html, '设计')
      assertPhaseEnabled(reopened.html, '计划', false)
      assertPhaseEnabled(reopened.html, '开发', false)
    }))
}

test('首次需求提交后按生成和澄清事实显示状态，不继续显示收集需求', () => {
  const submitted = {
    threadId: 'iteration-design', runId: 'requirements-run', events: [],
    summary: { phase: 'requirements', status: 'running' },
    state: { planning_node: 'requirements', phase: 'requirements', awaiting_initial_request: false }
  } as WorkflowRunPayload
  assert.equal(planningWorkflowStage(submitted), 'analyzing_requirement')
  assert.equal(planningStageAccess({ phase: 'product', workflow: submitted,
    sessionThreadId: submitted.threadId, enteredDevelopment: false }).historyOnly, false)
  const clarification = { ...submitted, summary: { ...submitted.summary, status: 'requires_user_input' } }
  assert.equal(planningWorkflowStage(clarification), 'awaiting_requirement_clarification')
})

test('验收回到开发后，运行收口和重新打开都保留审查、验收入口', () =>
  withStorage(() => {
    renderNavigation('one', 'acceptance_review').context.switchPhase('development')
    const development = renderNavigation()
    assert.equal(development.context.phase, 'development')
    assert.equal(development.context.derivedPhase, 'development')
    assertPhaseEnabled(development.html, '审查', true)
    assertPhaseEnabled(development.html, '验收', true)
    development.context.switchPhase('review')
    const review = renderNavigation()
    assert.equal(review.context.phase, 'review')
    assertPhaseEnabled(review.html, '验收', true)
    review.context.switchPhase('acceptance')
    assert.equal(renderNavigation().context.phase, 'acceptance')
  }))

test('当前会话目录恢复已到达阶段，空验收会话不会误解锁', () =>
  withStorage(() => {
    const { context } = renderNavigation()
    context.recordReachedPhase(
      reachedPhaseFromSessions([
        { workbenchPhase: 'review', messageCount: 3 },
        { workbenchPhase: 'acceptance', messageCount: 0 }
      ])
    )
    assertPhaseEnabled(renderNavigation().html, '审查', true)
    assertPhaseEnabled(renderNavigation().html, '验收', false)
    context.recordReachedPhase(
      reachedPhaseFromSessions([{ workbenchPhase: 'acceptance', messageCount: 2 }])
    )
    const restored = renderNavigation()
    assert.equal(restored.context.phase, 'development')
    assertPhaseEnabled(restored.html, '验收', true)
  }))

test('应用进度互相隔离，未到达阶段仍禁用，删除应用清理浏览进度', () =>
  withStorage(() => {
    renderNavigation('one', 'acceptance_review').context.switchPhase('development')
    const other = renderNavigation('two')
    assertPhaseEnabled(other.html, '审查', false)
    assertPhaseEnabled(other.html, '验收', false)
    clearApplicationWorkbenchState('one')
    assert.equal(getReachedWorkbenchPhase('one', VERSION), 'product')
    assertPhaseEnabled(renderNavigation().html, '验收', false)
  }))

test('保留验收回访权限不能绕过当前测试门禁', () =>
  withStorage(() => {
    renderNavigation('one', 'acceptance_review').context.switchPhase('development')
    const closed = renderNavigation('one', undefined, { ...allowed, allowed: false })
    assertPhaseEnabled(closed.html, '测试', false)
    assertPhaseEnabled(closed.html, '审查', false)
    assertPhaseEnabled(closed.html, '验收', false)
    closed.context.switchPhase('test')
    closed.context.switchPhase('review')
    closed.context.switchPhase('acceptance')
    assert.equal(renderNavigation().context.phase, 'development')
    const staleReview = renderNavigation('one', 'code_review', { ...allowed, allowed: false })
    assertPhaseActive(staleReview.html, '开发')
  }))

test('顶部快捷区只保留主题切换，当前版本与只读版本都不重复提供面板控制', () =>
  withStorage(() => {
    // 当前顶栏已把面板布局操作交给右侧分隔条，只保留主题快捷入口。
    for (const view of [renderNavigation('one', 'acceptance_review'),
      renderNavigation('one', 'acceptance_review', allowed, true, true)]) {
      assert.ok(view.html.includes('workbench-topbar-theme-toggle'))
      assert.ok(!view.html.includes('workbench-topbar-agent'))
      assert.ok(!view.html.includes('workbench-topbar-follow'))
      assert.ok(!view.html.includes('workbench-topbar-preview-toggle'))
    }
  }))

/** 构造当前 Thread 的公开节点事实，元数据故意保留冲突的旧进度。 */
function planningFacts(phase: string, threadId = 'current-stage', status = 'requires_user_input'): WorkflowRunPayload {
  return { runId: 'actual-run', threadId, events: [], summary: { phase, status }, state: { phase } } as WorkflowRunPayload
}
function planningMetadata(): ApplicationLifecycle {
  return { application: { id: 'history-test', name: '阶段只读验证' }, revision: 1, updatedAt: '',
    initialization: { stage: 'collecting_requirement', status: 'failed', threadId: 'old-machine', iterationId: 'same-iteration' },
    activeExecutions: {} }
}

test('联合需求文档生成后停在需求确认，当前会话可确认且开发导航不开放', () => {
  withStorage(() => {
    const clarification = { mode: 'requirement_document_confirmation', status: 'requires_user_input' }
    const workflow = { ...planningFacts('requirement_document'), state: {
      phase: 'requirement_document', clarification,
      application_planning_interrupt: { type: 'application_planning_review', phase: 'requirement_document',
        artifact: 'requirement_document', gateId: 'requirement-document-gate', artifactRevision: 'current-draft', clarification }
    } }
    const { html, context } = renderNavigation('requirement-confirmation', undefined, allowed, false, false, workflow)
    assert.equal(context.phase, 'product')
    assertPhaseEnabled(html, '开发', false)
    const access = planningStageAccess({ phase: 'product', workflow, enteredDevelopment: false,
      sessionThreadId: workflow.threadId })
    assert.equal(access.stageActive, true)
    assert.equal(access.historyOnly, false)
    assert.equal(planningWorkflowClarification(workflow)?.mode, 'requirement_document_confirmation')
    assert.equal(ensureApplicationPlanningAction(workflow, {
      requirement_document_confirmation: '确认需求文档，继续'
    }).__applicationPlanningAction, 'confirm')
  })
})

test('进入计划后需求仅可回看，当前计划可对话，旧计划会话不能操作当前确认', () => {
  const input = { lifecycle: planningMetadata(), workflow: planningFacts('technical_planning_review'),
    enteredDevelopment: false, sessionThreadId: 'current-stage' }
  const product = planningStageAccess({ ...input, phase: 'product' })
  assert.equal(product.historyOnly, true)
  assert.equal(product.destination, 'planning')
  assert.equal(planningStageAccess({ ...input, phase: 'planning' }).historyOnly, false)
  assert.equal(planningStageAccess({ ...input, phase: 'planning', sessionThreadId: 'old-plan' }).historyOnly, true)
})

test('真实阶段交接在途时展示同步，完成换绑后恢复当前确认且历史门禁不放开', () => {
  const input = { phase: 'planning' as const, lifecycle: planningMetadata(),
    workflow: planningFacts('planning_stage_entry', 'design-thread'), enteredDevelopment: false, sessionThreadId: 'plan-thread' }
  const syncing = planningStageAccess({ ...input, enteringStage: true })
  assert.equal(syncing.transitioning, true)
  assert.equal(planningStageAccess({ ...input, enteringStage: false }).destination, 'product')
  const workflow = { ...planningFacts('planning_stage_entry', 'plan-thread'), state: {
    phase: 'planning_stage_entry', planning_stage_handoff: { targetPhase: 'planning' } } }
  const ready = planningStageAccess({ ...input, workflow, pendingStageEntryTransferred: true, enteringStage: true })
  assert.equal(ready.historyOnly, false)
  assert.equal(ready.transitioning, undefined)
})

test('设计回看隐藏重复历史提示，计划阶段仍保留返回当前会话入口', () => {
  assert.equal(planningHistoryNoticeVisible('product'), false)
  assert.equal(planningHistoryNoticeVisible('planning'), true)
})

test('开发及后续阶段始终关闭需求和计划自由输入，开发入口不随最远阶段关闭', () => {
  const input = { lifecycle: planningMetadata(), workflow: planningFacts('completed', 'current-stage', 'completed'), enteredDevelopment: true }
  for (const phase of ['product', 'planning'] as const) assert.equal(planningStageAccess({ ...input, phase }).historyOnly, true)
  assert.equal(planningStageAccess({ ...input, phase: 'development' }).historyOnly, false)
})

test('正式修改返回需求或计划时只重新开放当前阶段及真实 Thread', () => {
  for (const [node, phase] of [['product_planning', 'product'], ['technical_planning_review', 'planning']] as const) {
    const input = { lifecycle: planningMetadata(), workflow: planningFacts(node), enteredDevelopment: true }
    assert.equal(planningStageAccess({ ...input, phase, sessionThreadId: 'current-stage' }).historyOnly, false)
    assert.equal(planningStageAccess({ ...input, phase, sessionThreadId: 'old-stage' }).historyOnly, true)
    assert.equal(planningStageAccess({ ...input, phase: phase === 'product' ? 'planning' : 'product' }).historyOnly, true)
  }
})

test('模板首次就绪保留进入开发卡，进入开发后该计划阶段变成只读', () => {
  const input = { phase: 'planning' as const, lifecycle: planningMetadata(), workflow: planningFacts('completed', 'current-stage', 'completed') }
  assert.equal(planningStageAccess({ ...input, enteredDevelopment: false }).historyOnly, false)
  assert.equal(planningStageAccess({ ...input, enteredDevelopment: true }).historyOnly, true)
})

test('首次需求会话沿明确入口绑定当前 Graph，不把初始展示线程误判成历史', () => {
  const input = { phase: 'product' as const, lifecycle: planningMetadata(), workflow: planningFacts('product_planning'),
    enteredDevelopment: false, sessionThreadId: 'initial-visible-session', sessionEntryKey: 'current-stage' }
  assert.equal(planningStageAccess(input).historyOnly, false)
  assert.equal(planningStageAccess({ ...input, sessionEntryKey: 'previous-stage' }).historyOnly, true)
})

test('共享 lifecycle 的开发状态不能覆盖当前 checkpoint 的进入开发事实', () => {
  const lifecycle = planningMetadata()
  lifecycle.developmentArtifacts = { pages: { notice: { initialDevelopmentStatus: 'completed' } }, endpoints: {}, entities: {} }
  const access = planningStageAccess({ phase: 'planning', lifecycle, workflow: planningFacts('completed', 'current-stage', 'completed'), enteredDevelopment: false })
  assert.equal(access.historyOnly, false)
  const entered = planningFacts('completed', 'current-stage', 'completed')
  entered.state = { ...entered.state, planning_development_entered: true }
  assert.equal(planningStageAccess({ phase: 'planning', lifecycle, workflow: entered, enteredDevelopment: false }).historyOnly, true)
})

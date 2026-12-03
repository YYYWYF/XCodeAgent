import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, create } from 'react-test-renderer'
import { renderToStaticMarkup } from 'react-dom/server'
import WorkbenchTopBar from '../src/renderer/src/components/WorkbenchTopBar'
import { WorkbenchPhaseProvider } from '../src/renderer/src/context/WorkbenchPhaseContext'
import { WorkbenchPhaseContext, useWorkbenchPhase, type WorkbenchPhaseContextValue } from '../src/renderer/src/context/workbenchPhaseState'
import { planningStageAccess } from '../src/renderer/src/components/AiChatPanel/planningStageAccess'
import { planningTaskBlock } from '../src/renderer/src/components/AiChatPanel/planningTaskAdmission'
import { planningSnapshotForStage } from '../src/renderer/src/components/AiChatPanel/planningFailureScope'
import { planningMessageAgentPhase } from '../src/renderer/src/components/AiChatPanel/components/MessageList/planningMessageWorkflow'
import { deriveWorkbenchPhase } from '../src/renderer/src/workbenchPhase'
import type { ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import type { ApplicationLifecycle, WorkflowRunPayload } from '../src/renderer/src/typings'

/** 构造实时或 checkpoint 返回的原始节点快照，不预先给出工作台阶段。 */
function workflow(phase: string, status = 'running'): WorkflowRunPayload {
  return { runId: 'current-run', threadId: 'current-thread', events: [],
    summary: { phase, status }, state: { phase, planning_node: phase } }
}

type WorkbenchProbe = {
  readonly navigation: WorkbenchPhaseContextValue
  disabled: (label: string) => boolean
  update: (next?: WorkflowRunPayload, scope?: string, pending?: boolean) => Promise<void>
  reopen: () => Promise<void>
}

/** 在同一工作台内送入连续快照，使用真实 Provider、步骤条及本轮隔离的浏览存储。 */
async function withWorkbench(
  initial: WorkflowRunPayload,
  theme: 'light' | 'dark',
  run: (probe: WorkbenchProbe) => Promise<void>
): Promise<void> {
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const storage = new Map<string, string>()
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { localStorage: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => { storage.set(key, value) },
    removeItem: (key: string) => { storage.delete(key) }
  } } })
  let current: WorkflowRunPayload | undefined = initial
  let scope = initial.threadId
  let pending = false
  let navigation!: WorkbenchPhaseContextValue
  let root: ReturnType<typeof create> | undefined
  /** 捕获真实 Provider 的连续阶段变化，不挂载需要浏览器 DOM 的图标与弹层。 */
  function Probe(): null {
    navigation = useWorkbenchPhase()
    return null
  }
  /** 与工作台相同，新的迭代作用域重新挂载 Provider，普通 Run 和进度帧不重挂。 */
  function view(): JSX.Element {
    return <WorkbenchPhaseProvider key={scope} applicationId="stable-phase" versionId="v1"
      planningThreadId={scope} planningWorkflow={current} planningPending={pending}><Probe /></WorkbenchPhaseProvider>
  }
  try {
    await act(async () => { root = create(view()) })
    await run({
      get navigation() { return navigation },
      /** 读取真实步骤条，检查后继阶段是否意外解锁。 */
      disabled: (label) => {
        const html = renderToStaticMarkup(<WorkbenchPhaseContext.Provider value={navigation}>
          <WorkbenchTopBar application={{ id: 'stable-phase' }} workspaceRoot="/workspace"
            theme={theme} onThemeChange={() => undefined} onReturnWelcome={() => undefined} />
        </WorkbenchPhaseContext.Provider>)
        const button = html.match(/<button\b[^>]*role="tab"[^>]*>[\s\S]*?<\/button>/g)
          ?.find((entry) => entry.includes(`${label}阶段`))
        assert.ok(button, `缺少${label}阶段按钮`)
        return button.includes('disabled=""')
      },
      /** 以新快照重渲染同一轮，只有明确的新迭代才更换作用域。 */
      update: async (next, nextScope = scope, nextPending = false) => {
        current = next
        scope = nextScope
        pending = nextPending
        await act(async () => { root!.update(view()) })
      },
      /** 模拟冷打开：清空内存阶段，仍由当前快照恢复，存储只保留浏览偏好。 */
      reopen: async () => {
        await act(async () => { root!.unmount() })
        await act(async () => { root = create(view()) })
      }
    })
  } finally {
    await act(async () => { root?.unmount() })
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow)
    else Reflect.deleteProperty(globalThis, 'window')
  }
}

for (const theme of ['light', 'dark'] as const) {
  for (const [node, phase] of [['requirements', 'product'], ['technical_planning_generate', 'planning']] as const) {
    test(`运行、停止、失败及无节点进度保留已知${phase}阶段（${theme}）`, async () => {
      await withWorkbench(workflow(node), theme, async (probe) => {
        for (const status of ['running', 'stopped', 'failed']) {
          const incoming = workflow(status, status)
          await probe.update(incoming)
          assert.equal(probe.navigation.phase, phase)
          assert.equal(probe.navigation.derivedPhase, phase)
          assert.equal(probe.disabled('开发'), true)
          assert.equal(probe.disabled('计划'), phase === 'product')
          const access = planningStageAccess({ phase, executionPhase: probe.navigation.derivedPhase,
            workflow: incoming, sessionThreadId: incoming.threadId, enteredDevelopment: false })
          assert.equal(access.historyOnly, false)
          assert.equal(incoming.state?.application_planning_interrupt, undefined, '阶段保持不复制旧确认卡')
        }
        const sparse = { ...workflow(''), state: {}, summary: { status: 'running' } }
        await probe.update(sparse)
        assert.equal(probe.navigation.phase, phase)
        await probe.update(workflow('completed', 'completed'))
        assert.equal(probe.navigation.phase, phase, '普通完成标记不能推进到另一阶段')
      })
    })
  }
}

test('确认设计产物仍在设计，明确进入计划及进入开发的事实才更新阶段', async () => {
  await withWorkbench(workflow('requirements'), 'light', async (probe) => {
    for (const node of ['requirement_document_review', 'ui_confirmation_review', 'planning_stage_entry']) {
      await probe.update(workflow(node, 'requires_user_input'))
      assert.equal(probe.navigation.phase, 'product')
    }
    const enteredPlanning = workflow('planning_stage_entry', 'requires_user_input')
    enteredPlanning.state = { ...enteredPlanning.state, planning_stage_handoff: { targetPhase: 'planning' } }
    await probe.update(enteredPlanning)
    assert.equal(probe.navigation.phase, 'planning')
    await probe.update(workflow('technical_planning_generate'))
    await probe.update(workflow('template_preparation'))
    const ready = workflow('completed', 'completed')
    ready.state = { ...ready.state, template_bootstrap: { status: 'completed' } }
    await probe.update(ready)
    assert.equal(probe.navigation.phase, 'planning')
    assert.equal(probe.disabled('开发'), true)
    await probe.update({ ...ready, state: { ...ready.state, planning_development_entered: true } })
    assert.equal(probe.navigation.phase, 'development')
    await probe.update(undefined, 'new-iteration', true)
    assert.equal(probe.navigation.phase, 'product', '新迭代不继承上一轮开发阶段')
    assert.equal(probe.disabled('开发'), true)
  })
})

test('手动回看与执行阶段分开，冷打开继续按当前 checkpoint 恢复', async () => {
  await withWorkbench(workflow('technical_planning_generate'), 'dark', async (probe) => {
    await act(async () => { probe.navigation.switchPhase('product') })
    const incoming = workflow('running')
    await probe.update(incoming)
    assert.equal(probe.navigation.phase, 'product')
    assert.equal(probe.navigation.derivedPhase, 'planning')
    const access = planningStageAccess({ phase: 'product', executionPhase: probe.navigation.derivedPhase,
      workflow: incoming, enteredDevelopment: false })
    assert.equal(access.historyOnly, true)
    assert.equal(access.destination, 'planning')
    const state = { workflow: incoming, transportState: 'running' } as ApplicationPlanningCurrentState
    assert.equal(planningTaskBlock(state, probe.navigation.derivedPhase)?.phase, 'planning')
    await probe.update(workflow('requirements', 'stopped'))
    await probe.reopen()
    assert.equal(probe.navigation.derivedPhase, 'product', '重开不把旧计划浏览偏好当进度')
    await probe.update(workflow('technical_planning_review', 'requires_user_input'))
    await probe.reopen()
    assert.equal(probe.navigation.derivedPhase, 'planning')
    assert.equal(probe.disabled('开发'), true)
  })
})

test('开发及后续已知节点沿用 lifecycle 活动执行的阶段，设计和计划仍直接采用规划节点', () => {
  const lifecycle: ApplicationLifecycle = {
    application: { id: 'app', name: 'app' }, revision: 1, updatedAt: '',
    activeExecutions: { run: { scope: 'application', targetId: 'app', threadId: 'thread',
      runId: 'run', phase: 'acceptance_review', status: 'running', startedAt: '', updatedAt: '' } }
  }
  for (const node of ['build', 'integration_test', 'code_review', 'acceptance_review']) {
    assert.equal(deriveWorkbenchPhase(lifecycle, workflow(node), 'development'), 'acceptance')
    lifecycle.activeExecutions.run.phase = 'integration_test'
    assert.equal(deriveWorkbenchPhase(lifecycle, workflow(node), 'acceptance'), 'test')
    lifecycle.activeExecutions.run.phase = 'acceptance_review'
  }
  assert.equal(deriveWorkbenchPhase(lifecycle, workflow('requirements'), 'acceptance'), 'product')
  assert.equal(deriveWorkbenchPhase(lifecycle, workflow('technical_planning_generate'), 'acceptance'), 'planning')
})

test('需求联合确认的快照补接与消息归属共用公共阶段解析', () => {
  const review = workflow('requirement_document', 'requires_user_input')
  review.state = { ...review.state, planning_node: 'requirement_document_review' }
  assert.equal(planningSnapshotForStage(review, 'product'), review)
  assert.equal(planningSnapshotForStage(review, 'planning'), undefined)
  assert.equal(planningMessageAgentPhase(review, 'planning'), 'product')
})

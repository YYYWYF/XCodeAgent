import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, create } from 'react-test-renderer'
import { WorkbenchPhaseProvider } from '../src/renderer/src/context/WorkbenchPhaseContext'
import { useWorkbenchPhase, type WorkbenchPhaseContextValue } from '../src/renderer/src/context/workbenchPhaseState'
import { reduceApplicationPlanningCurrentState, type ApplicationPlanningCurrentState } from '../src/renderer/src/service/activeApplicationPlanning'
import { deriveWorkbenchPhase, setPersistedWorkbenchPhase } from '../src/renderer/src/workbenchPhase'
import { getReachedWorkbenchPhase, planningNavigationLimit, recordReachedWorkbenchPhase } from '../src/renderer/src/workbenchPhaseNavigation'
import type { WorkflowRunPayload } from '../src/renderer/src/typings'

/** 构造当前 Thread 的节点快照，测试不连接真实 Backend 或 Electron。 */
function workflow(phase?: string): WorkflowRunPayload {
  return { runId: 'old-run', threadId: 'current-thread', events: [],
    summary: { status: 'stopped', phase }, state: { phase } }
}

test('需求继续的稀疏首帧保留设计阶段，纠正误记的开发到达记录，真实技术节点到达后才点亮计划', async () => {
  const previousWindow = globalThis.window
  const storage = new Map<string, string>()
  globalThis.window = { localStorage: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => { storage.set(key, value) }
  } } as unknown as Window & typeof globalThis
  let current = { application: { id: 'continuation-app' }, threadId: 'current-thread',
    workflow: workflow('requirements'), transportState: 'idle',
    connection: { status: 'healthy', requestGeneration: 0 }
  } as ApplicationPlanningCurrentState
  let navigation!: WorkbenchPhaseContextValue
  /** 捕获真实阶段 Provider，验证阶段、可回访范围与实际落盘值。 */
  function Probe(): null {
    navigation = useWorkbenchPhase()
    return null
  }
  /** 让真实 reducer 的每一帧进入同一个 Provider，不重新构造阶段答案。 */
  function view(): JSX.Element {
    return <WorkbenchPhaseProvider applicationId="continuation-app" versionId="v1"
      planningThreadId="current-thread" planningWorkflow={current.workflow}><Probe /></WorkbenchPhaseProvider>
  }
  /** 通过正式事件入口接收新 Run，旧 Run 不参与比较。 */
  function receive(next: WorkflowRunPayload): void {
    current = reduceApplicationPlanningCurrentState(current, { type: 'workflow_received',
      applicationId: current.application.id, threadId: current.threadId, workflow: next })
  }
  let root: ReturnType<typeof create> | undefined
  try {
    recordReachedWorkbenchPhase('continuation-app', 'v1', 'development', 'current-thread')
    setPersistedWorkbenchPhase('continuation-app', 'v1', 'development', { source: 'auto', iterationToken: 'current-thread' })
    await act(async () => { root = create(view()) })
    assert.equal(navigation.phase, 'product')
    assert.equal(navigation.reachedPhase, 'product')
    assert.equal(getReachedWorkbenchPhase('continuation-app', 'v1', 'current-thread'), 'product')
    await act(async () => { navigation.recordReachedPhase('development') })
    assert.equal(navigation.reachedPhase, 'product', '旧会话浏览记录不能把首次规划重新点亮到开发')
    const sparse = { ...workflow(), runId: 'new-run', summary: { status: 'running', phase: undefined }, state: {} }
    receive(sparse)
    await act(async () => { root!.update(view()) })
    assert.equal(current.workflow?.runId, 'new-run')
    assert.equal(current.workflow?.state?.phase, 'requirements')
    assert.equal(current.workflow?.state?.clarification, undefined, '只保留节点，不复制旧确认卡')
    assert.equal(navigation.phase, 'product')
    assert.equal(navigation.reachedPhase, 'product')
    receive({ ...sparse, summary: { status: 'running', phase: 'technical_planning_begin' },
      state: { phase: 'technical_planning_begin' } })
    await act(async () => { root!.update(view()) })
    // 正常阶段自动推进仍受原来的手动浏览选择控制；可回访范围只到实际计划节点。
    assert.equal(navigation.derivedPhase, 'planning')
    assert.equal(navigation.reachedPhase, 'planning')
    assert.equal(getReachedWorkbenchPhase('continuation-app', 'v1', 'current-thread'), 'planning')
    receive({ ...workflow('completed'), state: { phase: 'completed', planning_development_entered: true } })
    await act(async () => { root!.update(view()) })
    assert.equal(navigation.reachedPhase, 'development', '用户真实进入开发后正常解锁')
  } finally {
    await act(async () => { root?.unmount() })
    globalThis.window = previousWindow
  }
})

test('新迭代等待首次需求时，旧完成及进入开发事实不能接管阶段', () => {
  const pending = workflow('completed')
  pending.state = {
    phase: 'completed',
    awaiting_initial_request: true,
    planning_development_entered: true
  }
  assert.equal(deriveWorkbenchPhase(undefined, pending), 'product')
})

test('二次修改的启动空帧保留原计划位置和开发来源，明确新节点后正常接管', () => {
  const initial = workflow('technical_planning')
  initial.state = { ...initial.state, formal_revision: { sourceThreadId: 'development-thread' } }
  const current = { application: { id: 'revision-app' }, threadId: initial.threadId, workflow: initial,
    connection: { status: 'healthy', requestGeneration: 0 }
  } as ApplicationPlanningCurrentState
  const incoming = { ...workflow(), runId: 'new-revision-run', summary: { status: 'running' }, state: {} }
  const next = reduceApplicationPlanningCurrentState(current, { type: 'workflow_received',
    applicationId: 'revision-app', threadId: initial.threadId, workflow: incoming })
  assert.equal(deriveWorkbenchPhase(undefined, next.workflow), 'planning')
  assert.deepEqual(next.workflow?.state?.formal_revision, initial.state.formal_revision)
  assert.equal(planningNavigationLimit(next.workflow), undefined, '开发来源修订仍可回访开发阶段')
  assert.deepEqual(incoming.state, {}, '不修改收到的原始帧')
  assert.equal(deriveWorkbenchPhase(undefined, workflow()), 'product', '首次空规划不能默认进入开发')
})

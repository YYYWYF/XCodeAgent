import assert from 'node:assert/strict'
import './dagConfirmationPresentation.test'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  buildWorkflowForwardedProps,
  newerDagGenerationSnapshot,
  readDagGenerationSnapshot
} from '../src/renderer/src/service/agUiAgent'
import type {
  DagGenerationSnapshot,
  DagGenerationUnitRecord
} from '../src/renderer/src/service/agUiAgent'
import { processStepsForDisplay } from '../src/renderer/src/service/processStepHistory'
import ProcessSteps from '../src/renderer/src/components/AiChatPanel/components/ProcessSteps'
import DagGenerationProgress from '../src/renderer/src/components/AiChatPanel/components/ProcessSteps/DagGenerationProgress'
import {
  dagGenerationCompletionSummary,
  pendingDagManualNavigationDecision,
  pendingDagGuidanceStorageKey,
  pendingDagPlanIdentityKey,
  recordPendingDagPlanAutoGuided,
  shouldRenderPendingDagConfirmationTab,
  shouldAutoGuidePendingDagPlan,
  wasPendingDagPlanAutoGuided
} from '../src/renderer/src/components/AiChatPanel/dagPendingPlanPresentation'
import {
  dagGenerationStrategyLabel,
  dagGenerationSummaryCopy,
  dagGenerationIssueMessage,
  dagGenerationUnitAttemptCopy,
  dagGenerationUnitDisplayName,
  dagGenerationUnitStatusLabel,
  dagGenerationUnitTaskCopy,
  currentDagConfirmationDraftIdentity,
  currentDagConfirmationPlan,
  bindDagConfirmationDraftIdentity,
  latestDagGenerationSnapshot,
  pendingDagConfirmationExecution,
  pendingDagConfirmationWorkflow,
  pendingDagOwnerSessionId,
  planningRefreshState
} from '../src/renderer/src/components/AiChatPanel/stageOutputState'
import {
  workflowInteractionAvailability,
  workflowMessageInteractionAvailability
} from '../src/renderer/src/components/AiChatPanel/planExecutionMode'
import {
  applicationMutationReadonlyForSession,
  hasActiveSessionExecution,
  resolveApplicationMutationOwnership
} from '../src/renderer/src/components/AiChatPanel/applicationOwnership'
import {
  createSessionIdentity,
  isSameDagPlanningScope,
  type SessionExecutionEntry
} from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import { maybeRefreshPendingPlanLifecycleAfterGeneration } from '../src/renderer/src/components/AiChatPanel/pendingPlanLifecycleRefresh'
import { workflowClarification } from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/workflowClarification'
import {
  TaskDetails,
  TaskHeader
} from '../src/renderer/src/components/AiChatPanel/components/WorkflowRunCard/BuildTaskPlanConfirmationContent'
import { latestApplicationLifecycle } from '../src/renderer/src/hooks/useApplicationLifecycleStore'
import type { AgentChatMessage } from '../src/renderer/src/components/AiChatPanel/types'
import type {
  ApplicationLifecycle,
  WorkflowClarification,
  WorkbenchExecution,
  WorkflowRunPayload
} from '../src/renderer/src/typings'

test('DAG 任务列表为新增和复用任务展示序号与业务标题', () => {
  const markup = renderToStaticMarkup(
    createElement(
      'div',
      null,
      createElement(TaskHeader, {
        index: 0,
        task: { id: 'new-task', title: '实现订单接口', description: '', reviewRole: 'new' }
      }),
      createElement(TaskHeader, {
        index: 1,
        task: { id: 'reused-task', title: '复用基础客户端', description: '', reviewRole: 'reused' }
      })
    )
  )

  assert.match(markup, /task-index">1<\/span>/)
  assert.match(markup, /task-index">2<\/span>/)
  assert.match(markup, /实现订单接口/)
  assert.match(markup, /复用基础客户端/)
})

test('展开 DAG 任务时校验验收文本，异常数据不会中断详情渲染', () => {
  const task = { id: 'orders', title: '实现订单接口', description: '' }
  // 模拟 AG-UI 中静态类型无法约束的引用对象与无效数组元素。
  const cases: ReadonlyArray<readonly [unknown, number]> = [
    [{ $artifact: { artifactId: 'checks' } }, 0],
    [['查询订单', null, {}, '  ', '处理无权限请求'], 2]
  ]
  for (const [value, count] of cases) {
    const markup = renderToStaticMarkup(
      createElement(TaskDetails, { task: { ...task, businessAcceptanceTexts: value as string[] } })
    )
    assert.ok(markup.includes(`待验收</span><small>${count} 项</small>`), markup)
  }
})

test('仅匹配最终 Pending PlanningRun 的完整快照才能提供完成计数', () => {
  const finalSnapshot = snapshot({ phase: 'persisting_pending' }, [
    unit({ status: 'candidate_ready', retainedTaskCount: 1, candidateTaskCount: 2 })
  ])

  assert.deepEqual(dagGenerationCompletionSummary(finalSnapshot, 'planning-run-1'), {
    readyUnitCount: 1,
    unitCount: 1,
    addedTaskCount: 2,
    reusedTaskCount: 1
  })
  assert.equal(dagGenerationCompletionSummary(finalSnapshot, 'another-planning-run'), undefined)
  assert.equal(dagGenerationCompletionSummary(snapshot(), 'planning-run-1'), undefined)
})

test('左侧完成卡提供去确认入口并保留可展开的生成详情', () => {
  const finalSnapshot = snapshot({ phase: 'persisting_pending' }, [
    unit({ status: 'candidate_ready', retainedTaskCount: 1, candidateTaskCount: 2 })
  ])
  const summary = dagGenerationCompletionSummary(finalSnapshot, 'planning-run-1')
  const markup = renderToStaticMarkup(
    createElement(DagGenerationProgress, {
      completion: { summary, onGoToConfirmation: () => undefined },
      snapshot: finalSnapshot
    })
  )

  assert.match(markup, /任务生成完成/)
  assert.match(markup, /任务计划已准备好，请确认后继续开发。/)
  assert.match(markup, /去确认/)
  assert.match(markup, /1\/1 项工作已就绪/)
  assert.match(markup, /新增 2 项任务/)
  assert.match(markup, /查看生成明细/)
  assert.match(markup, /未命名页面/)
})

test('当前 PendingPlan 完成态覆盖旧 Run 的活动快照，匹配快照保留明细与导航', () => {
  const finalSnapshot = snapshot({ phase: 'persisting_pending' }, [
    unit({ status: 'candidate_ready', candidateTaskCount: 2 })
  ])
  const completionSummary = dagGenerationCompletionSummary(finalSnapshot, 'planning-run-1')
  assert.ok(completionSummary)

  /** 渲染单个步骤以比较旧快照与当前 PendingPlan 完成态。 */
  const renderProgress = (dagGeneration: DagGenerationSnapshot): string =>
    renderToStaticMarkup(
      createElement(ProcessSteps, {
        dagPendingPlanCompletion: {
          planningRunId: 'planning-run-1',
          summary: completionSummary
        },
        loading: false,
        onOpenPendingDagConfirmation: () => undefined,
        steps: [
          {
            id: 'planning',
            kind: 'workflow',
            status: 'completed',
            title: '生成任务计划',
            detail: '',
            sequence: 1,
            nodeName: 'prepare_build_tasks',
            dagGeneration
          }
        ]
      })
    )

  const staleActiveMarkup = renderProgress(
    snapshot({ planningRunId: 'planning-run-old', phase: 'generating_units' }, [
      unit({ status: 'generating' })
    ])
  )
  assert.doesNotMatch(staleActiveMarkup, /任务生成进度/)
  assert.doesNotMatch(staleActiveMarkup, /<details class="xa-process-steps xa-completed" open=""/)

  const currentMarkup = renderProgress(finalSnapshot)
  assert.match(currentMarkup, /任务生成完成/)
  assert.match(currentMarkup, /去确认/)
  assert.match(currentMarkup, /查看生成明细/)
  // 模拟切回会话后的首次渲染：外层轨迹及 DAG 节点均展开，内部过程记录仍可收起。
  assert.match(currentMarkup, /<details class="xa-process-steps xa-completed" open=""/)
  assert.match(
    currentMarkup,
    /<details class="xa-process-step [^"]*has-dag-generation[^"]*" open=""/
  )
  assert.doesNotMatch(currentMarkup, /<details class="xa-dag-generation-details[^"]*" open=""/)
})

test('已消费 PendingPlan 和普通完成步骤在重进会话时保持归档收起', () => {
  const markup = renderToStaticMarkup(
    createElement(ProcessSteps, {
      loading: false,
      steps: [
        {
          id: 'planning',
          kind: 'workflow',
          status: 'completed',
          title: '生成任务计划',
          detail: '',
          sequence: 1,
          nodeName: 'prepare_build_tasks',
          dagGeneration: snapshot({ status: 'completed' })
        }
      ]
    })
  )
  assert.doesNotMatch(markup, /<details class="xa-process-steps xa-completed" open=""/)
  assert.doesNotMatch(markup, /去确认/)
})

test('恢复快照不完整时显示无伪造计数的完成入口，Tab 仅对当前 owner 显示', () => {
  const markup = renderToStaticMarkup(
    createElement(DagGenerationProgress, {
      completion: { onGoToConfirmation: () => undefined }
    })
  )

  assert.match(markup, /任务生成完成/)
  assert.match(markup, /去确认/)
  assert.doesNotMatch(markup, /\d+\/\d+ 项工作已就绪/)
  assert.equal(shouldRenderPendingDagConfirmationTab(false), false)
  assert.equal(shouldRenderPendingDagConfirmationTab(true), true)
})

test('自动引导按应用、owner 与 DraftIdentity 去重，新 DraftIdentity 可以再次引导', () => {
  const values = new Map<string, string>()
  const storage = {
    getItem: (key: string): string | null => values.get(key) || null,
    setItem: (key: string, value: string): void => {
      values.set(key, value)
    }
  }
  const storageKey = pendingDagGuidanceStorageKey('app-a', 'session-a')
  const identityKey = pendingDagPlanIdentityKey({
    planningRunId: 'planning-run-a',
    draftDigest: DAG_DRAFT_DIGEST
  })
  assert.ok(storageKey)
  assert.ok(identityKey)
  assert.notEqual(
    pendingDagGuidanceStorageKey('app-a', 'session-a'),
    pendingDagGuidanceStorageKey('app-b', 'session-a')
  )
  assert.notEqual(
    pendingDagGuidanceStorageKey('app-a', 'session-a'),
    pendingDagGuidanceStorageKey('app-a', 'session-b')
  )
  assert.equal(shouldAutoGuidePendingDagPlan(identityKey, ''), true)
  assert.equal(wasPendingDagPlanAutoGuided(storage, storageKey, identityKey), false)
  assert.equal(recordPendingDagPlanAutoGuided(storage, storageKey, identityKey), true)
  assert.equal(wasPendingDagPlanAutoGuided(storage, storageKey, identityKey), true)
  assert.equal(shouldAutoGuidePendingDagPlan(identityKey, identityKey), false)
  const nextIdentityKey = `planning-run-b:${'a'.repeat(64)}`
  assert.equal(shouldAutoGuidePendingDagPlan(nextIdentityKey, identityKey), true)
})

test('手动去确认只检查当前 owner，可重复导航且不重置已打开的确认视图', () => {
  assert.equal(pendingDagManualNavigationDecision(false, false), 'unavailable')
  assert.equal(pendingDagManualNavigationDecision(true, true), 'already-showing')
  assert.equal(pendingDagManualNavigationDecision(true, false), 'navigate')
  assert.equal(pendingDagManualNavigationDecision(true, false), 'navigate')
})

/** 构造 DAG Planning owner 测试所需的最小活动 execution。 */
function ownershipExecution(overrides: Partial<WorkbenchExecution> = {}): WorkbenchExecution {
  return {
    scope: 'application',
    targetId: 'application',
    threadId: 'thread-a',
    runId: 'run-a',
    phase: 'prepare_build_tasks',
    status: 'running',
    startedAt: '2026-09-14T00:00:00Z',
    updatedAt: '2026-09-14T00:00:01Z',
    ...overrides
  }
}

/** 构造只包含当前 owner projection 的生命周期，测试不依赖磁盘或 React。 */
function ownershipLifecycle(
  executions: WorkbenchExecution[] = [],
  planningRefresh?: Record<string, unknown>
): ApplicationLifecycle {
  return {
    application: { id: 'app-owner', name: 'Owner' },
    updatedAt: '2026-09-14T00:00:01Z',
    revision: 1,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: Object.fromEntries(
      executions.map((execution) => [execution.runId, execution])
    ),
    extensions: planningRefresh ? { planningRefresh } : {}
  } as unknown as ApplicationLifecycle
}

/** 构造会话列表，让 owner selector 可以验证 session 与 thread 两种身份匹配。 */
function ownershipSessions(): Array<{
  id: string
  title: string
  threadId: string
  workbenchPhase: 'development' | 'test' | 'review'
}> {
  return [
    { id: 'session-a', title: '会话 A', threadId: 'thread-a', workbenchPhase: 'development' },
    { id: 'session-b', title: '会话 B', threadId: 'thread-b', workbenchPhase: 'test' }
  ]
}

/** 构造前端本地登记的 DAG Planning execution，模拟 AG-UI lifecycle 首帧之前的窗口。 */
function localDagExecution(
  status: SessionExecutionEntry['status'] = 'starting',
  sessionId = 'session-a',
  threadId = 'thread-a',
  phase = 'prepare_build_tasks',
  executionThreadId = threadId
): SessionExecutionEntry {
  return {
    identity: createSessionIdentity({
      workspaceRoot: '/workspace/app',
      editorMode: 'frontend',
      sessionId,
      threadId,
      workflowId: 'app-owner',
      workbenchPhase: 'development'
    }),
    executionThreadId,
    status,
    conversation: false,
    phase
  }
}

/** 构造最小 Workflow，覆盖当前 clarification 与历史 DAG 投影的优先级。 */
function interactionWorkflow(
  currentMode?: string,
  historicalMode = 'build_task_plan_confirmation'
): WorkflowRunPayload {
  const clarification: WorkflowClarification | undefined = currentMode
    ? { mode: currentMode, status: 'requires_user_input' }
    : undefined
  return {
    runId: 'workflow-interaction',
    threadId: 'thread-a',
    summary: {
      status: 'requires_user_input',
      phase: 'unit_test',
      clarification,
      buildTaskPlanConfirmation: { mode: historicalMode, action: 'confirm' }
    },
    events: []
  }
}

const DAG_DRAFT_DIGEST = 'f'.repeat(64)

/** 构造一个完整 Unit，测试只覆盖被覆写的进度事实。 */
function unit(overrides: Partial<DagGenerationUnitRecord> = {}): DagGenerationUnitRecord {
  return {
    id: 'page:orders',
    kind: 'page',
    participation: 'generate_only',
    generationStrategy: 'model',
    status: 'pending',
    generationRound: 1,
    attemptInRound: 0,
    localAttemptLimit: 3,
    totalAttempts: 0,
    retainedTaskCount: 0,
    reusableCapabilityCount: 0,
    candidateTaskCount: 0,
    issues: [],
    ...overrides
  }
}

/** 构造新版 PlanningRun Snapshot，确保测试覆盖当前唯一协议。 */
function snapshot(
  overrides: Partial<DagGenerationSnapshot> = {},
  units: DagGenerationUnitRecord[] = [unit()]
): DagGenerationSnapshot {
  return {
    schemaVersion: 'dag-generation.v1',
    planningRunId: 'planning-run-1',
    revision: 1,
    status: 'active',
    phase: 'generating_units',
    globalRepairRound: 0,
    globalRepairLimit: 2,
    units,
    globalIssues: [],
    summary: {
      unitCount: units.length,
      readyUnitCount: units.filter((item) =>
        ['not_required', 'candidate_ready'].includes(item.status)
      ).length,
      pendingUnitCount: units.filter((item) => item.status === 'pending').length,
      activeUnitCount: units.filter((item) => ['generating', 'validating'].includes(item.status))
        .length,
      roundExhaustedUnitCount: units.filter((item) => item.status === 'round_exhausted').length,
      abortedUnitCount: units.filter((item) => item.status === 'aborted').length,
      retainedTaskCount: units.reduce((count, item) => count + item.retainedTaskCount, 0),
      candidateTaskCount: units.reduce((count, item) => count + item.candidateTaskCount, 0),
      unitIssueCount: units.reduce((count, item) => count + item.issues.length, 0),
      globalIssueCount: 0,
      failureIssueCount: 0
    },
    ...overrides
  }
}

/** 构造带稳定 DraftIdentity 的 Build DAG 待确认 execution。 */
function pendingDagExecution(): WorkbenchExecution {
  return {
    scope: 'application',
    targetId: 'application',
    threadId: 'thread-dag-transition',
    runId: 'workflow-dag-transition',
    phase: 'prepare_build_tasks',
    status: 'awaiting_user',
    pendingInteraction: {
      id: 'interaction-current',
      type: 'task_plan_confirmation',
      basedOnRevision: 7,
      payload: {
        mode: 'build_task_plan_confirmation',
        draftIdentity: {
          ownerSessionId: 'session-dag-transition',
          planningRunId: 'planning-dag-transition',
          draftDigest: DAG_DRAFT_DIGEST
        }
      },
      artifactRefs: [],
      createdAt: '2026-09-10T00:00:01Z',
      submittedAt: null
    },
    startedAt: '2026-09-10T00:00:00Z',
    updatedAt: '2026-09-10T00:00:01Z'
  }
}

/** 构造 interaction 帧尚未同步、但 DraftIdentity 与当前 Pending 一致的确认 Workflow。 */
function dagConfirmationWorkflow(lifecycle: ApplicationLifecycle): WorkflowRunPayload {
  const execution = pendingDagExecution()
  const snapshotExecution = {
    ...execution,
    pendingInteraction: execution.pendingInteraction
      ? {
          ...execution.pendingInteraction,
          id: 'interaction-workflow-frame',
          basedOnRevision: 6
        }
      : undefined
  }
  const snapshotLifecycle = {
    ...lifecycle,
    revision: 6,
    activeExecutions: { [snapshotExecution.runId]: snapshotExecution }
  }
  const clarification = {
    mode: 'build_task_plan_confirmation',
    status: 'requires_user_input',
    draftIdentity: {
      ownerSessionId: 'session-dag-transition',
      planningRunId: 'planning-dag-transition',
      draftDigest: DAG_DRAFT_DIGEST
    },
    taskPlan: { confirmationStatus: 'pending', reviewTasks: [] }
  }
  return {
    runId: execution.runId,
    threadId: execution.threadId,
    events: [],
    summary: {
      status: 'requires_user_input',
      phase: 'prepare_build_tasks',
      clarification,
      lifecycle: snapshotLifecycle
    },
    state: { ...({ clarification, lifecycle: snapshotLifecycle }), ...({ clarification, lifecycle: snapshotLifecycle }) }} as unknown as WorkflowRunPayload
}

/** 构造 DAG 已确认后进入 Unit Test 的交互，保留历史 DAG 投影以覆盖回归。 */
function unitTestConfirmationTransition(): {
  workflow: WorkflowRunPayload
  lifecycle: ApplicationLifecycle
} {
  const execution: WorkbenchExecution = {
    scope: 'application',
    targetId: 'application',
    threadId: 'thread-unit-test-transition',
    runId: 'workflow-unit-test-transition',
    phase: 'unit_test',
    status: 'awaiting_user',
    pendingInteraction: {
      id: 'interaction-unit-test',
      type: 'unit_test_confirmation',
      basedOnRevision: 12,
      payload: { mode: 'unit_test_confirmation' },
      artifactRefs: [],
      createdAt: '2026-09-11T00:00:00Z',
      submittedAt: null
    },
    startedAt: '2026-09-11T00:00:00Z',
    updatedAt: '2026-09-11T00:00:01Z'
  }
  const lifecycle = {
    application: { id: 'app-unit-test-transition', name: 'App' },
    updatedAt: '2026-09-11T00:00:01Z',
    revision: 12,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: { [execution.runId]: execution },
    extensions: {}
  } as unknown as ApplicationLifecycle
  const clarification = {
    mode: 'unit_test_confirmation',
    status: 'requires_user_input',
    message: '单元测试已完成，请确认是否继续。'
  }
  const historicalDagConfirmation = {
    mode: 'build_task_plan_confirmation',
    status: 'completed',
    taskPlan: { confirmationStatus: 'confirmed', reviewTasks: [] }
  }
  return {
    lifecycle,
    workflow: {
      runId: execution.runId,
      threadId: execution.threadId,
      events: [],
      summary: {
        status: 'requires_user_input',
        phase: 'unit_test',
        clarification,
        buildTaskPlanConfirmation: historicalDagConfirmation,
        lifecycle
      },
      state: { ...({ clarification, lifecycle }), ...({ clarification, lifecycle }) }} as unknown as WorkflowRunPayload
  }
}

test('DAG Confirm 后进入 Unit Test 时，当前 clarification 优先于历史 DAG 投影', () => {
  const { workflow, lifecycle } = unitTestConfirmationTransition()

  assert.equal(currentDagConfirmationPlan(workflow), undefined)
  assert.equal(workflowInteractionAvailability(workflow, lifecycle), 'active')
  assert.equal(workflowMessageInteractionAvailability(workflow, lifecycle, false, false), 'active')
})

test('Confirm completed 的 clear confirmation 即使带旧 taskPlan 也不可再次操作', () => {
  const workflow = {
    runId: 'workflow-confirmed',
    threadId: 'thread-confirmed',
    events: [],
    summary: {
      status: 'completed',
      phase: 'build',
      clarification: {},
      buildTaskPlanConfirmation: {
        mode: 'build_task_plan_confirmation',
        status: 'clear',
        confirmationStatus: 'confirmed',
        taskPlan: { confirmationStatus: 'confirmed', reviewTasks: [] }
      }
    },
    state: { ...({ clarification: {} }), ...({ clarification: {} }) }} as unknown as WorkflowRunPayload

  assert.equal(currentDagConfirmationPlan(workflow), undefined)
})

test('当前 clarification 仍是 DAG confirmation 时继续遵守 terminal stale 防护', () => {
  const execution = pendingDagExecution()
  const lifecycle = {
    application: { id: 'app-dag-terminal', name: 'App' },
    updatedAt: '2026-09-11T00:00:01Z',
    revision: 8,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: { [execution.runId]: execution },
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
  const workflow = dagConfirmationWorkflow(lifecycle)

  assert.equal(workflowInteractionAvailability(workflow, lifecycle), 'stale')
  assert.equal(workflowMessageInteractionAvailability(workflow, lifecycle, false, false), 'stale')
})

test('当前 clarification 缺失时，PendingPlan recovery 仍使用历史 DAG confirmation fallback', () => {
  const confirmation = {
    mode: 'build_task_plan_confirmation',
    status: 'requires_user_input',
    draftIdentity: {
      ownerSessionId: 'session-recovered',
      planningRunId: 'planning-recovered',
      draftDigest: 'a'.repeat(64)
    },
    taskPlan: { confirmationStatus: 'pending', reviewTasks: [] }
  }
  const lifecycle = {
    application: { id: 'app-recovered', name: 'App' },
    updatedAt: '2026-09-11T00:00:02Z',
    revision: 12,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: {},
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-recovered',
        workflowRunId: 'workflow-recovered',
        ownerSessionId: 'session-recovered',
        draftDigest: 'a'.repeat(64),
        confirmation,
        message: '已从 PendingPlan 恢复待确认任务规划。'
      }
    }
  } as unknown as ApplicationLifecycle
  const workflow = {
    runId: 'workflow-recovered',
    threadId: 'thread-recovered',
    events: [],
    summary: {
      status: 'requires_user_input',
      phase: 'prepare_build_tasks',
      buildTaskPlanConfirmation: confirmation,
      lifecycle
    },
    state: { ...({ lifecycle }), ...({ lifecycle }) }} as unknown as WorkflowRunPayload

  assert.equal(workflowInteractionAvailability(workflow, lifecycle), 'active')
  assert.equal(workflowMessageInteractionAvailability(workflow, lifecycle, false, false), 'active')
})

test('新版 Snapshot 会严格解析，并丢弃 Candidate 正文和旧 stages 协议', () => {
  const issueWithPrivateTaskId = {
    code: 'unit.contract',
    level: 'unit',
    category: 'contract',
    unitIds: ['page:orders'],
    taskIds: ['candidate:secret'],
    retryUnitIds: ['page:orders'],
    retryable: true,
    message: '契约需要修复'
  }
  const parsed = readDagGenerationSnapshot({
    ...snapshot({}, [
      unit({
        displayName: '订单列表页面',
        participation: 'reuse_and_generate',
        status: 'candidate_ready',
        retainedTaskCount: 2,
        candidateTaskCount: 1,
        issues: [issueWithPrivateTaskId]
      })
    ]),
    tasks: [{ id: 'candidate:secret', body: 'candidate-body-must-stay-private' }],
    candidateBody: 'candidate-body-must-stay-private'
  })

  assert.ok(parsed)
  assert.equal(parsed.schemaVersion, 'dag-generation.v1')
  assert.equal(parsed.planningRunId, 'planning-run-1')
  assert.equal(parsed.revision, 1)
  assert.equal(parsed.units[0]?.participation, 'reuse_and_generate')
  assert.equal(parsed.units[0]?.displayName, '订单列表页面')
  assert.equal(parsed.units[0]?.issues[0]?.message, '契约需要修复')
  assert.equal('tasks' in parsed, false)
  assert.equal(JSON.stringify(parsed).includes('candidate-body-must-stay-private'), false)
  assert.equal(JSON.stringify(parsed).includes('candidate:secret'), false)
  assert.equal(readDagGenerationSnapshot({ stages: [] }), undefined)
})

test('任一 Unit 的未知生命周期枚举或空 id 会拒绝整份 Snapshot', () => {
  const invalidUnits = [
    { ...unit(), participation: 'some_future_participation' },
    { ...unit(), generationStrategy: 'some_future_strategy' },
    { ...unit(), status: 'some_future_status' },
    { ...unit(), id: '' }
  ]

  for (const invalidUnit of invalidUnits) {
    assert.equal(
      readDagGenerationSnapshot({
        ...snapshot(),
        units: [unit({ id: 'page:valid' }), invalidUnit]
      }),
      undefined
    )
  }
})

test('Unit 协议校验覆盖展示上限之外的条目，合法列表仍只展示前 200 条', () => {
  const units = Array.from({ length: 201 }, (_, index) => unit({ id: `page:${index}` }))
  const parsed = readDagGenerationSnapshot(snapshot({}, units))

  assert.ok(parsed)
  assert.equal(parsed.units.length, 200)
  assert.equal(parsed.summary.unitCount, 201)
  assert.equal(
    readDagGenerationSnapshot({
      ...snapshot({}, units),
      units: [...units.slice(0, 200), { ...unit({ id: 'page:200' }), status: 'some_future_status' }]
    }),
    undefined
  )
})

test('所有 Unit 状态都有稳定展示，waiting 与 round_exhausted 不伪装为百分比或 Run failed', () => {
  const statuses = [
    'not_required',
    'pending',
    'generating',
    'validating',
    'candidate_ready',
    'round_exhausted',
    'aborted'
  ] as const
  const labels = statuses.map((status) => dagGenerationUnitStatusLabel(unit({ status })))

  assert.deepEqual(labels, [
    '无需生成',
    '等待生成',
    '生成中',
    '校验中',
    '生成完成',
    '本轮尝试已用尽',
    '已终止'
  ])
  const exhausted = snapshot({}, [unit({ status: 'round_exhausted' })])
  assert.equal(dagGenerationSummaryCopy(exhausted), '部分开发任务本轮尝试已用尽')
  assert.equal(dagGenerationSummaryCopy(exhausted).includes('failed'), false)
  assert.equal(JSON.stringify(exhausted).toLowerCase().includes('percent'), false)
})

test('模型重试与 reuse_and_generate 显示真实 attempt 和安全任务计数', () => {
  const retrying = unit({
    participation: 'reuse_and_generate',
    status: 'generating',
    attemptInRound: 2,
    totalAttempts: 2,
    retainedTaskCount: 2,
    candidateTaskCount: 1
  })

  assert.equal(dagGenerationUnitAttemptCopy(retrying), '第 2/3 次尝试')
  assert.equal(dagGenerationUnitTaskCopy(retrying), '复用 2 项 · 新增 1 项')
  assert.equal(dagGenerationStrategyLabel(retrying), '部分复用 · 部分新增')
})

test('Global repair 显示真实轮次，failed/cancelled 只由 Run status 决定', () => {
  const repairing = snapshot({ globalRepairRound: 1, globalRepairLimit: 2 })
  assert.equal(dagGenerationSummaryCopy(repairing), '正在进行全局修复，第 1/2 轮')
  assert.equal(dagGenerationSummaryCopy(snapshot({ status: 'failed' })), '执行计划生成失败')
  assert.equal(dagGenerationSummaryCopy(snapshot({ status: 'cancelled' })), '执行计划生成已取消')
})

test('修复轮次不能覆盖当前汇总、校验和保存阶段', () => {
  const expected = {
    preparing: '正在准备开发任务',
    global_check: '正在进行全局校验',
    assembling: '正在汇总开发任务',
    validating: '正在校验执行计划',
    persisting_pending: '正在保存待确认计划'
  } as const
  for (const [phase, copy] of Object.entries(expected)) {
    assert.equal(
      dagGenerationSummaryCopy(snapshot({
        phase: phase as DagGenerationSnapshot['phase'], globalRepairRound: 1,
        summary: { ...snapshot().summary, roundExhaustedUnitCount: 1 }
      })),
      copy
    )
  }
})

test('shell、无需参与和复用状态区分展示，auth 确定性生成不展示虚假 attempt', () => {
  const shell = unit({
    id: 'frontend:shell',
    participation: 'prerequisite_only',
    generationStrategy: 'prerequisite_only',
    status: 'not_required',
    localAttemptLimit: 0
  })
  const reusedShell = unit({
    id: 'frontend:shell',
    participation: 'reuse_only',
    generationStrategy: 'reuse_only',
    status: 'not_required',
    localAttemptLimit: 0
  })
  const notRequired = unit({
    id: 'backend:bootstrap',
    kind: 'backend',
    participation: 'not_required',
    generationStrategy: 'not_required',
    status: 'not_required',
    localAttemptLimit: 0
  })
  const authorization = unit({
    id: 'authorization:bootstrap',
    kind: 'authorization',
    generationStrategy: 'deterministic',
    status: 'candidate_ready',
    attemptInRound: 0,
    localAttemptLimit: 0
  })

  assert.equal(dagGenerationUnitStatusLabel(shell), '无需生成')
  assert.equal(dagGenerationUnitStatusLabel(reusedShell), '无需生成')
  assert.equal(dagGenerationUnitStatusLabel(notRequired), '无需生成')
  assert.equal(dagGenerationStrategyLabel(notRequired), '无新增任务需求')
  assert.equal(dagGenerationStrategyLabel(shell), '前置条件已满足')
  assert.equal(dagGenerationStrategyLabel(reusedShell), '已有职责已满足')
  assert.equal(dagGenerationStrategyLabel(authorization), '系统生成')
  assert.equal(dagGenerationUnitAttemptCopy(authorization), '')
})

test('reuse_only 会按真实复用对象选择准确中文策略', () => {
  const retainedTasks = unit({
    participation: 'reuse_only',
    generationStrategy: 'reuse_only',
    status: 'not_required',
    retainedTaskCount: 2
  })
  const reusableCapability = unit({
    participation: 'reuse_only',
    generationStrategy: 'reuse_only',
    status: 'not_required',
    reusableCapabilityCount: 1
  })

  assert.equal(dagGenerationStrategyLabel(retainedTasks), '复用已有任务')
  assert.equal(dagGenerationStrategyLabel(reusableCapability), '沿用已有能力')
})

test('Unit 业务名、共享能力名和历史快照兜底均不显示内部 ID', () => {
  const namedPage = unit({ displayName: '订单列表页面' })
  const sharedApiClient = unit({ id: 'frontend:api-client', kind: 'frontend' })
  const unnamedPages = [
    unit({ id: 'page:one', displayName: undefined }),
    unit({ id: 'page:two', displayName: undefined })
  ]

  assert.equal(dagGenerationUnitDisplayName(namedPage, 0, [namedPage]), '订单列表页面')
  assert.equal(
    dagGenerationUnitDisplayName(sharedApiClient, 0, [sharedApiClient]),
    '前端接口调用封装'
  )
  assert.equal(
    dagGenerationUnitDisplayName(unnamedPages[0], 0, unnamedPages),
    '未命名页面（第 1 项）'
  )
  assert.equal(
    dagGenerationUnitDisplayName(unnamedPages[1], 1, unnamedPages),
    '未命名页面（第 2 项）'
  )
  assert.equal(dagGenerationUnitDisplayName(namedPage, 0, [namedPage]).includes(namedPage.id), false)
  assert.equal(
    dagGenerationIssueMessage('【page:orders】的依赖需要校验', [namedPage]),
    '【订单列表页面】的依赖需要校验'
  )
})

test('进度卡完整展示中文阶段、状态、策略、尝试和任务数量', () => {
  const current = snapshot(
    {
      globalRepairRound: 1,
      globalIssues: [
        {
          code: 'GLOBAL_CHECK',
          level: 'global',
          category: 'validation',
          unitIds: ['page:orders'],
          retryUnitIds: [],
          retryable: true,
          message: '【page:orders】的接口依赖仍需校验'
        }
      ]
    },
    [
      unit({
        displayName: '订单列表页面',
        participation: 'reuse_and_generate',
        status: 'generating',
        attemptInRound: 1,
        retainedTaskCount: 2,
        candidateTaskCount: 1
      })
    ]
  )
  const markup = renderToStaticMarkup(createElement(DagGenerationProgress, { snapshot: current }))

  for (const copy of [
    '正在进行全局修复，第 1/2 轮',
    '正在生成开发任务',
    '全局修复 第 1/2 轮',
    '全局校验问题',
    '订单列表页面',
    '部分复用 · 部分新增',
    '生成中',
    '第 1/3 次尝试',
    '复用 2 项 · 新增 1 项',
    '【订单列表页面】的接口依赖仍需校验'
  ]) {
    assert.ok(markup.includes(copy), `缺少展示文案：${copy}`)
  }
  assert.equal(markup.includes('进度版本'), false)
  assert.equal(
    /page:orders|Global repair|Global issues|candidate_ready|reuse_and_generate|attempt 1\/3/.test(
      markup
    ),
    false
  )
})

test('同一 PlanningRun 的旧 revision 不会覆盖新状态', () => {
  const newer = snapshot({ revision: 9 }, [
    unit({ status: 'validating', attemptInRound: 2, totalAttempts: 2 })
  ])
  const older = snapshot({ revision: 8 }, [unit({ status: 'generating', attemptInRound: 1 })])

  assert.equal(newerDagGenerationSnapshot(newer, older)?.revision, 9)
  assert.equal(newerDagGenerationSnapshot(older, newer)?.revision, 9)

  const messages = [
    {
      id: 1,
      role: 'assistant',
      content: '',
      createdAt: 1,
      processSteps: [
        {
          id: 'workflow:prepare_build_tasks',
          kind: 'workflow',
          status: 'running',
          title: '生成',
          detail: '',
          sequence: 1,
          dagGeneration: newer
        }
      ]
    },
    {
      id: 2,
      role: 'assistant',
      content: '',
      createdAt: 2,
      processSteps: [
        {
          id: 'workflow:prepare_build_tasks',
          kind: 'workflow',
          status: 'running',
          title: '生成',
          detail: '',
          sequence: 1,
          dagGeneration: older
        }
      ]
    }
  ] as AgentChatMessage[]
  assert.equal(latestDagGenerationSnapshot(messages)?.revision, 9)
})

test('完成事件携带旧 revision 时不覆盖实时步骤的新快照', () => {
  const current = snapshot({ revision: 6 }, [unit({ status: 'candidate_ready' })])
  const recovered = snapshot({ revision: 5 }, [unit({ status: 'validating' })])
  const steps = processStepsForDisplay(
    [
      {
        id: 'workflow:prepare_build_tasks',
        kind: 'workflow',
        status: 'completed',
        title: '已完成 构建任务 DAG 生成',
        detail: '',
        sequence: 1,
        nodeName: 'prepare_build_tasks',
        dagGeneration: current
      }
    ],
    {
      runId: 'run-revision',
      threadId: 'thread-revision',
      summary: { status: 'failed' },
      events: [
        {
          type: 'workflow.node.completed',
          nodeName: 'prepare_build_tasks',
          node: { label: '构建任务 DAG 生成' },
          status: 'completed',
          data: { detail: { dagGeneration: recovered } }
        }
      ]
    } as WorkflowRunPayload
  )

  assert.equal(steps?.[0]?.dagGeneration?.revision, 6)
  assert.equal(steps?.[0]?.dagGeneration?.units[0]?.status, 'candidate_ready')
})

test('待确认 DAG 由持久化 lifecycle 锁定且只匹配原 run 和 thread 的会话', () => {
  const execution = {
    scope: 'page',
    targetId: 'home',
    pageId: 'home',
    threadId: 'thread-dag',
    runId: 'run-dag',
    phase: 'prepare_build_tasks',
    status: 'awaiting_user',
    pendingInteraction: {
      id: 'interaction-dag',
      type: 'plan_adjustment',
      basedOnRevision: 8,
      payload: { mode: 'build_task_plan_confirmation' },
      artifactRefs: [],
      createdAt: '2026-09-03T00:00:00Z'
    },
    startedAt: '2026-09-03T00:00:00Z',
    updatedAt: '2026-09-03T00:00:00Z'
  } as const
  const lifecycle = {
    activeExecutions: { 'run-dag': execution }
  } as unknown as ApplicationLifecycle
  const workflow = {
    runId: 'run-dag',
    threadId: 'thread-dag',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: {
        mode: 'build_task_plan_confirmation',
        taskPlan: { reviewTasks: [] }
      }
    }
  } as unknown as WorkflowRunPayload

  assert.equal(pendingDagConfirmationExecution(lifecycle)?.runId, 'run-dag')
  assert.equal(
    pendingDagConfirmationWorkflow(
      [{ id: 1, role: 'assistant', content: '', createdAt: 1, workflow }],
      execution
    ),
    workflow
  )
  assert.equal(
    pendingDagConfirmationWorkflow(
      [
        {
          id: 2,
          role: 'assistant',
          content: '',
          createdAt: 2,
          workflow: { ...workflow, threadId: 'other-thread' }
        }
      ],
      execution
    ),
    undefined
  )
})

test('明确 none/idle 时不从旧聊天恢复 DAG 生成快照', () => {
  const historical = snapshot({ revision: 3 }, [
    unit({ status: 'generating', attemptInRound: 1, totalAttempts: 1 })
  ])
  const lifecycle = {
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
  const messages = [
    {
      id: 1,
      role: 'assistant',
      content: '',
      createdAt: 1,
      processSteps: [
        {
          id: 'workflow:prepare_build_tasks',
          kind: 'workflow',
          status: 'running',
          title: '生成',
          detail: '',
          sequence: 1,
          dagGeneration: historical
        }
      ]
    }
  ] as AgentChatMessage[]

  assert.equal(latestDagGenerationSnapshot(messages, lifecycle), undefined)
})

test('refresh Pending 使用 Backend 确认投影，stale chat message 不能覆盖', () => {
  const execution = {
    scope: 'page',
    targetId: 'orders',
    pageId: 'orders',
    threadId: 'thread-current',
    runId: 'workflow-current',
    phase: 'prepare_build_tasks',
    status: 'awaiting_user',
    pendingInteraction: {
      id: 'interaction-current',
      type: 'task_plan_confirmation',
      basedOnRevision: 9,
      payload: { mode: 'build_task_plan_confirmation' },
      artifactRefs: [],
      createdAt: '2026-09-08T00:00:00Z'
    },
    startedAt: '2026-09-08T00:00:00Z',
    updatedAt: '2026-09-08T00:00:00Z'
  } as const
  const lifecycle = {
    revision: 9,
    updatedAt: '2026-09-08T00:00:00Z',
    activeExecutions: { 'workflow-current': execution },
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-current',
        workflowRunId: 'workflow-current',
        ownerSessionId: 'session-current',
        draftDigest: 'd'.repeat(64),
        buildExecutionScope: { type: 'page', targetId: 'orders' },
        confirmation: {
          mode: 'build_task_plan_confirmation',
          status: 'requires_user_input',
          draftIdentity: {
            ownerSessionId: 'session-current',
            planningRunId: 'planning-current',
            draftDigest: 'd'.repeat(64)
          },
          taskPlan: {
            confirmationStatus: 'pending',
            reviewTasks: [{ id: 'current-task', title: '当前任务', description: '' }]
          }
        },
        message: '已从 PendingPlan 恢复待确认任务规划。'
      }
    }
  } as unknown as ApplicationLifecycle
  const staleWorkflow = {
    runId: 'workflow-current',
    threadId: 'thread-current',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: {
        mode: 'build_task_plan_confirmation',
        taskPlan: {
          confirmationStatus: 'pending',
          reviewTasks: [{ id: 'stale-task', title: '旧任务', description: '' }]
        }
      }
    }
  } as unknown as WorkflowRunPayload
  const messages = [
    { id: 1, role: 'assistant', content: '', createdAt: 1, workflow: staleWorkflow }
  ] as AgentChatMessage[]

  const restoredExecution = pendingDagConfirmationExecution(lifecycle)
  const restoredWorkflow = pendingDagConfirmationWorkflow(messages, restoredExecution, lifecycle)

  assert.equal(restoredExecution?.runId, 'workflow-current')
  assert.equal(pendingDagOwnerSessionId(lifecycle), 'session-current')
  assert.equal(
    restoredWorkflow?.summary.clarification?.taskPlan?.reviewTasks?.[0]?.id,
    'current-task'
  )
})

test('Planning refresh 只接受当前 PendingPlan 或明确的 none/idle 投影', () => {
  const legacyStates = [
    { source: 'active_planning_run', status: 'planning' },
    { source: 'active_planning_run', status: 'planning_run_interrupted' },
    { source: 'confirmed_plan', status: 'confirmed' },
    { source: 'abandoned', status: 'abandoned' }
  ]

  for (const planningRefresh of legacyStates) {
    const lifecycle = {
      extensions: { planningRefresh: { schemaVersion: 'planning-refresh.v1', ...planningRefresh } }
    } as unknown as ApplicationLifecycle
    assert.equal(planningRefreshState(lifecycle), undefined)
  }

  const currentLifecycle = {
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
  assert.equal(planningRefreshState(currentLifecycle)?.source, 'none')
})

test('ConfirmedPlan 会压制同 PlanningRun 的 stale historical snapshot', () => {
  const historical = snapshot({ planningRunId: 'planning-promoted', revision: 7 })
  const lifecycle = {
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
  const messages = [
    {
      id: 1,
      role: 'assistant',
      content: '',
      createdAt: 1,
      processSteps: [
        {
          id: 'workflow:prepare_build_tasks',
          kind: 'workflow',
          status: 'running',
          title: '生成',
          detail: '',
          sequence: 1,
          dagGeneration: historical
        }
      ]
    }
  ] as AgentChatMessage[]

  assert.equal(latestDagGenerationSnapshot(messages, lifecycle), undefined)
  assert.equal(pendingDagConfirmationExecution(lifecycle), undefined)
})

test('工作区没有 Pending 时不恢复任何历史 DAG 阶段产物', () => {
  const historical = snapshot({ planningRunId: 'planning-history', revision: 4 })
  const lifecycle = {
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有可恢复的 Planning 或 Confirmation 状态。'
      }
    }
  } as unknown as ApplicationLifecycle
  const messages = [
    {
      id: 1,
      role: 'assistant',
      content: '',
      createdAt: 1,
      processSteps: [
        {
          id: 'historical-planning-progress',
          kind: 'workflow',
          status: 'completed',
          title: '旧 DAG',
          detail: '',
          sequence: 1,
          dagGeneration: historical
        }
      ]
    }
  ] as AgentChatMessage[]

  assert.equal(latestDagGenerationSnapshot(messages, lifecycle), undefined)
  assert.equal(pendingDagOwnerSessionId(lifecycle), undefined)
})

test('Regenerate 的 none/idle 窗口不展示 DAG 生成快照', () => {
  const previousSnapshot = snapshot({ planningRunId: 'planning-previous', revision: 9 })
  const currentSnapshot = snapshot({ planningRunId: 'planning-regenerated', revision: 1 })
  const currentWorkflow = {
    runId: 'workflow-regenerated',
    threadId: 'thread-regenerated',
    events: [],
    summary: { status: 'running', phase: 'prepare_build_tasks' }
  } as unknown as WorkflowRunPayload
  const currentExecution = {
    ...pendingDagExecution(),
    runId: currentWorkflow.runId,
    threadId: currentWorkflow.threadId,
    status: 'running',
    pendingInteraction: undefined
  } as WorkbenchExecution
  const lifecycle = {
    ...lifecycleWithPlanningRefresh(15, {
      schemaVersion: 'planning-refresh.v1',
      source: 'none',
      status: 'idle',
      message: 'Pending A 已消费，正在生成新的 DAG。'
    }),
    activeExecutions: { [currentExecution.runId]: currentExecution }
  } as unknown as ApplicationLifecycle
  const previousMessage = {
    id: 1,
    role: 'assistant',
    content: '',
    createdAt: 1,
    workflow: {
      runId: 'workflow-previous',
      threadId: 'thread-previous',
      events: [],
      summary: { status: 'requires_user_input', phase: 'prepare_build_tasks' }
    } as unknown as WorkflowRunPayload,
    processSteps: [
      {
        id: 'workflow:prepare_build_tasks',
        kind: 'workflow',
        status: 'running',
        title: '旧 DAG',
        detail: '',
        sequence: 1,
        dagGeneration: previousSnapshot
      }
    ]
  } as AgentChatMessage

  assert.equal(latestDagGenerationSnapshot([previousMessage], lifecycle), undefined)
  assert.equal(pendingDagConfirmationExecution(lifecycle), undefined)

  const currentMessage = {
    ...previousMessage,
    id: 2,
    createdAt: 2,
    workflow: currentWorkflow,
    processSteps: [
      {
        ...previousMessage.processSteps![0],
        id: 'workflow:prepare_build_tasks:regenerated',
        title: '新 DAG',
        sequence: 2,
        dagGeneration: currentSnapshot
      }
    ]
  } as AgentChatMessage
  assert.equal(latestDagGenerationSnapshot([previousMessage, currentMessage], lifecycle), undefined)
})

test('Abandon 请求复用 Backend DraftIdentity 且不发送 Workflow cancel', () => {
  const workflow = {
    runId: 'workflow-current',
    threadId: 'thread-current',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: {
        mode: 'build_task_plan_confirmation',
        draftIdentity: {
          planningRunId: 'planning-current',
          draftDigest: 'a'.repeat(64)
        }
      }
    }
  } as unknown as WorkflowRunPayload
  const identity = currentDagConfirmationDraftIdentity(workflow)
  const forwarded = buildWorkflowForwardedProps({
    editorMode: 'frontend',
    sessionId: 'session-current',
    planControlAction: 'abandon',
    planControlRunId: workflow.runId,
    planningRunId: identity?.planningRunId,
    draftDigest: identity?.draftDigest
  })

  assert.deepEqual(identity, {
    planningRunId: 'planning-current',
    draftDigest: 'a'.repeat(64)
  })
  assert.equal(forwarded.planControlAction, 'abandon')
  assert.equal(forwarded.sessionId, 'session-current')
  assert.equal(forwarded.planControlRunId, 'workflow-current')
  assert.equal(forwarded.planningRunId, 'planning-current')
  assert.equal(forwarded.draftDigest, 'a'.repeat(64))
  assert.equal('cancelRunId' in forwarded, false)
})

test('Confirm 动作绑定 Backend DraftIdentity 供 Graph 精确确认', () => {
  const workflow = {
    runId: 'workflow-confirm',
    threadId: 'thread-confirm',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: {
        mode: 'build_task_plan_confirmation',
        draftIdentity: {
          planningRunId: 'planning-confirm',
          draftDigest: 'd'.repeat(64)
        }
      }
    }
  } as unknown as WorkflowRunPayload
  const bound = bindDagConfirmationDraftIdentity(workflow, {
    mode: 'build_task_plan_confirmation',
    action: 'confirm'
  })

  assert.deepEqual(bound, {
    mode: 'build_task_plan_confirmation',
    action: 'confirm',
    planningRunId: 'planning-confirm',
    draftDigest: 'd'.repeat(64)
  })
})

test('Regenerate 动作绑定旧 Pending 身份并通过 Graph 协议提交', () => {
  const workflow = {
    runId: 'workflow-regenerate',
    threadId: 'thread-regenerate',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: {
        mode: 'build_task_plan_confirmation',
        draftIdentity: {
          planningRunId: 'planning-old',
          draftDigest: 'e'.repeat(64)
        }
      }
    }
  } as unknown as WorkflowRunPayload

  assert.deepEqual(
    bindDagConfirmationDraftIdentity(workflow, {
      mode: 'build_task_plan_confirmation',
      action: 'regenerate'
    }),
    {
      mode: 'build_task_plan_confirmation',
      action: 'regenerate',
      planningRunId: 'planning-old',
      draftDigest: 'e'.repeat(64)
    }
  )
})

test('Confirm/Abandon/Regenerate 动作缺少服务端 DraftIdentity 时 fail closed', () => {
  const workflow = {
    runId: 'workflow-confirm',
    threadId: 'thread-confirm',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: { mode: 'build_task_plan_confirmation' }
    }
  } as unknown as WorkflowRunPayload
  const actions = [
    { mode: 'build_task_plan_confirmation', action: 'confirm' },
    { mode: 'build_task_plan_confirmation', action: 'abandon' },
    { mode: 'build_task_plan_confirmation', action: 'regenerate' }
  ] as const

  for (const action of actions) {
    assert.equal(bindDagConfirmationDraftIdentity(workflow, action), undefined)
  }
})

test('DraftIdentity 不完整时 Planning result 动作同样 fail closed', () => {
  const workflow = {
    runId: 'workflow-incomplete',
    threadId: 'thread-incomplete',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: {
        mode: 'build_task_plan_confirmation',
        draftIdentity: { planningRunId: 'planning-incomplete', draftDigest: 'not-a-digest' }
      }
    }
  } as unknown as WorkflowRunPayload
  const action = {
    mode: 'build_task_plan_confirmation',
    action: 'confirm'
  } as const

  assert.equal(currentDagConfirmationDraftIdentity(workflow), undefined)
  assert.equal(bindDagConfirmationDraftIdentity(workflow, action), undefined)
})

test('Pending Ready 才提供 Abandon，GENERATING lifecycle 没有结果级控制入口', () => {
  const pendingLifecycle = {
    activeExecutions: {},
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-pending',
        workflowRunId: 'workflow-pending',
        ownerSessionId: 'session-pending',
        draftDigest: 'c'.repeat(64),
        confirmation: {
          mode: 'build_task_plan_confirmation',
          actionValues: ['confirm', 'abandon', 'regenerate'],
          draftIdentity: {
            ownerSessionId: 'session-pending',
            planningRunId: 'planning-pending',
            draftDigest: 'c'.repeat(64)
          },
          taskPlan: { confirmationStatus: 'pending', reviewTasks: [] }
        },
        message: '待确认。'
      }
    }
  } as unknown as ApplicationLifecycle
  const generatingLifecycle = {
    activeExecutions: {},
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle

  const pendingExecution = pendingDagConfirmationExecution(pendingLifecycle, 'thread-pending')
  const pendingWorkflow = pendingDagConfirmationWorkflow([], pendingExecution, pendingLifecycle)
  assert.deepEqual(pendingWorkflow?.summary.clarification?.actionValues, [
    'confirm',
    'abandon',
    'regenerate'
  ])
  assert.equal(pendingDagOwnerSessionId(pendingLifecycle), 'session-pending')
  assert.equal(pendingDagConfirmationExecution(generatingLifecycle), undefined)
})

test('PendingPlan recovery 缺少 threadId 仍按 owner、WorkflowRunId 和 DraftIdentity 激活确认卡', () => {
  const planningRefresh = {
    schemaVersion: 'planning-refresh.v1',
    source: 'pending_plan',
    status: 'awaiting_confirmation',
    planningRunId: 'planning-recovered',
    workflowRunId: 'workflow-recovered',
    ownerSessionId: 'session-owner',
    draftDigest: 'a'.repeat(64),
    buildExecutionScope: { type: 'page', targetId: 'orders' },
    confirmation: {
      mode: 'build_task_plan_confirmation',
      status: 'requires_user_input',
      draftIdentity: {
        ownerSessionId: 'session-owner',
        planningRunId: 'planning-recovered',
        draftDigest: 'a'.repeat(64)
      },
      taskPlan: { confirmationStatus: 'pending', reviewTasks: [] }
    },
    message: '已从 PendingPlan 恢复待确认任务规划。'
  }
  const lifecycle = {
    application: { id: 'app-recovered' },
    revision: 12,
    updatedAt: '2026-09-11T00:00:00Z',
    activeExecutions: {},
    extensions: { planningRefresh }
  } as unknown as ApplicationLifecycle

  // Backend 不返回 threadId；只使用 owner session 已有的真实 thread 恢复 renderer execution。
  assert.equal(pendingDagConfirmationExecution(lifecycle), undefined)
  const recoveredExecution = pendingDagConfirmationExecution(lifecycle, 'thread-owner')
  const recoveredWorkflow = pendingDagConfirmationWorkflow([], recoveredExecution, lifecycle)
  assert.equal(recoveredExecution?.threadId, 'thread-owner')
  assert.equal(recoveredWorkflow?.runId, 'workflow-recovered')
  assert.equal(workflowInteractionAvailability(recoveredWorkflow!, lifecycle), 'active')

  // 首次确认失败后来源 Run 已被接管；同一草稿的再次确认必须绑定当前 execution。
  const currentExecution = {
    ...recoveredExecution!,
    runId: 'workflow-confirm-current',
    pendingInteraction: {
      ...recoveredExecution!.pendingInteraction!,
      payload: planningRefresh.confirmation
    }
  }
  const handedOffLifecycle = {
    ...lifecycle,
    activeExecutions: { [currentExecution.runId]: currentExecution }
  } as ApplicationLifecycle
  const boundExecution = pendingDagConfirmationExecution(handedOffLifecycle, 'thread-owner')
  const boundWorkflow = pendingDagConfirmationWorkflow([], boundExecution, handedOffLifecycle)
  assert.equal(boundWorkflow?.runId, 'workflow-confirm-current')
  assert.deepEqual(boundWorkflow?.summary.clarification?.draftIdentity, planningRefresh.confirmation.draftIdentity)
  assert.equal(workflowInteractionAvailability(boundWorkflow!, handedOffLifecycle), 'active')
  assert.equal(workflowInteractionAvailability(recoveredWorkflow!, handedOffLifecycle), 'stale')
  // 同一草稿的本次拒绝反馈不能被无错误的 Refresh 重建卡覆盖；其他 Run/草稿不得串入。
  const rejectedWorkflow = {
    ...boundWorkflow!,
    summary: {
      ...boundWorkflow!.summary,
      clarification: {
        ...boundWorkflow!.summary.clarification!,
        errors: ['Pending DAG 缺少正式基线中的 retained Task。']
      }
    }
  }
  const rejectedMessage = {
    id: 99, role: 'assistant' as const, content: '', createdAt: 99, workflow: rejectedWorkflow
  }
  const rejectedProjection = pendingDagConfirmationWorkflow(
    [rejectedMessage], boundExecution, handedOffLifecycle
  )
  assert.deepEqual(rejectedProjection?.summary.clarification?.errors, rejectedWorkflow.summary.clarification.errors)
  assert.deepEqual(rejectedProjection?.summary.clarification?.taskPlan, planningRefresh.confirmation.taskPlan)
  const rejectedExecution = {
    ...boundExecution!,
    pendingInteraction: {
      ...boundExecution!.pendingInteraction!,
      payload: rejectedWorkflow.summary.clarification
    }
  }
  assert.deepEqual(pendingDagConfirmationWorkflow(
    [], rejectedExecution, handedOffLifecycle
  )?.summary.clarification?.errors, rejectedWorkflow.summary.clarification.errors)
  assert.deepEqual(pendingDagConfirmationWorkflow(
    [{ ...rejectedMessage, workflow: boundWorkflow! }], rejectedExecution, handedOffLifecycle
  )?.summary.clarification?.errors, rejectedWorkflow.summary.clarification.errors)
  for (const workflow of [
    { ...rejectedWorkflow, runId: 'old-run' },
    { ...rejectedWorkflow, threadId: 'other-thread' },
    {
      ...rejectedWorkflow,
      summary: {
        ...rejectedWorkflow.summary,
        clarification: {
          ...rejectedWorkflow.summary.clarification,
          draftIdentity: { ...planningRefresh.confirmation.draftIdentity, draftDigest: 'b'.repeat(64) }
        }
      }
    }
  ]) {
    assert.equal(pendingDagConfirmationWorkflow(
      [{ ...rejectedMessage, workflow }], boundExecution, handedOffLifecycle
    )?.summary.clarification?.errors, undefined)
  }
  const submittedLifecycle = {
    ...handedOffLifecycle,
    activeExecutions: {
      [currentExecution.runId]: {
        ...currentExecution,
        pendingInteraction: { ...currentExecution.pendingInteraction, submittedAt: '2026-10-19T00:00:00Z' }
      }
    }
  } as ApplicationLifecycle
  assert.equal(workflowInteractionAvailability(boundWorkflow!, submittedLifecycle), 'stale')

  const clarification = recoveredWorkflow!.summary.clarification!
  const ownerMismatchWorkflow = {
    ...recoveredWorkflow,
    summary: {
      ...recoveredWorkflow!.summary,
      clarification: {
        ...clarification,
        draftIdentity: { ...clarification.draftIdentity, ownerSessionId: 'session-other' }
      }
    }
  } as unknown as WorkflowRunPayload
  assert.equal(workflowInteractionAvailability(ownerMismatchWorkflow, lifecycle), 'stale')

  const draftMismatchWorkflow = {
    ...recoveredWorkflow,
    summary: {
      ...recoveredWorkflow!.summary,
      clarification: {
        ...clarification,
        draftIdentity: { ...clarification.draftIdentity, draftDigest: 'b'.repeat(64) }
      }
    }
  } as unknown as WorkflowRunPayload
  assert.equal(workflowInteractionAvailability(draftMismatchWorkflow, lifecycle), 'stale')

  assert.equal(
    workflowInteractionAvailability(
      { ...recoveredWorkflow, runId: 'workflow-other' } as WorkflowRunPayload,
      lifecycle
    ),
    'stale'
  )
})

test('没有 planning refresh 时，当前 awaiting_user DAG execution 仍可展示', () => {
  const execution = pendingDagExecution()
  const lifecycle = {
    application: { id: 'app-dag-transition', name: 'App' },
    updatedAt: '2026-09-10T00:00:01Z',
    revision: 7,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: { [execution.runId]: execution },
    extensions: {}
  } as unknown as ApplicationLifecycle

  assert.equal(pendingDagConfirmationExecution(lifecycle)?.runId, execution.runId)
})

test('实时 lifecycle 缺少 refresh 时按最新 revision 选择 DAG 确认，旧 Pending 不抢会话锁', () => {
  const current = pendingDagExecution()
  const stale = {
    ...current,
    runId: 'workflow-stale-pending',
    threadId: 'thread-stale-pending',
    updatedAt: '2026-09-09T23:59:59Z',
    pendingInteraction: {
      ...current.pendingInteraction!,
      id: 'interaction-stale-pending',
      basedOnRevision: 32,
      payload: {
        mode: 'build_task_plan_confirmation'
      }
    }
  }
  const lifecycle = {
    application: { id: 'app-dag-transition', name: 'App' },
    updatedAt: '2026-09-10T00:00:02Z',
    revision: 81,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: {
      [stale.runId]: stale,
      [current.runId]: {
        ...current,
        updatedAt: '2026-09-10T00:00:01Z',
        pendingInteraction: {
          ...current.pendingInteraction!,
          basedOnRevision: 81
        }
      }
    },
    extensions: {}
  } as unknown as ApplicationLifecycle

  assert.equal(pendingDagConfirmationExecution(lifecycle)?.runId, current.runId)
  assert.equal(pendingDagOwnerSessionId(lifecycle), 'session-dag-transition')
})

test('DAG 确认卡后出现新消息仍按 DraftIdentity 与 lifecycle 保持可提交', () => {
  const execution = pendingDagExecution()
  const lifecycle = {
    application: { id: 'app-dag-transition', name: 'App' },
    updatedAt: '2026-09-10T00:00:01Z',
    revision: 7,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: { [execution.runId]: execution },
    extensions: {}
  } as unknown as ApplicationLifecycle
  const workflow = dagConfirmationWorkflow(lifecycle)

  // Workflow 与 application lifecycle 的 interaction id/revision 故意不同，业务身份仍一致。
  assert.equal(workflowInteractionAvailability(workflow, lifecycle), 'active')
  assert.equal(workflowMessageInteractionAvailability(workflow, lifecycle, true, false), 'active')
})

test('同 run/thread 的旧 DAG 卡不能越过工作区唯一 Pending 的 DraftIdentity', () => {
  const execution = pendingDagExecution()
  const regeneratedDigest = '9'.repeat(64)
  const lifecycle = {
    application: { id: 'app-dag-transition', name: 'App' },
    updatedAt: '2026-09-10T00:00:02Z',
    revision: 8,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    // 模拟同一 run/thread 的旧 execution 晚到；真正的 Pending 已由 refresh 给出新身份。
    activeExecutions: { [execution.runId]: execution },
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-regenerated',
        workflowRunId: execution.runId,
        ownerSessionId: 'session-dag-transition',
        draftDigest: regeneratedDigest,
        confirmation: {
          mode: 'build_task_plan_confirmation',
          draftIdentity: {
            ownerSessionId: 'session-dag-transition',
            planningRunId: 'planning-regenerated',
            draftDigest: regeneratedDigest
          },
          taskPlan: { confirmationStatus: 'pending', reviewTasks: [] }
        },
        message: '已恢复重新生成后的唯一 Pending。'
      }
    }
  } as unknown as ApplicationLifecycle
  const oldWorkflow = dagConfirmationWorkflow(lifecycle)
  const recoveredExecution = pendingDagConfirmationExecution(lifecycle)

  assert.equal(
    recoveredExecution?.pendingInteraction?.payload?.draftIdentity?.planningRunId,
    'planning-regenerated'
  )
  assert.equal(workflowInteractionAvailability(oldWorkflow, lifecycle), 'stale')
})

test('低 revision Pending refresh 只有在当前 execution 身份匹配时才合并', () => {
  const execution = pendingDagExecution()
  const current = {
    application: { id: 'app-dag-transition', name: 'App' },
    updatedAt: '2026-09-10T00:00:01Z',
    revision: 7,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: { [execution.runId]: execution },
    extensions: {}
  } as unknown as ApplicationLifecycle
  const lowerRevisionPendingRefresh = {
    ...current,
    revision: 6,
    activeExecutions: {},
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-dag-transition',
        workflowRunId: 'workflow-dag-transition',
        draftDigest: DAG_DRAFT_DIGEST,
        message: '磁盘 Pending 校准。'
      }
    }
  } as unknown as ApplicationLifecycle
  const lowerRevisionWrongPendingRefresh = {
    ...lowerRevisionPendingRefresh,
    extensions: {
      planningRefresh: {
        ...lowerRevisionPendingRefresh.extensions.planningRefresh,
        planningRunId: 'planning-stale',
        draftDigest: '8'.repeat(64)
      }
    }
  } as unknown as ApplicationLifecycle
  const lowerRevisionMissingIdentityRefresh = {
    ...lowerRevisionPendingRefresh,
    extensions: {
      planningRefresh: {
        ...lowerRevisionPendingRefresh.extensions.planningRefresh,
        draftDigest: undefined
      }
    }
  } as unknown as ApplicationLifecycle

  const withIndependentRefresh = latestApplicationLifecycle(current, lowerRevisionPendingRefresh)
  assert.equal(withIndependentRefresh.revision, 7)
  assert.equal(withIndependentRefresh.activeExecutions[execution.runId], execution)
  assert.equal(withIndependentRefresh.extensions.planningRefresh?.status, 'awaiting_confirmation')

  const withoutWrongRefresh = latestApplicationLifecycle(current, lowerRevisionWrongPendingRefresh)
  assert.equal(withoutWrongRefresh.extensions.planningRefresh, undefined)

  const withoutMissingIdentityRefresh = latestApplicationLifecycle(
    current,
    lowerRevisionMissingIdentityRefresh
  )
  assert.equal(withoutMissingIdentityRefresh.extensions.planningRefresh, undefined)
})

/** 构造只携带 planningRefresh 投影的最小 lifecycle 帧。 */
function lifecycleWithPlanningRefresh(
  revision: number,
  planningRefresh?: Record<string, unknown>
): ApplicationLifecycle {
  return {
    application: { id: 'app-planning-refresh' },
    updatedAt: `2026-09-10T00:00:${String(revision).padStart(2, '0')}Z`,
    revision,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: {},
    extensions: planningRefresh ? { planningRefresh } : {}
  } as unknown as ApplicationLifecycle
}

/** 构造 generation-complete 或普通 confirmation 的最小 Workflow 快照。 */
function workflowWithClarificationMode(mode: string, suffix: string): WorkflowRunPayload {
  return {
    runId: `workflow-${suffix}`,
    threadId: `thread-${suffix}`,
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: { mode }
    }
  } as unknown as WorkflowRunPayload
}

test('首次 DAG generation-complete 触发 lifecycle refresh 并取得 pending projection', async () => {
  const finalWorkflow = workflowWithClarificationMode(
    'build_task_plan_confirmation',
    'generation-a'
  )
  const pendingLifecycle = lifecycleWithPlanningRefresh(21, {
    schemaVersion: 'planning-refresh.v1',
    source: 'pending_plan',
    status: 'awaiting_confirmation',
    planningRunId: 'planning-a',
    workflowRunId: finalWorkflow.runId,
    ownerSessionId: 'session-a',
    message: '已读取当前 PendingPlan。'
  })
  let refreshCount = 0
  let refreshedLifecycle: ApplicationLifecycle | undefined
  const refreshed = await maybeRefreshPendingPlanLifecycleAfterGeneration(
    finalWorkflow,
    { stopped: false },
    async () => {
      refreshCount += 1
      refreshedLifecycle = pendingLifecycle
    }
  )

  assert.equal(refreshed, true)
  assert.equal(refreshCount, 1)
  assert.equal(refreshedLifecycle?.extensions.planningRefresh?.source, 'pending_plan')
  assert.equal(refreshedLifecycle?.extensions.planningRefresh?.status, 'awaiting_confirmation')
})

test('Abandon 后再次手动生成仍刷新，Confirm/Abandon/Regenerate 不重复走 generation refresh', async () => {
  const refreshes: string[] = []
  // 用两次独立的普通 generation 模拟 Abandon 后再次手动生成。
  const generate = (suffix: string): Promise<boolean> =>
    maybeRefreshPendingPlanLifecycleAfterGeneration(
      workflowWithClarificationMode('build_task_plan_confirmation', suffix),
      { stopped: false },
      async () => {
        refreshes.push(suffix)
      }
    )

  assert.equal(await generate('generation-a'), true)
  assert.equal(
    await maybeRefreshPendingPlanLifecycleAfterGeneration(
      workflowWithClarificationMode('build_task_plan_confirmation', 'abandon-a'),
      { stopped: false, planControlAction: 'abandon' },
      async () => {
        refreshes.push('abandon-a')
      }
    ),
    false
  )
  assert.equal(await generate('generation-b'), true)

  for (const action of ['confirm', 'regenerate'] as const) {
    assert.equal(
      await maybeRefreshPendingPlanLifecycleAfterGeneration(
        workflowWithClarificationMode('build_task_plan_confirmation', action),
        {
          stopped: false,
          clarificationAnswers: {
            build_task_plan_confirmation: {
              mode: 'build_task_plan_confirmation',
              action
            }
          }
        },
        async () => {
          refreshes.push(action)
        }
      ),
      false
    )
  }

  assert.deepEqual(refreshes, ['generation-a', 'generation-b'])
})

test('普通非 DAG confirmation 不触发 generation-complete lifecycle refresh', async () => {
  let refreshCount = 0
  const refreshed = await maybeRefreshPendingPlanLifecycleAfterGeneration(
    workflowWithClarificationMode('test_phase_confirmation', 'ordinary-confirmation'),
    { stopped: false },
    async () => {
      refreshCount += 1
    }
  )

  assert.equal(refreshed, false)
  assert.equal(refreshCount, 0)
})

test('higher revision lifecycle 缺少 planningRefresh 时保留 none/idle projection', () => {
  const current = lifecycleWithPlanningRefresh(7, {
    schemaVersion: 'planning-refresh.v1',
    source: 'none',
    status: 'idle',
    message: '当前没有 PendingPlan。'
  })
  const incoming = lifecycleWithPlanningRefresh(8)

  const merged = latestApplicationLifecycle(current, incoming)

  assert.equal(merged.revision, 8)
  assert.equal(merged.extensions.planningRefresh?.source, 'none')
  assert.equal(merged.extensions.planningRefresh?.status, 'idle')
})

test('higher revision lifecycle 缺少 planningRefresh 时保留 pending projection', () => {
  const current = lifecycleWithPlanningRefresh(7, {
    schemaVersion: 'planning-refresh.v1',
    source: 'pending_plan',
    status: 'awaiting_confirmation',
    planningRunId: 'planning-current',
    workflowRunId: 'workflow-current',
    ownerSessionId: 'session-current',
    buildExecutionScope: { type: 'application', targetId: 'application' },
    message: '已恢复 PendingPlan。'
  })
  const incoming = lifecycleWithPlanningRefresh(8)

  const merged = latestApplicationLifecycle(current, incoming)

  assert.equal(merged.revision, 8)
  assert.equal(merged.extensions.planningRefresh?.source, 'pending_plan')
  assert.equal(merged.extensions.planningRefresh?.status, 'awaiting_confirmation')
  assert.equal(merged.extensions.planningRefresh?.ownerSessionId, 'session-current')
})

test('higher revision lifecycle 明确返回 none/idle 时替换 pending projection', () => {
  const current = lifecycleWithPlanningRefresh(7, {
    schemaVersion: 'planning-refresh.v1',
    source: 'pending_plan',
    status: 'awaiting_confirmation',
    planningRunId: 'planning-current',
    workflowRunId: 'workflow-current',
    ownerSessionId: 'session-current',
    message: '已恢复 PendingPlan。'
  })
  const incoming = lifecycleWithPlanningRefresh(8, {
    schemaVersion: 'planning-refresh.v1',
    source: 'none',
    status: 'idle',
    message: '当前没有 PendingPlan。'
  })

  const merged = latestApplicationLifecycle(current, incoming)

  assert.equal(merged.extensions.planningRefresh?.source, 'none')
  assert.equal(merged.extensions.planningRefresh?.status, 'idle')
})

test('higher revision lifecycle 明确返回 pending_plan 时替换 none/idle projection', () => {
  const current = lifecycleWithPlanningRefresh(7, {
    schemaVersion: 'planning-refresh.v1',
    source: 'none',
    status: 'idle',
    message: '当前没有 PendingPlan。'
  })
  const incoming = lifecycleWithPlanningRefresh(8, {
    schemaVersion: 'planning-refresh.v1',
    source: 'pending_plan',
    status: 'awaiting_confirmation',
    planningRunId: 'planning-new',
    workflowRunId: 'workflow-new',
    ownerSessionId: 'session-new',
    message: '已恢复 PendingPlan。'
  })

  const merged = latestApplicationLifecycle(current, incoming)

  assert.equal(merged.extensions.planningRefresh?.source, 'pending_plan')
  assert.equal(merged.extensions.planningRefresh?.status, 'awaiting_confirmation')
  assert.equal(merged.extensions.planningRefresh?.ownerSessionId, 'session-new')
})

test('authoritative Abandon 在 reload、stale snapshot 与 late progress 后都不复活 Pending', () => {
  const abandonedLifecycle = {
    revision: 11,
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
  const lateSnapshot = snapshot({
    planningRunId: 'planning-abandoned',
    revision: 999,
    status: 'active',
    phase: 'generating_units'
  })
  const staleWorkflow = {
    runId: 'workflow-abandoned',
    threadId: 'thread-abandoned',
    events: [],
    summary: {
      status: 'requires_user_input',
      clarification: {
        mode: 'build_task_plan_confirmation',
        taskPlan: { confirmationStatus: 'pending', reviewTasks: [] }
      }
    }
  } as unknown as WorkflowRunPayload
  const messages = [
    {
      id: 1,
      role: 'assistant',
      content: '',
      createdAt: 1,
      workflow: staleWorkflow,
      processSteps: [
        {
          id: 'late-planning-progress',
          kind: 'workflow',
          status: 'running',
          title: '旧进度',
          detail: '',
          sequence: 99,
          dagGeneration: lateSnapshot
        }
      ]
    }
  ] as AgentChatMessage[]

  assert.equal(pendingDagConfirmationExecution(abandonedLifecycle), undefined)
  assert.equal(latestDagGenerationSnapshot(messages, abandonedLifecycle), undefined)
  assert.equal(latestDagGenerationSnapshot([...messages], abandonedLifecycle), undefined)
})

test('authoritative 终态会否决晚到的旧 DAG awaiting execution 与确认卡', () => {
  const execution = pendingDagExecution()
  const lifecycle = {
    application: { id: 'app-dag-transition', name: 'App' },
    updatedAt: '2026-09-10T00:00:02Z',
    revision: 8,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: { [execution.runId]: execution },
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
  const workflow = dagConfirmationWorkflow(lifecycle)

  assert.equal(pendingDagConfirmationExecution(lifecycle), undefined)
  assert.equal(workflowInteractionAvailability(workflow, lifecycle), 'stale')
  assert.equal(workflowMessageInteractionAvailability(workflow, lifecycle, false, false), 'stale')
})

test('终态 none/idle lifecycle revision 拒绝更晚到达的旧 Pending lifecycle event', () => {
  const terminal = {
    application: { id: 'app-1' },
    revision: 12,
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle
  const stalePending = {
    application: { id: 'app-1' },
    revision: 11,
    extensions: {
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-abandoned',
        message: '旧 Pending。'
      }
    }
  } as unknown as ApplicationLifecycle

  assert.equal(latestApplicationLifecycle(terminal, stalePending), terminal)
})

test('same revision 重连校准可刷新 planningRefresh，但不能覆盖持久化 lifecycle 字段', () => {
  const current = {
    application: { id: 'app-1', name: 'App' },
    updatedAt: '2026-09-08T00:00:00Z',
    revision: 12,
    initialization: { stage: 'ready_for_workbench', status: 'completed' },
    activeExecutions: {},
    extensions: {
      sentinel: 'persisted',
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'pending_plan',
        status: 'awaiting_confirmation',
        planningRunId: 'planning-current',
        workflowRunId: 'workflow-current',
        ownerSessionId: 'session-current',
        message: '待确认。'
      }
    }
  } as unknown as ApplicationLifecycle
  const recalibrated = {
    ...current,
    extensions: {
      sentinel: 'persisted',
      planningRefresh: {
        schemaVersion: 'planning-refresh.v1',
        source: 'none',
        status: 'idle',
        message: '当前没有 PendingPlan。'
      }
    }
  } as unknown as ApplicationLifecycle

  const merged = latestApplicationLifecycle(current, recalibrated)
  assert.equal(merged.revision, 12)
  assert.equal(merged.extensions.sentinel, 'persisted')
  assert.equal(merged.extensions.planningRefresh?.status, 'idle')

  const sameRevisionWithoutRefresh = {
    ...recalibrated,
    extensions: { sentinel: 'persisted' }
  } as unknown as ApplicationLifecycle
  assert.equal(
    latestApplicationLifecycle(merged, sameRevisionWithoutRefresh).extensions.planningRefresh
      ?.status,
    'idle'
  )
})

test('DAG Planning generation 只锁 prepare_build_tasks 的其它会话', () => {
  const sessions = ownershipSessions()
  const ownerStates = [
    { status: 'running', phase: 'prepare_build_tasks' },
    { status: 'stopping', phase: 'prepare_build_tasks' }
  ] as const
  for (const { status, phase } of ownerStates) {
    const execution = ownershipExecution({
      status,
      phase
    })
    const ownership = resolveApplicationMutationOwnership(ownershipLifecycle([execution]), sessions)

    assert.equal(ownership.state, 'owned')
    assert.equal(
      applicationMutationReadonlyForSession(ownership, {
        sessionId: 'session-a',
        threadId: 'thread-a'
      }),
      false
    )
    assert.equal(
      applicationMutationReadonlyForSession(ownership, {
        sessionId: 'session-b',
        threadId: 'thread-b'
      }),
      true
    )
  }
})

test('API Design、Unit Test、Review、Acceptance 和普通 Build 不形成 DAG lock', () => {
  const sessions = ownershipSessions()
  const nonDagStates = [
    { status: 'awaiting_user', phase: 'api_design_readiness_gate' },
    { status: 'running', phase: 'unit_test' },
    { status: 'awaiting_user', phase: 'unit_test' },
    { status: 'awaiting_user', phase: 'prepare_build_tasks' },
    { status: 'awaiting_user', phase: 'review_phase_confirmation' },
    { status: 'awaiting_user', phase: 'acceptance_phase_confirmation' },
    { status: 'running', phase: 'build' },
    { status: 'running', phase: 'inspect_workspace' }
  ] as const
  for (const { status, phase } of nonDagStates) {
    const ownership = resolveApplicationMutationOwnership(
      ownershipLifecycle([
        ownershipExecution({
          status,
          phase,
          pendingInteraction:
            status === 'awaiting_user'
              ? {
                  id: `interaction-${phase}`,
                  type: 'unit_test_confirmation',
                  basedOnRevision: 1,
                  payload: { mode: phase },
                  artifactRefs: [],
                  createdAt: '2026-09-14T00:00:00Z'
                }
              : undefined
        })
      ]),
      sessions
    )

    assert.equal(ownership.state, 'free', phase)
    assert.equal(
      applicationMutationReadonlyForSession(ownership, {
        sessionId: 'session-b',
        threadId: 'thread-b'
      }),
      false,
      phase
    )
  }
})

test('Regenerate 在旧 Pending 已消费且新 Pending 未生成时仍保持 DAG owner', () => {
  const sessions = ownershipSessions()
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([], {
      schemaVersion: 'planning-refresh.v1',
      source: 'none',
      status: 'idle',
      message: '旧 Pending 已消费，正在生成新 Pending。'
    }),
    sessions,
    [
      localDagExecution(
        'starting',
        'session-a',
        'thread-a',
        'prepare_build_tasks',
        'workflow-thread-a'
      )
    ],
    { applicationId: 'app-owner', workspaceRoot: '/workspace/app' }
  )

  assert.equal(ownership.state, 'owned')
  assert.equal(ownership.owner?.sessionId, 'session-a')
  assert.equal(ownership.owner?.threadId, 'workflow-thread-a')
  assert.equal(ownership.actionablePending, false)
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-a',
      threadId: 'thread-a'
    }),
    false
  )
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-b',
      threadId: 'thread-b'
    }),
    true
  )
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-b',
      threadId: 'workflow-thread-persisted-owner'
    }),
    true,
    '持久化 ownerSessionId 存在时，不能用 execution thread 放宽其它会话权限'
  )
})

test('可见会话 thread 与 Workflow execution thread 分离时仍归并为同一个 DAG owner', () => {
  const executionThreadId = 'workflow-thread-a'
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([ownershipExecution({ threadId: executionThreadId })]),
    ownershipSessions(),
    [
      localDagExecution(
        'running',
        'session-a',
        'thread-a',
        'prepare_build_tasks',
        executionThreadId
      )
    ],
    { applicationId: 'app-owner', workspaceRoot: '/workspace/app' }
  )

  assert.equal(ownership.state, 'owned')
  assert.equal(ownership.owner?.sessionId, 'session-a')
  assert.equal(ownership.owner?.threadId, executionThreadId)
})

test('Confirm 后本地 execution 进入 authorization_bootstrap 或 Build 仍保持 DAG owner 身份', () => {
  const executionThreadId = 'workflow-thread-confirmed'
  for (const phase of ['authorization_bootstrap', 'build'] as const) {
    const localExecution = localDagExecution(
      'running',
      'session-a',
      'thread-a',
      phase,
      executionThreadId
    )
    const ownership = resolveApplicationMutationOwnership(
      ownershipLifecycle([
        ownershipExecution({
          threadId: executionThreadId,
          phase: 'prepare_build_tasks'
        })
      ]),
      ownershipSessions(),
      [localExecution],
      { applicationId: 'app-owner', workspaceRoot: '/workspace/app' }
    )

    assert.equal(hasActiveSessionExecution([localExecution], localExecution.identity), true, phase)
    assert.equal(ownership.state, 'owned', phase)
    assert.equal(ownership.owner?.sessionId, 'session-a', phase)
    assert.equal(
      applicationMutationReadonlyForSession(ownership, {
        sessionId: 'session-a',
        threadId: 'thread-a'
      }),
      false,
      phase
    )
    assert.equal(
      applicationMutationReadonlyForSession(ownership, {
        sessionId: 'session-b',
        threadId: 'thread-b'
      }),
      true,
      phase
    )
  }
})

test('WorkbenchExecution.ownerSessionId 优先于 execution thread 的可见会话 fallback', () => {
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([
      ownershipExecution({
        threadId: 'workflow-thread-persisted-owner',
        ownerSessionId: 'session-a'
      })
    ]),
    ownershipSessions(),
    [],
    { applicationId: 'app-owner', workspaceRoot: '/workspace/app' }
  )

  assert.equal(ownership.state, 'owned')
  assert.equal(ownership.owner?.sessionId, 'session-a')
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-a',
      threadId: 'thread-a'
    }),
    false
  )
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-b',
      threadId: 'thread-b'
    }),
    true
  )
})

test('DAG owner 的 readonly 判断优先使用 session ID，其他 session 仍保持只读', () => {
  const executionThreadId = 'workflow-thread-a'
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([ownershipExecution({ threadId: executionThreadId })]),
    ownershipSessions(),
    [
      localDagExecution(
        'running',
        'session-a',
        'thread-a',
        'prepare_build_tasks',
        executionThreadId
      )
    ],
    { applicationId: 'app-owner', workspaceRoot: '/workspace/app' }
  )

  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-a',
      threadId: 'thread-a'
    }),
    false
  )
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-b',
      threadId: 'thread-b'
    }),
    true
  )
})

test('两个不同的 Workflow execution thread 仍然保持 fail-closed conflicted', () => {
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([
      ownershipExecution({ runId: 'run-a', threadId: 'workflow-thread-a' }),
      ownershipExecution({ runId: 'run-b', threadId: 'workflow-thread-b' })
    ]),
    ownershipSessions()
  )

  assert.equal(ownership.state, 'conflicted')
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-a',
      threadId: 'thread-a'
    }),
    true
  )
})

test('actionable Pending 只锁其它会话，不锁 owner 自己的 Confirm/Regenerate/Abandon', () => {
  const refresh = {
    schemaVersion: 'planning-refresh.v1',
    source: 'pending_plan',
    status: 'awaiting_confirmation',
    ownerSessionId: 'session-a',
    threadId: 'thread-a',
    workflowRunId: 'workflow-pending',
    message: '待确认'
  }
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([], refresh),
    ownershipSessions()
  )

  assert.equal(ownership.state, 'owned')
  assert.equal(ownership.owner?.workbenchPhase, 'development')
  assert.equal(ownership.actionablePending, true)
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-a',
      threadId: 'thread-a'
    }),
    false
  )
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-b',
      threadId: 'thread-b'
    }),
    true
  )
})

test('prepare_build_tasks 的 failed、stopped、completed execution 不形成 DAG lock', () => {
  for (const status of ['failed', 'stopped', 'completed'] as const) {
    const ownership = resolveApplicationMutationOwnership(
      ownershipLifecycle([ownershipExecution({ status })]),
      ownershipSessions()
    )
    assert.equal(ownership.state, 'free')
    assert.equal(
      applicationMutationReadonlyForSession(ownership, {
        sessionId: 'session-b',
        threadId: 'thread-b'
      }),
      false
    )
  }
})

test('多个无法归并的活动 thread 进入 fail-closed 冲突态', () => {
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([
      ownershipExecution({ runId: 'run-a', threadId: 'thread-a', phase: 'prepare_build_tasks' }),
      ownershipExecution({ runId: 'run-b', threadId: 'thread-b', phase: 'prepare_build_tasks' })
    ]),
    ownershipSessions()
  )

  assert.equal(ownership.state, 'conflicted')
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-a',
      threadId: 'thread-a'
    }),
    true
  )
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-b',
      threadId: 'thread-b'
    }),
    true
  )
})

test('独立产物 Pending 明确无聊天 owner，仍保留确认门且不伪造会话', () => {
  const ownership = resolveApplicationMutationOwnership(ownershipLifecycle([], {
    schemaVersion: 'planning-refresh.v1', source: 'pending_plan', status: 'awaiting_confirmation',
    ownerSessionId: null, planningRunId: 'independent-plan', workflowRunId: 'independent-run',
    message: '等待确认'
  }), ownershipSessions())
  assert.equal(ownership.state, 'free')
  assert.equal(ownership.actionablePending, true)
  assert.equal(ownership.pendingPlan?.planningRunId, 'independent-plan')
  assert.equal(ownership.owner, undefined)
})

test('Pending owner 缺失只标记非法投影，不把其它会话误锁为 readonly', () => {
  const ownership = resolveApplicationMutationOwnership(
    ownershipLifecycle([], {
      schemaVersion: 'planning-refresh.v1',
      source: 'pending_plan',
      status: 'awaiting_confirmation',
      workflowRunId: 'workflow-invalid',
      message: '缺少 owner'
    }),
    ownershipSessions()
  )

  assert.equal(ownership.state, 'invalid_pending_owner')
  assert.equal(ownership.actionablePending, true)
  assert.equal(ownership.pendingPlan?.workflowRunId, 'workflow-invalid')
  assert.equal(
    applicationMutationReadonlyForSession(ownership, {
      sessionId: 'session-b',
      threadId: 'thread-b'
    }),
    false
  )
})

test('workflowClarification 优先当前 clarification，缺失时才回退历史 DAG confirmation', () => {
  assert.equal(
    workflowClarification(interactionWorkflow('unit_test_confirmation'))?.mode,
    'unit_test_confirmation'
  )
  assert.equal(workflowClarification(interactionWorkflow())?.mode, 'build_task_plan_confirmation')
})

test('本地只有标记为 prepare_build_tasks 的 execution 才形成 DAG lock', () => {
  const sessions = ownershipSessions()
  for (const phase of ['authorization_bootstrap', 'build', 'unit_test'] as const) {
    const nonDagLocal = localDagExecution('running', 'session-a', 'thread-a', phase)
    const ownership = resolveApplicationMutationOwnership(
      ownershipLifecycle(),
      sessions,
      [nonDagLocal],
      { applicationId: 'app-owner', workspaceRoot: '/workspace/app' }
    )

    assert.equal(ownership.state, 'free', phase)
    assert.equal(
      applicationMutationReadonlyForSession(ownership, {
        sessionId: 'session-b',
        threadId: 'thread-b'
      }),
      false,
      phase
    )
  }
})

test('本地 DAG registry 只在同一 workspace/application 范围内互斥', () => {
  const owner = localDagExecution()
  const sameApplication = createSessionIdentity({
    ...owner.identity,
    sessionId: 'session-b',
    threadId: 'thread-b'
  })
  const otherApplication = createSessionIdentity({
    ...owner.identity,
    workflowId: 'app-other',
    sessionId: 'session-c',
    threadId: 'thread-c'
  })

  assert.equal(isSameDagPlanningScope(owner.identity, sameApplication), true)
  assert.equal(isSameDagPlanningScope(owner.identity, otherApplication), false)
})

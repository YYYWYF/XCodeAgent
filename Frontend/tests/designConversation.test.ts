import assert from 'node:assert/strict'
import { test } from 'node:test'

import { requirementGenerationProgress } from '../src/renderer/src/service/requirementGenerationProgress'
import { AgUiRunError, buildWorkflowForwardedProps } from '../src/renderer/src/service/agUiAgent'
import {
  appendPlanningLoadingPlaceholder,
  compactPlanningMessageHistory,
  isSupersededPlanningPhaseMessage,
  isSupersededPlanningProgressMessage,
  isSupersededPlanningStageEntryMessage,
  isSupersededTechnicalPlanTransitionMessage,
  isTemplateSupersededPlanningProgressMessage,
  latestUiDesignPreviewMessageIndex,
  rollbackPlanningSubmissionMessages,
  rollbackUnansweredPlanningSubmission
} from '../src/renderer/src/components/AiChatPanel/components/MessageList/uiDesignPreviewHistory'
import {
  ensureApplicationPlanningAction,
  planningRequirementsConfirmed,
  planningTechnicalPlanConfirmed,
  planningWorkflowActivity,
  planningWorkflowCanPublishDuringRun,
  planningWorkflowIsActivelyRunning,
  planningWorkflowPhase,
  planningWorkflowRequiresUserInput,
  planningWorkflowSettlesLoading,
  retainApplicationPlanningInterrupt,
  shouldBackfillPlanningWorkflow,
  shouldSuppressConfirmedTechnicalPlanTransitionChunk,
  workflowCardRequiresUserInput
} from '../src/renderer/src/components/Welcome/planningWorkflowState'
import type {
  ApplicationConfig,
  ApplicationLifecycle,
  WorkflowDesignStageRevisionStart,
  WorkflowRunPayload
} from '../src/renderer/src/typings'
import type { AgentChatMessage } from '../src/renderer/src/components/AiChatPanel/types'
import {
  activeFormalRevisionStageSession,
  appendRevisionDevelopmentEntryMessage,
  bindRevisionSessionChangeId,
  createFormalRevisionSessionContext,
  formalRevisionContinuationSourceSession,
  formalRevisionPlanningSourceSession,
  initialFormalRevisionPhase,
  planningStageTransitionKey,
  revisionDevelopmentSessionForContinuation
} from '../src/renderer/src/components/AiChatPanel/hooks/revisionSession'
import {
  sessionToRestoreForPhase,
  sessionsForWorkbenchPhase
} from '../src/renderer/src/components/AiChatPanel/hooks/phaseSessionSelection'
import {
  createSessionIdentity,
  isSessionExecutionOwner
} from '../src/renderer/src/components/AiChatPanel/hooks/sessionRuntime'
import {
  normalizeRevisionSessionContext,
  type ChatSessionSummary
} from '../src/renderer/src/service/chatSessions'
import {
  revisionContinuationFromWorkflow,
  revisionContinuationHandoffFromWorkflow
} from '../src/renderer/src/service/applicationPagePlanning'
import { planningArtifactRecoveryKeys } from '../src/renderer/src/components/AiChatPanel/planningArtifactRecovery'
import {
  PRODUCT_CONVERSATION_PLACEHOLDER,
  productConversationRoute,
  productConversationSendBlocked
} from '../src/renderer/src/components/AiChatPanel/components/ChatComposer/productConversation'
import {
  buildProductConversationInteraction,
  productConversationSubmissionError
} from '../src/renderer/src/service/applicationPlanningProductConversation'
import {
  canonicalPlanningReviewMessageIndexes,
  isNonMutatingProductConversation,
  planningReviewIdentity,
  planningReviewMatchesActiveWorkflow
} from '../src/renderer/src/components/AiChatPanel/components/MessageList/productConversationPresentation'
import {
  designConfirmationArtifact, designConfirmationVisibleForSelection, designConversationMessages, designConversationRunningHere, designStageAdvanceBlocked
} from '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/designArtifactSelection'
import { buildDesignProgressSteps } from '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/DesignProgressStrip'
import {
  resolveDesignHeaderActions,
  resolveDesignHeaderTag
} from '../src/renderer/src/components/AiChatPanel/components/DesignArtifactWorkspace/designArtifactHeaderActions'
import { workflowMessageContentForDisplay } from '../src/renderer/src/service/processStepHistory'
import {
  applicationPlanningDisplayStatus,
  reduceApplicationPlanningCurrentState,
  type ApplicationPlanningCurrentState
} from '../src/renderer/src/service/activeApplicationPlanning'
import { initialConnectionState } from '../src/renderer/src/service/connectionState'
import { runPlanningStageEntryTransaction } from '../src/renderer/src/components/AiChatPanel/planningStageEntry'
import {
  planningInteractionIsCurrent,
  resolvePlanningMessageWorkflow
} from '../src/renderer/src/components/AiChatPanel/components/MessageList/planningMessageWorkflow'
import { deriveWorkbenchPhase, resolveWorkbenchPhase } from '../src/renderer/src/workbenchPhase'

test('技术规划生成失败保留实际节点归属，继续入口仍留在计划阶段', () => {
  const workflow = {
    threadId: 'planning-thread', runId: 'new-run', events: [],
    summary: { status: 'failed', phase: 'technical_planning_generate', message: '本次生成失败' },
    state: { workflow_scope: 'application_planning', phase: 'technical_planning_generate',
      planning_node: 'technical_planning_generate', status: 'failed' }
  } as WorkflowRunPayload
  assert.equal(planningWorkflowPhase(workflow), 'technical_planning')
  assert.equal(deriveWorkbenchPhase(undefined, workflow), 'planning')
})

const canonicalPlanningApplication = {
  id: 'canonical-app',
  appName: 'Canonical App'
} as ApplicationConfig

/** 构造 reducer 测试使用的最小权威生命周期。 */
function canonicalPlanningLifecycle(
  revision: number,
  status: ApplicationLifecycle['initialization']['status'] = 'awaiting_user'
): ApplicationLifecycle {
  return {
    application: { id: canonicalPlanningApplication.id, name: canonicalPlanningApplication.appName },
    updatedAt: `2026-09-10T00:00:0${revision}Z`,
    revision,
    initialization: {
      stage:
        status === 'failed'
          ? 'generating_technical_plan'
          : 'awaiting_technical_plan_confirmation',
      threadId: 'canonical-thread',
      status
    },
    activeExecutions: {},
    extensions: {}
  }
}

/** 构造用于验证阶段入口回滚边界的最小本地状态。 */
function planningStageEntryTestState(): {
  phase: 'product' | 'planning'
  persistedPhase: 'product' | 'planning'
  session: string | undefined
  discarded: number
} {
  return {
    phase: 'product',
    persistedPhase: 'product',
    session: undefined,
    discarded: 0
  }
}

/** 构造带 APIConnectionError 名称的模型连接异常，复现真实 SDK 错误类别。 */
function apiConnectionError(): Error {
  const error = new Error('Connection error.')
  error.name = 'APIConnectionError'
  return error
}

test('Technical Planning 后端异常不回滚已完成的阶段交接', async () => {
  const failures = [
    apiConnectionError(),
    new AgUiRunError('RUN_ERROR'),
    new Error('transport lost')
  ]

  for (const failure of failures) {
    const state = planningStageEntryTestState()
    const outcome = await runPlanningStageEntryTransaction({
      prepare: async () => {
        state.phase = 'planning'
        state.persistedPhase = 'planning'
        state.session = 'planning-session'
        return state.session
      },
      execute: async () => {
        throw failure
      },
      rollback: async () => {
        state.discarded += 1
        state.phase = 'product'
        state.persistedPhase = 'product'
        state.session = undefined
      }
    })

    assert.equal(outcome.status, 'backend_failed')
    assert.equal(state.phase, 'planning')
    assert.equal(state.persistedPhase, 'planning')
    assert.equal(state.session, 'planning-session')
    assert.equal(state.discarded, 0)
  }
})

test('只有 planning StageSession handoff 失败才回滚到设计阶段', async () => {
  const state = planningStageEntryTestState()
  let executionCalls = 0
  const outcome = await runPlanningStageEntryTransaction({
    prepare: async () => {
      throw new Error('planning session create failed')
    },
    execute: async () => {
      executionCalls += 1
    },
    rollback: async () => {
      state.discarded += 1
      state.phase = 'product'
      state.persistedPhase = 'product'
      state.session = undefined
    }
  })

  assert.equal(outcome.status, 'frontend_handoff_failed')
  assert.equal(executionCalls, 0)
  assert.equal(state.phase, 'product')
  assert.equal(state.persistedPhase, 'product')
  assert.equal(state.session, undefined)
  assert.equal(state.discarded, 1)
})

test('Technical Planning Workflow generating 或 failed 都推导为计划阶段', () => {
  for (const status of ['running', 'failed'] as const) {
    const lifecycle = canonicalPlanningLifecycle(11, status)
    lifecycle.initialization.stage = 'generating_technical_plan'
    const workflow = { runId: 'actual-run', threadId: 'actual-thread', events: [],
      summary: { status, phase: 'technical_planning' }, state: { workflow_scope: 'application_planning', phase: 'technical_planning' } } as WorkflowRunPayload
    const derivedPhase = deriveWorkbenchPhase(lifecycle, workflow)
    assert.equal(derivedPhase, 'planning')
    assert.equal(resolveWorkbenchPhase(derivedPhase, null), 'planning')
    // 手动覆盖语义保持不变；这里只验证系统未通过 catch 主动写入 product。
    assert.equal(resolveWorkbenchPhase(derivedPhase, 'product'), 'product')
  }
})

const canonicalTechnicalPlanWorkflow = {
  runId: 'canonical-run',
  threadId: 'canonical-thread',
  summary: {
    status: 'requires_user_input',
    phase: 'technical_planning',
    clarification: {
      mode: 'technical_plan_confirmation',
      status: 'requires_user_input'
    }
  },
  events: [],
  state: { ...({}), ...({
    lifecycle: canonicalPlanningLifecycle(10),
    technical_plan: { architecture: { style: 'modular' } }
  }) }} as WorkflowRunPayload

const canonicalPlanningBaseState: ApplicationPlanningCurrentState = {
  application: canonicalPlanningApplication,
  lifecycle: canonicalPlanningLifecycle(10),
  threadId: 'canonical-thread',
  connection: initialConnectionState(true),
  transportState: 'idle',
  workflow: canonicalTechnicalPlanWorkflow
}

const staleLifecycleState = reduceApplicationPlanningCurrentState(canonicalPlanningBaseState, {
  type: 'lifecycle_received',
  applicationId: canonicalPlanningApplication.id,
  threadId: 'canonical-thread',
  lifecycle: canonicalPlanningLifecycle(9)
})
assert.equal(staleLifecycleState.lifecycle.revision, 10)

const foreignThreadWorkflow = {
  ...canonicalTechnicalPlanWorkflow,
  runId: 'foreign-run',
  threadId: 'foreign-thread'
} as WorkflowRunPayload
const foreignThreadState = reduceApplicationPlanningCurrentState(canonicalPlanningBaseState, {
  type: 'workflow_received',
  applicationId: canonicalPlanningApplication.id,
  threadId: 'canonical-thread',
  workflow: foreignThreadWorkflow
})
assert.equal(foreignThreadState, canonicalPlanningBaseState)

const retryingFailedState = reduceApplicationPlanningCurrentState(
  {
    ...canonicalPlanningBaseState,
    lifecycle: canonicalPlanningLifecycle(11, 'failed'),
    error: '上次运行失败',
    transportState: 'idle'
  },
  {
    type: 'run_started',
    applicationId: canonicalPlanningApplication.id,
    threadId: 'canonical-thread'
  }
)
assert.equal(applicationPlanningDisplayStatus(retryingFailedState), 'running')
assert.equal(retryingFailedState.error, undefined)

const historicalCompletedWorkflow = {
  ...canonicalTechnicalPlanWorkflow,
  runId: 'historical-run',
  summary: { status: 'completed', phase: 'technical_planning' },
  state: {}
} as WorkflowRunPayload
assert.equal(
  resolvePlanningMessageWorkflow(
    historicalCompletedWorkflow,
    canonicalTechnicalPlanWorkflow,
    true
  ),
  canonicalTechnicalPlanWorkflow
)
assert.equal(
  resolvePlanningMessageWorkflow(
    historicalCompletedWorkflow,
    canonicalTechnicalPlanWorkflow,
    false
  ),
  historicalCompletedWorkflow
)

// 新 gate/revision 暂时复用旧消息宿主时，当前宿主仍应保持可交互；真正历史卡才失效。
assert.equal(planningInteractionIsCurrent(false, true), true)
assert.equal(planningInteractionIsCurrent(true, false), true)
assert.equal(planningInteractionIsCurrent(false, false), false)
const technicalPlanGenerationErrorWorkflow = {
  ...canonicalTechnicalPlanWorkflow,
  runId: 'technical-plan-error',
  summary: {
    status: 'requires_user_input',
    phase: 'technical_planning',
    clarification: {
      mode: 'technical_plan_generation_error',
      status: 'requires_user_input'
    }
  }
} as WorkflowRunPayload
assert.equal(
  planningWorkflowRequiresUserInput(
    resolvePlanningMessageWorkflow(
      historicalCompletedWorkflow,
      technicalPlanGenerationErrorWorkflow,
      true
    )
  ),
  false
)
assert.equal(
  (
    resolvePlanningMessageWorkflow(
      historicalCompletedWorkflow,
      technicalPlanGenerationErrorWorkflow,
      true
    )?.summary.clarification as { mode?: string } | undefined
  )?.mode,
  'technical_plan_generation_error'
)

const runningTechnicalPlanningWorkflow = {
  ...canonicalTechnicalPlanWorkflow,
  runId: 'technical-plan-running',
  summary: { status: 'running', phase: 'technical_planning' }
} as WorkflowRunPayload
const runningState = reduceApplicationPlanningCurrentState(canonicalPlanningBaseState, {
  type: 'workflow_received',
  applicationId: canonicalPlanningApplication.id,
  threadId: 'canonical-thread',
  workflow: runningTechnicalPlanningWorkflow
})
const confirmedState = reduceApplicationPlanningCurrentState(runningState, {
  type: 'workflow_received',
  applicationId: canonicalPlanningApplication.id,
  threadId: 'canonical-thread',
  workflow: canonicalTechnicalPlanWorkflow
})
assert.equal(planningWorkflowPhase(confirmedState.workflow), 'technical_planning')
assert.equal(
  confirmedState.workflow?.summary.clarification &&
    (confirmedState.workflow.summary.clarification as { mode?: string }).mode,
  'technical_plan_confirmation'
)

const coldThenLiveState = reduceApplicationPlanningCurrentState(
  reduceApplicationPlanningCurrentState(
    { ...canonicalPlanningBaseState, lifecycle: canonicalPlanningLifecycle(9), workflow: undefined },
    {
      type: 'lifecycle_received',
      applicationId: canonicalPlanningApplication.id,
      threadId: 'canonical-thread',
      lifecycle: canonicalPlanningLifecycle(10)
    }
  ),
  {
    type: 'workflow_received',
    applicationId: canonicalPlanningApplication.id,
    threadId: 'canonical-thread',
    workflow: canonicalTechnicalPlanWorkflow
  }
)
const liveThenColdState = reduceApplicationPlanningCurrentState(
  reduceApplicationPlanningCurrentState(
    { ...canonicalPlanningBaseState, lifecycle: canonicalPlanningLifecycle(9), workflow: undefined },
    {
      type: 'workflow_received',
      applicationId: canonicalPlanningApplication.id,
      threadId: 'canonical-thread',
      workflow: canonicalTechnicalPlanWorkflow
    }
  ),
  {
    type: 'lifecycle_received',
    applicationId: canonicalPlanningApplication.id,
    threadId: 'canonical-thread',
    lifecycle: canonicalPlanningLifecycle(10)
  }
)
assert.deepEqual(
  {
    lifecycle: coldThenLiveState.lifecycle,
    workflow: coldThenLiveState.workflow
  },
  {
    lifecycle: liveThenColdState.lifecycle,
    workflow: liveThenColdState.workflow
  }
)

const planningSubmissionMessages: AgentChatMessage[] = [
  { id: 1, role: 'assistant', content: '技术规划待确认', createdAt: 1 },
  { id: 2, role: 'user', content: '技术规划确认：正确，继续', createdAt: 2 },
  { id: 3, role: 'assistant', content: '并行到达的其他消息', createdAt: 3 },
  { id: 4, role: 'assistant', content: '', planningLoading: true, createdAt: 4 }
]
test('离线确认反复失败不累积用户消息，实际回复和其他异步消息保留', () => {
  const transaction = { sessionKey: 'planning-session', messageIds: [2, 4] }
  assert.deepEqual(rollbackUnansweredPlanningSubmission(planningSubmissionMessages, transaction)
    .map((item) => item.id), [1, 3])
  const answered = planningSubmissionMessages.map((item) => item.id === 4
    ? { ...item, content: '已开始处理' } : item)
  assert.equal(rollbackUnansweredPlanningSubmission(answered, transaction), answered)
  const streamed = planningSubmissionMessages.map((item) => item.id === 4
    ? { ...item, workflow: canonicalTechnicalPlanWorkflow } : item)
  assert.equal(rollbackUnansweredPlanningSubmission(streamed, transaction), streamed)
  let history = planningSubmissionMessages.filter((item) => !transaction.messageIds.includes(item.id))
  for (let attempt = 0; attempt < 3; attempt += 1) {
    history = rollbackUnansweredPlanningSubmission([...history,
      ...planningSubmissionMessages.filter((item) => transaction.messageIds.includes(item.id))], transaction)
  }
  assert.deepEqual(history.map((item) => item.id), [1, 3])
})
assert.deepEqual(
  rollbackPlanningSubmissionMessages(planningSubmissionMessages, {
    sessionKey: 'planning-session',
    messageIds: [2, 4]
  }).map((item) => item.id),
  [1, 3]
)

assert.deepEqual(planningArtifactRecoveryKeys(false, 'product'), [])
assert.deepEqual(planningArtifactRecoveryKeys(false, 'planning'), [])
assert.deepEqual(planningArtifactRecoveryKeys(true, 'product'), [
  'requirement-spec',
  'product-plan',
  'ui-design'
])
assert.deepEqual(planningArtifactRecoveryKeys(true, 'planning'), ['product-plan', 'technical-plan'])
assert.deepEqual(planningArtifactRecoveryKeys(true, 'development'), [])

const planningInteraction = {
  gateId: 'requirement_spec:revision-1',
  artifact: 'requirement_spec' as const,
  artifactRevision: 'revision-1',
  action: 'design_change' as const,
  request: '新增报表页'
}
const forwardedProps = buildWorkflowForwardedProps({
  applicationPlanningInteraction: planningInteraction,
  editorMode: 'frontend',
  workflowScope: 'application_planning'
})
assert.deepEqual(forwardedProps.applicationPlanningInteraction, planningInteraction)
assert.equal(forwardedProps.workflowScope, 'application_planning')
assert.equal(forwardedProps.resumeState, undefined)

assert.equal(
  PRODUCT_CONVERSATION_PLACEHOLDER,
  '可以提问或描述修改意见，输入 @ 指定要执行的节点…'
)
assert.equal(PRODUCT_CONVERSATION_PLACEHOLDER.includes('暂停并自由输入'), false)
assert.deepEqual(
  buildProductConversationInteraction(
    {
      gateId: 'ui_designs:revision-2',
      artifact: 'ui_designs',
      artifactRevision: 'revision-2'
    },
    '  首页改成左侧导航  '
  ),
  {
    gateId: 'ui_designs:revision-2',
    artifact: 'ui_designs',
    artifactRevision: 'revision-2',
    action: 'design_change',
    request: '首页改成左侧导航'
  }
)
assert.equal(productConversationSendBlocked(true, true), true)
assert.equal(productConversationSendBlocked(true, false), false)
assert.equal(productConversationSendBlocked(false, true), false)
assert.equal(productConversationRoute(true, false), 'initial_planning')
assert.equal(productConversationRoute(true, true), 'historical_product')
assert.equal(productConversationRoute(false, true), 'development_conversation')
assert.match(
  productConversationSubmissionError(new Error('待确认产物已经更新，请基于最新版本重新提交。')),
  /刷新到最新产品设计状态/
)

/** 构造带稳定审阅门和产品对话结果的前端投影样本。 */
const reviewWorkflow = (
  kind: 'out_of_scope' | 'read_only' | 'clarification' | 'requirement_change',
  revision: string,
  mutating: boolean
): WorkflowRunPayload => ({
  runId: `run-${kind}-${revision}`,
  threadId: 'planning-thread',
  events: [],
  summary: {
    phase: mutating ? 'requirements' : 'design_chat_response',
    status: mutating ? 'running' : 'requires_user_input',
    message: mutating ? '' : `${kind} response`,
    productConversationResult: {
      kind,
      mutating,
      response: mutating ? '' : `${kind} response`,
      presentation: {
        artifactPresentation: mutating ? 'replace_on_revision' : 'preserve'
      }
    }
  },
  state: {
    application_planning_interrupt: {
      artifact: 'requirement_document',
      gateId: `requirement_document:${revision}`,
      artifactRevision: revision
    }
  }
})
const originalReviewWorkflow = {
  ...reviewWorkflow('requirement_change', 'revision-a', true),
  summary: { phase: 'product_planning', status: 'requires_user_input' }
} as WorkflowRunPayload
const reviewIdentityA = planningReviewIdentity(originalReviewWorkflow)
assert.ok(reviewIdentityA)
for (const kind of ['out_of_scope', 'read_only', 'clarification'] as const) {
  const nonMutatingWorkflow = reviewWorkflow(kind, 'revision-a', false)
  const messages: AgentChatMessage[] = [
    { id: 1, role: 'assistant', content: '', workflow: originalReviewWorkflow, createdAt: 1 },
    { id: 2, role: 'user', content: `${kind} request`, createdAt: 2 },
    {
      id: 3,
      role: 'assistant',
      content: `${kind} response`,
      workflow: nonMutatingWorkflow,
      createdAt: 3
    }
  ]
  assert.equal(isNonMutatingProductConversation(nonMutatingWorkflow), true)
  assert.equal(
    workflowMessageContentForDisplay(`${kind} response`, nonMutatingWorkflow, false),
    `${kind} response`
  )
  assert.equal(canonicalPlanningReviewMessageIndexes(messages).get(reviewIdentityA!), 0)
}
const nonMutatingWorkflowWithoutInterrupt = {
  ...reviewWorkflow('out_of_scope', 'revision-a', false),
  state: {}
} as WorkflowRunPayload
assert.equal(planningReviewIdentity(nonMutatingWorkflowWithoutInterrupt), undefined)
// 自由问答的回复帧不是确认权威；前端必须继续使用当前 planningWorkflow 的门禁身份。
assert.equal(planningReviewIdentity(originalReviewWorkflow), reviewIdentityA)
assert.equal(
  planningReviewMatchesActiveWorkflow(originalReviewWorkflow, originalReviewWorkflow),
  true
)
const originalUiReviewWorkflow = {
  ...originalReviewWorkflow,
  summary: { phase: 'ui_confirmation', status: 'requires_user_input' }
} as WorkflowRunPayload
const nonMutatingUiWorkflow = {
  ...reviewWorkflow('out_of_scope', 'revision-a', false),
  state: {
    ...reviewWorkflow('out_of_scope', 'revision-a', false).state,
    clarification: { mode: 'ui_design_confirmation', status: 'requires_user_input' }
  }
} as WorkflowRunPayload
const compactedNonMutatingUiMessages = compactPlanningMessageHistory([
  { id: 1, role: 'assistant', content: '', workflow: originalUiReviewWorkflow, createdAt: 1 },
  { id: 2, role: 'user', content: '修复另一个工程的 bug', createdAt: 2 },
  {
    id: 3,
    role: 'assistant',
    content: '请切换到目标工程的开发阶段处理。',
    workflow: nonMutatingUiWorkflow,
    createdAt: 3
  }
])
assert.deepEqual(
  compactedNonMutatingUiMessages.map((message) => message.id),
  [1, 2, 3]
)
const changedReviewWorkflow = reviewWorkflow('requirement_change', 'revision-b', true)
const changedReviewMessages: AgentChatMessage[] = [
  { id: 1, role: 'assistant', content: '', workflow: originalReviewWorkflow, createdAt: 1 },
  { id: 2, role: 'assistant', content: '', workflow: changedReviewWorkflow, createdAt: 2 }
]
const reviewIdentityB = planningReviewIdentity(changedReviewWorkflow)
assert.ok(reviewIdentityB)
assert.notEqual(reviewIdentityB, reviewIdentityA)
assert.equal(
  planningReviewMatchesActiveWorkflow(originalReviewWorkflow, changedReviewWorkflow),
  false
)
assert.equal(isNonMutatingProductConversation(changedReviewWorkflow), false)
assert.equal(canonicalPlanningReviewMessageIndexes(changedReviewMessages).get(reviewIdentityB!), 1)

const designRevisionInput = {
  request: '把订单页改成双列布局',
  target: { type: 'page', pageId: 'orders' },
  impact: {
    interactionId: 'impact-1',
    formalBranch: 'design_stage_revision',
    revisionType: 'ui_visual_change',
    earliestArtifact: 'ui-design',
    affectedArtifacts: ['ui-design', 'technical-plan'],
    affectedResources: ['page:orders'],
    reason: '页面布局发生变化',
    risks: []
  },
  sourceSessionId: 'source-session',
  sourceConversationThreadId: 'source-thread',
  sourceRunId: 'source-run'
} as WorkflowDesignStageRevisionStart
const designRevisionContext = createFormalRevisionSessionContext(
  designRevisionInput,
  'planning-graph-thread'
)
assert.deepEqual(designRevisionContext, {
  kind: 'formal_revision',
  sessionRole: 'design',
  formalBranch: 'design_stage_revision',
  impactInteractionId: 'impact-1',
  sourceSessionId: 'source-session',
  sourceConversationThreadId: 'source-thread',
  sourceRunId: 'source-run',
  planningThreadId: 'planning-graph-thread'
})
const initialPlanningEntryKey = planningStageTransitionKey(
  'planning-graph-thread',
  'ui-designs:initial-gate'
)
const revisionPlanningEntryKey = planningStageTransitionKey(
  'planning-graph-thread',
  'ui-designs:revision-gate',
  { ...designRevisionContext, changeId: 'change-1' }
)
assert.equal(revisionPlanningEntryKey, 'revision-plan:change-1:ui-designs:revision-gate')
assert.notEqual(revisionPlanningEntryKey, initialPlanningEntryKey)
assert.notEqual(
  planningStageTransitionKey('planning-graph-thread', 'ui-designs:revision-gate', {
    ...designRevisionContext,
    changeId: 'change-2'
  }),
  revisionPlanningEntryKey
)

const activeRevisionLifecycle = {
  activeFormalRevision: {
    changeId: 'change-1',
    formalBranch: 'design_stage_revision',
    impactInteractionId: 'impact-1',
    sourceThreadId: 'source-thread',
    sourceRunId: 'source-run',
    planningThreadId: 'planning-graph-thread',
    status: 'design_planning'
  }
} as ApplicationLifecycle
/** 正式修订展示身份从当前 Thread 的 checkpoint 提供，不由 lifecycle 还原。 */
function revisionWorkflowFacts(lifecycle: ApplicationLifecycle): WorkflowRunPayload {
  return { runId: 'actual-run', threadId: lifecycle.activeFormalRevision!.planningThreadId, events: [],
    summary: { status: 'requires_user_input', phase: 'requirements' },
    state: { workflow_scope: 'application_planning', formal_revision: lifecycle.activeFormalRevision } }
}
const revisionSessionBase = {
  title: '二次修改 · 产品 Agent',
  editorMode: 'frontend' as const,
  workbenchPhase: 'product' as const,
  workflowId: 'workflow-1',
  stage: 'DESIGN' as const,
  sequence: 2,
  entryKey: 'revision:design_stage_revision:impact-1',
  createdAt: 1,
  updatedAt: 1,
  messageCount: 1
}
const revisionSessionCandidates: ChatSessionSummary[] = [
  {
    ...revisionSessionBase,
    id: 'wrong-source',
    threadId: 'wrong-source-thread',
    revisionContext: {
      ...designRevisionContext,
      sourceConversationThreadId: 'another-source',
      changeId: 'change-1'
    }
  },
  {
    ...revisionSessionBase,
    id: 'wrong-change',
    threadId: 'wrong-change-thread',
    revisionContext: { ...designRevisionContext, changeId: 'change-2' }
  },
  {
    ...revisionSessionBase,
    id: 'wrong-planning',
    threadId: 'wrong-planning-thread',
    revisionContext: {
      ...designRevisionContext,
      planningThreadId: 'another-planning-thread',
      changeId: 'change-1'
    }
  },
  {
    ...revisionSessionBase,
    id: 'matching',
    threadId: 'revision-design-thread',
    revisionContext: { ...designRevisionContext, changeId: 'change-1' }
  },
  {
    ...revisionSessionBase,
    id: 'matching-plan',
    workbenchPhase: 'planning',
    stage: 'PLAN',
    sequence: 3,
    entryKey: 'revision-plan:change-1:gate-1',
    threadId: 'revision-plan-thread',
    revisionContext: { ...designRevisionContext, changeId: 'change-1' }
  }
]
assert.equal(
  activeFormalRevisionStageSession(
    revisionSessionCandidates,
    revisionWorkflowFacts(activeRevisionLifecycle),
    'workflow-1',
    'product'
  )?.threadId,
  'revision-design-thread'
)
assert.equal(
  formalRevisionPlanningSourceSession(
    [
      {
        ...revisionSessionBase,
        id: 'active-but-ordinary',
        threadId: 'ordinary-product-thread',
        revisionContext: undefined
      },
      ...revisionSessionCandidates
    ],
    revisionWorkflowFacts(activeRevisionLifecycle),
    'workflow-1'
  )?.threadId,
  'revision-design-thread'
)
assert.equal(
  activeFormalRevisionStageSession(
    [...revisionSessionCandidates].reverse(),
    revisionWorkflowFacts(activeRevisionLifecycle),
    'workflow-1',
    'planning'
  )?.threadId,
  'revision-plan-thread'
)
assert.equal(
  formalRevisionContinuationSourceSession(
    [
      {
        ...revisionSessionBase,
        id: 'orphan-plan',
        workbenchPhase: 'planning',
        stage: 'PLAN',
        entryKey: 'planning-entry:old-thread:old-gate',
        threadId: 'orphan-plan-thread',
        revisionContext: undefined
      },
      revisionSessionCandidates[3]
    ],
    revisionWorkflowFacts(activeRevisionLifecycle),
    'workflow-1'
  )?.threadId,
  'revision-design-thread'
)
assert.equal(initialFormalRevisionPhase('design_stage_revision'), 'product')
assert.equal(initialFormalRevisionPhase('workbench_plan_revision'), 'planning')

const workbenchRevisionContext = createFormalRevisionSessionContext(
  {
    ...designRevisionInput,
    impact: {
      ...designRevisionInput.impact,
      formalBranch: 'workbench_plan_revision',
      earliestArtifact: 'technical-plan'
    }
  },
  'planning-graph-thread'
)
assert.equal(workbenchRevisionContext.formalBranch, 'workbench_plan_revision')
assert.deepEqual(
  revisionContinuationFromWorkflow({
    runId: 'run-workbench-continuation',
    threadId: 'thread-workbench-continuation',
    events: [],
    summary: {
      revisionContinuation: {
        changeId: 'change-workbench',
        formalBranch: 'workbench_plan_revision',
        action: 'continue_revision_build',
        planningThreadId: 'planning-thread'
      }
    }
  } as WorkflowRunPayload),
  {
    changeId: 'change-workbench',
    formalBranch: 'workbench_plan_revision',
    action: 'continue_revision_build',
    planningThreadId: 'planning-thread'
  }
)
const continuationLifecycle = {
  ...activeRevisionLifecycle,
  activeFormalRevision: {
    ...activeRevisionLifecycle.activeFormalRevision,
    status: 'continuation_ready',
    technicalPlanSha256: 'a'.repeat(64)
  }
} as ApplicationLifecycle
const continuationWorkflow = {
  runId: 'run-workbench-continuation',
  threadId: 'thread-workbench-continuation',
  events: [],
  summary: {
    revisionContinuation: {
      changeId: 'change-1',
      formalBranch: 'design_stage_revision',
      action: 'continue_revision_build',
      planningThreadId: 'planning-thread'
    }
  },
  state: { lifecycle: continuationLifecycle }
} as WorkflowRunPayload
assert.deepEqual(revisionContinuationHandoffFromWorkflow({ ...continuationWorkflow, state: {} }), {
  continuation: continuationWorkflow.summary.revisionContinuation
})

assert.deepEqual(bindRevisionSessionChangeId(designRevisionContext, revisionWorkflowFacts(activeRevisionLifecycle)), {
  ...designRevisionContext,
  changeId: 'change-1'
})

const boundDesignRevisionContext = bindRevisionSessionChangeId(
  designRevisionContext,
  revisionWorkflowFacts(activeRevisionLifecycle)
)
const designRevisionIdentity = createSessionIdentity({
  workspaceRoot: '/workspace',
  editorMode: 'frontend',
  sessionId: 'revision-design-session',
  threadId: 'revision-design-thread',
  workflowId: 'workflow-1',
  workbenchPhase: 'planning',
  stage: 'PLAN',
  sequence: 3,
  entryKey: 'revision-plan:change-1:gate-1',
  revisionContext: boundDesignRevisionContext
})
assert.equal(
  isSessionExecutionOwner(
    { identity: designRevisionIdentity, status: 'running', conversation: false },
    designRevisionIdentity
  ),
  true
)
assert.equal(
  isSessionExecutionOwner(
    { identity: designRevisionIdentity, status: 'running', conversation: false },
    { ...designRevisionIdentity, key: 'other-session', sessionId: 'other-session' }
  ),
  false
)
const developmentContinuation = {
  changeId: 'change-1',
  formalBranch: 'design_stage_revision' as const,
  action: 'continue_revision_build' as const,
  planningThreadId: 'planning-thread'
}
const developmentSession = {
  ...revisionSessionBase,
  id: 'revision-development-session',
  threadId: 'revision-development-thread',
  workbenchPhase: 'development' as const,
  stage: 'DEVELOPMENT' as const,
  sequence: 1,
  entryKey: `revision-development:change-1:${'b'.repeat(64)}`,
  revisionContext: undefined
}
const oldDevelopmentSession = {
  ...developmentSession,
  id: 'old-development-session',
  threadId: 'old-development-thread',
  updatedAt: 999
}
const sourceDevelopmentSession = {
  ...developmentSession,
  id: 'source-session',
  threadId: 'source-thread',
  entryKey: 'development-entry:source',
  revisionContext: undefined
}
assert.equal(
  sessionToRestoreForPhase(
    [oldDevelopmentSession, developmentSession],
    'development',
    developmentSession.id
  )?.id,
  developmentSession.id
)
assert.equal(
  sessionToRestoreForPhase(
    [oldDevelopmentSession, developmentSession],
    'development',
    'missing-explicit-session'
  ),
  undefined
)
assert.deepEqual(sessionsForWorkbenchPhase([oldDevelopmentSession], 'planning'), [])
// 浏览阶段直接选最近更新的会话，不因消息多、修订不同或空会话而退回旧记录。
assert.equal(sessionToRestoreForPhase([developmentSession, oldDevelopmentSession], 'development')?.id, oldDevelopmentSession.id)
assert.equal(sessionToRestoreForPhase([
  oldDevelopmentSession,
  { ...developmentSession, id: 'latest-empty', updatedAt: 1000, messageCount: 0 }
], 'development')?.id, 'latest-empty')
assert.equal(sessionToRestoreForPhase([], 'planning'), undefined)
assert.equal(
  revisionDevelopmentSessionForContinuation(
    [...revisionSessionCandidates, developmentSession, sourceDevelopmentSession],
    designRevisionIdentity,
    developmentContinuation
  )?.id,
  'source-session'
)
assert.equal(
  revisionDevelopmentSessionForContinuation(
    [...revisionSessionCandidates, developmentSession],
    { ...designRevisionIdentity, threadId: 'another-plan-thread' },
    developmentContinuation
  ),
  undefined
)
assert.equal(
  activeFormalRevisionStageSession(
    [developmentSession],
    revisionWorkflowFacts(activeRevisionLifecycle),
    'workflow-1',
    'planning'
  ),
  undefined
)
const existingDevelopmentMessages = [
  { id: 1, role: 'user', content: '原开发需求', createdAt: 1 },
  { id: 2, role: 'assistant', content: '原开发结果', createdAt: 2 },
  { id: 3, role: 'assistant', content: '', createdAt: 3 }
] as AgentChatMessage[]
const revisionDevelopmentEntryMessage = {
  id: 4,
  role: 'assistant',
  content: '',
  createdAt: 4,
  revisionHandoff: {
    kind: 'revision_development_entry',
    formalBranch: 'design_stage_revision',
    targetSessionId: 'source-session',
    targetConversationThreadId: 'source-thread',
    impactInteractionId: 'impact-1',
    changeId: 'change-1',
    request: '把订单页改成双列布局'
  }
} as AgentChatMessage
assert.deepEqual(
  appendRevisionDevelopmentEntryMessage(
    existingDevelopmentMessages,
    revisionDevelopmentEntryMessage
  ).map((message) => message.id),
  [1, 2, 4]
)
assert.deepEqual(
  bindRevisionSessionChangeId(
    { ...designRevisionContext, sourceRunId: 'another-run' },
    revisionWorkflowFacts(activeRevisionLifecycle)
  ),
  { ...designRevisionContext, sourceRunId: 'another-run' }
)
assert.equal(
  normalizeRevisionSessionContext({
    kind: 'formal_revision',
    sessionRole: 'development',
    formalBranch: 'workbench_plan_revision',
    impactInteractionId: 'impact-1',
    sourceSessionId: 'source-session',
    sourceConversationThreadId: 'source-thread',
    sourceRunId: 'source-run',
    planningThreadId: 'planning-thread',
    changeId: 'change-1',
    handoffFromSessionId: 'planning-session',
    handoffFromConversationThreadId: 'planning-thread',
    technicalPlanSha256: 'a'.repeat(64)
  }),
  undefined
)

assert.equal(
  planningRequirementsConfirmed({
    state: { requirementsConfirmed: false },
    result: { requirementsConfirmed: true }
  } as WorkflowRunPayload),
  false
)

const regeneratedRequirementWithStaleTerminalConfirmation = {
  runId: 'run-requirement-revision',
  threadId: 'thread-requirement-revision',
  summary: {
    status: 'requires_user_input',
    phase: 'requirements'
  },
  events: [],
  state: { ...({
    application_planning_confirmation: { confirmedAt: 'stale' },
    technical_plan: { confirmation_status: 'confirmed' }
  }), ...({
    lifecycle: {
      initialization: { stage: 'awaiting_requirement_document_confirmation' }
    },
    technical_plan: { confirmation_status: 'pending_user_confirmation' }
  }) }} as WorkflowRunPayload

assert.equal(
  planningTechnicalPlanConfirmed(regeneratedRequirementWithStaleTerminalConfirmation),
  false
)

const completedTechnicalPlanWorkflow = {
  ...regeneratedRequirementWithStaleTerminalConfirmation,
  summary: {
    status: 'completed',
    phase: 'technical_planning'
  },
  state: {
    lifecycle: { initialization: { stage: 'generating_application_template_files' } },
    technicalPlanConfirmed: true,
    application_planning_confirmation: {
      confirmedAt: '2026-11-06T05:19:58Z',
      artifacts: { technicalPlan: {
        markdown: { sha256: 'a'.repeat(64) },
        json: { sha256: 'b'.repeat(64) }
      } }
    },
    artifactRefs: { technical_plan: { artifactId: 'c'.repeat(64), byteLength: 8000, mediaType: 'application/json' } }
  }
} as WorkflowRunPayload

assert.equal(planningTechnicalPlanConfirmed(completedTechnicalPlanWorkflow), true)
assert.equal(planningTechnicalPlanConfirmed({
  ...completedTechnicalPlanWorkflow,
  state: { ...completedTechnicalPlanWorkflow.state, application_planning_confirmation: {} }
}), false)
assert.equal(planningTechnicalPlanConfirmed({
  ...completedTechnicalPlanWorkflow,
  state: { ...completedTechnicalPlanWorkflow.state, technicalPlanConfirmed: false }
}), false)
assert.equal(planningTechnicalPlanConfirmed({
  ...completedTechnicalPlanWorkflow,
  state: { ...completedTechnicalPlanWorkflow.state, technicalPlanConfirmed: undefined }
}), false)
assert.equal(planningTechnicalPlanConfirmed({
  ...completedTechnicalPlanWorkflow,
  summary: { status: 'requires_user_input', phase: 'technical_planning' }
}), false)
assert.equal(planningTechnicalPlanConfirmed({
  ...completedTechnicalPlanWorkflow,
  state: { ...completedTechnicalPlanWorkflow.state, lifecycle: {
    initialization: { stage: 'awaiting_technical_plan_confirmation' }
  } }
}), true)
assert.equal(planningWorkflowPhase(completedTechnicalPlanWorkflow), 'technical_planning')
assert.deepEqual(planningWorkflowActivity({
  ...completedTechnicalPlanWorkflow,
  // 当前协议直接发布模板节点阶段，不能继续用旧技术阶段模拟模板执行。
  summary: { status: 'running', phase: 'template_preparation' }
} as WorkflowRunPayload), {
  status: 'running',
  title: '正在准备应用模板',
  detail: '正在执行 Workspace Bootstrap 并校验工作区就绪状态。',
  intentLabel: undefined
})
assert.equal(
  planningRequirementsConfirmed({ state: { requirementsConfirmed: true } } as WorkflowRunPayload),
  true
)
assert.equal(
  planningRequirementsConfirmed({
    summary: { status: 'running', phase: 'ui_confirmation' },
    events: [
      {
        type: 'workflow.node.started',
        nodeName: 'technical_planning',
        status: 'running'
      }
    ],
    state: { requirementsConfirmed: false }
  } as WorkflowRunPayload),
  true
)
assert.equal(
  planningRequirementsConfirmed({
    state: { lifecycle: { initialization: { stage: 'generating_requirement_document' } } }
  } as WorkflowRunPayload),
  false
)
assert.equal(
  planningRequirementsConfirmed(undefined, '.devagentstudio/specs/requirement-spec.md'),
  true
)
assert.equal(
  planningRequirementsConfirmed(undefined, '.devagentstudio/drafts/specs/requirement-spec.md'),
  false
)
assert.equal(
  planningRequirementsConfirmed(
    { state: { requirementsConfirmed: false } } as WorkflowRunPayload,
    '.devagentstudio/specs/requirement-spec.md'
  ),
  false
)
// 失败重试运行中时 checkpoint 已预填正式目标路径 specs/product.md 但尚未生成确认，不能误判为已确认。
assert.equal(
  planningRequirementsConfirmed(
    {
      summary: { status: 'running', phase: 'requirements' },
      state: { phase: 'requirements', requirement_spec: {}, requirement_spec_path: '/ws/.devagentstudio/specs/product.md' }
    } as WorkflowRunPayload,
    '/ws/.devagentstudio/specs/product.md'
  ),
  false
)
assert.equal(
  planningRequirementsConfirmed(
    { summary: { status: 'completed', phase: 'completed' }, state: {} } as WorkflowRunPayload
  ),
  true
)

const summaryOnlyQuestionsWorkflow = {
  runId: 'run-requirements',
  threadId: 'thread-requirements',
  summary: {
    status: 'requires_user_input',
    phase: 'requirements',
    clarification: {
      mode: 'ask_user_question',
      questions: [{ id: 'audience', prompt: '主要用户是谁？' }]
    }
  },
  events: [],
  state: { ...({}), ...({}) }} as WorkflowRunPayload

assert.equal(planningWorkflowRequiresUserInput(summaryOnlyQuestionsWorkflow), false)
const apiDesignRequiredWorkflow = {
  runId: 'run-api-design',
  threadId: 'thread-api-design',
  summary: {
    status: 'requires_user_input',
    phase: 'api_design_readiness_gate',
    clarification: {
      mode: 'api_design_required',
      status: 'requires_user_input',
      missingApiDesigns: [
        {
          api_contract_id: 'cat_image_api',
          endpoint_id: 'cat_image_api.list'
        }
      ]
    }
  },
  events: [],
  state: { ...({}), ...({}) }} as WorkflowRunPayload
assert.equal(planningWorkflowRequiresUserInput(apiDesignRequiredWorkflow), false)
assert.equal(workflowCardRequiresUserInput(apiDesignRequiredWorkflow), true)
assert.equal(planningWorkflowCanPublishDuringRun(summaryOnlyQuestionsWorkflow), true)
assert.equal(
  planningWorkflowCanPublishDuringRun({
    ...summaryOnlyQuestionsWorkflow,
    summary: { status: 'running', phase: 'requirements' }
  } as WorkflowRunPayload),
  true
)
assert.equal(
  ensureApplicationPlanningAction(summaryOnlyQuestionsWorkflow, { audience: '运营人员' })
    .__applicationPlanningAction,
  'answer'
)
assert.equal(
  ensureApplicationPlanningAction(
    {
      ...summaryOnlyQuestionsWorkflow,
      summary: {
        ...summaryOnlyQuestionsWorkflow.summary,
        phase: 'product_planning',
        clarification: {
          mode: 'requirement_document_confirmation',
          status: 'requires_user_input',
          questions: []
        }
      }
    } as WorkflowRunPayload,
    { requirement_document_confirmation: '正确，继续规划' }
  ).__applicationPlanningAction,
  'confirm'
)
assert.equal(
  ensureApplicationPlanningAction(
    {
      ...summaryOnlyQuestionsWorkflow,
      summary: {
        ...summaryOnlyQuestionsWorkflow.summary,
        phase: 'product_planning',
        clarification: {
          mode: 'requirement_document_confirmation',
          status: 'requires_user_input',
          questions: []
        }
      }
    } as WorkflowRunPayload,
    { requirement_document_confirmation: '增加审批角色' }
  ).__applicationPlanningAction,
  'revise'
)
assert.equal(
  ensureApplicationPlanningAction(
    {
      ...summaryOnlyQuestionsWorkflow,
      summary: {
        ...summaryOnlyQuestionsWorkflow.summary,
        phase: 'planning_stage_entry',
        clarification: {
          mode: 'planning_stage_entry_confirmation',
          status: 'requires_user_input',
          questions: []
        }
      }
    } as WorkflowRunPayload,
    { planning_stage_entry: 'enter' }
  ).__applicationPlanningAction,
  'enter_planning'
)
assert.equal(
  latestUiDesignPreviewMessageIndex([
    {
      id: 1,
      role: 'assistant',
      content: '',
      createdAt: 1,
      workflow: {
        ...summaryOnlyQuestionsWorkflow,
        summary: { status: 'requires_user_input', phase: 'ui_confirmation' }
      } as WorkflowRunPayload
    },
    { id: 2, role: 'user', content: '换一个模板', createdAt: 2 },
    {
      id: 3,
      role: 'assistant',
      content: '',
      createdAt: 3,
      workflow: {
        ...summaryOnlyQuestionsWorkflow,
        summary: {
          status: 'requires_user_input',
          phase: 'ui_confirmation',
          clarification: { mode: 'ui_design_confirmation', status: 'requires_user_input' }
        }
      } as WorkflowRunPayload
    }
  ] as AgentChatMessage[]),
  2
)

const compactedPlanningMessages = compactPlanningMessageHistory([
  {
    id: 1,
    role: 'assistant',
    content: '',
    createdAt: 1,
    workflow: {
      ...summaryOnlyQuestionsWorkflow,
      summary: { status: 'requires_user_input', phase: 'ui_confirmation' }
    } as WorkflowRunPayload
  },
  {
    id: 2,
    role: 'assistant',
    content: '',
    createdAt: 2,
    workflow: {
      ...summaryOnlyQuestionsWorkflow,
      summary: {
        status: 'requires_user_input',
        phase: 'ui_confirmation',
        clarification: { mode: 'ui_design_confirmation', status: 'requires_user_input' }
      }
    } as WorkflowRunPayload
  },
  {
    id: 3,
    role: 'assistant',
    content: '当前阶段需要你的确认后继续。',
    createdAt: 3,
    workflow: {
      ...summaryOnlyQuestionsWorkflow,
      summary: {
        status: 'requires_user_input',
        phase: 'planning_stage_entry',
        clarification: {
          mode: 'planning_stage_entry_confirmation',
          status: 'requires_user_input'
        }
      }
    } as WorkflowRunPayload
  },
  { id: 4, role: 'user', content: '进入计划阶段', createdAt: 4 },
  {
    id: 5,
    role: 'assistant',
    content: '',
    createdAt: 5,
    workflow: {
      ...summaryOnlyQuestionsWorkflow,
      summary: { status: 'failed', phase: 'failed' }
    } as WorkflowRunPayload
  }
] as AgentChatMessage[])
assert.deepEqual(
  compactedPlanningMessages.map((message) => message.id),
  [2, 3]
)

const planningHandoffMessages = [
  {
    id: 10,
    role: 'assistant',
    content: '',
    createdAt: 10,
    workflow: {
      ...summaryOnlyQuestionsWorkflow,
      summary: {
        status: 'requires_user_input',
        phase: 'planning_stage_entry',
        clarification: {
          mode: 'planning_stage_entry_confirmation',
          status: 'requires_user_input'
        }
      }
    } as WorkflowRunPayload
  },
  {
    id: 11,
    role: 'assistant',
    content: '',
    createdAt: 11,
    workflow: {
      ...summaryOnlyQuestionsWorkflow,
      summary: { status: 'running', phase: 'technical_planning' }
    } as WorkflowRunPayload
  }
] as AgentChatMessage[]

assert.equal(isSupersededPlanningStageEntryMessage(planningHandoffMessages, 0), true)
assert.deepEqual(
  compactPlanningMessageHistory(planningHandoffMessages).map((message) => message.id),
  [11]
)
const confirmedTechnicalPlanTransitionMessages = [
  planningHandoffMessages[1],
  {
    id: 12,
    role: 'assistant',
    content: '',
    createdAt: 12,
    revisionHandoff: {
      kind: 'revision_development',
      formalBranch: 'design_stage_revision',
      targetSessionId: 'development-session',
      targetConversationThreadId: 'development-thread',
      impactInteractionId: 'impact-1',
      changeId: 'change-1',
      request: '删除导出功能'
    }
  }
] as AgentChatMessage[]
assert.equal(
  isSupersededTechnicalPlanTransitionMessage(confirmedTechnicalPlanTransitionMessages, 0),
  true
)
assert.deepEqual(
  compactPlanningMessageHistory(confirmedTechnicalPlanTransitionMessages).map(
    (message) => message.id
  ),
  [12]
)
// 只有历史 summary 澄清但没有原生 interrupt 时，仍不能把运行态当成已收尾。
assert.equal(planningWorkflowSettlesLoading(summaryOnlyQuestionsWorkflow), false)
// TechnicalPlan 二次修改确认后的主 Workflow 已进入开发前置门禁，
// 规划会话不应再显示“恢复计划阶段”的 loading 占位。
assert.equal(shouldSuppressConfirmedTechnicalPlanTransitionChunk(undefined, true), true)
assert.equal(
  shouldSuppressConfirmedTechnicalPlanTransitionChunk(
    {
      ...summaryOnlyQuestionsWorkflow,
      summary: { status: 'running', phase: 'technical_planning' }
    } as WorkflowRunPayload,
    true
  ),
  true
)
assert.equal(
  shouldSuppressConfirmedTechnicalPlanTransitionChunk(
    {
      ...summaryOnlyQuestionsWorkflow,
      summary: { status: 'running', phase: 'development_readiness_gate' }
    } as WorkflowRunPayload,
    true
  ),
  false
)
assert.equal(
  shouldSuppressConfirmedTechnicalPlanTransitionChunk(
    {
      ...summaryOnlyQuestionsWorkflow,
      summary: { status: 'failed', phase: 'technical_planning' }
    } as WorkflowRunPayload,
    true
  ),
  false
)
assert.equal(shouldSuppressConfirmedTechnicalPlanTransitionChunk(undefined, false), false)

const pendingQuestionMessage = {
  id: 12,
  role: 'assistant',
  content: '',
  createdAt: 12,
  workflow: summaryOnlyQuestionsWorkflow
} as AgentChatMessage
const staleLoadingPlaceholder = {
  id: 13,
  role: 'assistant',
  content: '',
  createdAt: 13,
  planningLoading: true
} as AgentChatMessage
assert.deepEqual(
  appendPlanningLoadingPlaceholder([pendingQuestionMessage], staleLoadingPlaceholder),
  [pendingQuestionMessage]
)
assert.deepEqual(appendPlanningLoadingPlaceholder([], staleLoadingPlaceholder), [
  staleLoadingPlaceholder
])

const runningRequirementsMessage = {
  id: 14,
  role: 'assistant',
  content: '',
  createdAt: 14,
  workflow: {
    ...summaryOnlyQuestionsWorkflow,
    summary: { status: 'running', phase: 'requirements' }
  } as WorkflowRunPayload
} as AgentChatMessage
const requirementDraftConfirmationMessage = {
  id: 15,
  role: 'assistant',
  content: '',
  createdAt: 15,
  workflow: summaryOnlyQuestionsWorkflow
} as AgentChatMessage
assert.equal(isSupersededPlanningProgressMessage(runningRequirementsMessage, 15), true)
assert.equal(isSupersededPlanningProgressMessage(staleLoadingPlaceholder, 15), true)
assert.equal(isTemplateSupersededPlanningProgressMessage(staleLoadingPlaceholder, true), true)
assert.equal(isTemplateSupersededPlanningProgressMessage(runningRequirementsMessage, true), true)
assert.equal(
  isTemplateSupersededPlanningProgressMessage(requirementDraftConfirmationMessage, true),
  false
)

// 需求思考过程只归属同 runId/threadId，支持有界截断、done 切换及换轮自动清空。
{
  const { appendRequirementThinking, retainRequirementThinking } = await import(
    '../src/renderer/src/service/requirementThinkingOutput'
  )
  const baseWorkflow = {
    runId: 'run-think-1',
    threadId: 'thread-think-1',
    summary: { status: 'running', phase: 'requirements' },
    events: []
  } as WorkflowRunPayload
  const step1 = appendRequirementThinking(baseWorkflow, {
    runId: 'run-think-1',
    threadId: 'thread-think-1',
    kind: 'thinking',
    text: '先分析页面与角色'
  })
  assert.deepEqual(step1?.requirementThinking, { thinkingText: '先分析页面与角色', outputText: '', stage: 'thinking' })
  // 异线程/异运行事件必须忽略。
  const ignored = appendRequirementThinking(step1, {
    runId: 'other-run',
    threadId: 'thread-think-1',
    kind: 'thinking',
    text: '串线内容'
  })
  assert.equal(ignored, step1)
  const step2 = appendRequirementThinking(step1, {
    runId: 'run-think-1',
    threadId: 'thread-think-1',
    kind: 'output',
    text: '# 产品概述\n正式内容'
  })
  assert.deepEqual(step2?.requirementThinking, {
    thinkingText: '先分析页面与角色',
    outputText: '# 产品概述\n正式内容',
    stage: 'output'
  })
  const step3 = appendRequirementThinking(step2, {
    runId: 'run-think-1',
    threadId: 'thread-think-1',
    kind: 'output',
    done: true
  })
  assert.deepEqual(step3?.requirementThinking, {
    thinkingText: '先分析页面与角色',
    outputText: '# 产品概述\n正式内容',
    stage: 'done'
  })
  const retainedSameRun = retainRequirementThinking(step3, {
    ...baseWorkflow,
    events: [{ type: 'workflow.node.progress', nodeName: 'requirements', message: '正在生成需求文档' }]
  })
  assert.deepEqual(retainedSameRun.requirementThinking, {
    thinkingText: '先分析页面与角色',
    outputText: '# 产品概述\n正式内容',
    stage: 'done'
  })
  const nextRun = retainRequirementThinking(step3, { ...baseWorkflow, runId: 'run-think-2' })
  assert.equal(nextRun.requirementThinking, undefined)
}
assert.equal(isTemplateSupersededPlanningProgressMessage(staleLoadingPlaceholder, false), false)
assert.deepEqual(
  compactPlanningMessageHistory([
    runningRequirementsMessage,
    staleLoadingPlaceholder,
    requirementDraftConfirmationMessage
  ]).map((message) => message.id),
  [15]
)

const clarificationOnlyQuestionsWorkflow = {
  ...summaryOnlyQuestionsWorkflow,
  summary: {
    ...summaryOnlyQuestionsWorkflow.summary,
    status: 'running',
    clarification: {
      ...summaryOnlyQuestionsWorkflow.summary.clarification,
      status: 'requires_user_input'
    }
  }
} as WorkflowRunPayload

assert.equal(planningWorkflowRequiresUserInput(clarificationOnlyQuestionsWorkflow), false)
assert.equal(planningWorkflowIsActivelyRunning(clarificationOnlyQuestionsWorkflow), true)
assert.equal(planningWorkflowSettlesLoading(clarificationOnlyQuestionsWorkflow), false)
assert.equal(
  planningWorkflowIsActivelyRunning({
    ...clarificationOnlyQuestionsWorkflow,
    summary: { status: 'running', phase: 'requirements' }
  } as WorkflowRunPayload),
  true
)
assert.equal(shouldBackfillPlanningWorkflow(summaryOnlyQuestionsWorkflow, false), false)
assert.equal(shouldBackfillPlanningWorkflow(summaryOnlyQuestionsWorkflow, true), false)

const previousRunWithInterrupt = {
  ...summaryOnlyQuestionsWorkflow,
  runId: 'previous-run',
  state: {
    application_planning_interrupt: {
      gateId: 'requirement_spec:previous',
      artifact: 'requirement_spec',
      artifactRevision: 'previous'
    }
  }
} as WorkflowRunPayload
const nextRunWithoutInterrupt = {
  ...summaryOnlyQuestionsWorkflow,
  runId: 'next-run',
  summary: { status: 'running', phase: 'requirements' },
  state: {}
} as WorkflowRunPayload
assert.equal(
  retainApplicationPlanningInterrupt(previousRunWithInterrupt, nextRunWithoutInterrupt).state
    ?.application_planning_interrupt,
  undefined
)

const technicalPlanningWithStaleEntry = {
  ...summaryOnlyQuestionsWorkflow,
  runId: 'technical-planning-run',
  summary: { status: 'running', phase: 'technical_planning' },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'technical_planning',
      status: 'running'
    }
  ],
  state: {
    clarification: {
      mode: 'planning_stage_entry_confirmation',
      status: 'requires_user_input'
    }
  },
  result: {}
} as WorkflowRunPayload

assert.equal(planningWorkflowRequiresUserInput(technicalPlanningWithStaleEntry), false)
assert.equal(planningWorkflowCanPublishDuringRun(technicalPlanningWithStaleEntry), true)
// 进入计划阶段后的事务子节点首帧可能尚未携带 lifecycle，仍须显示现有技术规划进度卡。
const technicalPlanningGenerateFirstFrame = {
  ...summaryOnlyQuestionsWorkflow,
  summary: { status: 'running', phase: 'technical_planning_generate' },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'technical_planning_generate',
      status: 'running'
    }
  ],
  state: {},
  result: {}
} as WorkflowRunPayload
assert.equal(planningWorkflowPhase(technicalPlanningGenerateFirstFrame), 'technical_planning')
assert.equal(planningWorkflowActivity(technicalPlanningGenerateFirstFrame)?.title, '正在生成技术规划')

const latePlanningEntryFrame = {
  ...technicalPlanningWithStaleEntry,
  summary: {
    status: 'requires_user_input',
    phase: 'planning_stage_entry',
    clarification: {
      mode: 'planning_stage_entry_confirmation',
      status: 'requires_user_input'
    }
  },
  events: []
} as WorkflowRunPayload

assert.equal(
  retainApplicationPlanningInterrupt(technicalPlanningWithStaleEntry, latePlanningEntryFrame)
    .summary.phase,
  'technical_planning'
)

// 后台真实停在计划入口时，原生确认门必须覆盖同 Run 提前发出的技术生成预告。
const checkpointPlanningEntry = {
  ...latePlanningEntryFrame,
  state: {
    phase: 'planning_stage_entry',
    clarification: { mode: 'planning_stage_entry_confirmation', status: 'requires_user_input' },
    application_planning_interrupt: {
      type: 'application_planning_review', phase: 'planning_stage_entry',
      gateId: 'ui_designs:confirmed', artifact: 'ui_designs', artifactRevision: 'confirmed-ui'
    }
  }
} as WorkflowRunPayload
const restoredPlanningEntry = retainApplicationPlanningInterrupt(
  technicalPlanningWithStaleEntry, checkpointPlanningEntry
)
assert.equal(restoredPlanningEntry, checkpointPlanningEntry)
assert.equal(planningWorkflowPhase(restoredPlanningEntry), 'planning_stage_entry')
assert.equal(planningWorkflowRequiresUserInput(restoredPlanningEntry), true)
assert.equal(planningWorkflowIsActivelyRunning(restoredPlanningEntry), false)
assert.equal(planningWorkflowSettlesLoading(restoredPlanningEntry), true)

const awaitingPlanningEntryWithStaleTechnicalProjection = {
  ...summaryOnlyQuestionsWorkflow,
  summary: {
    status: 'requires_user_input',
    phase: 'technical_planning',
    clarification: {
      mode: 'planning_stage_entry_confirmation',
      status: 'requires_user_input'
    }
  },
  state: {
    planning_node: 'planning_stage_entry',
    lifecycle: {
      initialization: { stage: 'awaiting_planning_stage_entry', status: 'awaiting_user' }
    },
    application_planning_interrupt: {
      type: 'application_planning_review',
      gateId: 'ui-designs:entry',
      artifact: 'ui_designs',
      artifactRevision: 'entry'
    }
  },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'technical_planning',
      status: 'running'
    }
  ]
} as WorkflowRunPayload

assert.equal(
  planningWorkflowPhase(awaitingPlanningEntryWithStaleTechnicalProjection),
  'planning_stage_entry'
)
assert.equal(
  planningWorkflowRequiresUserInput(awaitingPlanningEntryWithStaleTechnicalProjection),
  true
)
assert.equal(
  planningWorkflowPhase({
    ...awaitingPlanningEntryWithStaleTechnicalProjection,
    state: {
      ...awaitingPlanningEntryWithStaleTechnicalProjection.state,
      clarification: { ui_design_skipped: true },
      ui_designs: { confirmation_status: 'skipped', pages: [{ pageId: 'old-page' }] }
    }
  } as WorkflowRunPayload),
  'planning_stage_entry'
)
const entryAuthoritativeWorkflow = {
  ...summaryOnlyQuestionsWorkflow,
  summary: {
    status: 'requires_user_input',
    phase: 'planning_stage_entry',
    clarification: {
      mode: 'planning_stage_entry_confirmation',
      status: 'requires_user_input'
    }
  }
} as WorkflowRunPayload
const retainedUiDesignMessage = {
  id: 20,
  role: 'assistant',
  content: '',
  createdAt: 20,
  workflow: {
    ...summaryOnlyQuestionsWorkflow,
    summary: { status: 'requires_user_input', phase: 'ui_confirmation' }
  } as WorkflowRunPayload
} as AgentChatMessage
assert.equal(
  isSupersededPlanningPhaseMessage(retainedUiDesignMessage, 'planning_stage_entry'),
  false
)
assert.equal(isSupersededPlanningPhaseMessage(retainedUiDesignMessage, 'technical_planning'), false)
assert.deepEqual(
  compactPlanningMessageHistory(
    [
      retainedUiDesignMessage,
      {
        id: 21,
        role: 'assistant',
        content: '',
        createdAt: 21,
        workflow: {
          ...summaryOnlyQuestionsWorkflow,
          summary: { status: 'running', phase: 'technical_planning' }
        } as WorkflowRunPayload
      },
      {
        id: 22,
        role: 'assistant',
        content: '请确认是否进入计划阶段。',
        createdAt: 22,
        workflow: entryAuthoritativeWorkflow
      }
    ] as AgentChatMessage[],
    entryAuthoritativeWorkflow
  ).map((message) => message.id),
  [20, 22]
)

const analyzingDesignIntentWorkflow = {
  runId: 'run-design-change',
  threadId: 'thread-design-change',
  summary: {
    status: 'running',
    phase: 'design_intent_analysis'
  },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'design_intent_analysis',
      status: 'running'
    }
  ],
  state: { ...({}), ...({}) }} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(analyzingDesignIntentWorkflow), {
  status: 'running',
  title: '正在识别设计变更意图',
  detail: '正在判断这次输入属于需求事实、产品行为还是 UI 设计。'
})

const initialRequirementWorkflow = {
  ...analyzingDesignIntentWorkflow,
  summary: {
    status: 'running',
    phase: 'requirements'
  },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'requirements',
      status: 'running'
    }
  ]
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(initialRequirementWorkflow), {
  status: 'running',
  title: '正在分析需求',
  detail: '正在识别产品目标、用户角色、页面与业务流程中的信息缺口。',
  intentLabel: undefined
})

// 重试、跨线程及跨运行事件不污染当前进度，重复推送同一步只显示一次。
const requirementProgress = { type: 'workflow.node.progress', nodeName: 'requirements' }
assert.deepEqual(requirementGenerationProgress({
  ...initialRequirementWorkflow, runId: 'current', threadId: 'design',
  events: [
    { ...requirementProgress, message: '上次尝试' },
    { type: 'workflow.node.started', nodeName: 'requirements' },
    { ...requirementProgress, runId: 'old', message: '旧运行' },
    { ...requirementProgress, threadId: 'other', message: '其他会话' },
    { ...requirementProgress, message: '整理文档' },
    { ...requirementProgress, message: '整理文档' },
    { ...requirementProgress, message: '剩余 2 个问题' }
  ]
}), ['整理文档', '剩余 2 个问题'])

const generatingRequirementDocumentWorkflow = {
  ...initialRequirementWorkflow,
  summary: {
    status: 'running',
    phase: 'product_planning'
  },
  events: [{ type: 'workflow.node.started', nodeName: 'product_planning', status: 'running' }],
  state: {
    lifecycle: {
      initialization: { stage: 'generating_requirement_document' }
    }
  }
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(generatingRequirementDocumentWorkflow), {
  status: 'running',
  title: '正在生成需求文档',
  detail: '正在把已确认的需求草稿写入正式 Markdown 文档。',
  intentLabel: undefined
})

const initialProductPlanningWorkflow = {
  ...initialRequirementWorkflow,
  summary: {
    status: 'running',
    phase: 'product_planning'
  },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'product_planning',
      status: 'running'
    }
  ]
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(initialProductPlanningWorkflow), {
  status: 'running',
  title: '正在生成需求文档',
  detail: '正在把已确认的需求草稿写入正式 Markdown 文档。',
  intentLabel: undefined
})

const firstProductPlanWithPendingArtifact = {
  ...initialProductPlanningWorkflow,
  state: {
    product_plan: { confirmation_status: 'pending_user_confirmation' },
    design_change_submission: true,
    design_change_target: 'product_planning'
  }
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(firstProductPlanWithPendingArtifact), {
  status: 'running',
  title: '正在生成需求文档',
  detail: '正在把已确认的需求草稿写入正式 Markdown 文档。',
  intentLabel: undefined
})

const initialUiDesignWorkflow = {
  ...initialRequirementWorkflow,
  summary: {
    status: 'running',
    phase: 'ui_confirmation'
  },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'ui_confirmation',
      status: 'running'
    }
  ]
} as WorkflowRunPayload

assert.equal(planningWorkflowActivity(initialUiDesignWorkflow), undefined)

const revisingRequirementWorkflow = {
  ...initialRequirementWorkflow,
  state: {
    design_change_submission: true,
    design_change_existing_artifacts: {
      requirements: true,
      product_planning: true,
      ui_confirmation: true,
      technical_planning: false
    }
  },
  events: [
    {
      type: 'workflow.node.completed',
      nodeName: 'design_intent_analysis',
      status: 'completed',
      data: { detail: { target: 'requirements' } }
    },
    {
      type: 'workflow.node.started',
      nodeName: 'requirements',
      status: 'running'
    }
  ]
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(revisingRequirementWorkflow), {
  status: 'running',
  title: '正在重新分析需求',
  detail: '正在合并本次补充，并保留未受影响的需求事实。',
  intentLabel: '需求层变更'
})

const classifiedRequirementWorkflow = {
  ...revisingRequirementWorkflow,
  summary: {
    status: 'completed',
    phase: 'design_intent_analysis'
  },
  state: {
    design_change_submission: true,
    design_change_request: '新增报表页',
    design_change_target: 'requirements',
    design_change_existing_artifacts: {
      requirements: true
    }
  },
  events: [
    {
      type: 'workflow.node.completed',
      nodeName: 'design_intent_analysis',
      status: 'completed',
      data: { detail: { target: 'requirements' } }
    }
  ]
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(classifiedRequirementWorkflow), {
  status: 'running',
  title: '正在重新分析需求',
  detail: '正在合并本次补充，并保留未受影响的需求事实。',
  intentLabel: '需求层变更'
})

const regeneratingProductPlanWorkflow = {
  ...analyzingDesignIntentWorkflow,
  summary: {
    status: 'running',
    phase: 'product_planning'
  },
  events: [
    {
      type: 'workflow.node.completed',
      nodeName: 'design_intent_analysis',
      status: 'completed',
      data: {
        detail: {
          target: 'product_planning',
          reason: '页面操作和可见结果发生变化'
        }
      }
    },
    {
      type: 'workflow.node.started',
      nodeName: 'product_planning',
      status: 'running'
    }
  ],
  state: {
    design_change_submission: true,
    design_change_existing_artifacts: {
      product_planning: true
    }
  },
  result: {}
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(regeneratingProductPlanWorkflow), {
  status: 'running',
  title: '正在重新生成需求文档',
  detail: '页面操作和可见结果发生变化',
  intentLabel: '产品行为调整'
})

const regeneratingUiDesignWorkflow = {
  ...regeneratingProductPlanWorkflow,
  summary: {
    status: 'running',
    phase: 'ui_confirmation'
  },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'ui_confirmation',
      status: 'running'
    }
  ],
  state: {
    design_change_submission: true,
    design_change_target: 'ui_confirmation',
    design_change_existing_artifacts: {
      ui_confirmation: true
    }
  }
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(regeneratingUiDesignWorkflow), {
  status: 'running',
  title: '正在重新生成 UI 设计稿',
  detail: '正在更新受影响页面的布局、视觉与交互呈现。',
  intentLabel: 'UI 设计层变更'
})

const firstTechnicalPlanAfterDesignRevision = {
  ...regeneratingProductPlanWorkflow,
  summary: {
    status: 'running',
    phase: 'technical_planning'
  },
  events: [
    ...regeneratingProductPlanWorkflow.events,
    {
      type: 'workflow.node.started',
      nodeName: 'technical_planning',
      status: 'running'
    }
  ],
  state: {
    design_change_submission: true,
    design_change_target: 'product_planning',
    design_change_existing_artifacts: {
      product_planning: true,
      ui_confirmation: true,
      technical_planning: false
    }
  }
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(firstTechnicalPlanAfterDesignRevision), {
  status: 'running',
  title: '正在生成技术规划',
  detail: '正在根据已确认的上游设计生成技术实现方案。',
  intentLabel: undefined
})

const regeneratingTechnicalPlan = {
  ...firstTechnicalPlanAfterDesignRevision,
  state: {
    ...firstTechnicalPlanAfterDesignRevision.state,
    design_change_existing_artifacts: {
      technical_planning: true
    }
  }
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(regeneratingTechnicalPlan), {
  status: 'running',
  title: '正在重新生成技术规划',
  detail: '正在根据本次设计变更更新技术实现方案。',
  intentLabel: '产品行为调整'
})

const reconcilingTemplateWorkflow = {
  ...regeneratingTechnicalPlan,
  summary: {
    status: 'running',
    phase: 'template_reconcile'
  },
  events: [
    {
      type: 'workflow.node.started',
      nodeName: 'template_reconcile',
      status: 'running'
    }
  ]
} as WorkflowRunPayload

assert.deepEqual(planningWorkflowActivity(reconcilingTemplateWorkflow), {
  status: 'running',
  title: '正在更新应用模板',
  detail: '正在根据已确认的技术规划更新模板能力并校验工作区。',
  intentLabel: undefined
})
assert.equal(planningWorkflowPhase(reconcilingTemplateWorkflow), 'template_reconcile')

const uiCardActionWithHistoricalIntent = {
  ...regeneratingProductPlanWorkflow,
  summary: {
    status: 'running',
    phase: 'ui_confirmation'
  },
  state: {
    design_change_submission: false,
    design_change_target: 'ui_confirmation'
  }
} as WorkflowRunPayload

assert.equal(planningWorkflowActivity(uiCardActionWithHistoricalIntent), undefined)

/** 构造带真实原生审阅门投影的产物工作流，避免用显示状态代替确认资格。 */
function designArtifactWorkflow(phase: string, mode?: string, revision = 'revision-1'): WorkflowRunPayload {
  const artifact = phase === 'requirements' ? 'requirement_spec' : 'ui_designs'
  return {
    threadId: 'artifact-thread', runId: `run-${revision}`, events: [],
    summary: { status: 'requires_user_input', phase,
      clarification: mode ? { mode, status: 'requires_user_input' } : undefined },
    state: { phase, application_planning_interrupt: {
      artifact, gateId: `gate-${revision}`, artifactRevision: revision
    } }
  } as WorkflowRunPayload
}

test('产物修改消息按需求、设计清单与精确页面隔离，单页回复不被全局紧缩删除', () => {
  const pageA = { type: 'ui-design', pageId: 'page-a' } as const
  const pageB = { type: 'ui-design', pageId: 'page-b' } as const
  const messages: AgentChatMessage[] = [
    { id: 1, role: 'user', content: '修改需求', designArtifactKey: 'requirement-spec', createdAt: 1 },
    { id: 2, role: 'assistant', content: '需求已修改', designArtifactKey: 'requirement-spec', createdAt: 2 },
    { id: 3, role: 'user', content: '页面 A 用双列', designArtifactKey: 'ui-design:page-a', createdAt: 3 },
    { id: 4, role: 'assistant', content: '页面 A 已修改', designArtifactKey: 'ui-design:page-a',
      workflow: designArtifactWorkflow('ui_confirmation', 'ui_design_confirmation', 'page-a'), createdAt: 4 },
    { id: 5, role: 'user', content: '页面 B 用表格', designArtifactKey: 'ui-design:page-b', createdAt: 5 },
    { id: 6, role: 'assistant', content: '页面 B 正在修改', designArtifactKey: 'ui-design:page-b',
      workflow: designArtifactWorkflow('ui_confirmation', 'ui_design_confirmation', 'page-b'), createdAt: 6 },
    { id: 7, role: 'assistant', content: '设计清单', workflow: designArtifactWorkflow('ui_confirmation'),
      designArtifactKey: 'ui-design:', createdAt: 7 }
  ]
  const ids = (selection: Parameters<typeof designConversationMessages>[1]): number[] =>
    designConversationMessages(messages, selection).map((message) => message.id)
  assert.deepEqual(ids({ type: 'document', key: 'requirement-spec' }), [1, 2])
  assert.deepEqual(ids(pageA), [3, 4])
  assert.deepEqual(ids(pageB), [5, 6])
  assert.deepEqual(ids({ type: 'ui-design' }), [7])
  assert.deepEqual(ids({ type: 'material', materialId: 'source' }), [])
  assert.deepEqual(compactPlanningMessageHistory(messages).map((message) => message.id), messages.map((message) => message.id))
  assert.equal(designConversationRunningHere(messages.slice(0, 6), pageA), false)
  assert.equal(designConversationRunningHere(messages.slice(0, 6), pageB), true)
  assert.equal(designConversationRunningHere(messages.slice(0, 6), { type: 'ui-design' }), false)
})

test('未归属消息只按实际工作流节点放入文档或设计清单，不猜测到当前页面', () => {
  const messages: AgentChatMessage[] = [
    { id: 1, role: 'user', content: '未归属输入', createdAt: 1 },
    { id: 2, role: 'assistant', content: '需求阶段', workflow: designArtifactWorkflow('requirements'), createdAt: 2 },
    { id: 3, role: 'assistant', content: '设计阶段', workflow: designArtifactWorkflow('ui_confirmation'), createdAt: 3 }
  ]
  assert.deepEqual(designConversationMessages(messages, { type: 'document', key: 'requirement-spec' }).map((item) => item.id), [2])
  assert.deepEqual(designConversationMessages(messages, { type: 'ui-design' }).map((item) => item.id), [3])
  assert.deepEqual(designConversationMessages(messages, { type: 'ui-design', pageId: 'page-a' }), [])
})

test('正式确认与进入计划入口按需求文档或 UI 设计清单归属', () => {
  assert.equal(designConfirmationArtifact(
    designArtifactWorkflow('requirements', 'ask_user_question')
  ), undefined)
  assert.equal(designConfirmationArtifact(
    designArtifactWorkflow('product_planning', 'requirement_document_confirmation')
  ), 'document')
  assert.equal(designConfirmationArtifact(
    designArtifactWorkflow('ui_confirmation', 'ui_design_confirmation')
  ), 'ui-design')
  assert.equal(designConfirmationArtifact(
    designArtifactWorkflow('planning_stage_entry', 'planning_stage_entry_confirmation')
  ), 'ui-design')
})

test('设计清单、具体页面与计划入口都保留右侧当前推进卡', () => {
  const uiReview = designArtifactWorkflow('ui_confirmation', 'ui_design_confirmation')
  const planningEntry = designArtifactWorkflow('planning_stage_entry', 'planning_stage_entry_confirmation')
  for (const workflow of [uiReview, planningEntry]) {
    assert.equal(designConfirmationVisibleForSelection(workflow, { type: 'ui-design' }), true)
    assert.equal(designConfirmationVisibleForSelection(workflow, { type: 'ui-design', pageId: 'page-a' }), true)
    assert.equal(designConfirmationVisibleForSelection(workflow, { type: 'document', key: 'requirement-spec' }), false)
  }
  assert.equal(designConfirmationVisibleForSelection(
    designArtifactWorkflow('product_planning', 'requirement_document_confirmation'),
    { type: 'document', key: 'requirement-spec' }
  ), true)
})

test('右侧推进门覆盖隐藏页面生成、停止、本地动作、参考保存与运行中状态', () => {
  const idle = { pages: [{ status: 'pending' }, { status: 'generation_failed' }, { status: 'cancelled' }],
    actingPageIds: [], savingReference: false, workflowRunning: false }
  assert.equal(designStageAdvanceBlocked(idle), false)
  assert.equal(designStageAdvanceBlocked({ ...idle, pages: [{ status: 'confirmed' }, { status: 'generating' }] }), true)
  assert.equal(designStageAdvanceBlocked({ ...idle, pages: [{ status: 'stopping' }] }), true)
  assert.equal(designStageAdvanceBlocked({ ...idle, actingPageIds: ['adjust'] }), true)
  assert.equal(designStageAdvanceBlocked({ ...idle, savingReference: true }), true)
  assert.equal(designStageAdvanceBlocked({ ...idle, workflowRunning: true }), true)
})

test('原型三段进度展示需求确认、设计生成数量与计划入口状态', () => {
  const clarify = designArtifactWorkflow('requirements', 'ask_user_question')
  clarify.summary.clarification!.questions = [
    { id: 'q1', question: '问题一' }, { id: 'q2', question: '问题二' }
  ]
  assert.deepEqual(buildDesignProgressSteps({ requirementsConfirmed: false, designsConfirmed: false,
    pages: [], workflow: clarify }).map(({ name, label, state }) => ({ name, label, state })), [
    { name: '需求文档', label: '待澄清 2', state: 'active' },
    { name: 'UI 设计稿', label: '未开始', state: 'pending' },
    { name: '进入计划阶段', label: '未开始', state: 'pending' }
  ])
  const pages = [{ status: 'confirmed' }, { status: 'pending' }]
  assert.deepEqual(buildDesignProgressSteps({ requirementsConfirmed: true, designsConfirmed: false, pages })
    .map(({ label, state }) => ({ label, state })), [
    { label: '已确认', state: 'done' }, { label: '已生成 1 / 2', state: 'active' }, { label: '未开始', state: 'pending' }
  ])
  assert.deepEqual(buildDesignProgressSteps({ requirementsConfirmed: true, designsConfirmed: true, pages })
    .map(({ label, state }) => ({ label, state })), [
    { label: '已确认', state: 'done' }, { label: '已生成 1 / 2', state: 'done' }, { label: '待进入', state: 'active' }
  ])
  const inTechStep = designArtifactWorkflow('planning_stage_entry', 'planning_stage_entry_confirmation')
  inTechStep.summary.clarification!.technicalPlanningStep = 1
  assert.deepEqual(buildDesignProgressSteps({ requirementsConfirmed: true, designsConfirmed: true, pages, workflow: inTechStep })
    .map(({ label, state }) => ({ label, state })), [
    { label: '已确认', state: 'done' }, { label: '已生成 1 / 2', state: 'done' }, { label: '已进入', state: 'done' }
  ])
  assert.equal(buildDesignProgressSteps({ requirementsConfirmed: true, designsConfirmed: true,
    pages: [{ status: 'skipped' }] })[1].label, '已跳过')
})

test('设计阶段中央标题栏动作随产物、澄清/确认门与右侧抽屉开合准确切换', () => {
  const doc = { type: 'document', key: 'requirement-spec' } as const
  const ui = { type: 'ui-design' } as const
  const material = { type: 'material', materialId: 'm1' } as const
  const clarify = designArtifactWorkflow('requirements', 'ask_user_question')
  clarify.summary.clarification!.questions = [{ id: 'q1', question: '范围？' }, { id: 'q2', question: '角色？' }]
  const confirmReq = designArtifactWorkflow('product_planning', 'requirement_document_confirmation')
  const uiReview = designArtifactWorkflow('ui_confirmation', 'ui_design_confirmation')
  const planningEntry = designArtifactWorkflow('planning_stage_entry', 'planning_stage_entry_confirmation')

  assert.deepEqual(
    resolveDesignHeaderActions({
      selection: material, pages: [], requirementsConfirmed: false, designsConfirmed: false, conversationOpen: false
    }).map((item) => item.label),
    ['返回需求文档']
  )
  assert.equal(resolveDesignHeaderTag(doc, clarify, false), '待澄清 2')
  // 对齐 Prototype 254001d5：标题区阶段按钮常驻，不受右侧抽屉开合影响。
  assert.deepEqual(
    resolveDesignHeaderActions({
      selection: doc, workflow: clarify, pages: [], requirementsConfirmed: false, designsConfirmed: false, conversationOpen: true
    }).map((item) => `${item.label}:${item.variant}`),
    ['继续澄清（2）:primary']
  )
  assert.deepEqual(
    resolveDesignHeaderActions({
      selection: doc, workflow: clarify, pages: [], requirementsConfirmed: false, designsConfirmed: false, conversationOpen: false
    }).map((item) => `${item.label}:${item.variant}`),
    ['继续澄清（2）:primary']
  )
  assert.equal(resolveDesignHeaderTag(doc, confirmReq, false), '草稿待确认')
  assert.deepEqual(
    resolveDesignHeaderActions({
      selection: doc, workflow: confirmReq, pages: [], requirementsConfirmed: false, designsConfirmed: false,
      conversationOpen: true, hasConfirmRequirements: true
    }).map((item) => `${item.label}:${item.variant}`),
    ['AI 对话修改:conversation', '确认需求文档:primary']
  )
  assert.deepEqual(
    resolveDesignHeaderActions({
      selection: doc, workflow: confirmReq, pages: [], requirementsConfirmed: false, designsConfirmed: false,
      conversationOpen: false, hasConfirmRequirements: true
    }).map((item) => `${item.label}:${item.variant}`),
    ['AI 对话修改:conversation', '确认需求文档:primary']
  )
  assert.deepEqual(
    resolveDesignHeaderActions({
      selection: ui, workflow: uiReview, pages: [{ pageId: 'p1', status: 'confirmed' }],
      requirementsConfirmed: true, designsConfirmed: false, conversationOpen: true,
      hasSkipUiDesign: true, hasConfirmUiDesigns: true
    }).map((item) => `${item.label}:${item.variant}`),
    ['返回需求文档:default', 'AI 对话修改:conversation', '确认全部设计稿:primary']
  )
  assert.deepEqual(
    resolveDesignHeaderActions({
      selection: ui, workflow: planningEntry, pages: [{ pageId: 'p1', status: 'confirmed' }],
      requirementsConfirmed: true, designsConfirmed: true, conversationOpen: true,
      hasEnterPlanning: true
    }).map((item) => `${item.label}:${item.variant}`),
    ['返回需求文档:default', 'AI 对话修改:conversation', '进入计划阶段:primary']
  )
})

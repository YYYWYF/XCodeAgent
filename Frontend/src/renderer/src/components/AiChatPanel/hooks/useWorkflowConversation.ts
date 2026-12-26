import { readWorkflowPayload } from '../../../service/agUiAgent'
import { modificationArtifact } from '../../../../../shared/modificationSession'
import { refreshPageDesignSource } from '../../../hooks/uiDesignPageSource'
import { pageDevelopmentEntryPhase } from '../pageDevelopmentPresentation'
import type { PageDevelopmentRuntime } from '../../../service/pageArtifacts'
import { enqueueBuildTaskRetry, getBuildTaskRetryUrl, type BuildTaskRetryRequest } from '../../../service/buildTaskRetry'
import { mergeBuildRetrySteps } from '../buildTaskRetryPresentation'
import { runBuildTaskRepairAction, getBuildTaskRepairUrl, type BuildTaskRepairRequest, type RepairTaskAction } from '../../../service/buildTaskRepair'
import { useEffect, useRef, useState } from 'react'
import { useSessionStatusReadiness } from './useSessionStatusReadiness'
import type { WorkbenchRunRefreshConnection } from './useWorkbenchRunRefresh'
import { backendRequestErrorMessage, isBackendTransportError } from '../../../service/backendRequestFailure'
import type { MutableRefObject, SetStateAction } from 'react'
import { randomUUID } from '@ag-ui/client'
import { workflowDebugEndedControl, workflowDebugResumeSource } from '../workflowDebugResume'
import { canEnterModifiedTesting, performanceTestRestartTarget } from '../modifiedTestEntry'
import { executionRecoveryForSession, executionRecoveryReadError } from '../executionRecoveryState'
import { NO_RECOVERY_ENTRY_ERROR } from '../globalFallbackState'
import { canRestorePendingWorkflowInput, type PendingWorkflowInput } from '../pendingWorkflowInput'
import {
  AgUiChatSession,
  AgUiRunError,
  cancelWorkflowRun,
  appendElementContextToConversationPrompt,
  getExecutionRecoveryActionUrl,
  getConversationUrl,
  getWorkflowUrl
} from '../../../service/agUiAgent'
import {
  getApplicationPlanningUrl,
  revisionContinuationHandoffFromWorkflow
} from '../../../service/applicationPagePlanning'
import { getApplicationLifecycle } from '../../../service/applicationLifecycle'
import { notifyWorkflow } from '../../../service/desktopNotification'
import { continueRevisionOnce } from '../../../service/revisionContinuationGuard'
import { mergeWorkbenchResult } from '../workbenchResultRecovery'
import type { WorkflowRevisionContinuationHandoff } from '../../../service/applicationPagePlanning'
import type { ProcessStepRecord, ToolCallRecord } from '../../../service/agUiAgent'
import { isAuthenticationFailure } from '../../../service/authentication'
import { applyConfigChanges, type ConfigChanges } from '../../../service/applicationConfigOperation'
import { configOperationEffectMessages } from '../../SettingsPage/settingsConfigChanges'
import {
  beginConnectionRequest,
  completeConnectionRequest,
  failConnectionRequest,
  initialConnectionState,
  type ConnectionState
} from '../../../service/connectionState'
import type {
  ApplicationConfig,
  ApplicationPlanningInteraction,
  ApplicationLifecycle,
  ExecutionRecoveryCandidate,
  ChatMessageSkill,
  EditorMode,
  InspectedElementContext,
  WorkflowBuildExecutionScope,
  WorkflowBuildTaskPlanConfirmation,
  WorkflowDebugOptions,
  WorkflowAction,
  WorkflowDesignStageRevisionStart,
  WorkflowWorkbenchPlanRevisionStart,
  WorkflowRevisionDraftInteraction,
  WorkflowRevisionImpact,
  WorkflowRevisionContinuation,
  WorkflowRunPayload,
  WorkflowTestTarget
} from '../../../typings'
import {
  codingClarificationOptions,
  conversationRevisionHandoffCommitted,
  isConversationWorkflow,
  shouldUseConversation,
  type ChatInputMode
} from '../conversationMode'
import {
  buildClarificationContinuationMessage,
  workflowOriginalRequest,
  type ClarificationAnswers
} from '../components/WorkflowRunCard'
import { workflowClarification } from '../components/WorkflowRunCard/workflowClarification'
import {
  currentAcceptanceWorkflow,
  ownedAcceptanceExecution,
  workflowAwaitingAcceptance
} from '../acceptancePreview'
import { latestDevelopmentTarget } from '../developmentNextStep'
import type { AgentChatMessage } from '../types'
import { ownedWorkbenchExecution, workbenchExecutionRunning } from '../workbenchRunPresentation'
import {
  beginOptimisticSkillSend,
  rollbackSkillSelection,
  selectedSkillNames
} from '../skillSelection'
import { stoppedAnswer, workflowCodeChanges, workflowPreviewTarget } from '../utils'
import type { WorkflowPreviewTarget } from '../utils'
import type {
  PersistSessionInput,
  AcceptancePhaseSessionTarget,
  ReviewPhaseSessionTarget,
  TestPhaseSessionTarget
} from './useChatSessions'
import type { ChatSessionDevelopmentTarget } from '../../../service/chatSessions'
import { preparePhaseTransitionSession } from './phaseSessionSelection'
import { revisionStartTarget } from './revisionSession'
import { startApplicationTesting } from './startApplicationTesting'
import {
  developmentTargetWorkflowFields,
  isSessionExecutionOwner,
  type SessionExecutionEntry,
  type SessionIdentity,
  type SessionRunStatus
} from './sessionRuntime'
import {
  planExecutionForPage,
  planExecutionContextForRun,
  withWorkflowExecutionStatus,
  workflowCodeReviewRetry,
  workflowExecutionEnded,
  workflowInteractionAvailability
} from '../planExecutionMode'
import { maybeRefreshPendingPlanLifecycleAfterGeneration } from '../pendingPlanLifecycleRefresh'

type SessionRunEntry = {
  identity: SessionIdentity
  status: SessionRunStatus
  conversation: boolean
}

type ConversationTarget =
  | {
      type: 'page'
      pageId: string
    }
  | {
      type: 'endpoint'
      apiContractId: string
      endpointId: string
    }

type PlanControlRequestGuard = {
  requestId: string
  identity: SessionIdentity
  targetRunId: string
}

type ActivePlanControlContext = {
  identity?: SessionIdentity
  targetRunId?: string
}

/** 从 Plan Control 回执中读取原业务 Run 的身份。 */
function planControlReceiptTarget(workflow?: WorkflowRunPayload): string | undefined {
  if (workflow?.summary.phase !== 'plan_control') return undefined
  const control = workflow.summary.planControl as { targetRunId?: unknown } | undefined
  return typeof control?.targetRunId === 'string' ? control.targetRunId : undefined
}

/** 读取当前 Workflow 的控制目标；控制回执使用自己的目标身份。 */
function planControlTargetFromWorkflow(
  workflow: WorkflowRunPayload | undefined,
  pageId: string | undefined
): string | undefined {
  if (!workflow) return undefined
  // End 回执的 lifecycle 已移除原 Run，按页面回查会误选同页的其他执行。
  if (workflow.summary.phase === 'plan_control') return planControlReceiptTarget(workflow)
  if (workflow.summary.phase === 'build_task_plan_abandon') return undefined
  const execution = planExecutionForPage(workflow.summary.lifecycle, pageId, {
    runId: workflow.runId,
    threadId: workflow.threadId
  })
  return execution?.runId ?? workflow.runId
}

/** 创建一次带会话、阶段、目标和 requestId 的 Plan Control 哨兵。 */
function createPlanControlRequestGuard(
  identity: SessionIdentity,
  targetRunId: string
): PlanControlRequestGuard {
  return {
    requestId: randomUUID(),
    identity,
    targetRunId
  }
}

/** 判断两个 Plan Control 哨兵是否仍指向同一个会话身份。 */
function samePlanControlIdentity(left: SessionIdentity, right: SessionIdentity): boolean {
  return (
    left.key === right.key &&
    left.sessionId === right.sessionId &&
    left.threadId === right.threadId &&
    left.workflowId === right.workflowId &&
    left.workbenchPhase === right.workbenchPhase &&
    left.workspaceRoot === right.workspaceRoot &&
    left.editorMode === right.editorMode
  )
}

/** 判断迟到的 Plan Control 响应是否仍属于当前 request 和 active session。 */
function isCurrentPlanControlRequest(
  request: PlanControlRequestGuard,
  latestRequest: PlanControlRequestGuard | undefined,
  context: ActivePlanControlContext | undefined
): boolean {
  const currentIdentity = context?.identity
  if (
    !latestRequest ||
    latestRequest.requestId !== request.requestId ||
    !currentIdentity ||
    !samePlanControlIdentity(currentIdentity, request.identity)
  ) {
    return false
  }
  return !context?.targetRunId || context.targetRunId === request.targetRunId
}

/** 从当前工作台选择提取页面或接口目标，让“这个页面”等指代随普通自然语言请求到达后端。 */
function conversationTargetFromSelection(
  pageId?: string,
  apiContractId?: string,
  endpointId?: string
): ConversationTarget | undefined {
  const normalizedApiContractId = String(apiContractId || '').trim()
  const normalizedEndpointId = String(endpointId || '').trim()
  if (normalizedApiContractId && normalizedEndpointId) {
    return {
      type: 'endpoint',
      apiContractId: normalizedApiContractId,
      endpointId: normalizedEndpointId
    }
  }
  const normalizedPageId = String(pageId || '').trim()
  if (normalizedPageId) {
    return {
      type: 'page',
      pageId: normalizedPageId
    }
  }
  return undefined
}

/** 从当前 Workflow 读取后端 execution 节点，只有 prepare_build_tasks 可成为 DAG 锁。 */
function workflowExecutionPhase(workflow?: WorkflowRunPayload): string | undefined {
  if (!workflow) return undefined
  const candidates = [workflow.summary.phase, workflow.state?.phase, workflow.state?.phase]
  return candidates.map((value) => String(value || '').trim()).find(Boolean)
}

type UseWorkflowConversationParams = {
  acquireSessionExecution: (
    identity: SessionIdentity,
    conversation: boolean,
    phase?: string,
    executionThreadId?: string
  ) => SessionExecutionEntry | undefined
  activeSession?: SessionIdentity
  agUiSessionsRef: MutableRefObject<Record<string, AgUiChatSession>>
  application: ApplicationConfig
  applicationLifecycle?: ApplicationLifecycle
  /** 当前会话是否因另一会话持有 DAG Planning mutation ownership 而只读。 */
  applicationMutationReadonly?: boolean
  /** 跨阶段显式发送按目标会话重算现有只读判断，不能沿用来源会话的渲染结果。 */
  mutationReadonlyForSession?: (identity: SessionIdentity) => boolean
  /** Recovery GET 后按最新 lifecycle 重算当前会话的 mutation 权限。 */
  recoveryMutationReadonlyForLifecycle?: (lifecycle: ApplicationLifecycle) => boolean
  draft: string
  draftKey: string
  selectedSkills: ChatMessageSkill[]
  selectedApiContractId?: string
  selectedEndpointId?: string
  selectedEntityId?: string
  selectedPageId?: string
  selectedPageLabel?: string
  inspectedElementContext?: InspectedElementContext
  conversationEnabled: boolean
  /** 自由输入关闭时，节点调试使用独立文案和参数并保留草稿。 */
  conversationInputDisabled?: boolean
  inputMode: ChatInputMode
  editorMode: EditorMode
  createTestSession: (target: TestPhaseSessionTarget) => Promise<SessionIdentity>
  onRollbackTestSession: (identity: SessionIdentity, source?: SessionIdentity) => Promise<void>
  createReviewSession: (target: ReviewPhaseSessionTarget) => Promise<SessionIdentity>
  createAcceptanceSession: (target: AcceptancePhaseSessionTarget) => Promise<SessionIdentity>
  ensureActiveSession: () => Promise<SessionIdentity>
  ensureDevelopmentSession: (target: ChatSessionDevelopmentTarget) => Promise<SessionIdentity>
  getSessionMessages: (sessionKey: string) => AgentChatMessage[]
  persistSession: (input: PersistSessionInput) => Promise<void>
  onApplicationLifecycleChange: (lifecycle: ApplicationLifecycle) => void
  onStartDesignStageRevision: (input: WorkflowDesignStageRevisionStart) => Promise<void>
  onStartWorkbenchPlanRevision: (
    input: WorkflowWorkbenchPlanRevisionStart
  ) => Promise<void>
  onRevisionContinuation: (handoff: WorkflowRevisionContinuationHandoff) => Promise<void>
  onEnterTestPhase: () => void
  onEnterReviewPhase: () => void
  onEnterAcceptancePhase: () => void
  onElementContextConsumed: (context: InspectedElementContext) => void
  onPreviewReady: (target: WorkflowPreviewTarget) => void
  publishAiMessage: (mode: EditorMode, content: string) => void
  releaseSessionExecution: (sessionKey: string) => void
  sessionExecutions: SessionExecutionEntry[]
  setDraftByKey: (sessionKey: string, value: string) => void
  setSelectedSkillsByKey: (sessionKey: string, value: ChatMessageSkill[]) => void
  setSessionMessages: (sessionKey: string, value: SetStateAction<AgentChatMessage[]>) => void
  updateSessionExecutionStatus: (sessionKey: string, status: SessionRunStatus) => void
  updateSessionExecutionPhase: (sessionKey: string, phase?: string) => void
}

type UseWorkflowConversationResult = {
  handlePageDevelopment: (request: import('../../../service/pageArtifacts').PageDevelopmentRequest, label: string, stage?: PageDevelopmentRuntime['stage']) => Promise<boolean>
  runtimeWorkflow?: WorkflowRunPayload
  activeWorkflow?: WorkflowRunPayload
  connectionState: ConnectionState
  lifecycleSyncError?: string
  sessionStatusReady: boolean
  sessionStatusError?: string
  workbenchRefreshConnection: WorkbenchRunRefreshConnection
  conversationRunning: boolean
  error?: string
  handleAcceptPreview: () => Promise<boolean>
  handleContinueRevisionBuild: (
    continuation: WorkflowRevisionContinuation,
    sessionIdentity: SessionIdentity
  ) => Promise<boolean>
  handleExecuteRecoveryAction: (
    recovery: ExecutionRecoveryCandidate,
    retryAdvice?: string
  ) => Promise<boolean>
  handleEndPlan: (runId?: string, identity?: SessionIdentity) => Promise<boolean>
  handleResumePlan: (
    workflowDebug?: WorkflowDebugOptions,
    authorizationAction?: string
  ) => Promise<void>
  handleRetryCodeReview: (retryAdvice?: string) => Promise<void>
  handleRetryBuildTask: (messageId: number, taskId?: string) => Promise<void>
  handleRepairBuildTask: (messageId: number, ...args: Parameters<RepairTaskAction>) => ReturnType<RepairTaskAction>
  handleSend: (
    workflowDebug?: WorkflowDebugOptions,
    confirmScopeBeforeExecution?: boolean
  ) => Promise<void>
  handleStartDetailConfirmation: (
    selectedPageId: string,
    pageLabel: string,
    _hasDetailPlan?: boolean,
    templateParams?: {
      templateId?: string
      templateName?: string
      templateSourcePath?: string
    },
    reuseCurrentSession?: boolean
  ) => Promise<boolean>
  handleStartEndpointDevelopment: (target: {
    apiContractId?: string
    endpointId: string
    endpointLabel: string
    hasDetailPlan?: boolean
    reuseCurrentSession?: boolean
  }) => Promise<boolean>
  handleStartEntityDetailConfirmation: (target: {
    entityId: string
    entityLabel: string
    hasDetailPlan?: boolean
  }) => Promise<boolean>
  handleStartApplicationTesting: () => Promise<boolean>
  handleSubmitClarification: (
    workflow: WorkflowRunPayload,
    answers: ClarificationAnswers,
    options?: ClarificationSubmissionOptions
  ) => Promise<boolean>
  loading: boolean
  planEnded: boolean
  endingPlan: boolean
  phaseExecution?: SessionExecutionEntry
  sessionExecutionLocked: boolean
  sessionRunStates: Record<string, SessionRunStatus>
  stopping: boolean
  workspaceBusy: boolean
  recoveryRunning: boolean
  recoveryError?: string
  refreshExecutionRecoveryLifecycle: (fresh?: boolean) => Promise<boolean>
  retryCurrentRecovery: (retryAdvice?: string) => Promise<boolean>
}

/** 从 Workflow 快照中读取最近一次页面选择，作为确认继续时的兜底上下文。 */
function workflowSelectedPageId(workflow: WorkflowRunPayload): string | undefined {
  const stateValue = workflow.state?.selectedPageId
  const resultValue = workflow.state?.selectedPageId
  const statePageId = typeof stateValue === 'string' ? stateValue.trim() : ''
  const resultPageId = typeof resultValue === 'string' ? resultValue.trim() : ''
  return statePageId || resultPageId || undefined
}

/** 从确认卡提交的答案中提取 Build DAG 结构化动作，避免落回普通问题文本协议。 */
function buildTaskPlanConfirmationAction(
  answers: ClarificationAnswers
): WorkflowBuildTaskPlanConfirmation | undefined {
  const value = answers.build_task_plan_confirmation
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const action = String((value as Record<string, unknown>).action || '')
  if (!['confirm', 'abandon', 'regenerate'].includes(action)) return undefined
  const planningRunId = String((value as Record<string, unknown>).planningRunId || '').trim()
  const draftDigest = String((value as Record<string, unknown>).draftDigest || '').trim()
  return {
    mode: 'build_task_plan_confirmation',
    action: action as WorkflowBuildTaskPlanConfirmation['action'],
    ...(planningRunId ? { planningRunId } : {}),
    ...(draftDigest ? { draftDigest } : {})
  }
}

/** 为 Build DAG 结构化动作生成可追踪的用户消息，不把动作语义编码进自然语言。 */
function buildTaskPlanConfirmationMessage(
  action: WorkflowBuildTaskPlanConfirmation['action']
): string {
  const messages: Record<WorkflowBuildTaskPlanConfirmation['action'], string> = {
    confirm: '已确认任务计划，请开始执行。',
    abandon: '放弃当前待确认计划。',
    regenerate: '放弃当前待确认计划，并重新生成任务计划。'
  }
  return messages[action]
}

type ClarificationSubmissionOptions = {
  onExecutionStarted?: () => void
  sessionIdentity?: SessionIdentity
}

/** 从开发完成确认载荷读取测试目标，确保刷新后仍能生成一致的用户消息。 */
function testPhaseConfirmationTarget(workflow: WorkflowRunPayload): WorkflowTestTarget | undefined {
  const clarification = workflowClarification(workflow)
  const candidates = [
    clarification?.testTarget,
    workflow.summary?.testTarget,
    workflow.state?.testTarget,
    workflow.state?.testTarget
  ]
  return candidates.find((value): value is WorkflowTestTarget =>
    Boolean(
      value &&
        typeof value === 'object' &&
        !Array.isArray(value) &&
        String((value as Record<string, unknown>).label || '').trim()
    )
  )
}

/** 将测试目标转换为用户可追踪的阶段进入消息。 */
function testPhaseConfirmationMessage(workflow: WorkflowRunPayload): string {
  const target = testPhaseConfirmationTarget(workflow)
  if (!target) return '开始测试应用：当前应用'
  const typeLabels: Record<string, string> = {
    page: '页面',
    endpoint: '接口',
    data_source: '数据源',
    application: '应用'
  }
  return `开始测试${typeLabels[target.type] || '目标'}：${target.label}`
}

/** 从 Workflow 快照中读取最近一次实体选择，作为实体设计确认继续时的兜底上下文。 */
function workflowSelectedEntityId(workflow: WorkflowRunPayload): string | undefined {
  const stateValue = workflow.state?.selectedEntityId ?? workflow.state?.selected_entity_id
  const resultValue = workflow.state?.selectedEntityId ?? workflow.state?.selected_entity_id
  const stateEntityId = typeof stateValue === 'string' ? stateValue.trim() : ''
  const resultEntityId = typeof resultValue === 'string' ? resultValue.trim() : ''
  return stateEntityId || resultEntityId || undefined
}

/** 从 Workflow 快照中恢复 endpoint 构建范围，供详情确认后的继续执行使用。 */
function workflowEndpointExecutionScope(
  workflow: WorkflowRunPayload
): WorkflowBuildExecutionScope | undefined {
  const stateApiContractId =
    workflow.state?.selected_api_contract_id || workflow.state?.selectedApiContractId
  const resultApiContractId =
    workflow.state?.selected_api_contract_id || workflow.state?.selectedApiContractId
  const stateEndpointId = workflow.state?.selected_endpoint_id || workflow.state?.selectedEndpointId
  const resultEndpointId =
    workflow.state?.selected_endpoint_id || workflow.state?.selectedEndpointId
  const apiContractId = String(stateApiContractId || resultApiContractId || '').trim()
  const endpointId = String(stateEndpointId || resultEndpointId || '').trim()
  return apiContractId && endpointId
    ? { type: 'endpoint', targetId: endpointId, apiContractId }
    : undefined
}

/** 优先恢复 Workflow 中的 endpoint 目标，再使用当前 API 会话补齐 handoff 上下文。 */
function endpointExecutionScopeForWorkflow(
  workflow: WorkflowRunPayload,
  selectedApiContractId?: string,
  selectedEndpointId?: string
): WorkflowBuildExecutionScope | undefined {
  const workflowScope = workflowEndpointExecutionScope(workflow)
  if (workflowScope) return workflowScope
  const apiContractId = String(selectedApiContractId || '').trim()
  const endpointId = String(selectedEndpointId || '').trim()
  return apiContractId && endpointId
    ? { type: 'endpoint', targetId: endpointId, apiContractId }
    : undefined
}

/** 读取当前工作流的结构化澄清模式，兼容流式快照和最终结果。 */
function workflowClarificationMode(workflow: WorkflowRunPayload): string {
  return String(workflowClarification(workflow)?.mode || '')
}

/** 将用户在调试面板明确选择的构建范围投影为请求字段，优先于会话默认目标。 */
function workflowFieldsFromBuildScope(scope?: WorkflowBuildExecutionScope): {
  selectedPageId?: string
  selectedApiContractId?: string
  selectedEndpointId?: string
  detailTargetType?: 'page' | 'endpoint'
} {
  if (!scope) return {}
  if (scope.type === 'page') {
    return {
      selectedPageId: String(scope.targetId || '').trim(),
      selectedApiContractId: '',
      selectedEndpointId: '',
      detailTargetType: 'page'
    }
  }
  if (scope.type === 'endpoint') {
    return {
      selectedPageId: '',
      selectedApiContractId: String(scope.apiContractId || '').trim(),
      selectedEndpointId: String(scope.targetId || '').trim(),
      detailTargetType: 'endpoint'
    }
  }
  return {
    selectedPageId: '',
    selectedApiContractId: '',
    selectedEndpointId: ''
  }
}

/** 判断用户是否在 二次修改范围确认卡上明确选择了确认。 */
function codingScopeApproved(answers: ClarificationAnswers): boolean {
  return confirmationAnswerApproved(answers, 'coding_scope_confirmation')
}

/** 判断用户是否确认按已展示的需求和代码范围执行实现修改。 */
function implementationFixConfirmationApproved(answers: ClarificationAnswers): boolean {
  return confirmationAnswerApproved(answers, 'implementation_fix_confirmation')
}

/** 解析通用 yes/no 确认答案，兼容结构化单选和字符串答案。 */
function confirmationAnswerApproved(
  answers: ClarificationAnswers,
  key: 'coding_scope_confirmation' | 'implementation_fix_confirmation'
): boolean {
  const answer = answers[key]
  if (typeof answer === 'string') {
    return ['是', 'yes', 'approved', 'approve', '同意', '确认', '批准'].includes(
      answer.trim().toLowerCase()
    )
  }
  if (!answer || Array.isArray(answer) || typeof answer !== 'object' || !('selected' in answer)) {
    return false
  }
  const selected = Array.isArray(answer.selected) ? answer.selected : [answer.selected]
  return selected.some((item) =>
    ['是', 'yes', 'approved', 'approve', '同意', '确认', '批准'].includes(
      String(item).trim().toLowerCase()
    )
  )
}

/** 读取当前 impact 卡以及用户对该卡的一次性决定。 */
function revisionImpactSubmission(
  workflow: WorkflowRunPayload,
  answers: ClarificationAnswers
): { impact: WorkflowRevisionImpact; decision: 'approved' | 'rejected' } | undefined {
  const rawImpact =
    (workflowClarification(workflow) as Record<string, unknown> | undefined)?.revisionImpact ||
    workflow.summary.revisionImpact ||
    workflow.state?.revision_impact
  const decision = answers.revision_impact_confirmation
  if (!rawImpact || typeof rawImpact !== 'object') return undefined
  if (decision !== 'approved' && decision !== 'rejected') return undefined
  return { impact: rawImpact as WorkflowRevisionImpact, decision }
}

/** 从专用草稿卡读取已经绑定 change/lifecycle/hash 的当前结构化动作。 */
function revisionDraftInteractionSubmission(
  answers: ClarificationAnswers
): WorkflowRevisionDraftInteraction | undefined {
  const value = answers.revision_draft_interaction
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const interaction = value as Partial<WorkflowRevisionDraftInteraction>
  if (
    !interaction.changeId ||
    !interaction.interactionId ||
    !interaction.artifactKey ||
    !interaction.draftSha256 ||
    !interaction.basedOnLifecycleRevision ||
    !['confirm', 'save', 'revise', 'discard'].includes(String(interaction.action))
  ) {
    return undefined
  }
  return interaction as WorkflowRevisionDraftInteraction
}

/** 把 TechnicalPlan 原生确认卡转换为 planning Graph 的结构化恢复动作。 */
export function technicalPlanConfirmationSubmission(
  workflow: WorkflowRunPayload,
  answers: ClarificationAnswers,
  request: string
): ApplicationPlanningInteraction | undefined {
  // TechnicalPlan 的 gateId/artifactRevision 只存在服务端原生 interrupt 中；
  // clarification 只是展示文案，不能作为恢复信封的唯一来源。
  const interrupt = [workflow.state]
    .map((source) => source?.application_planning_interrupt)
    .find((value) => value && typeof value === 'object' && !Array.isArray(value)) as
    | Record<string, unknown>
    | undefined
  const clarification = (interrupt?.clarification || workflowClarification(workflow)) as
    | Record<string, unknown>
    | undefined
  if (clarification?.mode !== 'technical_plan_confirmation') return undefined
  const gateId = String(interrupt?.gateId || '').trim()
  const artifactRevision = String(interrupt?.artifactRevision || '').trim()
  if (!gateId || !artifactRevision) return undefined
  const value = answers.technical_plan_confirmation
  const selected =
    typeof value === 'string'
      ? value.trim().toLowerCase()
      : value && typeof value === 'object' && !Array.isArray(value) && 'selected' in value
        ? String((value as { selected?: unknown }).selected || '')
            .trim()
            .toLowerCase()
        : ''
  const action = [
    'confirm',
    '确认',
    'yes',
    '是',
    '正确',
    '正确，继续',
    '正确,继续',
    '继续',
    '确认当前版本'
  ].includes(selected)
    ? 'confirm'
    : 'revise'
  return {
    gateId,
    artifact: 'technical_plan',
    artifactRevision,
    action,
    request: request.trim() || (action === 'confirm' ? '确认当前 TechnicalPlan。' : '')
  }
}

/** 为草稿结构化动作生成历史消息，实际执行语义仍只来自 revisionInteraction。 */
function revisionDraftInteractionMessage(
  action: WorkflowRevisionDraftInteraction['action']
): string {
  return {
    revise: '已提交草稿修改意见，请重新生成当前草稿。',
    confirm: '确认当前正式产物版本，并继续收口受影响产物。',
    discard: '放弃当前未确认草稿，已经确认的计划保持不变。'
  }[action]
}

/** 从 二次修改确认卡读取用户批准的具体路径。 */
function codingRequestedPaths(workflow: WorkflowRunPayload): string[] {
  const clarification = workflowClarification(workflow)
  const value = clarification?.requestedPaths
  return Array.isArray(value)
    ? value
        .map((item) => String(item).trim())
        .filter(Boolean)
        .slice(0, 100)
    : []
}

export function useWorkflowConversation({
  acquireSessionExecution,
  activeSession,
  agUiSessionsRef,
  application,
  applicationLifecycle,
  applicationMutationReadonly = false,
  mutationReadonlyForSession,
  recoveryMutationReadonlyForLifecycle,
  draft,
  draftKey,
  selectedSkills,
  selectedApiContractId,
  selectedEndpointId,
  selectedEntityId,
  selectedPageId,
  selectedPageLabel,
  inspectedElementContext,
  conversationEnabled,
  conversationInputDisabled = false,
  inputMode,
  editorMode,
  createTestSession,
  onRollbackTestSession,
  createReviewSession,
  createAcceptanceSession,
  ensureActiveSession,
  ensureDevelopmentSession,
  getSessionMessages,
  persistSession,
  onApplicationLifecycleChange,
  onStartDesignStageRevision,
  onStartWorkbenchPlanRevision,
  onRevisionContinuation,
  onEnterTestPhase,
  onEnterReviewPhase,
  onEnterAcceptancePhase,
  onElementContextConsumed,
  onPreviewReady,
  publishAiMessage,
  releaseSessionExecution,
  sessionExecutions,
  setDraftByKey,
  setSelectedSkillsByKey,
  setSessionMessages,
  updateSessionExecutionPhase,
  updateSessionExecutionStatus
}: UseWorkflowConversationParams): UseWorkflowConversationResult {
  const stopRequestedRef = useRef<Record<string, boolean>>({})
  const notifiedPreviewTargetsRef = useRef<Set<string>>(new Set())
  // 测试阶段切换会先异步创建新会话，用 runId 防止按钮连点创建多个空白测试会话。
  const testPhaseTransitionRunIdsRef = useRef<Set<string>>(new Set())
  // 审查阶段切换同样需要先创建新会话，用 runId 防止确认卡重复提交。
  const reviewPhaseTransitionRunIdsRef = useRef<Set<string>>(new Set())
  // 验收阶段切换需要跨 thread 原子接管执行，用 runId 防止确认卡重复创建会话。
  const acceptancePhaseTransitionRunIdsRef = useRef<Set<string>>(new Set())
  // 一键修复在当前审查会话中恢复，用独立 runId 集合阻止确认卡连续提交。
  const codeReviewRepairRunIdsRef = useRef<Set<string>>(new Set())
  const [runStates, setRunStates] = useState<Record<string, SessionRunEntry>>({})
  const [errors, setErrors] = useState<Record<string, string | undefined>>({})
  const [liveWorkflows, setLiveWorkflows] = useState<Record<string, WorkflowRunPayload>>({})
  const [recoveringSourceRunId, setRecoveringSourceRunId] = useState<string>()
  const recoveryRetryRequestRef = useRef(false)
  const pendingWorkflowInputsRef = useRef<Record<string, PendingWorkflowInput>>({})
  const mutationReadonlyForSessionRef = useRef(mutationReadonlyForSession)
  mutationReadonlyForSessionRef.current = mutationReadonlyForSession
  const activeInputRef = useRef({ key: activeSession?.key || draftKey, draft })
  const activeSessionRef = useRef(activeSession)
  activeSessionRef.current = activeSession
  activeInputRef.current = { key: activeSession?.key || draftKey, draft }
  const [recoveryErrors, setRecoveryErrors] = useState<Record<string, string | undefined>>({})
  const recoveryReadErrorsRef = useRef<Record<string, string>>({})
  const [connectionState, setConnectionState] = useState<ConnectionState>(() =>
    initialConnectionState(Boolean(applicationLifecycle))
  )
  const [lifecycleSyncError, setLifecycleSyncError] = useState<string>()
  const sessionStatus = useSessionStatusReadiness(activeSession?.key)
  const sessionStatusRef = useRef(sessionStatus)
  sessionStatusRef.current = sessionStatus
  const lifecycleReadInFlightRef = useRef<{ generation: number; sessionKey: string }>()
  const connectionRequestGenerationRef = useRef(0)
  const applicationLifecycleRef = useRef(applicationLifecycle)
  const connectionStateRef = useRef(connectionState)
  const planControlRequestRef = useRef<PlanControlRequestGuard>()
  const endingPlanRef = useRef(false)
  const [endingPlan, setEndingPlan] = useState(false)
  const runFinalizationRef = useRef<Record<string, { promise: Promise<void>; resolve: () => void }>>({})
  const activePlanControlContextRef = useRef<ActivePlanControlContext>()
  applicationLifecycleRef.current = applicationLifecycle
  connectionStateRef.current = connectionState

  // 离开查询所属会话时废弃请求代次，并为新会话重新建立连接展示，避免残留重连中。
  useEffect(() => {
    const generation = ++connectionRequestGenerationRef.current
    const next = { ...initialConnectionState(Boolean(applicationLifecycleRef.current)), requestGeneration: generation }
    connectionStateRef.current = next
    setConnectionState(next)
    setLifecycleSyncError(undefined)
    return () => { ++connectionRequestGenerationRef.current }
  }, [application.id, application.workspaceRoot, activeSession?.key, draftKey])

  const workbenchRefreshConnection: WorkbenchRunRefreshConnection = {
    scopeKey: activeSession?.key,
    /** 新查询已经开始时，旧轮询不能回写生命周期或连接结果。 */
    isCurrentRequest: (generation) => generation === connectionRequestGenerationRef.current,
    /** 后台轮询只预留统一请求代次，不切换 connecting 状态以免每三秒闪动。 */
    start: () => {
      const generation = ++connectionRequestGenerationRef.current
      connectionStateRef.current = { ...connectionStateRef.current, requestGeneration: generation }
      setConnectionState((current) => ({ ...current, requestGeneration: generation }))
      return generation
    },
    /** 仅最新通信结果影响连接维度；执行状态仍由原生命周期合并逻辑决定。 */
    settle: (generation, error) => {
      /** 沿用现有代次校验，迟到的轮询结果不能覆盖更新后的连接。 */
      const update = (current: ConnectionState): ConnectionState => !isBackendTransportError(error)
        ? completeConnectionRequest(current, generation)
        : failConnectionRequest(current, generation, backendRequestErrorMessage(error, '任务状态读取失败。'))
      connectionStateRef.current = update(connectionStateRef.current)
      setConnectionState(update)
    }
  }

  // 任一成功到达的 Backend lifecycle 都能恢复连接维度，但不会改写 Recovery projection。
  useEffect(() => {
    if (!applicationLifecycle) return
    setLifecycleSyncError(undefined)
    setConnectionState((current) =>
      completeConnectionRequest(current, current.requestGeneration)
    )
  }, [applicationLifecycle])
  // 记录已由 Backend 确认结束的会话，避免生命周期回传时序短暂阻塞自由输入。
  const [endedPlanSessionKeys, setEndedPlanSessionKeys] = useState<Record<string, boolean>>({})

  const phaseExecution = activeSession
    ? sessionExecutions.find((entry) => entry.identity.key === activeSession.key)
    : undefined
  const matchingActiveSession = activeSession
  const activeSessionOwnsExecution = isSessionExecutionOwner(phaseExecution, matchingActiveSession)
  // 持有者始终沿用原有运行、调试和停止控制；局部状态短暂缺失时从中央登记恢复。
  const activeRun = matchingActiveSession
    ? runStates[matchingActiveSession.key] ||
      (activeSessionOwnsExecution && phaseExecution
        ? {
            identity: phaseExecution.identity,
            status: phaseExecution.status,
            conversation: phaseExecution.conversation
          }
        : undefined)
    : undefined
  const activeRuntimeKey = activeRun?.identity.key || matchingActiveSession?.key
  const recoveryError = activeSession ? recoveryErrors[activeSession.key] : undefined
  const loading = Boolean(activeRun)
  const stopping = activeRun?.status === 'stopping'
  const conversationRunning = Boolean(activeRun?.conversation)
  const error = activeRuntimeKey ? errors[activeRuntimeKey] : undefined
  /** 恢复请求的临时错误只归属发起请求的会话，迟到结果不能污染当前会话。 */
  const setRecoveryErrorForSession = (sessionKey: string, message?: string): void => {
    setRecoveryErrors((current) => ({ ...current, [sessionKey]: message }))
  }
  const activeWorkflow = activeRuntimeKey
    ? activeRun
      ? liveWorkflows[activeRuntimeKey]
      : (liveWorkflows[activeRuntimeKey] ?? latestWorkflow(getSessionMessages(activeRuntimeKey)))
    : undefined
  // 结束控制的成功回执属于当前会话消息，即使本地生命周期快照晚到也必须立即恢复输入。
  const planEnded = Boolean(
    endedPlanSessionKeys[activeRuntimeKey || draftKey] ||
    workflowExecutionEnded(activeWorkflow)
  )
  // 正常完成回执只清理本会话兜底请求错误；业务失败、连接错误和其它会话不受影响。
  useEffect(() => {
    if (!activeRuntimeKey || activeWorkflow?.summary.status !== 'completed') return
    // 新执行仍被 lifecycle 持有时，旧消息的 completed 不能替它清除兜底错误。
    if (Object.values(applicationLifecycle?.activeExecutions || {}).some((execution) =>
      execution.ownerSessionId === activeSession?.sessionId && execution.status !== 'completed')) return
    setRecoveryErrors((current) => current[activeRuntimeKey] === NO_RECOVERY_ENTRY_ERROR
      ? { ...current, [activeRuntimeKey]: undefined } : current)
  }, [activeRuntimeKey, activeWorkflow, recoveryError, applicationLifecycle, activeSession?.sessionId])
  activePlanControlContextRef.current = {
    identity: activeSession,
    targetRunId:
      ownedAcceptanceExecution(applicationLifecycle, activeSession)?.runId ??
      planControlTargetFromWorkflow(activeWorkflow, selectedPageId)
  }
  // DAG Planning ownership 已在面板层按 lifecycle + 本地登记派生；hook 只消费该投影，
  // 不再用当前 phase 的局部 execution 反推其它阶段是否可以写入。
  const sessionExecutionLocked = applicationMutationReadonly
  const workspaceBusy = sessionExecutionLocked

  /** Recovery mutation 仅用最新 lifecycle 重算权限，缺少快照时保持只读。 */
  const recoveryMutationReadonly = (lifecycle?: ApplicationLifecycle): boolean =>
    !lifecycle || (recoveryMutationReadonlyForLifecycle?.(lifecycle) ?? workspaceBusy)

  /** 只提交 Backend 签发的当前恢复动作，缺少 action identity 时保持 fail closed。 */
  const handleExecuteRecoveryAction = async (
    recovery: ExecutionRecoveryCandidate,
    retryAdvice?: string
  ): Promise<boolean> => {
    const latestRecovery = executionRecoveryForSession(
      applicationLifecycleRef.current,
      activeSession?.sessionId
    )
    const requestedActionId = recovery.recoveryActionPlan.primaryAction?.actionId
    const latestActionId = latestRecovery?.recoveryActionPlan.primaryAction?.actionId
    if (
      !latestRecovery ||
      latestRecovery.recoveryActionPlan.incidentId !== recovery.recoveryActionPlan.incidentId ||
      latestActionId !== requestedActionId
    ) {
      if (activeSession) {
        setRecoveryErrorForSession(activeSession.key, '当前恢复操作已更新，请使用最新的恢复状态。')
      }
      return false
    }
    recovery = latestRecovery
    const actionPlan = latestRecovery.recoveryActionPlan
    const primaryAction = actionPlan.primaryAction
    if (
      !activeSession ||
      activeSession.sessionId !== recovery.ownerSessionId ||
      connectionStateRef.current.status !== 'healthy' ||
      loading ||
      recoveryMutationReadonly(applicationLifecycleRef.current) ||
      recoveringSourceRunId === recovery.sourceRunId ||
      actionPlan.status !== 'recoverable' ||
      !primaryAction
    ) {
      return false
    }
    const sessionIdentity = activeSession
    setRecoveringSourceRunId(recovery.sourceRunId)
    setRecoveryErrorForSession(sessionIdentity.key)
    try {
      return await sendWorkflowMessage(primaryAction?.label || '重试', {
        executionRecovery: {
          action: 'execute',
          incidentId: actionPlan.incidentId,
          actionId: primaryAction.actionId,
          ...(retryAdvice?.trim() ? { retryAdvice: retryAdvice.trim() } : {})
        },
        executionThreadId: recovery.threadId,
        sessionIdentity,
        titleFrom: primaryAction?.label || '重试',
        conversation: false
      })
    } finally {
      await refreshExecutionRecoveryLifecycle()
      setRecoveringSourceRunId(undefined)
    }
  }

  const sessionRunStates = sessionExecutions.reduce<Record<string, SessionRunStatus>>(
    (states, entry) => {
      if (
        entry.identity.workspaceRoot === application.workspaceRoot &&
        entry.identity.editorMode === editorMode
      ) {
        states[entry.identity.sessionId] = entry.status
      }
      return states
    },
    {}
  )

  /** 首次发送时创建阶段会话；简单模式补充输入优先复用当前会话和 thread。 */
  const handleSend = async (
    workflowDebug?: WorkflowDebugOptions,
    confirmScopeBeforeExecution?: boolean
  ): Promise<void> => {
    if (conversationInputDisabled && !workflowDebug?.enabled) return
    // 重入时即使本地流登记为空，Backend 仍运行也不能再次启动当前会话。
    if (workbenchExecutionRunning(ownedWorkbenchExecution(applicationLifecycleRef.current, activeSession))) return
    // 已有上下文的调试先解析业务 Graph；结束后新建 Run，暂停后仍走原执行续接。
    if (workflowDebug?.enabled && workflowDebug.resumeFrom && activeWorkflow) {
      await handleResumePlan(workflowDebug)
      return
    }
    const message = (conversationInputDisabled ? '' : draft.trim()) || workflowDebugMessage(workflowDebug)
    if (!message || loading || workspaceBusy) return
    const pendingKey = activeSession?.key || draftKey
    const pending = pendingWorkflowInputsRef.current[pendingKey]
    if (!workflowDebug?.enabled && pending?.restored && message === pending.draft) {
      if (applicationMutationReadonly) return
      // 再次发送前重新校准，覆盖恢复输入之后才落盘的原请求，并丢弃读取期间切换的输入。
      if (!(await refreshExecutionRecoveryLifecycle()) || activeInputRef.current.key !== pendingKey ||
        activeInputRef.current.draft.trim() !== pending.draft || recoveryMutationReadonly(applicationLifecycleRef.current)) return
      if (!activeSession || !canRestorePendingWorkflowInput(pending, activeSession, applicationLifecycleRef.current)) {
        delete pendingWorkflowInputsRef.current[pendingKey]
        setRecoveryErrorForSession(pendingKey, '当前会话已有新的执行事实，请查看当前任务，原请求不会重复发送。')
        return
      }
      delete pendingWorkflowInputsRef.current[pendingKey]
      await pending.submit()
      return
    }
    const sessionIdentity =
      isConversationWorkflow(activeWorkflow) && activeSession
        ? matchingActiveSession
        : await ensureActiveSession()
    const conversation = shouldUseConversation(
      conversationEnabled,
      activeWorkflow,
      workflowDebug,
      inputMode
    )
    const pendingConversationClarification = conversation && activeWorkflow
      ? workflowClarification(activeWorkflow)
      : undefined
    if (activeWorkflow && pendingConversationClarification?.mode === 'coding_clarification') {
      // 回答只补充当前任务，不将此时界面的选择和范围开关带回原任务。
      await sendWorkflowMessage(message, {
        ...codingClarificationOptions(activeWorkflow, message),
        sessionIdentity,
        clearDraft: true,
        titleFrom: workflowOriginalRequest(activeWorkflow)
      })
      return
    }
    const canAppendToPendingConversation = Boolean(
      activeWorkflow?.summary.status === 'requires_user_input' &&
        pendingConversationClarification &&
        ['direct_modification_clarification', 'implementation_fix_confirmation'].includes(
          String(pendingConversationClarification.mode || '')
        )
    )
    const elementContext = conversation && !modificationArtifact(sessionIdentity) ? inspectedElementContext : undefined
    const requestMessage = conversation
      ? appendElementContextToConversationPrompt(message, elementContext)
      : message
    const sent = await sendWorkflowMessage(requestMessage, {
      clearDraft: !conversationInputDisabled,
      detailTargetType: selectedEntityId
        ? 'entity'
        : selectedApiContractId && selectedEndpointId
          ? 'endpoint'
          : undefined,
      selectedEntityId,
      selectedApiContractId,
      selectedEndpointId,
      buildExecutionScope:
        selectedApiContractId && selectedEndpointId
          ? {
              type: 'endpoint',
              targetId: selectedEndpointId,
              apiContractId: selectedApiContractId
            }
          : undefined,
      selectedSkills: conversationInputDisabled ? undefined : selectedSkills,
      selectedPageId:
        selectedEntityId || (selectedApiContractId && selectedEndpointId) ? '' : selectedPageId,
      sessionIdentity,
      titleFrom: message,
      workflowDebug,
      conversation,
      ...(canAppendToPendingConversation
        ? { originalRequest: workflowOriginalRequest(activeWorkflow as WorkflowRunPayload) }
        : {}),
      conversationConfirmScopeBeforeExecution:
        confirmScopeBeforeExecution ??
        (pendingConversationClarification?.confirmScopeBeforeExecution === true),
      conversationElementContext: elementContext
    })
    if (sent && elementContext) {
      onElementContextConsumed(elementContext)
    }
  }

  /** 在开发会话消费 TechnicalPlan continuation，由后端确定目标分析或具体开发入口。 */
  const handleContinueRevisionBuild = async (
    continuation: WorkflowRevisionContinuation,
    sessionIdentity: SessionIdentity
  ): Promise<boolean> => {
    // 在写入用户消息前统一拦住 Runtime、重入恢复与重试的重复请求。
    return continueRevisionOnce({
      workspace: sessionIdentity.workspaceRoot,
      applicationId: application.id,
      continuation,
      developmentThreadId: sessionIdentity.threadId,
      submit: async () => {
        let accepted = false
        const completed = await sendWorkflowMessage('技术规划已确认，正在衔接本次修改的开发流程。', {
          workflowAction: 'continue_revision_build',
          revisionContinuation: { changeId: continuation.changeId, planningThreadId: continuation.planningThreadId },
          sessionIdentity,
          titleFrom: '技术规划修改 · 继续开发',
          onExecutionStarted: () => { accepted = true },
          conversation: false
        })
        // 已登记执行后的失败由 Recovery 接管，不能恢复一次性凭据的重试资格。
        return accepted || completed
      }
    })
  }

  /** 重新读取当前 Execution Recovery Incident，避免 stale action 继续占据控制面。 */
  const refreshExecutionRecoveryLifecycle = async (fresh = false): Promise<boolean> => {
    const requestGeneration = ++connectionRequestGenerationRef.current
    const sessionKey = activeInputRef.current.key
    const resultSession = activeSessionRef.current
    lifecycleReadInFlightRef.current = { generation: requestGeneration, sessionKey }
    const acceptanceExecution = ownedAcceptanceExecution(applicationLifecycleRef.current, resultSession)
    /** 查询只允许回写发起时的会话和当前代次，切换会话后丢弃迟到结果。 */
    const isCurrent = (): boolean => requestGeneration === connectionRequestGenerationRef.current &&
      sessionKey === activeInputRef.current.key
    setConnectionState((current) => beginConnectionRequest(current, requestGeneration))
    try {
      const lifecycle = await getApplicationLifecycle(
        application,
        undefined,
        resultSession
          ? { ...resultSession, threadId: acceptanceExecution?.threadId ?? resultSession.threadId, fresh }
          : fresh ? { fresh } : undefined
      )
      if (!isCurrent()) return false
      setLifecycleSyncError(undefined)
      applicationLifecycleRef.current = lifecycle
      onApplicationLifecycleChange(lifecycle)
      const serverWorkflow = readWorkflowPayload(lifecycle.extensions.sessionWorkflow)
      if (serverWorkflow && resultSession && !runFinalizationRef.current[sessionKey]) {
        setLiveWorkflows((current) => ({ ...current, [sessionKey]: serverWorkflow }))
      }
      connectionStateRef.current = completeConnectionRequest(
        connectionStateRef.current,
        requestGeneration
      )
      setConnectionState((current) => completeConnectionRequest(current, requestGeneration))
      if (resultSession && !runFinalizationRef.current[sessionKey]) {
        const currentMessages = getSessionMessages(sessionKey)
        const restored = mergeWorkbenchResult(currentMessages, lifecycle, resultSession)
        if (restored !== currentMessages) {
          setSessionMessages(sessionKey, restored)
          try {
            await persistSession({ editorMode: resultSession.editorMode, messages: restored,
              sessionId: resultSession.sessionId, threadId: resultSession.threadId })
          } catch {
            // 恢复结果已用于当前展示，历史保存失败静默处理，不能误判为状态读取失败。
          }
          if (!isCurrent()) return false
          setErrors((current) => ({ ...current, [sessionKey]: undefined }))
          setRecoveryErrorForSession(sessionKey)
        }
      }
      const projectionError = executionRecoveryReadError(lifecycle)
      if (projectionError) {
        sessionStatus.settle(projectionError)
        if (resultSession) {
          recoveryReadErrorsRef.current[sessionKey] = projectionError
          setRecoveryErrorForSession(sessionKey, projectionError)
        }
        return false
      }
      sessionStatus.settle()
      // 读取恢复正常即撤下本次会话的旧读取错误，不依赖聊天输出变化，也不清除其他操作失败。
      const previousReadError = recoveryReadErrorsRef.current[sessionKey]
      if (previousReadError) {
        setRecoveryErrors((current) => current[sessionKey] === previousReadError
          ? { ...current, [sessionKey]: undefined } : current)
        delete recoveryReadErrorsRef.current[sessionKey]
      }
      return true
    } catch (error) {
      if (!isCurrent()) return false
      sessionStatus.settle(backendRequestErrorMessage(error, '暂时无法同步当前会话状态。'))
      // 已知业务、超时及本地处理失败沿独立同步入口展示，不能覆盖为 Backend 断线。
      if (!isBackendTransportError(error)) {
        connectionStateRef.current = completeConnectionRequest(connectionStateRef.current, requestGeneration)
        setConnectionState(connectionStateRef.current)
        setLifecycleSyncError(backendRequestErrorMessage(error, '暂时无法同步任务状态。'))
        return false
      }
      setConnectionState((current) =>
        failConnectionRequest(
          current,
          requestGeneration,
          error instanceof Error ? error.message : 'Backend 暂时不可用，无法同步最新状态。'
        )
      )
      return false
    } finally {
      if (lifecycleReadInFlightRef.current?.generation === requestGeneration) {
        lifecycleReadInFlightRef.current = undefined
      }
    }
  }

  const acceptanceCheckpointThreadId = ownedAcceptanceExecution(applicationLifecycle, activeSession)?.threadId
  // 冷启动先收口连接；生命周期稍后给出验收执行线程时，补读该线程的当前快照。
  useEffect(() => {
    // 会话列表尚未读完时复用入口 lifecycle；选中真实会话后再按 owner/thread 恢复。
    if (!activeSessionRef.current && applicationLifecycleRef.current) return
    if (application.workspaceRoot) void refreshExecutionRecoveryLifecycle()
  }, [application.id, application.workspaceRoot, activeSession?.key, draftKey, acceptanceCheckpointThreadId])

  const resultRecoveryExecutionRef = useRef<{ key: string; runId?: string }>()
  useEffect(() => {
    const identity = activeSessionRef.current
    if (!identity || identity.workbenchPhase !== 'development') return
    const execution = Object.values(applicationLifecycle?.activeExecutions || {}).find((item) =>
      item.ownerSessionId === identity.sessionId && item.threadId === identity.threadId &&
      item.phase === 'api_design_readiness_gate')
    const previous = resultRecoveryExecutionRef.current
    resultRecoveryExecutionRef.current = { key: identity.key, runId: execution?.runId }
    // 断流时后台可能尚在运行；既有只读轮询确认该 Run 收口后，再读取最终选择结果。
    if (previous?.key === identity.key && previous.runId && !execution &&
      !runFinalizationRef.current[identity.key]) void refreshExecutionRecoveryLifecycle(true)
  }, [applicationLifecycle, activeSession?.key])

  /** 单次点击先刷新 durable truth，再执行 Backend 当前允许的恢复或重新判断失败。 */
  const retryCurrentRecovery = async (retryAdvice?: string): Promise<boolean> => {
    if (recoveryRetryRequestRef.current || loading || recoveringSourceRunId) {
      return false
    }
    recoveryRetryRequestRef.current = true
    setRecoveringSourceRunId('refreshing')
    const recoverySessionKey = activeSession?.key
    if (recoverySessionKey) setRecoveryErrorForSession(recoverySessionKey)
    try {
      if (!(await refreshExecutionRecoveryLifecycle())) return false
      if (recoverySessionKey && activeInputRef.current.key !== recoverySessionKey) return false
      const recovery = executionRecoveryForSession(
        applicationLifecycleRef.current,
        activeSession?.sessionId
      )
      if (!recovery || !activeSession || activeSession.sessionId !== recovery.ownerSessionId) {
        const pending = recoverySessionKey ? pendingWorkflowInputsRef.current[recoverySessionKey] : undefined
        if (pending && activeSession) {
          if (canRestorePendingWorkflowInput(pending, activeSession, applicationLifecycleRef.current)) {
            const currentDraft = activeInputRef.current.draft.trim()
            if (currentDraft && currentDraft !== pending.draft) {
              setRecoveryErrorForSession(activeSession.key, '输入区已有新内容，原失败请求仍保留；请先处理当前输入后再重试。')
              return false
            }
            pending.restored = true
            // 原输入只回到同一会话；显式点发送时才沿用冻结的目标，底部重试本身不启动 Run。
            setDraftByKey(activeSession.key, pending.draft)
            setSelectedSkillsByKey(activeSession.key, pending.skills)
            setRecoveryErrorForSession(activeSession.key, '尚未确认原请求被接收，已恢复原输入。请检查后点击发送；本次重试没有重复启动任务。')
            return true
          }
          delete pendingWorkflowInputsRef.current[activeSession.key]
          setRecoveryErrorForSession(activeSession.key, '已同步到该会话的新执行记录，请查看当前任务；不会重复发送原请求。')
          return true
        }
        // 候选只包含失败/中断；同会话仍正常运行或等待确认时，同步成功不能伪造恢复失败。
        const ownedExecutions = Object.values(applicationLifecycleRef.current?.activeExecutions || {})
          .filter((execution) => execution.ownerSessionId === activeSession?.sessionId)
        if (activeSession && ownedExecutions.some((execution) =>
          ['running', 'awaiting_user'].includes(execution.status))) return true
        // 已完成的同会话回执无需恢复；连接同步不能重新制造已清理的“无恢复入口”错误。
        if (activeSession && !ownedExecutions.length && activeWorkflow?.summary.status === 'completed') return true
        if (recoverySessionKey) setRecoveryErrorForSession(recoverySessionKey, NO_RECOVERY_ENTRY_ERROR)
        return false
      }
      if (recoveryMutationReadonly(applicationLifecycleRef.current)) {
        setRecoveryErrorForSession(activeSession.key, '已同步后端状态，但当前应用由其他会话持有，无法执行恢复。')
        return false
      }
      if (recovery.recoveryActionPlan.status === 'recoverable') {
        // 等待恢复流真正收口后才清理恢复身份；直接返回 Promise 会提前执行 finally。
        return await handleExecuteRecoveryAction(recovery, retryAdvice)
      }
      if (recovery.recoveryActionPlan.status !== 'needs_attention') return false
      setRecoveringSourceRunId(recovery.sourceRunId)
      try {
        return await sendWorkflowMessage('重试', {
          executionRecovery: {
            action: 'retry_current_failure',
            sourceRunId: recovery.sourceRunId,
            ...(retryAdvice?.trim() ? { retryAdvice: retryAdvice.trim() } : {})
          },
          executionThreadId: recovery.threadId,
          sessionIdentity: activeSession,
          titleFrom: '重试',
          conversation: false
        })
      } finally {
        await refreshExecutionRecoveryLifecycle(true)
      }
    } finally {
      recoveryRetryRequestRef.current = false
      setRecoveringSourceRunId(undefined)
    }
  }

  /** 发送并持久化 Workflow 对话，认证失败时恢复发送前的界面状态。 */
  const sendWorkflowMessage = async (
    message: string,
    options?: {
      clearDraft?: boolean
      pageDevelopment?: import('../../../service/pageArtifacts').PageDevelopmentRequest
      /** 仅用于本轮内存提示，不进入请求或项目文件。 */
      pageDevelopmentStage?: PageDevelopmentRuntime['stage']
      clarificationAnswers?: ClarificationAnswers
      applicationPlanningInteraction?: ApplicationPlanningInteraction
      originalRequest?: string
      selectedSkills?: ChatMessageSkill[]
      resumeReference?: { runId: string; threadId: string }
      titleFrom?: string
      workflowDebug?: WorkflowDebugOptions
      workflowAction?: WorkflowAction
      executionThreadId?: string
      onExecutionStarted?: () => void
      buildExecutionScope?: WorkflowBuildExecutionScope
      planControlAction?: 'stop' | 'end' | 'abandon'
      planControlRunId?: string
      planControlRequest?: PlanControlRequestGuard
      planningRunId?: string
      draftDigest?: string
      resumeExecutionRunId?: string
      selectedPageId?: string
      selectedApiContractId?: string
      selectedEndpointId?: string
      selectedEntityId?: string
      selectedEntityLabel?: string
      endpointLabel?: string
      detailTargetType?: 'page' | 'endpoint' | 'entity'
      sessionIdentity?: SessionIdentity
      pageTemplate?: {
        id?: string
        name?: string
        sourcePath?: string
      }
      conversation?: boolean
      /** 编码澄清由服务端恢复原目标，不能继承当前浏览的页面或接口。 */
      conversationTarget?: ConversationTarget | null
      conversationElementContext?: InspectedElementContext
      conversationApprovedPaths?: string[]
      conversationHandoffDecision?: 'approved' | 'rejected'
      conversationImpactInteractionId?: string
      conversationConfirmScopeBeforeExecution?: boolean
      conversationConfigRequestId?: string
      conversationConfigDecision?: 'applied' | 'cancelled'
      revisionRequest?: Record<string, unknown>
      revisionContinuation?: { changeId: string; planningThreadId: string }
      revisionInteraction?: WorkflowRevisionDraftInteraction
      workflowScope?: string
      buildTaskRetry?: BuildTaskRetryRequest
      buildTaskRepair?: BuildTaskRepairRequest
      reuseBuildMessageId?: number
      executionRecovery?:
        | { action: 'execute'; incidentId: string; actionId: string }
        | { action: 'continue' | 'retry_current_failure'; sourceRunId: string }
    }
  ): Promise<boolean> => {
    const trimmedMessage = message.trim()
    if (!trimmedMessage) return false
    const requestReadonly = options?.sessionIdentity && mutationReadonlyForSessionRef.current
      ? mutationReadonlyForSessionRef.current(options.sessionIdentity)
      : applicationMutationReadonly
    if (
      requestReadonly && !options?.pageDevelopment &&
      options?.planControlAction !== 'end' &&
      !(options?.executionRecovery && !recoveryMutationReadonly(applicationLifecycleRef.current))
    ) {
      // 只读会话在 ensureActiveSession 前失败，避免 B 会话因直接调用创建新的 mutation thread。
      setErrors((current) => ({
        ...current,
        [options?.sessionIdentity?.key || draftKey]: '当前应用由其他会话持有，当前会话为只读。'
      }))
      return false
    }
    // 空白草稿发送前先检查当前渲染快照，避免已被同阶段 Run 锁定时仍落盘一个空会话。
    if (!options?.sessionIdentity && !activeSession && phaseExecution) {
      setErrors((current) => ({
        ...current,
        [draftKey]: '当前阶段有其他会话正在执行。'
      }))
      return false
    }

    const identity = options?.sessionIdentity || (await ensureActiveSession())
    const artifact = modificationArtifact(identity)
    const bound = identity.developmentTarget
    if (artifact === 'ui-design' && (bound?.type !== 'page' || !bound.pageId)) {
      setErrors((current) => ({ ...current, [identity.key]: '缺少页面信息，请从设计稿重新打开修改对话。' }))
      return false
    }
    if (artifact === 'api-contract' && (bound?.type !== 'endpoint' || !bound.apiContractId || !bound.endpointId)) {
      setErrors((current) => ({ ...current, [identity.key]: '缺少接口信息，请从 API 契约重新打开修改对话。' }))
      return false
    }
    // 可见会话 threadId 用于消息归属；resumeReference/显式参数的 threadId 才是本次 Graph 执行线程。
    const executionThreadId =
      options?.executionThreadId || options?.resumeReference?.threadId || identity.threadId
    const initialExecutionPhase =
      pageDevelopmentEntryPhase(options?.pageDevelopment, options?.pageDevelopmentStage) ||
      String(options?.workflowDebug?.resumeFrom || '').trim() ||
      (options?.resumeReference ? workflowExecutionPhase(activeWorkflow) : undefined)
    const blockingExecution = acquireSessionExecution(
      identity,
      Boolean(options?.conversation),
      initialExecutionPhase,
      executionThreadId
    )
    if (blockingExecution) {
      const sameSession = blockingExecution.identity.key === identity.key
      setErrors((current) => ({
        ...current,
        [identity.key]: sameSession ? '当前会话正在执行。' : '当前阶段有其他会话正在执行。'
      }))
      return false
    }
    const planControlRequest = options?.planControlAction
      ? options.planControlRequest ||
        createPlanControlRequestGuard(identity, options.planControlRunId || '')
      : undefined
    if (planControlRequest) planControlRequestRef.current = planControlRequest
    const isPlanControlResponseCurrent = (): boolean =>
      !planControlRequest ||
      isCurrentPlanControlRequest(
        planControlRequest,
        planControlRequestRef.current,
        activePlanControlContextRef.current
      )

    // 首次发送、补充和确认始终使用会话绑定的产物，不附加当前浏览的页面、元素或代码执行范围。
    const artifactTarget = artifact === 'ui-design' && bound?.type === 'page'
      ? { type: bound.type, pageId: bound.pageId, artifact } as const
      : artifact === 'api-contract' && bound?.type === 'endpoint'
        ? { type: bound.type, apiContractId: bound.apiContractId, endpointId: bound.endpointId, artifact } as const
        : undefined
    const explicitBuildExecutionScope =
      options?.buildExecutionScope || options?.workflowDebug?.buildExecutionScope
    const explicitScopeFields = workflowFieldsFromBuildScope(explicitBuildExecutionScope)
    const hasExplicitTargetSelection =
      options?.selectedPageId !== undefined ||
      options?.selectedApiContractId !== undefined ||
      options?.selectedEndpointId !== undefined ||
      options?.detailTargetType === 'entity'
    const sessionTargetFields =
      explicitBuildExecutionScope || hasExplicitTargetSelection
        ? {}
        : developmentTargetWorkflowFields(
            latestDevelopmentTarget(getSessionMessages(identity.key)) || identity.developmentTarget
          )
    const effectiveSelectedPageId =
      options?.selectedPageId !== undefined
        ? options.selectedPageId
        : explicitScopeFields.selectedPageId ??
          sessionTargetFields.selectedPageId ??
          (explicitScopeFields.selectedEndpointId || sessionTargetFields.selectedEndpointId
            ? ''
            : selectedPageId)
    const effectiveSelectedApiContractId =
      options?.selectedApiContractId !== undefined
        ? options.selectedApiContractId
        : explicitScopeFields.selectedApiContractId ??
          sessionTargetFields.selectedApiContractId ??
          (
            explicitScopeFields.selectedPageId ||
            explicitScopeFields.selectedEndpointId ||
            sessionTargetFields.selectedPageId ||
            sessionTargetFields.selectedEndpointId
              ? ''
              : selectedApiContractId
          )
    const effectiveSelectedEndpointId =
      options?.selectedEndpointId !== undefined
        ? options.selectedEndpointId
        : explicitScopeFields.selectedEndpointId ??
          sessionTargetFields.selectedEndpointId ??
          (explicitScopeFields.selectedPageId || sessionTargetFields.selectedPageId
            ? ''
            : selectedEndpointId)
    const effectiveDetailTargetType =
      options?.detailTargetType ||
      explicitScopeFields.detailTargetType ||
      sessionTargetFields.detailTargetType
    const effectiveBuildExecutionScope =
      explicitBuildExecutionScope || sessionTargetFields.buildExecutionScope

    const endpointUrl = options?.buildTaskRepair
      ? getBuildTaskRepairUrl()
      : options?.buildTaskRetry
      ? getBuildTaskRetryUrl()
      : options?.executionRecovery
      ? getExecutionRecoveryActionUrl()
      : options?.conversation
      ? getConversationUrl()
      : options?.workflowScope === 'application_planning'
        ? getApplicationPlanningUrl()
        : getWorkflowUrl()
    const currentAgUiSession = agUiSessionsRef.current[identity.key]
    const agUiSession = options?.executionRecovery
      ? new AgUiChatSession(executionThreadId, endpointUrl)
      : currentAgUiSession &&
      currentAgUiSession.endpointUrl === endpointUrl &&
      currentAgUiSession.threadId === executionThreadId
        ? currentAgUiSession
        : (agUiSessionsRef.current[identity.key] = new AgUiChatSession(
            executionThreadId,
            endpointUrl,
            options?.buildTaskRetry || options?.buildTaskRepair ? getWorkflowUrl() : endpointUrl
          ))
    const optimisticSkills = beginOptimisticSkillSend(options?.selectedSkills || [])
    const previousMessages = getSessionMessages(identity.key)
    const reusedBuildMessage = options?.reuseBuildMessageId === undefined ? undefined
      : previousMessages.find((item) => item.id === options.reuseBuildMessageId)
    // 连续的确定性动作可能在同一毫秒返回；新任务消息身份必须唯一，避免覆盖此前任务/结束回执。
    const userMessageId = previousMessages.reduce((next, item) => Math.max(next, item.id + 1), Date.now())
    const userMessage: AgentChatMessage = {
      id: userMessageId,
      role: 'user',
      content: trimmedMessage,
      skills: optimisticSkills.messageSkills,
      createdAt: Date.now()
    }
    const assistantMessageId = reusedBuildMessage?.id ?? userMessageId + 1
    const assistantMessage: AgentChatMessage = {
      id: assistantMessageId,
      role: 'assistant',
      content: '',
      createdAt: Date.now()
    }
    const baselineRunIds = Object.keys(applicationLifecycleRef.current?.activeExecutions || {})
    delete pendingWorkflowInputsRef.current[identity.key]
    const nextMessages = reusedBuildMessage ? previousMessages : [...previousMessages, userMessage, assistantMessage]

    setRunStates((current) => ({
      ...current,
      [identity.key]: {
        identity,
        status: 'starting',
        conversation: Boolean(options?.conversation)
      }
    }))
    setErrors((current) => ({ ...current, [identity.key]: undefined }))
    if (options?.workflowDebug?.enabled) {
      // 显式调试已创建新请求，旧的“无恢复入口”提示不再代表当前执行。
      setRecoveryErrorForSession(identity.key)
    }
    if (!options?.planControlAction) {
      setLiveWorkflows((current) => omitKey(current, identity.key))
      setEndedPlanSessionKeys((current) => {
        const next = omitKey(current, identity.key)
        return draftKey === identity.key ? next : omitKey(next, draftKey)
      })
    }
    stopRequestedRef.current[identity.key] = false
    setSessionMessages(identity.key, nextMessages)
    if (options?.clearDraft) {
      setDraftByKey(identity.key, '')
      setSelectedSkillsByKey(identity.key, optimisticSkills.nextDraftSkills)
      if (draftKey !== identity.key) {
        setDraftByKey(draftKey, '')
        setSelectedSkillsByKey(draftKey, [])
      }
    }

    let streamedContent = ''
    let streamedWorkflow: WorkflowRunPayload | undefined = reusedBuildMessage?.workflow
    let streamedToolCalls: ToolCallRecord[] = []
    let streamedProcessSteps: ProcessStepRecord[] = reusedBuildMessage?.processSteps || []
    let latestMessages = nextMessages
    let executionStartedNotified = false
    let connectionRequestGeneration = 0
    let supersededLifecycleRead = false
    let backendRequestStarted = false
    let backendRunSettled = false
    let sessionStatusSettledByRun = false
    let executionFinalized = false
    /** 收口本地运行态；不修改 Backend Pending，避免以 UI 状态猜测生命周期。 */
    const finalizeSessionExecution = (): void => {
      if (executionFinalized) return
      executionFinalized = true
      releaseSessionExecution(identity.key)
      setRunStates((current) => omitKey(current, identity.key))
      stopRequestedRef.current[identity.key] = false
      runFinalizationRef.current[identity.key]?.resolve()
      delete runFinalizationRef.current[identity.key]
    }
    const updateAssistantMessage = (
      content: string,
      workflow?: WorkflowRunPayload,
      toolCalls?: ToolCallRecord[],
      processSteps?: ProcessStepRecord[],
      error?: string
    ): AgentChatMessage[] => {
      const nextCodeChanges = workflowCodeChanges(workflow)
      const updateMessages = (currentMessages: AgentChatMessage[]): AgentChatMessage[] =>
        currentMessages.map((currentMessage) =>
          currentMessage.id === assistantMessageId
            ? {
                ...currentMessage,
                content,
                workflow: workflow ?? currentMessage.workflow,
                error,
                codeChanges: nextCodeChanges ?? currentMessage.codeChanges,
                toolCalls: toolCalls ?? currentMessage.toolCalls,
                processSteps: processSteps ?? currentMessage.processSteps
              }
            : currentMessage
        )
      latestMessages = updateMessages(latestMessages)
      setSessionMessages(identity.key, (currentMessages) => {
        // 运行期间上滚可能前插历史；最终保存必须包含当前缓存，不能使用开跑时的旧数组。
        latestMessages = updateMessages(currentMessages)
        return latestMessages
      })
      return latestMessages
    }

    /** 同步当前 AG-UI 状态，自由修改完成时立即转交一次预览信号。 */
    const updateWorkflow = (nextWorkflow: WorkflowRunPayload): void => {
      if (!isPlanControlResponseCurrent()) return
      const nextPhase = workflowExecutionPhase(nextWorkflow)
      if (nextPhase) updateSessionExecutionPhase(identity.key, nextPhase)
      if (
        !executionStartedNotified &&
        nextWorkflow.summary.lifecycle?.activeExecutions?.[nextWorkflow.runId]
      ) {
        executionStartedNotified = true
        options?.onExecutionStarted?.()
      }
      streamedWorkflow = nextWorkflow
      setLiveWorkflows((current) => ({ ...current, [identity.key]: nextWorkflow }))
      updateAssistantMessage(streamedContent, nextWorkflow, streamedToolCalls)

      if (editorMode !== 'frontend' || nextWorkflow.summary.phase !== 'conversation') return
      const previewTarget = workflowPreviewTarget(nextWorkflow, true)
      if (!previewTarget || notifiedPreviewTargetsRef.current.has(previewTarget.key)) return
      notifiedPreviewTargetsRef.current.add(previewTarget.key)
      onPreviewReady(previewTarget)
    }
    /** 过滤迟到的 Plan Control lifecycle，避免旧请求覆盖新会话的全局快照。 */
    const onPlanControlLifecycle = (lifecycle: ApplicationLifecycle): void => {
      if (!isPlanControlResponseCurrent()) return
      onApplicationLifecycleChange(lifecycle)
    }

    /** 通知绑定本次请求的业务会话，不能用完成时用户正在浏览的应用阶段。 */
    const notifyResult = (workflow?: WorkflowRunPayload, failed = false): void => {
      if (!workflow || options?.planControlAction || options?.conversation || isConversationWorkflow(workflow)) return
      notifyWorkflow({
        application, phase: identity.workbenchPhase, sessionId: identity.sessionId,
        threadId: identity.threadId, failed,
        developmentStage: options?.pageDevelopment?.action === 'retry_task' ? 'build' : initialExecutionPhase,
        unitTestDecision: options?.pageDevelopment?.unitTestDecision || options?.clarificationAnswers?.unit_test_confirmation
      }, workflow)
    }

    // 结束操作必须等待完整的本地收口，而不只是等待 AG-UI transport 返回。
    let resolveFinalization!: () => void
    const finalization = new Promise<void>((resolve) => {
      resolveFinalization = resolve
    })
    runFinalizationRef.current[identity.key] = {
      promise: finalization,
      resolve: resolveFinalization
    }
    try {
      await persistSession({
        editorMode: identity.editorMode,
        messages: nextMessages,
        sessionId: identity.sessionId,
        threadId: identity.threadId,
        titleFrom: options?.titleFrom || trimmedMessage
      })
      updateSessionExecutionStatus(identity.key, 'running')
      setRunStates((current) => ({
        ...current,
        [identity.key]: {
          identity,
          status: 'running',
          conversation: Boolean(options?.conversation)
        }
      }))
      supersededLifecycleRead = lifecycleReadInFlightRef.current?.sessionKey === identity.key
      connectionRequestGeneration = ++connectionRequestGenerationRef.current
      backendRequestStarted = true
      const {
        answer: rawAnswer,
        workflow,
        toolCalls: rawToolCalls
      } = await agUiSession.sendMessage(trimmedMessage, {
        workspaceRoot: identity.workspaceRoot,
        sessionId: identity.sessionId,
        editorMode: identity.editorMode,
        application,
        pageDevelopment: options?.pageDevelopment,
        clarificationAnswers: options?.clarificationAnswers,
        applicationPlanningInteraction: options?.applicationPlanningInteraction,
        originalRequest: options?.originalRequest,
        onApplicationLifecycle: onPlanControlLifecycle,
        selectedSkillNames: selectedSkillNames(options?.selectedSkills),
        selectedPageId: artifactTarget ? artifactTarget.pageId : effectiveSelectedPageId,
        selectedApiContractId: artifactTarget ? artifactTarget.apiContractId : effectiveSelectedApiContractId,
        selectedEndpointId: artifactTarget ? artifactTarget.endpointId : effectiveSelectedEndpointId,
        selectedEntityId: artifactTarget ? undefined : options?.selectedEntityId,
        detailTargetType: artifactTarget ? undefined : effectiveDetailTargetType,
        buildExecutionScope: artifactTarget ? undefined : effectiveBuildExecutionScope,
        workflowAction: options?.workflowAction,
        workflowDebug: options?.workflowDebug,
        planControlAction: options?.planControlAction,
        planControlRunId: options?.planControlRunId,
        planningRunId: options?.planningRunId,
        draftDigest: options?.draftDigest,
        resumeExecutionRunId: options?.resumeExecutionRunId,
        resumeReference: options?.resumeReference,
        pageTemplate: options?.pageTemplate,
        conversation: options?.conversation,
        conversationTarget: artifactTarget ?? (
          options?.conversationTarget === null ? undefined : options?.conversationTarget ||
            conversationTargetFromSelection(effectiveSelectedPageId, effectiveSelectedApiContractId, effectiveSelectedEndpointId)
        ),
        conversationElementContext: artifactTarget ? undefined : options?.conversationElementContext,
        conversationApprovedPaths: options?.conversationApprovedPaths,
        conversationHandoffDecision: options?.conversationHandoffDecision,
        conversationImpactInteractionId: options?.conversationImpactInteractionId,
        conversationConfirmScopeBeforeExecution:
          options?.conversationConfirmScopeBeforeExecution,
        conversationConfigRequestId: options?.conversationConfigRequestId,
        conversationConfigDecision: options?.conversationConfigDecision,
        revisionRequest: options?.revisionRequest,
        revisionContinuation: options?.revisionContinuation,
        revisionInteraction: options?.revisionInteraction,
        workflowScope: options?.workflowScope,
        executionRecovery: options?.executionRecovery,
        buildTaskRetry: options?.buildTaskRetry,
        buildTaskRepair: options?.buildTaskRepair,
        onContent: (content) => {
          if (!isPlanControlResponseCurrent()) return
          streamedContent = content
          updateAssistantMessage(content, streamedWorkflow, streamedToolCalls)
        },
        onWorkflow: (nextWorkflow) => {
          updateWorkflow(nextWorkflow)
        },
        onToolCalls: (nextToolCalls) => {
          if (!isPlanControlResponseCurrent()) return
          streamedToolCalls = nextToolCalls
          updateAssistantMessage(streamedContent, streamedWorkflow, nextToolCalls)
        },
        onProcessSteps: (nextProcessSteps) => {
          if (!isPlanControlResponseCurrent()) return
          streamedProcessSteps = mergeBuildRetrySteps(reusedBuildMessage?.processSteps, nextProcessSteps)
          updateAssistantMessage(
            streamedContent,
            streamedWorkflow,
            streamedToolCalls,
            streamedProcessSteps
          )
        }
      })
      if (!isPlanControlResponseCurrent()) {
        // 迟到结果只负责释放本地 request 占用，不得提交旧会话的成功状态。
        backendRunSettled = true
        return false
      }
      backendRunSettled = true
      if (artifact === 'ui-design' && options?.conversation) refreshPageDesignSource(identity.workspaceRoot)
      setConnectionState((current) =>
        completeConnectionRequest(current, connectionRequestGeneration)
      )
      const stopRequested = Boolean(stopRequestedRef.current[identity.key])
      const finalWorkflow = stopRequested
        ? withWorkflowExecutionStatus(workflow ?? streamedWorkflow, 'stopped')
        : (workflow ?? streamedWorkflow)
      if (
        options?.planControlAction === 'end' &&
        (!workflowExecutionEnded(finalWorkflow) ||
          planControlReceiptTarget(finalWorkflow) !== options.planControlRunId)
      ) {
        throw new Error('未收到目标任务的结束回执，请刷新后重试。')
      }
      // 最终确认门胜出时连同正文一起保留，不能再把正常结果写成“已停止生成”。
      const stopped = stopRequested && (!finalWorkflow || finalWorkflow.summary.status === 'stopped')
      if (!stopRequested) notifyResult(workflow)
      const answer = stopped ? stoppedAnswer(streamedContent || rawAnswer) : rawAnswer.trim()
      const completedMessages = updateAssistantMessage(
        answer || 'Workflow 已返回，但内容为空。',
        finalWorkflow,
        rawToolCalls.length > 0 ? rawToolCalls : streamedToolCalls,
        streamedProcessSteps
      )
      if (finalWorkflow) {
        setLiveWorkflows((current) => ({
          ...current,
          [identity.key]: finalWorkflow
        }))
      }

      await persistSession({
        editorMode: identity.editorMode,
        messages: completedMessages,
        sessionId: identity.sessionId,
        threadId: identity.threadId,
        titleFrom: options?.titleFrom || trimmedMessage
      })
      // 先清理本地运行态，再读取 Backend 的最终 Pending 投影，避免 refresh 回调观察到旧锁。
      finalizeSessionExecution()
      // 阶段切换（如测试→审查、审查→验收）新建会话后立即发起请求时，前面的 connectionRequestGeneration 递增
      // 会使切会话触发的初始 lifecycle 读取提前退出；本轮 AG-UI 流已返回权威结果时，按精确会话键收口就绪状态。
      const runProjectionError = applicationLifecycleRef.current
        ? executionRecoveryReadError(applicationLifecycleRef.current)
        : undefined
      sessionStatusRef.current.settle(runProjectionError, identity.key)
      sessionStatusSettledByRun = true
      await maybeRefreshPendingPlanLifecycleAfterGeneration(
        finalWorkflow,
        {
          stopped,
          clarificationAnswers: options?.clarificationAnswers,
          planControlAction: options?.planControlAction
        },
        // 首次普通 DAG 生成完成后才读取 GET-time planningRefresh；Confirm/Abandon/Regenerate 由既有 action 收口负责。
        () => refreshPendingPlanLifecycle(identity.key)
      )
      if (options?.workflowAction === 'submit_revision_interaction') {
        const continuationHandoff = revisionContinuationHandoffFromWorkflow(finalWorkflow)
        if (continuationHandoff) await onRevisionContinuation(continuationHandoff)
      }
      publishAiMessage(identity.editorMode, answer)
      return true
    } catch (caughtError) {
      // 主动取消造成的原流断开不代表 Backend 断线，先等待控制面确认真实退出。
      if (!isPlanControlResponseCurrent()) {
        // 旧 Plan Control 的错误同样丢弃，不能改变新会话的连接或错误状态。
        backendRunSettled = true
        return false
      }
      if (stopRequestedRef.current[identity.key]) {
        setConnectionState((current) => completeConnectionRequest(current, connectionRequestGeneration))
      } else if (backendRequestStarted && !backendRunSettled && !isAbortedStreamError(caughtError)) {
        if (!isBackendTransportError(caughtError)) {
          setConnectionState((current) =>
            completeConnectionRequest(current, connectionRequestGeneration)
          )
        } else {
          setConnectionState((current) =>
            failConnectionRequest(
              current,
              connectionRequestGeneration,
              caughtError instanceof Error
                ? caughtError.message
                : 'Backend 暂时不可用，无法同步最新状态。'
            )
          )
        }
      }
      if (isAuthenticationFailure(caughtError)) {
        // 只撤销本次乐观发送；期间读入的历史与其它本地内容仍然保留。
        const rollbackMessages = reusedBuildMessage
          ? getSessionMessages(identity.key).map((item) => item.id === assistantMessageId ? reusedBuildMessage : item)
          : getSessionMessages(identity.key).filter((item) => item.id !== userMessageId && item.id !== assistantMessageId)
        setSessionMessages(identity.key, rollbackMessages)
        if (options?.clearDraft) setDraftByKey(identity.key, trimmedMessage)
        if (options?.clearDraft) {
          setSelectedSkillsByKey(identity.key, rollbackSkillSelection(options.selectedSkills))
        }
        await persistSession({
          editorMode: identity.editorMode,
          messages: rollbackMessages,
          sessionId: identity.sessionId,
          threadId: identity.threadId
        })
        // 认证失败由全局登录门禁处理，同时在当前对话区保留可见错误，避免门禁未及时出现时形成空白。
        setErrors((current) => ({
          ...current,
          [identity.key]: '当前登录状态已失效，请重新登录后重试。'
        }))
        return false
      }
      // 结束任务会先取消原流并等待其收口；此处只归档断流消息，最终 End 回执决定占用释放。
      if (stopRequestedRef.current[identity.key] || isAbortedStreamError(caughtError)) {
        const answer = stoppedAnswer(streamedContent)
        const stoppedWorkflow = withWorkflowExecutionStatus(streamedWorkflow, 'stopped')
        const completedMessages = updateAssistantMessage(
          answer,
          stoppedWorkflow,
          streamedToolCalls,
          streamedProcessSteps
        )
        if (stoppedWorkflow) {
          setLiveWorkflows((current) => ({
            ...current,
            [identity.key]: stoppedWorkflow
          }))
        }
        await persistSession({
          editorMode: identity.editorMode,
          messages: completedMessages,
          sessionId: identity.sessionId,
          threadId: identity.threadId,
          titleFrom: message
        })
        publishAiMessage(identity.editorMode, answer)
        return false
      }
      const runError = caughtError instanceof AgUiRunError ? caughtError : undefined
      const failedWorkflow = runError?.workflow ?? streamedWorkflow
      if (runError && runError.code !== 'STALE_RECOVERY_ACTION') notifyResult(runError.workflow, true)
      const failedToolCalls = runError?.toolCalls?.length ? runError.toolCalls : streamedToolCalls
      const failedProcessSteps = runError?.processSteps?.length
        ? mergeBuildRetrySteps(reusedBuildMessage?.processSteps, runError.processSteps)
        : streamedProcessSteps
      const failedContent =
        runError?.message ||
        (caughtError instanceof Error ? caughtError.message : '调用 Workflow 失败。')
      if (options?.clearDraft && !failedWorkflow && !runError && !executionStartedNotified &&
        !options.workflowAction && !options.planControlAction && !options.executionRecovery &&
        !options.clarificationAnswers && !options.applicationPlanningInteraction && !options.revisionInteraction &&
        !options.revisionContinuation && !options.conversationHandoffDecision &&
        !options.conversationImpactInteractionId &&
        !options.resumeReference && !options.workflowDebug?.enabled && !streamedContent &&
        streamedToolCalls.length === 0 && streamedProcessSteps.length === 0) {
        const originalDraft = options.titleFrom || trimmedMessage
        const frozenOptions = { ...options, sessionIdentity: identity,
          selectedSkills: [...(options.selectedSkills || [])],
          selectedPageId: effectiveSelectedPageId, selectedApiContractId: effectiveSelectedApiContractId,
          selectedEndpointId: effectiveSelectedEndpointId, detailTargetType: effectiveDetailTargetType,
          buildExecutionScope: effectiveBuildExecutionScope }
        pendingWorkflowInputsRef.current[identity.key] = {
          identity, draft: originalDraft, skills: rollbackSkillSelection(options.selectedSkills),
          baselineRunIds, restored: false,
          /** 用户再次明确发送时使用原 AG-UI 入口和目标，不继承后来切换的选择。 */
          submit: async () => {
            const sent = await sendWorkflowMessage(trimmedMessage, frozenOptions)
            if (sent && frozenOptions.conversation && frozenOptions.conversationElementContext)
              onElementContextConsumed(frozenOptions.conversationElementContext)
            return sent
          }
        }
        setErrors((current) => ({ ...current, [identity.key]: failedContent }))
      }
      const staleRecoveryAction =
        Boolean(options?.executionRecovery) && runError?.code === 'STALE_RECOVERY_ACTION'
      const failedMessages = updateAssistantMessage(
        '',
        failedWorkflow,
        failedToolCalls,
        failedProcessSteps,
        // HTTP、SDK 和本地落盘异常也必须留在原消息，不能因缺少 RUN_ERROR 而成为空白。
        !options?.executionRecovery ? failedContent : undefined
      )
      if (failedWorkflow) {
        setLiveWorkflows((current) => ({
          ...current,
          [identity.key]: failedWorkflow
        }))
      }
      const failedSession = {
        editorMode: identity.editorMode,
        messages: failedMessages,
        sessionId: identity.sessionId,
        threadId: identity.threadId,
        titleFrom: options?.titleFrom || message
      }
      if (backendRequestStarted) await persistSession(failedSession)
      else {
        // 首次落盘失败时仍保留内存中的原输入及错误入口，不让第二次同源落盘异常跳过兜底。
        try { await persistSession(failedSession) } catch { /* 原落盘错误已显示，等待用户重试。 */ }
      }
      if (!options?.executionRecovery) {
        setErrors((current) => ({
          ...current,
          [identity.key]: failedContent
        }))
      }
      if (options?.executionRecovery) {
        // Recovery endpoint 的内部错误码不写入历史错误卡，避免 stale action 形成第二控制面。
        if (staleRecoveryAction) {
          setRecoveryErrorForSession(identity.key, '当前恢复操作已过期。')
          const refreshed = await refreshExecutionRecoveryLifecycle()
          if (refreshed) {
            setRecoveryErrorForSession(identity.key)
          }
        } else {
          // 清理超时和准备回退均保留后端明确说明，避免泛化成无操作指引。
          setRecoveryErrorForSession(identity.key, runError && ['RUN_CLEANUP_PENDING', 'RETRY_PREPARATION_FAILED'].includes(runError.code || '')
            ? runError.message
            : '无法安全执行当前恢复操作，请查看最新状态。')
        }
      }
      if (runError && !options?.executionRecovery && !options?.planControlAction) {
        // Backend 已返回业务 RUN_ERROR；只读刷新 durable truth，绝不根据错误文本猜恢复动作。
        await refreshExecutionRecoveryLifecycle()
      }
      return false
    } finally {
      finalizeSessionExecution()
      // 待验收快照为预览和验收按钮提供当前状态；开发续接的完成快照继续承接原选择卡。
      // 新请求仍在入口清空该会话 Runtime，其余结果保持原有收尾回收。
      setLiveWorkflows((current) =>
        workflowAwaitingAcceptance(current[identity.key]) ||
        (options?.workflowAction === 'continue_revision_build' &&
          current[identity.key]?.summary.status === 'completed')
          ? current
          : omitKey(current, identity.key)
      )
      // 断连也可能发生在已消费并完成之后；收口本地流后只读恢复同一 Run 的结果。
      if (options?.workflowAction === 'continue_revision_build' && activeInputRef.current.key === identity.key) {
        await refreshExecutionRecoveryLifecycle(true)
      } else if (
        supersededLifecycleRead &&
        !sessionStatusSettledByRun &&
        activeInputRef.current.key === identity.key &&
        !sessionStatusRef.current.ready
      ) {
        // 仅当本轮请求确实覆盖了同会话在途状态读取且异常/停止未收口时，补读一次权威状态，避免操作按钮永久锁定。
        void refreshExecutionRecoveryLifecycle()
      }
    }
  }

  /** 单任务重试始终更新原消息；活跃 Build 使用独立控制流，不打断原订阅。 */
  const handleRetryBuildTask = async (messageId: number, taskId?: string): Promise<void> => {
    const identity = activeSession
    if (!identity || applicationMutationReadonly) throw new Error('当前会话不可执行重试。')
    const messages = getSessionMessages(identity.key)
    const target = messages.find((item) => item.id === messageId)
    const workflow = target?.workflow
    if (!workflow || [...messages].reverse().find((item) => item.workflow)?.id !== messageId)
      throw new Error('该任务已不是当前执行，请查看最新卡片。')
    const request: BuildTaskRetryRequest = {
      action: loading ? 'enqueue' : 'retry', workspaceRoot: identity.workspaceRoot,
      sourceRunId: workflow.runId, sourceThreadId: workflow.threadId,
      sessionId: identity.sessionId, scope: taskId ? 'single' : 'all_failed',
      ...(taskId ? { taskId } : {})
    }
    if (loading) {
      await enqueueBuildTaskRetry(request)
      return
    }
    const success = await sendWorkflowMessage(taskId ? '重试构建任务' : '重试全部失败任务', {
      buildTaskRetry: request, reuseBuildMessageId: messageId,
      executionThreadId: workflow.threadId, sessionIdentity: identity
    })
    if (!success) throw new Error('任务重试未完成，请查看当前错误信息。')
  }

  /** 单任务草稿动作走独立流，确认执行复用原 Build 卡片及标准执行进度。 */
  const handleRepairBuildTask = async (
    messageId: number, ...[taskId, action, feedback, draftDigest]: Parameters<RepairTaskAction>
  ): ReturnType<RepairTaskAction> => {
    const identity = activeSession
    if (!identity || applicationMutationReadonly || loading) throw new Error('请等待当前 Build 停止派发后修复任务。')
    const messages = getSessionMessages(identity.key)
    const workflow = messages.find((item) => item.id === messageId)?.workflow
    if (!workflow || [...messages].reverse().find((item) => item.workflow)?.id !== messageId)
      throw new Error('该任务已不是当前执行，请查看最新卡片。')
    const request: BuildTaskRepairRequest = {
      action, workspaceRoot: identity.workspaceRoot, sourceRunId: workflow.runId,
      sourceThreadId: workflow.threadId, sessionId: identity.sessionId, taskId,
      ...(feedback ? { feedback } : {}), ...(draftDigest ? { draftDigest } : {})
    }
    if (action !== 'confirm') return runBuildTaskRepairAction(request)
    const success = await sendWorkflowMessage('执行已确认的单任务修复', {
      buildTaskRepair: request, reuseBuildMessageId: messageId,
      executionThreadId: workflow.threadId, sessionIdentity: identity
    })
    if (!success) throw new Error('任务修复执行未完成，请查看当前错误信息。')
    return null
  }

  /** 在普通 DAG generation 或 Confirm、Abandon、Regenerate 完成后重新读取 PendingPlan 权威投影。 */
  const refreshPendingPlanLifecycle = async (sessionKey: string): Promise<void> => {
    try {
      // planningRefresh 只在 lifecycle GET 时计算；动作流里的普通 lifecycle 帧不能替代它。
      const lifecycle = await getApplicationLifecycle(application)
      onApplicationLifecycleChange(lifecycle)
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      // 刷新失败时保留现有 guard，避免在未知服务端状态下错误解锁；同时报告可重试原因。
      setErrors((current) => ({
        ...current,
        [sessionKey]: `任务规划状态刷新失败：${message}`
      }))
    }
  }

  /** 保持 PendingPlan guard 到动作结果确定后，再提交一次权威 lifecycle refresh。 */
  const submitBuildTaskPlanAction = async (
    submit: () => Promise<boolean>,
    sessionKey: string
  ): Promise<boolean> => {
    try {
      return await submit()
    } finally {
      // Confirm/Abandon/Regenerate 都必须以服务端当前 PendingPlan 事实收口，不能按点击动作猜状态。
      await refreshPendingPlanLifecycle(sessionKey)
    }
  }

  /** 将结构化确认转换为可追踪的用户消息，并通过当前 AG-UI 会话恢复 Workflow。 */
  const handleSubmitClarification = async (
    workflow: WorkflowRunPayload,
    answers: ClarificationAnswers,
    options?: ClarificationSubmissionOptions
  ): Promise<boolean> => {
    const testEntryAction = answers.modified_test_entry?.action
    if (testEntryAction) {
      const sourceSession = options?.sessionIdentity || activeSession
      const restartTarget = testEntryAction === 'restart'
        ? performanceTestRestartTarget(workflow, applicationLifecycleRef.current)
        : undefined
      if (testEntryAction === 'restart'
        ? !restartTarget || sourceSession?.workbenchPhase !== 'test' ||
          restartTarget.ownerSessionId !== sourceSession.sessionId
        : !canEnterModifiedTesting(workflow)) return false
      if (loading || workspaceBusy || testPhaseTransitionRunIdsRef.current.has(workflow.runId)) return false
      testPhaseTransitionRunIdsRef.current.add(workflow.runId)
      const target = revisionStartTarget(workflow)
      const scope = restartTarget?.scope
      const type = scope?.type || target.type
      const pageId = type === 'page' ? String(scope?.targetId || target.pageId || '') : ''
      const apiContractId = type === 'endpoint' ? String(scope?.apiContractId || target.apiContractId || '') : ''
      const endpointId = type === 'endpoint' ? String(scope?.targetId || target.endpointId || '') : ''
      const entityId = type === 'data_source' ? scope?.targetId : undefined
      const originalRequest = workflowOriginalRequest(workflow)
      let testSession: SessionIdentity | undefined
      let accepted = false
      try {
        testSession = await createTestSession({
          targetLabel: restartTarget?.label || pageId || endpointId || '当前应用',
          pageId, apiContractId, endpointId, entityId
        })
        const testSessionKey = testSession.key
        // 新 thread 只带业务目标，从磁盘重测当前代码；不提交旧 Run 的确认或恢复引用。
        const started = await sendWorkflowMessage(restartTarget ? `重新测试：${restartTarget.label}` : originalRequest, {
          workflowAction: 'start_modified_testing',
          originalRequest,
          buildExecutionScope: scope,
          selectedPageId: pageId, selectedApiContractId: apiContractId, selectedEndpointId: endpointId,
          selectedEntityId: entityId,
          detailTargetType: type === 'endpoint' ? 'endpoint' : type === 'page' ? 'page' :
            type === 'data_source' ? 'entity' : undefined,
          sessionIdentity: testSession, titleFrom: restartTarget ? '重新开始测试' : '进入本轮测试',
          conversation: false,
          onExecutionStarted: () => { accepted = true; onEnterTestPhase() }
        })
        if (!accepted && restartTarget && sourceSession) {
          setErrors((current) => ({ ...current, [sourceSession.key]:
            current[testSessionKey] || '未能开始新的测试，请重试。' }))
        }
        return started
      } catch (error) {
        setErrors((current) => ({ ...current, [activeRuntimeKey || draftKey]:
          error instanceof Error ? error.message : String(error) }))
        return false
      } finally {
        if (!accepted) {
          testPhaseTransitionRunIdsRef.current.delete(workflow.runId)
          if (testSession) await onRollbackTestSession(testSession, sourceSession)
        }
      }
    }
    const conversation = isConversationWorkflow(workflow)
    if (
      (!conversation || conversationRevisionHandoffCommitted(workflow, applicationLifecycle)) &&
      workflowInteractionAvailability(workflow, applicationLifecycle) !== 'active'
    )
      return false
    const originalRequest = workflowOriginalRequest(workflow)
    const clarificationMode = workflowClarificationMode(workflow)
    const clarification = workflowClarification(workflow)
    const configPrerequisite = configPrerequisiteSubmission(workflow, answers)
    const handoffApproved = codingScopeApproved(answers)
    const implementationFixApproved = implementationFixConfirmationApproved(answers)
    const revisionSubmission = revisionImpactSubmission(workflow, answers)
    const revisionDraftInteraction = revisionDraftInteractionSubmission(answers)
    const technicalPlanInteraction = technicalPlanConfirmationSubmission(
      workflow,
      answers,
      originalRequest
    )
    const endpointScope = endpointExecutionScopeForWorkflow(
      workflow,
      selectedApiContractId,
      selectedEndpointId
    )
    const workflowBuildScope = workflow.summary.buildExecutionScope || endpointScope
    const continuationPageId = endpointScope
      ? undefined
      : workflowSelectedPageId(workflow) || selectedPageId
    const continuationEntityId = workflowSelectedEntityId(workflow) || selectedEntityId
    if (conversation && clarificationMode === 'application_config_prerequisite' && configPrerequisite) {
      // 配置卡本身正是暂停在同一会话中的确认门；不能把该等待态误当作仍在生成而静默拒绝。
      if (workspaceBusy) {
        throw new Error('当前应用由其他会话持有，请切回发起此配置确认的会话后重试。')
      }
      if (configPrerequisite.action === 'cancelled') {
        return sendWorkflowMessage('用户已取消本次应用配置与原业务请求。', {
          originalRequest,
          conversation: true,
          conversationConfigRequestId: configPrerequisite.requestId,
          conversationConfigDecision: 'cancelled',
          titleFrom: originalRequest || '取消应用配置'
        })
      }
      const operation = await applyConfigChanges(application.workspaceRoot, configPrerequisite.changes)
      const effects = configOperationEffectMessages(operation)
      const confirmation = effects.length
        ? `应用配置已确认。${effects.join('')}继续处理原请求。`
        : '应用配置已确认，继续处理原请求。'
      return sendWorkflowMessage(confirmation, {
        originalRequest,
        conversation: true,
        conversationConfigRequestId: configPrerequisite.requestId,
        conversationConfigDecision: 'applied',
        titleFrom: originalRequest || '应用配置确认'
      })
    }
    if (
      conversation &&
      clarificationMode === 'revision_impact_confirmation' &&
      revisionSubmission
    ) {
      const { impact, decision } = revisionSubmission
      if (decision === 'rejected') {
        return sendWorkflowMessage('用户已取消本次正式修改，当前正式产物保持不变。', {
          originalRequest,
          conversation: true,
          conversationHandoffDecision: 'rejected',
          conversationImpactInteractionId: impact.interactionId,
          titleFrom: originalRequest || '取消正式修改'
        })
      }
      if (!originalRequest || loading || workspaceBusy) return false
      const sourceIdentity = activeSession || (await ensureActiveSession())
      // 确认的是本卡已分析并绑定的目标，不能用此刻的右侧选择重新推导。
      const target = revisionStartTarget(workflow)
      if (impact.formalBranch === 'design_stage_revision') {
        try {
          await onStartDesignStageRevision({
            request: originalRequest,
            target,
            impact,
            sourceSessionId: sourceIdentity.sessionId,
            sourceConversationThreadId: sourceIdentity.threadId,
            sourceRunId: workflow.runId
          })
          // 同一正式交接已成功，来源会话不再保留上次交接失败的底部错误。
          setErrors((current) => ({ ...current, [activeRuntimeKey || draftKey]: undefined }))
          return true
        } catch (error) {
          // handoff 失败时把原因写回来源会话，避免按钮点击后只有无反馈的静默 Promise rejection。
          const message = error instanceof Error ? error.message : String(error)
          const errorKey = activeRuntimeKey || draftKey
          setErrors((current) => ({ ...current, [errorKey]: message }))
          return false
        }
      }
      const revisionInput: WorkflowWorkbenchPlanRevisionStart = {
        request: originalRequest,
        target,
        impact,
        sourceSessionId: sourceIdentity.sessionId,
        sourceConversationThreadId: sourceIdentity.threadId,
        sourceRunId: workflow.runId
      }
      // 技术修订同样由应用级 Planning Runtime 执行，避免会话结果与确认区当前状态分叉。
      try {
        await onStartWorkbenchPlanRevision(revisionInput)
        setErrors((current) => ({ ...current, [activeRuntimeKey || draftKey]: undefined }))
        return true
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error)
        setErrors((current) => ({ ...current, [activeRuntimeKey || draftKey]: message }))
        return false
      }
    }
    if (
      !conversation &&
      clarificationMode === 'technical_plan_confirmation' &&
      technicalPlanInteraction
    ) {
      if (loading || workspaceBusy) return false
      const confirmationMessage = technicalPlanInteraction.request || '确认当前 TechnicalPlan。'
      return sendWorkflowMessage(confirmationMessage, {
        originalRequest: originalRequest || confirmationMessage,
        workflowScope: 'application_planning',
        applicationPlanningInteraction: technicalPlanInteraction,
        titleFrom: 'TechnicalPlan 重新规划确认',
        conversation: false
      })
    }
    if (!conversation && clarificationMode === 'technical_plan_confirmation') {
      // 缺少原生 interrupt 时禁止落入通用 continuation（它会误发到主 Workflow，
      // 进而显示 Build 前置门禁）；要求重新获取当前 planning checkpoint。
      setErrors((current) => ({
        ...current,
        [activeRuntimeKey || draftKey]:
          '当前 TechnicalPlan 确认缺少服务端 planning checkpoint，请刷新后重试。'
      }))
      return false
    }
    if (
      !conversation &&
      clarificationMode === 'revision_draft_confirmation' &&
      revisionDraftInteraction
    ) {
      if (loading || workspaceBusy) return false
      return sendWorkflowMessage(revisionDraftInteractionMessage(revisionDraftInteraction.action), {
        originalRequest,
        workflowAction: 'submit_revision_interaction',
        revisionInteraction: revisionDraftInteraction,
        buildExecutionScope: workflowBuildScope,
        titleFrom: `正式产物：${revisionDraftInteraction.artifactKey}`,
        conversation: false
      })
    }
    if (conversation && clarificationMode === 'coding_clarification') {
      const answer = answers.coding_clarification
      if (typeof answer !== 'string' || !answer.trim() || loading || workspaceBusy) return false
      return sendWorkflowMessage(answer.trim(), {
        ...codingClarificationOptions(workflow, answer),
        titleFrom: originalRequest
      })
    }
    if (conversation && clarificationMode === 'coding_scope_confirmation') {
      return sendWorkflowMessage(
        handoffApproved
          ? '用户已确认扩大代码范围，请继续执行原修改。'
          : '用户未批准扩大代码范围，本次修改已停止。',
        {
          originalRequest,
          conversation: true,
          conversationApprovedPaths: handoffApproved ? codingRequestedPaths(workflow) : [],
          conversationHandoffDecision: handoffApproved ? 'approved' : 'rejected',
          titleFrom: originalRequest || '二次修改范围确认'
        }
      )
    }
    if (conversation && clarificationMode === 'implementation_fix_confirmation') {
      return sendWorkflowMessage(
        implementationFixApproved
          ? '用户已确认该需求理解，按整理后的需求继续修改。'
          : '用户取消了本次实现修改。',
        {
          originalRequest,
          conversation: true,
          conversationHandoffDecision: implementationFixApproved ? 'approved' : 'rejected',
          titleFrom: originalRequest || '需求理解确认'
        }
      )
    }
    if (!conversation && clarificationMode === 'build_task_plan_confirmation') {
      const action = buildTaskPlanConfirmationAction(answers)
      if (!action || loading || workspaceBusy) return false
      const actionSessionKey = options?.sessionIdentity?.key || activeRuntimeKey || draftKey
      if (action.action === 'abandon') {
        if (!action.planningRunId || !/^[0-9a-f]{64}$/.test(action.draftDigest || '')) {
          setErrors((current) => ({
            ...current,
            [activeRuntimeKey || draftKey]:
              '当前待确认计划的确认信息不完整，请刷新后重试。'
          }))
          return false
        }
        return submitBuildTaskPlanAction(
          () =>
            sendWorkflowMessage(buildTaskPlanConfirmationMessage(action.action), {
              planControlAction: 'abandon',
              planControlRunId: workflow.runId,
              planningRunId: action.planningRunId,
              draftDigest: action.draftDigest,
              sessionIdentity: options?.sessionIdentity,
              titleFrom: '放弃 Build DAG',
              conversation: false
            }),
          actionSessionKey
        )
      }
      return submitBuildTaskPlanAction(
        () =>
          sendWorkflowMessage(buildTaskPlanConfirmationMessage(action.action), {
            clarificationAnswers: answers,
            originalRequest,
            resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
            buildExecutionScope: workflowBuildScope,
            resumeExecutionRunId: workflow.runId,
            onExecutionStarted: options?.onExecutionStarted,
            sessionIdentity: options?.sessionIdentity,
            titleFrom: action.action === 'regenerate' ? '重新生成 Build DAG' : 'Build DAG 确认',
            conversation: false
          }),
        actionSessionKey
      )
    }
    if (!conversation && clarificationMode === 'test_phase_confirmation') {
      const answer = answers.test_phase_confirmation
      const action =
        answer && typeof answer === 'object' && !Array.isArray(answer)
          ? String((answer as Record<string, unknown>).action || '')
          : ''
      if (
        action !== 'confirm' ||
        applicationLifecycle?.testEntryGate?.allowed !== true ||
        loading ||
        workspaceBusy ||
        testPhaseTransitionRunIdsRef.current.has(workflow.runId)
      ) {
        return false
      }
      testPhaseTransitionRunIdsRef.current.add(workflow.runId)
      const target = testPhaseConfirmationTarget(workflow)
      const targetId = target?.id || workflowBuildScope?.targetId
      let testSession: SessionIdentity
      try {
        testSession = await createTestSession({
          targetLabel: target?.label || '当前应用',
          pageId: target?.type === 'page' ? targetId : continuationPageId,
          apiContractId: workflowBuildScope?.apiContractId,
          endpointId: target?.type === 'endpoint' ? targetId : endpointScope?.targetId,
          endpointLabel: target?.label,
          entityId: target?.type === 'data_source' ? targetId : continuationEntityId,
          entityLabel: target?.label
        })
      } catch {
        testPhaseTransitionRunIdsRef.current.delete(workflow.runId)
        return false
      }
      let testExecutionAccepted = false
      const started = await sendWorkflowMessage(testPhaseConfirmationMessage(workflow), {
        onExecutionStarted: () => {
          testExecutionAccepted = true
          onEnterTestPhase()
        },
        clarificationAnswers: answers,
        originalRequest,
        resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
        buildExecutionScope: workflowBuildScope,
        resumeExecutionRunId: workflow.runId,
        sessionIdentity: testSession,
        titleFrom: '进入测试阶段',
        conversation: false
      })
      if (!testExecutionAccepted) {
        testPhaseTransitionRunIdsRef.current.delete(workflow.runId)
        await onRollbackTestSession(testSession, options?.sessionIdentity || activeSession)
      }
      return started && testExecutionAccepted
    }
    if (!conversation && clarificationMode === 'review_phase_confirmation') {
      const answer = answers.review_phase_confirmation
      const action =
        answer && typeof answer === 'object' && !Array.isArray(answer)
          ? String((answer as Record<string, unknown>).action || '')
          : ''
      const reviewMode =
        answer && typeof answer === 'object' && !Array.isArray(answer)
          ? String((answer as Record<string, unknown>).reviewMode || '')
          : ''
      if (
        action !== 'confirm' ||
        !['full', 'diff'].includes(reviewMode) ||
        loading ||
        workspaceBusy ||
        reviewPhaseTransitionRunIdsRef.current.has(workflow.runId)
      ) {
        return false
      }
      reviewPhaseTransitionRunIdsRef.current.add(workflow.runId)
      const target = testPhaseConfirmationTarget(workflow)
      const targetId = target?.id || workflowBuildScope?.targetId
      let reviewSession: SessionIdentity
      try {
        reviewSession = await createReviewSession({
          targetLabel: target?.label || '当前应用',
          pageId: target?.type === 'page' ? targetId : continuationPageId,
          apiContractId: workflowBuildScope?.apiContractId,
          endpointId: target?.type === 'endpoint' ? targetId : endpointScope?.targetId,
          endpointLabel: target?.label,
          entityId: target?.type === 'data_source' ? targetId : continuationEntityId,
          entityLabel: target?.label
        })
      } catch {
        reviewPhaseTransitionRunIdsRef.current.delete(workflow.runId)
        return false
      }
      // 会话创建成功后立即切换顶部阶段，避免等待审查 Agent 首帧造成视觉滞后。
      onEnterReviewPhase()
      const started = await sendWorkflowMessage(
        reviewMode === 'diff' ? '开始 Diff 审查' : '开始全量审查',
        {
          clarificationAnswers: answers,
          originalRequest,
          resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
          buildExecutionScope: workflowBuildScope,
          resumeExecutionRunId: workflow.runId,
          sessionIdentity: reviewSession,
          titleFrom: '进入审查阶段',
          conversation: false
        }
      )
      if (!started) reviewPhaseTransitionRunIdsRef.current.delete(workflow.runId)
      return started
    }
    if (!conversation && clarificationMode === 'acceptance_phase_confirmation') {
      const answer = answers.acceptance_phase_confirmation
      const action =
        answer && typeof answer === 'object' && !Array.isArray(answer)
          ? String((answer as Record<string, unknown>).action || '')
          : ''
      if (
        action !== 'confirm' ||
        loading ||
        workspaceBusy ||
        acceptancePhaseTransitionRunIdsRef.current.has(workflow.runId)
      ) {
        return false
      }
      acceptancePhaseTransitionRunIdsRef.current.add(workflow.runId)
      const target = testPhaseConfirmationTarget(workflow)
      const targetId = target?.id || workflowBuildScope?.targetId
      let acceptanceSession: SessionIdentity
      try {
        acceptanceSession = await preparePhaseTransitionSession(
          () =>
            createAcceptanceSession({
              targetLabel: target?.label || selectedPageLabel || '当前应用',
              pageId: target?.type === 'page' ? targetId : continuationPageId,
              apiContractId: workflowBuildScope?.apiContractId,
              endpointId: target?.type === 'endpoint' ? targetId : endpointScope?.targetId,
              endpointLabel: target?.label,
              entityId: target?.type === 'data_source' ? targetId : continuationEntityId,
              entityLabel: target?.label
            }),
          onEnterAcceptancePhase
        )
      } catch {
        acceptancePhaseTransitionRunIdsRef.current.delete(workflow.runId)
        return false
      }
      // 会话创建完成后用同一 AG-UI 请求恢复审查执行并运行验收子图。
      const started = await sendWorkflowMessage('正在启动项目准备验收', {
        clarificationAnswers: answers,
        originalRequest,
        resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
        buildExecutionScope: workflowBuildScope,
        resumeExecutionRunId: workflow.runId,
        sessionIdentity: acceptanceSession,
        titleFrom: '进入验收阶段',
        conversation: false
      })
      if (!started) acceptancePhaseTransitionRunIdsRef.current.delete(workflow.runId)
      return started
    }
    if (!conversation && clarificationMode === 'code_review_repair_confirmation') {
      const answer = answers.code_review_repair_confirmation
      const action =
        answer && typeof answer === 'object' && !Array.isArray(answer)
          ? String((answer as Record<string, unknown>).action || '')
          : ''
      if (
        action !== 'repair_all' ||
        loading ||
        workspaceBusy ||
        codeReviewRepairRunIdsRef.current.has(workflow.runId)
      ) {
        return false
      }
      codeReviewRepairRunIdsRef.current.add(workflow.runId)
      const started = await sendWorkflowMessage('开始一键修复扫描出的代码问题', {
        clarificationAnswers: answers,
        originalRequest,
        resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
        buildExecutionScope: workflowBuildScope,
        resumeExecutionRunId: workflow.runId,
        titleFrom: '一键修复代码审查问题',
        conversation: false
      })
      if (!started) codeReviewRepairRunIdsRef.current.delete(workflow.runId)
      return started
    }
    if (
      !conversation &&
      clarificationMode === 'api_design_required' &&
      answers.api_design_gate
    ) {
      const action = answers.api_design_gate
      const actionMessage = '确认当前 API 映射并开始检测。'
      if (loading || workspaceBusy) return false
      return sendWorkflowMessage(actionMessage, {
        clarificationAnswers: answers,
        originalRequest,
        resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
        selectedPageId: action.targetType === 'page' ? action.targetId : '',
        selectedApiContractId:
          action.targetType === 'endpoint' ? action.apiContractId : undefined,
        selectedEndpointId: action.targetType === 'endpoint' ? action.targetId : undefined,
        detailTargetType: action.targetType === 'application' ? undefined : action.targetType,
        buildExecutionScope: workflowBuildScope,
        titleFrom: actionMessage,
        conversation: false
      })
    }
    const continuationMessage = buildClarificationContinuationMessage(workflow, answers)
    if (!continuationMessage || loading || workspaceBusy) return false
    return sendWorkflowMessage(continuationMessage, {
      clarificationAnswers: answers,
      originalRequest,
      resumeReference: { runId: workflow.runId, threadId: workflow.threadId },
      selectedPageId: continuationEntityId ? '' : continuationPageId,
      selectedApiContractId: endpointScope?.apiContractId,
      selectedEndpointId: endpointScope?.targetId,
      selectedEntityId: continuationEntityId,
      detailTargetType: endpointScope
        ? 'endpoint'
        : continuationEntityId
          ? 'entity'
          : continuationPageId
            ? 'page'
            : undefined,
      buildExecutionScope: workflowBuildScope,
      resumeExecutionRunId:
        clarificationMode === 'unit_test_confirmation' ||
        clarificationMode === 'frontend_performance_confirmation'
          ? workflow.runId
          : undefined,
      titleFrom: originalRequest || '补充需求确认',
      conversation,
      conversationConfirmScopeBeforeExecution:
        conversation ? clarification?.confirmScopeBeforeExecution === true : undefined
    })
  }

  /** 以用户选择的页面实现契约作为主 Workflow 开发起点。 */
  const handlePageDevelopment = async (
    request: import('../../../service/pageArtifacts').PageDevelopmentRequest, label: string, stage?: PageDevelopmentRuntime['stage']
  ): Promise<boolean> => {
    const target = request.pageId === undefined
      ? { type: 'endpoint' as const, apiContractId: request.apiContractId, endpointId: request.endpointId, label }
      : { type: 'page' as const, pageId: request.pageId, label }
    const identity = await ensureDevelopmentSession(target)
    const title = `开发${request.endpointId ? '接口' : '页面'}：${label}`
    return sendWorkflowMessage(title, {
      pageDevelopment: request, pageDevelopmentStage: stage, conversation: false, executionThreadId: randomUUID(),
      selectedPageId: request.pageId || '', selectedApiContractId: request.apiContractId || '', selectedEndpointId: request.endpointId || '',
      detailTargetType: target.type,
      buildExecutionScope: request.endpointId
        ? { type: 'endpoint', targetId: request.endpointId, apiContractId: request.apiContractId }
        : { type: 'page', targetId: request.pageId },
      sessionIdentity: identity, titleFrom: title
    })
  }

  /** 以用户选择的页面实现契约作为主 Workflow 开发起点。 */
  const handleStartDetailConfirmation = async (
    selectedPageId: string,
    pageLabel: string,
    _hasDetailPlan?: boolean,
    templateParams?: {
      templateId?: string
      templateName?: string
      templateSourcePath?: string
    },
    reuseCurrentSession = false
  ): Promise<boolean> => {
    if (!selectedPageId || loading || workspaceBusy) return false
    if (reuseCurrentSession && activeSession?.workbenchPhase !== 'development') return false
    // 下一步引导保留可见会话和历史，但每个目标使用独立 Graph 线程与原有开发门禁。
    const identity = reuseCurrentSession ? await ensureActiveSession() : await ensureDevelopmentSession({
      type: 'page',
      pageId: selectedPageId,
      label: pageLabel
    })
    return sendWorkflowMessage(`开始开发页面：${pageLabel}`, {
      conversation: false,
      executionThreadId: randomUUID(),
      selectedPageId,
      selectedApiContractId: '',
      selectedEndpointId: '',
      buildExecutionScope: { type: 'page', targetId: selectedPageId },
      detailTargetType: 'page',
      sessionIdentity: identity,
      titleFrom: `开发页面：${pageLabel}`,
      ...(templateParams?.templateSourcePath
        ? {
            pageTemplate: {
              id: templateParams.templateId,
              name: templateParams.templateName,
              sourcePath: templateParams.templateSourcePath
            }
          }
        : {})
    })
  }

  /** 以用户选择的具体 endpoint 作为开发就绪检查起点。 */
  const handleStartEndpointDevelopment = async (target: {
    apiContractId?: string
    endpointId: string
    endpointLabel: string
    hasDetailPlan?: boolean
    reuseCurrentSession?: boolean
  }): Promise<boolean> => {
    if (!target.apiContractId || !target.endpointId || loading || workspaceBusy) return false
    if (target.reuseCurrentSession && activeSession?.workbenchPhase !== 'development') return false
    // 从结束/完成引导启动接口时仅追加本轮显式目标，不改写会话创建时的元数据。
    const identity = target.reuseCurrentSession ? await ensureActiveSession() : await ensureDevelopmentSession({
      type: 'endpoint',
      apiContractId: target.apiContractId,
      endpointId: target.endpointId,
      label: target.endpointLabel
    })
    return sendWorkflowMessage(`开始开发接口：${target.endpointLabel}`, {
      conversation: false,
      executionThreadId: randomUUID(),
      selectedApiContractId: target.apiContractId,
      selectedEndpointId: target.endpointId,
      selectedPageId: '',
      detailTargetType: 'endpoint',
      buildExecutionScope: {
        type: 'endpoint',
        targetId: target.endpointId,
        apiContractId: target.apiContractId
      },
      endpointLabel: target.endpointLabel,
      sessionIdentity: identity,
      titleFrom: `开发接口：${target.endpointLabel}`
    })
  }

  /** 在当前通用历史会话中以独立 execution 启动实体数据源绑定。 */
  const handleStartEntityDetailConfirmation = async (target: {
    entityId: string
    entityLabel: string
    hasDetailPlan?: boolean
  }): Promise<boolean> => {
    if (!target.entityId || loading || workspaceBusy) return false
    const identity = await ensureActiveSession()
    return sendWorkflowMessage(
      `${target.hasDetailPlan ? '查看实体数据源绑定' : '开始实体数据源绑定'}：${target.entityLabel}`,
      {
        selectedEntityId: target.entityId,
        selectedEntityLabel: target.entityLabel,
        selectedPageId: '',
        selectedApiContractId: '',
        selectedEndpointId: '',
        detailTargetType: 'entity',
        executionThreadId: randomUUID(),
        buildExecutionScope: { type: 'data_source', targetId: target.entityId },
        sessionIdentity: identity,
        titleFrom: `实体数据源绑定：${target.entityLabel}`
      }
    )
  }

  /** 通过结构化验收动作继续 acceptance 节点，禁止普通文本冒充验收通过。 */
  const handleAcceptPreview = async (): Promise<boolean> => {
    const workflow = currentAcceptanceWorkflow(
      activeRuntimeKey ? liveWorkflows[activeRuntimeKey] : undefined,
      applicationLifecycle,
      activeSession
    )
    if (!workflow || loading || workspaceBusy) return false
    // 冷恢复时 checkpoint 可能仍携带启动中的 lifecycle；验收门以已核对的当前登记为准。
    return handleSubmitClarification(
      { ...workflow, summary: { ...workflow.summary, lifecycle: applicationLifecycle } },
      { page_acceptance: 'accepted' }
    )
  }

  /** 在原审查会话和执行范围内重新调用失败的扫描或修复模型子步骤。 */
  const handleRetryCodeReview = async (retryAdvice?: string): Promise<void> => {
    if (!activeWorkflow || !workflowCodeReviewRetry(activeWorkflow) || loading || workspaceBusy) {
      return
    }
    const execution = planExecutionForPage(activeWorkflow.summary.lifecycle, selectedPageId, {
      runId: activeWorkflow.runId,
      threadId: activeWorkflow.threadId
    })
    await sendWorkflowMessage('重试当前代码审查请求。', {
      resumeReference: { runId: activeWorkflow.runId, threadId: activeWorkflow.threadId },
      resumeExecutionRunId: execution?.runId || activeWorkflow.runId,
      selectedPageId: workflowSelectedPageId(activeWorkflow) || selectedPageId,
      buildExecutionScope: activeWorkflow.summary.buildExecutionScope,
      titleFrom: '重试代码审查',
      workflowAction: 'retry_code_review',
      ...(retryAdvice?.trim() ? { retryAdvice: retryAdvice.trim() } : {})
    })
  }

  /** 按指定节点恢复当前计划，保留原执行引用，并支持权限续接使用独立文案。 */
  const handleResumePlan = async (
    workflowDebug?: WorkflowDebugOptions,
    authorizationAction?: string
  ): Promise<void> => {
    if (!activeWorkflow || !workflowDebug?.resumeFrom || loading || workspaceBusy) return
    const messages = getSessionMessages(activeRuntimeKey || draftKey)
    const lifecycle = applicationLifecycleRef.current
    const source =
      workflowDebugResumeSource(activeWorkflow, messages, lifecycle, workflowDebug.resumeFrom) ||
      activeWorkflow
    const execution = planExecutionContextForRun(lifecycle, {
      runId: source.runId,
      threadId: source.threadId
    }).execution
    const ended = Boolean(workflowDebugEndedControl(activeWorkflow, messages, lifecycle))
    await sendWorkflowMessage(
      authorizationAction || `从 ${workflowDebug.resumeFrom} 节点继续执行 workflow 调试。`,
      {
        // 自由输入关闭或从权限续接按钮触发时，保留用户草稿。
        clearDraft: !conversationInputDisabled && !authorizationAction,
        // 已成功 End 的执行没有续接令牌；显式调试建立新 Run，只复用原业务 Graph 线程。
        resumeReference: ended ? undefined : { runId: source.runId, threadId: source.threadId },
        executionThreadId: source.threadId,
        // 仅当前 lifecycle 登记的执行能提供续接令牌，控制/失败消息的 Run ID 不能代替。
        resumeExecutionRunId: ended ? undefined : execution?.runId,
        selectedPageId: workflowSelectedPageId(source) || selectedPageId,
        titleFrom: authorizationAction || '从指定节点继续执行',
        workflowDebug
      }
    )
  }

  /** 通过同一 AG-UI 端点结束计划并释放生命周期中的工作区锁。 */
  const handleEndPlan = async (runId?: string, identity?: SessionIdentity): Promise<boolean> => {
    const execution = planExecutionForPage(activeWorkflow?.summary.lifecycle, selectedPageId, {
      runId: activeWorkflow?.runId,
      threadId: activeWorkflow?.threadId
    })
    const targetRunId = runId || (identity ? undefined : execution?.runId || activeWorkflow?.runId)
    const controlIdentity = identity || activeRun?.identity || matchingActiveSession || activeSession
    if (endingPlanRef.current || !targetRunId || !controlIdentity) return false
    endingPlanRef.current = true
    setEndingPlan(true)
    try {
      const detached = Boolean(identity && (!activeSession || !samePlanControlIdentity(identity, activeSession)))
      // End 是精确 Run 的清理操作，不能被普通写入只读锁静默拦截。
      // 当前仍有本地修复流时，先确认取消并等待落盘/finally 收口，避免结束回执被旧流覆盖。
      const finalization = runFinalizationRef.current[controlIdentity.key]?.promise
      if (finalization) {
        stopRequestedRef.current[controlIdentity.key] = true
        if (recoveringSourceRunId && !detached) {
          const cancellation = await cancelWorkflowRun(
            activeWorkflow?.threadId || controlIdentity.threadId,
            targetRunId,
            controlIdentity.workspaceRoot
          )
          if (!['cancelled', 'pending_confirmation', 'not_running'].includes(cancellation.status)) {
            stopRequestedRef.current[controlIdentity.key] = false
            throw new Error(cancellation.message || '尚未确认局部修复停止，请重试结束计划。')
          }
        } else {
          const session = agUiSessionsRef.current[controlIdentity.key]
          if (!session) throw new Error('无法确认当前本地运行已停止，请重试结束计划。')
          await session.stop().catch((error) => {
            stopRequestedRef.current[controlIdentity.key] = false
            throw error
          })
        }
        await finalization
      }
      const endedSessionKeys = Array.from(
        new Set(
          (identity ? [controlIdentity.key] : [activeRuntimeKey, controlIdentity.key, draftKey]).filter((key): key is string =>
            Boolean(key)
          )
        )
      )

      // 只有 Backend 返回成功的权威 lifecycle 后，前端才标记结束并解锁计划输入。
      const planControlRequest = createPlanControlRequestGuard(controlIdentity, targetRunId)
      // 左侧可结束隐藏会话的当前任务；原流已完成保存，结束回执只更新对应执行与生命周期。
      const detachedResult = detached ? await new AgUiChatSession(
        agUiSessionsRef.current[controlIdentity.key]?.threadId || controlIdentity.threadId
      ).sendMessage('结束当前计划。', {
        workspaceRoot: controlIdentity.workspaceRoot, application, editorMode: controlIdentity.editorMode,
        conversation: false, planControlAction: 'end', planControlRunId: targetRunId,
        onApplicationLifecycle: onApplicationLifecycleChange
      }) : undefined
      const ended = detached ? detachedResult?.workflow?.summary.status === 'completed'
        : await sendWorkflowMessage('结束当前计划。', {
        planControlAction: 'end',
        planControlRunId: targetRunId,
        selectedPageId,
        sessionIdentity: controlIdentity,
        planControlRequest,
        titleFrom: '结束计划'
      })
      if (
        !ended ||
        (!detached && !isCurrentPlanControlRequest(
          planControlRequest,
          planControlRequestRef.current,
          activePlanControlContextRef.current
        )) ||
        endedSessionKeys.length === 0
      ) {
        return false
      }
      setEndedPlanSessionKeys((current) => {
        const next = { ...current }
        endedSessionKeys.forEach((key) => {
          next[key] = true
        })
        return next
      })
      // 成功结束只清理本次会话持有的恢复错误，失败回执和其它会话不受影响。
      setRecoveryErrors((current) => {
        const next = { ...current }
        endedSessionKeys.forEach((key) => {
          delete next[key]
        })
        return next
      })
      return true
    } catch (error) {
      setRecoveryErrorForSession(
        controlIdentity.key,
        error instanceof Error ? error.message : '结束计划失败，请重试。'
      )
      return false
    } finally {
      endingPlanRef.current = false
      setEndingPlan(false)
    }
  }

  return {
    activeWorkflow,
    // 实时及服务端 checkpoint 投影独立暴露，历史消息只负责回看，不能裁决底部运行状态。
    runtimeWorkflow: activeRuntimeKey ? liveWorkflows[activeRuntimeKey] : undefined,
    connectionState,
    lifecycleSyncError,
    sessionStatusReady: sessionStatus.ready,
    sessionStatusError: sessionStatus.error,
    workbenchRefreshConnection,
    conversationRunning,
    error,
    handleAcceptPreview,
    handleContinueRevisionBuild,
    handleExecuteRecoveryAction,
    handleRetryCodeReview,
    handleRetryBuildTask,
    handleRepairBuildTask,
    handleEndPlan,
    handleResumePlan,
    handleSend,
    handleStartEndpointDevelopment,
    handleStartEntityDetailConfirmation,
    handleStartDetailConfirmation,
    handlePageDevelopment,
    /** 全应用测试入口不依赖开发会话或临时待确认卡。 */
    handleStartApplicationTesting: () => startApplicationTesting({
      gate: applicationLifecycleRef.current?.testEntryGate, source: activeSession,
      createSession: createTestSession, send: sendWorkflowMessage,
      enter: onEnterTestPhase, rollback: onRollbackTestSession
    }),
    handleSubmitClarification,
    loading,
    planEnded,
    endingPlan,
    phaseExecution,
    sessionExecutionLocked,
    sessionRunStates,
    stopping,
    workspaceBusy,
    recoveryRunning: Boolean(recoveringSourceRunId),
    recoveryError,
    refreshExecutionRecoveryLifecycle,
    retryCurrentRecovery
  }
}

function latestWorkflow(messages: AgentChatMessage[]): WorkflowRunPayload | undefined {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const workflow = messages[index].workflow
    if (workflow) return workflow
  }
  return undefined
}

/** 从服务端 checkpoint 的配置卡读取动作参数，拒绝客户端伪造或缺失的续跑身份。 */
function configPrerequisiteSubmission(
  workflow: WorkflowRunPayload,
  answers: ClarificationAnswers
): { action: 'apply'; requestId: string; changes: ConfigChanges } | { action: 'cancelled'; requestId: string } | undefined {
  const answer = answers.application_config_prerequisite
  const clarification = workflowClarification(workflow) as Record<string, unknown> | undefined
  const pending = clarification?.configPrerequisite
  if (!answer || typeof answer !== 'object' || Array.isArray(answer) || !pending || typeof pending !== 'object' || Array.isArray(pending)) return undefined
  const action = String((answer as Record<string, unknown>).action || '')
  const requestId = String((pending as Record<string, unknown>).requestId || '')
  if (!requestId) return undefined
  if (action === 'cancelled') return { action: 'cancelled', requestId }
  const changes = (answer as Record<string, unknown>).changes
  if (action !== 'apply' || !changes || typeof changes !== 'object' || Array.isArray(changes)) return undefined
  return { action: 'apply', requestId, changes: changes as ConfigChanges }
}

function omitKey<T>(record: Record<string, T>, key: string): Record<string, T> {
  const next = { ...record }
  delete next[key]
  return next
}

function workflowDebugMessage(workflowDebug?: WorkflowDebugOptions): string {
  if (!workflowDebug?.enabled || !workflowDebug.resumeFrom) return ''
  return `从 ${workflowDebug.resumeFrom} 节点继续执行 workflow 调试。`
}

function isAbortedStreamError(error: unknown): boolean {
  const inspected = new Set<unknown>()
  let current = error

  while (current && typeof current === 'object' && !inspected.has(current)) {
    inspected.add(current)
    const candidate = current as { name?: unknown; message?: unknown; cause?: unknown }
    const name = typeof candidate.name === 'string' ? candidate.name.toLowerCase() : ''
    const message = typeof candidate.message === 'string' ? candidate.message.toLowerCase() : ''
    if (name === 'aborterror' || message.includes('aborted') || message.includes('aborterror')) {
      return true
    }
    current = candidate.cause
  }

  return false
}

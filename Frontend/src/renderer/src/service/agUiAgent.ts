import { displayWorkflowSummary } from "../../../shared/workflowPresentation"
import { readAuthorizationBootstrap } from './authorizationBootstrap'
export type { WorkflowAuthorizationBootstrap } from './authorizationBootstrap'
export { readAuthorizationBootstrap } from './authorizationBootstrap'
import { randomUUID } from '@ag-ui/client'
import { compactWorkflowEvents } from '../../../shared/workflowEventProjection'
import { readArtifactReferences } from '../../../shared/workflowArtifactReference'
import type { ArtifactReference } from '../../../shared/workflowArtifactReference'
import type { AgentSubscriber, HttpAgent } from '@ag-ui/client'
import type { Message } from '@ag-ui/core'
import { createAgUiHttpAgent } from './authentication'
import { parseRecoveryFailureDiagnostic } from './recoveryActionPlan'
import { readWorkspaceToolActivity } from './workspaceToolActivity'
import { appendTechnicalPlanningStep, retainTechnicalPlanningOutput } from './technicalPlanningOutput'
import { appendRequirementThinking, retainRequirementThinking } from './requirementThinkingOutput'
import { beginDevelopmentProcess, endDevelopmentProcess, receiveDevelopmentProcess, receiveDevelopmentTestProcess } from './developmentProcess'
import type {
  ApplicationConfig,
  ApplicationPlanningInteraction,
  ApplicationLifecycle,
  EditorMode,
  WorkflowClarificationAnswers,
  WorkflowConfirmationArtifact,
  WorkflowBuildExecutionScope,
  WorkflowBuildToolActivity,
  WorkflowDebugOptions,
  WorkflowAction,
  WorkflowEvent,
  WorkflowProjectPlanUpdate,
  WorkflowRevisionDraftInteraction,
  WorkflowRunPayload,
  WorkspaceCodeChangeSet,
  InspectedElementContext
} from '../typings'

export type SendWorkflowMessageOptions = {
  pageDevelopment?: import('./pageArtifacts').PageDevelopmentRequest
  applicationPlanningRecovery?: { action: 'continue'; workspaceRoot: string; applicationId: string }
  workspaceRoot?: string
  sessionId?: string
  editorMode: EditorMode
  application?: ApplicationConfig
  clarificationAnswers?: WorkflowClarificationAnswers
  applicationPlanningInteraction?: ApplicationPlanningInteraction
  technicalPlanningConversation?: import('./technicalPlanningConversation').TechnicalPlanningMessage
  editedRequirementSpec?: Record<string, unknown>
  requirementSpecFeedback?: string
  retryAdvice?: string
  originalRequest?: string
  selectedSkillNames?: string[]
  selectedPageId?: string
  selectedApiContractId?: string
  selectedEndpointId?: string
  selectedEntityId?: string
  detailTargetType?: 'page' | 'endpoint' | 'entity'
  buildExecutionScope?: WorkflowBuildExecutionScope
  workflowAction?: WorkflowAction
  revisionRequest?: Record<string, unknown>
  revisionContinuation?: {
    changeId: string
    planningThreadId: string
  }
  revisionInteraction?: WorkflowRevisionDraftInteraction
  workflowDebug?: WorkflowDebugOptions
  resumeReference?: { runId: string; threadId: string }
  workflowScope?: string
  buildTaskRetry?: import('./buildTaskRetry').BuildTaskRetryRequest
  buildTaskRepair?: import('./buildTaskRepair').BuildTaskRepairRequest
  executionRecovery?:
    | ({ action: 'execute'; incidentId: string; actionId: string } & { retryAdvice?: string })
    | ({ action: 'retry_current_failure'; sourceRunId: string } & { retryAdvice?: string })
    | { action: 'continue'; sourceRunId: string }
  onContent?: (content: string) => void
  onApplicationLifecycle?: (lifecycle: ApplicationLifecycle) => void
  onWorkflow?: (workflow: WorkflowRunPayload) => void
  onToolCalls?: (toolCalls: ToolCallRecord[]) => void
  onProcessSteps?: (steps: ProcessStepRecord[]) => void
  planControlAction?: 'stop' | 'end' | 'abandon'
  planControlRunId?: string
  planningRunId?: string
  draftDigest?: string
  resumeExecutionRunId?: string
  pageTemplate?: {
    id?: string
    name?: string
    sourcePath?: string
  }
  conversation?: boolean
  conversationTarget?:
    | {
        type: 'page'
        pageId: string
        artifact?: 'ui-design'
      }
    | {
        type: 'endpoint'
        apiContractId: string
        endpointId: string
        artifact?: 'api-contract'
      }
  conversationElementContext?: InspectedElementContext
  conversationApprovedPaths?: string[]
  conversationHandoffDecision?: 'approved' | 'rejected'
  conversationImpactInteractionId?: string
  conversationConfigRequestId?: string
  conversationConfigDecision?: 'applied' | 'cancelled'
  conversationConfirmScopeBeforeExecution?: boolean
}

/** 将已选 DOM 的源码文件和行号直接附加到普通二次修改需求。 */
export function appendElementContextToConversationPrompt(
  message: string,
  context?: InspectedElementContext
): string {
  if (!context) return message
  const sourcePath = context.sourcePath.replace(/^\/+/, '')
  const frontendPath = `frontend/${sourcePath}`
  return `${message}\n\n代码实现位于${frontendPath}文件 的${context.line}行附近处，请参考${frontendPath}文件 的${context.line}行附近处的相关代码实现进行修改。`
}

/** 构建 `/workflow/run` 的 AG-UI forwardedProps，集中维护技能、控制和恢复字段。 */
export function buildWorkflowForwardedProps(
  options: SendWorkflowMessageOptions
): Record<string, unknown> {
  return {
    workspaceRoot: options.workspaceRoot,
    sessionId: options.sessionId,
    editorMode: options.editorMode,
    application: options.application,
    pageDevelopment: options.pageDevelopment,
    clarificationAnswers: options.clarificationAnswers,
    applicationPlanningInteraction: options.applicationPlanningInteraction,
    applicationPlanningRecovery: options.applicationPlanningRecovery,
    technicalPlanningConversation: options.technicalPlanningConversation,
    editedRequirementSpec: options.editedRequirementSpec,
    requirementSpecFeedback: options.requirementSpecFeedback,
    retryAdvice: options.retryAdvice,
    originalRequest: options.originalRequest,
    selectedSkillNames: options.selectedSkillNames,
    selectedPageId: options.selectedPageId,
    selectedApiContractId: options.selectedApiContractId,
    selectedEndpointId: options.selectedEndpointId,
    selectedEntityId: options.selectedEntityId,
    detailTargetType: options.detailTargetType,
    workflowAction: options.workflowAction,
    revisionRequest: options.revisionRequest,
    revisionContinuation: options.revisionContinuation,
    revisionInteraction: options.revisionInteraction,
    workflowDebug: options.workflowDebug,
    resumeFrom: options.workflowDebug?.enabled ? options.workflowDebug.resumeFrom : undefined,
    buildExecutionScope:
      options.buildExecutionScope ||
      (options.workflowDebug?.enabled ? options.workflowDebug.buildExecutionScope : undefined),
    resumeReference: options.resumeReference,
    workflowScope: options.workflowScope,
    executionRecovery: options.executionRecovery,
    buildTaskRetry: options.buildTaskRetry,
    buildTaskRepair: options.buildTaskRepair,
    planControlAction: options.planControlAction,
    planControlRunId: options.planControlRunId,
    planningRunId: options.planningRunId,
    draftDigest: options.draftDigest,
    resumeExecutionRunId: options.resumeExecutionRunId,
    pageTemplate: options.pageTemplate,
    conversation: options.conversation
      ? {
          workspaceRoot: options.workspaceRoot,
          selectedSkillNames: options.selectedSkillNames,
          ...(options.resumeExecutionRunId !== undefined
            ? { resumeExecutionRunId: options.resumeExecutionRunId }
            : {}),
          ...(options.conversationTarget !== undefined
            ? { target: options.conversationTarget }
            : {}),
          ...(options.conversationElementContext !== undefined
            ? { elementContext: options.conversationElementContext }
            : {}),
          ...(options.originalRequest !== undefined
            ? { originalRequest: options.originalRequest }
            : {}),
          ...(options.conversationApprovedPaths !== undefined
            ? { approvedPaths: options.conversationApprovedPaths }
            : {}),
          ...(options.conversationHandoffDecision !== undefined
            ? { handoffDecision: options.conversationHandoffDecision }
            : {}),
          ...(options.conversationImpactInteractionId !== undefined
            ? { impactInteractionId: options.conversationImpactInteractionId }
            : {}),
          ...(options.conversationConfigRequestId !== undefined
            ? { configRequestId: options.conversationConfigRequestId }
            : {}),
          ...(options.conversationConfigDecision !== undefined
            ? { configDecision: options.conversationConfigDecision }
            : {}),
          ...(options.conversationConfirmScopeBeforeExecution !== undefined
            ? { confirmScopeBeforeExecution: options.conversationConfirmScopeBeforeExecution }
            : {})
        }
      : undefined
  }
}

export type AgUiChatResult = {
  threadId: string
  runId: string
  answer: string
  workflow?: WorkflowRunPayload
  toolCalls: ToolCallRecord[]
  processSteps: ProcessStepRecord[]
  assistantMessage?: Message
}

export class AgUiRunError extends Error {
  readonly code?: string
  readonly workflow?: WorkflowRunPayload
  readonly toolCalls: ToolCallRecord[]
  readonly processSteps: ProcessStepRecord[]

  /** 保存 AG-UI RUN_ERROR 携带的最终 Workflow 快照，供消息层持久化失败结果。 */
  constructor(
    message: string,
    options: {
      code?: string
      workflow?: WorkflowRunPayload
      toolCalls?: ToolCallRecord[]
      processSteps?: ProcessStepRecord[]
    } = {}
  ) {
    super(message)
    this.name = 'AgUiRunError'
    this.code = options.code
    this.workflow = options.workflow
    this.toolCalls = options.toolCalls || []
    this.processSteps = options.processSteps || []
  }
}

export type ToolCallRecord = {
  id: string
  name: string
  args: string
  result?: string
  status: 'running' | 'completed'
}

export type IntegrationTestCheckRecord = {
  id: string
  name: string
  status: 'running' | 'passed' | 'skipped' | 'failed'
  required: boolean
  advisory?: boolean
  evidence?: string
  errorLogReferences?: ArtifactReference[]
  activeToolActivity?: WorkflowBuildToolActivity
  passedTests?: number
  totalTests?: number
  performanceScores?: {
    performance?: number
    accessibility?: number
    bestPractices?: number
    seo?: number
  }
  performanceMetrics?: {
    fcp?: number
    lcp?: number
    tbt?: number
    cls?: number
    si?: number
  }
  reportPath?: string
}

export type DagGenerationRunStatus = 'active' | 'failed' | 'cancelled'

export type DagGenerationPhase =
  | 'preparing'
  | 'generating_units'
  | 'global_check'
  | 'assembling'
  | 'validating'
  | 'persisting_pending'

export type DagGenerationParticipation =
  | 'not_required'
  | 'reuse_only'
  | 'generate_only'
  | 'reuse_and_generate'
  | 'prerequisite_only'
  | 'structural_only'

export type DagGenerationStrategy =
  | 'not_required'
  | 'structural_only'
  | 'prerequisite_only'
  | 'reuse_only'
  | 'deterministic'
  | 'model'

export type DagGenerationUnitStatus =
  | 'not_required'
  | 'pending'
  | 'generating'
  | 'validating'
  | 'candidate_ready'
  | 'round_exhausted'
  | 'aborted'

export type DagGenerationIssueRecord = {
  code: string
  level: string
  category: string
  unitIds: string[]
  retryUnitIds: string[]
  retryable: boolean
  message: string
}

export type DagGenerationUnitRecord = {
  id: string
  displayName?: string
  kind: string
  participation: DagGenerationParticipation
  generationStrategy: DagGenerationStrategy
  status: DagGenerationUnitStatus
  generationRound: number
  attemptInRound: number
  localAttemptLimit: number
  totalAttempts: number
  retainedTaskCount: number
  reusableCapabilityCount: number
  candidateTaskCount: number
  issues: DagGenerationIssueRecord[]
}

export type DagGenerationSummary = {
  unitCount: number
  readyUnitCount: number
  pendingUnitCount: number
  activeUnitCount: number
  roundExhaustedUnitCount: number
  abortedUnitCount: number
  retainedTaskCount: number
  candidateTaskCount: number
  unitIssueCount: number
  globalIssueCount: number
  failureIssueCount: number
}

export type DagGenerationSnapshot = {
  schemaVersion: 'dag-generation.v1'
  planningRunId: string
  revision: number
  status: DagGenerationRunStatus
  phase: DagGenerationPhase
  globalRepairRound: number
  globalRepairLimit: number
  units: DagGenerationUnitRecord[]
  globalIssues: DagGenerationIssueRecord[]
  summary: DagGenerationSummary
}

const DAG_GENERATION_RUN_STATUSES = new Set<string>(['active', 'failed', 'cancelled'])
const DAG_GENERATION_PHASES = new Set<string>([
  'preparing',
  'generating_units',
  'global_check',
  'assembling',
  'validating',
  'persisting_pending'
])
const DAG_GENERATION_PARTICIPATIONS = new Set<string>([
  'not_required',
  'reuse_only',
  'generate_only',
  'reuse_and_generate',
  'prerequisite_only',
  'structural_only'
])
const DAG_GENERATION_STRATEGIES = new Set<string>([
  'not_required',
  'structural_only',
  'prerequisite_only',
  'reuse_only',
  'deterministic',
  'model'
])
const DAG_GENERATION_UNIT_STATUSES = new Set<string>([
  'not_required',
  'pending',
  'generating',
  'validating',
  'candidate_ready',
  'round_exhausted',
  'aborted'
])

export type WorkspaceInspectionPathItem = {
  path: string
  kind: string
}

export type CodeGraphDistribution = {
  kind: string
  count: number
}

export type CodeGraphSymbolPreview = {
  name: string
  kind: string
  language: string
  path: string
  lineStart: number
  lineEnd: number
}

export type WorkspaceInspectionSnapshot = {
  schemaVersion: string
  revision: string
  cacheHit: boolean
  fileManifest: {
    totalFiles: number
    sourceFiles: number
    truncated: boolean
  }
  techStack: string[]
  projectRoots: WorkspaceInspectionPathItem[]
  entrypoints: WorkspaceInspectionPathItem[]
  codeGraph: {
    provider: string
    providerVersion?: string
    status?: string
    available: boolean
    buildType?: string
    filesIndexed?: number
    symbolsIndexed?: number
    relationsIndexed?: number
    languages?: string[]
    nodesByKind?: CodeGraphDistribution[]
    relationsByKind?: CodeGraphDistribution[]
    sampleSymbols?: CodeGraphSymbolPreview[]
    warningCount?: number
    warnings?: string[]
    message?: string
    durationMs?: number
    cacheHit?: boolean
  }
}

export type WorkspaceInspectionProgress = {
  stage: string
  status: string
  message: string
  filesDiscovered: number
  filesIndexed: number
  symbolsIndexed: number
  relationsIndexed: number
  cacheHit: boolean
}

export type ProcessStepRecord = {
  authorizationBootstrap?: import('./authorizationBootstrap').WorkflowAuthorizationBootstrap
  id: string
  kind: 'reasoning' | 'tool' | 'command' | 'workflow'
  status: 'running' | 'completed' | 'failed' | 'requires_user_input'
  title: string
  detail: string
  result?: string
  sequence: number
  appendDetail?: boolean
  checks?: IntegrationTestCheckRecord[]
  nodeName?: string
  attempt?: number
  iterationKind?: string
  buildExecutionSlice?: import('../typings').WorkflowBuildExecutionSlice
  dagGeneration?: DagGenerationSnapshot
  workspaceInspection?: WorkspaceInspectionSnapshot
  workspaceInspectionProgress?: WorkspaceInspectionProgress
  projectPlanUpdate?: WorkflowProjectPlanUpdate
}

const DEFAULT_AGENT_BASE_URL = 'http://127.0.0.1:8000'
const STOP_NATURAL_DRAIN_MS = 300
// 后端最多等待 30 秒真实退出，控制请求需留出传输和进程收尾余量。
const STOP_CONTROL_TIMEOUT_MS = 40_000
const STOP_TRANSPORT_DRAIN_MS = 800

export type WorkflowCancellationStatus =
  | 'cancelled'
  | 'pending_confirmation'
  | 'not_running'
  | 'cancel_timeout'
  | 'control_failed'

export type WorkflowCancellationResult = {
  status: WorkflowCancellationStatus
  message: string
}

/** 通过对应 AG-UI 端点取消指定 Workflow Run，供刷新恢复后没有本地 SSE 句柄的运行使用。 */
export async function cancelWorkflowRun(
  threadId: string,
  targetRunId: string,
  workspaceRoot?: string,
  endpointUrl = getWorkflowUrl()
): Promise<WorkflowCancellationResult> {
  const cancellationAgent = createAgUiHttpAgent({
    url: endpointUrl,
    threadId
  })
  try {
    const result = await promiseWithTimeout(
      cancellationAgent.runAgent({
        forwardedProps: { cancelRunId: targetRunId, workspaceRoot }
      }),
      STOP_CONTROL_TIMEOUT_MS,
      '取消 Workflow 的控制请求超时，请重试。'
    )
    const control = objectValue(objectValue(result.result).workflowRunControl)
    const status = stringValue(control.status)
    if (['cancelled', 'pending_confirmation', 'not_running', 'cancel_timeout'].includes(status)) {
      return {
        status: status as WorkflowCancellationStatus,
        message: stringValue(control.message)
      }
    }
    return { status: 'control_failed', message: '取消响应缺少有效的最终状态，请重试。' }
  } catch (reason) {
    cancellationAgent.abortRun()
    return {
      status: 'control_failed',
      message: reason instanceof Error ? reason.message : '取消 Workflow 失败，请重试。'
    }
  }
}

/** 在限定时间内等待 Promise 收口，超时后返回 false 且不再追等原 Promise。 */
async function waitWithTimeout(
  promise: Promise<void> | undefined,
  timeoutMs: number
): Promise<boolean> {
  if (!promise) return true
  return new Promise<boolean>((resolve) => {
    let settled = false
    const finish = (completed: boolean): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(completed)
    }
    const timer = setTimeout(() => finish(false), timeoutMs)
    void promise.then(
      () => finish(true),
      () => finish(true)
    )
  })
}

/** 为取消控制请求增加独立超时，避免控制端点或网络永久占住 stop。 */
async function promiseWithTimeout<T>(
  promise: Promise<T>,
  timeoutMs: number,
  timeoutMessage: string
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let settled = false
    const finish = (callback: () => void): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      callback()
    }
    const timer = setTimeout(() => finish(() => reject(new Error(timeoutMessage))), timeoutMs)
    void promise.then(
      (value) => finish(() => resolve(value)),
      (reason) => finish(() => reject(reason))
    )
  })
}

/** 解析桌面端注入的 Backend 地址，并为独立开发页面提供本地默认地址。 */
function getAgentBaseUrl(): string {
  return (window.devAgentStudio?.agentBaseUrl || DEFAULT_AGENT_BASE_URL).replace(/\/$/, '')
}

/** 返回主工作流的 AG-UI 地址。 */
export function getWorkflowUrl(): string {
  return `${getAgentBaseUrl()}/workflow/run`
}

/** 返回自由对话 Graph 的 AG-UI 地址。 */
export function getConversationUrl(): string {
  return `${getAgentBaseUrl()}/conversation/run`
}

/** 返回 Planning Current Incident 使用的 Backend-authoritative action 地址。 */
export function getExecutionRecoveryActionUrl(): string {
  return `${getAgentBaseUrl()}/execution-recovery/execute`
}

export class AgUiChatSession {
  readonly threadId: string

  readonly endpointUrl: string
  private readonly cancellationEndpointUrl: string

  private activeAgent?: HttpAgent
  private activeRunId?: string
  private activeRunCompletion?: Promise<void>
  private resolveActiveRunCompletion?: () => void
  private rejectStoppedRun?: (reason: Error) => void
  private unresolvedServerRunId?: string
  private activeWorkspaceRoot?: string

  /** 创建可指向主 Workflow 或同协议独立 Graph 的 AG-UI 会话。 */
  constructor(threadId = randomUUID(), url = getWorkflowUrl(), cancellationUrl = url) {
    this.threadId = threadId
    this.endpointUrl = url
    this.cancellationEndpointUrl = cancellationUrl
  }

  /** 返回当前会话是否仍有本地活动运行或尚未确认退出的服务端运行。 */
  hasActiveRun(runId?: string): boolean {
    return runId
      ? this.activeRunId === runId || this.unresolvedServerRunId === runId
      : Boolean(this.activeRunId || this.unresolvedServerRunId)
  }

  /** 有限等待旧运行自然结束，否则由服务端确认退出后再收口本地 SSE。 */
  async stop(): Promise<void> {
    const runId = this.activeRunId || this.unresolvedServerRunId
    const activeAgent = this.activeAgent
    const activeRunCompletion = this.activeRunCompletion
    if (!runId) {
      activeAgent?.abortRun()
      return
    }
    if (
      this.unresolvedServerRunId !== runId &&
      (await waitWithTimeout(activeRunCompletion, STOP_NATURAL_DRAIN_MS))
    ) {
      return
    }

    const cancellation = await cancelWorkflowRun(this.threadId, runId, this.activeWorkspaceRoot, this.cancellationEndpointUrl)
    const serverStopped =
      cancellation.status === 'cancelled' ||
      cancellation.status === 'pending_confirmation' ||
      cancellation.status === 'not_running'
    if (serverStopped && this.unresolvedServerRunId === runId) {
      this.unresolvedServerRunId = undefined
    } else if (!serverStopped) {
      this.unresolvedServerRunId = runId
    }
    if (this.activeRunId === runId && this.activeAgent === activeAgent) {
      activeAgent?.abortRun()
    }
    const transportSettled = await waitWithTimeout(activeRunCompletion, STOP_TRANSPORT_DRAIN_MS)
    if (!serverStopped) {
      throw new Error(
        cancellation.message ||
          (cancellation.status === 'cancel_timeout'
            ? '上一轮 Workflow 未能在限定时间内停止，请重试。'
            : '无法确认上一轮 Workflow 已停止，请重试。')
      )
    }
    if (!transportSettled) {
      // 服务端已确认停止，但 SDK abort 可能没有结束原 Promise；让调用者真正进入 finally。
      if (this.activeRunId === runId && this.activeAgent === activeAgent) {
        const reason = new Error('Workflow 已停止。')
        reason.name = 'AbortError'
        this.rejectStoppedRun?.(reason)
      }
    }
  }

  /** 使用请求级 HttpAgent 发送当前消息，避免把本地会话历史和旧状态重复传输。 */
  async sendMessage(message: string, options: SendWorkflowMessageOptions): Promise<AgUiChatResult> {
    if (this.activeRunId || this.unresolvedServerRunId) {
      throw new Error('上一轮 Workflow 尚未确认停止，不能并发发送新的请求。')
    }
    const requestAgent = createAgUiHttpAgent({
      url: this.endpointUrl,
      threadId: this.threadId
    })
    const userMessageId = randomUUID()
    requestAgent.addMessage({
      id: userMessageId,
      role: 'user',
      content: message
    })

    let workflow: WorkflowRunPayload | undefined
    // 独立页面/API 请求首帧可能尚无 State；使用本次明确目标绑定展示，后续沿服务端范围。
    const developmentScope = options.pageDevelopment
      ? options.pageDevelopment.pageId !== undefined
        ? { type: 'page', targetId: options.pageDevelopment.pageId }
        : { type: 'endpoint', targetId: options.pageDevelopment.endpointId, apiContractId: options.pageDevelopment.apiContractId }
      : options.buildExecutionScope
    let toolCalls: ToolCallRecord[] = []
    let processSteps: ProcessStepRecord[] = []
    let runErrorMessage = ''
    let runErrorCode: string | undefined
    let runFinished = false
    let acceptingEvents = true
    let markdownUpdate: ReturnType<typeof setTimeout> | undefined
    const emitToolCalls = (nextToolCalls: ToolCallRecord[]): void => {
      toolCalls = nextToolCalls
      options.onToolCalls?.(toolCalls)
    }
    const subscriber: AgentSubscriber = {
      onCustomEvent: ({ event }) => {
        if (!acceptingEvents) return
        if (event.name === 'technical-planning.output') {
          const next = appendTechnicalPlanningStep(workflow, event.value)
          if (next && next !== workflow) {
            workflow = next
            // 正文只供手动展开查看，合并高频分片刷新；步骤变更仍立即交付完整内容。
            if (event.value?.kind === 'text') {
              markdownUpdate ??= setTimeout(() => {
                markdownUpdate = undefined
                if (acceptingEvents && workflow) options.onWorkflow?.(workflow)
              }, 100)
              return
            }
            clearTimeout(markdownUpdate)
            markdownUpdate = undefined
            options.onWorkflow?.(workflow)
          }
          return
        }
        if (event.name === 'requirements.output') {
          const prevStage = workflow?.requirementThinking?.stage
          const next = appendRequirementThinking(workflow, event.value)
          if (next && next !== workflow) {
            workflow = next
            const stageChanged = next.requirementThinking?.stage !== prevStage
            // 高频分片按 100ms 节流刷新；思考转正式输出或结束时立即交付头部状态切换。
            if (!event.value?.done && !stageChanged) {
              markdownUpdate ??= setTimeout(() => {
                markdownUpdate = undefined
                if (acceptingEvents && workflow) options.onWorkflow?.(workflow)
              }, 100)
              return
            }
            clearTimeout(markdownUpdate)
            markdownUpdate = undefined
            options.onWorkflow?.(workflow)
          }
          return
        }
        if (event.name === 'development-process') {
          receiveDevelopmentProcess(runId, event.value)
          return
        }
        if (event.name === 'build-task-retry' && event.value?.status === 'failed') {
          runErrorMessage = event.value.error?.message || '任务重试失败。'
          runErrorCode = 'BUILD_TASK_RETRY_REJECTED'
        }
        if (event.name === 'build-task-repair' && event.value?.status === 'failed') {
          runErrorMessage = event.value.error?.message || '任务修复失败。'
          runErrorCode = 'BUILD_TASK_REPAIR_REJECTED'
        }
        if (event.name === 'technical-planning-conversation' && event.value?.status === 'failed') {
          runErrorMessage = event.value.error?.message || '技术规划修改失败。'
        }
        if (event.name === 'application-lifecycle') {
          const lifecycle = readApplicationLifecycle(event.value)
          if (lifecycle) options.onApplicationLifecycle?.(lifecycle)
        }
        if (event.name === 'agent-process') {
          const step = readProcessStep(event.value)
          if (step) {
            receiveDevelopmentTestProcess(runId, step, workflow?.state?.buildExecutionScope || developmentScope)
            processSteps = mergeProcessStep(processSteps, step)
            options.onProcessSteps?.(processSteps)
          }
        }
        if (event.name === 'workflow-run') {
          workflow = reconcileWorkflowFailurePayload(workflow, readWorkflowPayload(event.value))
          if (workflow) {
            emitWorkflowLifecycle(workflow, options.onApplicationLifecycle)
            options.onWorkflow?.(workflow)
          }
        }
        if (event.name === 'conversation') {
          workflow = reconcileWorkflowFailurePayload(workflow, readWorkflowPayload(event.value))
          const step = readProcessStep(objectValue(event.value).processStep)
          if (step) {
            processSteps = mergeProcessStep(processSteps, step)
            options.onProcessSteps?.(processSteps)
          }
          if (workflow) {
            emitWorkflowLifecycle(workflow, options.onApplicationLifecycle)
            options.onWorkflow?.(workflow)
          }
        }
        if (event.name === 'llm.token') {
          // 规划模型 token 是内部 JSON 生成过程，只由 Workflow 事件驱动进度 UI，禁止写入聊天正文。
          const node = (event.value as { node?: string } | null)?.node || ''
          if (
            [
              'product_planning',
              'project_planning',
              'technical_planning',
              'technical_planning_begin',
              'technical_planning_generate',
              'technical_planning_commit',
              'technical_planning_confirm',
              'technical_planning_review'
            ].includes(node)
          ) {
            return
          }
        }
      },
      onStateSnapshotEvent: ({ event }) => {
        if (!acceptingEvents) return
        workflow = reconcileWorkflowFailurePayload(workflow, readWorkflowFromState(event.snapshot))
        if (workflow) {
          emitWorkflowLifecycle(workflow, options.onApplicationLifecycle)
          options.onWorkflow?.(workflow)
        }
      },
      onTextMessageContentEvent: ({ event, textMessageBuffer }) => {
        if (!acceptingEvents) return
        options.onContent?.(`${textMessageBuffer}${event.delta}`)
      },
      onTextMessageEndEvent: ({ textMessageBuffer }) => {
        if (!acceptingEvents) return
        options.onContent?.(textMessageBuffer)
      },
      onRunErrorEvent: ({ event }) => {
        if (!acceptingEvents) return
        endDevelopmentProcess(runId)
        // RUN_ERROR 是运行失败终态；HttpAgent 不会自动 reject，需要在会话边界显式抛出。
        runErrorMessage = event.message || 'Workflow 运行失败，请重试。'
        runErrorCode = event.code
      },
      onRunFinishedEvent: () => {
        if (!acceptingEvents) return
        endDevelopmentProcess(runId)
        // HTTP 流结束不等于节点完成；停服导致的提前 EOF 必须进入原连接错误路径。
        runFinished = true
      },
      onToolCallStartEvent: ({ event }) => {
        if (!acceptingEvents) return
        emitToolCalls(applyToolCallEvent(toolCalls, 'start', event))
      },
      onToolCallArgsEvent: ({ event }) => {
        if (!acceptingEvents) return
        emitToolCalls(applyToolCallEvent(toolCalls, 'args', event))
      },
      onToolCallEndEvent: ({ event }) => {
        if (!acceptingEvents) return
        emitToolCalls(applyToolCallEvent(toolCalls, 'end', event))
      },
      onToolCallResultEvent: ({ event }) => {
        if (!acceptingEvents) return
        emitToolCalls(applyToolCallEvent(toolCalls, 'result', event))
      }
    }

    const runId = randomUUID()
    beginDevelopmentProcess(runId, options.workspaceRoot || '')
    this.activeAgent = requestAgent
    this.activeRunId = runId
    this.activeWorkspaceRoot = options.workspaceRoot
    this.activeRunCompletion = new Promise((resolve) => {
      this.resolveActiveRunCompletion = resolve
    })
    let result: Awaited<ReturnType<HttpAgent['runAgent']>>
    const stoppedRun = new Promise<never>((_resolve, reject) => {
      this.rejectStoppedRun = reject
    })
    try {
      result = await Promise.race([requestAgent.runAgent(
        {
          runId,
          forwardedProps: buildWorkflowForwardedProps(options)
        },
        subscriber
      ), stoppedRun])
    } finally {
      // 收口后丢弃旧 transport 的迟到帧，防止覆盖暂停态或下一轮执行。
      acceptingEvents = false
      clearTimeout(markdownUpdate)
      endDevelopmentProcess(runId)
      this.finishActiveRun(runId, requestAgent)
    }
    if (runErrorMessage) {
      throw new AgUiRunError(runErrorMessage, {
        code: runErrorCode,
        workflow,
        toolCalls,
        processSteps
      })
    }
    // 映射检测、对话及一次性续接必须收到结束回执，提前断流不能伪装为检测成功。
    if (!runFinished && (options.pageDevelopment || options.clarificationAnswers?.api_design_gate || options.buildTaskRetry || options.buildTaskRepair || options.conversation || options.workflowAction === 'continue_revision_build' ||
      workflow?.state?.workflow_scope === 'conversation')) {
      throw new Error('未收到运行结束回执，当前任务结果尚未确认。请重新同步当前节点状态。')
    }
    const assistantMessage = result.newMessages.find(
      (newMessage) => newMessage.role === 'assistant'
    )
    workflow = reconcileWorkflowFailurePayload(workflow, readResultWorkflow(result.result))
    if (workflow) emitWorkflowLifecycle(workflow, options.onApplicationLifecycle)
    const answer =
      messageContentToText(assistantMessage?.content).trim() ||
      workflow?.summary?.message ||
      'Workflow run finished.'

    return {
      threadId: this.threadId,
      runId,
      answer,
      workflow,
      toolCalls,
      processSteps,
      assistantMessage
    }
  }

  /** 仅清理仍属于指定旧运行的本地状态，禁止晚到 cleanup 覆盖后续新运行。 */
  private finishActiveRun(runId: string, activeAgent?: HttpAgent): void {
    if (this.activeRunId !== runId || this.activeAgent !== activeAgent) return
    this.activeAgent = undefined
    this.activeRunId = undefined
    this.resolveActiveRunCompletion?.()
    this.activeRunCompletion = undefined
    this.resolveActiveRunCompletion = undefined
    this.rejectStoppedRun = undefined
  }
}

function mergeProcessStep(
  steps: ProcessStepRecord[],
  step: ProcessStepRecord
): ProcessStepRecord[] {
  const existingIndex = steps.findIndex((item) => item.id === step.id)
  const existing = existingIndex >= 0 ? steps[existingIndex] : undefined
  const dagGeneration = newerDagGenerationSnapshot(existing?.dagGeneration, step.dagGeneration)
  const mergedStep = {
    ...existing,
    ...step,
    detail: step.appendDetail
      ? `${existing?.detail || ''}${step.detail}`.slice(-24_000)
      : step.detail,
    appendDetail: false,
    sequence: existing?.sequence ?? step.sequence,
    ...(dagGeneration ? { dagGeneration } : {})
  }
  const next =
    existingIndex < 0
      ? [...steps, mergedStep]
      : steps.map((item, index) => (index === existingIndex ? mergedStep : item))
  return next.sort((left, right) => left.sequence - right.sequence)
}

/** 同一 PlanningRun 仅接受 revision 不低于当前值的完整快照。 */
export function newerDagGenerationSnapshot(
  current: DagGenerationSnapshot | undefined,
  incoming: DagGenerationSnapshot | undefined
): DagGenerationSnapshot | undefined {
  if (!current) return incoming
  if (!incoming) return current
  if (current.planningRunId !== incoming.planningRunId) return incoming
  return incoming.revision >= current.revision ? incoming : current
}

/** 解析后端传来的流程步骤，并忽略不符合协议的扩展字段。 */
function readProcessStep(value: unknown): ProcessStepRecord | undefined {
  const step = objectValue(value)
  const id = stringValue(step.id)
  const kind = stringValue(step.kind)
  const status = stringValue(step.status)
  if (!id || !['reasoning', 'tool', 'command', 'workflow'].includes(kind)) return undefined
  if (!['running', 'completed', 'failed', 'requires_user_input'].includes(status)) return undefined
  const checks = readIntegrationTestChecks(step.checks)
  const dagGeneration = readDagGenerationSnapshot(step.dagGeneration)
  const workspaceInspection = readWorkspaceInspectionSnapshot(step.workspaceInspection)
  const workspaceInspectionProgress = readWorkspaceInspectionProgress(
    step.workspaceInspectionProgress
  )
  return {
    id,
    kind: kind as ProcessStepRecord['kind'],
    status: status as ProcessStepRecord['status'],
    title: stringValue(step.title),
    detail: stringValue(step.detail),
    result: stringValue(step.result) || undefined,
    sequence: typeof step.sequence === 'number' ? step.sequence : 0,
    appendDetail: step.appendDetail === true,
    nodeName: stringValue(step.nodeName) || undefined,
    attempt: typeof step.attempt === 'number' ? step.attempt : undefined,
    iterationKind: stringValue(step.iterationKind) || undefined,
    buildExecutionSlice:
      step.buildExecutionSlice && typeof step.buildExecutionSlice === 'object'
        ? (step.buildExecutionSlice as import('../typings').WorkflowBuildExecutionSlice)
        : undefined,
    authorizationBootstrap: ['authorization_bootstrap', 'builtin_authorization_bootstrap'].includes(
      String(step.nodeName || '')
    )
      ? readAuthorizationBootstrap(step.authorizationBootstrap)
      : undefined,
    ...(checks ? { checks } : {}),
    ...(dagGeneration ? { dagGeneration } : {}),
    ...(workspaceInspection ? { workspaceInspection } : {}),
    ...(workspaceInspectionProgress ? { workspaceInspectionProgress } : {})
  }
}

/** 解析代码图扫描中的实时计数，供运行中的流程步骤原位更新。 */
function readWorkspaceInspectionProgress(value: unknown): WorkspaceInspectionProgress | undefined {
  const progress = objectValue(value)
  if (!Object.keys(progress).length) return undefined
  return {
    stage: boundedString(progress.stage, 80),
    status: boundedString(progress.status, 40),
    message: boundedString(progress.message, 300),
    filesDiscovered: nonNegativeInteger(progress.filesDiscovered),
    filesIndexed: nonNegativeInteger(progress.filesIndexed),
    symbolsIndexed: nonNegativeInteger(progress.symbolsIndexed),
    relationsIndexed: nonNegativeInteger(progress.relationsIndexed),
    cacheHit: progress.cacheHit === true
  }
}

/** 解析工作区检查快照，并兼容历史状态使用的 snake_case 字段。 */
export function readWorkspaceInspectionSnapshot(
  value: unknown
): WorkspaceInspectionSnapshot | undefined {
  const snapshot = objectValue(parseStructuredValue(value))
  const manifest = objectValue(snapshot.fileManifest ?? snapshot.file_manifest)
  const codeGraph = objectValue(snapshot.codeGraph ?? snapshot.code_graph)
  const projectRoots = readWorkspacePathItems(snapshot.projectRoots ?? snapshot.project_roots, 40)
  const entrypoints = readWorkspacePathItems(snapshot.entrypoints, 80)
  const schemaVersion = boundedString(snapshot.schemaVersion ?? snapshot.schema_version, 80)
  const revision = boundedString(snapshot.revision ?? snapshot.workspace_revision, 80)
  const hasManifest = Object.keys(manifest).length > 0
  if (!schemaVersion && !revision && !hasManifest && projectRoots.length === 0) return undefined

  return {
    schemaVersion,
    revision,
    cacheHit: snapshot.cacheHit === true || snapshot.cache_hit === true,
    fileManifest: {
      totalFiles: nonNegativeInteger(manifest.totalFiles ?? manifest.total_files_indexed),
      sourceFiles: nonNegativeInteger(manifest.sourceFiles ?? manifest.source_files_indexed),
      truncated: manifest.truncated === true
    },
    techStack: boundedStringList(snapshot.techStack ?? snapshot.tech_stack, 40, 160),
    projectRoots,
    entrypoints,
    codeGraph: {
      provider: boundedString(codeGraph.provider, 80) || 'none',
      providerVersion: boundedString(codeGraph.providerVersion, 40) || undefined,
      status: boundedString(codeGraph.status, 40) || undefined,
      available: codeGraph.available === true,
      buildType: boundedString(codeGraph.buildType, 40) || undefined,
      filesIndexed: optionalNonNegativeInteger(codeGraph.filesIndexed),
      symbolsIndexed: optionalNonNegativeInteger(codeGraph.symbolsIndexed),
      relationsIndexed: optionalNonNegativeInteger(codeGraph.relationsIndexed),
      languages: boundedStringList(codeGraph.languages, 20, 40),
      nodesByKind: readCodeGraphDistributions(codeGraph.nodesByKind ?? codeGraph.nodes_by_kind),
      relationsByKind: readCodeGraphDistributions(
        codeGraph.relationsByKind ?? codeGraph.relations_by_kind
      ),
      sampleSymbols: readCodeGraphSymbols(codeGraph.sampleSymbols ?? codeGraph.sample_symbols),
      warningCount: optionalNonNegativeInteger(codeGraph.warningCount ?? codeGraph.warning_count),
      warnings: boundedStringList(codeGraph.warnings, 5, 240),
      message: boundedString(codeGraph.message, 300) || undefined,
      durationMs: optionalNonNegativeInteger(codeGraph.durationMs),
      cacheHit: codeGraph.cacheHit === true
    }
  }
}

/** 解析 CRG 节点或关系的分类统计，并限制展示条数。 */
function readCodeGraphDistributions(value: unknown): CodeGraphDistribution[] {
  if (!Array.isArray(value)) return []
  return value.slice(0, 12).flatMap((item) => {
    const candidate = objectValue(item)
    const kind = boundedString(candidate.kind, 80)
    if (!kind) return []
    return [{ kind, count: nonNegativeInteger(candidate.count) }]
  })
}

/** 解析代表性符号预览，只保留相对路径和行号。 */
function readCodeGraphSymbols(value: unknown): CodeGraphSymbolPreview[] {
  if (!Array.isArray(value)) return []
  return value.slice(0, 8).flatMap((item) => {
    const candidate = objectValue(item)
    const path = readWorkspaceRelativePath(candidate.path)
    if (!path) return []
    return [
      {
        name: boundedString(candidate.name, 200),
        kind: boundedString(candidate.kind, 80),
        language: boundedString(candidate.language, 40),
        path,
        lineStart: nonNegativeInteger(candidate.lineStart ?? candidate.line_start),
        lineEnd: nonNegativeInteger(candidate.lineEnd ?? candidate.line_end)
      }
    ]
  })
}

/** 仅接受工作区相对路径，防止历史或未知事件把宿主机路径带入界面。 */
function readWorkspacePathItems(value: unknown, limit: number): WorkspaceInspectionPathItem[] {
  if (!Array.isArray(value)) return []
  const items: WorkspaceInspectionPathItem[] = []
  for (const item of value) {
    const candidate = objectValue(item)
    const path = readWorkspaceRelativePath(candidate.path)
    if (!path) continue
    items.push({
      path,
      kind: boundedString(candidate.kind, 80) || 'unknown'
    })
    if (items.length >= limit) break
  }
  return items
}

/** 仅接受工作区相对路径，过滤绝对路径、盘符路径和路径穿越。 */
function readWorkspaceRelativePath(value: unknown): string {
  const path = boundedString(value, 1_000).replaceAll('\\', '/')
  if (!path || path.startsWith('/') || /^[a-z]:\//i.test(path) || path.split('/').includes('..')) {
    return ''
  }
  return path
}

/** 解析 PlanningRun 完整进度快照，并拒绝旧版阶段结构和未知枚举。 */
export function readDagGenerationSnapshot(value: unknown): DagGenerationSnapshot | undefined {
  const snapshot = objectValue(parseStructuredValue(value))
  const schemaVersion = boundedString(snapshot.schemaVersion, 80)
  const planningRunId = boundedString(snapshot.planningRunId, 240)
  const status = stringValue(snapshot.status)
  const phase = stringValue(snapshot.phase)
  if (
    schemaVersion !== 'dag-generation.v1' ||
    !planningRunId ||
    !Number.isInteger(snapshot.revision) ||
    Number(snapshot.revision) < 0 ||
    !DAG_GENERATION_RUN_STATUSES.has(status) ||
    !DAG_GENERATION_PHASES.has(phase) ||
    !Array.isArray(snapshot.units) ||
    !snapshot.summary ||
    typeof snapshot.summary !== 'object'
  ) {
    return undefined
  }

  const units = readDagGenerationProgressUnits(snapshot.units)
  if (!units) return undefined

  return {
    schemaVersion,
    planningRunId,
    revision: nonNegativeInteger(snapshot.revision),
    status: status as DagGenerationRunStatus,
    phase: phase as DagGenerationPhase,
    globalRepairRound: nonNegativeInteger(snapshot.globalRepairRound),
    globalRepairLimit: nonNegativeInteger(snapshot.globalRepairLimit),
    units,
    globalIssues: readDagGenerationIssues(snapshot.globalIssues),
    summary: readDagGenerationSummary(snapshot.summary)
  }
}

/** 完整校验全部 Unit 的生命周期枚举，再单独截取 UI 可展示的前 200 条。 */
function readDagGenerationProgressUnits(value: unknown): DagGenerationUnitRecord[] | undefined {
  if (!Array.isArray(value)) return undefined
  const units: DagGenerationUnitRecord[] = []
  for (const item of value) {
    const unit = objectValue(item)
    const id = boundedString(unit.id, 240)
    const participation = stringValue(unit.participation)
    const generationStrategy = stringValue(unit.generationStrategy)
    const status = stringValue(unit.status)
    if (
      !id ||
      !DAG_GENERATION_PARTICIPATIONS.has(participation) ||
      !DAG_GENERATION_STRATEGIES.has(generationStrategy) ||
      !DAG_GENERATION_UNIT_STATUSES.has(status)
    ) {
      return undefined
    }
    if (units.length < 200) {
      const displayName = boundedString(unit.displayName, 160)
      units.push({
        id,
        ...(displayName && displayName !== id ? { displayName } : {}),
        kind: boundedString(unit.kind, 80) || 'unknown',
        participation: participation as DagGenerationParticipation,
        generationStrategy: generationStrategy as DagGenerationStrategy,
        status: status as DagGenerationUnitStatus,
        generationRound: nonNegativeInteger(unit.generationRound),
        attemptInRound: nonNegativeInteger(unit.attemptInRound),
        localAttemptLimit: nonNegativeInteger(unit.localAttemptLimit),
        totalAttempts: nonNegativeInteger(unit.totalAttempts),
        retainedTaskCount: nonNegativeInteger(unit.retainedTaskCount),
        reusableCapabilityCount: nonNegativeInteger(unit.reusableCapabilityCount),
        candidateTaskCount: nonNegativeInteger(unit.candidateTaskCount),
        issues: readDagGenerationIssues(unit.issues)
      })
    }
  }
  return units
}

/** 解析安全 Issue 投影；Candidate 身份、正文和任意 details 均不会进入前端状态。 */
function readDagGenerationIssues(value: unknown): DagGenerationIssueRecord[] {
  if (!Array.isArray(value)) return []
  return value.slice(0, 100).flatMap((item) => {
    const issue = objectValue(item)
    const code = boundedString(issue.code, 160)
    const message = boundedString(issue.message, 1_000)
    if (!code || !message) return []
    return [
      {
        code,
        level: boundedString(issue.level, 80) || 'unit',
        category: boundedString(issue.category, 80) || 'validation',
        unitIds: boundedStringList(issue.unitIds, 200, 240),
        retryUnitIds: boundedStringList(issue.retryUnitIds, 200, 240),
        retryable: issue.retryable === true,
        message
      }
    ]
  })
}

/** 解析服务端离散计数摘要，不计算或补造百分比。 */
function readDagGenerationSummary(value: unknown): DagGenerationSummary {
  const summary = objectValue(value)
  return {
    unitCount: nonNegativeInteger(summary.unitCount),
    readyUnitCount: nonNegativeInteger(summary.readyUnitCount),
    pendingUnitCount: nonNegativeInteger(summary.pendingUnitCount),
    activeUnitCount: nonNegativeInteger(summary.activeUnitCount),
    roundExhaustedUnitCount: nonNegativeInteger(summary.roundExhaustedUnitCount),
    abortedUnitCount: nonNegativeInteger(summary.abortedUnitCount),
    retainedTaskCount: nonNegativeInteger(summary.retainedTaskCount),
    candidateTaskCount: nonNegativeInteger(summary.candidateTaskCount),
    unitIssueCount: nonNegativeInteger(summary.unitIssueCount),
    globalIssueCount: nonNegativeInteger(summary.globalIssueCount),
    failureIssueCount: nonNegativeInteger(summary.failureIssueCount)
  }
}

/** 校验并裁剪页面细节确认产生的只读项目计划更新快照。 */
export function readProjectPlanUpdate(value: unknown): WorkflowProjectPlanUpdate | undefined {
  const update = objectValue(value)
  const targetType = stringValue(update.targetType)
  if (
    update.format !== 'markdown' ||
    update.readOnly !== true ||
    update.status !== 'confirmed' ||
    !['page', 'endpoint'].includes(targetType) ||
    !Array.isArray(update.sections)
  ) {
    return undefined
  }

  const sections = update.sections
    .flatMap((item) => {
      const section = objectValue(item)
      const kind = stringValue(section.kind)
      const id = boundedString(section.id, 500)
      const title = boundedString(section.title, 500)
      const content = boundedString(section.content, 64_000)
      if (!id || !title || !content || !['page', 'endpoint'].includes(kind)) return []
      return [
        {
          id,
          kind: kind as 'page' | 'endpoint',
          title,
          subtitle: boundedString(section.subtitle, 1_000) || undefined,
          content
        }
      ]
    })
    .slice(0, 64)
  const summary = objectValue(update.summary)
  const documentName = boundedString(update.documentName, 500)
  const targetId = boundedString(update.targetId, 500)
  if (!documentName || !targetId || sections.length === 0) return undefined

  return {
    format: 'markdown',
    readOnly: true,
    documentName,
    status: 'confirmed',
    targetType: targetType as 'page' | 'endpoint',
    targetId,
    summary: {
      pageCount: nonNegativeInteger(summary.pageCount),
      endpointCount: nonNegativeInteger(summary.endpointCount)
    },
    sections
  }
}

/** 解析集成测试的安全检查快照，避免未知事件内容直接进入 UI。 */
export function readIntegrationTestChecks(
  value: unknown
): IntegrationTestCheckRecord[] | undefined {
  const normalizedValue = parseStructuredValue(value)
  const checksValue = Array.isArray(normalizedValue)
    ? normalizedValue
    : objectValue(normalizedValue).checks
  if (!Array.isArray(checksValue)) return undefined
  const seenIds = new Set<string>()
  const checks: IntegrationTestCheckRecord[] = []
  for (const item of checksValue) {
    if (!item || typeof item !== 'object') continue
    const check = item as Record<string, unknown>
    const id = stringValue(check.id)
    const name = stringValue(check.name)
    const declaredStatus = stringValue(check.status)
    const status = ['running', 'passed', 'skipped', 'failed'].includes(declaredStatus)
      ? declaredStatus
      : check.skipped === true && check.passed === true
        ? 'skipped'
        : check.passed === true
          ? 'passed'
          : 'failed'
    if (!id || !name || seenIds.has(id)) continue
    seenIds.add(id)
    const evidence = stringValue(check.evidence).slice(0, 1_000)
    const errorLogReferences =
      status === 'failed' ? readArtifactReferences(check.errorLogReferences) : undefined
    const passedTests = optionalNonNegativeInteger(check.passedTests ?? check.passed_tests)
    const totalTests = optionalNonNegativeInteger(check.totalTests ?? check.total_tests)
    const activeToolActivity =
      status === 'running' && ['frontend_test_generation', 'backend_test_generation'].includes(id)
        ? readWorkspaceToolActivity(check.activeToolActivity)
        : undefined
    checks.push({
      id,
      name,
      status: status as IntegrationTestCheckRecord['status'],
      required: check.required === true,
      ...(check.advisory === true ? { advisory: true } : {}),
      ...(evidence ? { evidence } : {}),
      ...(errorLogReferences ? { errorLogReferences } : {}),
      ...(activeToolActivity ? { activeToolActivity } : {}),
      ...(passedTests !== undefined ? { passedTests } : {}),
      ...(totalTests !== undefined ? { totalTests } : {})
    })
    const performanceScores = readPerformanceScores(
      check.performanceScores ?? check.performance_scores
    )
    if (Object.keys(performanceScores).length > 0) {
      checks[checks.length - 1] = {
        ...checks[checks.length - 1],
        performanceScores
      }
    }
    const performanceMetrics = readPerformanceMetrics(
      check.performanceMetrics ?? check.performance_metrics
    )
    if (Object.keys(performanceMetrics).length > 0) {
      checks[checks.length - 1] = {
        ...checks[checks.length - 1],
        performanceMetrics
      }
    }
    const reportPath = stringValue(check.reportPath ?? check.report_path).slice(0, 1_000)
    if (reportPath) {
      checks[checks.length - 1] = {
        ...checks[checks.length - 1],
        reportPath
      }
    }
  }
  return checks.length > 0 ? checks : undefined
}

/** 解析 AG-UI 事件中可能被序列化的结构化扩展字段。 */
function parseStructuredValue(value: unknown): unknown {
  if (typeof value !== 'string') return value
  try {
    return JSON.parse(value)
  } catch {
    return value
  }
}

function applyToolCallEvent(
  toolCalls: ToolCallRecord[],
  eventType: 'start' | 'args' | 'end' | 'result',
  event: unknown
): ToolCallRecord[] {
  const eventObject = objectValue(event)
  const id = stringValue(eventObject.toolCallId ?? eventObject.tool_call_id)
  if (!id) return toolCalls

  const existing = toolCalls.find((toolCall) => toolCall.id === id)
  const name = stringValue(eventObject.toolCallName ?? eventObject.tool_call_name)
  const delta = stringValue(eventObject.delta)
  const content = stringValue(eventObject.content)
  const nextToolCall: ToolCallRecord = {
    id,
    name: name || existing?.name || 'unknown',
    args: existing?.args || '',
    result: existing?.result,
    status: existing?.status || 'running'
  }

  if (eventType === 'args') {
    nextToolCall.args += delta
  }

  if (eventType === 'result') {
    nextToolCall.result = content
    nextToolCall.status = 'completed'
  }

  const updatedToolCalls = existing
    ? toolCalls.map((toolCall) => (toolCall.id === id ? nextToolCall : toolCall))
    : [...toolCalls, nextToolCall]
  return updatedToolCalls
}

function objectValue(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function stringValue(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

/** 裁剪单个协议字符串，避免不可信事件撑大持久化消息。 */
function boundedString(value: unknown, limit: number): string {
  return stringValue(value).trim().slice(0, limit)
}

/** 裁剪、去重协议字符串列表，并限制最大条数。 */
function boundedStringList(value: unknown, itemLimit: number, textLimit: number): string[] {
  if (!Array.isArray(value)) return []
  return [...new Set(value.map((item) => boundedString(item, textLimit)).filter(Boolean))].slice(
    0,
    itemLimit
  )
}

/** 把协议摘要字段安全转换为非负整数。 */
function nonNegativeInteger(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value)
    ? Math.min(1_000_000, Math.max(0, Math.trunc(value)))
    : 0
}

/** 保留缺失字段，避免把未完成索引伪装成零值统计。 */
function optionalNonNegativeInteger(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value)
    ? Math.min(1_000_000, Math.max(0, Math.trunc(value)))
    : undefined
}

/** 读取 Lighthouse 分类得分，只保留 0-100 的合法整数。 */
function readPerformanceScores(
  value: unknown
): NonNullable<IntegrationTestCheckRecord['performanceScores']> {
  const source = objectValue(value)
  const scores: NonNullable<IntegrationTestCheckRecord['performanceScores']> = {}
  const allowed = [
    'performance',
    'accessibility',
    'bestPractices',
    'best_practices',
    'seo'
  ] as const
  for (const key of allowed) {
    const raw = source[key]
    if (typeof raw !== 'number' || !Number.isFinite(raw)) continue
    const normalized = Math.min(100, Math.max(0, Math.round(raw)))
    const outputKey = key === 'bestPractices' || key === 'best_practices' ? 'bestPractices' : key
    scores[outputKey as keyof typeof scores] = normalized
  }
  return scores
}

/** 读取 Lighthouse 核心指标，只保留有限数值。 */
function readPerformanceMetrics(
  value: unknown
): NonNullable<IntegrationTestCheckRecord['performanceMetrics']> {
  const source = objectValue(value)
  const metrics: NonNullable<IntegrationTestCheckRecord['performanceMetrics']> = {}
  const allowed = ['fcp', 'lcp', 'tbt', 'cls', 'si'] as const
  for (const key of allowed) {
    const raw = source[key]
    if (typeof raw !== 'number' || !Number.isFinite(raw)) continue
    metrics[key] = raw
  }
  return metrics
}

function messageContentToText(content: Message['content'] | undefined): string {
  if (typeof content === 'string') return content
  if (Array.isArray(content)) {
    return content
      .map((item) => {
        if (typeof item === 'string') return item
        if ('text' in item && typeof item.text === 'string') return item.text
        return ''
      })
      .filter(Boolean)
      .join('\n')
  }
  return ''
}

function readWorkflowFromState(snapshot: unknown): WorkflowRunPayload | undefined {
  if (!snapshot || typeof snapshot !== 'object') return undefined
  const value = snapshot as { workflow?: unknown; conversation?: unknown }
  return readWorkflowPayload(value.workflow) ?? readWorkflowPayload(value.conversation)
}

function readResultWorkflow(result: unknown): WorkflowRunPayload | undefined {
  if (!result || typeof result !== 'object') return undefined
  const value = result as { workflow?: unknown; conversation?: unknown }
  return readWorkflowPayload(value.workflow) ?? readWorkflowPayload(value.conversation)
}

/** 同一失败 Run 的通用终帧不得覆盖先到达的具体模型失败证据。 */
export function reconcileWorkflowFailurePayload(
  previous?: WorkflowRunPayload,
  incoming?: WorkflowRunPayload
): WorkflowRunPayload | undefined {
  if (!incoming) return previous
  incoming = retainTechnicalPlanningOutput(previous, incoming)
  incoming = retainRequirementThinking(previous, incoming)
  if (
    !previous || previous.runId !== incoming.runId ||
    previous.threadId !== incoming.threadId ||
    previous.summary.status !== 'failed' || incoming.summary.status !== 'failed'
  ) return incoming
  const earlier = parseRecoveryFailureDiagnostic(previous.summary.failureDiagnostic)
  const later = parseRecoveryFailureDiagnostic(incoming.summary.failureDiagnostic)
  const isSpecific = (diagnostic: typeof earlier): boolean => Boolean(
    diagnostic && diagnostic.sourceRunId === incoming.runId &&
    (diagnostic.code.startsWith('UNIT_GENERATION_MODEL_') || diagnostic.userMessage?.trim())
  )
  if (!isSpecific(earlier) || isSpecific(later)) return incoming
  return {
    ...incoming,
    summary: {
      ...incoming.summary,
      errorCode: earlier!.code,
      message: earlier!.message || previous.summary.message,
      failureDiagnostic: earlier!
    }
  }
}

export function readWorkflowPayload(value: unknown): WorkflowRunPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  const payload = value as Partial<WorkflowRunPayload>
  if (typeof payload.runId !== 'string' || typeof payload.threadId !== 'string') {
    return undefined
  }
  const state =
    payload.state && typeof payload.state === 'object'
      ? (payload.state as Record<string, unknown>)
      : undefined
  const codeChanges =
    readCodeChangesPayload(payload.codeChanges) ?? readCodeChangesPayload(state?.codeChanges)

  return {
    runId: payload.runId,
    threadId: payload.threadId,
    summary: displayWorkflowSummary(state, payload.summary || { status: 'unknown' }),
    events: compactWorkflowEvents(payload.events).map(readWorkflowEvent),
    confirmationArtifact: readConfirmationArtifact(payload.confirmationArtifact),
    codeChanges,
    state:
      payload.state && typeof payload.state === 'object'
        ? (payload.state as Record<string, unknown>)
        : undefined,
  }
}

/** 校验独立 lifecycle 事件的最小稳定字段，忽略未知或损坏的实时投影。 */
export function readApplicationLifecycle(value: unknown): ApplicationLifecycle | undefined {
  if (!value || typeof value !== 'object') return undefined
  const lifecycle = value as Partial<ApplicationLifecycle>
  if (
    typeof lifecycle.revision !== 'number' ||
    !lifecycle.application ||
    typeof lifecycle.application.id !== 'string' ||
    !lifecycle.activeExecutions ||
    typeof lifecycle.activeExecutions !== 'object'
  ) {
    return undefined
  }
  return lifecycle as ApplicationLifecycle
}

/** 从兼容 Workflow 投影中同步 lifecycle，避免旧后端缺少独立事件时丢失校准。 */
function emitWorkflowLifecycle(
  workflow: WorkflowRunPayload,
  listener?: (lifecycle: ApplicationLifecycle) => void
): void {
  const lifecycle =
    readApplicationLifecycle(workflow.summary.lifecycle) ??
    readApplicationLifecycle(workflow.state?.lifecycle) ??
    readApplicationLifecycle(workflow.state?.lifecycle)
  if (lifecycle) listener?.(lifecycle)
}

/** 解码确认产物元数据，技术规划只接收结构化文档的版本凭据。 */
function readConfirmationArtifact(value: unknown): WorkflowConfirmationArtifact | undefined {
  if (!value || typeof value !== 'object') return undefined
  const artifact = value as Partial<WorkflowConfirmationArtifact>
  if (
    !['requirement_spec', 'product_plan', 'technical_plan', 'project_plan'].includes(
      String(artifact.id)
    )
  )
    return undefined
  const technical = artifact.id === 'technical_plan'
  if (artifact.format !== (technical ? 'json' : 'markdown')) return undefined
  if (
    typeof artifact.name !== 'string' ||
    typeof artifact.path !== 'string' ||
    (technical ? typeof artifact.sourceSha256 !== 'string'
      : typeof artifact.content !== 'string' && !artifact.contentRef)
  ) {
    return undefined
  }
  return { ...artifact, content: typeof artifact.content === 'string' ? artifact.content : '' } as WorkflowConfirmationArtifact
}

function readCodeChangesPayload(value: unknown): WorkspaceCodeChangeSet | undefined {
  if (!value || typeof value !== 'object') return undefined
  const codeChanges = value as Partial<WorkspaceCodeChangeSet>
  if (!Array.isArray(codeChanges.files) || codeChanges.files.length === 0) return undefined
  if (!codeChanges.summary || typeof codeChanges.summary !== 'object') return undefined
  return codeChanges as WorkspaceCodeChangeSet
}

function readWorkflowEvent(value: unknown): WorkflowEvent {
  if (!value || typeof value !== 'object') return { type: 'workflow.event' }
  const event = value as WorkflowEvent
  const node = event.node && typeof event.node === 'object' ? event.node : undefined
  return {
    ...event,
    node,
    nodeName: event.nodeName || node?.id
  }
}

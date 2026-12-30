import { randomUUID } from '@ag-ui/client'
import type { ApplicationLifecycle, DevelopmentArtifactProgress } from '../typings'
import type { WorkflowBuildTaskPlan, WorkflowBuildTargetReview } from '../typings'
import type { WorkflowApiDesignReadinessItem } from '../typings'
import { createAgUiHttpAgent } from './authentication'

export type PageArtifactTask = {
  id: string
  title: string
  description: string
  owner: string
  unitId: string
  scope: 'page' | 'endpoint' | 'dependency'
  status: string
  failureReason: string
  retryable?: boolean
  retryAdviceAvailable?: boolean
  retryUnavailableReason?: string
  updatedAt: string
  dependencies: Array<{ id: string; title: string; inScope: boolean }>
}
export type PageArtifactEndpoint = {
  apiContractId: string
  endpointId: string
  name: string
  method: string
  path: string
  summary: string
  usage: string
  trigger: string
}
export type DeletionPreview = {
  files: string[]
  directories: string[]
  referencedBy: string[]
  alsoDeletes?: string[]
  digest?: string
  snapshot?: string
}
export type PageArtifactOverview = {
  deletion?: DeletionPreview
  page: {
    id: string
    name: string
    path: string
    description: string
    goal: string
    informationItems: Array<{ id: string; label: string; description: string }>
    access: string
    actions: Array<{
      id: string
      name: string
      requiresConfirmation: boolean
      defaultRoles: string[]
      steps: Array<{ text: string; requiresConfirmation: boolean; target: { id: string; name: string } | null }>
    }>
    businessRules: Array<{ id: string; name: string; text: string }>
    acceptanceCriteria: Array<{
      id: string
      title: string
      waitingFor?: string[]
      verificationPage?: string
      result?: 'passed' | 'failed' | 'conflict' | 'review' | 'skipped'
    }>
    confirmationStatus: string
  }
  progress?: DevelopmentArtifactProgress | null
  taskPlanAvailable: boolean
  buildExecutionRunId?: string | null
  taskPlanConfirmedAt?: string
  tasks: PageArtifactTask[]
  files: Array<{ path: string; taskIds: string[] }>
  endpoints: PageArtifactEndpoint[]
  entities: Array<{ id: string; name: string }>
  prerequisites?: { designs: WorkflowApiDesignReadinessItem[] }
  issues: { progress?: string; tasks?: string; endpoints?: string; entities?: string; access?: string; flow?: string; prerequisites?: string }
  flow?: PageDevelopmentFlow
}

export type EndpointArtifactOverview = Omit<PageArtifactOverview, 'page' | 'endpoints' | 'entities'> & {
  endpoint: {
    apiContractId: string
    endpointId: string
    contractName: string
    name: string
    method: string
    path: string
    summary: string
    contractSummary: {
      authentication: { required: boolean }
      requestFieldCount: number
      responseFieldCount: number
      errorCodeCount: number
    } | null
  }
}
export type ArtifactDevelopmentTarget =
  | { pageId: string; apiContractId?: never; endpointId?: never }
  | { pageId?: never; apiContractId: string; endpointId: string }

/** 同名接口按分组隔离，页面和接口也不共用进度。 */
export function developmentTargetKey(target: ArtifactDevelopmentTarget): string {
  return JSON.stringify([target.pageId, target.apiContractId, target.endpointId])
}

export type PageDevelopmentAction =
  | 'delete'
  | 'restart'
  | 'generate'
  | 'continue_generation'
  | 'continue_build'
  | 'retry_task'
  | 'retry_failed_tasks'
  | 'verify'
  | 'unit_test'
  | 'confirm'
  | 'regenerate'
  | 'revise'
  | 'redevelop'
export type PageDevelopmentRequest = ArtifactDevelopmentTarget & {
  action: PageDevelopmentAction
  deletionDigest?: string
  confirmRelatedDeletion?: boolean
  revisionInstruction?: string
  retryAdvice?: string
  planningRunId?: string
  draftDigest?: string
  taskId?: string
  sourceRunId?: string
  reviewVerificationId?: string
  verificationDecision?: 'run' | 'skip'
  unitTestDecision?: 'run' | 'skip'
}
export type VerificationEvidence = { path: string; start: number; end: number; sha256: string }
export type VerificationRow = {
  id: string
  title: string
  status: 'pending' | 'running' | 'repairing' | 'rechecking' | 'passed' | 'failed' | 'conflict' | 'review'
  detail: string
  guidance?: { title: string; items: { label: string; text: string }[] }
  unitAssertion?: string
  unitEvidence?: string
  evidence: VerificationEvidence[]
}
export type VerificationReport = {
  id: string
  pageId: string
  rows: VerificationRow[]
  repairRound?: number
  repairNote?: string
  elapsedMs: number
  reviewed: boolean
  error: string
}
export type PageDevelopmentFlow = {
  /** 旧版项目只读的页面或接口成果，不用作继续开发或任务确认的凭据。 */
  legacyProgress?:
    | { stage: 'planning'; status: 'awaiting_confirmation' }
    | { stage: 'build'; status: 'ready' | 'paused' | 'failed' | 'completed' }
    | { stage: 'completed'; status: 'completed'; unitTestStatus?: 'skipped' | 'completed' }
  /** 仅供概览展示的上次完成版本与本轮要求差异，不作为开发动作输入。 */
  changes?: Array<{ label: string; before?: string; after?: string }>
  verification?: VerificationReport
  verificationSkipped?: boolean
  stage: 'deletion' | 'prerequisites' | 'planning' | 'build' | 'feature_verification' | 'unit_test' | 'completed'
  status:
    | 'pending'
    | 'partial'
    | 'awaiting_confirmation'
    | 'ready'
    | 'paused'
    | 'invalid_plan'
    | 'needs_regeneration'
    | 'completed'
    | 'unavailable'
    | 'passed'
    | 'failed'
    | 'skipped'
    | 'blocked'
  action: PageDevelopmentAction | null
  completedUnits?: number
  /** 已归因错误的简短提示，完整诊断仍使用 failureReason。 */
  failureSummary?: string
  failureReason?: string
  /** 仅在后端已核实失败依据和来源阶段时提供。 */
  failureOrigin?: 'task_plan' | 'technical_plan' | 'product_design'
  confirmation?: {
    taskPlan: WorkflowBuildTaskPlan
    targetReview?: WorkflowBuildTargetReview
    errors?: string[]
    frontendDesignDigest?: string
    draftIdentity: { planningRunId: string; draftDigest: string }
  }
}
export type DeletionStep = 'analysis' | 'cleanup' | 'verification'
export type PageDevelopmentRuntime = {
  stage: PageDevelopmentFlow['stage']
  deletionStep?: DeletionStep
  planConfirmation?: 'pending' | 'confirmed'
  runId?: string
  tasks?: Array<{ id: string; status: string }>
}

export type DevelopmentExecution = { target: ArtifactDevelopmentTarget; runtime: PageDevelopmentRuntime }
export type DevelopmentOutlineItem = { target: ArtifactDevelopmentTarget; flow: PageDevelopmentFlow }

export type TaskPlanTurn = { user: string; assistant: string }
type PlanMessage = ArtifactDevelopmentTarget & {
  planningRunId: string
  draftDigest: string
  message: string
  history: TaskPlanTurn[]
}
type PlanDecision =
  | { intent: 'reply' | 'clarify' | 'unsupported'; message: string }
  | { intent: 'revise'; revisionInstruction: string }

/** 当前对话只获取意图与答复，不能把模型字段作为工作流动作透传。 */
export async function sendTaskPlanMessage(
  workspaceRoot: string, input: PlanMessage, signal: AbortSignal
): Promise<PlanDecision> {
  const { planDecision, draftIdentity } = await runPageArtifact({
    ...input, workspaceRoot, action: 'plan_message', history: input.history.slice(-6)
  }, signal)
  if (draftIdentity?.planningRunId !== input.planningRunId || draftIdentity.draftDigest !== input.draftDigest)
    throw new Error('任务计划已变化，请重新读取后再发送。')
  if (planDecision?.intent === 'revise') {
    const instruction = planDecision.revisionInstruction
    if (typeof instruction === 'string' && instruction.trim() && Array.from(instruction).length <= 3000)
      return { intent: 'revise', revisionInstruction: instruction.trim() }
  } else if (planDecision && ['reply', 'clarify', 'unsupported'].includes(planDecision.intent) &&
    typeof planDecision.message === 'string' && planDecision.message.trim()) {
    return planDecision
  }
  throw new Error('未能识别任务意图，未修改计划，请重试。')
}

/** 使用官方 AG-UI 客户端独立读取页面事实，不运行模型或进入开发工作流。 */
export async function readPageArtifactOverview(
  workspaceRoot: string,
  pageId: string,
  signal?: AbortSignal,
  abandon?: { planningRunId: string; draftDigest: string },
  onLifecycle?: (lifecycle: ApplicationLifecycle) => void,
  checkPrerequisites = false
): Promise<PageArtifactOverview> {
  const overview = await readArtifactOverview(workspaceRoot, { pageId }, signal, abandon, onLifecycle, checkPrerequisites)
  if (!('page' in overview) || overview.page.id !== pageId || !Array.isArray(overview.endpoints))
    throw new Error('页面概览没有返回完整的当前页面数据。')
  return overview
}

/** 接口复用同一官方 AG-UI 读取入口，完整身份隔离同名接口的成果。 */
export async function readEndpointArtifactOverview(
  workspaceRoot: string,
  target: { apiContractId: string; endpointId: string },
  signal?: AbortSignal,
  abandon?: { planningRunId: string; draftDigest: string },
  onLifecycle?: (lifecycle: ApplicationLifecycle) => void,
  checkPrerequisites = false
): Promise<EndpointArtifactOverview> {
  const overview = await readArtifactOverview(workspaceRoot, target, signal, abandon, onLifecycle, checkPrerequisites)
  if (!('endpoint' in overview) || overview.endpoint.apiContractId !== target.apiContractId ||
    overview.endpoint.endpointId !== target.endpointId)
    throw new Error('接口概览没有返回完整的当前接口数据。')
  return overview
}

/** 目录只接收各产物的当前步骤，不发起逐项详情请求。 */
export async function readDevelopmentOutline(workspaceRoot: string, signal: AbortSignal): Promise<DevelopmentOutlineItem[]> {
  const { items } = await runPageArtifact({ action: 'outline', workspaceRoot }, signal)
  if (!Array.isArray(items) || items.some(({ target, flow }) =>
    !target || (!target.pageId && !(target.apiContractId && target.endpointId)) || !flow?.stage || !flow.status))
    throw new Error('未能读取完整的开发目录进度。')
  return items
}

/** 读取单个页面或接口的完整概览。 */
async function readArtifactOverview(
  workspaceRoot: string, target: ArtifactDevelopmentTarget, signal?: AbortSignal,
  abandon?: { planningRunId: string; draftDigest: string },
  onLifecycle?: (lifecycle: ApplicationLifecycle) => void,
  checkPrerequisites = false
): Promise<PageArtifactOverview | EndpointArtifactOverview> {
  const { overview, lifecycle } = await runPageArtifact({
    action: abandon ? 'abandon' : checkPrerequisites ? 'check_prerequisites' : 'get', workspaceRoot, ...target, ...abandon
  }, signal)
  if (lifecycle) onLifecycle?.(lifecycle)
  if (!overview || !Array.isArray(overview.tasks) || !Array.isArray(overview.files) || !overview.issues)
    throw new Error('页面概览没有返回完整的当前页面数据。')
  return overview
}

/** 目录和详情共用官方 AG-UI 请求、取消和错误处理。 */
async function runPageArtifact(pageArtifact: { workspaceRoot: string } & (
  { action: 'outline' } | (PlanMessage & { action: 'plan_message' }) | (ArtifactDevelopmentTarget & {
    action: 'get' | 'abandon' | 'check_prerequisites'; planningRunId?: string; draftDigest?: string
  })
), signal?: AbortSignal) {
  const base = window.devAgentStudio?.agentBaseUrl?.replace(/\/$/, '') || '/api/agent'
  const agent = createAgUiHttpAgent({ url: `${base}/page-artifacts/run`, threadId: randomUUID() })
  /** 将视图取消传递到标准客户端，停止不再需要的只读请求。 */
  const abort = (): void => agent.abortRun()
  signal?.addEventListener('abort', abort, { once: true })
  try {
    if (signal?.aborted) throw new DOMException('已取消读取', 'AbortError')
    const result = await agent.runAgent({ forwardedProps: { pageArtifact } })
    const payload = (
      result.result as {
        pageArtifact?: {
          status?: string
          items?: DevelopmentOutlineItem[]
          planDecision?: PlanDecision
          draftIdentity?: { planningRunId: string; draftDigest: string }
          overview?: PageArtifactOverview | EndpointArtifactOverview
          lifecycle?: ApplicationLifecycle
          error?: { message?: string }
        }
      }
    )?.pageArtifact
    if (signal?.aborted) throw new DOMException('已取消读取', 'AbortError')
    if (payload?.status !== 'completed')
      throw new Error(payload?.error?.message || '页面概览读取失败。')
    return payload
  } finally {
    signal?.removeEventListener('abort', abort)
  }
}

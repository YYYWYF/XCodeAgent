import { randomUUID } from '@ag-ui/client'
import { createAgUiHttpAgent } from './authentication'
import { getApplicationPlanningUrl } from './applicationPagePlanning'
import { APPLICATION_CONFIG_REFRESHED_EVENT } from './applicationConfigOperation'
import type { ApplicationSchemaConfig, WorkflowRunPayload } from '../typings'

export type ActionBinding = { actionId: string; stepId: string | null }
export type ApiItem = {
  pageId: string
  name: string
  purpose: string
  initialLoad?: boolean
  requiresLogin?: boolean | null
  trigger?: string
  bindings?: ActionBinding[]
}
export type TableRef = { sourceId: string; table: string }
export type OperationRef = { sourceId: string; directoryId: string; operationId: string }
export type SourceChoice = {
  kind: 'table' | 'external' | 'compose'
  usageRules?: string
  rules?: string
  operations?: OperationRef[]
  tables?: TableRef[]
  sourceId?: string
  table?: string
  directoryId?: string
  operationId?: string
}
export type TablePlan = TableRef & {
  schema: string
  sourceName: string
  builtin: boolean
  name: string
  description: string
  operation: 'create' | 'alter'
  fields: Array<{ name: string; label: string; type: string; required: boolean; primaryKey: boolean; description?: string; enumValues?: string[] }>
  sql: string
}
export type TableProposal = { sourceId: string; changes: unknown[]; markdown?: string }
export type TableQuestion = { question: string; reason: string; suggestion: string }
export type TableAnswer = { question: string; answer: string }
export type TableUsage = { target: string; tables: string[] }
export type TableRelation = {
  fromTable: string
  fromColumn: string
  toTable: string
  toColumn: string
  cardinality: '一对一' | '一对多' | '多对一'
}
export type PlanningContract = {
  markdown: string
  group: Record<string, unknown> & { endpoints: Record<string, unknown>[] }
  fingerprint: string
  changes?: TablePlan[]
  proposal?: TableProposal
}
export type PlanningBatchTarget = { target: string; source: SourceChoice | null }
export type ContractDecisions = {
  mode: '' | 'supplement' | 'infer' | 'adjust' | 'keep' | 'revise' | 'explain'
  answers: string[][]
  note: string
}
export type InventoryImpact = {
  action: 'update' | 'add' | 'remove'
  pageId: string
  name: string
  purpose: string
}
export type ContractReview = {
  id: string
  feedback: string
  problems: {
    conflict?: {
      question: string
      evidence: string
      proposal: string
      impacts: InventoryImpact[]
    } & ({ kind: 'source' | 'request'; requirement: string } | { kind: 'revision_source'; change: string }) | null
    gaps: Array<{ requirement: string; reason: string; suggestion: string; fields: string[] }>
    questions: Array<{ question: string; evidence: string; options: string[]; multiple: boolean }>
  }
  decisions: ContractDecisions
}
export type PlanningBatchEntry = {
  questionId?: string
  matchId?: string
  sourceConfirmed?: boolean
  replaceSource?: boolean
  problemKind?: 'unmatched' | 'gap' | 'clarify' | 'conflict'
  reason?: string
  review?: ContractReview
  revision?: boolean
  proposal?: TableProposal
  changes?: TablePlan[]
  status: 'queued' | 'running' | 'interrupted' | 'matched' | 'ready' | 'question' | 'failed'
  source?: SourceChoice | null
  contract?: PlanningContract
  requirementAddition?: string
  question?: string
  error?: string
  draftId?: string
}
export type PlanningBatch = {
  batchId: string
  mode: 'generate' | 'match'
  order: string[]
  entries: Record<string, PlanningBatchEntry>
}
type PlanningBatchRequest =
  | { action: 'confirmSources'; approvals: { target: string; matchId: string; source: SourceChoice }[] }
  | { action: 'reviseSource'; target: string; matchId?: string; source: SourceChoice; feedback: string }
  | { action: 'cancelQuestion'; mode: PlanningBatch['mode']; target: string; questionId: string }
  | { action: 'discardRevision'; target: string; reviewId?: string; draftId?: string }
  | { action: 'saveAnswers'; target: string; reviewId: string; decisions: ContractDecisions }
  | ({ action: 'recommendSource'; draftId?: string } & PlanningBatchTarget)
  | { action: 'readBatch'; mode?: PlanningBatch['mode'] }
  | { action: 'startBatch'; mode: PlanningBatch['mode']; targets: PlanningBatchTarget[] }
  | { action: 'processBatchItem'; batchId: string; target: string; current: PlanningBatch }
  | ({ action: 'retryBatchItem'; mode?: PlanningBatch['mode']; feedback: string } & PlanningBatchTarget)
export type PlanningInputs = {
  inventoryChanges?: { added: string[]; removed: string[]; changed: string[]; unchanged: string[]; reused: string[] }
  inventoryReview?: { pageIds: string[]; previousPages: PlanningInputs['pages']; affected: string[] }
  pendingUpdates?: string[]
  tablePlans?: TablePlan[]
  contracts?: Record<string, PlanningContract>
  pages: Array<{
    pageId: string
    name: string
    path: string
    actions: Array<ActionBinding & { name: string; purpose: string }>
  }>
  items: ApiItem[]
  sources?: Array<SourceChoice | null>
  usage?: string
  builtin: boolean
  runiu: boolean
  loginEnabled?: boolean
  authorizationEnabled?: boolean
  /** 仅纯前端工程（application.json 中 engineering.type === 'frontend'）为 true。 */
  frontendOnly?: boolean
  /** 纯前端工程绑定的外部 API 接口域 ID，用于收敛步骤 3 可选外部接口范围。 */
  backendSourceId?: string
}

export type TechnicalPlanningConfiguration = {
  sql?: string
  tableQuestions?: TableQuestion[]
  tableUsage?: TableUsage[]
  tableRelations?: TableRelation[]
  batch?: PlanningBatch
  items?: ApiItem[]
  coveredContracts?: string[]
  source?: SourceChoice
  changes?: TablePlan[]
  statuses?: string[]
  availableTables?: string[]
  registration?: string
  operationId?: string
  proposal?: TableProposal
  contract?: PlanningContract
  question?: string
  configRevision: number
  /** 仅纯前端工程返回该字段（type='frontend'）；为空即默认前后端工程。 */
  engineering?: ApplicationSchemaConfig['engineering'] | null
  /** 应用页面根路由（application.json 中 menus.rootPath）。 */
  menuRootPath: string
  useBuiltin: boolean
  auth: { enable: boolean; yht: Omit<ApplicationSchemaConfig['auth']['yht'], 'privateKey'> }
  hasPrivateKey: boolean
  runiu: NonNullable<ApplicationSchemaConfig['runiu']>
  authorization: ApplicationSchemaConfig['authorization']
  /** 已确认需求中的权限规则摘要，用于前后端工程自动开启登录与权限控制。 */
  requirementCapabilities?: {
    authorizationRequired: boolean
    pageRuleCount: number
    operationRuleCount: number
  }
  lockedCapabilities: { login?: boolean; authorization?: boolean; engineering?: boolean; database?: boolean }
}

export type TechnicalConfigurationValues = {
  /** 仅纯前端模式传 'frontend'；省略表示默认前后端模式。 */
  projectType?: 'frontend'
  /** 纯前端模式绑定的外部 API 接口域 ID；后端据其解析并校验 backendUrl。 */
  backendSourceId: string
  /** 页面根路由，所有页面路径的公共前缀。 */
  menuRootPath: string
  useBuiltin: boolean
  loginEnabled: boolean
  runiuEnabled: boolean
  authorizationEnabled: boolean
  yht?: ApplicationSchemaConfig['auth']['yht']
  administratorSubjects?: string[]
  authorizationApi?: ApplicationSchemaConfig['authorization']['api']
}

export type TechnicalConfigurationRequest = PlanningBatchRequest | { action: 'read' | 'prepare' }
  | { action: 'generateTableSql'; tableAnswers?: TableAnswer[]; target: string; source: SourceChoice; proposal: TableProposal; table: string; feedback: string }
  | { action: 'verifyTables' | 'executeTable'; target: string; source: SourceChoice; proposal: TableProposal; confirmed?: boolean; table?: string }
  | { action: 'inspectTables'; source?: SourceChoice }
  | { action: 'contract' | 'designTables'; tableAnswers?: TableAnswer[]; proposal?: TableProposal; target: string; source: SourceChoice; previous?: PlanningContract['group']; feedback: string; saveDraft?: boolean; replaceSource?: boolean; draftId?: string; coveredTargets?: string[]; reviewId?: string; decisions?: ContractDecisions }

  | { action: 'inventory'; items: ApiItem[]; feedback: string; incremental?: boolean }
  | { action: 'save'; values: TechnicalConfigurationValues; configRevision: number }

type Context = { workspaceRoot: string; applicationId: string; workflow: WorkflowRunPayload }

/** 需求修订会用空对象清除下游清单，只有页面和接口数组都已就绪时才允许展示。 */
export function readPlanningInputs(value: unknown): PlanningInputs | undefined {
  const inputs = value as PlanningInputs | null | undefined
  return Array.isArray(inputs?.pages) && Array.isArray(inputs?.items) ? inputs : undefined
}

/** 读取当前步骤门，复用后端投影的版本信息。 */
export function technicalPlanningGate(workflow?: WorkflowRunPayload): {
  contractRevision?: { name: string; pageId: string; feedback: string }
  gateId: string; step: number; reachedStep: number; visitedStep: number; inputs?: PlanningInputs
} | undefined {
  const gate = workflow?.state?.application_planning_interrupt as {
    gateId?: string; phase?: string; clarification?: {
      technicalPlanningStep?: number; technicalPlanningReachedStep?: number
      technicalPlanningVisitedStep?: number; planningInputs?: unknown
      contractRevision?: { name: string; pageId: string; feedback: string }
    }
  } | undefined
  const step = gate?.clarification?.technicalPlanningStep
  return gate?.phase === 'planning_stage_entry' && gate.gateId && step && step >= 1 && step <= 4
    ? { gateId: gate.gateId, step, reachedStep: gate.clarification?.technicalPlanningReachedStep ?? step,
        visitedStep: gate.clarification?.technicalPlanningVisitedStep ?? step,
        inputs: readPlanningInputs(gate.clarification?.planningInputs),
        contractRevision: gate.clarification?.contractRevision } : undefined
}

/** 本地浏览始终沿用真实确认门，模板等待阶段没有挂起门时绑定当前运行。 */
export function planningViewIdentity(workflow?: WorkflowRunPayload): string {
  const interrupt = workflow?.state?.application_planning_interrupt as { gateId?: string } | undefined
  return interrupt?.gateId || String(workflow?.state?.active_run_id || workflow?.runId || '')
}

/** 通过标准 AG-UI 操作当前步骤的应用配置，响应不含已保存的私钥。 */
export async function requestTechnicalConfiguration(
  { workflow, workspaceRoot, applicationId }: Context,
  request: TechnicalConfigurationRequest
): Promise<TechnicalPlanningConfiguration> {
  const gateId = planningViewIdentity(workflow)
  if (!gateId) throw new Error('技术规划步骤已更新，请刷新后重试。')
  const agent = createAgUiHttpAgent({ url: getApplicationPlanningUrl(), threadId: workflow.threadId })
  agent.addMessage({ id: randomUUID(), role: 'user', content: '同步当前技术配置。' })
  type Result = Partial<TechnicalPlanningConfiguration> & { status?: string; error?: { message?: string } }
  let latest: Result | undefined
  /** 只消费配置动作的当前 AG-UI 状态。 */
  const receive = (value: unknown): void => {
    if (!value || typeof value !== 'object' || !('status' in value)) return
    const event = value as Result
    if (event.status === 'in_progress') return
    latest = event
  }
  // 每次只发当前接口的身份，避免把已生成的全部 Markdown 随每个请求重复传输。
  const action = request.action === 'processBatchItem'
    ? { action: request.action, mode: request.current.mode, batchId: request.batchId, target: request.target }
    : request
  const result = await agent.runAgent({ forwardedProps: {
    technicalPlanningConfiguration: { ...action, workspaceRoot, applicationId, gateId }
  } }, {
    onCustomEvent: ({ event }) => {
      if (event.name === 'technical-planning-configuration') receive(event.value)
    },
    onStateSnapshotEvent: ({ event }) => receive((event.snapshot as { technicalPlanningConfiguration?: unknown })?.technicalPlanningConfiguration)
  })
  receive((result.result as { technicalPlanningConfiguration?: unknown })?.technicalPlanningConfiguration)
  const batchAction = request.action === 'cancelQuestion' || request.action === 'confirmSources' || request.action === 'reviseSource' || request.action === 'recommendSource' || request.action === 'discardRevision' || request.action === 'saveAnswers' || request.action === 'readBatch' || request.action === 'startBatch' ||
    request.action === 'processBatchItem' || request.action === 'retryBatchItem'
  if (latest?.status !== 'completed' || typeof latest.configRevision !== 'number' ||
    (batchAction ? !latest.batch?.entries || !Array.isArray(latest.batch.order) :
      request.action === 'executeTable' ? !latest.operationId && !latest.statuses :
      request.action === 'inspectTables' || request.action === 'verifyTables' ? !latest.statuses :
      request.action === 'designTables' ? !latest.tableUsage?.length && !latest.tableQuestions?.length && !latest.question :
      request.action === 'generateTableSql' ? !latest.sql && !latest.tableQuestions?.length :
      request.action === 'contract' ? !latest.contract?.group?.endpoints?.length && !latest.question :
      request.action === 'inventory' ? !Array.isArray(latest.items) : request.action !== 'prepare' && (!latest.auth || !latest.runiu || !latest.authorization))) {
    throw new Error(latest?.error?.message || '技术配置尚未同步，请重试。')
  }
  if (request.action === 'processBatchItem') {
    const delta = latest.batch
    if (!delta || delta.mode !== request.current.mode || delta.batchId !== request.batchId || request.current.batchId !== delta.batchId ||
        !Object.prototype.hasOwnProperty.call(delta.entries, request.target)) {
      throw new Error('批次进度已变化，请刷新后查看最新结果。')
    }
    latest.batch = { ...delta, entries: { ...request.current.entries, ...delta.entries } }
  }
  if (request.action === 'save' || request.action === 'prepare') {
    window.dispatchEvent(new CustomEvent(APPLICATION_CONFIG_REFRESHED_EVENT, { detail: { workspaceRoot } }))
  }
  return latest as TechnicalPlanningConfiguration
}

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
  trigger?: string
  bindings?: ActionBinding[]
}
export type TableRef = { sourceId: string; table: string }
export type OperationRef = { sourceId: string; directoryId: string; operationId: string }
export type SourceChoice = {
  kind: 'table' | 'external' | 'compose'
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
  fields: Array<{ name: string; label: string; type: string; required: boolean; primaryKey: boolean }>
  sql: string
}
export type TableProposal = { sourceId: string; changes: unknown[] }
export type PlanningContract = {
  markdown: string
  group: Record<string, unknown> & { endpoints: Record<string, unknown>[] }
  fingerprint: string
  changes?: TablePlan[]
  proposal?: TableProposal
}
export type PlanningInputs = {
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
  /** 仅纯前端工程（application.json 中 engineering.type === 'frontend'）为 true。 */
  frontendOnly?: boolean
  /** 纯前端工程绑定的外部 API 接口域 ID，用于收敛步骤 3 可选外部接口范围。 */
  backendSourceId?: string
}

export type TechnicalPlanningConfiguration = {
  items?: ApiItem[]
  source?: SourceChoice
  changes?: TablePlan[]
  statuses?: string[]
  availableTables?: string[]
  registration?: string
  operationId?: string
  proposal?: TableProposal
  contract?: PlanningContract
  rules?: string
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

export type TechnicalConfigurationRequest = { action: 'read' | 'prepare' }
  | { action: 'verifyTables' | 'executeTable'; target: string; source: SourceChoice; proposal: TableProposal; confirmed?: boolean; table?: string }
  | { action: 'inspectTables'; source?: SourceChoice }
  | { action: 'contract' | 'designTables'; proposal?: TableProposal; target: string; source: SourceChoice; previous?: PlanningContract['group']; feedback: string }
  | { action: 'composeRules'; target: string; source: SourceChoice; feedback: string }
  | { action: 'inventory'; items: ApiItem[]; feedback: string }
  | { action: 'save'; values: TechnicalConfigurationValues; configRevision: number }

type Context = { workspaceRoot: string; applicationId: string; workflow: WorkflowRunPayload }

/** 读取当前步骤门，复用后端投影的版本信息。 */
export function technicalPlanningGate(workflow?: WorkflowRunPayload): {
  gateId: string; step: number; reachedStep: number; visitedStep: number; inputs?: PlanningInputs
} | undefined {
  const gate = workflow?.state?.application_planning_interrupt as {
    gateId?: string; phase?: string; clarification?: {
      technicalPlanningStep?: number; technicalPlanningReachedStep?: number
      technicalPlanningVisitedStep?: number; planningInputs?: PlanningInputs
    }
  } | undefined
  const step = gate?.clarification?.technicalPlanningStep
  return gate?.phase === 'planning_stage_entry' && gate.gateId && step && step >= 1 && step <= 4
    ? { gateId: gate.gateId, step, reachedStep: gate.clarification?.technicalPlanningReachedStep ?? step,
        visitedStep: gate.clarification?.technicalPlanningVisitedStep ?? step,
        inputs: gate.clarification?.planningInputs } : undefined
}

/** 通过标准 AG-UI 操作当前步骤的应用配置，响应不含已保存的私钥。 */
export async function requestTechnicalConfiguration(
  { workflow, workspaceRoot, applicationId }: Context,
  request: TechnicalConfigurationRequest
): Promise<TechnicalPlanningConfiguration> {
  const gate = technicalPlanningGate(workflow)
  if (!gate) throw new Error('技术规划步骤已更新，请刷新后重试。')
  const agent = createAgUiHttpAgent({ url: getApplicationPlanningUrl(), threadId: workflow.threadId })
  agent.addMessage({ id: randomUUID(), role: 'user', content: '同步当前技术配置。' })
  type Result = Partial<TechnicalPlanningConfiguration> & { status?: string; error?: { message?: string } }
  let latest: Result | undefined
  /** 只消费配置动作的当前 AG-UI 状态。 */
  const receive = (value: unknown): void => {
    if (value && typeof value === 'object' && 'status' in value) latest = value as Result
  }
  const result = await agent.runAgent({ forwardedProps: {
    technicalPlanningConfiguration: { ...request, workspaceRoot, applicationId, gateId: gate.gateId }
  } }, {
    onCustomEvent: ({ event }) => {
      if (event.name === 'technical-planning-configuration') receive(event.value)
    },
    onStateSnapshotEvent: ({ event }) => receive((event.snapshot as { technicalPlanningConfiguration?: unknown })?.technicalPlanningConfiguration)
  })
  receive((result.result as { technicalPlanningConfiguration?: unknown })?.technicalPlanningConfiguration)
  if (latest?.status !== 'completed' || typeof latest.configRevision !== 'number' ||
    (request.action === 'executeTable' ? !latest.operationId && !latest.statuses :
      request.action === 'inspectTables' || request.action === 'verifyTables' ? !latest.statuses :
      request.action === 'designTables' ? !latest.proposal && !latest.question :
      request.action === 'composeRules' ? !latest.rules && !latest.question :
      request.action === 'contract' ? !latest.contract?.group?.endpoints?.length && !latest.question :
      request.action === 'inventory' ? !Array.isArray(latest.items) : request.action !== 'prepare' && (!latest.auth || !latest.runiu || !latest.authorization))) {
    throw new Error(latest?.error?.message || '技术配置尚未同步，请重试。')
  }
  if (request.action === 'save' || request.action === 'prepare') {
    window.dispatchEvent(new CustomEvent(APPLICATION_CONFIG_REFRESHED_EVENT, { detail: { workspaceRoot } }))
  }
  return latest as TechnicalPlanningConfiguration
}

import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber, HttpAgent } from '@ag-ui/client'
import type { Message } from '@ag-ui/core'
import type { ApplicationConfig, WorkflowRunPayload } from '../typings'
import { readWorkflowPayload } from './agUiAgent'
import { getApplicationPlanningUrl } from './applicationPagePlanning'
import { createAgUiHttpAgent, isAuthenticationFailure } from './authentication'
import {
  parseRecoveryActionPlan as parseSharedRecoveryActionPlan,
  type RecoveryAction,
  type RecoveryActionPlan,
  type RecoveryFailureDiagnostic
} from './recoveryActionPlan'

const APPLICATION_PLANNING_RECONCILE_TIMEOUT_MS = 20_000
const APPLICATION_PLANNING_RECONCILE_ATTEMPTS = 2
const APPLICATION_PLANNING_RECONCILE_RETRY_DELAY_MS = 500

type ApplicationPlanningRecoveryEnvelope = {
  schemaVersion: 1
  status: 'completed' | 'failed'
  code?: string
  error?: {
    type?: string
    message?: string
  }
  [key: string]: unknown
}

export type ApplicationPlanningAuthoritativeSnapshot = {
  workflow: WorkflowRunPayload
  recovery: ApplicationPlanningRecoveryProjection
}

/** 后端已响应但恢复投影不可用；保留读取错误，不将项目状态问题标记为断连。 */
export class ApplicationPlanningRecoveryReadError extends Error {
  /** 为恢复结果的身份、Workflow 与解释校验失败提供明确的通信分类。 */
  constructor(message: string) {
    super(message)
    this.name = 'ApplicationPlanningRecoveryReadError'
  }
}

export type {
  RecoveryActionKind,
  RecoveryFailureDiagnostic,
  RecoveryIncidentStatus
} from './recoveryActionPlan'
export type ApplicationPlanningFailureDiagnostic = RecoveryFailureDiagnostic
export type ApplicationPlanningRecoveryAction = RecoveryAction
export type ApplicationPlanningRecoveryActionPlan = RecoveryActionPlan<'application_planning'>
export { parseRecoveryAction, parseRecoveryActionPlan } from './recoveryActionPlan'

export type ApplicationPlanningRecoveryProjection = {
  schemaVersion: 'application-planning-recovery.v1'
  classification:
    | 'awaiting_user'
    | 'running'
    | 'ready_to_continue'
    | 'completed'
    | 'cancelled'
    | 'stopped'
    | 'failed'
    | 'blocked'
    | 'conflict'
    | 'legacy_unverified'
  sourceRunId?: string
  threadId: string
  canContinue: boolean
  userActionRequired: boolean
  inputCommitted: boolean
  reasonCode: string
  message: string
  failureDiagnostic?: ApplicationPlanningFailureDiagnostic | null
  recoveryActionPlan?: ApplicationPlanningRecoveryActionPlan | null
  uiGenerationRecovery?: { pageIds: string[] } | null
}

const APPLICATION_PLANNING_RECOVERY_CLASSIFICATIONS = new Set([
  'awaiting_user',
  'running',
  'ready_to_continue',
  'completed',
  'cancelled',
  'stopped',
  'failed',
  'blocked',
  'conflict',
  'legacy_unverified'
])

/** 从公开投影中读取可展示的可选文本，拒绝对象、数组和未定义字段。 */
function optionalDiagnosticText(value: unknown): string | null | undefined {
  if (value === null) return null
  if (typeof value !== 'string') return undefined
  const normalized = value.trim()
  return normalized || null
}

/** 从公开投影中读取合法 HTTP 状态，避免 UI 信任任意数字。 */
function optionalDiagnosticHttpStatus(value: unknown): number | null | undefined {
  if (value === null) return null
  return typeof value === 'number' && Number.isInteger(value) && value >= 100 && value <= 599
    ? value
    : undefined
}

/** 严格解析 Backend 提供的安全失败诊断，历史缺失字段保持兼容。 */
function parseFailureDiagnostic(
  value: unknown
): ApplicationPlanningFailureDiagnostic | null | undefined {
  if (value === null) return null
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const candidate = value as Record<string, unknown>
  const sourceRunId = String(candidate.sourceRunId || '').trim()
  const origin = String(candidate.origin || '').trim()
  const code = String(candidate.code || '').trim()
  if (!sourceRunId || !origin || !code) return undefined
  const httpStatus = optionalDiagnosticHttpStatus(candidate.httpStatus)
  return {
    sourceRunId,
    origin,
    code,
    operation: optionalDiagnosticText(candidate.operation),
    dependency: optionalDiagnosticText(candidate.dependency),
    provider: optionalDiagnosticText(candidate.provider),
    model: optionalDiagnosticText(candidate.model),
    ...(httpStatus !== undefined ? { httpStatus } : {}),
    message: optionalDiagnosticText(candidate.message)
  }
}

/** 严格解析当前 RecoveryActionPlan，并校验它与外层 Planning thread/source 身份一致。 */
function parsePlanningRecoveryActionPlan(
  value: unknown,
  outer?: { threadId: string; sourceRunId?: string }
): ApplicationPlanningRecoveryActionPlan | null | undefined {
  return parseSharedRecoveryActionPlan<'application_planning'>(
    value,
    outer
      ? {
          ...outer,
          executionKind: 'application_planning'
        }
      : undefined
  )
}

/** 从 Workflow result/state 严格读取 Backend 给出的 Planning 恢复分类。 */
export function applicationPlanningRecoveryProjection(
  workflow?: WorkflowRunPayload
): ApplicationPlanningRecoveryProjection | undefined {
  for (const source of [workflow?.state]) {
    const raw = source?.applicationPlanningRecovery
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue
    const value = raw as Record<string, unknown>
    const classification = String(value.classification || '')
    const threadId = String(value.threadId || '').trim()
    const reasonCode = String(value.reasonCode || '').trim()
    const message = String(value.message || '').trim()
    if (
      value.schemaVersion !== 'application-planning-recovery.v1' ||
      !APPLICATION_PLANNING_RECOVERY_CLASSIFICATIONS.has(classification) ||
      !threadId ||
      !reasonCode ||
      !message ||
      typeof value.canContinue !== 'boolean' ||
      typeof value.userActionRequired !== 'boolean' ||
      typeof value.inputCommitted !== 'boolean'
    ) {
      continue
    }
    const sourceRunId = String(value.sourceRunId || '').trim()
    const failureDiagnostic = parseFailureDiagnostic(value.failureDiagnostic)
    const hasRecoveryActionPlan = Object.prototype.hasOwnProperty.call(
      value,
      'recoveryActionPlan'
    )
    const recoveryActionPlan = parsePlanningRecoveryActionPlan(value.recoveryActionPlan, {
      threadId,
      ...(sourceRunId ? { sourceRunId } : {})
    })
    // ActionPlan 一旦出现但无法严格解析，整帧拒绝，避免前端根据旧 canContinue 猜动作。
    if (hasRecoveryActionPlan && recoveryActionPlan === undefined) continue
    const uiRecovery = value.uiGenerationRecovery
    let uiGenerationRecovery: { pageIds: string[] } | null | undefined
    if (uiRecovery === null) uiGenerationRecovery = null
    else if (uiRecovery !== undefined) {
      if (!uiRecovery || typeof uiRecovery !== 'object' || Array.isArray(uiRecovery)) continue
      const pageIds = (uiRecovery as Record<string, unknown>).pageIds
      if (!Array.isArray(pageIds) || !pageIds.length || !pageIds.every(id => typeof id === 'string' && id.trim() === id && id.length > 0)) continue
      uiGenerationRecovery = { pageIds: [...new Set(pageIds)] }
    }
    return {
      schemaVersion: 'application-planning-recovery.v1',
      classification: classification as ApplicationPlanningRecoveryProjection['classification'],
      ...(sourceRunId ? { sourceRunId } : {}),
      threadId,
      canContinue: value.canContinue,
      userActionRequired: value.userActionRequired,
      inputCommitted: value.inputCommitted,
      reasonCode,
      message,
      ...(uiGenerationRecovery !== undefined ? { uiGenerationRecovery } : {}),
      ...(failureDiagnostic !== undefined ? { failureDiagnostic } : {}),
      ...(recoveryActionPlan !== undefined ? { recoveryActionPlan } : {})
    }
  }
  return undefined
}

/** 校验 application planning recovery 的标准 action 信封。 */
function readRecoveryEnvelope(value: unknown): ApplicationPlanningRecoveryEnvelope | undefined {
  if (!value || typeof value !== 'object') return undefined
  const envelope = value as Partial<ApplicationPlanningRecoveryEnvelope>
  if (
    envelope.schemaVersion !== 1 ||
    !['completed', 'failed'].includes(String(envelope.status))
  ) {
    return undefined
  }
  return envelope as ApplicationPlanningRecoveryEnvelope
}

/** 从标准 StateSnapshot 或 RunFinished result 中读取 recovery 信封。 */
function readRecoveryState(value: unknown): ApplicationPlanningRecoveryEnvelope | undefined {
  if (!value || typeof value !== 'object') return undefined
  return readRecoveryEnvelope((value as { workflow?: unknown }).workflow)
}

type PlanningRecoveryAction = 'get' | 'enter_development' |
  { action: 'edit_step'; step: number; sourceRunId: string; gateId?: string }

/** 在限定时间内执行一次 AG-UI 动作，并在超时后中止本次 HttpAgent。 */
async function readRecoveryEnvelopeOnce(
  application: Pick<ApplicationConfig, 'id' | 'workspaceRoot'>,
  threadId: string,
  action: PlanningRecoveryAction = 'get'
): Promise<ApplicationPlanningRecoveryEnvelope> {
  if (!application.workspaceRoot) throw new Error('应用缺少 workspaceRoot。')
  const agent: HttpAgent = createAgUiHttpAgent({
    url: getApplicationPlanningUrl(),
    threadId
  })
  const userMessage: Message = {
    id: randomUUID(),
    role: 'user',
    content: '读取当前应用规划权威状态。'
  }
  agent.addMessage(userMessage)

  let envelope: ApplicationPlanningRecoveryEnvelope | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name !== 'workflow-run') return
      envelope = readRecoveryEnvelope(event.value) ?? envelope
    },
    onStateSnapshotEvent: ({ event }) => {
      envelope = readRecoveryState(event.snapshot) ?? envelope
    }
  }
  let timeoutId: ReturnType<typeof globalThis.setTimeout> | undefined
  try {
    const timeout = new Promise<never>((_resolve, reject) => {
      timeoutId = globalThis.setTimeout(() => {
        agent.abortRun()
        reject(new Error('读取应用规划权威状态超时。'))
      }, APPLICATION_PLANNING_RECONCILE_TIMEOUT_MS)
    })
    const result = await Promise.race([
      agent.runAgent(
        {
          runId: randomUUID(),
          forwardedProps: {
            applicationPlanningRecovery: {
              ...(typeof action === 'string' ? { action } : action),
              workspaceRoot: application.workspaceRoot,
              applicationId: application.id
            }
          }
        },
        subscriber
      ),
      timeout
    ])
    envelope = readRecoveryState(result.result) ?? envelope
  } finally {
    if (timeoutId !== undefined) globalThis.clearTimeout(timeoutId)
  }
  if (!envelope) throw new Error('读取应用规划权威状态没有返回有效的 AG-UI 信封。')
  return envelope
}

/** 读取 Runtime、Thread checkpoint 或文档的统一事实投影。 */
async function readApplicationPlanningAuthoritativeSnapshotOnce(
  application: Pick<ApplicationConfig, 'id' | 'workspaceRoot'>,
  threadId: string,
  action: PlanningRecoveryAction = 'get'
): Promise<ApplicationPlanningAuthoritativeSnapshot | undefined> {
  const envelope = await readRecoveryEnvelopeOnce(application, threadId, action)
  if (envelope.status === 'failed') {
    const message = envelope.error?.message || '读取应用规划权威状态失败。'
    throw new Error(message)
  }
  if (envelope.checkpointAvailable === false) return undefined
  const workflow = readWorkflowPayload(envelope)
  if (!workflow) throw new Error('读取应用规划权威状态没有返回有效的 Workflow 快照。')
  if (workflow.threadId !== threadId) {
    throw new Error('应用规划权威状态与请求 thread 不匹配。')
  }
  const recovery = applicationPlanningRecoveryProjection(workflow)
  if (!recovery || recovery.threadId !== threadId) {
    throw new Error('读取应用规划权威状态没有返回有效的 Recovery Projection。')
  }
  return { workflow, recovery }
}

/** 显式进入开发时只把用户决定记录到当前 Thread，不发起生成或资格校验。 */
export async function enterApplicationPlanningDevelopment(application: Pick<ApplicationConfig, 'id' | 'workspaceRoot'>, threadId: string): Promise<void> {
  await readApplicationPlanningAuthoritativeSnapshotOnce(application, threadId, 'enter_development')
}

/** 在原规划线程中返回选中的步骤，并读取新生成的权威确认门。 */
export async function editApplicationPlanningStep(
  application: Pick<ApplicationConfig, 'id' | 'workspaceRoot'>,
  threadId: string,
  input: { step: number; sourceRunId: string; gateId?: string }
): Promise<ApplicationPlanningAuthoritativeSnapshot | undefined> {
  return readApplicationPlanningAuthoritativeSnapshotOnce(application, threadId, { action: 'edit_step', ...input })
}

/** 以最多两次、单次二十秒的有界读取获取 application planning 权威状态。 */
export async function readApplicationPlanningAuthoritativeSnapshot(
  application: ApplicationConfig,
  threadId: string
): Promise<ApplicationPlanningAuthoritativeSnapshot | undefined> {
  let lastError: unknown
  for (let attempt = 0; attempt < APPLICATION_PLANNING_RECONCILE_ATTEMPTS; attempt += 1) {
    try {
      return await readApplicationPlanningAuthoritativeSnapshotOnce(application, threadId)
    } catch (reason) {
      if (
        isAuthenticationFailure(reason)
      ) {
        throw reason
      }
      lastError = reason
      if (attempt + 1 < APPLICATION_PLANNING_RECONCILE_ATTEMPTS) {
        await new Promise<void>((resolve) =>
          globalThis.setTimeout(resolve, APPLICATION_PLANNING_RECONCILE_RETRY_DELAY_MS)
        )
      }
    }
  }
  throw lastError instanceof Error ? lastError : new Error('读取应用规划权威状态失败。')
}

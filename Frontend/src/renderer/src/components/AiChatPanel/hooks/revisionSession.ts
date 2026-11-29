import type {
  ChatSessionRevisionContext,
  ChatSessionSummary
} from '../../../service/chatSessions'
import type {
  ApplicationLifecycle,
  WorkflowDesignStageRevisionStart,
  WorkflowFormalRevisionBranch,
  WorkflowRevisionContinuation
} from '../../../typings'
import type { WorkflowRunPayload } from '../../../typings'
import type { AgentChatMessage } from '../types'
import type { SessionIdentity } from './sessionRuntime'
import type { WorkbenchPhase } from '../../../workbenchPhase'
import { sessionToRestoreForPhase } from './phaseSessionSelection'
import { planningWorkflowPhase } from '../../../service/applicationPlanningWorkflowState'

type PlanningFormalRevision = Pick<NonNullable<ApplicationLifecycle['activeFormalRevision']>,
  'changeId' | 'formalBranch' | 'sourceThreadId' | 'sourceRunId' | 'request' | 'target' | 'impactInteractionId' | 'planningThreadId'>

/** 当前修订的展示身份只来自对应 Thread 的 checkpoint，不读取生命周期进度。 */
export function planningFormalRevision(workflow?: WorkflowRunPayload): PlanningFormalRevision | undefined {
  const value = workflow?.state?.formal_revision
  if (!value || typeof value !== 'object') return undefined
  return { ...value, planningThreadId: workflow?.threadId } as PlanningFormalRevision
}

/** 正式交接使用原确认卡绑定的目标；无显式目标的应用对话不得传出空对象。 */
export function revisionStartTarget(
  workflow: WorkflowRunPayload
): Record<string, unknown> {
  const candidates = [workflow.state?.change_target, workflow.summary.target]
  return (candidates.find((target) => target && typeof target === 'object' &&
    ['application', 'page', 'endpoint'].includes(String((target as Record<string, unknown>).type))) ||
    { type: 'application' }) as Record<string, unknown>
}

/** 后端已授权续接后选择本机输出会话；来源历史缺失不影响续接资格。 */
export function revisionContinuationOutputSession(
  sessions: ChatSessionSummary[],
  applicationId: string,
  source: SessionIdentity | undefined,
  continuation: WorkflowRevisionContinuation
): ChatSessionSummary | undefined {
  const applicationSessions = sessions.filter((session) => session.workflowId === applicationId)
  return (source && revisionDevelopmentSessionForContinuation(applicationSessions, source, continuation)) ||
    sessionToRestoreForPhase(applicationSessions, 'development')
}

/** 为一次已批准的 formal revision 创建独立前端会话身份。 */
export function createFormalRevisionSessionContext(
  input: WorkflowDesignStageRevisionStart,
  planningThreadId: string
): ChatSessionRevisionContext {
  return {
    kind: 'formal_revision',
    sessionRole: 'design',
    formalBranch: input.impact.formalBranch,
    impactInteractionId: input.impact.interactionId,
    sourceSessionId: input.sourceSessionId,
    sourceConversationThreadId: input.sourceConversationThreadId,
    sourceRunId: input.sourceRunId,
    planningThreadId
  }
}

/** 按 revision 来源身份寻找发起二次修改的原始开发会话。 */
export function revisionDevelopmentSessionForContinuation(
  sessions: ChatSessionSummary[],
  source: SessionIdentity,
  continuation: WorkflowRevisionContinuation
): ChatSessionSummary | undefined {
  const sourceContext = source.revisionContext
  if (
    !sourceContext ||
    sourceContext.kind !== 'formal_revision' ||
    sourceContext.sessionRole !== 'design' ||
    sourceContext.changeId !== continuation.changeId ||
    sourceContext.formalBranch !== continuation.formalBranch
  ) {
    return undefined
  }
  return sessions.find((session) => {
    return (
      session.workflowId === source.workflowId &&
      session.workbenchPhase === 'development' &&
      session.stage === 'DEVELOPMENT' &&
      session.id === sourceContext.sourceSessionId &&
      session.threadId === sourceContext.sourceConversationThreadId
    )
  })
}

/** 移除未完成的空占位消息，并把二次修改开发入口卡合入会话。 */
export function appendRevisionDevelopmentEntryMessage(
  messages: AgentChatMessage[],
  entry: AgentChatMessage
): AgentChatMessage[] {
  const retainedMessages = messages.filter(
    (item) =>
      !(
        item.role === 'assistant' &&
        !item.content.trim() &&
        !item.workflow &&
        !item.error &&
        !item.revisionHandoff
      )
  )
  return [...retainedMessages, entry]
}

/** 用当前 Thread 的正式修订事实 为前端会话补上服务端签发的 changeId。 */
export function bindRevisionSessionChangeId(context: ChatSessionRevisionContext | undefined, workflow: WorkflowRunPayload | undefined): ChatSessionRevisionContext | undefined {
  if (!context) return undefined
  const active = planningFormalRevision(workflow)
  if (!active || active.impactInteractionId !== context.impactInteractionId || active.sourceRunId !== context.sourceRunId) return context
  return { ...context, planningThreadId: active.planningThreadId, changeId: active.changeId }
}

/** 为一次设计到规划的入口生成稳定去重键；新的 revision 或门禁必须得到不同键。 */
export function planningStageTransitionKey(
  checkpointThreadId: string,
  gateIdentity: string,
  context?: ChatSessionRevisionContext
): string {
  const revisionIdentity = String(context?.changeId || context?.impactInteractionId || '').trim()
  return revisionIdentity
    ? `revision-plan:${revisionIdentity}:${gateIdentity.trim()}`
    : `planning-entry:${checkpointThreadId.trim()}:${gateIdentity.trim()}`
}

/** 冷恢复时按当前业务阶段和完整 revision 身份选择 StageSession。 */
export function activeFormalRevisionStageSession(sessions: ChatSessionSummary[], workflow: WorkflowRunPayload | undefined, workflowId: string, phase: 'product' | 'planning'): ChatSessionSummary | undefined {
  const active = planningFormalRevision(workflow)
  if (!active) return undefined
  return sessions.find((session) => session.workflowId === workflowId && session.workbenchPhase === phase &&
    session.revisionContext?.impactInteractionId === active.impactInteractionId &&
    session.revisionContext?.sourceRunId === active.sourceRunId &&
    session.revisionContext.sourceConversationThreadId === active.sourceThreadId &&
    session.revisionContext?.formalBranch === active.formalBranch &&
    (!session.revisionContext.changeId || session.revisionContext.changeId === active.changeId) &&
    session.revisionContext.planningThreadId === active.planningThreadId)
}

/** DESIGN → PLAN 交接时按当前 Thread 的正式修订事实选择原需求设计会话。 */
export function formalRevisionPlanningSourceSession(sessions: ChatSessionSummary[], workflow: WorkflowRunPayload | undefined, workflowId: string): ChatSessionSummary | undefined {
  return activeFormalRevisionStageSession(sessions, workflow, workflowId, 'product')
}

/** continuation 到达时优先选择规划会话；规划会话缺失时退回同一 revision 的产品会话。 */
export function formalRevisionContinuationSourceSession(sessions: ChatSessionSummary[], workflow: WorkflowRunPayload | undefined, workflowId: string): ChatSessionSummary | undefined {
  return activeFormalRevisionStageSession(sessions, workflow, workflowId, 'planning') || formalRevisionPlanningSourceSession(sessions, workflow, workflowId)
}

/** 根据 formal branch 返回正式修改首次进入的可见阶段。 */
export function initialFormalRevisionPhase(
  branch: WorkflowFormalRevisionBranch
): 'product' | 'planning' {
  return branch === 'design_stage_revision' ? 'product' : 'planning'
}

/** 后端已接纳或读取结果未知时保留正式修订展示会话，只有确定未入场才允许撤销。 */
export function retainFormalRevisionSessionAfterStart(input: WorkflowDesignStageRevisionStart, workflow: WorkflowRunPayload | undefined, targetThreadId?: string): boolean {
  if (!workflow) return true
  const active = planningFormalRevision(workflow)
  return Boolean((active?.impactInteractionId === input.impact.interactionId && active.sourceRunId === input.sourceRunId) || targetThreadId === workflow.threadId)
}

/** 判断当前正式修订是否允许恢复指定阶段的展示会话，不启动或重放 Graph。 */
export function formalRevisionHandoffRestorable(workflow: WorkflowRunPayload | undefined, phase: WorkbenchPhase): boolean {
  const node = planningWorkflowPhase(workflow)
  const current = node.startsWith('technical_planning') || node.startsWith('template_') ? 'planning' : 'product'
  return Boolean(planningFormalRevision(workflow) && phase === current && workflow?.summary.status !== 'completed')
}

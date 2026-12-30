import type { WorkflowDesignStageRevisionStart, WorkflowRevisionImpact } from '../../typings'
import type { ApplicationPlanningAuthoritativeSnapshot } from '../../service/applicationPlanningRecovery'
import type { SessionIdentity } from './hooks/sessionRuntime'
import type { WorkflowRunPayload } from '../../typings'
import { technicalPlanningGate } from '../../service/technicalPlanningConfiguration'

/** 技术修订的当前 Thread 已进入真实节点时显示原阶段会话。 */
export function technicalRevisionStageEntryReady(
  session: SessionIdentity, workflow: WorkflowRunPayload | undefined
): boolean {
  if (!workflow || workflow.threadId !== session.threadId) return false
  if (technicalPlanningGate(workflow)?.contractRevision) return true
  return Boolean(workflow.state?.change_id &&
    String(workflow.state.phase || workflow.summary.phase || '').startsWith('technical_planning'))
}

/** 来源会话只负责定位 Thread，继续位置由其 checkpoint 决定。 */
export function formalRevisionRetryThread(session: SessionIdentity): string {
  return session.revisionContext?.planningThreadId || session.threadId
}

/** 只从已确认创建的目标阶段会话和来源 Thread checkpoint 还原原启动请求。 */
export function pendingFormalRevisionStart(
  workflow: WorkflowRunPayload | undefined,
  session: SessionIdentity | undefined
): WorkflowDesignStageRevisionStart | undefined {
  const context = session?.revisionContext
  const state = workflow?.state
  const impact = state?.revision_impact as WorkflowRevisionImpact | undefined
  const request = String(state?.request || '')
  const target = state?.change_target as Record<string, unknown> | undefined
  if (!context || !impact || !request || !target) return undefined
  return { request, target, impact, sourceSessionId: context.sourceSessionId,
    sourceConversationThreadId: context.sourceConversationThreadId, sourceRunId: context.sourceRunId }
}

/** 显式重试直接消费 Thread 的当前事实，不比较旧 lifecycle 阶段、版本或归属。 */
export async function retryFormalRevisionStart(input: {
  session: SessionIdentity
  read: () => Promise<{ snapshot?: ApplicationPlanningAuthoritativeSnapshot }>
  start: (request: WorkflowDesignStageRevisionStart) => Promise<void>
  recover: () => void
}): Promise<void> {
  const { snapshot } = await input.read()
  if (snapshot?.workflow.state?.change_id) {
    input.recover()
    return
  }
  const request = pendingFormalRevisionStart(snapshot?.workflow, input.session)
  if (request) await input.start(request)
  else input.recover()
}

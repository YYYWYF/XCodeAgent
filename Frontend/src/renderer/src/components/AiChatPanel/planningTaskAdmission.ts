import type { WorkflowRunPayload } from '../../typings'
import type { ApplicationPlanningCurrentState } from '../../service/activeApplicationPlanning'
import { planningWorkflowPhase } from '../../service/applicationPlanningWorkflowState'
import { workbenchPhaseForNode, type WorkbenchPhase } from '../../workbenchPhase'

export type PlanningTaskBlock = {
  phase: 'product' | 'planning'
  message: string
  actionLabel: string
}

/** 实时运行优先，其次使用当前 Thread 的恢复事实；文档和未完成节点不能证明后台仍在运行。 */
export function planningTaskBlock(state?: ApplicationPlanningCurrentState, currentPhase: WorkbenchPhase = 'planning'): PlanningTaskBlock | undefined {
  const runtimeRunning = state?.transportState === 'running' ||
    Boolean(state?.endRequested && state.transportState === 'reconciling')
  const checkpointRunning = !state?.checkpointMissing && state?.recovery?.classification === 'running'
  if (!runtimeRunning && !checkpointRunning) return undefined
  const phase = workbenchPhaseForNode(planningWorkflowPhase(state?.workflow), currentPhase) === 'product'
    ? 'product' : 'planning'
  const label = phase === 'product' ? '需求' : '计划'
  const task = phase === 'product' ? '需求任务' : '计划'
  return { phase, message: `${label}阶段正在运行，请先完成或结束当前${task}`,
    actionLabel: `返回${label}阶段` }
}

/** 阶段准入失败只显示后端业务说明，传输层异常类型不作为用户提示。 */
export function planningAdmissionFailureMessage(workflow?: WorkflowRunPayload): string | undefined {
  if (workflow?.summary.status !== 'failed' || ![
    'APPLICATION_PLAN_IN_PROGRESS', 'APPLICATION_REQUIREMENT_IN_PROGRESS'
  ].includes(String(workflow.summary.errorCode))) return undefined
  return workflow.summary.message
}

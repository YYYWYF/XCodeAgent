import type { ApplicationConfig, ApplicationLifecycle, WorkflowRunPayload } from '../../typings'
import { deriveWorkbenchPhase, hasApplicationEnteredDevelopment, type WorkbenchPhase } from '../../workbenchPhase'
import { planningWorkflowPhase, planningWorkflowStage } from '../../service/applicationPlanningWorkflowState'
import { sameApplicationWorkspace } from '../../service/applicationWorkspace'
import { technicalPlanningGate } from '../../service/technicalPlanningConfiguration'
import type { SessionExecutionEntry } from './hooks/sessionRuntime'

export type PlanningStageAccess = {
  stageActive: boolean
  historyOnly: boolean
  message: string
  destination?: WorkbenchPhase
  transitioning?: boolean
  developmentRunning?: boolean
}

/** 用户已主动回到设计阶段时，顶部计划入口已可返回，不再重复占用抽屉底部历史提示。 */
export function planningHistoryNoticeVisible(phase: WorkbenchPhase): boolean {
  return phase !== 'product'
}

/** 只定位当前应用目录里仍登记的开发运行，切换浏览阶段不会结束或转移该运行。 */
export function runningDevelopmentSession(
  executions: readonly SessionExecutionEntry[],
  application: Pick<ApplicationConfig, 'id' | 'workspaceRoot'>
): SessionExecutionEntry | undefined {
  return executions.find((entry) => entry.identity.workbenchPhase === 'development' &&
    sameApplicationWorkspace(application, { id: entry.identity.workflowId, workspaceRoot: entry.identity.workspaceRoot }))
}

/** 阶段线程已交接但入口确认尚未提交时，原确认门仍归当前 PLAN 会话处理。 */
export function planningStageEntryTransferred(
  workflow: WorkflowRunPayload | undefined
): boolean {
  return Boolean(technicalPlanningGate(workflow)) || (planningWorkflowPhase(workflow) === 'planning_stage_entry' &&
    (workflow?.state?.planning_stage_handoff as { targetPhase?: string } | undefined)?.targetPhase === 'planning')
}

/** 初始会话通过明确 entryKey 绑定后台规划，交接后的会话则直接使用其 Graph thread。 */
export function planningSessionOwnsThread(
  session: { threadId?: string; entryKey?: string } | undefined,
  threadId: string | undefined
): boolean {
  return Boolean(threadId && session && (session.threadId === threadId || session.entryKey === threadId))
}

/** 只以当前业务阶段和权威线程开放规划操作，浏览记录不能重新激活历史阶段。 */
export function planningStageAccess(input: {
  phase: WorkbenchPhase
  /** 与顶部导航共用本轮已确定的执行阶段，不用当前浏览位置推断任务阶段。 */
  executionPhase?: WorkbenchPhase
  lifecycle?: ApplicationLifecycle
  workflow?: WorkflowRunPayload
  awaitingInitialRequest?: boolean
  enteredDevelopment: boolean
  developmentRunning?: boolean
  sessionThreadId?: string
  sessionEntryKey?: string
  enteringStage?: boolean
  pendingStageEntryTransferred?: boolean
}): PlanningStageAccess {
  const { phase, sessionThreadId } = input
  const enteredDevelopment = input.enteredDevelopment || hasApplicationEnteredDevelopment(input.workflow)
  if (!['product', 'planning'].includes(phase)) {
    return { stageActive: false, historyOnly: false, message: '' }
  }
  // 实时开发任务优先于旧规划 checkpoint；上游只回看，不显示开发任务的结束或调试入口。
  if (input.developmentRunning) {
    return { stageActive: false, historyOnly: true, developmentRunning: true, destination: 'development',
      message: '当前会话仅供查看，暂时不能对话。请前往开发阶段查看任务进度。' }
  }
  if (!input.workflow) {
    if (input.awaitingInitialRequest && phase === 'product') return { stageActive: true, historyOnly: false, message: '' }
    if (phase === 'planning' && input.enteringStage) return planningStageTransitionAccess()
    return { stageActive: false, historyOnly: true, message: '正在同步当前流程，历史会话暂时仅供查看。' }
  }
  const finished = planningWorkflowStage(input.workflow) === 'ready_for_workbench'
  const current = finished && enteredDevelopment ? 'development'
    : input.pendingStageEntryTransferred ? 'planning'
      : deriveWorkbenchPhase(undefined, input.workflow, input.executionPhase)
  // 首次模板就绪后保留计划卡的“进入开发”操作；进入开发后不再开放该历史阶段。
  const initialPlanningReady = current === 'development' && phase === 'planning' && !enteredDevelopment &&
    input.workflow.summary.status === 'completed'
  const stageActive = initialPlanningReady || current === phase
  const historicalSession = Boolean(sessionThreadId && !planningSessionOwnsThread({
    threadId: sessionThreadId, entryKey: input.sessionEntryKey
  }, input.workflow.threadId))
  // 仅真实交接事务在途时展示同步态，不把尚未换绑的 Lifecycle 当作历史回退。
  if (phase === 'planning' && input.enteringStage && (!stageActive || historicalSession)) {
    return planningStageTransitionAccess()
  }
  if (stageActive && !historicalSession) {
    return { stageActive, historyOnly: false, message: '' }
  }
  if (stageActive) {
    return { stageActive, historyOnly: true,
      message: '此会话仅供查看，请返回当前流程的会话继续对话和确认。', destination: phase }
  }
  if (current === 'product') {
    return { stageActive, historyOnly: true,
      message: '当前流程已返回需求阶段，请完成需求和 UI 确认后再进入计划阶段。', destination: 'product' }
  }
  if (current === 'planning') {
    return { stageActive, historyOnly: true,
      message: '需求阶段已完成。如需调整需求，请在当前计划阶段提出。', destination: 'planning' }
  }
  return { stageActive, historyOnly: true,
    message: '此阶段仅供查看历史会话。如需新增或调整需求，请在开发阶段提出。', destination: 'development' }
}

/** 交接期间保持只读门禁，但不展示错误阶段判断或跳转到旧会话的按钮。 */
function planningStageTransitionAccess(): PlanningStageAccess {
  return { stageActive: false, historyOnly: true, transitioning: true,
    message: '正在同步已确认的设计与当前计划会话，请稍候。' }
}

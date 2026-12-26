import type { ApplicationLifecycle, WorkflowRunPayload, WorkbenchExecution } from '../../typings'
import type { AgentChatMessage } from './types'
import type { SessionIdentity } from './hooks/sessionRuntime'
import type { ApplicationPlanningCurrentState } from '../../service/activeApplicationPlanning'
import { planningWorkflowIsActivelyRunning } from '../../service/applicationPlanningWorkflowState'
import { readWorkflowPayload } from '../../service/agUiAgent'
import { stageRestartTitle } from '../../service/recoveryIncident'

/** 重入后的后台规划继续提供停止入口；权威待确认或终态不能被旧 running 消息覆盖。 */
export function planningGenerationRunning(state?: ApplicationPlanningCurrentState): boolean {
  if (!state) return false
  if (state.transportState === 'running') return true
  if (state.checkpointMissing) return false
  // 只读同步不会建立生成流，恢复投影才是后台是否仍在运行的依据。
  if (state.recovery) return state.recovery.classification === 'running'
  return planningWorkflowIsActivelyRunning(state.workflow)
}

/** 从权威生命周期定位当前可见会话的执行，禁止借用其它会话的进度。 */
export function ownedWorkbenchExecution(
  lifecycle?: ApplicationLifecycle,
  session?: SessionIdentity
): WorkbenchExecution | undefined {
  if (!session || lifecycle?.application.id !== session.workflowId) return undefined
  const execution = Object.values(lifecycle?.activeExecutions || {})
    .filter((entry) => entry.ownerSessionId === session.sessionId)
    .sort((left, right) => right.startedAt.localeCompare(left.startedAt))[0]
  // Durable Recovery 已证明源 Run 终结时，旧 lifecycle running 不能重新锁住重试入口。
  const recovery = lifecycle.extensions.executionRecovery?.candidates.find(
    (candidate) =>
      candidate.executionKind === 'workbench' &&
      candidate.sourceRunId === execution?.runId &&
      candidate.ownerSessionId === session.sessionId &&
      candidate.threadId === execution?.threadId
  )
  if (execution && recovery?.executionStatus === 'failed') return { ...execution, status: 'failed' }
  if (execution && recovery?.executionStatus === 'interrupted')
    return { ...execution, status: 'stopped' }
  return execution
}

/** 判断后端是否仍在执行，实时连接丢失不等于业务运行已结束。 */
export function workbenchExecutionRunning(execution?: WorkbenchExecution): boolean {
  return Boolean(execution && ['starting', 'running', 'stopping'].includes(execution.status))
}

/** 当前 Runtime 或 Thread checkpoint 决定运行展示，终态不受旧 execution 镜像影响。 */
export function workbenchWorkflowRunning(workflow?: WorkflowRunPayload): boolean {
  return ['starting', 'running', 'stopping'].includes(String(workflow?.summary.status || ''))
}

/** 只选择实时 Runtime 或当前 Thread checkpoint；旧执行登记仅可补充历史进度正文。 */
export function resolveCurrentWorkbenchWorkflow(
  runtimeWorkflow?: WorkflowRunPayload,
  lifecycle?: ApplicationLifecycle
): WorkflowRunPayload | undefined {
  const workflow = runtimeWorkflow || readWorkflowPayload(lifecycle?.extensions.sessionWorkflow)
  // 后端已确认原执行退出，断流前的运行帧不能遮住重跑按钮或触发继续轮询。
  if (workflow && lifecycle?.extensions.executionRecovery?.candidates.some((candidate) =>
    candidate.sourceRunId === workflow.runId && candidate.threadId === workflow.threadId &&
    stageRestartTitle(candidate)
  )) return undefined
  return workflow
}

/** 本地流或重开后恢复的当前执行共用结束入口，不因缺少本地连接隐藏控制。 */
export function generationControlOwner(
  localWorkflowRunning: boolean,
  restoredWorkflowRunning: boolean,
  planningRunning: boolean
): 'workflow' | 'planning' | undefined {
  if (localWorkflowRunning || restoredWorkflowRunning) return 'workflow'
  return planningRunning ? 'planning' : undefined
}

/** 将已有只读进度恢复为现有消息组件可消费的展示数据，不登记或启动新 Run。 */
export function restoreWorkbenchPresentation(
  messages: AgentChatMessage[],
  lifecycle?: ApplicationLifecycle,
  session?: SessionIdentity,
  currentWorkflow?: WorkflowRunPayload
): { workflow?: WorkflowRunPayload; messages: AgentChatMessage[] } {
  // 当前 Runtime 优先，其次服务端读取的 Thread checkpoint；旧待确认镜像不重建业务卡片。
  const workflowForDisplay = resolveCurrentWorkbenchWorkflow(currentWorkflow, lifecycle)
  if (workflowForDisplay) return { workflow: workflowForDisplay, messages }
  const execution = ownedWorkbenchExecution(lifecycle, session)
  const restart = lifecycle?.extensions.executionRecovery?.candidates.find((item) =>
    item.ownerSessionId === session?.sessionId && item.sourceRunId === execution?.runId &&
    item.threadId === execution?.threadId && stageRestartTitle(item)
  )
  const titleForRestart = restart && stageRestartTitle(restart)
  if (restart && titleForRestart) {
    // 只整理原 Run 的展示副本，保留已完成检查，撤下没有结果的转圈行。
    const review = restart.recoveryActionPlan.primaryAction?.targetNode === 'code_review'
    return { messages: messages.map((message) => {
      if (message.workflow?.runId !== restart.sourceRunId || message.workflow.threadId !== restart.threadId)
        return message
      // 运行卡由摘要状态控制。中断后旧扫描和一键修复只保留为历史，不再展示为活动任务。
      const workflow = review ? { ...message.workflow, summary: {
        ...message.workflow.summary, status: 'failed', message: titleForRestart
      } } : message.workflow
      return { ...message, workflow, processSteps: message.processSteps?.map((step) => {
        if (review) {
          return step.nodeName === 'code_review' && step.status === 'running'
            ? { ...step, title: titleForRestart, detail: restart.message, status: 'failed' as const }
            : step
        }
        if (step.nodeName !== 'integration_test' || !step.checks?.some((check) => check.status === 'running'))
          return step
        return { ...step, title: titleForRestart, detail: restart.message, status: 'failed' as const,
          checks: step.checks.filter((check) => check.status !== 'running') }
      }) }
    }) }
  }
  if (!execution || (!workbenchExecutionRunning(execution) && execution.status !== 'failed'))
    return { messages }
  const projection = lifecycle?.extensions.workbenchProgress?.[execution.runId]
  const dag =
    projection?.threadId === execution.threadId &&
    projection.ownerSessionId === execution.ownerSessionId
      ? projection.dagGeneration
      : undefined
  const existingIndex = messages.findIndex(
    (item) => item.role === 'assistant' && item.workflow?.runId === execution.runId &&
      item.workflow.threadId === execution.threadId
  )
  const existing = messages[existingIndex]
  const title = execution.phase === 'prepare_build_tasks' ? '生成执行计划' : '执行当前任务'
  const status = execution.status === 'failed' ? 'failed' : execution.status === 'stopping' ? 'stopping' : 'running'
  const target = execution.developmentTarget
  const workflow: WorkflowRunPayload = {
    ...existing?.workflow,
    runId: execution.runId,
    threadId: execution.threadId,
    summary: { ...existing?.workflow?.summary, status, phase: execution.phase, lifecycle },
    state: {
      ...existing?.workflow?.state,
      selectedPageId:
        (target?.type === 'page' ? target.pageId : undefined) ||
        execution.pageId ||
        (execution.scope === 'page' ? execution.targetId : undefined),
      selectedApiContractId: target?.type === 'endpoint' ? target.apiContractId : undefined,
      selectedEndpointId: target?.type === 'endpoint' ? target.endpointId : undefined,
      selectedEntityId: target?.type === 'entity' ? target.entityId : undefined
    },
    events: existing?.workflow?.events || []
  }
  const steps = [...(existing?.processSteps || [])]
  // 已有实时消息优先保留更高 revision，读取投影不得使进度倒退。
  const stepIndex = steps.findIndex(
    (step) => step.nodeName === execution.phase && Boolean(step.dagGeneration)
  )
  const previous = steps[stepIndex]?.dagGeneration
  const snapshot =
    previous &&
    dag &&
    previous.planningRunId === dag.planningRunId &&
    previous.revision > dag.revision
      ? previous
      : dag
  if (snapshot || !steps.length) {
    const step = {
      id: `restored:${execution.runId}:${execution.phase}`,
      kind: 'workflow' as const,
      status: status === 'failed' ? 'failed' as const : 'running' as const,
      title,
      detail: status === 'failed' ? '执行计划生成失败' : '正在执行',
      sequence: 0,
      nodeName: execution.phase,
      dagGeneration: snapshot
    }
    if (stepIndex >= 0) steps[stepIndex] = { ...steps[stepIndex], ...step }
    else steps.push(step)
  }
  const restored: AgentChatMessage = {
    ...existing,
    id: existing?.id ?? -Date.parse(execution.startedAt),
    role: 'assistant',
    content: existing?.content || '',
    createdAt: existing?.createdAt ?? Date.parse(execution.startedAt),
    workflow,
    processSteps: steps
  }
  const result = [...messages]
  if (existingIndex >= 0) result[existingIndex] = restored
  else result.push(restored)
  return { workflow, messages: result }
}

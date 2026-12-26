import { currentBuildFailureMessage } from './buildFailureMessage'
import type { ApplicationPlanningCurrentState } from './activeApplicationPlanning'
import type { ExecutionRecoveryCandidate, WorkflowRunPayload } from '../typings'
import type {
  RecoveryAction,
  RecoveryActionPlan,
  RecoveryFailureDiagnostic
} from './recoveryActionPlan'
import { parseRecoveryFailureDiagnostic } from './recoveryActionPlan'
import { isTemplateEngineFailure } from './recoveryFailureMessage'

export type RecoveryIncidentPresentation =
  | {
      kind: 'recoverable'
      title: string
      failureDiagnostic?: RecoveryFailureDiagnostic | null
      failureMessage?: string
      recoveryMessage: string
      action: RecoveryAction
      retryNode?: string
      incidentId: string
    }
  | {
      kind: 'needs_attention'
      title: string
      failureDiagnostic?: RecoveryFailureDiagnostic | null
      failureMessage?: string
      recoveryMessage: string
      reasonCode: string
      technicalMessage?: string
    }

const MODEL_PLANNING_FAILURE_CODE = 'UNIT_GENERATION_INFRASTRUCTURE_FAILURE'
const MODEL_PLANNING_FAILURE_PREFIX = 'UNIT_GENERATION_MODEL_'
const DIRECT_MODIFICATION_SCOPE_DENIED_CODE = 'DIRECT_MODIFICATION_SCOPE_DENIED'
const DIRECT_MODIFICATION_SCOPE_DENIED_MESSAGE_PREFIX = '无权修改（超出职责范围）：'

/** 从结构化错误码或拒绝消息识别二次修改的职责范围拒绝。 */
export function isDirectModificationScopeDenied(
  workflow?: WorkflowRunPayload,
  message?: string
): boolean {
  const result = workflow?.state
  const stateResult = workflow?.state?.direct_modification_result
  const resultErrorCode = result && typeof result === 'object'
    ? (result as Record<string, unknown>).errorCode : undefined
  const stateErrorCode = stateResult && typeof stateResult === 'object'
    ? (stateResult as Record<string, unknown>).errorCode : undefined
  if ([workflow?.summary.errorCode, resultErrorCode, stateErrorCode]
    .includes(DIRECT_MODIFICATION_SCOPE_DENIED_CODE)) return true
  const candidates = [message, workflow?.summary.message]
  return candidates.some((value) =>
    typeof value === 'string' && value.trim().startsWith(DIRECT_MODIFICATION_SCOPE_DENIED_MESSAGE_PREFIX)
  )
}

/** 仅识别已定义的执行计划模型基础设施错误，不用关键词归因其他异常。 */
export function isWorkbenchModelPlanningFailure(
  errorCode?: string | null
): boolean {
  return errorCode === MODEL_PLANNING_FAILURE_CODE ||
    Boolean(errorCode?.startsWith(MODEL_PLANNING_FAILURE_PREFIX))
}

/** 从实时 Workflow 或恢复投影读取同一失败 Run 的公开诊断，保留各阶段真实错误。 */
function currentWorkbenchFailureDiagnostic(
  candidate: ExecutionRecoveryCandidate,
  workflow?: WorkflowRunPayload
): RecoveryFailureDiagnostic | undefined {
  if (candidate.executionStatus !== 'failed') return undefined
  const buildMessage = workflow?.runId === candidate.sourceRunId && workflow.threadId === candidate.threadId &&
    candidate.recoveryActionPlan.primaryAction?.targetNode === 'build' ? currentBuildFailureMessage(workflow) : undefined
  if (buildMessage) {
    const diagnostic = parseRecoveryFailureDiagnostic(workflow?.summary.failureDiagnostic) || candidate.failureDiagnostic
    if (diagnostic?.sourceRunId === candidate.sourceRunId) return { ...diagnostic, userMessage: buildMessage }
  }
  const persisted = candidate.failureDiagnostic
  if (
    persisted?.sourceRunId === candidate.sourceRunId &&
    (isWorkbenchModelPlanningFailure(persisted.code) || persisted.userMessage?.trim())
  ) return persisted
  const publicFailure = persisted?.sourceRunId === candidate.sourceRunId && persisted.message?.trim()
    ? persisted : undefined
  if (
    workflow?.runId !== candidate.sourceRunId ||
    workflow.threadId !== candidate.threadId ||
    workflow.summary.status !== 'failed'
  ) return publicFailure
  const live = parseRecoveryFailureDiagnostic(workflow.summary.failureDiagnostic)
  if (
    live && live.sourceRunId === candidate.sourceRunId &&
    (isWorkbenchModelPlanningFailure(live.code) || live.userMessage?.trim() || live.message?.trim()) &&
    typeof live.message === 'string' && live.message.trim()
  ) return live
  // 实时结构化模型错误比通用终态更具体；普通摘要不能覆盖当前持久化原始错误。
  if (typeof workflow.summary.errorCode === 'string' && isWorkbenchModelPlanningFailure(workflow.summary.errorCode)) return undefined
  return publicFailure
}

/** 从当前 Planning State 提取真实失败摘要，不把恢复说明误当成原始错误。 */
function currentPlanningFailureMessage(
  state: ApplicationPlanningCurrentState,
  actionPlan?: RecoveryActionPlan<'application_planning'> | null
): string | undefined {
  const recoveryMessage = actionPlan?.message.trim()
  const candidates = [
    state.recovery?.failureDiagnostic?.message,
    state.error,
    state.workflow?.summary?.status === 'failed' ? state.workflow.summary.message : undefined,
    (state.workflow?.state?.template_bootstrap as { error?: string } | undefined)?.error
  ]
  return candidates.find((value) => {
    const normalized = value?.trim()
    return Boolean(normalized && normalized !== recoveryMessage)
  })?.trim()
}

/** 只从 Backend durable ActionPlan 生成 Planning Recovery Incident。 */
export function applicationPlanningRecoveryIncident(
  state?: ApplicationPlanningCurrentState
): RecoveryIncidentPresentation | undefined {
  if (!state) return undefined
  // 当前 Planning transport 已进入执行时，旧 Incident 只保留为后台证据，
  // 不再显示“执行已中断”；失败收口后仍由最新对账结果决定恢复入口。
  if (state.transportState === 'running') return undefined
  const recovery = state.recovery
  const actionPlan = recovery?.recoveryActionPlan
  const templateFailure = recovery?.failureDiagnostic?.sourceRunId === recovery?.sourceRunId &&
    isTemplateEngineFailure(recovery?.failureDiagnostic)
  const failureTitle = recovery?.failureDiagnostic?.operation === 'template_reconcile'
    ? '模板更新失败' : '模板生成失败'
  if (recovery && actionPlan?.status === 'recoverable' && actionPlan.primaryAction) {
    return {
      kind: 'recoverable',
      title: actionPlan.reasonCode === 'STAGE_PREREQUISITE_INCOMPLETE'
        ? '前置文件需要重新生成' : templateFailure ? failureTitle
          : recovery.classification === 'failed' ? '当前执行失败' : '执行已中断',
      failureDiagnostic: actionPlan.reasonCode === 'STAGE_PREREQUISITE_INCOMPLETE' && recovery.failureDiagnostic
        ? { ...recovery.failureDiagnostic, userMessage: actionPlan.message } : recovery.failureDiagnostic,
      failureMessage: currentPlanningFailureMessage(state, actionPlan),
      recoveryMessage: actionPlan.message,
      action: actionPlan.primaryAction,
      incidentId: actionPlan.incidentId
    }
  }
  if (actionPlan?.status === 'needs_attention') {
    return {
      kind: 'needs_attention',
      title: templateFailure ? failureTitle : '执行需要处理',
      failureDiagnostic: recovery?.failureDiagnostic,
      failureMessage: currentPlanningFailureMessage(state, actionPlan),
      recoveryMessage: actionPlan.message,
      reasonCode: actionPlan.reasonCode
    }
  }

  // awaiting_user 的业务确认卡已经是唯一当前控制面，Recovery Incident 必须退让。
  if (actionPlan?.status === 'awaiting_user' || recovery?.classification === 'awaiting_user') {
    return undefined
  }
  return undefined
}

/** 只为后端明确签发的整阶段重跑动作生成标题，避免把普通失败误判为中断。 */
export function stageRestartTitle(candidate: ExecutionRecoveryCandidate): string | undefined {
  const action = candidate.recoveryActionPlan?.primaryAction
  if (action?.kind !== 'restart_stage') return undefined
  const interrupted = candidate.executionStatus === 'interrupted'
  if (action.targetNode === 'code_review') return interrupted ? '上次审查已中断' : '上次审查失败'
  if (action.targetNode === 'integration_test') return interrupted ? '上次测试已中断' : '上次测试失败'
  return undefined
}

/** 只从 Workbench ActionPlan 生成当前 Incident，禁止回退到 availability/canContinue 猜动作。 */
export function workbenchRecoveryIncident(
  candidate?: ExecutionRecoveryCandidate,
  workflow?: WorkflowRunPayload
): RecoveryIncidentPresentation | undefined {
  if (
    !candidate ||
    candidate.executionKind !== 'workbench' ||
    candidate.recoveryActionPlan.executionKind !== 'workbench'
  ) {
    return undefined
  }
  const actionPlan = candidate.recoveryActionPlan
  const buildRetry = candidate.executionStatus === 'failed' &&
    actionPlan.primaryAction?.targetNode === 'build' &&
    ['retry_failed_node', 'retry_business_node'].includes(actionPlan.primaryAction.kind)
  // 任务数量仅取同一失败 Run/Thread 的结构化摘要，禁止把 Workflow 节点数当任务数。
  const buildSummary = buildRetry && workflow?.runId === candidate.sourceRunId &&
    workflow.threadId === candidate.threadId && workflow.summary.status === 'failed'
    ? workflow.summary.buildSummary : undefined
  const completed = buildSummary?.completed
  const completedMessage = typeof completed === 'number' && Number.isInteger(completed) && completed >= 0
    ? `已完成 ${completed} 个任务，` : ''
  const failureDiagnostic = currentWorkbenchFailureDiagnostic(candidate, workflow)
  const rawFailureMessage = (buildRetry && workflow?.runId === candidate.sourceRunId && workflow.threadId === candidate.threadId
    ? currentBuildFailureMessage(workflow) : undefined) || failureDiagnostic?.message?.trim() || (
    workflow?.runId === candidate.sourceRunId &&
    workflow.threadId === candidate.threadId &&
    workflow.summary.status === 'failed'
      ? workflow.summary.message?.trim() || (
          workflow.summary.errorCode === MODEL_PLANNING_FAILURE_CODE
            ? '生成执行计划时，模型准备或调用失败。'
            : undefined
        )
      : undefined
  )
  const failureMessage = buildRetry && /^Workflow failed[：:]\s*完成 \d+ 个节点。$/.test(rawFailureMessage || '')
    ? '开发任务执行失败。' : rawFailureMessage
  if (actionPlan.status === 'recoverable' && actionPlan.primaryAction) {
    const restartTitle = stageRestartTitle(candidate)
    if (restartTitle) {
      return {
        kind: 'recoverable',
        title: restartTitle,
        failureDiagnostic,
        failureMessage,
        recoveryMessage: actionPlan.message,
        action: actionPlan.primaryAction,
        incidentId: actionPlan.incidentId
      }
    }
    const regenerate = actionPlan.reasonCode === 'STAGE_PREREQUISITE_INCOMPLETE'
    const databaseBusy = actionPlan.reasonCode === 'MANAGED_DATABASE_RESOURCE_BUSY'
    const retryingNode = ['retry_failed_node', 'retry_business_node'].includes(
      actionPlan.primaryAction.kind
    )
    const targetNode = actionPlan.primaryAction.targetNode
    const nodeLabel = targetNode ? WORKBENCH_RETRY_NODE_LABELS[targetNode] : undefined
    return {
      kind: 'recoverable',
      title: regenerate ? '前置文件需要重新生成' : retryingNode
        ? '当前执行失败'
        : '工作台执行需要恢复',
      failureDiagnostic: regenerate && failureDiagnostic
        ? { ...failureDiagnostic, userMessage: actionPlan.message } : failureDiagnostic,
      failureMessage,
      recoveryMessage: regenerate || databaseBusy ? actionPlan.message : buildRetry
        ? `${completedMessage}将保留已完成进度，${buildSummary?.retry_available === true
            ? '仅重试失败任务。'
            : buildSummary?.recovery_available === true
              ? '继续执行失败任务的修复计划。'
              : '继续处理失败任务。'}`
        : candidate.executionStatus === 'interrupted' && targetNode === 'build'
          ? '将从开发实现阶段重新开始，重新检查当前文件并执行任务清单。'
          : retryingNode && targetNode === 'integration_test'
            // 恢复入口由后端签发；此处只解释测试阶段重启，不在前端改写节点或预算。
            ? '将从测试阶段重新开始，重新检查当前代码，并重新计算本轮修复次数。'
          : retryingNode
        ? nodeLabel ? `将从「${nodeLabel}」节点重试。` : '重试时将重新确认执行起点。'
        : '可以继续当前执行。',
      action: retryingNode && !regenerate && !databaseBusy
        ? { ...actionPlan.primaryAction, label: '重试' }
        : actionPlan.primaryAction,
      incidentId: actionPlan.incidentId
    }
  }
  if (actionPlan.status === 'needs_attention') {
    return {
      kind: 'needs_attention',
      title: candidate.executionStatus === 'failed' ? '当前执行失败' : '执行未完成',
      failureDiagnostic,
      failureMessage,
      recoveryMessage: actionPlan.reasonCode === 'RETRY_ENTRY_NOT_FOUND'
        ? '找不到恢复入口，请手动发起流程。'
        : '请重试；系统会重新确认执行起点。',
      reasonCode: actionPlan.reasonCode
    }
  }
  return undefined
}

/** 将后端确认的工作台重试节点转换为用户可读名称。 */
const WORKBENCH_RETRY_NODE_LABELS: Record<string, string> = {
  prepare_build_tasks: '生成执行计划',
  build: '开发实现',
  code_review: '前后端代码审查',
  technical_planning: '生成技术规划'
}

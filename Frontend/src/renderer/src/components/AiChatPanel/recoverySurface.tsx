import { buildFailureMessageForDisplay } from '../../service/buildFailureMessage'
import { AuthorizationBootstrapRetryNotice } from './authorizationBootstrapRecovery'
import type { ReactElement } from 'react'
import { Modal } from 'antd'
import type { ApplicationPlanningCurrentState } from '../../service/activeApplicationPlanning'
import {
  applicationPlanningRecoveryIncident,
  workbenchRecoveryIncident
} from '../../service/recoveryIncident'
import type { ExecutionRecoveryCandidate, WorkflowRunPayload } from '../../typings'
import RecoveryIncidentCard from '../RecoveryIncidentCard/RecoveryIncidentCard'
import AgentErrorCard from '../AgentErrorCard'
import { recoveryFailureMessage } from '../../service/recoveryFailureMessage'
import { isDirectModificationScopeDenied } from '../../service/recoveryIncident'
import { isConversationWorkflow } from './conversationMode'

export type RecoverySurfaceProps = {
  isApplicationPlanningPhase: boolean
  planningState?: ApplicationPlanningCurrentState
  onRetryPlanning?: (advice?: string) => void
  activeExecutionRecovery?: ExecutionRecoveryCandidate
  currentWorkflow?: WorkflowRunPayload
  recoveryError?: string
  recoveryRunning: boolean
  inlineAuthorizationBootstrap?: boolean
  actionDisabled?: boolean
  onExecuteRecoveryAction: (candidate: ExecutionRecoveryCandidate, advice?: string) => void
  onRetryCurrentRecovery?: (advice?: string) => void
}

/** 统一渲染当前 Recovery Incident，Planning 与 Workbench 不再并列暴露旧恢复卡。 */
export default function RecoverySurface({
  isApplicationPlanningPhase,
  planningState,
  onRetryPlanning,
  activeExecutionRecovery,
  currentWorkflow,
  recoveryError,
  recoveryRunning,
  inlineAuthorizationBootstrap = false,
  actionDisabled = false,
  onExecuteRecoveryAction,
  onRetryCurrentRecovery
}: RecoverySurfaceProps): ReactElement | null {
  const incident = isApplicationPlanningPhase
    ? applicationPlanningRecoveryIncident(planningState)
    : workbenchRecoveryIncident(activeExecutionRecovery, currentWorkflow)
  if (!incident) return null
  recoveryError = buildFailureMessageForDisplay(recoveryError, currentWorkflow)

  /** 重试前保留后端动作的确认要求，并沿用统一先对账再恢复的调用。 */
  const retry = (): void => {
    if (actionDisabled || recoveryRunning) return
    const execute =
      onRetryCurrentRecovery ??
      (activeExecutionRecovery ? () => onExecuteRecoveryAction(activeExecutionRecovery) : undefined)
    const action = incident.kind === 'recoverable' ? incident.action : undefined
    if (action?.requiresConfirmation) {
      Modal.confirm({
        title: '确定执行此恢复操作？',
        content: action.description,
        cancelText: '取消',
        okText: '重试',
        onOk: execute
      })
    } else execute?.()
  }
  if (inlineAuthorizationBootstrap) {
    return (
      <AuthorizationBootstrapRetryNotice
        message={
          recoveryError ||
          recoveryFailureMessage(incident.failureDiagnostic) ||
          incident.failureMessage ||
          incident.recoveryMessage
        }
        onRetry={retry}
        retrying={recoveryRunning}
        disabled={actionDisabled}
      />
    )
  }

  // 仅二次修改复用普通错误重试入口，其他阶段保留原恢复卡和操作。
  if (
    !(incident.kind === 'needs_attention' && incident.reasonCode === 'RETRY_ENTRY_NOT_FOUND') &&
    !isApplicationPlanningPhase &&
    (activeExecutionRecovery
      ? activeExecutionRecovery.workflowScope === 'conversation'
      : isConversationWorkflow(currentWorkflow))
  ) {
    const denialMessage = recoveryError || incident.failureMessage || incident.recoveryMessage
    const scopeDenied = isDirectModificationScopeDenied(currentWorkflow, denialMessage)
    return (
      <div data-testid="workbench-recovery-incident">
        <AgentErrorCard
          title={scopeDenied ? '无权修改该路径' : '任务执行异常'}
          details={incident.failureDiagnostic?.message || incident.failureMessage}
          error={
            recoveryError ||
            recoveryFailureMessage(incident.failureDiagnostic) ||
            incident.failureMessage ||
            (activeExecutionRecovery?.executionStatus === 'interrupted'
              ? '执行已中断，未收到完成结果。请重试同步当前节点状态。'
              : incident.recoveryMessage)
          }
          onRetry={scopeDenied ? undefined : retry}
          retryDisabled={actionDisabled}
          retrying={recoveryRunning}
        />
      </div>
    )
  }

  const retryTarget = incident.kind === 'recoverable' ? incident.action?.targetNode : undefined
  const failedExecution = isApplicationPlanningPhase
    ? planningState?.recovery?.classification === 'failed'
    : activeExecutionRecovery?.executionStatus === 'failed'
  const adviceAvailable = Boolean(failedExecution) && (isApplicationPlanningPhase
    ? ['requirements', 'ui_confirmation', 'technical_planning', 'technical_planning_begin', 'technical_planning_generate']
      .includes(retryTarget || '')
    : retryTarget === 'integration_test')
  return (
    <RecoveryIncidentCard
      incident={incident}
      adviceAvailable={adviceAvailable}
      disabled={actionDisabled}
      error={isApplicationPlanningPhase ? recoveryError : undefined}
      onAction={
        isApplicationPlanningPhase
          ? onRetryPlanning
          : activeExecutionRecovery
            ? (advice) => onRetryCurrentRecovery
              ? onRetryCurrentRecovery(advice)
              : onExecuteRecoveryAction(activeExecutionRecovery, advice)
            : undefined
      }
      retrying={recoveryRunning}
      testId={
        isApplicationPlanningPhase
          ? 'application-planning-recovery-incident'
          : 'workbench-recovery-incident'
      }
    />
  )
}

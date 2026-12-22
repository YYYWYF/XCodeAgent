import { ArrowRightOutlined, PauseOutlined } from '@ant-design/icons'
import { Button, Modal, Typography } from 'antd'
import type { ReactElement } from 'react'
import type { RecoveryFailureDiagnostic } from '../../service/recoveryActionPlan'
import type { RecoveryIncidentPresentation } from '../../service/recoveryIncident'
import { recoveryFailureMessage } from '../../service/recoveryFailureMessage'
import { cx } from '../../utils'
import '../ApplicationPlanningRecoveryIncidentCard/ApplicationPlanningRecoveryIncidentCard.less'
import RetryEntryNotice from '../RetryEntryNotice'
import AgentErrorCard from '../AgentErrorCard'
import ErrorMessagePreview from '../AgentErrorCard/ErrorMessagePreview'
import DiagnosticDetails, { recoveryDiagnosticText } from './RecoveryDiagnosticDetails'
import RetryAdviceControls from '../AiChatPanel/components/RetryAdviceControls'

const { Text } = Typography

export type RecoveryIncidentCardProps = {
  incident: RecoveryIncidentPresentation
  onAction?: (advice?: string) => void
  adviceAvailable?: boolean
  retrying?: boolean
  disabled?: boolean
  error?: string
  testId?: string
}

/** 渲染 Planning 与 Workbench 共用的当前 Recovery Incident，动作仍由 Backend ActionPlan 决定。 */
export default function RecoveryIncidentCard({
  incident,
  onAction,
  adviceAvailable = false,
  retrying = false,
  disabled = false,
  error,
  testId = 'recovery-incident'
}: RecoveryIncidentCardProps): ReactElement {
  if (incident.kind === 'needs_attention' && incident.reasonCode === 'RETRY_ENTRY_NOT_FOUND') {
    return <RetryEntryNotice key={testId} />
  }
  const action = incident.kind === 'recoverable' ? incident.action : undefined
  const hasAction = incident.kind === 'recoverable' && Boolean(action)
  const canRetry = incident.kind === 'needs_attention'
  // 没有实际失败诊断的中断属于可继续提示，使用淡紫色区分正常停止与执行错误。
  const stopped = incident.kind === 'recoverable' && !error && !incident.failureMessage && !incident.failureDiagnostic

  /** 遵循 Backend requiresConfirmation，确认策略不由前端猜测。 */
  const handleAction = (advice?: string): void => {
    if (!onAction || retrying || disabled || (!hasAction && !canRetry)) return
    if (action?.requiresConfirmation) {
      Modal.confirm({
        title: '确定执行此恢复操作？',
        content: action.description,
        cancelText: '取消',
        okText: '继续',
        onOk: () => onAction(advice)
      })
      return
    }
    onAction(advice)
  }

  // 正常停止只换成紧凑提示卡，继续动作、确认要求和禁用状态仍复用原入口。
  if (stopped && incident.title === '执行已中断') {
    return (
      <div className={cx('application-planning-recovery-incident')} data-testid={testId}>
        <section className={cx('stopped-task-notice')} role="status" aria-label="已停止任务"
          aria-live="polite" aria-busy={retrying}>
          <span className={cx('stopped-task-notice-icon')} aria-hidden="true"><PauseOutlined /></span>
          <Text className={cx('stopped-task-notice-title')}>已停止任务</Text>
          {(hasAction || canRetry) && onAction ? (
            <Button className={cx('stopped-task-notice-action')} onClick={() => handleAction()}
              loading={retrying} disabled={disabled}>
              继续生成 <ArrowRightOutlined aria-hidden="true" />
            </Button>
          ) : null}
        </section>
      </div>
    )
  }

  return (
    <div className={cx('application-planning-recovery-incident',
      stopped && 'application-planning-recovery-incident--stopped')} data-testid={testId}>
      <AgentErrorCard title={incident.title} error={incident.recoveryMessage}
        summary={<>
          {(recoveryFailureMessage(incident.failureDiagnostic) || incident.failureMessage)?.trim() !== incident.recoveryMessage.trim()
            ? <FailureSummary diagnostic={incident.failureDiagnostic} message={incident.failureMessage} /> : null}
          <Text className={cx('application-planning-recovery-incident-recovery-message')} type="secondary">
            {incident.recoveryMessage}
          </Text>
          {error ? <Text className={cx('application-planning-recovery-incident-message')} type="danger">{error}</Text> : null}
          {adviceAvailable && hasAction && onAction && !stopped ? (
            <RetryAdviceControls actionLabel={action?.label || '重试'} disabled={disabled || retrying}
              onSubmit={(advice) => handleAction(advice)} />
          ) : null}
        </>}
        hint=""
        details={recoveryDiagnosticText(incident.failureDiagnostic) || error || incident.failureMessage || incident.recoveryMessage}
        diagnosticContent={incident.failureDiagnostic ? <DiagnosticDetails diagnostic={incident.failureDiagnostic} /> : undefined}
        retryLabel={action?.label || '重试'} retrying={retrying} retryDisabled={disabled}
        onRetry={(hasAction || canRetry) && onAction ? () => handleAction() : undefined} />
    </div>
  )
}

/** 在 Incident 默认区域直接展示失败诊断摘要，确保用户无需展开详情即可判断问题。 */
function FailureSummary({
  diagnostic,
  message
}: {
  diagnostic?: RecoveryFailureDiagnostic | null
  message?: string
}): ReactElement {
  const httpStatus = diagnostic?.httpStatus
  const model = diagnostic?.model?.trim()
  const diagnosticMessage = recoveryFailureMessage(diagnostic) || diagnostic?.message?.trim() || message?.trim()
  return (
    <div className={cx('application-planning-recovery-incident-failure')}>
      {httpStatus !== null && httpStatus !== undefined ? (
        <div className={cx('application-planning-recovery-incident-failure-fact')}>
          <Text className={cx('application-planning-recovery-incident-failure-label')}>
            HTTP 状态码
          </Text>
          <Text className={cx('application-planning-recovery-incident-headline')} strong>
            {httpStatus}
          </Text>
        </div>
      ) : null}
      {model ? (
        <div className={cx('application-planning-recovery-incident-failure-fact')}>
          <Text className={cx('application-planning-recovery-incident-failure-label')}>
            模型
          </Text>
          <Text className={cx('application-planning-recovery-incident-headline')} strong>
            {model}
          </Text>
        </div>
      ) : null}
      {diagnosticMessage ? (
        <div className={cx('application-planning-recovery-incident-failure-fact')}>
          <Text className={cx('application-planning-recovery-incident-failure-label')}>
            错误说明
          </Text>
          <ErrorMessagePreview text={diagnosticMessage} />
        </div>
      ) : null}
    </div>
  )
}

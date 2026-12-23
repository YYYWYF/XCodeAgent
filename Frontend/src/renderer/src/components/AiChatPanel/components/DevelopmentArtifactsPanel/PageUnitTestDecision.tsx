import { Alert } from 'antd'
import { useEffect, useRef, useState, type ReactElement } from 'react'
import UnitTestConfirmationPanel from '../WorkflowRunCard/UnitTestConfirmationPanel'
import { cx } from '../../../../utils'
import './PageUnitTestDecision.less'

export type PageUnitTestDecisionProps = {
  step?: 'feature_verification' | 'unit_test'
  resumeVerification?: boolean
  frontendOnly?: boolean
  message?: string
  disabled?: boolean
  onSubmit: (decision: 'run' | 'skip') => Promise<boolean>
  onVisibilityChange?: (visible: boolean) => void
}

/** 根据当前产物步骤展示选择，不读取会话或本地推断结论。 */
export default function PageUnitTestDecision({
  step, resumeVerification, frontendOnly, message, disabled, onSubmit, onVisibilityChange
}: PageUnitTestDecisionProps): ReactElement {
  const [submitting, setSubmitting] = useState<'run' | 'skip'>()
  const [error, setError] = useState('')
  const lock = useRef(false)
  // 只报告卡片是否挂载，宿主可隐藏重复消息；回调不参与卡片的显示判断。
  useEffect(() => {
    onVisibilityChange?.(true)
    return () => onVisibilityChange?.(false)
  }, [onVisibilityChange])
  /** 共用提交锁，等待原确认结果，不在点击时把单测标记为完成或跳过。 */
  const submit = async (decision: 'run' | 'skip'): Promise<void> => {
    if (lock.current || disabled) return
    lock.current = true
    setSubmitting(decision)
    setError('')
    try {
      await onSubmit(decision)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '选择提交失败，请重试。')
    } finally {
      lock.current = false
      setSubmitting(undefined)
    }
  }
  return (
    <div className={cx('page-unit-test-decision')} aria-busy={Boolean(submitting)}>
      <UnitTestConfirmationPanel
        step={step}
        resumeVerification={resumeVerification}
        frontendOnly={frontendOnly}
        message={message}
        disabled={disabled || Boolean(submitting)}
        submittingDecision={submitting}
        onSubmit={(decision) => { void submit(decision) }}
      />
      {error && <Alert type="error" showIcon message={error} />}
    </div>
  )
}

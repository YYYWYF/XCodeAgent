import { Button, Typography } from 'antd'
import type { ReactElement } from 'react'
import { cx } from '../../../../utils'

/** 页面功能验收和单测共用执行与跳过的双按钮布局。 */
export default function UnitTestConfirmationPanel({
  step = 'unit_test',
  resumeVerification,
  frontendOnly = false,
  disabled,
  message,
  submittingDecision,
  onSubmit
}: {
  step?: 'feature_verification' | 'unit_test'
  resumeVerification?: boolean
  frontendOnly?: boolean
  disabled?: boolean
  message?: string
  submittingDecision?: 'run' | 'skip'
  onSubmit: (decision: 'skip' | 'run') => void
}): ReactElement {
  const verifying = step === 'feature_verification'
  const defaultUnitTestMessage = frontendOnly
    ? '构建检查已完成，前端单元测试不是必须步骤，可以选择跳过。跳过前端单元测试不会对代码质量产生较大影响。'
    : '构建检查已完成，单元测试不是必须步骤，可以选择跳过。跳过单元测试不会对代码质量产生较大影响。'
  return (
    <div className={cx('workflow-unit-test-confirmation')}>
      <Typography.Text>
        {message || (verifying && resumeVerification
          ? '继续时只检查剩余项。自动修复后会整页复验。跳过将清除本次验收结果，进入单元测试选择。'
          : verifying
          ? '按产品验收项检查页面功能。发现明确缺漏时会自动修复，最多两轮。跳过后直接进入单元测试选择。'
          : defaultUnitTestMessage)}
      </Typography.Text>
      <div className={cx('workflow-unit-test-confirmation-actions')}>
        <Button disabled={disabled} loading={submittingDecision === 'run'} onClick={() => onSubmit('run')} type="default">
          {verifying ? (resumeVerification ? '继续验收' : '执行功能验收') : frontendOnly ? '执行前端单元测试' : '执行单元测试'}
        </Button>
        <Button disabled={disabled} loading={submittingDecision === 'skip'} onClick={() => onSubmit('skip')} type="primary">
          {verifying ? '跳过功能验收' : frontendOnly ? '不执行前端单元测试' : '不执行单元测试'}
        </Button>
      </div>
    </div>
  )
}

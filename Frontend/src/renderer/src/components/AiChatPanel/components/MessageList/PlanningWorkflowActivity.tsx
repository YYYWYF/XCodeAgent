import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  LoadingOutlined,
  MinusCircleOutlined
} from '@ant-design/icons'
import { Tag, Typography } from 'antd'
import type { ReactElement } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import { cx } from '../../../../utils'
import { planningWorkflowActivity, planningWorkflowPhase } from '../../../Welcome/planningWorkflowState'
import TechnicalPlanningOutput from './TechnicalPlanningOutput'

const { Text } = Typography

type Props = {
  workflow?: WorkflowRunPayload
  outputEnded?: boolean
}

/** 展示设计变更意图识别和正式产物生成的实时 AG-UI 状态。 */
export default function PlanningWorkflowActivity({ workflow, outputEnded = false }: Props): ReactElement | null {
  const steps = planningWorkflowPhase(workflow) === 'technical_planning' ? workflow?.technicalPlanningOutput : undefined
  const activity = outputEnded ? undefined : planningWorkflowActivity(workflow)
  if (!activity && !steps?.length) return null

  return (
    <section
      aria-live="polite"
      className={cx('planning-workflow-activity', activity?.status, Boolean(steps?.length) && 'has-output')}
    >
      <span className={cx('planning-workflow-activity-icon')} aria-hidden="true">
        {outputEnded ? (
          <MinusCircleOutlined />
        ) : activity?.status === 'running' ? (
          <LoadingOutlined spin />
        ) : activity?.status === 'failed' ? (
          <CloseCircleOutlined />
        ) : (
          <CheckCircleOutlined />
        )}
      </span>
      <div className={cx('planning-workflow-activity-copy')}>
        {activity?.intentLabel ? (
          <Tag className={cx('planning-workflow-activity-intent')}>
            意图识别：{activity.intentLabel}
          </Tag>
        ) : null}
        <Text strong>{activity?.title ?? '技术规划'}</Text>
        {activity?.detail ? <Text type="secondary">{activity.detail}</Text> : null}
      </div>
      {steps?.length ? <TechnicalPlanningOutput key={workflow?.runId} steps={steps} running={!outputEnded} /> : null}
    </section>
  )
}

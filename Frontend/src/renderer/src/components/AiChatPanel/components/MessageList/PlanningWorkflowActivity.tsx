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
import { requirementGenerationProgress } from '../../../../service/requirementGenerationProgress'
import RequirementThinkingOutput from './RequirementThinkingOutput'
import TechnicalPlanningOutput from './TechnicalPlanningOutput'

const { Text } = Typography

type Props = {
  workflow?: WorkflowRunPayload
  outputEnded?: boolean
}

/** 展示设计变更意图识别和正式产物生成的实时 AG-UI 状态。 */
export default function PlanningWorkflowActivity({ workflow, outputEnded = false }: Props): ReactElement | null {
  const phase = planningWorkflowPhase(workflow)
  const progress = phase === 'requirements' && !outputEnded ? requirementGenerationProgress(workflow) : []
  const steps = phase === 'technical_planning' ? workflow?.technicalPlanningOutput : undefined
  const activity = outputEnded ? undefined : planningWorkflowActivity(workflow)
  // 思考过程只在当前需求生成/失败活动卡存在时展示，进入待确认门后随活动卡一并收起。
  const thinking =
    activity && (phase === 'requirements' || phase === 'product_planning')
      ? workflow?.requirementThinking
      : undefined
  const hasThinkingOutput = Boolean(thinking?.thinkingText || thinking?.outputText)
  if (!activity && !steps?.length) return null

  return (
    <section
      aria-live="polite"
      className={cx('planning-workflow-activity', activity?.status, Boolean(steps?.length || hasThinkingOutput) && 'has-output')}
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
        {progress.map((message, index) => (
          <Text key={index} style={{ color: index === progress.length - 1 ? 'var(--wb-text)' : 'var(--wb-text-secondary)' }}>
            {index < progress.length - 1 ? '· ' : '› '}{message}
          </Text>
        ))}
        {activity?.detail && (!progress.length || activity.status === 'failed') ? (
          <Text type="secondary">{activity.detail}</Text>
        ) : null}
      </div>
      {steps?.length ? <TechnicalPlanningOutput key={workflow?.runId} steps={steps} running={!outputEnded} /> : null}
      {hasThinkingOutput ? (
        <RequirementThinkingOutput
          key={workflow?.runId}
          thinking={thinking}
          running={!outputEnded && activity?.status === 'running'}
        />
      ) : null}
    </section>
  )
}

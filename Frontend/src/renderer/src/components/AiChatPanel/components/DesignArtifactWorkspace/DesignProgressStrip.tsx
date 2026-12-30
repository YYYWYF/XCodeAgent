import { CheckOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import { planningWorkflowClarification, planningWorkflowPhase } from '../../../../service/applicationPlanningWorkflowState'
import { workbenchPhaseForNode } from '../../../../workbenchPhase'
import { cx } from '../../../../utils'

type StepState = 'done' | 'active' | 'pending'
type DesignProgressStep = {
  key: 'requirements' | 'ui-design' | 'planning-entry'
  name: string
  caption: string
  label: string
  state: StepState
}

type ProgressInput = {
  requirementsConfirmed: boolean
  designsConfirmed: boolean
  /** 已经进入计划阶段或更后续阶段时，第三步展示「已进入」完成态而非「待进入」。 */
  planningEntered?: boolean
  pages: Array<{ status?: string }>
  workflow?: WorkflowRunPayload
  /** 点击进度条中已到达的步骤时切换到对应视图（需求文档 / UI 设计稿总览清单）。 */
  onStepSelect?: (step: 'requirements' | 'ui-design') => void
}

/** 按原型三步口径计算设计进度，页面完成数只认当前 confirmed 状态。 */
export function buildDesignProgressSteps(input: ProgressInput): DesignProgressStep[] {
  const pages = input.pages.filter((page) => page.status !== 'deleted')
  const designed = pages.filter((page) => page.status === 'confirmed').length
  const skipped = pages.filter((page) => page.status === 'skipped').length
  const clarification = input.workflow ? planningWorkflowClarification(input.workflow) : undefined
  const phase = input.workflow ? planningWorkflowPhase(input.workflow) : undefined
  const planningEntered = Boolean(
    input.planningEntered ||
    clarification?.technicalPlanningStep ||
    (phase && workbenchPhaseForNode(phase, undefined) !== 'product')
  )
  const pendingQuestions = clarification?.mode === 'ask_user_question' && Array.isArray(clarification.questions)
    ? clarification.questions.length : 0
  const requirementLabel = input.requirementsConfirmed ? '已确认'
    : pendingQuestions ? `待澄清 ${pendingQuestions}` : '待确认'
  const allSkipped = pages.length > 0 && designed === 0 && skipped === pages.length
  return [
    {
      key: 'requirements', name: '需求文档', caption: '澄清并确认需求', label: requirementLabel,
      state: input.requirementsConfirmed ? 'done' : 'active'
    },
    {
      key: 'ui-design', name: 'UI 设计稿', caption: '为页面生成设计稿，可跳过',
      label: allSkipped ? '已跳过' : designed || input.requirementsConfirmed ? `已生成 ${designed} / ${pages.length}` : '未开始',
      state: !input.requirementsConfirmed ? 'pending' : input.designsConfirmed ? 'done' : 'active'
    },
    {
      key: 'planning-entry', name: '进入计划阶段', caption: '需求文档与设计稿交给下一阶段',
      label: !input.requirementsConfirmed || !input.designsConfirmed ? '未开始' : planningEntered ? '已进入' : '待进入',
      state: !input.requirementsConfirmed || !input.designsConfirmed ? 'pending' : planningEntered ? 'done' : 'active'
    }
  ]
}

/** 使用原型的圆点、连接线、说明和状态行展示设计阶段，不显示成通用确认卡。 */
export default function DesignProgressStrip(input: ProgressInput): ReactElement {
  const steps = buildDesignProgressSteps(input)
  return (
    <ol className={cx('design-progress-steps')} aria-label="设计阶段进度">
      {steps.map((step) => {
        const selectable = Boolean(
          input.onStepSelect &&
          (step.key === 'requirements' || (step.key === 'ui-design' && input.requirementsConfirmed))
        )
        /** 点击或按回车/空格切换到对应的需求文档或 UI 设计稿清单视图。 */
        const handleSelect = (): void => {
          if (!selectable || step.key === 'planning-entry') return
          input.onStepSelect?.(step.key)
        }
        return (
          <li
            key={step.key}
            className={cx(`is-${step.state}`, selectable && 'is-clickable')}
            aria-current={step.state === 'active' ? 'step' : undefined}
            role={selectable ? 'button' : undefined}
            tabIndex={selectable ? 0 : undefined}
            onClick={selectable ? handleSelect : undefined}
            onKeyDown={selectable ? (event) => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault()
                handleSelect()
              }
            } : undefined}
          >
            <span className={cx('design-progress-marker')} aria-hidden="true">
              {step.state === 'done' ? <CheckOutlined /> : null}
            </span>
            <strong>{step.name}</strong>
            <p className={cx('design-progress-caption')}>{step.caption}</p>
            <p className={cx('design-progress-state')}>{step.label}</p>
          </li>
        )
      })}
    </ol>
  )
}

import { ArrowRightOutlined } from '@ant-design/icons'
import { Alert, Button, Typography } from 'antd'
import type { ReactElement } from 'react'
import type { WorkflowClarificationAnswers, WorkflowRunPayload } from '../../../../typings'
import { planningWorkflowClarification, planningWorkflowPhase } from '../../../../service/applicationPlanningWorkflowState'
import { planningWorkflowRequiresUserInput } from '../../../Welcome/planningWorkflowState'
import { cx } from '../../../../utils'
import './DesignConversationActionCard.less'

const { Text } = Typography

type ActionPresentation = {
  kind: 'requirement' | 'ui-design' | 'planning-entry'
  title: string
  description: string
  submitLabel: string
  answers: WorkflowClarificationAnswers
}

/** 只识别当前产物的正式推进动作，澄清问题仍由原工作流表单承载。 */
function actionPresentation(workflow: WorkflowRunPayload): ActionPresentation | undefined {
  const mode = planningWorkflowClarification(workflow)?.mode
  if (mode === 'planning_stage_entry_confirmation') {
    return {
      kind: 'planning-entry',
      title: '设计阶段已完成',
      description: '进入计划阶段后将生成技术规划，生成结果仍需你确认。',
      submitLabel: '进入计划阶段',
      answers: { planning_stage_entry: 'enter', __applicationPlanningAction: 'enter_planning' }
    }
  }
  if (mode === 'requirement_document_confirmation') {
    return {
      kind: 'requirement',
      title: '确认需求文档',
      description: '请在中央审阅需求文档。确认后进入UI 设计稿环节；如需修改，可直接在下方输入。',
      submitLabel: '确认并继续设计',
      answers: { requirement_document_confirmation: '正确，继续规划' }
    }
  }
  if (mode === 'ui_design_confirmation' || planningWorkflowPhase(workflow) === 'ui_confirmation') {
    return {
      kind: 'ui-design',
      title: '确认 UI 设计稿',
      description: '请审阅当前全部页面设计稿。确认后继续流程；如需修改，可直接在下方输入。',
      submitLabel: '确认全部设计稿',
      answers: { ui_design_confirmation: '确认全部设计稿', __applicationPlanningAction: 'confirm' }
    }
  }
  return undefined
}

type Props = {
  workflow: WorkflowRunPayload
  disabled?: boolean
  /** 页面生成、停止、参考材料保存或提交在途时阻止推进。 */
  advanceDisabled?: boolean
  onSubmit: (workflow: WorkflowRunPayload, answers: WorkflowClarificationAnswers) => void | Promise<void>
}

/** 在产物对话末尾展示紧凑推进卡，不复制中央工作流外框或设计稿操作区。 */
export default function DesignConversationActionCard({ workflow, disabled = false,
  advanceDisabled = false, onSubmit }: Props): ReactElement | null {
  const presentation = actionPresentation(workflow)
  if (!presentation) return null
  const errors = planningWorkflowClarification(workflow)?.errors?.map(String).filter(Boolean) || []
  const actionDisabled = disabled || advanceDisabled || !planningWorkflowRequiresUserInput(workflow)

  /** 推进动作只提交当前审阅门的原始协议，前端禁用不能替代后端确认校验。 */
  const submit = (): void => {
    if (actionDisabled) return
    void onSubmit(workflow, presentation.answers)
  }

  return (
    <section className={cx('design-conversation-action-card')} data-action={presentation.kind}
      data-testid="design-conversation-action-card">
      <span className={cx('design-conversation-action-icon')} aria-hidden="true"><ArrowRightOutlined /></span>
      <div className={cx('design-conversation-action-content')}>
        <Text strong>{presentation.title}</Text>
        {errors.length > 0 ? <Alert type="warning" showIcon message={errors.join('；')} /> : null}
        <Text className={cx('design-conversation-action-description')} type="secondary">
          {presentation.description}
        </Text>
        {advanceDisabled ? <Text className={cx('design-conversation-action-hint')} type="secondary">
          仍有设计稿正在生成、停止或保存参考材料，完成后才能继续。
        </Text> : null}
        <Button type="primary" disabled={actionDisabled} onClick={submit} icon={<ArrowRightOutlined />}>
          {presentation.submitLabel}
        </Button>
      </div>
    </section>
  )
}

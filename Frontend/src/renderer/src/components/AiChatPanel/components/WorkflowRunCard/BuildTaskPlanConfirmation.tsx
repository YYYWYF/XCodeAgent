import {
  CodeOutlined,
  DeleteOutlined,
  EditOutlined,
  FileTextOutlined,
  PlayCircleOutlined,
  ReloadOutlined
} from '@ant-design/icons'
import { Alert, Button, Collapse, Popconfirm, Space, Typography } from 'antd'
import type {
  WorkflowBuildTargetReview,
  WorkflowBuildTaskPlan,
  WorkflowBuildTaskPlanConfirmation
} from '../../../../typings'
import { cx } from '../../../../utils'
import { taskDependencyNames } from './buildTaskPresentation'
import {
  RetainedTaskSummary,
  TargetScopeReview,
  TaskDetails,
  TaskHeader
} from './BuildTaskPlanConfirmationContent'

import './BuildTaskPlanConfirmation.less'
import './BuildTaskPlanConfirmationTasks.less'

type BuildTaskPlanConfirmationProps = {
  onRevise?: () => void
  disabled?: boolean
  dockedActions?: boolean
  plan?: WorkflowBuildTaskPlan
  targetReview?: WorkflowBuildTargetReview
  errors?: string[]
  onSubmit: (action: WorkflowBuildTaskPlanConfirmation) => void
}

/** 展示当前开发目标和本轮待确认任务的只读确认信息。 */
export default function BuildTaskPlanConfirmation({
  onRevise,
  disabled,
  dockedActions,
  plan,
  targetReview,
  errors,
  onSubmit
}: BuildTaskPlanConfirmationProps): JSX.Element {
  const tasks = Array.isArray(plan?.reviewTasks) ? plan.reviewTasks : []
  const tasksById = new Map(tasks.map((task) => [task.id, task]))
  const retainedSummary = plan?.retainedTaskSummary
  const revision = plan?.revision
  const confirmDisabled =
    disabled || (tasks.length === 0 && plan?.status !== 'ready')

  return (
    <div className={cx('workflow-dag-confirmation', dockedActions && 'docked-actions')}>
      <div className={cx('workflow-dag-confirmation-scroll-region')}>
        <header className={cx('workflow-dag-confirmation-overview')}>
          <span className={cx('workflow-dag-confirmation-overview-icon')} aria-hidden="true">
            <CodeOutlined />
          </span>
          <span className={cx('workflow-dag-confirmation-overview-text')}>
            <Typography.Text strong>任务计划待确认</Typography.Text>
            <Typography.Text type="secondary">
              请核对本次开发目标、修改范围和验收标准，确认后执行任务
            </Typography.Text>
          </span>
          <span className={cx('workflow-dag-confirmation-count')}>{tasks.length} 个任务</span>
        </header>

        {errors && errors.length > 0 ? (
          <Alert
            className={cx('workflow-dag-confirmation-errors')}
            description={errors.join('；')}
            message="任务计划暂不能确认"
            showIcon
            type="warning"
          />
        ) : null}

        {targetReview ? <TargetScopeReview review={targetReview} /> : null}

        {revision && (
          <Alert showIcon type="success" message="任务计划已调整，请重新确认" description={
            <>
              <div>{revision.message}</div>
              <div>已修改 {revision.changed.length} 个任务，新增 {revision.addedSteps.length} 个子任务，移除 {revision.removedSteps.length} 个子任务</div>
              {revision.removedSteps.length > 0 && <div>已移除子任务：{revision.removedSteps.join('、')}</div>}
            </>
          } />
        )}

        <RetainedTaskSummary retainedSummary={retainedSummary} />

        <section className={cx('workflow-dag-confirmation-task-section')}>
          <div className={cx('workflow-dag-confirmation-section-heading')}>
            <span>
              <FileTextOutlined aria-hidden="true" />
              <Typography.Text strong>本次开发任务</Typography.Text>
            </span>
            <Typography.Text type="secondary">默认收起，按需查看任务详情</Typography.Text>
          </div>
          {tasks.length > 0 ? (
            <Collapse
              className={cx('workflow-dag-confirmation-tasks')}
              expandIconPosition="right"
            >
              {tasks.map((task, index) => (
                <Collapse.Panel
                  header={<TaskHeader index={index} task={task} changed={revision?.changed.includes(task.id)} />}
                  key={task.id}
                >
                  <TaskDetails task={task} dependencyNames={taskDependencyNames(task, tasksById)}
                    addedSteps={revision?.addedSteps.filter(step => step.taskId === task.id).map(step => step.text)} />
                </Collapse.Panel>
              ))}
            </Collapse>
          ) : (
            <div className={cx('workflow-dag-confirmation-empty')}>暂无本轮需要确认的任务</div>
          )}
        </section>
      </div>

      <footer className={cx('workflow-dag-confirmation-actions')}>
        <Space size={8} wrap>
          <Popconfirm
            cancelText="继续确认"
            disabled={disabled}
            okButtonProps={{ danger: true }}
            okText="确认放弃"
            onConfirm={() => onSubmit({ mode: 'build_task_plan_confirmation', action: 'abandon' })}
            title="放弃后当前待确认规划将失效，确定继续吗？"
          >
            <Button danger disabled={disabled} icon={<DeleteOutlined />} size="small">
              放弃当前规划
            </Button>
          </Popconfirm>
          {/* 限制长文案宽度，并从按钮中心锚定右上布局，避免右侧面板防溢出后箭头偏移。 */}
          <Popconfirm
            arrowPointAtCenter
            cancelText="继续确认"
            disabled={disabled}
            okText="重新生成"
            onConfirm={() =>
              onSubmit({ mode: 'build_task_plan_confirmation', action: 'regenerate' })
            }
            overlayStyle={{ maxWidth: 'min(360px, calc(100vw - 24px))' }}
            placement="topRight"
            title="重新生成会先丢弃当前规划；若生成失败，当前规划不会恢复。确定继续吗？"
          >
            <Button disabled={disabled} icon={<ReloadOutlined />} size="small">
              重新生成
            </Button>
          </Popconfirm>
          {onRevise && (
            <Button disabled={disabled || Boolean(errors?.length) || !tasks.some(task => task.status === 'pending')}
              icon={<EditOutlined />} onClick={onRevise} size="small">
              修改
            </Button>
          )}
          <Button
            disabled={confirmDisabled}
            icon={<PlayCircleOutlined />}
            onClick={() => onSubmit({ mode: 'build_task_plan_confirmation', action: 'confirm' })}
            size="small"
            type="primary"
          >
            确认并执行任务
          </Button>
        </Space>
      </footer>
    </div>
  )
}

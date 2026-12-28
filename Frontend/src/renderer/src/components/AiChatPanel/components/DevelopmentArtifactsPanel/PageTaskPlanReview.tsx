import { DownOutlined, PlayCircleOutlined, ReloadOutlined, RobotOutlined, UpOutlined } from '@ant-design/icons'
import { Alert, Button, Collapse, Popconfirm } from 'antd'
import { useState, type ReactElement } from 'react'
import type { PageDevelopmentFlow } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import { RetainedTaskSummary, TaskDetails, TaskHeader } from '../WorkflowRunCard/BuildTaskPlanConfirmationContent'
import { taskDependencyNames } from '../WorkflowRunCard/buildTaskPresentation'
import '../WorkflowRunCard/BuildTaskPlanConfirmationTasks.less'
import './PageTaskPlanReview.less'

export type PlanReviewControls = {
  onAdjust: () => void
  onRegenerate: () => void
  refreshing: boolean
  error?: string
  reload: () => void
}

const previewCount = 6

/** 在生成任务步骤审阅当前草稿。右栏仅由用户点调整时打开，确认永远提交概览展示的版本。 */
export default function PageTaskPlanReview({ heading, confirmation, controls, disabled, onConfirm, confirmError }: {
  heading: string
  confirmation?: PageDevelopmentFlow['confirmation']
  controls?: PlanReviewControls
  disabled: boolean
  onConfirm: () => void
  confirmError?: string
}): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const plan = confirmation?.taskPlan
  const tasks = Array.isArray(plan?.reviewTasks) ? plan.reviewTasks : []
  const tasksById = new Map(tasks.map((task) => [task.id, task]))
  const revision = plan?.revision
  const draft = confirmation?.draftIdentity
  const unavailable = !draft?.planningRunId || !draft.draftDigest || !plan
  const locked = disabled || unavailable || Boolean(controls?.refreshing || controls?.error)
  const visible = expanded ? tasks : tasks.slice(0, previewCount)
  const hiddenChanges = tasks.slice(previewCount).filter((task) => revision?.changed.includes(task.id)).length
  return (
    <section aria-label="本次开发任务" className={cx('page-plan-review')}>
      <header>
        <h3>{heading}</h3>
        {plan && <small>共 {tasks.length} 个任务</small>}
        <div className={cx('page-plan-buttons')}>
          <Button className={cx('page-plan-adjust')} icon={<RobotOutlined />} disabled={locked || !controls} onClick={controls?.onAdjust}>
            AI调整任务
          </Button>
          <Popconfirm placement="topRight" arrowPointAtCenter overlayStyle={{ maxWidth: 320 }}
            title="重新规划会先丢弃当前草稿，若生成失败，原草稿无法恢复。确定继续吗？"
            okText="确认重新规划" cancelText="取消" disabled={locked || !controls}
            onConfirm={() => { if (!locked) controls?.onRegenerate() }}>
            <Button icon={<ReloadOutlined />} disabled={locked || !controls}>重新规划</Button>
          </Popconfirm>
          <Button type="primary" icon={<PlayCircleOutlined />} onClick={onConfirm}
            disabled={locked || (!tasks.length && plan?.status !== 'ready')}>
            确认并执行任务
          </Button>
        </div>
      </header>
      {(unavailable || controls?.error) && <Alert type="warning" showIcon
        message={controls?.error || '未读取到完整任务计划，请重新读取。'}
        action={controls && <Button onClick={controls.reload} loading={controls.refreshing}>重新读取</Button>} />}
      {confirmError && <Alert type="error" showIcon message="任务计划操作失败" description={confirmError} />}
      {!!confirmation?.errors?.length && <Alert type="warning" showIcon message="任务计划暂不能确认"
        description={confirmation.errors.join('；')} />}
      {revision && <Alert type="success" showIcon message={revision.message}
        description={<>
          已修改 {revision.changed.length} 个任务，新增 {revision.addedSteps.length} 个子任务，移除 {revision.removedSteps.length} 个子任务
          {!!revision.removedSteps.length && <div>已移除子任务：{revision.removedSteps.join('、')}</div>}
        </>} />}
      <RetainedTaskSummary retainedSummary={plan?.retainedTaskSummary} />
      {visible.length ? (
        <Collapse className={cx('workflow-dag-confirmation-tasks', 'page-plan-tasks')} expandIconPosition="end">
          {visible.map((task, index) => (
            <Collapse.Panel key={task.id}
              header={<TaskHeader index={index} task={task} changed={revision?.changed.includes(task.id)} />}>
              <TaskDetails task={task} dependencyNames={taskDependencyNames(task, tasksById)}
                addedSteps={revision?.addedSteps.filter((step) => step.taskId === task.id).map((step) => step.text)} />
            </Collapse.Panel>
          ))}
        </Collapse>
      ) : plan && <p>暂无本轮需要确认的任务</p>}
      {tasks.length > previewCount && <Button type="link" className={cx('page-plan-more')}
        aria-expanded={expanded} icon={expanded ? <UpOutlined /> : <DownOutlined />} onClick={() => setExpanded(!expanded)}>
        {expanded ? '收起任务' : `查看其余 ${tasks.length - previewCount} 个任务${hiddenChanges ? `（含 ${hiddenChanges} 个已修改）` : ''}`}
      </Button>}
    </section>
  )
}

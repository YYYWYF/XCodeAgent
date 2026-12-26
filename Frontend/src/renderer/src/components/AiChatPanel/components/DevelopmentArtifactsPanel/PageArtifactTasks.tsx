import { Alert, Button } from 'antd'
import { CheckCircleOutlined, CloseCircleFilled, FormOutlined, LoadingOutlined, MinusCircleOutlined, ProfileOutlined, QuestionCircleOutlined, ReloadOutlined, StopOutlined } from '@ant-design/icons'
import { Fragment, useRef, useState, type ReactElement } from 'react'
import type { WorkflowBuildExecutionSlice } from '../../../../typings'
import type {
  PageArtifactOverview,
  PageDevelopmentRuntime
} from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import './PageArtifactTasks.less'
import PageTaskFailurePopover from './PageTaskFailurePopover'
import type { DevelopmentIssue } from './PageDevelopmentIssue'
import { awaitingModification, outdatedTaskPlan } from './pageDevelopmentFlowLabels'
import { BuildTaskAdviceForm } from '../WorkflowRunCard/BuildTaskRetryButton'

const TASK_STATUSES: Record<string, { label: string; tone: string; icon?: ReactElement }> = {
  completed: { label: '已完成', tone: 'completed', icon: <CheckCircleOutlined /> },
  already_satisfied: { label: '已满足', tone: 'satisfied', icon: <CheckCircleOutlined /> },
  running: { label: '进行中', tone: 'running', icon: <LoadingOutlined spin /> },
  pending: { label: '待开始', tone: 'pending' },
  failed: { label: '失败', tone: 'failed', icon: <CloseCircleFilled /> },
  blocked: { label: '已阻塞', tone: 'failed', icon: <StopOutlined /> },
  skipped: { label: '已跳过', tone: 'pending', icon: <MinusCircleOutlined /> },
  cancelled: { label: '已取消', tone: 'pending', icon: <MinusCircleOutlined /> },
  unknown: { label: '状态未记录', tone: 'pending', icon: <QuestionCircleOutlined /> }
}

/** 按任务与所属单元核对当前 Build 状态，不扩大正式任务范围。 */
function currentTasks(
  tasks: PageArtifactOverview['tasks'],
  liveBuild?: WorkflowBuildExecutionSlice
): PageArtifactOverview['tasks'] {
  if (!Array.isArray(liveBuild?.tasks)) return tasks
  const liveById = new Map(liveBuild.tasks.map((task) => [task.id, task]))
  return tasks.map((task) => {
    const live = liveById.get(task.id)
    if (!live?.status || live.unit_id !== task.unitId) return task
    return {
      ...task,
      status: live.status,
      failureReason: live.status === 'failed' ? live.failure_reason ?? '' : '',
      updatedAt: live.updated_at ?? task.updatedAt
    }
  })
}

/** 在对应任务行提供原因悬停提示与重试，操作不依赖消息或会话身份。 */
export default function PageArtifactTasks({
  overview,
  runtime,
  liveBuild,
  deletionIssue,
  onReload,
  onRetry,
  disabled
}: {
  overview: Pick<PageArtifactOverview, 'issues' | 'tasks' | 'flow' | 'buildExecutionRunId' | 'progress' | 'deletion'>
  deletionIssue?: DevelopmentIssue
  runtime?: PageDevelopmentRuntime
  liveBuild?: WorkflowBuildExecutionSlice
  onReload: () => void
  onRetry?: (taskId: string, advice?: string) => Promise<boolean>
  disabled?: boolean
}): ReactElement {
  const lock = useRef(false)
  const [pending, setPending] = useState('')
  const [failure, setFailure] = useState<{ taskId: string; message: string }>()
  const [editing, setEditing] = useState<{ taskId: string; sourceRunId: PageArtifactOverview['buildExecutionRunId'] }>()
  const retryDisabled = disabled || Boolean(runtime) || Boolean(pending)
  /** 同一列表只提交一次，拒绝或传输错误留在用户点击的任务行。 */
  const retry = async (taskId: string, advice?: string): Promise<void> => {
    if (lock.current || retryDisabled || !onRetry) return
    lock.current = true
    setEditing(undefined)
    setPending(taskId)
    setFailure(undefined)
    try {
      await onRetry(taskId, advice)
    } catch (reason) {
      setFailure({ taskId, message: reason instanceof Error ? reason.message : '任务重试失败。' })
    } finally {
      lock.current = false
      setPending('')
      onReload()
    }
  }
  const { issues } = overview
  const liveTasks = new Map(runtime?.tasks?.map((task) => [task.id, task.status]))
  const previous = !runtime && (outdatedTaskPlan(overview.flow) ||
    awaitingModification(overview.flow, overview.progress ?? undefined))
  const title = previous ? '上次开发任务' : '开发任务'
  const active = overview.tasks.findIndex((task) => task.id === (runtime?.deletionStep || 'analysis'))
  const tasks = currentTasks(overview.tasks, liveBuild).map((task, index) => {
    if (!overview.deletion) return { ...task, status: liveTasks.get(task.id) || task.status }
    if (overview.flow?.stage === 'completed') return task
    if (runtime?.stage === 'deletion' && active >= 0)
      return { ...task, status: index === active ? 'running' : index < active ? 'completed' : 'pending' }
    if (deletionIssue && task.id === (deletionIssue.deletionStep || 'analysis') && task.status !== 'blocked')
      return { ...task, status: 'failed', failureReason: deletionIssue.message }
    return task
  })
  const completed = tasks.filter((task) =>
    ['completed', 'already_satisfied'].includes(task.status)
  ).length
  const satisfied = tasks.filter((task) => task.status === 'already_satisfied').length
  return (
    <section className={cx('page-artifact-task-section')} aria-label={title}>
      <div className={cx('page-artifact-section-heading')}>
        <h3><ProfileOutlined className={cx('page-artifact-section-icon')} aria-hidden="true" />{title}</h3>
        {!issues.tasks && tasks.length > 0 && (
          <span className={cx('page-artifact-task-count')}>
            {completed} / {tasks.length} {satisfied ? '已完成或无需修改' : '已完成'}
          </span>
        )}
      </div>
      {issues.tasks ? (
        <Alert
          type="error"
          showIcon
          message="开发任务读取失败"
          description={issues.tasks}
          action={<Button onClick={onReload}>重试</Button>}
        />
      ) : (
        <div className={cx('page-artifact-task-table-container')}>
          <table className={cx('page-artifact-task-table')} aria-label={title + '列表'}>
            <thead><tr><th scope="col">任务</th><th scope="col">状态</th></tr></thead>
            <tbody>
              {tasks.length ? tasks.map((task) => {
                const status = TASK_STATUSES[task.status] || TASK_STATUSES.unknown
                // 重试请求可能丢失结束回执；已保存成功成果后，旧请求错误不再标记该任务。
                const retryError = !['completed', 'already_satisfied'].includes(task.status) && failure?.taskId === task.id
                  ? failure.message : undefined
                const hasReason = task.status === 'failed' || Boolean(retryError)
                const canRetry = task.status === 'failed' && task.retryable && Boolean(onRetry)
                const canEdit = canRetry && task.retryAdviceAvailable
                const isEditing = canEdit && editing?.taskId === task.id && editing.sourceRunId === overview.buildExecutionRunId
                return <Fragment key={task.id}><tr>
                  <td>{task.title}
                    {task.status === 'failed' && task.failureReason &&
                      <p className={cx('page-artifact-task-failure-summary')}>
                        {task.failureReason.replace(/\s+/g, ' ').slice(0, 80)}
                        {task.failureReason.length > 80 ? '…' : ''}
                      </p>}
                  </td>
                  <td>
                    <div className={cx('page-artifact-task-actions')}>
                      <PageTaskFailurePopover task={task} flow={overview.flow} hasRetryAction={Boolean(onRetry)} retryError={retryError}>
                        <span className={cx('page-artifact-task-status', `is-${status.tone}`, hasReason && 'has-reason')}
                          tabIndex={hasReason ? 0 : undefined}
                          aria-label={hasReason ? `${status.label}，查看原因与处理建议` : undefined}>
                          <span aria-hidden="true">{status.icon || <i className={cx('page-artifact-task-pending')} />}</span>
                          {status.label}
                        </span>
                      </PageTaskFailurePopover>
                      {canRetry && <Button type="link" size="small" icon={<ReloadOutlined />}
                        className={cx('page-artifact-task-retry')}
                        aria-label={`重试任务：${task.title}`} loading={pending === task.id}
                        disabled={retryDisabled}
                        onClick={() => { void retry(task.id) }}>重试</Button>}
                      {canEdit && <Button type="link" size="small" icon={<FormOutlined />}
                        className={cx('page-artifact-task-retry')}
                        aria-label={`补充重试建议：${task.title}`} aria-expanded={Boolean(isEditing)}
                        disabled={retryDisabled} onClick={() => setEditing(isEditing ? undefined : {
                          taskId: task.id, sourceRunId: overview.buildExecutionRunId
                        })}>补充建议</Button>}
                    </div>
                  </td>
                </tr>{isEditing && <tr className={cx('page-artifact-task-advice-row')}>
                  <td colSpan={2}>
                    <BuildTaskAdviceForm actionLabel="重试任务" disabled={retryDisabled}
                      onCancel={() => setEditing(undefined)} onSubmit={(advice) => { void retry(task.id, advice) }} />
                  </td>
                </tr>}</Fragment>
              }) : <tr><td colSpan={2} className={cx('page-artifact-task-empty')}>暂未生成开发任务</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

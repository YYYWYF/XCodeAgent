import {
  BuildOutlined,
  CheckCircleFilled,
  ClockCircleOutlined,
  CloseCircleFilled,
  DownOutlined,
  LoadingOutlined
} from '@ant-design/icons'
import { Typography } from 'antd'
import { useId, useState, type ReactElement, type ReactNode } from 'react'
import { cx } from '../../../../utils'
import { buildTaskDisplayStatus } from './buildTaskStatus'
import { taskStatusText } from './buildExecutionPresentation'
import './BuildExecutionTaskList.less'
import './BuildExecutionTaskAppearance.less'

/** 共用任务卡片外观和展开状态，只接收展示内容，不读取会话或执行上下文。 */
export default function BuildTaskCard({
  title,
  status: rawStatus,
  statusLabel,
  activity,
  children
}: {
  title: string
  status: string | undefined
  statusLabel?: string
  activity?: ReactNode
  children: (expanded: boolean) => ReactNode
}): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const [visited, setVisited] = useState(false)
  const contentId = useId()
  const status = buildTaskDisplayStatus(rawStatus)
  const label =
    statusLabel ||
    (status === 'completed'
      ? '执行成功'
      : status === 'failed'
        ? '执行失败'
        : taskStatusText(status))
  /** 详情首次展开才挂载，收起后保留内部浏览状态。 */
  function toggleDetails(): void {
    setVisited(true)
    setExpanded((current) => !current)
  }
  return (
    <article className={cx('workflow-build-execution-task', status)}>
      <button
        type="button"
        className={cx('workflow-build-execution-task-heading')}
        aria-expanded={expanded}
        aria-controls={contentId}
        aria-label={`${expanded ? '收起' : '展开'}任务详情：${title}，${statusLabel || taskStatusText(status)}`}
        onClick={toggleDetails}
      >
        <span className={cx('workflow-build-execution-task-emblem')} aria-hidden="true">
          <BuildOutlined />
        </span>
        <Typography.Text strong>{title}</Typography.Text>
        <span className={cx('workflow-build-execution-task-result')}>
          {status === 'completed' ? (
            <CheckCircleFilled aria-hidden="true" />
          ) : status === 'failed' ? (
            <CloseCircleFilled aria-hidden="true" />
          ) : status === 'running' ? (
            <LoadingOutlined aria-hidden="true" />
          ) : (
            <ClockCircleOutlined aria-hidden="true" />
          )}
          {label}
        </span>
        <DownOutlined rotate={expanded ? 180 : 0} aria-hidden="true" />
      </button>
      {!expanded && activity && (
        <div className={cx('workflow-build-execution-task-activity')}>{activity}</div>
      )}
      <div
        id={contentId}
        hidden={!expanded}
        className={cx('workflow-build-execution-task-content')}
      >
        {visited && children(expanded)}
      </div>
    </article>
  )
}

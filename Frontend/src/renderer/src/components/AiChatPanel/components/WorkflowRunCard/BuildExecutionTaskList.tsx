import {
  DesktopOutlined,
  HddOutlined,
  UnorderedListOutlined
} from '@ant-design/icons'
import { Collapse, Tag, Typography } from 'antd'
import { useMemo } from 'react'
import type { WorkflowBuildExecutionTask } from '../../../../typings'
import { cx } from '../../../../utils'
import {
  buildToolActivityPlacement,
  displayTaskTitle,
  executionTaskGroup,
  executionTaskPlanView,
  taskId,
  taskStatusColor,
  taskStatusText
} from './buildExecutionPresentation'
import { buildTaskDisplayStatus, isCheckpointCandidate } from './buildTaskStatus'
import { taskDependencyNames } from './buildTaskPresentation'
import { BuildExecutionTaskDetails } from './BuildExecutionTaskDetails'
import BuildTaskRetryButton from './BuildTaskRetryButton'
import BuildTaskRepairButton from './BuildTaskRepairButton'
import WorkspaceToolActivity from './WorkspaceToolActivity'
import BuildTaskCard from './BuildTaskCard'
import './BuildExecutionTaskList.less'
import './BuildExecutionTaskAppearance.less'

const { Text } = Typography
const taskGroups = [
  { key: 'frontend', title: '前端任务', icon: <DesktopOutlined /> },
  { key: 'backend', title: '后端任务', icon: <HddOutlined /> },
  { key: 'other', title: '其他任务', icon: <UnorderedListOutlined /> }
]

/** 按正式归属分组展示任务，保留外部传入的组内执行排序及实时状态。 */
export function BuildExecutionTaskList({
  tasks,
  reusableTaskIds = []
}: {
  tasks: WorkflowBuildExecutionTask[]
  reusableTaskIds?: string[]
}): JSX.Element {
  const tasksById = useMemo(
    () => new Map(tasks.map((task) => [taskId(task), executionTaskPlanView(task)])),
    [tasks]
  )
  const reused = new Set(reusableTaskIds)
  return (
    <Collapse
      className={cx('workflow-build-task-groups')}
      bordered={false}
      defaultActiveKey={taskGroups.map((group) => group.key)}
      destroyInactivePanel={false}
      expandIconPosition="right"
    >
      {taskGroups.map((group) => {
        const members = tasks.filter((task) => executionTaskGroup(task) === group.key)
        if (!members.length) return null
        const completed = members.filter(
          (task) => buildTaskDisplayStatus(task.status) === 'completed'
        ).length
        return (
          <Collapse.Panel
            key={group.key}
            header={
              <span className={cx('workflow-build-task-group-heading')}>
                <span className={cx('workflow-build-task-group-icon')} aria-hidden="true">
                  {group.icon}
                </span>
                <Text strong>{group.title}</Text>
                <span className={cx('workflow-build-task-group-count')}>{members.length} 项</span>
                <Text type="secondary" className={cx('workflow-build-task-group-progress')}>
                  {completed}/{members.length} 已完成
                </Text>
              </span>
            }
          >
            <div className={cx('workflow-build-task-list')}>
              {members.map((task) => (
                <BuildExecutionTaskCard
                  key={taskId(task)}
                  task={task}
                  reused={reused.has(taskId(task)) || task.status === 'already_satisfied'}
                  dependencyNames={taskDependencyNames(executionTaskPlanView(task), tasksById)}
                />
              ))}
            </div>
          </Collapse.Panel>
        )
      })}
    </Collapse>
  )
}

/** 状态图标与结果位于标头两端，原有操作留在详情内，收起后保留已访问内容。 */
function BuildExecutionTaskCard({
  task,
  reused,
  dependencyNames
}: {
  task: WorkflowBuildExecutionTask
  reused: boolean
  dependencyNames: string[]
}): JSX.Element {
  const status = buildTaskDisplayStatus(task.status)
  const title = displayTaskTitle(task)
  return (
    <BuildTaskCard
      title={title}
      status={task.status}
      activity={
        buildToolActivityPlacement(task, false) === 'header' ? (
          <WorkspaceToolActivity activity={task.activeToolActivity!} />
        ) : undefined
      }
    >
      {(expanded) => (
        <>
          <BuildExecutionTaskDetails
            task={task}
            dependencyNames={dependencyNames}
            expanded={expanded}
          />
          <div className={cx('workflow-build-task-footer')}>
            <BuildTaskRetryButton task={task} />
            <BuildTaskRepairButton task={task} />
            {status !== 'completed' && (
              <Tag
                className={cx('workflow-build-task-status-tag', status)}
                color={taskStatusColor(status)}
              >
                {taskStatusText(status)}
              </Tag>
            )}
            {reused && <Tag className={cx('workflow-build-task-checkpoint-tag')}>已复用</Tag>}
            {isCheckpointCandidate(task) && (
              <Tag className={cx('workflow-build-task-checkpoint-tag')}>可形成检查点</Tag>
            )}
          </div>
        </>
      )}
    </BuildTaskCard>
  )
}

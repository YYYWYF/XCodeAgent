import { CheckCircleOutlined } from '@ant-design/icons'
import { iterationOriginLabel, iterationOriginOf } from '../../../../service/iterationOrigin'
import { cx } from '../../../../utils'
import { legacyProgressText, modificationReason, outdatedTaskPlan } from '../DevelopmentArtifactsPanel/pageDevelopmentFlowLabels'
import { workbenchArtifactBadge, type WorkbenchArtifactView, type WorkbenchChangeStatus } from './workbenchArtifactBadge'

type Input = WorkbenchArtifactView & {
  status?: WorkbenchChangeStatus
  currentBranch?: string
  artifactBranch?: string | null
}

/** 目录只从开发事实取进度，迭代变更单独附在名称后，不能覆盖开发状态。 */
function outlineProgress({ status, progress, flow, runtime, settling }: Input) {
  if (settling) return { label: '进行中', tone: 'active', badge: undefined, title: '正在读取开发结果' }
  // 目录还未返回时也不能借用旧开发完成、映射失败或单测状态。
  if (status === 'deleted' && runtime?.stage !== 'deletion' && flow?.stage !== 'deletion') {
    if (progress?.deletionReceipt?.status === 'completed' && progress.changeStatus === 'unchanged')
      return { label: '已完成', tone: 'completed', badge: undefined, title: '已清理本轮删除目标' }
    if (progress?.deletionReceipt?.status === 'blocked')
      return { label: '进行中', tone: 'active', badge: undefined, title: '删除未完成，请处理残留引用' }
    return { label: '未开始', tone: 'pending', badge: undefined, title: '请查看清理范围并确认删除' }
  }
  // 上一轮完成但当前要求已变更的产物，本轮从未开始算起。保留真实待办、失败和运行步骤。
  const needsWork = progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus === 'changed'
  // 目录按当前要求核对计划，失效的旧计划不代表用户已经启动新一轮开发。
  if (!runtime && outdatedTaskPlan(flow))
    return { label: '未开始', tone: 'pending', badge: undefined, title: '原任务计划已不适用，请重新生成任务' }
  const badge = workbenchArtifactBadge({
    progress: needsWork ? { ...progress, initialDevelopmentStatus: 'pending', unitTestStatus: 'pending' } : progress,
    flow, runtime
  })
  // 保留原始步骤供卡片使用，行内的「进行中」不表示请求仍在执行。
  if (badge) return badge.tone === 'completed'
    ? { label: '已完成', tone: 'completed', badge, title: badge.title }
    : { label: '进行中', tone: 'active', badge, title: badge.title }
  if (progress?.initialDevelopmentStatus === 'in_progress')
    return { label: '进行中', tone: 'active', badge, title: '开发进行中，可能正在等待确认' }
  const reason = needsWork ? modificationReason(progress?.changeReason) : progress?.changeReason
  return { label: '未开始', tone: 'pending', badge, title: reason || '未开始' }
}

/** 共用同一份目录文案生成行内容、悬停说明和按钮的无障碍名称。 */
export function outlineArtifact(input: Input) {
  const progress = outlineProgress(input)
  const completed = progress.tone === 'completed'
  // 本轮新增的产物完成后再发生变更，当前要做的是修改已有实现。删除始终保留清理标记。
  const status = input.status === 'added' && input.progress?.initialDevelopmentStatus === 'completed'
    && input.progress.changeStatus === 'changed' ? 'modified' : input.status
  const changes = {
    added: '新增', modified: completed ? '已修改' : '待修改',
    deleted: completed ? '已删除' : '待删除', unchanged: ''
  }
  const branch = input.artifactBranch ?? input.progress?.completedBranchName
  const origin = iterationOriginLabel(iterationOriginOf(branch, input.currentBranch), branch)
  const change = status ? changes[status] : ''
  const description = [change, progress.label, origin].filter(Boolean).join('，')
  const step = progress.badge?.label || progress.label
  const history = !input.runtime && !input.settling ? legacyProgressText(input.flow?.legacyProgress) : ''
  const current = step !== progress.title ? progress.title : ''
  const reason = history && progress.tone === 'completed' ? history : [history, current].filter(Boolean).join('。')
  const detail = [description, step !== progress.label && step, reason].filter(Boolean).join('；')
  return { status, change, origin, progress, reason, detail, pendingDeletion: status === 'deleted' && !completed }
}

/** 实体只展示规划中的迭代变更，数据源绑定和建表确认不代表开发进度。 */
export function outlineEntity(status?: WorkbenchChangeStatus) {
  const changes = { added: '新增', modified: '已修改', deleted: '已删除', unchanged: '' }
  return { status, change: status ? changes[status] : '', progress: undefined }
}

/** 名称和迭代标记共用一行，仅页面与接口在右侧显示开发进度。 */
export default function OutlineArtifact({ name, artifact }: {
  name: string
  artifact: ReturnType<typeof outlineArtifact | typeof outlineEntity>
}): JSX.Element {
  const { status, change, progress } = artifact
  return (
    <span className={cx('outline-artifact')}>
      <span className={cx('artifact-name', status && status !== 'added' && `is-${status}`)}>{name}</span>
      {change && (
        <span className={cx('artifact-change', status === 'added' && 'is-added')}>
          {status === 'added' ? '新' : change}
        </span>
      )}
      {progress && <OutlineProgress progress={progress} />}
    </span>
  )
}

/** 缺少具体步骤时，卡片与目录行使用相同的进度图形。 */
export function OutlineProgress({ progress }: { progress: ReturnType<typeof outlineProgress> }): JSX.Element {
  return (
    <span className={cx('artifact-progress', `is-${progress.tone}`)}>
      {progress.tone === 'completed'
        ? <CheckCircleOutlined aria-hidden="true" />
        : <span className={cx('progress-circle')} aria-hidden="true" />}
      {progress.label}
    </span>
  )
}

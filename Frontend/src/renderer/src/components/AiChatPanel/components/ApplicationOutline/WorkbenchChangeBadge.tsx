import {
  CheckOutlined,
  ClockCircleOutlined,
  EditOutlined,
  ExclamationCircleOutlined,
  LoadingOutlined,
  MinusOutlined,
  PlusOutlined
} from '@ant-design/icons'
import type { ReactElement } from 'react'
import type { DevelopmentArtifactProgress } from '../../../../typings'
import type { PageDevelopmentFlow, PageDevelopmentRuntime } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import { workbenchArtifactBadge, type WorkbenchChangeStatus } from './workbenchArtifactBadge'
import './WorkbenchChangeBadge.less'

export type { WorkbenchChangeStatus } from './workbenchArtifactBadge'

// 图标辅助辨认颜色，只有当前执行态使用旋转图标。
const BADGE_ICONS = {
  active: LoadingOutlined,
  action: ClockCircleOutlined,
  failed: ExclamationCircleOutlined,
  added: PlusOutlined,
  modified: EditOutlined,
  deleted: MinusOutlined,
  completed: CheckOutlined,
  unchanged: null
}

/** 工作台目录和概览标题共用的单个产物状态徽标。 */
export function WorkbenchChangeBadge({
  status, progress, flow, runtime
}: {
  status?: WorkbenchChangeStatus
  progress?: DevelopmentArtifactProgress | null
  flow?: PageDevelopmentFlow
  runtime?: PageDevelopmentRuntime
}): ReactElement | null {
  const badge = workbenchArtifactBadge({ status, progress, flow, runtime })
  if (!badge) return null
  return <WorkbenchBadgeContent badge={badge} title={badge.title} />
}

/** 概览和悬浮卡片共用状态图标与配色，卡片内直接排版说明，不再叠加原生提示。 */
export function WorkbenchBadgeContent({ badge, title }: {
  badge: NonNullable<ReturnType<typeof workbenchArtifactBadge>>
  title?: string
}): ReactElement {
  const Icon = BADGE_ICONS[badge.tone]
  return (
    <span
      className={cx('workbench-change-badge', `is-${badge.tone}`)}
      title={title}
    >
      {Icon && <Icon aria-hidden="true" />}
      {badge.label}
    </span>
  )
}

/** 已删除的产物不允许进入开发流程。 */
export function isDeletedStatus(status?: WorkbenchChangeStatus): boolean {
  return status === 'deleted'
}

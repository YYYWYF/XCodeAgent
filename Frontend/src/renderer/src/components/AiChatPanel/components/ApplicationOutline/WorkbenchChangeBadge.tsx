import type { ReactElement } from 'react'
import type { DevelopmentArtifactProgress } from '../../../../typings'
import type { PageDevelopmentFlow, PageDevelopmentRuntime } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import { workbenchArtifactBadge, type WorkbenchChangeStatus } from './workbenchArtifactBadge'
import './WorkbenchChangeBadge.less'

export type { WorkbenchChangeStatus } from './workbenchArtifactBadge'

/** 工作台产物（页面 / 接口 / 实体）的变更类型徽标。 */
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
  return (
    <span
      className={cx('workbench-change-badge', `is-${badge.tone}`)}
      title={badge.title}
    >
      {badge.label}
    </span>
  )
}

/** 已删除的产物不允许进入开发流程。 */
export function isDeletedStatus(status?: WorkbenchChangeStatus): boolean {
  return status === 'deleted'
}

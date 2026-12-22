import { Tooltip } from 'antd'
import type { ReactElement } from 'react'
import { cx } from '../../../../utils'
import { OutlineProgress, type outlineArtifact } from './OutlineArtifact'
import { WorkbenchBadgeContent } from './WorkbenchChangeBadge'

type CardProps = {
  artifact: ReturnType<typeof outlineArtifact>
  name: string
  endpoint?: { method: string; path: string }
}

/** 将步骤和说明分行，只有真实执行中的步骤使用旋转图标。 */
export function OutlineArtifactCard({ artifact, name, endpoint }: CardProps): ReactElement {
  const { change, origin, progress, reason, pendingDeletion } = artifact
  const meta = [change, origin].filter(Boolean).join(' · ')
  return (
    <span className={cx('artifact-tooltip')}>
      <span className={cx('artifact-tooltip-heading')}>
        <strong>{name}</strong>
        {meta && <span>{meta}</span>}
      </span>
      {progress.badge
        ? <WorkbenchBadgeContent badge={progress.badge} />
        : <OutlineProgress progress={progress} />}
      {reason && <span className={cx('artifact-tooltip-note')}>{reason}</span>}
      {pendingDeletion && (
        <span className={cx('artifact-tooltip-note')}>
          {endpoint ? '进入开发流程后会清理该接口的代码' : '进入开发流程后会清理该页面的代码、路由与设计稿'}
        </span>
      )}
      {endpoint && (
        <span className={cx('api-hover-tooltip-content')}>
          <span className={cx('api-hover-tooltip-method')}>{endpoint.method}</span>
          <code>{endpoint.path}</code>
        </span>
      )}
    </span>
  )
}

/** 页面与接口使用相同的右侧悬浮卡片，键盘聚焦时也能查看步骤。 */
export default function OutlineArtifactTooltip({ children, ...props }: CardProps & { children: ReactElement }): ReactElement {
  return (
    <Tooltip
      trigger={['hover', 'focus']}
      mouseEnterDelay={0.35}
      mouseLeaveDelay={0.08}
      overlayClassName={cx('api-hover-tooltip', 'artifact-hover-card')}
      placement="right"
      title={<OutlineArtifactCard {...props} />}
    >
      {children}
    </Tooltip>
  )
}

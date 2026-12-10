import {
  CaretDownOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  FolderOutlined
} from '@ant-design/icons'
import type { ReactElement } from 'react'
import { useState } from 'react'
import type { ApplicationMenuItem, DevelopmentArtifactProgress } from '../../../../typings'
import { developmentCompletedCount } from '../../../../developmentArtifacts'
import type { WorkbenchArtifactView } from './workbenchArtifactBadge'
import IterationBadge from '../../../../components/IterationBadge'
import { cx } from '../../../../utils'
import { WorkbenchChangeBadge, isDeletedStatus } from './WorkbenchChangeBadge'

type OutlineRowProps = {
  /** 当前迭代的分支名，用于标注页面归属。 */
  currentBranch?: string
  progressByPage?: Record<string, DevelopmentArtifactProgress>
  currentArtifactStatus?: WorkbenchArtifactView
  disabled?: boolean
  item: ApplicationMenuItem
  level: number
  onSelect: (key: string) => void
  selectedKey: string
  visibleKeys: Set<string>
}

/** 递归统计当前目录节点下的页面数量，用于目录标签展示。 */
function outlineLeafKeys(item: ApplicationMenuItem): string[] {
  if (item.type !== 'menu') return [item.pageKey || item.key]
  return (item.children || []).flatMap(outlineLeafKeys)
}

/** 渲染单个页面目录节点，展示名称、路径和目录页面数量。 */
export function OutlineRow({
  currentBranch,
  progressByPage,
  currentArtifactStatus,
  disabled = false,
  item,
  level,
  onSelect,
  selectedKey,
  visibleKeys
}: OutlineRowProps): ReactElement {
  const [expanded, setExpanded] = useState(true)
  const children = item.children?.filter((child) => visibleKeys.has(child.key)) || []
  const isFolder = item.type === 'menu' || children.length > 0
  const selected = selectedKey === item.key
  const pageKeys = outlineLeafKeys(item)
  const completed = developmentCompletedCount(pageKeys.map((key) => progressByPage?.[key]))
  // 已删除的页面仍然可点：点进去执行的是"清理代码、路由与设计稿"的删除动作，
  // 与开发阶段起始页的待删除项保持一致。只有菜单（文件夹）需要保持可展开。
  const deleted = isDeletedStatus(item.changeStatus)
  const view = !isFolder && currentArtifactStatus?.target.pageId === (item.pageKey || item.key)
    ? currentArtifactStatus : undefined

  return (
    <div className={cx('outline-node')}>
      <button
        aria-current={selected ? 'page' : undefined}
        aria-expanded={isFolder ? expanded : undefined}
        className={cx('outline-row', selected && 'selected', deleted && 'is-deleted')}
        disabled={disabled}
        onClick={() => {
          if (isFolder) setExpanded((current) => !current)
          else if (!disabled) onSelect(item.key)
        }}
        title={deleted ? '本轮待删除，进入开发流程后会清理该页面的代码、路由与设计稿' : undefined}
        style={{ '--outline-level': level } as React.CSSProperties}
        type="button"
      >
        <span className={cx('outline-caret')}>
          {isFolder ? <CaretDownOutlined className={cx(!expanded && 'collapsed')} /> : null}
        </span>
        <span className={cx('outline-icon')}>
          {isFolder ? expanded ? <FolderOpenOutlined /> : <FolderOutlined /> : <FileTextOutlined />}
        </span>
        <span className={cx('outline-copy')}>
          <span className={cx('outline-label-row')}>
            <span className={cx('outline-label')}>{item.label}</span>
            <WorkbenchChangeBadge status={item.changeStatus}
              progress={isFolder ? undefined : view ? view.progress : progressByPage?.[item.pageKey || item.key]}
              flow={view?.flow} runtime={view?.runtime} />
            {isFolder ? (
              <span className={cx('development-count')}>
                {completed}/{pageKeys.length}
              </span>
            ) : (
              /* 归属标注：这个页面是以前迭代做的还是本轮的（未知则不渲染）。 */
              <IterationBadge
                artifactBranch={progressByPage?.[item.pageKey || item.key]?.completedBranchName}
                currentBranch={currentBranch}
              />
            )}
          </span>
          {item.path ? <span className={cx('outline-meta')}>{item.path}</span> : null}
        </span>
      </button>
      {isFolder && expanded && children.length > 0 ? (
        <div className={cx('outline-children')}>
          {children.map((child) => (
            <OutlineRow
              currentBranch={currentBranch}
              progressByPage={progressByPage}
              currentArtifactStatus={currentArtifactStatus}
              disabled={disabled}
              item={child}
              key={child.key}
              level={level + 1}
              onSelect={onSelect}
              selectedKey={selectedKey}
              visibleKeys={visibleKeys}
            />
          ))}
        </div>
      ) : null}
    </div>
  )
}

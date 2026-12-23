import { CloseOutlined } from '@ant-design/icons'
import type { ReactElement, ReactNode } from 'react'
import { useEffect, useRef } from 'react'
import { cx } from '../../../../utils'
import type { WorkspaceDocKey } from '../../types'
import { workspaceTabIsAvailable } from './tabAvailability'
import './RightPanelTabs.less'

/** 工作区 tab 键：预览/源码/文档/报告/过程/阶段产物 + 设计阶段的正式产物文档。 */
export type WorkspaceTabKey =
  | 'field-mapping'
  | 'internal-api-debug'
  | 'preview'
  | 'source'
  | 'doc'
  | 'test-report'
  | 'review-report'
  | 'outline'
  | 'process'
  | 'stage-output'
  | WorkspaceDocKey

export type PanelTab<Key extends string> = {
  key: Key
  label: string
  available: boolean
  /** 新 PendingPlan 首次就绪时短暂强调一次目标 Tab。 */
  attention?: boolean
  /** 当前仍有待确认内容时展示稳定、低干扰的状态点。 */
  pending?: boolean
  closable?: boolean
}

export type WorkspaceTab = PanelTab<WorkspaceTabKey>

type Props<Key extends string> = {
  tabs: PanelTab<Key>[]
  active?: Key
  onChange: (key: Key) => void
  onCloseTab?: (key: Key) => void
  ariaLabel?: string
  /** 关闭工作区面板；不传时不渲染关闭按钮（只读回看没有"关闭"语义）。 */
  onClose?: () => void
  /** 开发服务入口与当前标签原有的测试或关闭操作并排。 */
  serviceAction?: ReactNode
  /** 工作区级操作占据右上角，替代面板关闭入口。 */
  action?: ReactNode
}

/** 工作区的 tab 条：预览始终可用，其余无内容的 tab 灰显。 */
export default function RightPanelTabs<Key extends string = WorkspaceTabKey>({
  tabs,
  active,
  onChange,
  onClose,
  onCloseTab,
  serviceAction,
  action,
  ariaLabel = '工作区标签'
}: Props<Key>): ReactElement {
  const activeRef = useRef<HTMLButtonElement>(null)
  /** 标签超出面板宽度时保持当前标签可见，不移动键盘焦点。 */
  useEffect(() => {
    activeRef.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [active, tabs.length])
  return (
    <header className={cx('workspace-tabs')}>
      <div className={cx('workspace-tabs-list')} role="tablist" aria-label={ariaLabel}>
        {tabs.map((tab) => {
          const available = workspaceTabIsAvailable(tab.key, tab.available)
          return (
            <div className={cx('workspace-tab-item')} key={tab.key}>
              <button
                ref={active === tab.key ? activeRef : undefined}
                type="button"
                role="tab"
                aria-selected={active === tab.key}
                className={cx(
                  'workspace-tab',
                  active === tab.key && 'active',
                  tab.attention && 'attention',
                  tab.pending && 'pending'
                )}
                disabled={!available}
                title={available ? tab.label : `${tab.label}（暂无内容）`}
                aria-label={tab.pending ? `${tab.label}，有待确认内容` : tab.label}
                onClick={() => onChange(tab.key)}
              >
                <span className={cx('workspace-tab-label')}>{tab.label}</span>
                {tab.pending ? (
                  <span className={cx('workspace-tab-pending-dot')} aria-hidden="true" />
                ) : null}
              </button>
              {tab.closable && onCloseTab ? (
                <button
                  type="button"
                  className={cx('workspace-tab-close')}
                  aria-label={`关闭${tab.label}`}
                  title={`关闭${tab.label}`}
                  onClick={() => onCloseTab(tab.key)}
                >
                  <CloseOutlined />
                </button>
              ) : null}
            </div>
          )
        })}
      </div>
      {serviceAction || action ? <div className={cx('workspace-tabs-action')}>{serviceAction}{action}</div> : null}
      {!action && onClose ? (
        <button
          type="button"
          className={cx('workspace-tabs-close')}
          aria-label="关闭工作区面板"
          onClick={onClose}
        >
          <CloseOutlined />
        </button>
      ) : null}
    </header>
  )
}

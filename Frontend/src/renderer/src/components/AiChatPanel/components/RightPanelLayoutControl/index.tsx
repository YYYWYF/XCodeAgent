import { Tooltip } from 'antd'
import type { ReactElement, ReactNode } from 'react'
import { cx } from '../../../../utils'
import type { RightPanelLayout } from '../../types'
import './RightPanelLayoutControl.less'

export type { RightPanelLayout } from '../../types'

type Props = {
  value: RightPanelLayout
  onChange: (value: RightPanelLayout) => void
  layoutLocked?: boolean
}

const LAYOUT_OPTIONS: Array<{ label: string; value: RightPanelLayout }> = [
  { value: 'hidden', label: '隐藏右侧面板' },
  { value: 'split', label: '半屏显示右侧面板' },
  { value: 'full', label: '全屏显示右侧面板' }
]

/** 给矩形内容视口留出侧边安全间距，页签和面板外框仍横跨整个面板。 */
export function RightPanelContent({
  children,
  layoutControl
}: {
  children: ReactNode
  layoutControl?: ReactElement
}): ReactElement {
  return (
    <div className={cx('workspace-content', layoutControl && 'workspace-content-with-layout')}>
      {children}
      {layoutControl}
    </div>
  )
}

/** 沿工作区边界常驻展示三个布局档位，按钮文字由悬停与键盘提示提供。 */
export default function RightPanelLayoutControl({
  value,
  onChange,
  layoutLocked = false
}: Props): ReactElement {
  const atRight = value === 'hidden'

  /** 切换使用工作台原有入口，验收专注预览按原规则保持全宽。 */
  const selectLayout = (layout: RightPanelLayout): void => {
    if (!layoutLocked) onChange(layout)
  }

  return (
    <div
      aria-label="右侧面板布局"
      className={cx('right-panel-layout-control', atRight && 'right-panel-layout-at-right')}
      role="group"
    >
      <span aria-hidden="true" className={cx('right-panel-layout-shape')} />
      <div className={cx('right-panel-layout-options')}>
        {LAYOUT_OPTIONS.map((option) => (
          <Tooltip
            key={option.value}
            overlayClassName={cx('right-panel-layout-tooltip')}
            placement={atRight ? 'left' : 'right'}
            title={option.label}
            trigger={['hover', 'focus']}
          >
            <span className={cx('right-panel-layout-tooltip-anchor')}>
              <button
                aria-label={option.label}
                aria-pressed={value === option.value}
                className={cx('right-panel-layout-option', `mode-${option.value}`)}
                disabled={layoutLocked && option.value !== value}
                onClick={() => selectLayout(option.value)}
                type="button"
              >
                <span aria-hidden="true" className={cx('right-panel-layout-icon')} />
              </button>
            </span>
          </Tooltip>
        ))}
      </div>
    </div>
  )
}

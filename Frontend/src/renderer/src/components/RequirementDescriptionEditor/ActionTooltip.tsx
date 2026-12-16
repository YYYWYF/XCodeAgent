import { Tooltip } from 'antd'
import { useEffect, useRef, type ReactElement } from 'react'
import { cx } from '../../utils'

/** 将操作提示移出弹窗裁切区，并保持主题与按钮中心对齐。 */
export default function ActionTooltip({
  title,
  children
}: {
  title: string
  children: ReactElement
}): ReactElement {
  const container = useRef<HTMLDivElement | null>(null)

  // 每个提示独立持有主题与宽度，组件卸载时移除顶层挂载节点。
  useEffect(() => () => {
      container.current?.remove()
      container.current = null
    },
    []
  )

  /** 在打开及重新定位时读取按钮主题与可用宽度，避免横向避让挪走箭头。 */
  function getPopupContainer(trigger: HTMLElement): HTMLElement {
    const doc = trigger.ownerDocument
    if (!container.current) {
      container.current = doc.createElement('div')
      doc.body.appendChild(container.current)
    }
    const view = doc.defaultView!
    const theme = view.getComputedStyle(trigger)
    for (const token of ['--req-bg', '--req-text', '--req-border']) {
      container.current.style.setProperty(token, theme.getPropertyValue(token))
    }
    const rect = trigger.getBoundingClientRect()
    const center = rect.left + rect.width / 2
    const available = Math.min(center, doc.documentElement.clientWidth - center) - 12
    container.current.style.setProperty('--req-tooltip-max-width', `${Math.max(32, Math.min(250, available * 2))}px`)
    return container.current
  }

  return (
    <Tooltip
      title={title}
      color="var(--req-bg)"
      placement="top"
      trigger={['hover', 'focus']}
      autoAdjustOverflow={{ adjustX: 0, adjustY: 1 }} zIndex={1150}
      getPopupContainer={getPopupContainer}
      overlayClassName={cx('requirement-editor-tooltip')}
      overlayStyle={{ maxWidth: 'var(--req-tooltip-max-width, 250px)' }}>
      {children}
    </Tooltip>
  )
}

import { useEffect, useRef, useState } from 'react'
import type { KeyboardEvent, PointerEvent as ReactPointerEvent, ReactElement, ReactNode } from 'react'
import { cx } from '../../../../utils'

const DEFAULT_WIDTH = 240
const MIN_WIDTH = 200
const MAX_WIDTH = 480
const DETAIL_MIN_WIDTH = 320

/** 统一限制拖动和键盘调整的范围。 */
function clampWidth(next: number, maxWidth: number): number {
  return Math.max(MIN_WIDTH, Math.min(maxWidth, Math.round(next)))
}

/** 仅在应用产物内部调整目录宽度，剩余空间交给详情区。 */
export default function ArtifactMenu({
  children, layoutControl
}: { children: ReactNode; layoutControl?: ReactElement }): ReactElement {
  const menuRef = useRef<HTMLElement>(null)
  const [drag, setDrag] = useState<{ pointerId: number; offset: number }>()
  const [preferredWidth, setPreferredWidth] = useState(DEFAULT_WIDTH)
  const [maxWidth, setMaxWidth] = useState(MAX_WIDTH)
  const width = Math.min(preferredWidth, maxWidth)

  useEffect(() => {
    const panel = menuRef.current?.parentElement
    if (!panel) return
    // 外层分栏缩小时给详情留出空间，恢复时沿用用户上次拖出的宽度。
    const observer = new ResizeObserver(([entry]) => {
      const available = Math.floor(entry.contentRect.width) - DETAIL_MIN_WIDTH
      setMaxWidth(clampWidth(available, MAX_WIDTH))
    })
    observer.observe(panel)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!drag) return
    const { pointerId, offset } = drag
    /** 快速拖动可能在分隔线外松开，按窗口收到的最终坐标结算。 */
    function updateDrag(event: PointerEvent): void {
      if (event.pointerId !== pointerId) return
      if (event.type !== 'pointercancel') {
        setPreferredWidth(clampWidth(event.clientX - offset, maxWidth))
      }
      if (event.type !== 'pointermove') setDrag(undefined)
    }
    /** 窗口失焦时立即停止调整，避免回到窗口后继续跟随鼠标。 */
    function stopDrag(): void {
      setDrag(undefined)
    }
    window.addEventListener('pointermove', updateDrag)
    window.addEventListener('pointerup', updateDrag)
    window.addEventListener('pointercancel', updateDrag)
    window.addEventListener('blur', stopDrag)
    return () => {
      window.removeEventListener('pointermove', updateDrag)
      window.removeEventListener('pointerup', updateDrag)
      window.removeEventListener('pointercancel', updateDrag)
      window.removeEventListener('blur', stopDrag)
    }
  }, [drag, maxWidth])

  /** 捕获指针，快速滑出分隔线时仍能连续拖动。 */
  function startDrag(event: ReactPointerEvent<HTMLDivElement>): void {
    if (event.button !== 0 || !event.isPrimary || drag) return
    event.currentTarget.setPointerCapture(event.pointerId)
    setDrag({ pointerId: event.pointerId, offset: event.clientX - width })
  }

  /** 聚焦分隔线后可用左右方向键微调。 */
  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>): void {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    setPreferredWidth(clampWidth(width + (event.key === 'ArrowLeft' ? -10 : 10), maxWidth))
  }

  return (
    <>
      <aside
        ref={menuRef}
        aria-label="应用产物菜单"
        className={cx('development-artifacts-menu', layoutControl && 'development-artifacts-menu-with-layout')}
        style={{ width }}
      >
        {children}
        {layoutControl}
      </aside>
      <div
        className={cx('development-artifacts-splitter', drag && 'dragging')}
        role="separator"
        tabIndex={0}
        aria-label="调整应用产物目录宽度"
        aria-orientation="vertical"
        aria-valuemin={MIN_WIDTH}
        aria-valuemax={maxWidth}
        aria-valuenow={width}
        onPointerDown={startDrag}
        onKeyDown={handleKeyDown}
      />
    </>
  )
}

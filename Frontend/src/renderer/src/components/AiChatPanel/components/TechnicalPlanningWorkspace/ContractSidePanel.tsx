import { createContext, useContext, useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactElement, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Button } from 'antd'
import { CloseOutlined } from '@ant-design/icons'
import RightPanelLayoutControl, { type RightPanelLayout } from '../RightPanelLayoutControl'
import './ContractSidePanel.less'

const DEFAULT_WIDTH = 390
const MIN_WIDTH = 320
const PanelHost = createContext<{ host: HTMLDivElement | null; preferred: { current: number } } | null>(null)

/** 将对话挂到产物区最右侧，中央列表和左侧产物树仍可操作。 */
export function ContractPanelHost({ children }: { children: ReactNode }): ReactElement {
  const [host, setHost] = useState<HTMLDivElement | null>(null)
  // 同一工作区的接口共用拖出的宽度，收起、切换问题和全屏不覆盖这个选择。
  const preferred = useRef(DEFAULT_WIDTH)
  return <PanelHost.Provider value={{ host, preferred }}>
    {children}
    <div className="pc-side-host" ref={setHost} />
  </PanelHost.Provider>
}

/** 分栏时给中央详情留出空间，窄窗口的浮层允许拉宽至产物区边缘。 */
function usePanelWidth(host: HTMLDivElement | null, preferred: { current: number }) {
  const [requested, setRequested] = useState(preferred.current)
  const [limit, setLimit] = useState(DEFAULT_WIDTH * 2)
  const [drag, setDrag] = useState<{ id: number; x: number; width: number }>()
  const minimum = Math.min(MIN_WIDTH, limit)
  const width = Math.min(requested, limit)

  useEffect(() => {
    const container = host?.parentElement
    const detail = host?.previousElementSibling
    if (!container || !detail) return
    /** 目录也可拖动，使用详情区左边界计算剩余宽度，避免侧栏自身宽度影响上限。 */
    const measure = (): void => {
      const bounds = container.getBoundingClientRect()
      if (!bounds.width) return
      // 与样式中的窄屏浮层断点一致，普通分栏尽量给中央详情保留 320px。
      const available = bounds.width <= 980 ? bounds.width
        : Math.max(MIN_WIDTH, bounds.right - detail.getBoundingClientRect().left - 320)
      setLimit(Math.floor(available))
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(container)
    observer.observe(detail)
    return () => observer.disconnect()
  }, [host])

  /** 只记录用户主动调整的宽度，窗口临时缩小时保留原偏好。 */
  function resize(next: number): void {
    preferred.current = Math.max(minimum, Math.min(limit, Math.round(next)))
    setRequested(preferred.current)
  }

  /** 捕获主指针，让鼠标快速移出分隔线后仍可连续拖动。 */
  function start(event: PointerEvent<HTMLDivElement>): void {
    if (!event.isPrimary || event.button !== 0 || drag) return
    event.currentTarget.setPointerCapture(event.pointerId)
    setDrag({ id: event.pointerId, x: event.clientX, width })
  }

  /** 右边缘固定，左拖变宽，右拖变窄。 */
  function move(event: PointerEvent<HTMLDivElement>): void {
    if (drag?.id === event.pointerId) resize(drag.width + drag.x - event.clientX)
  }

  /** 松开、取消或失去指针捕获时立即停止调整。 */
  function stop(event: PointerEvent<HTMLDivElement>): void {
    if (drag?.id === event.pointerId) setDrag(undefined)
  }

  /** 键盘方向与拖动方向保持一致。 */
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>): void {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    resize(width + (event.key === 'ArrowLeft' ? 10 : -10))
  }

  return { width, splitter: <div className="pc-side-splitter" role="separator" tabIndex={0}
    aria-label="调整契约对话宽度" aria-orientation="vertical" aria-valuenow={width}
    aria-valuemin={minimum} aria-valuemax={limit} data-dragging={!!drag}
    onPointerDown={start} onPointerMove={move} onPointerUp={stop} onPointerCancel={stop}
    onLostPointerCapture={stop} onKeyDown={onKeyDown} /> }
}

type Props = {
  title: string
  request?: object
  children: ReactNode
  disabled: boolean
  onCancel: () => void
  error?: string
  composer?: ReactElement
}

/** 修改契约时固定底部输入区，澄清时保留收起和取消澄清操作。 */
export function ContractSidePanel({ title, request, children, disabled, onCancel, error, composer }: Props): ReactElement {
  const context = useContext(PanelHost)
  const host = context?.host ?? null
  const localWidth = useRef(DEFAULT_WIDTH)
  const { width, splitter } = usePanelWidth(host, context?.preferred ?? localWidth)
  const [layout, setLayout] = useState<RightPanelLayout>('split')
  useEffect(() => { setLayout('split') }, [request])
  const panel = <aside className={'planning-contract-drawer pc-conversation pct-panel pc-side-panel' + (composer ? ' pc-revision' : '')}
    data-layout={layout} aria-label={title} style={layout === 'split' ? { width } : undefined}>
    {layout === 'split' && splitter}
    {!composer && <RightPanelLayoutControl value={layout} onChange={setLayout} />}
    <header><strong>{title}</strong>
      {composer ? <Button type="text" aria-label="关闭契约修改" icon={<CloseOutlined />} disabled={disabled} onClick={onCancel} />
        : <Button type="text" onClick={() => setLayout('hidden')}>收起</Button>}
    </header>
    <div className="pc-side-body">{children}</div>
    <footer>
      {composer ?? <>
        {error && <span role="alert">{error}</span>}
        <Button disabled={disabled} onClick={onCancel}>取消澄清</Button>
      </>}
    </footer>
  </aside>
  return host ? createPortal(panel, host) : panel
}

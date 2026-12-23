import type {
  CSSProperties,
  Dispatch,
  KeyboardEvent as ReactKeyboardEvent,
  MouseEvent as ReactMouseEvent,
  RefObject,
  SetStateAction
} from 'react'
import { useEffect, useRef, useState } from 'react'
import { DEFAULT_ASSISTANT_PANEL_RATIO, DEVELOPMENT_ASSISTANT_PANEL_RATIO } from '../constants'
import type { RightPanelLayout, RightPanelState } from '../types'
import type { WorkbenchPhase } from '../../../workbenchPhase'
import { clampAssistantPanelRatio } from '../utils'

type AssistantPreviewLayout = {
  assistantPanelRatio: number
  embeddedPreviewOpen: boolean
  handlePanelSplitKeyDown: (event: ReactKeyboardEvent<HTMLDivElement>) => void
  handlePanelSplitDragStart: (event: ReactMouseEvent<HTMLDivElement>) => void
  panelRef: RefObject<HTMLElement>
  panelStyle?: CSSProperties
  rightPanelLayout: RightPanelLayout
  rightPanel?: RightPanelState
  setRightPanelLayout: Dispatch<SetStateAction<RightPanelLayout>>
  setRightPanel: (panel?: RightPanelState) => void
  splitDragging: boolean
}

/** 计划阶段进入产物全屏；设计、测试、审查或验收恢复对话分栏；开发入口必须能看到应用产物。 */
export function phaseEntryRightPanelLayout(
  phase: WorkbenchPhase,
  currentLayout: RightPanelLayout
): RightPanelLayout {
  if (phase === 'planning') return 'full'
  // 上一阶段隐藏的是文档区，进入开发后它变成产物区。没有会话标签时产物自动占满宽度。
  if (phase === 'development' && currentLayout === 'hidden') return 'split'
  return phase === 'product' || phase === 'test' || phase === 'review' || phase === 'acceptance'
    ? 'split'
    : currentLayout
}

/** 管理工作区的三档布局，并按实际左右位置调整拖动与键盘方向。 */
export function useAssistantPreviewLayout(workspaceOnLeft = false): AssistantPreviewLayout {
  const panelRef = useRef<HTMLElement | null>(null)
  const [rightPanel, setRightPanel] = useState<RightPanelState>()
  const [defaultAssistantPanelRatio, setDefaultAssistantPanelRatio] = useState(DEFAULT_ASSISTANT_PANEL_RATIO)
  const [developmentAssistantPanelRatio, setDevelopmentAssistantPanelRatio] = useState(DEVELOPMENT_ASSISTANT_PANEL_RATIO)
  // 两种布局分别保留拖动比例，开发阶段默认缩窄对话，不影响设计和计划阶段。
  const assistantPanelRatio = workspaceOnLeft ? developmentAssistantPanelRatio : defaultAssistantPanelRatio
  const setAssistantPanelRatio = workspaceOnLeft ? setDevelopmentAssistantPanelRatio : setDefaultAssistantPanelRatio
  // 三档布局取代了原先布尔式的 rightPanelOpen：隐藏与全宽在尺寸上互斥，
  // 用单一状态源避免"开着但铺满"这类组合态。
  const [rightPanelLayout, setRightPanelLayout] = useState<RightPanelLayout>('split')
  const [splitDragging, setSplitDragging] = useState(false)
  const embeddedPreviewOpen = rightPanel?.type === 'preview'
  // 只有分栏态需要注入宽度变量；隐藏与全宽由 CSS 决定尺寸。
  const panelStyle =
    rightPanelLayout === 'split'
      ? ({
          '--assistant-panel-width': `${(assistantPanelRatio * 100).toFixed(4)}%`
        } as CSSProperties)
      : undefined

  useEffect(() => {
    // 只有分栏态才有宽度可言：隐藏与全宽都不参与比例约束，
    // 且切离分栏时要终止拖拽，否则会留下全局 col-resize 光标。
    if (rightPanelLayout !== 'split') {
      setSplitDragging(false)
      return
    }

    const nextRatio = clampAssistantPanelRatio(assistantPanelRatio)
    if (nextRatio !== assistantPanelRatio) {
      setAssistantPanelRatio(nextRatio)
    }
  }, [assistantPanelRatio, rightPanelLayout, setAssistantPanelRatio])

  useEffect(() => {
    if (rightPanelLayout !== 'split') return undefined

    /** 在窗口尺寸改变后重新约束左右面板比例。 */
    const handleWindowResize = (): void => {
      setAssistantPanelRatio((currentRatio) => clampAssistantPanelRatio(currentRatio))
    }

    window.addEventListener('resize', handleWindowResize)
    return () => window.removeEventListener('resize', handleWindowResize)
  }, [rightPanelLayout, setAssistantPanelRatio])

  useEffect(() => {
    if (!splitDragging) return undefined

    const previousCursor = document.body.style.cursor
    const previousUserSelect = document.body.style.userSelect
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'

    /** 根据对话区所在的一侧计算宽度，使分隔线始终跟随鼠标。 */
    const handleMouseMove = (event: MouseEvent): void => {
      const panelRect = panelRef.current?.getBoundingClientRect()
      if (!panelRect || panelRect.width <= 0) return

      setAssistantPanelRatio(
        clampAssistantPanelRatio(
          (workspaceOnLeft ? panelRect.right - event.clientX : event.clientX - panelRect.left) /
            panelRect.width
        )
      )
    }
    /** 松开鼠标后结束分栏拖动。 */
    const handleMouseUp = (): void => setSplitDragging(false)

    window.addEventListener('mousemove', handleMouseMove)
    window.addEventListener('mouseup', handleMouseUp)

    return () => {
      document.body.style.cursor = previousCursor
      document.body.style.userSelect = previousUserSelect
      window.removeEventListener('mousemove', handleMouseMove)
      window.removeEventListener('mouseup', handleMouseUp)
    }
  }, [splitDragging, workspaceOnLeft, setAssistantPanelRatio])

  /** 按下分隔条后开始调整分栏宽度。 */
  const handlePanelSplitDragStart = (event: ReactMouseEvent<HTMLDivElement>): void => {
    event.preventDefault()
    setSplitDragging(true)
  }

  /** 支持使用方向键无障碍调整左右面板宽度，每次步进约 2% 比例。 */
  const handlePanelSplitKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>): void => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    const direction = (event.key === 'ArrowLeft' ? -1 : 1) * (workspaceOnLeft ? -1 : 1)
    setAssistantPanelRatio((currentRatio) =>
      clampAssistantPanelRatio(currentRatio + direction * 0.02)
    )
  }

  return {
    assistantPanelRatio,
    embeddedPreviewOpen,
    handlePanelSplitKeyDown,
    handlePanelSplitDragStart,
    panelRef,
    panelStyle,
    rightPanelLayout,
    rightPanel,
    setRightPanelLayout,
    setRightPanel,
    splitDragging
  }
}

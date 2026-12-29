import { useEffect, useId, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import {
  formatMaterialLiveChars,
  type MaterialLiveOutput
} from '../../service/requirementMaterialLiveOutput'
import { cx } from '../../utils'

type Props = {
  /** 来自 `/requirement-materials/run` AG-UI 快照的实时思考与输出尾流。 */
  liveOutput?: MaterialLiveOutput
  /** 用于材料合并行等紧凑区域，减少额外顶距。 */
  compact?: boolean
}

/** 轻量矢量箭头图标，随展开态平滑旋转且在高频流式渲染中无额外样式注入开销。 */
function DrawerChevron({ expanded }: { expanded: boolean }): ReactElement {
  return (
    <svg
      aria-hidden="true"
      className={cx('requirement-material-live-chevron', expanded && 'is-expanded')}
      viewBox="0 0 12 12"
      width="10"
      height="10"
      fill="none"
    >
      <path d="M4 2.5L7.5 6L4 9.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

/** 材料识别/合并期间的模型思考与正文实时折叠面板，默认折叠，用户按需展开查看。 */
export default function MaterialLiveOutputDrawer({ liveOutput, compact = false }: Props): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const stickToBottomRef = useRef(true)
  const panelId = useId()

  const hasThinking = Boolean(liveOutput?.thinkingTail)
  const hasOutput = Boolean(liveOutput?.outputTail)
  const hasContent = hasThinking || hasOutput
  const stateLabel = liveOutput?.streamKind === 'thinking'
    ? '思考中…'
    : liveOutput?.streamKind === 'output'
      ? '输出中…'
      : hasContent
        ? '已接收内容'
        : '等待模型输出…'

  // 展开状态下收到新尾流时自动贴底；用户向上翻看历史片段时暂停自动滚动。
  useEffect(() => {
    if (!expanded || !stickToBottomRef.current) return
    const element = bodyRef.current
    if (element) element.scrollTop = element.scrollHeight
  }, [expanded, liveOutput?.thinkingTail, liveOutput?.outputTail])

  /** 记录滚动条是否仍停留在底部附近，避免打断用户回看内容。 */
  const handleScroll = (): void => {
    const element = bodyRef.current
    if (!element) return
    stickToBottomRef.current = element.scrollHeight - element.scrollTop - element.clientHeight < 24
  }

  return (
    <div className={cx('requirement-material-live-drawer', expanded && 'is-expanded', compact && 'is-compact')}>
      <button
        aria-controls={panelId}
        aria-expanded={expanded}
        className={cx('requirement-material-live-toggle')}
        onClick={() => setExpanded((current) => !current)}
        type="button"
      >
        <span className={cx('requirement-material-live-toggle-main')}>
          <DrawerChevron expanded={expanded} />
          <span>{expanded ? '收起模型内容' : '查看模型内容'}</span>
        </span>
        <span className={cx('requirement-material-live-meta')}>
          {liveOutput && liveOutput.thinkingChars > 0 ? (
            <span className={cx('requirement-material-live-pill')}>
              思考 {formatMaterialLiveChars(liveOutput.thinkingChars)}
            </span>
          ) : null}
          {liveOutput && liveOutput.outputChars > 0 ? (
            <span className={cx('requirement-material-live-pill')}>
              输出 {formatMaterialLiveChars(liveOutput.outputChars)}
            </span>
          ) : null}
          <span className={cx('requirement-material-live-state')}>{stateLabel}</span>
        </span>
      </button>

      {expanded ? (
        <div
          className={cx('requirement-material-live-body')}
          id={panelId}
          onScroll={handleScroll}
          ref={bodyRef}
        >
          {!hasContent ? (
            <div className={cx('requirement-material-live-empty')}>
              已发起模型请求，正在等待思考或正文内容…
            </div>
          ) : null}
          {hasThinking ? (
            <div className={cx('requirement-material-live-section')}>
              <div className={cx('requirement-material-live-section-label')}>
                <span>思考过程{liveOutput?.truncatedThinking ? '（仅展示最新片段）' : ''}</span>
              </div>
              <pre className={cx('requirement-material-live-pre', 'is-thinking')}>
                {liveOutput?.thinkingTail}
              </pre>
            </div>
          ) : null}
          {hasOutput ? (
            <div className={cx('requirement-material-live-section')}>
              <div className={cx('requirement-material-live-section-label')}>
                <span>模型输出{liveOutput?.truncatedOutput ? '（仅展示最新片段）' : ''}</span>
              </div>
              <pre className={cx('requirement-material-live-pre', 'is-output')}>
                {liveOutput?.outputTail}
              </pre>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

import {
  BulbOutlined,
  CodeOutlined,
  CopyOutlined,
  DownOutlined,
  UpOutlined
} from '@ant-design/icons'
import { Button, Tooltip, message } from 'antd'
import { useEffect, useId, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import {
  formatUiDesignChars,
  formatUiDesignElapsed,
  type UiDesignLiveProgress
} from '../../service/uiDesignLiveProgress'
import { cx } from '../../utils'
import UiDesignMascotLoader from './UiDesignMascotLoader'
import './UiDesignLiveProgressCard.less'

/** 首稿生成阶段轮播的轻松可爱文案。 */
const GENERATING_PHRASES = [
  '小画师正在勾勒页面骨架与卡片排版…',
  '正在调配舒服的视觉层次与留白…',
  '正在给每个按钮和表单接上真实交互…',
  '正在细心打磨表格、筛选与弹窗细节…',
  '很快就把初版设计稿呈现在你眼前…'
] as const

/** 校验阶段轮播的文案。 */
const VALIDATING_PHRASES = [
  '正在拿放大镜核对组件语法与产品边界…',
  '正在确认所有业务操作与信息项完整就位…'
] as const

/** 修复阶段轮播的文案。 */
const REPAIRING_PHRASES = [
  '发现几处小瑕疵，小画师正在精准修补…',
  '正在对齐产品边界与交互绑定细节…',
  '马上修完并重新验收，请稍等片刻…'
] as const

const PHRASE_ROTATE_MS = 3400

type Props = {
  /** 来自后台生成池 AG-UI watch 流的实时阶段与尾流快照；首帧到达前展示温和兜底。 */
  progress?: UiDesignLiveProgress
}

/** 根据当前阶段挑选对应轮播文案列表。 */
function phrasesForStage(stage?: string): readonly string[] {
  if (stage === 'validating') return VALIDATING_PHRASES
  if (stage === 'repairing') return REPAIRING_PHRASES
  return GENERATING_PHRASES
}

/** 根据修复模式返回更直观的阶段徽标文案。 */
function repairBadgeLabel(progress: UiDesignLiveProgress): string | undefined {
  if (progress.repairMode === 'patch') return '局部补丁修复'
  if (progress.repairMode === 'full') return '整页重写修复'
  if (progress.repairMode === 'continuation') return '断点续写'
  if (progress.attempt > 1 || progress.maxAttempts > 1) {
    return `第 ${progress.attempt} / ${Math.max(progress.attempt, progress.maxAttempts)} 轮`
  }
  return undefined
}

/** UI 设计稿单页生成中卡片：常驻展示实时阶段、字数与耗时，模型输出尾流默认收起按需展开。 */
export default function UiDesignLiveProgressCard({ progress }: Props): ReactElement {
  // 按方案 A：模型代码/思考尾流默认收起，避免上千行 TSX 噪音刷屏；点击可随时展开检查复读或卡死。
  const [expanded, setExpanded] = useState(false)
  const [copying, setCopying] = useState(false)
  const [phraseIndex, setPhraseIndex] = useState(0)
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const stickToBottomRef = useRef(true)
  const panelId = useId()

  const stage = progress?.stage || 'generating'
  const phrases = phrasesForStage(stage)
  const activePhrase = phrases[phraseIndex % phrases.length]

  // 随生成阶段轮播轻松的卡通提示语，缓解等待感。
  useEffect(() => {
    setPhraseIndex(0)
    const timer = setInterval(() => {
      setPhraseIndex((current) => (current + 1) % phrases.length)
    }, PHRASE_ROTATE_MS)
    return () => clearInterval(timer)
  }, [stage, phrases.length])

  const hasThinking = Boolean(progress?.thinkingTail)
  const hasOutput = Boolean(progress?.outputTail)
  const stageLabel = progress?.stageLabel || '正在生成设计稿…'
  const badgeLabel = progress ? repairBadgeLabel(progress) : undefined
  const waitingLong = Boolean(progress && progress.idleSeconds >= 15 && progress.stage !== 'queued')
  const streamStateLabel = progress?.streamKind === 'thinking'
    ? '思考中…'
    : progress?.streamKind === 'output'
      ? '代码输出中…'
      : undefined

  // 展开状态下收到新尾流时自动贴底；用户向上翻看时暂停自动滚动。
  useEffect(() => {
    if (!expanded || !stickToBottomRef.current) return
    const el = bodyRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [expanded, progress?.thinkingTail, progress?.outputTail])

  /** 记录滚动位置是否贴近底部，避免打断用户回看尾流。 */
  const handleScroll = (): void => {
    const el = bodyRef.current
    if (!el) return
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 28
  }

  /** 复制当前可见的模型思考与输出尾流，便于排查问题。 */
  const copyTail = async (): Promise<void> => {
    if (!progress) return
    setCopying(true)
    try {
      const clipboard = window.devAgentStudio?.clipboard
      if (!clipboard) throw new Error('剪贴板不可用')
      const parts: string[] = []
      if (progress.thinkingTail) parts.push(`【思考过程（尾流）】\n${progress.thinkingTail}`)
      if (progress.outputTail) parts.push(`【模型输出（尾流）】\n${progress.outputTail}`)
      await clipboard.writeText(parts.join('\n\n'))
      message.success('模型输出已复制')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '复制失败，请重试')
    } finally {
      setCopying(false)
    }
  }

  return (
    <div className={cx('ui-design-live-progress')}>
      <div className={cx('ui-design-live-progress-summary')}>
        <UiDesignMascotLoader stage={stage} />
        <div className={cx('ui-design-live-progress-headline')}>
          <span className={cx('ui-design-card-loading-text', 'ui-design-live-progress-title')}>
            {stageLabel}
          </span>
          <span
            className={cx('ui-design-live-progress-phrase')}
            key={`${stage}-${phraseIndex}`}
          >
            {activePhrase}
          </span>
          {progress ? (
            <div className={cx('ui-design-live-progress-meta')}>
              {badgeLabel ? <span className={cx('ui-design-live-progress-pill', 'is-accent')}>{badgeLabel}</span> : null}
              {progress.thinkingChars > 0 ? (
                <span className={cx('ui-design-live-progress-pill')}>
                  <BulbOutlined aria-hidden="true" />
                  思考 {formatUiDesignChars(progress.thinkingChars)}
                </span>
              ) : null}
              {progress.outputChars > 0 ? (
                <span className={cx('ui-design-live-progress-pill')}>
                  <CodeOutlined aria-hidden="true" />
                  已输出 {formatUiDesignChars(progress.outputChars)}
                </span>
              ) : null}
              <span className={cx('ui-design-live-progress-pill')}>
                已用 {formatUiDesignElapsed(progress.elapsedSeconds)}
              </span>
              {waitingLong ? (
                <span className={cx('ui-design-live-progress-pill', 'is-waiting')}>
                  等待模型响应中…
                </span>
              ) : null}
            </div>
          ) : null}
          {progress?.issueSummary ? (
            <p className={cx('ui-design-live-progress-issue')}>
              本次修复：{progress.issueSummary}
            </p>
          ) : null}
        </div>
      </div>

      <div className={cx('ui-design-live-drawer', expanded && 'is-expanded')}>
        <div className={cx('ui-design-live-drawer-header')}>
          <button
            aria-controls={panelId}
            aria-expanded={expanded}
            className={cx('ui-design-live-drawer-toggle')}
            onClick={() => setExpanded((current) => !current)}
            type="button"
          >
            <CodeOutlined aria-hidden="true" />
            <span>{expanded ? '收起模型输出' : '查看模型输出'}</span>
            {streamStateLabel ? (
              <span className={cx('ui-design-live-drawer-status')}>
                <span className={cx('ui-design-live-drawer-dot')} aria-hidden="true" />
                {streamStateLabel}
              </span>
            ) : null}
            {expanded ? <UpOutlined className={cx('ui-design-live-drawer-arrow')} /> : <DownOutlined className={cx('ui-design-live-drawer-arrow')} />}
          </button>
          {expanded && (hasThinking || hasOutput) ? (
            <Tooltip title="复制当前模型输出尾流">
              <Button
                aria-label="复制模型输出"
                className={cx('ui-design-live-drawer-copy')}
                icon={<CopyOutlined />}
                loading={copying}
                onClick={() => { void copyTail() }}
                size="small"
                type="text"
              />
            </Tooltip>
          ) : null}
        </div>

        {expanded ? (
          <div
            className={cx('ui-design-live-drawer-body')}
            id={panelId}
            onScroll={handleScroll}
            ref={bodyRef}
          >
            {!hasThinking && !hasOutput ? (
              <p className={cx('ui-design-live-drawer-empty')}>
                等待模型返回首批输出…（仅保留最新尾部片段，可用于确认生成进展或检查复读）
              </p>
            ) : (
              <>
                {hasThinking ? (
                  <section className={cx('ui-design-live-drawer-section')}>
                    <div className={cx('ui-design-live-drawer-section-title')}>
                      <span>思考过程</span>
                      {progress?.truncatedThinking ? <small>仅展示最近片段</small> : null}
                    </div>
                    <pre className={cx('ui-design-live-drawer-pre', 'is-thinking')}>
                      {progress?.thinkingTail}
                    </pre>
                  </section>
                ) : null}
                {hasOutput ? (
                  <section className={cx('ui-design-live-drawer-section')}>
                    <div className={cx('ui-design-live-drawer-section-title')}>
                      <span>代码 / 补丁输出</span>
                      {progress?.truncatedOutput ? <small>仅展示最近片段</small> : null}
                    </div>
                    <pre className={cx('ui-design-live-drawer-pre')}>
                      {progress?.outputTail}
                    </pre>
                  </section>
                ) : null}
              </>
            )}
          </div>
        ) : null}
      </div>
    </div>
  )
}

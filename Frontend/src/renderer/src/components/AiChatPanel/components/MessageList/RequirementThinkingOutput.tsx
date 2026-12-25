import { BulbOutlined, CopyOutlined, DownOutlined, EditOutlined, UpOutlined } from '@ant-design/icons'
import { Button, Tooltip, message } from 'antd'
import { useEffect, useId, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type { RequirementThinkingState } from '../../../../typings/workflow'
import { cx } from '../../../../utils'
import './TechnicalPlanningOutput.less'
import './RequirementThinkingOutput.less'

/** 思考阶段轮播的可爱提示文案，每 3.2 秒切换一次。 */
export const THINKING_STATUS_PHRASES = [
  '正在开动小脑筋…',
  '正在认真梳理业务脉络…',
  '正在逐条推敲功能细节…',
  '正在拼装页面与交互蓝图…',
  '正在核对边界条件与规则…',
  '灵感正在源源不断涌现…',
  '马上把想法整理成文档…'
] as const

/** 思考完毕、正在输出正式正文阶段轮播的提示文案。 */
export const DRAFTING_STATUS_PHRASES = [
  '正在奋笔疾书撰写需求…',
  '正在落笔细化功能与规则…',
  '正在编排页面与交互细节…',
  '正在补充验收与边界条件…',
  '正在整理章节与 Markdown 结构…'
] as const

const PHRASE_ROTATE_INTERVAL_MS = 3200

/** 需求文档生成期间展示模型思考与正式输出过程：默认收起，点击可随时展开检查是否跑偏或复读。 */
export default function RequirementThinkingOutput({
  thinking,
  running = false
}: {
  thinking?: RequirementThinkingState
  running?: boolean
}): ReactElement | null {
  const hasThinking = Boolean(thinking?.thinkingText)
  const hasOutput = Boolean(thinking?.outputText)
  const activeStage = running && thinking && thinking.stage !== 'done' ? thinking.stage : 'done'
  const activelyStreaming = activeStage !== 'done'
  // 生成进行中（思考与正式输出）默认展开便于实时观察，输出结束落盘后自动收起，之后仍允许手动展开。
  const [expanded, setExpanded] = useState(activelyStreaming)
  const [phraseIndex, setPhraseIndex] = useState(0)
  const [copying, setCopying] = useState(false)
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const stickToBottomRef = useRef(true)
  const bodyId = useId()

  // 运行结束或落盘完成时自动收起；期间从思考切换到正式输出保持当前展开状态不打断用户。
  useEffect(() => {
    setExpanded(activelyStreaming)
  }, [activelyStreaming])

  // 思考中 / 正式输出中按各自文案列表轮播，阶段切换归零，结束后清理定时器。
  useEffect(() => {
    setPhraseIndex(0)
    if (!activelyStreaming) return
    const phrases = activeStage === 'thinking' ? THINKING_STATUS_PHRASES : DRAFTING_STATUS_PHRASES
    const timer = setInterval(() => {
      setPhraseIndex((current) => (current + 1) % phrases.length)
    }, PHRASE_ROTATE_INTERVAL_MS)
    return () => clearInterval(timer)
  }, [activelyStreaming, activeStage])

  // 展开状态下有新文本流入时自动贴底滚动；用户主动上滚回看时暂停跟随。
  useEffect(() => {
    if (!expanded || !stickToBottomRef.current) return
    const el = bodyRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [expanded, thinking?.thinkingText, thinking?.outputText])

  if (!hasThinking && !hasOutput) return null

  /** 记录用户是否停留在底部附近，避免手动翻看过程文本时被强行拉回底部。 */
  const handleScroll = (): void => {
    const el = bodyRef.current
    if (!el) return
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 28
  }

  /** 复制当前内存中的思考过程与正式输出内容，失败时给出明确提示。 */
  const copyProcess = async (): Promise<void> => {
    setCopying(true)
    try {
      const clipboard = window.devAgentStudio?.clipboard
      if (!clipboard) throw new Error('剪贴板不可用')
      const sections: string[] = []
      if (thinking?.thinkingText) sections.push(`【思考过程】\n${thinking.thinkingText}`)
      if (thinking?.outputText) sections.push(`【正式输出】\n${thinking.outputText}`)
      await clipboard.writeText(sections.join('\n\n'))
      message.success('过程内容已复制')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '复制失败，请重试')
    } finally {
      setCopying(false)
    }
  }

  const phrases = activeStage === 'thinking' ? THINKING_STATUS_PHRASES : DRAFTING_STATUS_PHRASES
  const activePhrase = phrases[phraseIndex % phrases.length]
  const titleLabel = activeStage === 'thinking'
    ? '思考中'
    : activeStage === 'output'
      ? '正在输出正文'
      : '模型过程输出'

  return (
    <div className={cx('technical-planning-output', 'requirement-thinking-output')}>
      <div className={cx('technical-planning-output-header')}>
        <button
          aria-controls={bodyId}
          aria-expanded={expanded}
          className={cx('technical-planning-output-toggle')}
          onClick={() => setExpanded((current) => !current)}
          type="button"
        >
          <span className={cx('requirement-thinking-title')}>
            {activeStage === 'output'
              ? <EditOutlined aria-hidden="true" />
              : <BulbOutlined aria-hidden="true" />}
            {titleLabel}
          </span>
          {activelyStreaming ? (
            <span
              className={cx('requirement-thinking-phrase')}
              key={`${activeStage}-${phraseIndex}`}
            >
              <span className={cx('requirement-thinking-dots')} aria-hidden="true">
                <i />
                <i />
                <i />
              </span>
              <span>{activePhrase}</span>
            </span>
          ) : (
            <span className={cx('requirement-thinking-phrase', 'done')}>输出完成</span>
          )}
        </button>
        <Tooltip title="复制过程内容">
          <Button
            aria-label="复制过程内容"
            disabled={copying}
            icon={<CopyOutlined />}
            onClick={() => { void copyProcess() }}
            size="small"
            type="text"
          />
        </Tooltip>
        <Tooltip title={expanded ? '收起过程内容' : '展开查看思考与正文输出'}>
          <Button
            aria-label={expanded ? '收起过程内容' : '展开查看思考与正文输出'}
            icon={expanded ? <UpOutlined /> : <DownOutlined />}
            onClick={() => setExpanded((current) => !current)}
            size="small"
            type="text"
          />
        </Tooltip>
      </div>
      {expanded ? (
        <div
          className={cx('technical-planning-output-body')}
          id={bodyId}
          onScroll={handleScroll}
          ref={bodyRef}
        >
          {hasThinking ? (
            <div className={cx('requirement-thinking-section')}>
              <div className={cx('requirement-thinking-section-label')}>思考过程</div>
              <pre className={cx('technical-planning-output-text')}>{thinking?.thinkingText}</pre>
            </div>
          ) : null}
          {hasOutput ? (
            <div className={cx('requirement-thinking-section')}>
              <div className={cx('requirement-thinking-section-label')}>正式输出</div>
              <pre className={cx('technical-planning-output-text')}>{thinking?.outputText}</pre>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

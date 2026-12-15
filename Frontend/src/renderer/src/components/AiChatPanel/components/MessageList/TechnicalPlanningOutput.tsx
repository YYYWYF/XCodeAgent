import {
  CheckCircleOutlined, CopyOutlined, DownOutlined, ExclamationCircleOutlined,
  ExpandOutlined, LoadingOutlined, MinusCircleOutlined, UpOutlined
} from '@ant-design/icons'
import { Button, Modal, Tooltip, message } from 'antd'
import { useEffect, useId, useState } from 'react'
import type { ReactElement } from 'react'
import type { TechnicalPlanningStep } from '../../../../typings/workflow'
import { cx } from '../../../../utils'
import './TechnicalPlanningOutput.less'

const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
})

/** 运行结束后不再对未收到完成回执的步骤显示加载动画。 */
function stepIcon(status: TechnicalPlanningStep['status'], running: boolean): ReactElement {
  if (status === 'running') return running ? <LoadingOutlined spin /> : <MinusCircleOutlined />
  if (status === 'failed') return <ExclamationCircleOutlined />
  return <CheckCircleOutlined />
}

/** 生成正文和校验错误分别折叠。只有手动展开时才渲染大段 Markdown。 */
function OutputEntry({ entry, running }: { entry: TechnicalPlanningStep; running: boolean }): ReactElement {
  const [showMarkdown, setShowMarkdown] = useState(false)
  const activity = <>
    <span aria-hidden="true">{stepIcon(entry.status, running)}</span>
    <time dateTime={entry.timestamp}>{timeFormat.format(new Date(entry.timestamp))}</time>
    <span>{entry.text}</span>
  </>
  const activityClass = cx('technical-planning-output-activity', entry.status)
  if (!entry.detail && !entry.markdown) return <div className={activityClass}>{activity}</div>
  return (
    <details onToggle={(event) => setShowMarkdown(event.currentTarget.open)}>
      <summary className={`${activityClass} ${cx('technical-planning-output-entry-toggle')}`}>
        {activity}
        <DownOutlined aria-hidden="true" />
      </summary>
      {entry.detail || showMarkdown ? (
        <pre className={cx('technical-planning-output-text')}>{entry.detail ?? entry.markdown}</pre>
      ) : null}
    </details>
  )
}

/** 保留原过程记录的展开、复制及放大操作，只展示当前轮的技术规划步骤。 */
export default function TechnicalPlanningOutput({ steps: entries = [], running = false }: {
  steps?: TechnicalPlanningStep[]
  running?: boolean
}): ReactElement | null {
  const [expanded, setExpanded] = useState(running)
  const [modalOpen, setModalOpen] = useState(false)
  const [copying, setCopying] = useState(false)
  const bodyId = useId()
  const status = running ? '接收中' : '输出已结束'

  // 结束时仍是原消息内的同一个面板，只收起一次，之后可自由展开查看。
  useEffect(() => {
    setExpanded(running)
  }, [running])

  /** 复制当前实际收到的内容，失败时提供明确反馈。 */
  const copyOutput = async (): Promise<void> => {
    setCopying(true)
    try {
      const clipboard = window.devAgentStudio?.clipboard
      if (!clipboard) throw new Error('剪贴板不可用')
      await clipboard.writeText(entries.map((entry) => {
        const line = `${timeFormat.format(new Date(entry.timestamp))} ${entry.text}`
        return entry.detail ? `${line}\n${entry.detail}` : line
      }).join('\n'))
      message.success('过程记录已复制')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '复制失败，请重试')
    } finally {
      setCopying(false)
    }
  }

  /** 两种查看尺寸共用同一份步骤及其校验错误。 */
  const renderOutput = (): ReactElement => (
    <div className={cx('technical-planning-output-body')} aria-label="技术规划过程记录内容">
      {entries.map((entry) => (
        <OutputEntry key={entry.id} entry={entry} running={running} />
      ))}
      {running && entries.length ? <div className={cx('technical-planning-output-hint')}><LoadingOutlined spin /> 等待新的输出…</div> : null}
    </div>
  )

  // 过程记录只来自当前内存；重新读取历史后没有记录时，不显示空面板或查看入口。
  if (!entries.length) return null

  return (
    <section className={cx('technical-planning-output')}>
      <div className={cx('technical-planning-output-header')}>
        <button type="button" className={cx('technical-planning-output-toggle')}
          aria-expanded={expanded} aria-controls={bodyId} onClick={() => setExpanded(!expanded)}>
          <strong>查看过程记录</strong>
          <span className={cx('technical-planning-output-status', running && 'running')}>{status}</span>
        </button>
        <Tooltip title="复制过程记录"><Button type="text" size="small" aria-label="复制过程记录" icon={<CopyOutlined />}
          loading={copying} onClick={() => void copyOutput()} /></Tooltip>
        <Tooltip title="放大查看"><Button type="text" size="small" aria-label="放大过程记录" icon={<ExpandOutlined />}
          onClick={() => setModalOpen(true)} /></Tooltip>
        <Button type="text" size="small" aria-label={expanded ? '收起过程记录' : '展开过程记录'}
          icon={expanded ? <UpOutlined /> : <DownOutlined />} onClick={() => setExpanded(!expanded)} />
      </div>
      <div id={bodyId} hidden={!expanded}>{renderOutput()}</div>
      <Modal title="技术规划 · 过程记录" open={modalOpen} onCancel={() => setModalOpen(false)} footer={null}
        width="min(1100px, 90vw)" className={cx('technical-planning-output-modal')}>
        {renderOutput()}
      </Modal>
    </section>
  )
}

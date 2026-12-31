import { useEffect, useRef, useState } from 'react'
import type { Dispatch, ReactElement, RefObject, SetStateAction } from 'react'
import { Button, Tooltip } from 'antd'
import { VerticalAlignTopOutlined } from '@ant-design/icons'
import type { MaterialLiveOutput } from '../../service/requirementMaterialLiveOutput'
import type { RequirementFileDraft, RequirementImageDraft } from '../../typings'
import { cx } from '../../utils'
import MaterialLiveOutputDrawer from './MaterialLiveOutputDrawer'
import { extractScreenshotDetails } from './screenshotEvidenceDetails'

/** 为本地截图创建临时预览地址，切换文件或卸载时立即释放。 */
function ImageThumbnail({ file }: { file: File }): ReactElement {
  const [source, setSource] = useState('')
  useEffect(() => {
    const url = URL.createObjectURL(file)
    setSource(url)
    return () => URL.revokeObjectURL(url)
  }, [file])
  return source ? <img className={cx('requirement-material-thumbnail')} src={source} alt={`${file.name} 缩略图`} /> :
    <span className={cx('requirement-material-thumbnail')} aria-label="正在准备缩略图" />
}

/** 渲染材料状态对应的轻量语义矢量图标，继承当前状态色且不依赖 DOM 注入。 */
function MaterialStatusIcon({ variant }: { variant: 'pending' | 'queued' | 'recognizing' | 'recognized' | 'failed' }): ReactElement {
  if (variant === 'recognizing') {
    return (
      <svg className={cx('requirement-material-status-icon', 'requirement-material-status-icon--spin')}
        viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeOpacity="0.25" strokeWidth="1.8" />
        <path d="M13.5 8a5.5 5.5 0 0 0-5.5-5.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      </svg>
    )
  }
  if (variant === 'queued') {
    return (
      <svg className={cx('requirement-material-status-icon')} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeWidth="1.5" />
        <path d="M8 4.8V8l2.2 1.4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    )
  }
  if (variant === 'recognized') {
    return (
      <svg className={cx('requirement-material-status-icon')} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeWidth="1.5" />
        <path d="M5.4 8.1l1.8 1.8 3.5-3.6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    )
  }
  if (variant === 'failed') {
    return (
      <svg className={cx('requirement-material-status-icon')} viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeWidth="1.5" />
        <path d="M6 6l4 4M10 6l-4 4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
      </svg>
    )
  }
  return (
    <svg className={cx('requirement-material-status-icon')} viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8" r="5" stroke="currentColor" strokeWidth="1.5" strokeDasharray="2.5 2.5" />
    </svg>
  )
}

/** 显示新建表单统一材料状态（配语义图标与区分色系），文案不暗示失败项已经参与上下文。 */
export function MaterialStatus({ status, queued = false }: { status: RequirementImageDraft['status']; queued?: boolean }): ReactElement {
  const waiting = status === 'pending' && queued
  const variant = waiting ? 'queued' : status
  const text = status === 'pending' ? waiting ? '等待识别' : '待识别' : status === 'recognizing' ? '识别中' :
    status === 'recognized' ? '识别成功' : '识别失败'
  return <span className={cx('requirement-material-status', `requirement-material-status--${variant}`)}>
    <MaterialStatusIcon variant={variant} />
    <span>{text}</span>
  </span>
}

/**
 * 移除材料按钮：与行内「开始识别」一样是完整按钮（有边框、有底色），仅语义色改为 danger 红。
 * 颜色走 inline style（构建产物里的 less 可能滞后），hover 由组件状态驱动淡红底。
 */
function RemoveMaterialButton({ disabled, onClick }: { disabled?: boolean; onClick: () => void }): ReactElement {
  const [hovered, setHovered] = useState(false)
  const danger = 'var(--modal-danger, var(--wb-danger), #ff4d4f)'
  return <Button
    className={cx('requirement-material-action', 'requirement-material-action--remove')}
    danger size="small" disabled={disabled} onClick={onClick}
    onMouseEnter={() => setHovered(true)}
    onMouseLeave={() => setHovered(false)}
    style={{
      color: disabled ? undefined : danger,
      borderColor: disabled ? undefined : danger,
      borderRadius: 6,
      background: !disabled && hovered
        ? `color-mix(in srgb, ${danger} 12%, transparent)`
        : undefined
    }}>移除</Button>
}

/** 识别耗时在一分钟内使用秒数，超过一分钟时展示为分秒格式。 */
function formatRecognitionElapsed(seconds: number): string {
  if (seconds <= 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}分${seconds % 60}秒`
}

/** 展示进行中的识别阶段和实际耗时，阶段文案变化或重试不会重置计时。 */
function MaterialRecognitionProgress({ message }: { message: string }): ReactElement {
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  useEffect(() => {
    const startedAt = Date.now()
    // 按真实开始时间计算，后台节流后也能在下次刷新时显示准确耗时。
    const updateElapsed = (): void => setElapsedSeconds(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)))
    const timer = setInterval(updateElapsed, 1000)
    return () => clearInterval(timer)
  }, [])
  return <p className={cx('requirement-material-hint', 'requirement-material-recognition-progress')}
    role="status" aria-live="polite" aria-atomic="true">
    <span className={cx('requirement-material-progress-message')}>
      <span className={cx('requirement-material-progress-readable')}>{message}</span>
      <span aria-hidden="true" className={cx('requirement-material-progress-wave')}>
        {Array.from(message).map((character, index) => <span key={index}
          className={cx('requirement-material-progress-character')} style={{ animationDelay: `${index * 0.055}s` }}>
          {character}
        </span>)}
      </span>
    </span>
    <span aria-hidden="true" title={`已识别 ${elapsedSeconds} 秒`}
      className={cx('requirement-material-recognition-time')}>{formatRecognitionElapsed(elapsedSeconds)}</span>
  </p>
}

/** 在展开结果底部提供当前材料的返回入口，不收起结果或影响其他材料。 */
function MaterialResultBackToTop({ targetRef }: { targetRef: RefObject<HTMLDivElement> }): ReactElement {
  /** 滚回本材料的标题操作栏，并尊重系统减少动态效果的设置。 */
  function scrollToStart(): void {
    targetRef.current?.scrollIntoView({
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
      block: 'start', inline: 'nearest'
    })
  }

  return <div className={cx('requirement-material-result-footer')}>
    <Tooltip title="回到本材料开头">
      <Button className={cx('requirement-material-back-to-top')} type="text" size="small" htmlType="button"
        icon={<VerticalAlignTopOutlined />} aria-label="回到本材料开头" onClick={scrollToStart} />
    </Tooltip>
  </div>
}

/** 识别成功后默认保持收起，由用户按需点击展开；离开已识别状态时复位收起。 */
function useRecognitionExpanded(status: RequirementImageDraft['status']): readonly [
  boolean, Dispatch<SetStateAction<boolean>>
] {
  const [expanded, setExpanded] = useState(false)
  useEffect(() => {
    if (status !== 'recognized') setExpanded(false)
  }, [status])
  return [expanded, setExpanded] as const
}

/** 展示单张截图的缩略图、只读参考页面名和按需展开的识别结果。 */
export function MaterialImageRow({ image, disabled, queued = false, progress, liveOutput, onStart, onStop, onRemove }: {
  image: RequirementImageDraft
  disabled?: boolean
  queued?: boolean
  progress?: string
  liveOutput?: MaterialLiveOutput
  onStart: () => void
  onStop: () => void
  onRemove: () => void
}): ReactElement {
  const [expanded, setExpanded] = useRecognitionExpanded(image.status)
  const toolbarRef = useRef<HTMLDivElement>(null)
  const evidence = image.evidence
  const details = evidence ? extractScreenshotDetails(evidence.recognition) : undefined
  return <li className={cx('requirement-material-row')}>
    <div ref={toolbarRef} className={cx('requirement-material-toolbar')}>
      <ImageThumbnail file={image.file} />
      <strong className={cx('requirement-material-name')} title={image.file.name}>{image.file.name}</strong>
      <MaterialStatus status={image.status} queued={queued} />
      {image.status === 'recognizing' ? <Button className={cx('requirement-material-action', 'requirement-material-action--stop')}
        size="small" type="text" onClick={onStop}>停止识别</Button> : null}
      {image.status === 'failed' ? <Button size="small" style={{ borderRadius: 6 }} disabled={disabled} onClick={onStart}>重试识别</Button> : null}
      {image.status === 'recognized' ? <Button size="small" style={{ borderRadius: 6 }} aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}>{expanded ? '收起结果' : '查看识别结果'}</Button> : null}
      <RemoveMaterialButton disabled={disabled} onClick={onRemove} />
    </div>
    {image.status === 'pending' && queued ? <p className={cx('requirement-material-queue-hint')} aria-live="polite">
      已加入识别队列，当前识别结束后会自动开始。
    </p> : null}
    {image.status === 'recognizing' ? <>
      <MaterialRecognitionProgress message={progress || '正在识别…'} />
      <MaterialLiveOutputDrawer liveOutput={liveOutput} />
    </> : null}
    {image.error ? <p className={cx('requirement-material-error')} role="alert">{image.error}</p> : null}
    {expanded && evidence ? <div className={cx('requirement-material-evidence')}>
      {evidence.pageName ? <p><strong>参考页面名：</strong>{evidence.pageName}</p> : null}
      <p><strong>识别到的内容：</strong>{evidence.observations}</p>
      {evidence.visualNotes ? <p><strong>视觉参考：</strong>{evidence.visualNotes}</p> : null}
      {details?.visibleInformation.length ? <p><strong>可见信息项：</strong>{details.visibleInformation.join('、')}</p> : null}
      {details?.visibleControls.length ? <p><strong>可见控件与操作：</strong>{details.visibleControls.join('、')}</p> : null}
      {details?.entities.length ? <p><strong>业务对象：</strong>{details.entities.join('；')}</p> : null}
      {details?.businessFlows.length ? <p><strong>业务流程：</strong>{details.businessFlows.join('；')}</p> : null}
      <MaterialResultBackToTop targetRef={toolbarRef} />
    </div> : null}
  </li>
}

/** 展示文档或 HTML 文件，以及 ZIP 内逐份材料的识别摘要和限制。 */
export function MaterialFileRow({ draft, disabled, queued = false, progress, liveOutput, onStart, onStop, onRemove }: {
  draft: RequirementFileDraft
  disabled?: boolean
  queued?: boolean
  progress?: string
  liveOutput?: MaterialLiveOutput
  onStart: () => void
  onStop: () => void
  onRemove: () => void
}): ReactElement {
  const [expanded, setExpanded] = useRecognitionExpanded(draft.status)
  const toolbarRef = useRef<HTMLDivElement>(null)
  const entries = draft.evidence?.entries ?? []
  return <li className={cx('requirement-material-row')}>
    <div ref={toolbarRef} className={cx('requirement-material-toolbar')}>
      <strong className={cx('requirement-material-name')} title={draft.file.name}>{draft.file.name}</strong>
      <MaterialStatus status={draft.status} queued={queued} />
      {draft.status === 'recognizing' ? <Button className={cx('requirement-material-action', 'requirement-material-action--stop')}
        size="small" type="text" onClick={onStop}>停止识别</Button> : null}
      {draft.status === 'failed' ? <Button size="small" style={{ borderRadius: 6 }} disabled={disabled} onClick={onStart}>重试识别</Button> : null}
      {draft.status === 'recognized' ? <Button size="small" style={{ borderRadius: 6 }} aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}>{expanded ? '收起结果' : '查看识别结果'}</Button> : null}
      <RemoveMaterialButton disabled={disabled} onClick={onRemove} />
    </div>
    {draft.status === 'pending' && queued ? <p className={cx('requirement-material-queue-hint')} aria-live="polite">
      已加入识别队列，当前识别结束后会自动开始。
    </p> : null}
    {draft.status === 'recognizing' ? <>
      <MaterialRecognitionProgress message={progress || '正在识别…'} />
      <MaterialLiveOutputDrawer liveOutput={liveOutput} />
    </> : null}
    {draft.error ? <p className={cx('requirement-material-error')} role="alert">{draft.error}</p> : null}
    {expanded && entries.length ? <div className={cx('requirement-material-evidence')}>
      {entries.map((entry) => <section key={entry.materialId} className={cx('requirement-material-entry')}>
        <strong>{entry.name}</strong>
        <p>{entry.observations}</p>
        {entry.visualNotes ? <p><strong>呈现参考：</strong>{entry.visualNotes}</p> : null}
        {entry.issues.length ? <ul>{entry.issues.map((issue, index) => <li key={`${index}-${issue}`}>{issue}</li>)}</ul> : null}
      </section>)}
      <MaterialResultBackToTop targetRef={toolbarRef} />
    </div> : null}
  </li>
}

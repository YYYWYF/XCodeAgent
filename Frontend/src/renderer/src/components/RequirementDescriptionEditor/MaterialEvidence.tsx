import { useEffect, useState } from 'react'
import type { ReactElement } from 'react'
import { Button, Input } from 'antd'
import type { RequirementFileDraft, RequirementImageDraft } from '../../typings'
import { cx } from '../../utils'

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

/** 显示新建表单统一材料状态，文案不暗示失败项已经参与需求合并。 */
function MaterialStatus({ status }: { status: RequirementImageDraft['status'] }): ReactElement {
  const text = status === 'pending' ? '待识别' : status === 'recognizing' ? '识别中' :
    status === 'recognized' ? '识别成功' : '识别失败'
  return <span className={cx('requirement-material-status', `requirement-material-status--${status}`)}>{text}</span>
}

/** 展示单张截图的缩略图、可编辑页面名和按需展开的识别结果。 */
export function MaterialImageRow({ image, disabled, progress, onUpdate, onStop, onRemove }: {
  image: RequirementImageDraft
  disabled?: boolean
  progress?: string
  onUpdate: (image: RequirementImageDraft) => void
  onStop: () => void
  onRemove: () => void
}): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const evidence = image.evidence
  return <li className={cx('requirement-material-row')}>
    <div className={cx('requirement-material-toolbar')}>
      <ImageThumbnail file={image.file} />
      <strong className={cx('requirement-material-name')} title={image.file.name}>{image.file.name}</strong>
      <MaterialStatus status={image.status} />
      {image.status === 'recognizing' ? <Button size="small" onClick={onStop}>停止识别</Button> : null}
      {image.status === 'failed' ? <Button size="small" disabled={disabled}
        onClick={() => onUpdate({ ...image, status: 'pending', error: undefined })}>重试识别</Button> : null}
      {image.status === 'recognized' ? <Button size="small" aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}>{expanded ? '收起结果' : '查看识别结果'}</Button> : null}
      <Button size="small" disabled={disabled} onClick={onRemove}>移除</Button>
    </div>
    {image.status === 'recognizing' ? <p className={cx('requirement-material-hint')} role="status">{progress || '正在识别…'}</p> : null}
    {image.error ? <p className={cx('requirement-material-error')} role="alert">{image.error}</p> : null}
    {expanded && evidence ? <div className={cx('requirement-material-evidence')}>
      <label><span>参考页面名（可修改）</span><Input value={evidence.pageName} maxLength={100} disabled={disabled}
        onChange={(event) => onUpdate({ ...image, evidence: { ...evidence, pageName: event.target.value } })} /></label>
      <p><strong>识别到的内容：</strong>{evidence.observations}</p>
      {evidence.visualNotes ? <p><strong>视觉参考：</strong>{evidence.visualNotes}</p> : null}
      {evidence.recognition ? <details><summary>查看完整需求候选</summary><pre>{JSON.stringify(evidence.recognition, null, 2)}</pre></details> : null}
    </div> : null}
  </li>
}

/** 展示文档或 HTML 文件，以及 ZIP 内逐份材料的来源和识别限制。 */
export function MaterialFileRow({ draft, disabled, progress, onUpdate, onStop, onRemove }: {
  draft: RequirementFileDraft
  disabled?: boolean
  progress?: string
  onUpdate: (draft: RequirementFileDraft) => void
  onStop: () => void
  onRemove: () => void
}): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const entries = draft.evidence?.entries ?? []
  const zip = draft.file.name.toLowerCase().endsWith('.zip')
  return <li className={cx('requirement-material-row')}>
    <div className={cx('requirement-material-toolbar')}>
      <strong className={cx('requirement-material-name')} title={draft.file.name}>{draft.file.name}</strong>
      <span>{draft.kind === 'document' ? 'PRD 文档' : 'HTML 原型'}</span>
      <MaterialStatus status={draft.status} />
      {draft.status === 'recognizing' ? <Button size="small" onClick={onStop}>停止识别</Button> : null}
      {draft.status === 'failed' ? <Button size="small" disabled={disabled}
        onClick={() => onUpdate({ ...draft, status: 'pending', error: undefined })}>重试识别</Button> : null}
      {draft.status === 'recognized' ? <Button size="small" aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}>{expanded ? '收起结果' : zip ? `查看 ZIP 条目（${entries.length}）` : '查看识别结果'}</Button> : null}
      <Button size="small" disabled={disabled} onClick={onRemove}>移除</Button>
    </div>
    {draft.status === 'recognizing' ? <p className={cx('requirement-material-hint')} role="status">{progress || '正在识别…'}</p> : null}
    {draft.error ? <p className={cx('requirement-material-error')} role="alert">{draft.error}</p> : null}
    {expanded && entries.length ? <div className={cx('requirement-material-evidence')}>
      {entries.map((entry) => <section key={entry.materialId} className={cx('requirement-material-entry')}>
        <strong>{entry.name}</strong>
        <p>{entry.observations}</p>
        {entry.visualNotes ? <p><strong>呈现参考：</strong>{entry.visualNotes}</p> : null}
        {entry.issues.length ? <ul>{entry.issues.map((issue, index) => <li key={`${index}-${issue}`}>{issue}</li>)}</ul> : null}
        {entry.sourceLocations?.length ? <details><summary>查看来源定位</summary><pre>{JSON.stringify(entry.sourceLocations, null, 2)}</pre></details> : null}
      </section>)}
    </div> : null}
  </li>
}

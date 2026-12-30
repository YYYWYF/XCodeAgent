import { FileTextOutlined, Html5Outlined, InfoCircleOutlined, PictureOutlined } from '@ant-design/icons'
import { randomUUID } from '@ag-ui/client'
import { Typography } from 'antd'
import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, ReactElement, ReactNode } from 'react'
import {
  MAX_REQUIREMENT_IMAGES,
  MAX_REQUIREMENT_IMAGE_BYTES,
  REQUIREMENT_IMAGE_ACCEPT,
  requirementImageMediaType
} from '../../service/requirementMaterials'
import {
  MAX_REQUIREMENT_FILES,
  MAX_REQUIREMENT_FILE_BYTES,
  REQUIREMENT_DOCUMENT_ACCEPT,
  REQUIREMENT_HTML_ACCEPT,
  countRequirementFileUnits,
  requirementFileMediaType
} from '../../service/requirementMaterialFiles'
import { inspectRequirementZipFile } from '../../service/requirementMaterialZipCheck'
import { useMaterialDraftRecognition } from '../../service/useMaterialDraftRecognition'
import type { RequirementFileDraft, RequirementImageDraft } from '../../typings'
import { cx } from '../../utils'
import { MaterialFileRow, MaterialImageRow } from './MaterialEvidence'
import MaterialUploadButton from './MaterialUploadButton'
import './MaterialInputs.less'

type Props = {
  id?: string
  value?: RequirementImageDraft[]
  onChange?: (value: RequirementImageDraft[]) => void
  files?: RequirementFileDraft[]
  onFilesChange?: (value: RequirementFileDraft[]) => void
  description?: string
  recognitionContext?: string
  disabled?: boolean
  children?: (uploadActions: ReactNode, materialContent: ReactNode) => ReactNode
}

/** 默认单行省略说明当前任务与排队规则，按需展开完整文案，不改变材料或识别任务。 */
function MaterialRecognitionRules({ recognizing, queuedCount }: { recognizing: boolean; queuedCount: number }): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const current = recognizing ? `当前正在识别${queuedCount ? `，另有 ${queuedCount} 份等待` : ''}。` : ''
  const rules = `${current}识别规则：上传后自动识别或排队（单任务串行，一次多选截图会联合识别）；` +
    '每轮优先处理排队截图，再按列表顺序识别 PRD／HTML。' +
    '识别结果在进入设计阶段时自动加入分析上下文，失败或已停止项不会带入，可手动重试。' +
    `上传上限：UI 截图最多 ${MAX_REQUIREMENT_IMAGES} 张，PRD 与 HTML 合计最多 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目）。`

  return <div className={cx('requirement-material-rules')}>
    <InfoCircleOutlined aria-hidden="true" />
    <Typography.Paragraph key={expanded ? 'expanded' : 'collapsed'}
      className={cx('requirement-material-rules-text')}
      ellipsis={expanded ? false : { rows: 1, expandable: true, symbol: '展开', onExpand: () => setExpanded(true) }}>
      {rules}
      {expanded ? <button className={cx('requirement-material-rules-collapse')} type="button"
        aria-label="收起识别规则" aria-expanded="true" onClick={() => setExpanded(false)}>收起</button> : null}
    </Typography.Paragraph>
  </div>
}

/** 新建表单的三类材料入口与自动识别队列；已识别结果随创建直接带入设计阶段上下文。 */
export default function RequirementMaterialInputs({
  id, value = [], onChange, files = [], onFilesChange, description = '', recognitionContext = '',
  disabled, children
}: Props): ReactElement {
  const imagePicker = useRef<HTMLInputElement>(null)
  const documentPicker = useRef<HTMLInputElement>(null)
  const htmlPicker = useRef<HTMLInputElement>(null)
  const filesRef = useRef(files)
  filesRef.current = files
  const mountedRef = useRef(true)
  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])
  const [selectionError, setSelectionError] = useState('')

  const recognition = useMaterialDraftRecognition({
    images: value, files, context: recognitionContext || description, disabled,
    onImagesChange: (next) => onChange?.(next), onFilesChange: (next) => onFilesChange?.(next)
  })
  const busy = Boolean(disabled)

  /** 追加截图后自动进入识别队列，重复文件不重复上传。 */
  const selectImages = (event: ChangeEvent<HTMLInputElement>): void => {
    const picked = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (busy || !picked.length) return
    const next = [...value]
    const notices = new Set<string>()
    for (const file of picked) {
      if (!requirementImageMediaType(file) || !file.size || file.size > MAX_REQUIREMENT_IMAGE_BYTES) {
        notices.add('截图仅支持不超过 8 MB 的 PNG、JPG 或 JPEG。')
        continue
      }
      if (next.some(({ file: current }) => current.name === file.name && current.size === file.size && current.lastModified === file.lastModified)) continue
      if (next.length >= MAX_REQUIREMENT_IMAGES) { notices.add(`最多添加 ${MAX_REQUIREMENT_IMAGES} 张截图。`); break }
      next.push({ id: randomUUID(), file, status: 'pending' })
    }
    setSelectionError([...notices].join(' '))
    onChange?.(next)
  }

  /** 按所选入口追加文档或原型；ZIP 在加入列表前先本地预检中央目录，拒绝不含目标类型材料的压缩包。 */
  const selectFiles = (event: ChangeEvent<HTMLInputElement>, kind: 'document' | 'html'): void => {
    const picked = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (busy || !picked.length) return

    const hasZip = kind === 'html' && picked.some((file) => file.name.toLowerCase().endsWith('.zip'))
    const commitSelection = async (): Promise<void> => {
      const next = [...filesRef.current]
      const notices = new Set<string>()
      let usedUnits = countRequirementFileUnits(next)
      let added = false
      for (const file of picked) {
        if (!requirementFileMediaType(file, kind) || !file.size || file.size > MAX_REQUIREMENT_FILE_BYTES) {
          notices.add(kind === 'document' ? 'PRD 仅支持不超过 16 MB 的 DOCX 或 MD 文件。' : 'HTML 原型仅支持不超过 16 MB 的 HTML 或 ZIP。')
          continue
        }
        if (next.some((draft) => draft.kind === kind && draft.file.name === file.name &&
          draft.file.size === file.size && draft.file.lastModified === file.lastModified)) continue
        if (next.length >= MAX_REQUIREMENT_FILES || usedUnits >= MAX_REQUIREMENT_FILES) {
          notices.add(`PRD 文档与 HTML 原型合计最多添加 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目）。`)
          break
        }
        let units = 1
        if (kind === 'html' && file.name.toLowerCase().endsWith('.zip')) {
          const check = await inspectRequirementZipFile(file)
          if (!mountedRef.current) return
          if (!check.ok) {
            notices.add(check.message)
            continue
          }
          units = check.recognizedCount
          if (usedUnits + units > MAX_REQUIREMENT_FILES) {
            notices.add(`PRD 文档与 HTML 原型合计最多添加 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目）。`)
            continue
          }
        }
        next.push({ id: randomUUID(), file, kind, status: 'pending' })
        usedUnits += units
        added = true
      }
      if (!mountedRef.current) return
      setSelectionError([...notices].join(' '))
      if (added) onFilesChange?.(next)
    }

    if (!hasZip) {
      // 纯单文件选择保持同步，不引入异步等待。
      const next = [...files]
      const notices = new Set<string>()
      let usedUnits = countRequirementFileUnits(next)
      for (const file of picked) {
        if (!requirementFileMediaType(file, kind) || !file.size || file.size > MAX_REQUIREMENT_FILE_BYTES) {
          notices.add(kind === 'document' ? 'PRD 仅支持不超过 16 MB 的 DOCX 或 MD 文件。' : 'HTML 原型仅支持不超过 16 MB 的 HTML 或 ZIP。')
          continue
        }
        if (next.some((draft) => draft.kind === kind && draft.file.name === file.name &&
          draft.file.size === file.size && draft.file.lastModified === file.lastModified)) continue
        if (next.length >= MAX_REQUIREMENT_FILES || usedUnits >= MAX_REQUIREMENT_FILES) {
          notices.add(`PRD 文档与 HTML 原型合计最多添加 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目）。`)
          break
        }
        next.push({ id: randomUUID(), file, kind, status: 'pending' })
        usedUnits += 1
      }
      setSelectionError([...notices].join(' '))
      onFilesChange?.(next)
      return
    }

    void commitSelection()
  }

  const fileUnitCount = countRequirementFileUnits(files)
  const fileLimitReached = files.length >= MAX_REQUIREMENT_FILES || fileUnitCount >= MAX_REQUIREMENT_FILES
  const fileLimitExceeded = files.length > MAX_REQUIREMENT_FILES || fileUnitCount > MAX_REQUIREMENT_FILES
  const fileLimitError = fileLimitExceeded
    ? `PRD 文档与 HTML 原型合计已达 ${fileUnitCount} 份，超过最多 ${MAX_REQUIREMENT_FILES} 份的上限（含 ZIP 展开条目），请移除部分材料。`
    : ''
  const displayError = fileLimitError
    ? (selectionError && !selectionError.includes(`最多添加 ${MAX_REQUIREMENT_FILES} 份`) ? `${selectionError} ${fileLimitError}` : fileLimitError)
    : selectionError

  const hasMaterials = value.length > 0 || files.length > 0
  const queuedIds = new Set(recognition.queuedIds)
  const recognizing = [...value, ...files].some((item) => item.status === 'recognizing')
  const uploadActions = <div className={cx('requirement-material-actions')}>
    <span className={cx('requirement-material-upload-label')}>添加需求材料</span>
    <div className={cx('requirement-material-toolbar', Boolean(children) && 'requirement-material-toolbar--embedded')}>
      <div className={cx('requirement-material-upload-group')}>
        <MaterialUploadButton className={cx('requirement-material-upload-button--prd')}
        color="var(--modal-info)"
        hoverBorderColor="color-mix(in srgb, var(--modal-info) 48%, var(--modal-border))"
        hoverBackground="color-mix(in srgb, var(--modal-info) 10%, var(--modal-surface))"
        icon={<FileTextOutlined className={cx('requirement-material-upload-icon--prd')} />}
        disabled={busy || fileLimitReached} onClick={() => documentPicker.current?.click()}>PRD 文档</MaterialUploadButton>
        <MaterialUploadButton className={cx('requirement-material-upload-button--html')}
        color="var(--modal-warning, var(--wb-warning))"
        hoverBorderColor="color-mix(in srgb, var(--modal-warning, var(--wb-warning)) 48%, var(--modal-border))"
        hoverBackground="color-mix(in srgb, var(--modal-warning, var(--wb-warning)) 10%, var(--modal-surface))"
        icon={<Html5Outlined className={cx('requirement-material-upload-icon--html')} />}
        disabled={busy || fileLimitReached} onClick={() => htmlPicker.current?.click()}>HTML 原型</MaterialUploadButton>
        <MaterialUploadButton className={cx('requirement-material-upload-button--image')}
        color="var(--modal-success, var(--wb-development-completed))"
        hoverBorderColor="color-mix(in srgb, var(--modal-success, var(--wb-development-completed)) 48%, var(--modal-border))"
        hoverBackground="color-mix(in srgb, var(--modal-success, var(--wb-development-completed)) 10%, var(--modal-surface))"
        icon={<PictureOutlined className={cx('requirement-material-upload-icon--image')} />}
        disabled={busy || value.length >= MAX_REQUIREMENT_IMAGES}
        onClick={() => imagePicker.current?.click()}>UI 截图</MaterialUploadButton>
      </div>
    </div>
  </div>
  const materialContent = !children || hasMaterials || displayError ? <div className={cx('requirement-materials', Boolean(children) && 'requirement-materials--embedded')}>
    {!children ? uploadActions : null}
    {displayError ? <p className={cx('requirement-material-error')} role="alert">{displayError}</p> : null}
    {hasMaterials ? <MaterialRecognitionRules recognizing={recognizing} queuedCount={queuedIds.size} /> : null}
    {hasMaterials ? <ul className={cx('requirement-material-list')}>
      {files.map((draft) => <MaterialFileRow key={draft.id} draft={draft} disabled={busy} queued={queuedIds.has(draft.id)}
        progress={recognition.progress[draft.id]} liveOutput={recognition.liveOutputs[draft.id]}
        onStart={() => recognition.start(draft.id)}
        onStop={() => recognition.stop(draft.id)} onRemove={() => { setSelectionError(''); recognition.removeFile(draft.id) }} />)}
      {value.map((image) => <MaterialImageRow key={image.id} image={image} disabled={busy} queued={queuedIds.has(image.id)}
        progress={recognition.progress[image.id]} liveOutput={recognition.liveOutputs[image.id]}
        onStart={() => recognition.start(image.id)}
        onStop={() => recognition.stop(image.id)} onRemove={() => { setSelectionError(''); recognition.removeImage(image.id) }} />)}
    </ul> : null}
  </div> : null
  return <>
    <input id={id} ref={imagePicker} type="file" accept={REQUIREMENT_IMAGE_ACCEPT} multiple hidden disabled={busy} onChange={selectImages} />
    <input ref={documentPicker} type="file" accept={REQUIREMENT_DOCUMENT_ACCEPT} multiple hidden disabled={busy}
      onChange={(event) => selectFiles(event, 'document')} />
    <input ref={htmlPicker} type="file" accept={REQUIREMENT_HTML_ACCEPT} multiple hidden disabled={busy}
      onChange={(event) => selectFiles(event, 'html')} />
    {children ? children(uploadActions, materialContent) : materialContent}
  </>
}

import { FileTextOutlined, Html5Outlined, PictureOutlined } from '@ant-design/icons'
import { randomUUID } from '@ag-ui/client'
import { Alert, Button, Input, Modal } from 'antd'
import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, ReactElement } from 'react'
import {
  MAX_REQUIREMENT_IMAGES,
  MAX_REQUIREMENT_IMAGE_BYTES,
  REQUIREMENT_IMAGE_ACCEPT,
  requirementImageMediaType
} from '../../service/requirementMaterials'
import {
  MAX_REQUIREMENT_FILE_BYTES,
  REQUIREMENT_DOCUMENT_ACCEPT,
  REQUIREMENT_HTML_ACCEPT,
  mergeRequirementMaterials,
  requirementFileMediaType
} from '../../service/requirementMaterialFiles'
import type { RequirementMaterialMergeResult } from '../../service/requirementMaterialFiles'
import { useMaterialDraftRecognition } from '../../service/useMaterialDraftRecognition'
import type { RequirementFileDraft, RequirementImageDraft } from '../../typings'
import { cx } from '../../utils'
import { MaterialFileRow, MaterialImageRow } from './MaterialEvidence'
import { UiDesignScreenshotReferences, UiDesignScreenshotReferenceBadge } from './ScreenshotReferences'
import './MaterialInputs.less'

export { UiDesignScreenshotReferences, UiDesignScreenshotReferenceBadge }

type Props = {
  id?: string
  value?: RequirementImageDraft[]
  onChange?: (value: RequirementImageDraft[]) => void
  files?: RequirementFileDraft[]
  onFilesChange?: (value: RequirementFileDraft[]) => void
  description?: string
  recognitionContext?: string
  onDescriptionChange?: (value: string) => void
  onMergedChange?: (merged: boolean) => void
  disabled?: boolean
}

/** 新建表单的三类材料入口、自动识别队列和显式需求合并预览。 */
export default function RequirementMaterialInputs({
  id, value = [], onChange, files = [], onFilesChange, description = '', recognitionContext = '',
  onDescriptionChange, onMergedChange, disabled
}: Props): ReactElement {
  const imagePicker = useRef<HTMLInputElement>(null)
  const documentPicker = useRef<HTMLInputElement>(null)
  const htmlPicker = useRef<HTMLInputElement>(null)
  const mergeAbort = useRef<AbortController>()
  const lastMerge = useRef<{ base: string; applied: string }>()
  const [selectionError, setSelectionError] = useState('')
  const [mergeOpen, setMergeOpen] = useState(false)
  const [merging, setMerging] = useState(false)
  const [mergeProgress, setMergeProgress] = useState('')
  const [mergeError, setMergeError] = useState('')
  const [mergeResult, setMergeResult] = useState<RequirementMaterialMergeResult>()
  const [mergeDraft, setMergeDraft] = useState('')
  const [mergeBase, setMergeBase] = useState('')

  /** 任一材料或状态变化都作废旧合并回执，创建前必须重新显式核对。 */
  const invalidateMerge = (): void => { onMergedChange?.(false) }
  const recognition = useMaterialDraftRecognition({
    images: value, files, context: recognitionContext || description, disabled: disabled || merging,
    onImagesChange: (next) => onChange?.(next), onFilesChange: (next) => onFilesChange?.(next),
    onMaterialsChanged: invalidateMerge
  })
  const busy = disabled || merging

  useEffect(() => () => mergeAbort.current?.abort(), [])

  /** 追加截图并交由自动队列识别，重复文件不重复上传。 */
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
    invalidateMerge()
  }

  /** 按所选入口追加分文档或原型，ZIP 的内部类型由后端安全解析确认。 */
  const selectFiles = (event: ChangeEvent<HTMLInputElement>, kind: 'document' | 'html'): void => {
    const picked = Array.from(event.target.files ?? [])
    event.target.value = ''
    if (busy || !picked.length) return
    const next = [...files]
    const notices = new Set<string>()
    for (const file of picked) {
      if (!requirementFileMediaType(file, kind) || !file.size || file.size > MAX_REQUIREMENT_FILE_BYTES) {
        notices.add(kind === 'document' ? 'PRD 仅支持不超过 16 MB 的 DOCX、MD 或 ZIP。' : 'HTML 原型仅支持不超过 16 MB 的 HTML 或 ZIP。')
        continue
      }
      if (next.some((draft) => draft.kind === kind && draft.file.name === file.name &&
          draft.file.size === file.size && draft.file.lastModified === file.lastModified)) continue
      next.push({ id: randomUUID(), file, kind, status: 'pending' })
    }
    setSelectionError([...notices].join(' '))
    onFilesChange?.(next)
    invalidateMerge()
  }

  /** 汇总所有成功条目；联合候选只发送一次，但每张原图名称和摘要仍保留来源。 */
  const recognizedMaterials = (): Parameters<typeof mergeRequirementMaterials>[1] => {
    const jointCandidates = new Set<string>()
    return [
      ...files.flatMap((draft) => draft.status === 'recognized' ? draft.evidence?.entries.map((entry) => ({
        name: entry.name, kind: entry.kind, observations: entry.observations,
        visualNotes: entry.visualNotes, issues: entry.issues
      })) ?? [] : []),
      ...value.flatMap((image) => {
        if (image.status !== 'recognized' || !image.evidence) return []
        const recognition = image.evidence.recognition
        const key = recognition && Object.keys(recognition).length ? JSON.stringify(recognition) : ''
        const duplicate = Boolean(key && jointCandidates.has(key))
        if (key) jointCandidates.add(key)
        return [{
          name: image.file.name, kind: 'image' as const, observations: image.evidence.observations,
          visualNotes: image.evidence.visualNotes,
          ...(recognition && !duplicate ? { recognition } : {})
        }]
      })
    ]
  }

  /** 打开合并预览并请求模型；重复合并未编辑结果时以最初手写需求为基底。 */
  const startMerge = async (): Promise<void> => {
    const materials = recognizedMaterials()
    if (busy || !materials.length || value.some((image) => image.status !== 'recognized') ||
        files.some((file) => file.status !== 'recognized')) return
    const base = lastMerge.current?.applied === description ? lastMerge.current.base : description
    const controller = new AbortController()
    mergeAbort.current = controller
    setMergeBase(base)
    setMergeOpen(true)
    setMerging(true)
    setMergeError('')
    setMergeResult(undefined)
    setMergeDraft('')
    setMergeProgress('正在合并材料与需求描述…')
    onMergedChange?.(false)
    try {
      const result = await mergeRequirementMaterials(base, materials, controller.signal, setMergeProgress)
      if (!controller.signal.aborted) { setMergeResult(result); setMergeDraft(result.description) }
    } catch (reason) {
      if (!controller.signal.aborted) setMergeError(reason instanceof Error ? reason.message : '合并需求失败，请重试。')
    } finally {
      if (mergeAbort.current === controller) { mergeAbort.current = undefined; setMerging(false) }
    }
  }

  /** 只有用户确认预览后才替换需求描述，并记录本次基线避免下次重复堆叠。 */
  const applyMerge = (): void => {
    if (merging || !mergeDraft.trim()) return
    onDescriptionChange?.(mergeDraft)
    onMergedChange?.(true)
    lastMerge.current = { base: mergeBase, applied: mergeDraft }
    setMergeOpen(false)
  }

  /** 取消合并不改变需求文字，也不停止其他独立材料操作。 */
  const cancelMerge = (): void => {
    mergeAbort.current?.abort()
    mergeAbort.current = undefined
    setMerging(false)
    setMergeOpen(false)
  }

  const hasMaterials = value.length > 0 || files.length > 0
  const allRecognized = hasMaterials && value.every((image) => image.status === 'recognized') &&
    files.every((file) => file.status === 'recognized')
  return <div className={cx('requirement-materials')}>
    <input id={id} ref={imagePicker} type="file" accept={REQUIREMENT_IMAGE_ACCEPT} multiple hidden disabled={busy} onChange={selectImages} />
    <input ref={documentPicker} type="file" accept={REQUIREMENT_DOCUMENT_ACCEPT} multiple hidden disabled={busy}
      onChange={(event) => selectFiles(event, 'document')} />
    <input ref={htmlPicker} type="file" accept={REQUIREMENT_HTML_ACCEPT} multiple hidden disabled={busy}
      onChange={(event) => selectFiles(event, 'html')} />
    <div className={cx('requirement-material-toolbar')}>
      <Button icon={<FileTextOutlined />} disabled={busy} onClick={() => documentPicker.current?.click()}>PRD 文档</Button>
      <Button icon={<Html5Outlined />} disabled={busy} onClick={() => htmlPicker.current?.click()}>HTML 原型</Button>
      <Button icon={<PictureOutlined />} disabled={busy || value.length >= MAX_REQUIREMENT_IMAGES}
        onClick={() => imagePicker.current?.click()}>UI 截图</Button>
    </div>
    <p className={cx('requirement-material-hint')}>选择后自动识别，材料会发送给已配置的材料模型。创建成功后，原文件副本保存在本地应用工作区。</p>
    {selectionError ? <p className={cx('requirement-material-error')} role="alert">{selectionError}</p> : null}
    {hasMaterials ? <ul className={cx('requirement-material-list')}>
      {files.map((draft) => <MaterialFileRow key={draft.id} draft={draft} disabled={busy}
        progress={recognition.progress[draft.id]} onUpdate={recognition.updateFile}
        onStop={() => recognition.stop(draft.id)} onRemove={() => recognition.removeFile(draft.id)} />)}
      {value.map((image) => <MaterialImageRow key={image.id} image={image} disabled={busy}
        progress={recognition.progress[image.id]} onUpdate={recognition.updateImage}
        onStop={() => recognition.stop(image.id)} onRemove={() => recognition.removeImage(image.id)} />)}
    </ul> : null}
    {hasMaterials ? <div className={cx('requirement-material-merge')}>
      <Button type="primary" disabled={!allRecognized || busy} onClick={() => void startMerge()}>合并到需求描述</Button>
      <span>先预览冲突和待核对问题，确认后再创建；不会自动截断需求。</span>
    </div> : null}
    <Modal title="合并到应用需求描述" open={mergeOpen} onCancel={cancelMerge} onOk={applyMerge}
      okText="应用合并结果" cancelText="取消" okButtonProps={{ disabled: merging || !mergeDraft.trim() }}
      width="min(760px, calc(100vw - 32px))" getContainer={false} maskClosable={false}
      wrapClassName={cx('requirement-material-modal')}>
      {merging ? <p role="status">{mergeProgress}</p> : null}
      {mergeError ? <Alert type="error" showIcon message={mergeError} action={<Button size="small" onClick={() => void startMerge()}>重试</Button>} /> : null}
      {mergeResult ? <>
        {mergeResult.conflicts.length ? <Alert type="warning" showIcon message="发现需要核对的冲突" description={<ul>{mergeResult.conflicts.map((item, index) => <li key={index}>{item}</li>)}</ul>} /> : null}
        {mergeResult.questions.length ? <Alert type="info" showIcon message="待核对问题" description={<ul>{mergeResult.questions.map((item, index) => <li key={index}>{item}</li>)}</ul>} /> : null}
        <Input.TextArea aria-label="合并后的应用需求描述" value={mergeDraft} rows={12}
          onChange={(event) => setMergeDraft(event.target.value)} />
      </> : null}
    </Modal>
  </div>
}

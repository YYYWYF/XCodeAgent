import { FileTextOutlined, Html5Outlined, InfoCircleOutlined, PictureOutlined } from '@ant-design/icons'
import { randomUUID } from '@ag-ui/client'
import { Alert, Button, Typography } from 'antd'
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
  mergeRequirementMaterials,
  requirementFileMediaType
} from '../../service/requirementMaterialFiles'
import { useMaterialDraftRecognition } from '../../service/useMaterialDraftRecognition'
import type { MaterialLiveOutput } from '../../service/requirementMaterialLiveOutput'
import type { RequirementFileDraft, RequirementImageDraft } from '../../typings'
import { cx } from '../../utils'
import { MaterialFileRow, MaterialImageRow } from './MaterialEvidence'
import MaterialLiveOutputDrawer from './MaterialLiveOutputDrawer'
import MaterialUploadButton from './MaterialUploadButton'
import ActionTooltip from './ActionTooltip'
import { extractScreenshotMergeFacts } from './screenshotEvidenceDetails'
import './MaterialInputs.less'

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
  children?: (uploadActions: ReactNode, materialContent: ReactNode) => ReactNode
}

/** 默认单行省略说明当前任务与排队规则，按需展开完整文案，不改变材料或识别任务。 */
function MaterialRecognitionRules({ recognizing, queuedCount }: { recognizing: boolean; queuedCount: number }): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const current = recognizing ? `当前正在识别${queuedCount ? `，另有 ${queuedCount} 份材料等待` : ''}。` : ''
  const rules = `${current}识别规则：同一时间只处理一个识别任务；同批多张截图联合识别，会同时显示“识别中”，并非多个请求并发。` +
    '图片识别时添加 PRD／HTML，或 PRD／HTML 识别时添加图片，点击“开始识别”后都先排队，当前任务结束后自动继续。' +
    '每轮调度优先联合识别已入队截图，再按材料列表顺序逐份处理 PRD／HTML，并非按点击顺序。' +
    '上传不会自动入队，新增材料需要手动开始；已入队项无需重复点击。停止当前任务后仍会继续后续队列；停止或移除联合识别中的任一截图会中断整批。' +
    `上传上限：UI 截图最多 ${MAX_REQUIREMENT_IMAGES} 张，PRD 文档与 HTML 原型合计最多 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目）。`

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

/** 新建表单的三类材料入口、手动识别队列和直接回填的需求合并。 */
export default function RequirementMaterialInputs({
  id, value = [], onChange, files = [], onFilesChange, description = '', recognitionContext = '',
  onDescriptionChange, onMergedChange, disabled, children
}: Props): ReactElement {
  const imagePicker = useRef<HTMLInputElement>(null)
  const documentPicker = useRef<HTMLInputElement>(null)
  const htmlPicker = useRef<HTMLInputElement>(null)
  const mergeAbort = useRef<AbortController>()
  const lastMerge = useRef<{ base: string; applied: string }>()
  const [selectionError, setSelectionError] = useState('')
  const [merging, setMerging] = useState(false)
  const [mergeProgress, setMergeProgress] = useState('')
  const [mergeLiveOutput, setMergeLiveOutput] = useState<MaterialLiveOutput>()
  const [mergeError, setMergeError] = useState('')

  /** 任一材料或状态变化都作废旧合并回执，创建前必须重新显式核对。 */
  const invalidateMerge = (): void => { onMergedChange?.(false) }
  const recognition = useMaterialDraftRecognition({
    images: value, files, context: recognitionContext || description, disabled: disabled || merging,
    onImagesChange: (next) => onChange?.(next), onFilesChange: (next) => onFilesChange?.(next),
    onMaterialsChanged: invalidateMerge
  })
  const busy = disabled || merging

  useEffect(() => () => mergeAbort.current?.abort(), [])

  /** 追加截图并等待用户显式开始，重复文件不重复上传。 */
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
    let usedUnits = countRequirementFileUnits(next)
    for (const file of picked) {
      if (!requirementFileMediaType(file, kind) || !file.size || file.size > MAX_REQUIREMENT_FILE_BYTES) {
        notices.add(kind === 'document' ? 'PRD 仅支持不超过 16 MB 的 DOCX、MD 或 ZIP。' : 'HTML 原型仅支持不超过 16 MB 的 HTML 或 ZIP。')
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
    invalidateMerge()
  }

  /** 仅提取已核实的事实级条目（剔除推断并去重限长），在合并需求时保留 HTML 交互触发等关键细节。 */
  const extractMaterialFacts = (locations?: Array<Record<string, unknown>>): string[] => {
    const seen = new Set<string>()
    const facts: string[] = []
    for (const item of locations ?? []) {
      if (item.certainty !== 'fact' || typeof item.text !== 'string') continue
      const text = item.text.trim().slice(0, 4000)
      if (!text || seen.has(text)) continue
      seen.add(text)
      facts.push(text)
      if (facts.length >= 120) break
    }
    return facts
  }

  /** 汇总所有成功条目的摘要、高确定性事实和呈现参考；完整截图候选由创建流程单独保存。 */
  const recognizedMaterials = (): Parameters<typeof mergeRequirementMaterials>[1] => [
    ...files.flatMap((draft) => draft.status === 'recognized' ? draft.evidence?.entries.map((entry) => {
      const facts = extractMaterialFacts(entry.sourceLocations)
      return {
        name: entry.name, kind: entry.kind, observations: entry.observations,
        visualNotes: entry.visualNotes, issues: entry.issues,
        ...(facts.length ? { facts } : {})
      }
    }) ?? [] : []),
    ...value.flatMap((image) => {
      if (image.status !== 'recognized' || !image.evidence) return []
      const facts = extractScreenshotMergeFacts(image.evidence.recognition)
      return [{
        name: image.file.name, kind: 'image' as const, observations: image.evidence.observations,
        visualNotes: image.evidence.visualNotes,
        ...(facts.length ? { facts } : {})
      }]
    })
  ]

  const fileUnitCount = countRequirementFileUnits(files)
  const fileLimitReached = files.length >= MAX_REQUIREMENT_FILES || fileUnitCount >= MAX_REQUIREMENT_FILES
  const fileLimitExceeded = files.length > MAX_REQUIREMENT_FILES || fileUnitCount > MAX_REQUIREMENT_FILES
  const fileLimitError = fileLimitExceeded
    ? `PRD 文档与 HTML 原型合计已达 ${fileUnitCount} 份，超过最多 ${MAX_REQUIREMENT_FILES} 份的上限（含 ZIP 展开条目），请移除部分材料。`
    : ''
  const displayError = fileLimitError
    ? (selectionError && !selectionError.includes(`最多添加 ${MAX_REQUIREMENT_FILES} 份`) ? `${selectionError} ${fileLimitError}` : fileLimitError)
    : selectionError

  /** 不打开预览弹窗；合并成功后直接更新原需求输入框，并避免未编辑时重复叠加。 */
  const startMerge = async (): Promise<void> => {
    const materials = recognizedMaterials()
    if (busy || fileLimitExceeded || !materials.length || value.some((image) => image.status !== 'recognized') ||
      files.some((file) => file.status !== 'recognized')) return
    const base = lastMerge.current?.applied === description ? lastMerge.current.base : description
    const controller = new AbortController()
    mergeAbort.current = controller
    setMerging(true)
    setMergeError('')
    setMergeProgress('正在将材料整理为连贯的需求描述…')
    setMergeLiveOutput(undefined)
    onMergedChange?.(false)
    try {
      const result = await mergeRequirementMaterials(base, materials, controller.signal, (message, liveOutput) => {
        setMergeProgress(message)
        if (liveOutput) setMergeLiveOutput(liveOutput)
      })
      if (!controller.signal.aborted) {
        onDescriptionChange?.(result.description)
        onMergedChange?.(true)
        lastMerge.current = { base, applied: result.description }
      }
    } catch (reason) {
      if (!controller.signal.aborted) setMergeError(reason instanceof Error ? reason.message : '合并需求失败，请重试。')
    } finally {
      if (mergeAbort.current === controller) { mergeAbort.current = undefined; setMerging(false); setMergeLiveOutput(undefined) }
    }
  }

  /** 取消在途汇总不改变需求文字，也不停止其他独立材料操作。 */
  const cancelMerge = (): void => {
    mergeAbort.current?.abort()
    mergeAbort.current = undefined
    setMerging(false)
    setMergeLiveOutput(undefined)
  }

  const hasMaterials = value.length > 0 || files.length > 0
  const queuedIds = new Set(recognition.queuedIds)
  const pendingCount = [...value, ...files].filter((item) => item.status === 'pending' && !queuedIds.has(item.id)).length
  const recognizing = [...value, ...files].some((item) => item.status === 'recognizing')
  const startDisabled = busy || pendingCount === 0
  const startHint = pendingCount > 0 ? recognizing ? '将未开始的材料加入队列，当前识别结束后会自动继续。' :
    '开始识别当前待识别材料；同批截图联合识别，其他材料串行处理。' :
    queuedIds.size > 0 ? '材料已加入队列，当前识别结束后会自动开始，无需重复点击。' :
    recognizing ? '当前材料正在识别，可继续上传其他材料，再点击开始识别加入队列。' : '请先添加待识别材料。'
  const allRecognized = hasMaterials && value.every((image) => image.status === 'recognized') &&
    files.every((file) => file.status === 'recognized')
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
    <Button className={cx('requirement-material-start')} type="primary"
      style={startDisabled ? undefined : {
        color: 'var(--modal-accent)',
        background: 'color-mix(in srgb, var(--modal-accent) 14%, var(--modal-surface))',
        boxShadow: 'none',
        textShadow: 'none'
      }}
      title={startHint} disabled={startDisabled} onClick={() => recognition.start()}>
      {`开始识别（${pendingCount}）`}
    </Button>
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
    {hasMaterials ? <>
      <div className={cx('requirement-material-merge')}>
        <Button type="primary" icon={<ActionTooltip title="由模型整理为连贯需求并直接回填，可继续编辑；不在此做冲突或合理性评审。">
          <InfoCircleOutlined aria-hidden="true" />
        </ActionTooltip>} disabled={!allRecognized || fileLimitExceeded || busy} style={{ borderRadius: 6 }}
          onClick={() => void startMerge()}>材料合并</Button>
        {merging ? <span className={cx('requirement-material-merge-progress')} role="status">{mergeProgress}</span> : null}
        {merging ? <Button type="text" size="small" onClick={cancelMerge}>取消</Button> : null}
      </div>
      {merging ? <MaterialLiveOutputDrawer liveOutput={mergeLiveOutput} compact /> : null}
      {mergeError ? <Alert className={cx('requirement-material-merge-error')} type="error" showIcon
        message={mergeError} action={<Button size="small" onClick={() => void startMerge()}>重试</Button>} /> : null}
    </> : null}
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

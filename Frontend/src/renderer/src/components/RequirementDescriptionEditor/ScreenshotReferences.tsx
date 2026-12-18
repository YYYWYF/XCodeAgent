import { PictureOutlined } from '@ant-design/icons'
import { Alert, Button, Checkbox, Modal, Radio, Select, Spin } from 'antd'
import { useContext, useEffect, useState } from 'react'
import type { ReactElement } from 'react'
import { RequirementMaterialReferencesContext } from '../../service/requirementMaterials'
import type { RequirementMaterialBinding, RequirementMaterialReference } from '../../service/requirementMaterials'
import { cx } from '../../utils'
import './ScreenshotReferences.less'

type ReferencePage = {
  pageId: string
  name: string
  path?: string
  currentMaterialIds?: string[]
}

type BindingDraft = {
  mode?: 'images' | 'none'
  materialIds: string[]
  primaryMaterialId?: string
}

/** 从服务端绑定生成本页编辑草稿；未选择保持空态，不擅自采用推荐图片。 */
function pageBindingDraft(binding?: RequirementMaterialBinding): BindingDraft {
  return binding?.mode === 'images' || binding?.mode === 'none' ? {
    mode: binding.mode, materialIds: [...binding.materialIds], primaryMaterialId: binding.primaryMaterialId
  } : { materialIds: [] }
}

/** 比较草稿和已保存绑定，避免把未保存选择标成已经生效。 */
function bindingDirty(pageId: string, draft: BindingDraft, binding?: RequirementMaterialBinding): boolean {
  if (!draft.mode) return false
  return JSON.stringify({ pageId, ...draft }) !== JSON.stringify(binding ?? null)
}

/** 惰性读取一张工作区原图，关闭、切换材料或审阅门时取消请求。 */
function useScreenshotSource(reference: RequirementMaterialReference, enabled: boolean): {
  source?: string
  error?: string
  retry: () => void
} {
  const controller = useContext(RequirementMaterialReferencesContext)
  const [attempt, setAttempt] = useState(0)
  const [preview, setPreview] = useState<{ source?: string; error?: string }>({})
  const readImage = controller?.readImage
  useEffect(() => {
    const abort = new AbortController()
    setPreview({})
    if (!enabled || reference.kind !== 'image' || typeof reference.imageIndex !== 'number') return () => abort.abort()
    if (!readImage || !controller.current) {
      setPreview({ error: '当前审阅卡不能读取截图，请返回最新 UI 设计稿查看材料。' })
      return () => abort.abort()
    }
    void readImage(reference.imageIndex, abort.signal).then((source) => {
      if (!abort.signal.aborted) setPreview({ source })
    }).catch((reason: unknown) => {
      if (!abort.signal.aborted) setPreview({ error: reason instanceof Error ? reason.message : '截图读取失败，请重试。' })
    })
    return () => abort.abort()
  }, [enabled, readImage, controller?.current, reference.kind, reference.imageIndex, attempt])
  return { ...preview, retry: () => setAttempt((value) => value + 1) }
}

/** 设计参考列表显示可点击缩略图；读取失败不影响其他图片的选择。 */
function ScreenshotThumbnail({ reference, onOpen }: {
  reference: RequirementMaterialReference
  onOpen: () => void
}): ReactElement {
  const preview = useScreenshotSource(reference, true)
  return <button type="button" className={cx('ui-design-material-thumbnail')} onClick={onOpen}
    title={preview.error ? `${preview.error} 点击重试查看。` : `查看原图 · ${reference.name}`}>
    {preview.source ? <img src={preview.source} alt={`${reference.name} 缩略图`} /> :
      preview.error ? <PictureOutlined /> : <Spin size="small" />}
    <span>查看原图</span>
  </button>
}

/** 放大查看原图及识别结果，不触发生成，也不代表图片已经用于当前稿。 */
function ScreenshotMaterialViewer({ reference, onClose }: {
  reference: RequirementMaterialReference
  onClose: () => void
}): ReactElement {
  const preview = useScreenshotSource(reference, true)
  return <Modal open title={`需求材料 · ${reference.name}`} footer={null} onCancel={onClose}
    width="min(960px, calc(100vw - 32px))" getContainer={false} wrapClassName={cx('screenshot-material-modal')}>
    <div className={cx('screenshot-material-preview')}>
      {preview.source ? <img src={preview.source} alt={`${reference.name} 原图`} /> : preview.error ?
        <Alert type="error" showIcon message={preview.error} action={<Button size="small" onClick={preview.retry}>重新读取</Button>} /> :
        <div role="status"><Spin size="small" /> 正在读取本地原图…</div>}
    </div>
    <section className={cx('screenshot-material-summary')}>
      <strong>截图内容提取结果</strong><p>{reference.observations}</p>
      <strong>识别出的视觉参考</strong><p>{reference.visualNotes || '未识别到视觉摘要，仍可查看原图。'}</p>
      <p>查看图片不会生成设计稿；图片只提供视觉依据，不改变已确认的功能和规则。</p>
    </section>
  </Modal>
}

/** 当前稿来源只读展示，和下方下次生成选择严格分开。 */
function CurrentDesignSources({ page, references }: {
  page?: ReferencePage
  references: RequirementMaterialReference[]
}): ReactElement {
  const ids = page?.currentMaterialIds ?? []
  const names = ids.map((id) => references.find((reference) => reference.materialId === id)?.name ?? id)
  return <p className={cx('ui-design-material-current')}>
    <strong>当前稿使用的参考：</strong>{names.length ? names.join('、') : '未使用或未记录图片参考'}
  </p>
}

/** 按页面编辑多图引用和主要参考，只有点击保存才通过 AG-UI 写入工作区。 */
export function UiDesignScreenshotReferences({ pages, disabled }: {
  pages: ReferencePage[]
  disabled?: boolean
}): ReactElement | null {
  const controller = useContext(RequirementMaterialReferencesContext)
  const [expanded, setExpanded] = useState(false)
  const [selectedPageId, setSelectedPageId] = useState('')
  const [draft, setDraft] = useState<BindingDraft>({ materialIds: [] })
  const [viewingIndex, setViewingIndex] = useState<number>()
  const pageId = pages.some((page) => page.pageId === selectedPageId) ? selectedPageId : pages[0]?.pageId ?? ''
  const page = pages.find((item) => item.pageId === pageId)
  const binding = controller?.pageBindings?.find((item) => item.pageId === pageId)
  const bindingKey = JSON.stringify(binding)

  useEffect(() => { setDraft(pageBindingDraft(binding)) }, [pageId, bindingKey])
  if (!controller) return null
  const { current, loading, savingPageId, error, retry, setBinding } = controller
  const references = controller.references?.filter((reference) => reference.kind === 'image' && typeof reference.imageIndex === 'number')
  if (!current || (!references?.length && !loading && !error)) return null
  const awaiting = loading || savingPageId !== undefined
  const editable = !disabled && !awaiting
  const dirty = bindingDirty(pageId, draft, binding)
  const viewing = references?.find((reference) => reference.imageIndex === viewingIndex)
  const nextLabel = !binding ? '未选择' : binding.mode === 'none' ? '不使用图片' :
    binding.mode === 'materials' ? '已选择 HTML 原型' : `已选择 ${binding.materialIds.length} 张图片`

  /** 切换引用方式只更新本地草稿，不自动保存或启动生成。 */
  const changeMode = (mode: 'images' | 'none'): void => {
    setDraft(mode === 'none' ? { mode, materialIds: [] } : { mode, materialIds: [] })
  }

  /** 切换单张图片，并始终保证主要参考位于已选列表内。 */
  const toggleMaterial = (materialId: string, checked: boolean): void => {
    const materialIds = checked ? [...draft.materialIds, materialId] : draft.materialIds.filter((id) => id !== materialId)
    const primaryMaterialId = materialIds.includes(draft.primaryMaterialId ?? '') ? draft.primaryMaterialId : materialIds[0]
    setDraft({ mode: 'images', materialIds, primaryMaterialId })
  }

  /** 显式保存稳定页面 ID 和材料 ID，不提交图片内容、不推进规划。 */
  const save = (): void => {
    if (!editable || !pageId || !draft.mode || (draft.mode === 'images' && !draft.materialIds.length)) return
    setBinding({ pageId, mode: draft.mode, materialIds: draft.materialIds,
      ...(draft.mode === 'images' ? { primaryMaterialId: draft.primaryMaterialId ?? draft.materialIds[0] } : {}) })
  }

  return <section className={cx('ui-design-materials')} aria-label="页面设计图片参考">
    <div className={cx('ui-design-material-toolbar')}>
      <Button size="small" icon={<PictureOutlined />} aria-expanded={expanded} onClick={() => setExpanded((value) => !value)}>
        设计参考{references?.length ? ` · ${references.length} 张图片` : ''}
      </Button>
      {loading ? <span role="status">正在读取…</span> : null}
      {savingPageId !== undefined ? <span role="status">正在保存…</span> : null}
      {!awaiting ? <span>保存后仅在下次生成或换一换时生效，选模板不使用截图</span> : null}
    </div>
    {error ? <div className={cx('ui-design-material-toolbar')}><span className={cx('ui-design-material-error')} role="alert">{error}</span>
      <Button size="small" disabled={awaiting} onClick={retry}>重新读取</Button></div> : null}
    {expanded && pages.length ? <div className={cx('ui-design-material-editor')}>
      <div className={cx('ui-design-material-toolbar')}>
        <span>选择页面</span>
        <Select size="small" value={pageId} disabled={awaiting} onChange={setSelectedPageId}
          options={pages.map((item) => ({ value: item.pageId, label: item.path ? `${item.name} · ${item.path}` : item.name }))} />
        <span>下次生成：{nextLabel}{dirty ? '（有未保存修改）' : ''}</span>
      </div>
      <CurrentDesignSources page={page} references={references ?? []} />
      <Radio.Group value={draft.mode} disabled={!editable} onChange={(event) => changeMode(event.target.value as 'images' | 'none')}>
        <Radio value="images">引用图片</Radio><Radio value="none">不使用图片</Radio>
      </Radio.Group>
      {draft.mode === 'images' ? <>
        <ul className={cx('ui-design-material-list')}>
          {references?.map((reference) => {
            const checked = draft.materialIds.includes(reference.materialId)
            return <li key={reference.materialId}>
              <div className={cx('ui-design-material-choice')}>
                <ScreenshotThumbnail reference={reference} onOpen={() => {
                  if (typeof reference.imageIndex === 'number') setViewingIndex(reference.imageIndex)
                }} />
                <div><Checkbox checked={checked} disabled={!editable}
                  onChange={(event) => toggleMaterial(reference.materialId, event.target.checked)}>{reference.name}</Checkbox>
                  <p>{reference.visualNotes || reference.observations}</p>
                  <Radio checked={checked && draft.primaryMaterialId === reference.materialId}
                    disabled={!editable || !checked} onChange={() => setDraft({ ...draft, primaryMaterialId: reference.materialId })}>主要参考</Radio>
                </div>
              </div>
            </li>
          })}
        </ul>
        {!draft.materialIds.length ? <p className={cx('ui-design-material-error')}>请至少选择一张图片，或改为“不使用图片”。</p> : null}
      </> : null}
      <div className={cx('ui-design-material-toolbar')}>
        <Button type="primary" size="small" disabled={!editable || !draft.mode || !dirty ||
          (draft.mode === 'images' && !draft.materialIds.length)} onClick={save}>保存本页参考</Button>
        <span>{dirty ? '修改尚未保存。' : binding ? '参考已保存，重新生成后生效。' : '请选择引用图片或不使用图片。'}</span>
      </div>
    </div> : null}
    {viewing ? <ScreenshotMaterialViewer reference={viewing} onClose={() => setViewingIndex(undefined)} /> : null}
  </section>
}

/** 页面行展示下次生成选择，并提供主要参考原图入口，不冒充当前稿来源。 */
export function UiDesignScreenshotReferenceBadge({ pageId }: { pageId: string }): ReactElement | null {
  const controller = useContext(RequirementMaterialReferencesContext)
  const [viewingIndex, setViewingIndex] = useState<number>()
  const references = controller?.references?.filter((reference) => reference.kind === 'image' && typeof reference.imageIndex === 'number')
  if (!controller?.current || !references?.length) return null
  const binding = controller.pageBindings?.find((item) => item.pageId === pageId)
  if (binding?.mode === 'materials') return null
  const primary = binding?.mode === 'images' ? references.find((reference) =>
    reference.materialId === binding.primaryMaterialId) : undefined
  const label = !binding ? '未选择参考' : binding.mode === 'none' ? '不使用图片' : `截图参考 ${binding.materialIds.length}`
  return <span className={cx('ui-design-material-page-reference')}>
    <span className={cx('ui-design-material-badge')} title="这是下次生成的参考设置，不表示当前稿已经使用。">
      <PictureOutlined /> {label}
    </span>
    {primary ? <button type="button" className={cx('ui-design-material-view-link')}
      onClick={() => { if (typeof primary.imageIndex === 'number') setViewingIndex(primary.imageIndex) }}>查看原图</button> : null}
    {primary && viewingIndex === primary.imageIndex ?
      <ScreenshotMaterialViewer reference={primary} onClose={() => setViewingIndex(undefined)} /> : null}
  </span>
}

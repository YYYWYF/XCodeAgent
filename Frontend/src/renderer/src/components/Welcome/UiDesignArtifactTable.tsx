import { DownOutlined, EyeOutlined, LayoutOutlined, LoadingOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { Button, Select, Table, Tooltip, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useContext, useEffect, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type { UiDesignIterationOrigin } from '../../typings'
import { cx } from '../../utils'
import { designOriginKind, designOriginLabel, designOriginTone, uiDesignPendingLabel } from '../../service/iterationOrigin'
import {
  MAX_REQUIREMENT_IMAGE_BYTES, REQUIREMENT_IMAGE_ACCEPT, RequirementMaterialReferencesContext, requirementImageMediaType
} from '../../service/requirementMaterials'
import { DesignArtifactMaterialsContext } from '../AiChatPanel/components/DesignArtifactWorkspace/designArtifactMaterials'
import IterationBadge from '../IterationBadge'
import { UiDesignScreenshotReferenceBadge } from '../RequirementDescriptionEditor/ScreenshotReferences'
import './UiDesignArtifactTable.less'

const { Text } = Typography

type PageDesign = {
  pageId?: string
  name?: string
  code?: string
  status?: string
  template_id?: string
  screenshot_material_ids?: string[]
  change_status?: 'added' | 'modified' | 'unchanged' | 'deleted'
}

type TemplateOption = { manifest: { id: string; name: string } }
type MaterialReference = { materialId: string; name: string }
type DesignMode = 'default' | 'template' | 'reference'

type Props = {
  pages: PageDesign[]
  templates: TemplateOption[]
  /** 当前工作区内逐页模板草稿，选择弹窗只更新这里，不直接生成。 */
  templateDraftIds: Record<string, string>
  activePageId?: string
  disabled?: boolean
  /** 正式进入计划阶段仅查看当前稿来源，不显示任何生成或材料编辑控件。 */
  readOnly?: boolean
  actingPageIds: string[]
  adjustingPageId?: string
  generationSlotsFull: boolean
  savingScreenshotBinding: boolean
  /** 后端正在分析上传截图与各页面的默认参考关系，完成前暂锁表格选择与生成并给出加载态。 */
  matchingDefaultScreenshots?: boolean
  stoppingPageIds: string[]
  iterationOrigins?: Record<string, UiDesignIterationOrigin>
  references?: MaterialReference[]
  onView: (pageId: string) => void
  onSelectTemplate: (pageId: string) => void
  /** 使用已选模板生成，不再由模板弹窗直接发起。 */
  onGenerateTemplate: (pageId: string, templateId: string) => void
  onRegenerate: (pageId: string) => void
  /** 计划入口的已跳过页面通过原 AG-UI 审阅门恢复，不在本地直接解锁。 */
  onRestore?: (pageId: string) => void
  onStop: (pageId: string) => void
}

/** 已删除页面只保留删除记录，不提供查看或生成操作。 */
function isDeleted(page: PageDesign): boolean {
  return page.change_status === 'deleted' || page.status === 'deleted'
}

/** 与现有设计确认一致，仅本轮新增或修改页面允许重新生成。 */
function isActionable(page: PageDesign): boolean {
  return !page.change_status || page.change_status === 'added' || page.change_status === 'modified'
}

/** 使用与当前生成池一致的状态文字，未生成、失败和停止均不冒充已生成。 */
function statusLabel(page: PageDesign, generating: boolean, stopping: boolean,
  origin?: UiDesignIterationOrigin): string {
  if (isDeleted(page)) return '待删除'
  if (stopping) return '正在停止'
  if (generating) return '生成中'
  if (page.status === 'confirmed') return '已生成'
  if (page.status === 'generation_failed') return '生成失败'
  if (page.status === 'cancelled') return '已停止'
  if (page.status === 'skipped') return '已跳过'
  if (page.code || origin?.designedIn) return '待重新生成'
  return uiDesignPendingLabel(origin)
}

/** 优先展示当前参考材料的真实名称；来源清单暂未读取时只显示数量。 */
function referenceLabel(ids: string[], references?: MaterialReference[]): string {
  if (!ids.length) return ''
  const names = ids.map((id) => references?.find((item) => item.materialId === id)?.name || '')
  return names.every(Boolean) ? names.join('、') : `${ids.length} 项参考材料`
}

/** 根据当前稿实际来源判断模式；没有任何模板或材料来源时就是默认生成。 */
function actualDesignMode(page: PageDesign): DesignMode {
  if (page.screenshot_material_ids?.length) return 'reference'
  if (page.template_id) return 'template'
  return 'default'
}

/** 用 Ant Design 表格还原本地原型的五列设计清单，保留当前页面的真实操作。 */
export default function UiDesignArtifactTable({
  pages, templates, templateDraftIds, activePageId, disabled = false, readOnly = false, actingPageIds, adjustingPageId,
  generationSlotsFull, savingScreenshotBinding, matchingDefaultScreenshots = false, stoppingPageIds, iterationOrigins, references,
  onView, onSelectTemplate, onGenerateTemplate, onRegenerate, onRestore, onStop
}: Props): ReactElement {
  const { materials, loading: materialsLoading, refresh } = useContext(DesignArtifactMaterialsContext)
  const materialController = useContext(RequirementMaterialReferencesContext)
  const [modeDrafts, setModeDrafts] = useState<Record<string, DesignMode>>({})
  const [fileDrafts, setFileDrafts] = useState<Record<string, File>>({})
  const [referenceDrafts, setReferenceDrafts] = useState<Record<string, string>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [uploadingPageId, setUploadingPageId] = useState<string>()
  const uploadPending = useRef(false)
  const mounted = useRef(true)
  const editable = useRef(false)
  editable.current = !disabled && !readOnly && Boolean(materialController?.current)
  // 默认截图匹配与随后的页面绑定读取合并为同步中状态，防止用户操作瞬间被自动绑定覆盖。
  const syncingReferences = Boolean(!readOnly && (matchingDefaultScreenshots || materialController?.loading))
  const busy = savingScreenshotBinding || syncingReferences || Boolean(materialController?.savingPageId || uploadingPageId)
  const referenceMaterials = [...new Map([...materials.filter((material) => material.kind === 'image' || material.kind === 'html'),
    ...(materialController?.references || [])].map((material) => [material.materialId, material])).values()]
  const sourceReferences = [...referenceMaterials, ...(references || [])]

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  /** 当前页面的下次生成绑定只来自共享审阅门，不使用当前稿来源冒充新选择。 */
  const bindingFor = (pageId: string) => materialController?.pageBindings?.find((binding) => binding.pageId === pageId)

  /** 只读时以已生成稿来源为准；未生成页面才允许显示已保存绑定。 */
  const sourceIds = (page: PageDesign): string[] => page.screenshot_material_ids?.length
    ? page.screenshot_material_ids : page.code || page.template_id ? [] : bindingFor(page.pageId || '')?.materialIds || []

  /** 行内草稿优先；只读阶段忽略所有下次生成草稿和已有稿之外的绑定。 */
  const modeFor = (page: PageDesign): DesignMode => {
    const pageId = page.pageId || ''
    if (readOnly) return sourceIds(page).length ? 'reference' : page.template_id ? 'template' : 'default'
    if (modeDrafts[pageId]) return modeDrafts[pageId]
    const binding = bindingFor(pageId)
    if (binding?.mode === 'images' || binding?.mode === 'materials') return 'reference'
    if (binding?.mode === 'none') return 'default'
    return actualDesignMode(page)
  }

  /** 默认模式清除本页参考绑定；模板和参考模式只更新草稿，不自动识别或生成。 */
  const changeMode = (page: PageDesign, mode: DesignMode): void => {
    const pageId = page.pageId
    if (!pageId || readOnly || disabled || busy) return
    setModeDrafts((current) => ({ ...current, [pageId]: mode }))
    if (mode !== 'default') return
    setFileDrafts((current) => { const next = { ...current }; delete next[pageId]; return next })
    setReferenceDrafts((current) => { const next = { ...current }; delete next[pageId]; return next })
    setErrors((current) => ({ ...current, [pageId]: '' }))
    if (materialController?.current && bindingFor(pageId) && bindingFor(pageId)?.mode !== 'none') {
      materialController.setBinding({ pageId, mode: 'none', materialIds: [] })
    }
  }

  /** 选择已落盘材料只保存绑定，图片复用已有识别结果，HTML 使用独立单项合同。 */
  const changeReference = (pageId: string, materialId: string): void => {
    const material = referenceMaterials.find((item) => item.materialId === materialId)
    if (readOnly || disabled || busy || !materialController?.current || !material) return
    setFileDrafts((current) => { const next = { ...current }; delete next[pageId]; return next })
    setReferenceDrafts((current) => ({ ...current, [pageId]: materialId }))
    setErrors((current) => ({ ...current, [pageId]: '' }))
    materialController.setBinding({ pageId, mode: material.kind === 'html' ? 'materials' : 'images', materialIds: [materialId],
      ...(material.kind === 'image' ? { primaryMaterialId: materialId } : {}) })
  }

  /** 文件选择只保留本页内存草稿；取消不改变已有绑定，非法图片不替换有效草稿。 */
  const selectFile = (pageId: string, file?: File): void => {
    if (!file || !editable.current || busy) return
    if (!requirementImageMediaType(file) || !file.size || file.size > MAX_REQUIREMENT_IMAGE_BYTES) {
      setErrors((current) => ({ ...current, [pageId]: '请选择不超过 8 MB 的 PNG、JPG 或 JPEG 图片。' }))
      return
    }
    setFileDrafts((current) => ({ ...current, [pageId]: file }))
    setModeDrafts((current) => ({ ...current, [pageId]: 'reference' }))
    setErrors((current) => ({ ...current, [pageId]: '' }))
  }

  /** 点击生成后才处理新图；保存成功才生成，失败保留本页草稿和旧设计稿供重试。 */
  const generateReference = async (pageId: string): Promise<void> => {
    if (!editable.current || busy || uploadPending.current) return
    const file = fileDrafts[pageId]
    if (!file) { onRegenerate(pageId); return }
    if (!materialController?.addImage) return
    uploadPending.current = true
    setUploadingPageId(pageId)
    setErrors((current) => ({ ...current, [pageId]: '' }))
    try {
      await materialController.addImage(file, pageId)
      if (!mounted.current || !editable.current) return
      setFileDrafts((current) => { const next = { ...current }; if (next[pageId] === file) delete next[pageId]; return next })
      setReferenceDrafts((current) => { const next = { ...current }; delete next[pageId]; return next })
      refresh?.()
      onRegenerate(pageId)
    } catch (reason: unknown) {
      if (mounted.current) setErrors((current) => ({ ...current,
        [pageId]: reason instanceof Error ? reason.message : '截图处理失败，旧稿和待上传截图已保留，请重试。' }))
    } finally {
      uploadPending.current = false
      if (mounted.current) setUploadingPageId(undefined)
    }
  }

  /** 操作列只改变对应页面；参考变化和待上传文件使已有稿重新开放换一换。 */
  const renderActions = (page: PageDesign, pageId: string): ReactElement | null => {
    if (isDeleted(page)) return null
    if (readOnly && page.status === 'skipped') {
      return <div className={cx('ui-design-artifact-actions')}>
        <Button className={cx('ui-design-artifact-action')} disabled={disabled || !onRestore}
          icon={<ReloadOutlined />} title="返回 UI 设计稿审阅并恢复本页编辑"
          onClick={() => { if (!disabled && pageId) onRestore?.(pageId) }}>恢复</Button>
      </div>
    }
    const acting = actingPageIds.includes(pageId) || ['queued', 'generating', 'stopping'].includes(String(page.status))
    const generating = acting || pageId === adjustingPageId
    const mode = modeFor(page)
    const binding = bindingFor(pageId)
    const file = fileDrafts[pageId]
    const selectedTemplateId = templateDraftIds[pageId] || page.template_id || ''
    const templateDirty = mode === 'template' && Boolean(templateDraftIds[pageId] && templateDraftIds[pageId] !== page.template_id)
    const referenceDirty = mode === 'reference' && (Boolean(file) ||
      Boolean(binding && JSON.stringify(binding.materialIds) !== JSON.stringify(page.screenshot_material_ids || [])))
    const modeDirty = mode !== actualDesignMode(page)
    const generated = page.status === 'confirmed' && Boolean(page.code) && !templateDirty && !referenceDirty && !modeDirty
    const referenceMissing = mode === 'reference' && (file ? !materialController?.addImage :
      !['images', 'materials'].includes(binding?.mode || '') ||
      Boolean(referenceDrafts[pageId] && !binding?.materialIds.includes(referenceDrafts[pageId])))
    const templateMissing = mode === 'template' && !selectedTemplateId
    const defaultMissing = mode === 'default' && Boolean(materialController?.current &&
      ((binding && binding.mode !== 'none') || (materialController.error && !binding)))
    return (
      <div className={cx('ui-design-artifact-actions')}>
        <Button className={cx('ui-design-artifact-action')} disabled={!page.pageId} icon={<EyeOutlined />}
          onClick={() => onView(pageId)}>查看设计稿</Button>
        {!readOnly && !generated ? acting ? (
          <Button className={cx('ui-design-artifact-action')} danger loading={stoppingPageIds.includes(pageId)}
            onClick={() => onStop(pageId)}>
            {stoppingPageIds.includes(pageId) || page.status === 'stopping' ? '正在停止' : '停止'}
          </Button>
        ) : !acting && generationSlotsFull ? (
          <Tooltip title="仅支持同时 3 个UI设计稿正在生成，请稍后...">
            <Button className={cx('ui-design-artifact-action')} disabled icon={<ReloadOutlined />}>
              {page.code ? '换一换' : '生成'}
            </Button>
          </Tooltip>
        ) : (
          <Button className={cx('ui-design-artifact-action', 'is-primary')} icon={<ReloadOutlined />}
            disabled={disabled || busy || generating || !isActionable(page) || referenceMissing || templateMissing || defaultMissing}
            title={syncingReferences
              ? matchingDefaultScreenshots ? '正在分析上传截图与页面的匹配关系，请稍候…' : '正在读取页面参考绑定，请稍候…'
              : templateMissing ? '请先选择模板' : referenceMissing ? '请先保存本页参考材料或添加 UI 截图' :
              defaultMissing ? '请先确认本页已清除参考材料绑定' : undefined}
            onClick={() => {
              if (disabled || readOnly || busy || generating || generationSlotsFull || !isActionable(page) || referenceMissing || templateMissing || defaultMissing) return
              if (mode === 'template') {
                if (selectedTemplateId) onGenerateTemplate(pageId, selectedTemplateId)
              } else if (mode === 'reference') void generateReference(pageId)
              else onRegenerate(pageId)
            }}>
            {page.code ? '换一换' : '生成'}
          </Button>
        ) : null}
      </div>
    )
  }

  const columns: ColumnsType<PageDesign> = [
    {
      title: '页面', key: 'page', width: '18%',
      render: (_value, page) => {
        const pageId = page.pageId || ''
        return <div className={cx('ui-design-artifact-page-cell')}>
          <button type="button" className={cx('ui-design-artifact-page-link')} disabled={!pageId || isDeleted(page)}
            onClick={() => onView(pageId)}>{page.name || pageId}</button>
          <IterationBadge label={designOriginLabel(iterationOrigins?.[pageId])}
            origin={designOriginKind(iterationOrigins?.[pageId])} tone={designOriginTone(iterationOrigins?.[pageId])} />
        </div>
      }
    },
    {
      title: '生成方式', key: 'mode', width: 124,
      render: (_value, page) => {
        if (isDeleted(page) || (readOnly && page.status === 'skipped')) return <Text type="secondary">—</Text>
        const pageId = page.pageId || ''
        const mode = modeFor(page)
        const generating = actingPageIds.includes(pageId) || pageId === adjustingPageId ||
          ['queued', 'generating', 'stopping'].includes(String(page.status))
        if (readOnly) return <Text className={cx('ui-design-artifact-source-text')}>
          {mode === 'reference' ? '原型或 UI 截图' : mode === 'template' ? '页面模板' : '默认'}
        </Text>
        return <Select
          aria-label={`${page.name || pageId}的生成方式`}
          className={cx('ui-design-artifact-mode-select')}
          disabled={disabled || busy || generating || !isActionable(page)}
          loading={materialsLoading || syncingReferences}
          onChange={(value: DesignMode) => changeMode(page, value)}
          popupClassName={cx('ui-design-artifact-select-popup')}
          suffixIcon={<DownOutlined />}
          options={[
            { value: 'default', label: '默认' },
            { value: 'template', label: '页面模板' },
            { value: 'reference', label: '原型或 UI 截图' }
          ]}
          size="middle"
          value={mode}
        />
      }
    },
    {
      title: '模板 / 参考材料', key: 'basis',
      render: (_value, page) => {
        const pageId = page.pageId || ''
        const mode = modeFor(page)
        const binding = bindingFor(pageId)
        const generating = actingPageIds.includes(pageId) || pageId === adjustingPageId ||
          ['queued', 'generating', 'stopping'].includes(String(page.status))
        const selectedTemplateId = templateDraftIds[pageId] || page.template_id || ''
        const templateName = templates.find((item) => item.manifest.id === selectedTemplateId)?.manifest.name || selectedTemplateId
        if (isDeleted(page) || (readOnly && page.status === 'skipped')) return <Text type="secondary">—</Text>
        if (readOnly) return <Text className={cx('ui-design-artifact-source-text')}>
          {sourceIds(page).length ? referenceLabel(sourceIds(page), sourceReferences) :
            templates.find((item) => item.manifest.id === page.template_id)?.manifest.name || page.template_id ||
            (mode === 'default' ? '-' : '—')}
        </Text>
        const selectedReference = fileDrafts[pageId] ? undefined : binding?.mode === 'images' || binding?.mode === 'materials'
          ? binding.primaryMaterialId || binding.materialIds[0] : undefined
        const uploadingHere = uploadingPageId === pageId || materialController?.savingPageId === pageId
        const locked = disabled || busy || generating || !materialController?.current || !isActionable(page)
        return <div className={cx('ui-design-artifact-basis-cell')}>
          {syncingReferences && !page.code && !page.template_id ? (
            <span role="status" className={cx('ui-design-artifact-matching-hint')}>
              <LoadingOutlined spin />
              {matchingDefaultScreenshots ? '正在匹配默认截图…' : '正在读取参考材料…'}
            </span>
          ) : mode === 'default' ? <div className={cx('ui-design-artifact-reference-editor', 'ui-design-artifact-default-basis')}>
            <Text className={cx('ui-design-artifact-source-text')}>-</Text>
            {materialController?.savingPageId === pageId ?
              <span role="status" className={cx('ui-design-artifact-reference-progress')}>正在清除参考材料…</span> : null}
            {materialController?.error ?
              <span role="alert" className={cx('ui-design-artifact-reference-error')}>{materialController.error}</span> : null}
          </div> : mode === 'reference' ? <div className={cx('ui-design-artifact-reference-editor')}>
            <Select
              aria-label={`${page.name || pageId}的参考材料`}
              className={cx('ui-design-artifact-reference-select')}
              disabled={locked}
              loading={materialsLoading || materialController?.loading}
              onChange={(materialId: string) => changeReference(pageId, materialId)}
              options={referenceMaterials.map((material) => ({ value: material.materialId, label: material.name }))}
              placeholder={fileDrafts[pageId] ? (uploadingHere ? '正在识别 UI 截图…' : '待上传 UI 截图') : '选择参考材料'}
              popupClassName={cx('ui-design-artifact-select-popup')}
              dropdownRender={(menu) => <>{menu}<label className={cx('ui-design-artifact-add-image', locked && 'is-disabled')}>
                <PlusOutlined /> 添加 UI 截图
                <input type="file" accept={REQUIREMENT_IMAGE_ACCEPT} disabled={locked}
                  aria-label={`为${page.name || pageId}添加 UI 截图`}
                  onChange={(event) => { selectFile(pageId, event.currentTarget.files?.[0]); event.currentTarget.value = '' }} />
              </label></>}
              size="middle"
              value={selectedReference}
            />
            {fileDrafts[pageId] ? <Text className={cx('ui-design-artifact-source-text')}>
              {uploadingHere
                ? `正在识别：${fileDrafts[pageId].name}`
                : `待上传：${fileDrafts[pageId].name}（点击${page.code ? '换一换' : '生成'}时识别）`}
            </Text> : null}
            {uploadingHere ?
              <span role="status" className={cx('ui-design-artifact-reference-progress')}>
                {materialController?.progress || '正在处理截图…'}
              </span> : null}
            {errors[pageId] || materialController?.error ?
              <span role="alert" className={cx('ui-design-artifact-reference-error')}>{errors[pageId] || materialController?.error}</span> : null}
          </div> : <Button className={cx('ui-design-artifact-template-select')} icon={<LayoutOutlined />}
              disabled={disabled || busy || generating || templates.length === 0 || !isActionable(page)}
              onClick={() => onSelectTemplate(pageId)}>{templateName || '选模板'}</Button>}
          {mode !== 'default' && !disabled && !syncingReferences && pageId ? <UiDesignScreenshotReferenceBadge pageId={pageId} /> : null}
        </div>
      }
    },
    {
      title: '状态', key: 'status', width: 84,
      render: (_value, page) => {
        const pageId = page.pageId || ''
        const generating = actingPageIds.includes(pageId) || pageId === adjustingPageId ||
          ['queued', 'generating', 'stopping'].includes(String(page.status))
        const stopping = page.status === 'stopping' || stoppingPageIds.includes(pageId)
        return <span className={cx('ui-design-artifact-status', generating && 'is-generating',
          page.status === 'confirmed' && 'is-confirmed',
          ['cancelled', 'skipped'].includes(String(page.status)) && 'is-cancelled',
          page.status === 'generation_failed' && 'is-failed', isDeleted(page) && 'is-deleted')}>
          {statusLabel(page, generating, stopping, iterationOrigins?.[pageId])}
        </span>
      }
    },
    {
      title: '操作', key: 'actions', width: 188, className: cx('ui-design-artifact-actions-col'),
      render: (_value, page) => renderActions(page, page.pageId || '')
    }
  ]

  return (
    <div className={cx('ui-design-artifact-table-scroll')}>
      <Table<PageDesign>
        aria-label="设计稿清单"
        className={cx('ui-design-artifact-table')}
        columns={columns}
        dataSource={pages}
        pagination={false}
        rowClassName={(page) => cx(Boolean(page.pageId && page.pageId === activePageId) && 'is-current')}
        rowKey={(page) => page.pageId || `page-${pages.indexOf(page) + 1}`}
        size="small"
        tableLayout="fixed"
      />
    </div>
  )
}

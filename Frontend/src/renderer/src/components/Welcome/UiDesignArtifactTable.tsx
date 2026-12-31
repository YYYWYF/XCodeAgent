import { DownOutlined, EyeOutlined, LayoutOutlined, LoadingOutlined, PlusOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons'
import { Button, Select, Table, Tooltip, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useContext, useEffect, useRef, useState } from 'react'
import type { ReactElement } from 'react'
import type { UiDesignIterationOrigin } from '../../typings'
import { cx } from '../../utils'
import { designOriginKind, designOriginLabel, designOriginTone } from '../../service/iterationOrigin'
import { isUiDesignPageDeleted, uiDesignPageStatus } from '../../service/uiDesignPageStatus'
import {
  MAX_REQUIREMENT_IMAGE_BYTES, REQUIREMENT_IMAGE_ACCEPT, RequirementMaterialReferencesContext, requirementImageMediaType
} from '../../service/requirementMaterials'
import {
  MAX_REQUIREMENT_FILE_BYTES, REQUIREMENT_HTML_ACCEPT, requirementFileMediaType
} from '../../service/requirementMaterialFiles'
import { inspectRequirementZipFile } from '../../service/requirementMaterialZipCheck'
import type { RequirementMaterialBinding } from '../../service/requirementMaterials'
import { DesignArtifactMaterialsContext } from '../AiChatPanel/components/DesignArtifactWorkspace/designArtifactMaterials'
import IterationBadge from '../IterationBadge'
import { UiDesignScreenshotReferenceBadge } from '../RequirementDescriptionEditor/ScreenshotReferences'
import './UiDesignArtifactTable.less'

const { Text } = Typography
const DEFAULT_MODE_TOOLTIP = '不参考任何材料（包括PRD文档、HTML原型、UI截图）以及页面模板'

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
  /** 产品规划发生上游修订且现有设计稿已过期时，放开所有未删除页面的重新配置与重新生成。 */
  productPlanStale?: boolean
  references?: MaterialReference[]
  onView: (pageId: string) => void
  onSelectTemplate: (pageId: string) => void
  /** 使用已选模板生成，不再由模板弹窗直接发起。 */
  onGenerateTemplate: (pageId: string, templateId: string) => void
  onRegenerate: (pageId: string) => void
  /** 单页跳过：仅把当前未生成页记为已跳过，留在设计阶段 UI 审阅门。 */
  onSkip?: (pageId: string) => void
  /** 恢复已跳过页面：设计阶段与计划入口均沿原 AG-UI 审阅门恢复，不在本地直接解锁。 */
  onRestore?: (pageId: string) => void
  /** 取消重新配置时通知外层清空该页未提交的模板草稿。 */
  onCancelReconfigure?: (pageId: string) => void
  onStop: (pageId: string) => void
}

/** 已删除页面只保留删除记录，不提供查看或生成操作。 */
function isDeleted(page: PageDesign): boolean {
  return isUiDesignPageDeleted(page)
}

/** 仅历史迭代遗留且需求未变更、未过期的旧页面禁用重新配置/生成；同版本内修订或产品规划已更新时始终允许重新生成。 */
function isUiRowActionable(page: PageDesign, origin?: UiDesignIterationOrigin, productPlanStale = false): boolean {
  if (isDeleted(page)) return false
  if (!page.change_status || page.change_status === 'added' || page.change_status === 'modified') return true
  if (productPlanStale) return true
  return !origin?.designedIn && !origin?.plannedButUndesignedIn
}

/** 与左侧目录树共用统一状态文字，未生成、待重新生成、失败和停止均不冒充已生成。 */
function statusLabel(page: PageDesign, generating: boolean, stopping: boolean,
  origin?: UiDesignIterationOrigin): string {
  return uiDesignPageStatus(page, { generating, stopping, origin }).label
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
  generationSlotsFull, savingScreenshotBinding, matchingDefaultScreenshots = false, stoppingPageIds, iterationOrigins,
  productPlanStale = false, references,
  onView, onSelectTemplate, onGenerateTemplate, onRegenerate, onSkip, onRestore, onCancelReconfigure, onStop
}: Props): ReactElement {
  /** 按当前迭代归属与产品规划过期状态判断该页是否允许重新配置或重新生成。 */
  const isActionable = (page: PageDesign): boolean =>
    isUiRowActionable(page, iterationOrigins?.[page.pageId || ''], productPlanStale)
  const { materials, loading: materialsLoading, refresh } = useContext(DesignArtifactMaterialsContext)
  const materialController = useContext(RequirementMaterialReferencesContext)
  const [modeDrafts, setModeDrafts] = useState<Record<string, DesignMode>>({})
  const [fileDrafts, setFileDrafts] = useState<Record<string, { file: File; kind: 'image' | 'html' }>>({})
  const [referenceDrafts, setReferenceDrafts] = useState<Record<string, string>>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  // 已生成页面点击「重新配置」后才开放编辑；未点「重新生成」前原设计稿保持不变。
  const [reconfiguringPageIds, setReconfiguringPageIds] = useState<Record<string, boolean>>({})
  const reconfigureSnapshotsRef = useRef<Record<string, RequirementMaterialBinding | null>>({})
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

  // 只读切换、开始生成或页面退出 confirmed 状态时，自动清理对应页的重新配置草稿状态。
  useEffect(() => {
    setReconfiguringPageIds((current) => {
      const keys = Object.keys(current)
      if (!keys.length) return current
      if (readOnly) {
        reconfigureSnapshotsRef.current = {}
        return {}
      }
      const confirmedIds = new Set(
        pages.filter((page) => page.status === 'confirmed' && page.pageId).map((page) => page.pageId as string)
      )
      const next: Record<string, boolean> = {}
      let changed = false
      for (const id of keys) {
        if (confirmedIds.has(id) && !actingPageIds.includes(id)) next[id] = true
        else {
          delete reconfigureSnapshotsRef.current[id]
          changed = true
        }
      }
      return changed ? next : current
    })
  }, [actingPageIds, pages, readOnly])

  /** 当前页面的下次生成绑定只来自共享审阅门，不使用当前稿来源冒充新选择。 */
  const bindingFor = (pageId: string) => materialController?.pageBindings?.find((binding) => binding.pageId === pageId)

  /** 判断该页是否处于配置编辑态：未生成/失败/停止页默认可编辑，已生成页仅点击「重新配置」后解锁。 */
  const isRowEditing = (page: PageDesign): boolean => {
    const pageId = page.pageId || ''
    if (readOnly || isDeleted(page) || page.status === 'skipped') return false
    if (page.status === 'confirmed') return Boolean(reconfiguringPageIds[pageId])
    return true
  }

  /** 只读时以已生成稿来源为准；未生成页面才允许显示已保存绑定。 */
  const sourceIds = (page: PageDesign): string[] => page.screenshot_material_ids?.length
    ? page.screenshot_material_ids : page.code || page.template_id ? [] : bindingFor(page.pageId || '')?.materialIds || []

  /** 行内草稿优先；展示态与只读阶段忽略所有下次生成草稿，严格展示当前稿实际来源。 */
  const modeFor = (page: PageDesign): DesignMode => {
    const pageId = page.pageId || ''
    if (!isRowEditing(page)) return sourceIds(page).length ? 'reference' : page.template_id ? 'template' : 'default'
    if (modeDrafts[pageId]) return modeDrafts[pageId]
    const binding = bindingFor(pageId)
    if (binding?.mode === 'images' || binding?.mode === 'materials') return 'reference'
    if (binding?.mode === 'none') return 'default'
    return actualDesignMode(page)
  }

  /** 清理单页本地行内草稿（用于退出重新配置或单页跳过）。 */
  const clearPageDrafts = (pageId: string): void => {
    setModeDrafts((current) => { if (!(pageId in current)) return current; const next = { ...current }; delete next[pageId]; return next })
    setFileDrafts((current) => { if (!(pageId in current)) return current; const next = { ...current }; delete next[pageId]; return next })
    setReferenceDrafts((current) => { if (!(pageId in current)) return current; const next = { ...current }; delete next[pageId]; return next })
    setErrors((current) => { if (!current[pageId]) return current; const next = { ...current }; delete next[pageId]; return next })
  }

  /** 进入已生成页的「重新配置」态，按原稿实际模式初始化控件并快照参考绑定，供取消时无损还原。 */
  const startReconfigure = (page: PageDesign): void => {
    const pageId = page.pageId
    if (!pageId || readOnly || disabled || busy || !isActionable(page)) return
    const currentBinding = bindingFor(pageId)
    reconfigureSnapshotsRef.current[pageId] = currentBinding
      ? { ...currentBinding, materialIds: [...currentBinding.materialIds] }
      : null
    clearPageDrafts(pageId)
    setModeDrafts((current) => ({ ...current, [pageId]: actualDesignMode(page) }))
    setReconfiguringPageIds((current) => ({ ...current, [pageId]: true }))
  }

  /** 提交重新生成后退出本页「重新配置」态，释放绑定快照。 */
  const exitReconfigure = (pageId: string): void => {
    delete reconfigureSnapshotsRef.current[pageId]
    setReconfiguringPageIds((current) => {
      if (!(pageId in current)) return current
      const next = { ...current }
      delete next[pageId]
      return next
    })
    clearPageDrafts(pageId)
  }

  /** 取消「重新配置」：丢弃本次未提交草稿、还原可能被临时改动的参考绑定，原设计稿保持不变。 */
  const cancelReconfigure = (pageId: string): void => {
    if (!pageId || busy) return
    setReconfiguringPageIds((current) => {
      if (!(pageId in current)) return current
      const next = { ...current }
      delete next[pageId]
      return next
    })
    clearPageDrafts(pageId)
    onCancelReconfigure?.(pageId)
    if (pageId in reconfigureSnapshotsRef.current) {
      const snapshot = reconfigureSnapshotsRef.current[pageId]
      delete reconfigureSnapshotsRef.current[pageId]
      const currentBinding = bindingFor(pageId)
      if (materialController?.current) {
        if (snapshot) {
          const changed = !currentBinding ||
            currentBinding.mode !== snapshot.mode ||
            currentBinding.primaryMaterialId !== snapshot.primaryMaterialId ||
            JSON.stringify(currentBinding.materialIds) !== JSON.stringify(snapshot.materialIds)
          if (changed) materialController.setBinding(snapshot)
        } else if (currentBinding && currentBinding.mode !== 'none') {
          materialController.setBinding({ pageId, mode: 'none', materialIds: [] })
        }
      }
    }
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
    materialController.setBinding({
      pageId, mode: material.kind === 'html' ? 'materials' : 'images', materialIds: [materialId],
      ...(material.kind === 'image' ? { primaryMaterialId: materialId } : {})
    })
  }

  /** 文件选择只保留本页内存草稿；支持 UI 截图、单文件 HTML 或原生 HTML 工程 ZIP，非法文件与 React/Vue 工程当场拦截。 */
  const selectFile = (pageId: string, kind: 'image' | 'html', file?: File): void => {
    if (!file || !editable.current || busy) return
    if (kind === 'image') {
      if (!requirementImageMediaType(file) || !file.size || file.size > MAX_REQUIREMENT_IMAGE_BYTES) {
        setErrors((current) => ({ ...current, [pageId]: '请选择不超过 8 MB 的 PNG、JPG 或 JPEG 图片。' }))
        return
      }
      setFileDrafts((current) => ({ ...current, [pageId]: { file, kind: 'image' } }))
      setModeDrafts((current) => ({ ...current, [pageId]: 'reference' }))
      setErrors((current) => ({ ...current, [pageId]: '' }))
      return
    }
    if (!requirementFileMediaType(file, 'html') || !file.size || file.size > MAX_REQUIREMENT_FILE_BYTES) {
      setErrors((current) => ({ ...current, [pageId]: '请选择不超过 16 MB 的 HTML 或原生 HTML 工程 ZIP 文件。' }))
      return
    }
    if (file.name.toLowerCase().endsWith('.zip')) {
      void inspectRequirementZipFile(file).then((check) => {
        if (!mounted.current || !editable.current) return
        if (!check.ok) {
          setErrors((current) => ({ ...current, [pageId]: check.message }))
          return
        }
        setFileDrafts((current) => ({ ...current, [pageId]: { file, kind: 'html' } }))
        setModeDrafts((current) => ({ ...current, [pageId]: 'reference' }))
        setErrors((current) => ({ ...current, [pageId]: '' }))
      })
      return
    }
    setFileDrafts((current) => ({ ...current, [pageId]: { file, kind: 'html' } }))
    setModeDrafts((current) => ({ ...current, [pageId]: 'reference' }))
    setErrors((current) => ({ ...current, [pageId]: '' }))
  }

  /** 点击生成后才处理新上传截图或 HTML 原型；保存成功才退出重新配置并提交生成，失败保留本页草稿和旧设计稿供重试。 */
  const generateReference = async (pageId: string): Promise<void> => {
    if (!editable.current || busy || uploadPending.current) return
    const draft = fileDrafts[pageId]
    if (!draft) {
      exitReconfigure(pageId)
      onRegenerate(pageId)
      return
    }
    const handler = draft.kind === 'html' ? materialController?.addHtml : materialController?.addImage
    if (!handler) return
    uploadPending.current = true
    setUploadingPageId(pageId)
    setErrors((current) => ({ ...current, [pageId]: '' }))
    try {
      await handler(draft.file, pageId)
      if (!mounted.current || !editable.current) return
      exitReconfigure(pageId)
      refresh?.()
      onRegenerate(pageId)
    } catch (reason: unknown) {
      const label = draft.kind === 'html' ? 'HTML 原型' : '截图'
      if (mounted.current) setErrors((current) => ({
        ...current,
        [pageId]: reason instanceof Error ? reason.message : `${label}处理失败，旧稿和待上传材料已保留，请重试。`
      }))
    } finally {
      uploadPending.current = false
      if (mounted.current) setUploadingPageId(undefined)
    }
  }

  /** 按 Prototype 行状态机渲染操作列：待生成（生成/跳过）、已跳过（恢复）、已生成（查看/重新配置）、重新配置（重新生成/取消）。 */
  const renderActions = (page: PageDesign, pageId: string): ReactElement | null => {
    if (isDeleted(page)) return null
    if (page.status === 'skipped') {
      if (!onRestore) return null
      return <div className={cx('ui-design-artifact-actions')}>
        <Button className={cx('ui-design-artifact-action')} disabled={disabled || busy || !pageId}
          icon={<ReloadOutlined />}
          title={readOnly ? '返回 UI 设计稿审阅并恢复本页编辑' : '恢复本页为待生成状态'}
          onClick={() => { if (!disabled && !busy && pageId) onRestore(pageId) }}>恢复</Button>
      </div>
    }
    const acting = actingPageIds.includes(pageId) || ['queued', 'generating', 'stopping'].includes(String(page.status))
    const generating = acting || pageId === adjustingPageId
    if (acting) {
      return (
        <div className={cx('ui-design-artifact-actions')}>
          <Button className={cx('ui-design-artifact-action')} disabled={!page.pageId} icon={<EyeOutlined />}
            onClick={() => onView(pageId)}>查看设计稿</Button>
          {!readOnly ? (
            <Button className={cx('ui-design-artifact-action')} danger loading={stoppingPageIds.includes(pageId)}
              onClick={() => onStop(pageId)}>
              {stoppingPageIds.includes(pageId) || page.status === 'stopping' ? '正在停止' : '停止'}
            </Button>
          ) : null}
        </div>
      )
    }
    const reconfiguring = Boolean(!readOnly && page.status === 'confirmed' && reconfiguringPageIds[pageId])
    if (page.status === 'confirmed' && !reconfiguring) {
      return (
        <div className={cx('ui-design-artifact-actions')}>
          <Button className={cx('ui-design-artifact-action')} disabled={!page.pageId} icon={<EyeOutlined />}
            onClick={() => onView(pageId)}>查看设计稿</Button>
          {!readOnly ? (
            <Button className={cx('ui-design-artifact-action')}
              disabled={disabled || busy || generating || !isActionable(page)}
              icon={<SettingOutlined />}
              title={!isActionable(page) ? '旧页面（需求未变更），无需重新配置' : '重新选择生成方式、模板或参考材料，原设计稿在重新生成前保持不变'}
              onClick={() => startReconfigure(page)}>重新配置</Button>
          ) : null}
        </div>
      )
    }
    if (readOnly) {
      return page.code ? (
        <div className={cx('ui-design-artifact-actions')}>
          <Button className={cx('ui-design-artifact-action')} disabled={!page.pageId} icon={<EyeOutlined />}
            onClick={() => onView(pageId)}>查看设计稿</Button>
        </div>
      ) : null
    }
    const mode = modeFor(page)
    const binding = bindingFor(pageId)
    const draft = fileDrafts[pageId]
    const selectedTemplateId = templateDraftIds[pageId] || page.template_id || ''
    const referenceMissing = mode === 'reference' && (draft
      ? (draft.kind === 'html' ? !materialController?.addHtml : !materialController?.addImage)
      : !['images', 'materials'].includes(binding?.mode || '') ||
        Boolean(referenceDrafts[pageId] && !binding?.materialIds.includes(referenceDrafts[pageId])))
    const templateMissing = mode === 'template' && !selectedTemplateId
    const defaultMissing = mode === 'default' && Boolean(materialController?.current &&
      ((binding && binding.mode !== 'none') || (materialController.error && !binding)))
    const generateLabel = reconfiguring ? '重新生成' : '生成'
    const generateDisabled = disabled || busy || generating || !isActionable(page) ||
      referenceMissing || templateMissing || defaultMissing
    const generateTitle = syncingReferences
      ? matchingDefaultScreenshots ? '正在分析上传的原型/截图与页面的匹配关系，请稍候…' : '正在读取页面参考绑定，请稍候…'
      : !isActionable(page) ? '旧页面（需求未变更），无需重新生成'
        : templateMissing ? '请先选择模板'
          : referenceMissing ? '请先保存本页参考材料或添加 UI 截图 / HTML 原型'
            : defaultMissing ? '请先确认本页已清除参考材料绑定'
              : undefined
    return (
      <div className={cx('ui-design-artifact-actions')}>
        {generationSlotsFull ? (
          <Tooltip title="仅支持同时 3 个UI设计稿正在生成，请稍后...">
            <Button className={cx('ui-design-artifact-action')} disabled icon={<ReloadOutlined />}>
              {generateLabel}
            </Button>
          </Tooltip>
        ) : (
          <Button className={cx('ui-design-artifact-action', 'is-primary')} icon={<ReloadOutlined />}
            disabled={generateDisabled}
            title={generateTitle}
            onClick={() => {
              if (generateDisabled || generationSlotsFull) return
              if (mode === 'template') {
                if (selectedTemplateId) {
                  exitReconfigure(pageId)
                  onGenerateTemplate(pageId, selectedTemplateId)
                }
              } else if (mode === 'reference') {
                void generateReference(pageId)
              } else {
                exitReconfigure(pageId)
                onRegenerate(pageId)
              }
            }}>
            {generateLabel}
          </Button>
        )}
        {reconfiguring ? (
          <Button className={cx('ui-design-artifact-action')} disabled={disabled || busy}
            title="取消重新配置并保留当前设计稿"
            onClick={() => cancelReconfigure(pageId)}>取消</Button>
        ) : onSkip ? (
          <Button className={cx('ui-design-artifact-action')}
            disabled={disabled || busy || generating || !isActionable(page)}
            title={!isActionable(page) ? '旧页面（需求未变更），无需跳过' : '暂不生成本页设计稿，后续仍可随时恢复'}
            onClick={() => {
              if (disabled || busy || generating || !isActionable(page) || !pageId) return
              clearPageDrafts(pageId)
              onSkip(pageId)
            }}>跳过</Button>
        ) : null}
      </div>
    )
  }

  const columns: ColumnsType<PageDesign> = [
    {
      title: '页面', key: 'page', width: '22%',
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
      title: '生成方式', key: 'mode', width: 132,
      render: (_value, page) => {
        if (isDeleted(page) || page.status === 'skipped') return <Text type="secondary">—</Text>
        const pageId = page.pageId || ''
        const mode = modeFor(page)
        const editing = isRowEditing(page)
        if (!editing) {
          if (page.status !== 'confirmed' && !page.code && !page.template_id && !(page.screenshot_material_ids?.length)) {
            return <Text type="secondary">—</Text>
          }
          if (mode === 'default') {
            return (
              <Tooltip
                mouseEnterDelay={0.15}
                overlayClassName={cx('ui-design-artifact-mode-tooltip')}
                placement="right"
                title={DEFAULT_MODE_TOOLTIP}
              >
                <Text className={cx('ui-design-artifact-source-text', 'ui-design-artifact-mode-default-text')}>默认</Text>
              </Tooltip>
            )
          }
          return <Text className={cx('ui-design-artifact-source-text')}>
            {mode === 'reference' ? '原型或 UI 截图' : '页面模板'}
          </Text>
        }
        const generating = actingPageIds.includes(pageId) || pageId === adjustingPageId ||
          ['queued', 'generating', 'stopping'].includes(String(page.status))
        return <Select
          aria-label={`${page.name || pageId}的生成方式`}
          className={cx('ui-design-artifact-mode-select')}
          disabled={disabled || busy || generating || !isActionable(page)}
          loading={materialsLoading || syncingReferences}
          onChange={(value: DesignMode) => changeMode(page, value)}
          popupClassName={cx('ui-design-artifact-select-popup')}
          suffixIcon={<DownOutlined />}
          options={[
            {
              value: 'default',
              title: '',
              label: (
                <Tooltip
                  mouseEnterDelay={0.15}
                  overlayClassName={cx('ui-design-artifact-mode-tooltip')}
                  placement="right"
                  title={DEFAULT_MODE_TOOLTIP}
                >
                  <span className={cx('ui-design-artifact-mode-option')}>默认</span>
                </Tooltip>
              )
            },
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
        const editing = isRowEditing(page)
        const reconfiguring = Boolean(!readOnly && page.status === 'confirmed' && reconfiguringPageIds[pageId])
        const generating = actingPageIds.includes(pageId) || pageId === adjustingPageId ||
          ['queued', 'generating', 'stopping'].includes(String(page.status))
        const selectedTemplateId = templateDraftIds[pageId] || page.template_id || ''
        const templateName = templates.find((item) => item.manifest.id === selectedTemplateId)?.manifest.name || selectedTemplateId
        if (isDeleted(page) || page.status === 'skipped') return <Text type="secondary">—</Text>
        if (!editing) {
          if (page.status !== 'confirmed' && !page.code && !page.template_id && !(page.screenshot_material_ids?.length)) {
            return <Text type="secondary">—</Text>
          }
          return <Text className={cx('ui-design-artifact-source-text')}>
            {sourceIds(page).length ? referenceLabel(sourceIds(page), sourceReferences) :
              templates.find((item) => item.manifest.id === page.template_id)?.manifest.name || page.template_id ||
              (mode === 'default' ? '-' : '—')}
          </Text>
        }
        const selectedReference = fileDrafts[pageId] ? undefined : binding?.mode === 'images' || binding?.mode === 'materials'
          ? binding.primaryMaterialId || binding.materialIds[0] : undefined
        const uploadingHere = uploadingPageId === pageId || materialController?.savingPageId === pageId
        const locked = disabled || busy || generating || !materialController?.current || !isActionable(page)
        return <div className={cx('ui-design-artifact-basis-cell')}>
          {syncingReferences && !page.code && !page.template_id ? (
            <span role="status" className={cx('ui-design-artifact-matching-hint')}>
              <LoadingOutlined spin />
              {matchingDefaultScreenshots ? '正在匹配默认需求材料…' : '正在读取参考材料…'}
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
              placeholder={fileDrafts[pageId]
                ? (uploadingHere
                    ? (fileDrafts[pageId].kind === 'html' ? '正在识别 HTML 原型…' : '正在识别 UI 截图…')
                    : (fileDrafts[pageId].kind === 'html' ? '待上传 HTML 原型' : '待上传 UI 截图'))
                : '选择参考材料'}
              popupClassName={cx('ui-design-artifact-select-popup')}
              dropdownRender={(menu) => <>{menu}<div className={cx('ui-design-artifact-add-actions')}>
                <label className={cx('ui-design-artifact-add-image', locked && 'is-disabled')}>
                  <PlusOutlined /> 添加 UI 截图
                  <input type="file" accept={REQUIREMENT_IMAGE_ACCEPT} disabled={locked}
                    aria-label={`为${page.name || pageId}添加 UI 截图`}
                    onChange={(event) => { selectFile(pageId, 'image', event.currentTarget.files?.[0]); event.currentTarget.value = '' }} />
                </label>
                <label className={cx('ui-design-artifact-add-image', 'ui-design-artifact-add-html', locked && 'is-disabled')}>
                  <PlusOutlined /> 添加 HTML 原型
                  <input type="file" accept={REQUIREMENT_HTML_ACCEPT} disabled={locked}
                    aria-label={`为${page.name || pageId}添加 HTML 原型`}
                    onChange={(event) => { selectFile(pageId, 'html', event.currentTarget.files?.[0]); event.currentTarget.value = '' }} />
                </label>
              </div></>}
              size="middle"
              value={selectedReference}
            />
            {fileDrafts[pageId] ? <Text className={cx('ui-design-artifact-source-text')}>
              {uploadingHere
                ? `正在识别：${fileDrafts[pageId].file.name}`
                : `待上传：${fileDrafts[pageId].file.name}（点击${reconfiguring ? '重新生成' : '生成'}时识别）`}
            </Text> : null}
            {uploadingHere ?
              <span role="status" className={cx('ui-design-artifact-reference-progress')}>
                {materialController?.progress || (fileDrafts[pageId]?.kind === 'html' ? '正在处理 HTML 原型…' : '正在处理截图…')}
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
      title: '状态', key: 'status', width: 88,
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
      title: '操作', key: 'actions', width: 216, className: cx('ui-design-artifact-actions-col'),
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

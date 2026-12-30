import { Button, Empty, Input, Tag } from 'antd'
import {
  CaretDownOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  FileTextOutlined,
  Html5Outlined,
  PictureOutlined,
  ReloadOutlined,
  SearchOutlined
} from '@ant-design/icons'
import type { ReactElement, ReactNode } from 'react'
import { useEffect, useState } from 'react'
import { cx } from '../../../../utils'
import type { PlanningCatalogStatus, WorkflowRunPayload } from '../../../../typings'
import { planningWorkflowPhase } from '../../../../service/applicationPlanningWorkflowState'
import { workbenchPhaseForNode } from '../../../../workbenchPhase'
import { listRequirementMaterials, type RequirementMaterialMetadata } from '../../../../service/requirementMaterials'
import { uiDesignPageStatus, type UiDesignOutlineStatusTone } from '../../../../service/uiDesignPageStatus'
import PlanningWorkflowActivity from '../MessageList/PlanningWorkflowActivity'
import RequirementMaterialPanel from './RequirementMaterialPanel'
import DesignProgressStrip from './DesignProgressStrip'
import { DesignArtifactMaterialsContext } from './designArtifactMaterials'
import { designArtifactKey, type DesignArtifactSelection } from './designArtifactSelection'
import {
  resolveDesignHeaderActions,
  resolveDesignHeaderTag,
  type DesignHeaderAction
} from './designArtifactHeaderActions'
import './DesignArtifactWorkspace.less'

type Props = {
  applicationId: string
  workspaceRoot?: string
  planningCatalogStatus?: PlanningCatalogStatus
  onPlanningCatalogRetry?: () => void
  workflow?: WorkflowRunPayload
  selection: DesignArtifactSelection
  onSelect: (selection: DesignArtifactSelection) => void
  pages: Array<{ pageId?: string; name?: string; status?: string; code?: string; change_status?: string }>
  requirementsConfirmed: boolean
  conversationOpen: boolean
  readOnly?: boolean
  onOpenConversation: () => void
  /** 沿当前需求文档确认门提交联合确认，不绕过未保存编辑或运行锁。 */
  onConfirmRequirements?: () => void | Promise<void>
  confirmRequirementsDisabled?: boolean
  /** 沿当前 UI 确认门跳过未生成页面，保留已有设计稿，不自动进入计划阶段。 */
  onSkipUiDesign?: () => void | Promise<void>
  skipUiDesignDisabled?: boolean
  /** 沿当前 UI 确认门确认全部设计稿。 */
  onConfirmUiDesigns?: () => void | Promise<void>
  confirmUiDesignsDisabled?: boolean
  /** 设计阶段完成后沿原计划交接门进入计划阶段。 */
  onEnterPlanning?: () => void | Promise<void>
  enterPlanningDisabled?: boolean
  /** 中央确认组件已自带全量操作清单时，不再重复只读清单。 */
  designListInConfirmation?: boolean
  document: ReactNode
  confirmation?: ReactNode
  notice?: ReactNode
}

type DesignOutlineStatus = { label: string; tone: UiDesignOutlineStatusTone }

/** 与中央设计清单表格共用同一状态文案和色阶，确保左右状态始终一致。 */
function pageStatus(page: { status?: string; code?: string; change_status?: string }): DesignOutlineStatus {
  return uiDesignPageStatus(page)
}

/** 渲染与开发阶段应用产物目录一致的状态圆圈和文案。 */
function renderOutlineStatus(status: DesignOutlineStatus): ReactElement {
  return (
    <small className={cx('design-artifact-item-status', 'artifact-progress', `is-${status.tone}`)}>
      {status.tone === 'completed'
        ? <CheckCircleOutlined aria-hidden="true" />
        : status.tone === 'failed'
          ? <CloseCircleOutlined aria-hidden="true" />
          : <span className={cx('progress-circle')} aria-hidden="true" />}
      {status.label}
    </small>
  )
}

/** 按材料类型渲染与新建应用一致的图标及语义色类名（PRD 文档、HTML 原型、UI 截图）。 */
function renderMaterialIcon(kind?: RequirementMaterialMetadata['kind']): ReactElement {
  if (kind === 'html') {
    return <Html5Outlined aria-hidden="true" className={cx('design-artifact-material-icon', 'design-artifact-material-icon--html')} />
  }
  if (kind === 'image') {
    return <PictureOutlined aria-hidden="true" className={cx('design-artifact-material-icon', 'design-artifact-material-icon--image')} />
  }
  return <FileTextOutlined aria-hidden="true" className={cx('design-artifact-material-icon', 'design-artifact-material-icon--document')} />
}

/** 按名称或稳定标识筛选设计目录，空查询保留全部产物。 */
function matchesOutlineQuery(query: string, values: Array<string | undefined>): boolean {
  return !query || values.some((value) => value?.toLocaleLowerCase().includes(query))
}

/** 以真实材料、文档和设计稿组织设计阶段，所有业务动作仍由原有确认组件承载。 */
export default function DesignArtifactWorkspace({ applicationId, workspaceRoot, planningCatalogStatus, onPlanningCatalogRetry,
  workflow, selection, onSelect, pages, requirementsConfirmed, conversationOpen, readOnly = false, onOpenConversation,
  onConfirmRequirements, confirmRequirementsDisabled = false,
  onSkipUiDesign, skipUiDesignDisabled = false,
  onConfirmUiDesigns, confirmUiDesignsDisabled = false,
  onEnterPlanning, enterPlanningDisabled = false,
  designListInConfirmation = false, document, confirmation, notice }: Props): ReactElement {
  const [materials, setMaterials] = useState<RequirementMaterialMetadata[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string>()
  const [revision, setRevision] = useState(0)
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})
  const [outlineQuery, setOutlineQuery] = useState('')
  const identity = JSON.stringify([applicationId, workspaceRoot])
  const [materialsIdentity, setMaterialsIdentity] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    setMaterials([])
    setMaterialsIdentity(identity)
    setError(undefined)
    setLoading(false)
    if (!workspaceRoot) return () => controller.abort()
    setLoading(true)
    void listRequirementMaterials({ workspaceRoot, applicationId }, controller.signal).then((result) => {
      if (!controller.signal.aborted) setMaterials(result.materials)
    }).catch((reason) => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '需求材料读取失败')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [applicationId, workspaceRoot, identity, revision])
  const visibleMaterials = materialsIdentity === identity ? materials : []
  const outlineKeyword = outlineQuery.trim().toLocaleLowerCase()
  const filteredMaterials = visibleMaterials.filter((material) => matchesOutlineQuery(outlineKeyword, [material.name]))
  const filteredPages = pages.filter((page) => matchesOutlineQuery(outlineKeyword, [page.name, page.pageId]))
  const showDocument = matchesOutlineQuery(outlineKeyword, ['需求文档'])
  const phase = planningWorkflowPhase(workflow)
  // 后续阶段的活动与输出只属于原计划会话，回切设计后不再展示或延续其转圈状态。
  const designActivityVisible = workbenchPhaseForNode(phase, undefined) === 'product'
  const designs = workflow?.state?.ui_designs as { confirmation_status?: string } | undefined
  const designsConfirmed = designs?.confirmation_status === 'confirmed' || phase === 'planning_stage_entry'
  const title = selection.type === 'material'
    ? visibleMaterials.find((item) => item.materialId === selection.materialId)?.name || '需求材料'
    : selection.type === 'document' ? '需求文档' : 'UI 设计稿'
  const headerTag = resolveDesignHeaderTag(selection, workflow, requirementsConfirmed, readOnly)
  const headerActions = resolveDesignHeaderActions({
    selection,
    workflow,
    pages,
    requirementsConfirmed,
    designsConfirmed,
    conversationOpen,
    readOnly,
    hasConfirmRequirements: Boolean(onConfirmRequirements),
    confirmRequirementsDisabled,
    hasSkipUiDesign: Boolean(onSkipUiDesign),
    skipUiDesignDisabled,
    hasConfirmUiDesigns: Boolean(onConfirmUiDesigns),
    confirmUiDesignsDisabled,
    hasEnterPlanning: Boolean(onEnterPlanning),
    enterPlanningDisabled
  })

  /** 按动作类型分发中央标题区操作；禁用态直接拦住，避免重复提交。 */
  const triggerHeaderAction = (action: DesignHeaderAction): void => {
    if (action.disabled) return
    if (action.kind === 'back-to-document') {
      onSelect({ type: 'document', key: 'requirement-spec' })
      return
    }
    if (action.kind === 'continue-clarification' || action.kind === 'ai-edit') {
      onOpenConversation()
      return
    }
    if (action.kind === 'confirm-requirements') {
      void onConfirmRequirements?.()
      return
    }
    if (action.kind === 'skip-ui-design') {
      void onSkipUiDesign?.()
      return
    }
    if (action.kind === 'configure-ui-design') {
      onSelect(action.targetPageId ? { type: 'ui-design', pageId: action.targetPageId } : { type: 'ui-design' })
      return
    }
    if (action.kind === 'confirm-ui-designs') {
      void onConfirmUiDesigns?.()
      return
    }
    if (action.kind === 'enter-planning') {
      void onEnterPlanning?.()
    }
  }

  /** 刷新当前目录与需求材料，只重读文件，不启动或确认工作流。 */
  const refreshArtifacts = (): void => {
    setRevision((value) => value + 1)
    onPlanningCatalogRetry?.()
  }

  /** 每组展开状态只是本地浏览偏好，不改变当前产物和运行。 */
  const group = (key: string, label: string, content: ReactNode): ReactElement => (
    <section className={cx('design-artifact-group', 'outline-section')}>
      <button type="button" className={cx('design-artifact-group-title', 'outline-section-heading')}
        aria-expanded={!collapsed[key]}
        onClick={() => setCollapsed((current) => ({ ...current, [key]: !current[key] }))}>
        <CaretDownOutlined className={cx(collapsed[key] && 'collapsed')} /><span>{label}</span>
      </button>
      {!collapsed[key] ? <div className={cx('design-artifact-group-content', 'outline-tree')}>{content}</div> : null}
    </section>
  )
  /** 选择仅切换中央内容，不调用生成、确认、改绑或阶段交接。 */
  const item = (
    target: DesignArtifactSelection,
    label: string,
    status?: DesignOutlineStatus,
    materialKind?: RequirementMaterialMetadata['kind']
  ): ReactElement => {
    const selected = designArtifactKey(selection) === designArtifactKey(target)
    const uiDesign = target.type === 'ui-design'
    return (
      <button type="button" key={designArtifactKey(target)} title={label}
        className={cx('design-artifact-item', uiDesign ? 'outline-row' : 'document-row', selected && 'selected')}
        aria-current={selected ? 'page' : undefined} onClick={() => onSelect(target)}>
        {uiDesign ? <>
          <span className={cx('outline-caret')} />
          <span className={cx('outline-icon')}><PictureOutlined /></span>
          <span className={cx('outline-copy')}>
            <span className={cx('outline-label-row')}>
              <span className={cx('outline-label')}>{label}</span>
              {status ? renderOutlineStatus(status) : null}
            </span>
          </span>
        </> : <>
          {target.type === 'material' ? renderMaterialIcon(materialKind) : <FileTextOutlined aria-hidden="true" />}
          <span>{label}</span>
          {status ? renderOutlineStatus(status) : null}
        </>}
      </button>
    )
  }
  const renderedHeaderActions = headerActions.length ? (
    <div className={cx('design-artifact-actions')}>
      {headerActions.map((action) => (
        <Button key={action.kind}
          className={cx(
            action.variant === 'conversation' && 'design-artifact-conversation-action',
            action.variant === 'primary' && 'design-artifact-primary-action',
            action.kind === 'configure-ui-design' && 'design-artifact-configure-action',
            action.kind === 'skip-ui-design' && 'design-artifact-skip-action'
          )}
          type={action.variant === 'primary' ? 'primary' : 'default'}
          disabled={action.disabled}
          onClick={() => triggerHeaderAction(action)}>
          {action.label}
        </Button>
      ))}
    </div>
  ) : null
  return (
    <DesignArtifactMaterialsContext.Provider value={{ materials: visibleMaterials, loading,
      refresh: () => setRevision((value) => value + 1) }}>
    <div className={cx('design-artifact-workspace')}>
      <header className={cx('design-artifact-tabbar')}><span role="tab" aria-selected="true">应用产物</span></header>
      <div className={cx('design-artifact-body')}>
        <nav className={cx('design-artifact-navigation', 'application-outline')} aria-label="设计阶段应用产物">
          <div className={cx('catalog-search-row')}>
            <Input allowClear aria-label="搜索材料、文档或设计稿" className={cx('session-search')}
              prefix={<SearchOutlined />} placeholder="搜索材料、文档或设计稿" value={outlineQuery}
              onChange={(event) => setOutlineQuery(event.target.value)} />
            <Button aria-label="刷新应用产物" className={cx('catalog-refresh')} type="text"
              icon={<ReloadOutlined />} title="刷新应用产物" loading={planningCatalogStatus?.loading}
              disabled={planningCatalogStatus?.loading || !onPlanningCatalogRetry} onClick={refreshArtifacts} />
          </div>
          {group('materials', '需求材料', <>
            {loading ? <div className={cx('outline-empty')} role="status">正在读取材料…</div> : error ? <div role="alert">
              <div className={cx('outline-empty')}>{error}</div>
              <Button size="small" icon={<ReloadOutlined />} onClick={() => setRevision((value) => value + 1)}>重新读取</Button>
            </div> : <>
              {filteredMaterials.map((material) => item({ type: 'material', materialId: material.materialId }, material.name, undefined, material.kind))}
              {visibleMaterials.length === 0 ? <div className={cx('outline-empty')}>暂无需求材料</div>
                : filteredMaterials.length === 0 ? <div className={cx('outline-empty')}>没有匹配的材料</div> : null}
            </>}
          </>)}
          {group('documents', '文档', showDocument
            ? item(
                { type: 'document', key: 'requirement-spec' },
                '需求文档',
                requirementsConfirmed
                  ? { label: '已确认', tone: 'completed' }
                  : { label: '草稿', tone: 'active' }
              )
            : <div className={cx('outline-empty')}>没有匹配的文档</div>)}
          {group('designs', 'UI 设计稿', <>
            {filteredPages.map((page) => page.pageId
              ? item({ type: 'ui-design', pageId: page.pageId }, page.name || page.pageId, pageStatus(page)) : null)}
            {pages.length === 0 ? <div className={cx('outline-empty')}>暂无 UI 设计稿</div>
              : filteredPages.length === 0 ? <div className={cx('outline-empty')}>没有匹配的设计稿</div> : null}
          </>)}
        </nav>
        <main className={cx('design-artifact-main')} aria-label="当前设计产物">
          <header className={cx('design-artifact-heading', selection.type === 'ui-design' && 'is-ui-design')}>
            {selection.type === 'ui-design' ? (
              <div className={cx('design-artifact-ui-heading')}>
                <p className={cx('design-artifact-crumbs')}>设计阶段 / UI 设计稿</p>
                <div className={cx('design-artifact-title-row')}>
                  <span className={cx('design-artifact-title-icon')} aria-hidden="true"><PictureOutlined /></span>
                  <div className={cx('design-artifact-title-copy')}><h2>UI 设计稿</h2></div>
                  {renderedHeaderActions}
                </div>
              </div>
            ) : (
              <>
                <div className={cx('design-artifact-title-meta')}><h2>{title}</h2><Tag>{headerTag}</Tag></div>
                {renderedHeaderActions}
              </>
            )}
          </header>
          <div className={cx('design-artifact-scroll')}>
            {selection.type !== 'material' ? <div className={cx('design-artifact-progress')}>
              <DesignProgressStrip
                requirementsConfirmed={requirementsConfirmed}
                designsConfirmed={designsConfirmed}
                planningEntered={readOnly}
                pages={pages}
                workflow={workflow}
                onStepSelect={(step) => onSelect(
                  step === 'ui-design'
                    ? { type: 'ui-design' }
                    : { type: 'document', key: 'requirement-spec' }
                )}
              />
            </div> : null}
            {notice}
            {selection.type === 'material' ? <RequirementMaterialPanel applicationId={applicationId}
              workspaceRoot={workspaceRoot} materialId={selection.materialId} /> : <>
              {designActivityVisible ? <PlanningWorkflowActivity workflow={workflow} /> : null}
              {selection.type === 'ui-design' && !selection.pageId && !designListInConfirmation ? (
                pages.length ? <section className={cx('design-artifact-page-list')} aria-label="页面设计状态清单">
                  {pages.map((page) => page.pageId ? <div key={page.pageId}>
                    <span>{page.name || page.pageId}</span><Tag>{pageStatus(page).label}</Tag>
                    <Button size="small" onClick={() => onSelect({ type: 'ui-design', pageId: page.pageId })}>查看设计稿</Button>
                  </div> : null)}
                </section> : <Empty description="需求文档确认后，这里将展示页面设计清单" />
              ) : null}
              {selection.type === 'document' ? document : null}
              {confirmation}
            </>}
          </div>
        </main>
      </div>
    </div>
    </DesignArtifactMaterialsContext.Provider>
  )
}

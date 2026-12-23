import { Button, Empty, Input, Tag } from 'antd'
import { CaretDownOutlined, CommentOutlined, FileTextOutlined, PictureOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import type { ReactElement, ReactNode } from 'react'
import { useEffect, useState } from 'react'
import { cx } from '../../../../utils'
import type { PlanningCatalogStatus, WorkflowRunPayload } from '../../../../typings'
import { planningWorkflowPhase } from '../../../../service/applicationPlanningWorkflowState'
import { workbenchPhaseForNode } from '../../../../workbenchPhase'
import { listRequirementMaterials, type RequirementMaterialMetadata } from '../../../../service/requirementMaterials'
import PlanningWorkflowActivity from '../MessageList/PlanningWorkflowActivity'
import RequirementMaterialPanel from './RequirementMaterialPanel'
import DesignProgressStrip from './DesignProgressStrip'
import { DesignArtifactMaterialsContext } from './designArtifactMaterials'
import { designArtifactKey, type DesignArtifactSelection } from './designArtifactSelection'
import './DesignArtifactWorkspace.less'

type Props = {
  applicationId: string
  workspaceRoot?: string
  planningCatalogStatus?: PlanningCatalogStatus
  onPlanningCatalogRetry?: () => void
  workflow?: WorkflowRunPayload
  selection: DesignArtifactSelection
  onSelect: (selection: DesignArtifactSelection) => void
  pages: Array<{ pageId?: string; name?: string; status?: string }>
  requirementsConfirmed: boolean
  conversationOpen: boolean
  /** 当前产物有待澄清或待推进动作时，收起对话后仍保留明确恢复入口。 */
  conversationPending?: boolean
  onOpenConversation: () => void
  /** 沿当前 UI 确认门跳过未生成页面，保留已有设计稿，不自动进入计划阶段。 */
  onSkipUiDesign?: () => void | Promise<void>
  skipUiDesignDisabled?: boolean
  /** 中央确认组件已自带全量操作清单时，不再重复只读清单。 */
  designListInConfirmation?: boolean
  document: ReactNode
  confirmation?: ReactNode
  notice?: ReactNode
}

/** 只展示明确的设计稿状态，不从有无会话推断生成或确认完成。 */
function pageStatus(status?: string): string {
  const labels: Record<string, string> = { confirmed: '已确认', queued: '排队中', generating: '生成中',
    stopping: '正在停止', generation_failed: '生成失败', cancelled: '已停止', skipped: '已跳过', deleted: '已删除' }
  return labels[status || ''] || '待设计'
}

/** 按名称或稳定标识筛选设计目录，空查询保留全部产物。 */
function matchesOutlineQuery(query: string, values: Array<string | undefined>): boolean {
  return !query || values.some((value) => value?.toLocaleLowerCase().includes(query))
}

/** 以真实材料、文档和设计稿组织设计阶段，所有业务动作仍由原有确认组件承载。 */
export default function DesignArtifactWorkspace({ applicationId, workspaceRoot, planningCatalogStatus, onPlanningCatalogRetry,
  workflow, selection, onSelect, pages, requirementsConfirmed, conversationOpen, conversationPending = false, onOpenConversation,
  onSkipUiDesign, skipUiDesignDisabled = false,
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
  const showDesignList = matchesOutlineQuery(outlineKeyword, ['设计清单', 'UI 设计稿'])
  const phase = planningWorkflowPhase(workflow)
  // 后续阶段的活动与输出只属于原计划会话，回切设计后不再展示或延续其转圈状态。
  const designActivityVisible = workbenchPhaseForNode(phase, undefined) === 'product'
  const designs = workflow?.state?.ui_designs as { confirmation_status?: string } | undefined
  const designsConfirmed = designs?.confirmation_status === 'confirmed' || phase === 'planning_stage_entry'
  const title = selection.type === 'material'
    ? visibleMaterials.find((item) => item.materialId === selection.materialId)?.name || '需求材料'
    : selection.type === 'document' ? '需求文档' : 'UI 设计稿'
  const skipUiDesignVisible = onSkipUiDesign && phase === 'ui_confirmation' &&
    pages.some((page) => !['confirmed', 'deleted'].includes(page.status || ''))
  const skipUiDesignLabel = pages.some((page) => ['confirmed', 'skipped'].includes(page.status || ''))
    ? '跳过剩余页面' : '跳过 UI 设计'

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
  const item = (target: DesignArtifactSelection, label: string, status?: string): ReactElement => {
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
              {status ? <small className={cx('design-artifact-item-status')}>{status}</small> : null}
            </span>
          </span>
        </> : <>
          <FileTextOutlined aria-hidden="true" />
          <span>{label}</span>
          {status ? <small className={cx('design-artifact-item-status')}>{status}</small> : null}
        </>}
      </button>
    )
  }
  const conversationAction = selection.type !== 'material' ? (
    <Button className={cx('design-artifact-conversation-action')} type="default"
      icon={conversationPending || selection.type === 'ui-design' ? undefined : <CommentOutlined />}
      disabled={conversationOpen} onClick={onOpenConversation}>
      {conversationPending ? '查看待确认' : `修改${selection.type === 'document' ? '需求文档' : '设计稿'}`}
    </Button>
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
              {filteredMaterials.map((material) => item({ type: 'material', materialId: material.materialId }, material.name))}
              {visibleMaterials.length === 0 ? <div className={cx('outline-empty')}>暂无需求材料</div>
                : filteredMaterials.length === 0 ? <div className={cx('outline-empty')}>没有匹配的材料</div> : null}
            </>}
          </>)}
          {group('documents', '文档', showDocument
            ? item({ type: 'document', key: 'requirement-spec' }, '需求文档', requirementsConfirmed ? '已确认' : '草稿')
            : <div className={cx('outline-empty')}>没有匹配的文档</div>)}
          {group('designs', 'UI 设计稿', <>
            {showDesignList ? item({ type: 'ui-design' }, '设计清单') : null}
            {filteredPages.map((page) => page.pageId
              ? item({ type: 'ui-design', pageId: page.pageId }, page.name || page.pageId, pageStatus(page.status)) : null)}
            {!showDesignList && filteredPages.length === 0
              ? <div className={cx('outline-empty')}>没有匹配的设计稿</div> : null}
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
                  <div className={cx('design-artifact-actions')}>
                    <Button onClick={() => onSelect({ type: 'document', key: 'requirement-spec' })}>返回需求文档</Button>
                    {skipUiDesignVisible ? <Button disabled={skipUiDesignDisabled}
                      onClick={() => { if (!skipUiDesignDisabled) void onSkipUiDesign?.() }}>{skipUiDesignLabel}</Button> : null}
                    {conversationAction}
                  </div>
                </div>
              </div>
            ) : (
              <>
                <div><h2>{title}</h2><Tag>{selection.type === 'material' ? '只读材料'
                  : requirementsConfirmed ? '已确认' : '待审阅'}</Tag></div>
                {conversationAction}
              </>
            )}
          </header>
          <div className={cx('design-artifact-scroll')}>
            {selection.type !== 'material' ? <div className={cx('design-artifact-progress')}>
              <DesignProgressStrip requirementsConfirmed={requirementsConfirmed} designsConfirmed={designsConfirmed}
                pages={pages} workflow={workflow} />
            </div> : null}
            {notice}
            {selection.type === 'material' ? <RequirementMaterialPanel applicationId={applicationId}
              workspaceRoot={workspaceRoot} materialId={selection.materialId} /> : <>
              {designActivityVisible ? <PlanningWorkflowActivity workflow={workflow} /> : null}
              {selection.type === 'ui-design' && !selection.pageId && !designListInConfirmation ? (
                pages.length ? <section className={cx('design-artifact-page-list')} aria-label="页面设计状态清单">
                  {pages.map((page) => page.pageId ? <div key={page.pageId}>
                    <span>{page.name || page.pageId}</span><Tag>{pageStatus(page.status)}</Tag>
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

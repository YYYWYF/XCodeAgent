import { Button } from 'antd'
import type { ReactElement, ReactNode } from 'react'
import { useCallback, useState } from 'react'
import type { WorkflowRunPayload } from '../../../../typings'
import { cx } from '../../../../utils'
import ApplicationOutline from '../ApplicationOutline'
import type { ApplicationOutlineProps } from '../ApplicationOutline'
import EndpointArtifactOverview from './EndpointArtifactOverview'
import EntityInfoPanel from '../EntityInfoPanel'
import type { EndpointRecoveryReporter } from '../../hooks/useEndpointDesignRecovery'
import './DevelopmentArtifactsPanel.less'
import ArtifactDocument from './ArtifactDocument'
import ArtifactMenu from './ArtifactMenu'
import PageArtifactOverview from './PageArtifactOverview'
import type { DevelopmentServiceStatus } from '../../hooks/useDevelopmentPreview'
import PageArtifactDesign from './PageArtifactDesign'
import type { PageDesign } from './usePageDesign'
import type { WorkbenchArtifactView } from '../ApplicationOutline/workbenchArtifactBadge'
import type {
  PageDevelopmentRequest,
  PageDevelopmentRuntime
} from '../../../../service/pageArtifacts'

type Props = ApplicationOutlineProps & {
  theme: 'light' | 'dark'
  layoutControl?: ReactElement
  useBuiltinDatabase?: boolean
  initialEntityTab?: 'fields' | 'database'
  onBackToFieldMapping?: () => void
  onEndpointRecovery?: EndpointRecoveryReporter
  detailLabel?: string
  apiTarget?: { apiContractId: string; endpointId: string }
  workspaceRoot?: string
  apiDesignRefreshKey?: number
  pageArtifactRefreshKey?: string
  pageArtifactWorkflow?: WorkflowRunPayload
  initialUiDesignPageId?: string
  technicalPlanning?: ReactNode
  onPreviewArtifactPage?: (path: string) => void
  previewPrompt?: DevelopmentServiceStatus
  onShowArtifactFiles: (path?: string) => void
  onReturnToStage?: (phase: 'product' | 'planning') => void
  pageDesign: PageDesign
  transferDisabledReason?: string
  onConfigureApi?: (target: { apiContractId: string; endpointId: string; label?: string }) => void
  onDevelopmentAction: (
    request: PageDevelopmentRequest,
    label: string,
    stage?: PageDevelopmentRuntime['stage']
  ) => Promise<boolean>
  onConfirmPagePlan: (pageId: string, label: string) => void
  onShowPageTaskDetails: (pageId: string, label: string) => void
  onConfirmEndpointPlan: (target: { apiContractId: string; endpointId: string }, label: string) => void
  onModifyEndpoint: (target: { apiContractId: string; endpointId: string }, label: string) => Promise<void>
  onModifyContract?: (target: { apiContractId: string; endpointId: string }, label: string) => Promise<void>
  onShowEndpointDetails: (target: { apiContractId: string; endpointId: string }) => void
  onDebugEndpoint: (target: { apiContractId: string; endpointId: string }) => void
  onModifyPage: (pageId: string, label: string) => Promise<void>
  generationDetailsDisabledReason?: string
  developmentDisabledReason?: string
  pageDevelopmentRuntime?: PageDevelopmentRuntime
  onStopDevelopment?: (runId?: string) => Promise<boolean>
  stoppingDevelopment?: boolean
  onUnitTestDecisionVisibilityChange?: (visible: boolean) => void
}

/** 并排展示产物菜单与接口、实体详情，菜单选择不改变开发工作流。 */
export default function DevelopmentArtifactsPanel({
  theme,
  layoutControl,
  useBuiltinDatabase,
  initialEntityTab,
  onBackToFieldMapping,
  detailLabel,
  apiTarget,
  workspaceRoot,
  apiDesignRefreshKey,
  pageArtifactRefreshKey,
  pageArtifactWorkflow,
  initialUiDesignPageId,
  technicalPlanning,
  onPreviewArtifactPage,
  previewPrompt,
  onShowArtifactFiles,
  onReturnToStage,
  pageDesign,
  transferDisabledReason,
  onConfigureApi,
  onEndpointRecovery,
  onDevelopmentAction,
  onConfirmPagePlan,
  onShowPageTaskDetails,
  onModifyPage,
  onConfirmEndpointPlan, onModifyEndpoint, onModifyContract, onShowEndpointDetails, onDebugEndpoint,
  generationDetailsDisabledReason,
  developmentDisabledReason,
  pageDevelopmentRuntime,
  onStopDevelopment,
  stoppingDevelopment,
  onUnitTestDecisionVisibilityChange,
  ...outlineProps
}: Props): ReactElement {
  const [statusSnapshot, setStatusSnapshot] = useState<{
    workspaceRoot?: string; refreshKey?: string; artifacts: ApplicationOutlineProps['developmentArtifacts'];
    view: WorkbenchArtifactView
  }>()
  const artifacts = outlineProps.developmentArtifacts
  const frontendOnly = Boolean(outlineProps.frontendOnly)
  /** 只保存当前浏览产物的展示投影，工作区或正式状态刷新后不沿用旧回执。 */
  const reportStatus = useCallback((view: WorkbenchArtifactView): void => {
    setStatusSnapshot({ workspaceRoot, refreshKey: pageArtifactRefreshKey, artifacts, view })
  }, [workspaceRoot, pageArtifactRefreshKey, artifacts])
  const selectedEntity = outlineProps.entities.find(
    (entity) => entity.id === outlineProps.selectedEntityId
  )
  const selectedPage = outlineProps.pages.find((page) => page.pageId === outlineProps.selectedPageId)
  const endpointContract = apiTarget ? outlineProps.apiContracts.find((contract) =>
    contract.endpoints.some((endpoint) => (endpoint.apiContractId || contract.id) === apiTarget.apiContractId &&
      endpoint.id === apiTarget.endpointId)) : undefined
  const selectedEndpoint = endpointContract?.endpoints.find((endpoint) => endpoint.id === apiTarget?.endpointId)
  const view = statusSnapshot?.workspaceRoot === workspaceRoot &&
    statusSnapshot?.refreshKey === pageArtifactRefreshKey && statusSnapshot?.artifacts === artifacts
    ? statusSnapshot?.view : undefined
  const currentArtifactStatus: WorkbenchArtifactView | undefined = apiTarget
    ? { target: apiTarget, progress: artifacts?.endpoints[apiTarget.apiContractId]?.[apiTarget.endpointId],
      ...(view?.target.apiContractId === apiTarget.apiContractId && view.target.endpointId === apiTarget.endpointId ? view : {}),
      runtime: pageDevelopmentRuntime }
    : selectedPage ? { target: { pageId: selectedPage.pageId }, progress: artifacts?.pages[selectedPage.pageId],
      ...(view?.target.pageId === selectedPage.pageId ? view : {}), runtime: pageDevelopmentRuntime } : undefined
  return (
    <div className={cx('development-artifacts-panel')}>
      <ArtifactMenu layoutControl={layoutControl}>
        <ApplicationOutline {...outlineProps} currentArtifactStatus={currentArtifactStatus} />
      </ArtifactMenu>
      <section
        aria-label={detailLabel ? `${detailLabel}详情` : '应用产物详情'}
        className={cx('development-artifacts-detail')}
      >
        {onBackToFieldMapping && <Button className={cx('development-artifacts-return')} onClick={onBackToFieldMapping}>返回字段映射</Button>}
        {outlineProps.selectedDocumentKey === 'technical-plan' && technicalPlanning ? technicalPlanning : outlineProps.selectedDocumentKey && workspaceRoot ? (
          <ArtifactDocument
            key={`${workspaceRoot}:${outlineProps.selectedDocumentKey}`}
            workspaceRoot={workspaceRoot}
            documentKey={outlineProps.selectedDocumentKey}
            catalogLoading={!outlineProps.documentsOnly && outlineProps.planningCatalogStatus?.loading}
            frontendOnly={frontendOnly}
            initialUiDesignPageId={initialUiDesignPageId}
          />
        ) : !frontendOnly && apiTarget && workspaceRoot && onConfigureApi ? (
          <EndpointArtifactOverview key={`${workspaceRoot}:${apiTarget.apiContractId}:${apiTarget.endpointId}`}
            onReturnToStage={onReturnToStage}
            workspaceRoot={workspaceRoot} target={apiTarget} refreshKey={pageArtifactRefreshKey}
            onStatusChange={reportStatus}
            mappingRefreshKey={apiDesignRefreshKey} catalogLoading={outlineProps.planningCatalogStatus?.loading}
            changeStatus={selectedEndpoint?.changeStatus || (endpointContract?.changeStatus === 'deleted' ? 'deleted' : undefined)}
            runtime={pageDevelopmentRuntime} disabledReason={developmentDisabledReason}
            onStopDevelopment={onStopDevelopment} stoppingDevelopment={stoppingDevelopment}
            modificationDisabledReason={transferDisabledReason} generationDetailsDisabledReason={generationDetailsDisabledReason}
            onUnitTestDecisionVisibilityChange={onUnitTestDecisionVisibilityChange}
            onRecovery={onEndpointRecovery} onAction={onDevelopmentAction} onConfirmPlan={onConfirmEndpointPlan}
            onModify={onModifyEndpoint} onModifyContract={onModifyContract}
            onShowDetails={onShowEndpointDetails} onConfigure={onConfigureApi}
            onDebug={onDebugEndpoint} onShowFiles={onShowArtifactFiles} />
        ) : selectedPage && workspaceRoot && pageDesign.previewing && pageDesign.pageId === selectedPage.pageId ? (
          <PageArtifactDesign key={`${workspaceRoot}:${selectedPage.pageId}`} design={pageDesign} />
        ) : selectedPage && workspaceRoot ? (
          <PageArtifactOverview
            onReturnToStage={onReturnToStage}
            key={`${workspaceRoot}:${selectedPage.pageId}`}
            workspaceRoot={workspaceRoot}
            pageId={selectedPage.pageId}
            frontendOnly={frontendOnly}
            catalog={outlineProps}
            onStatusChange={reportStatus}
            changeStatus={selectedPage.changeStatus}
            refreshKey={pageArtifactRefreshKey}
            workflow={pageArtifactWorkflow}
            catalogLoading={outlineProps.planningCatalogStatus?.loading}
            runtime={pageDevelopmentRuntime}
            onStopDevelopment={onStopDevelopment} stoppingDevelopment={stoppingDevelopment}
            onUnitTestDecisionVisibilityChange={onUnitTestDecisionVisibilityChange}
            onConfigureApi={onConfigureApi}
            developmentDisabledReason={developmentDisabledReason}
            onDevelopmentAction={onDevelopmentAction}
            onConfirmPlan={(pageId) => onConfirmPagePlan(pageId, selectedPage.label)}
            onShowGenerationDetails={() => onShowPageTaskDetails(selectedPage.pageId, selectedPage.label)}
            onModifyPage={() => onModifyPage(selectedPage.pageId, selectedPage.label)}
            modificationDisabledReason={transferDisabledReason}
            generationDetailsDisabledReason={generationDetailsDisabledReason}
            onPreviewPage={onPreviewArtifactPage}
            previewPrompt={previewPrompt}
            onShowDesign={pageDesign.show}
            onShowFiles={onShowArtifactFiles}
            onEndpointSelect={(endpoint) => outlineProps.onApiEndpointSelect({
              apiContractId: endpoint.apiContractId,
              endpointId: endpoint.endpointId,
              endpointKey: `${endpoint.apiContractId}:${endpoint.endpointId}`,
              label: endpoint.name
            })}
          />
        ) : !frontendOnly && selectedEntity ? (
          <EntityInfoPanel
            entity={selectedEntity}
            theme={theme}
            workspaceRoot={workspaceRoot}
            useBuiltinDatabase={useBuiltinDatabase}
            initialTab={initialEntityTab}
          />
        ) : (
          <div aria-atomic="true" className={cx('development-artifacts-placeholder')} role="status">
            <h3>{frontendOnly ? '请选择左侧页面' : detailLabel || '请选择应用产物'}</h3>
            <p>
              {frontendOnly
                ? '纯前端模式仅支持页面开发，请在左侧选择文档或页面查看详情。'
                : detailLabel ? '详情内容待设计' : '点击左侧菜单查看详情'}
            </p>
          </div>
        )}
      </section>
    </div>
  )
}

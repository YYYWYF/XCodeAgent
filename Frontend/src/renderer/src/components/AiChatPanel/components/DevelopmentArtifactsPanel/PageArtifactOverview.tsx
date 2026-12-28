import { Alert, Button, Spin, Tag, message } from 'antd'
import {
  FileTextOutlined,
  ReloadOutlined,
  PictureOutlined,
  ArrowUpOutlined,
  PlayCircleOutlined
} from '@ant-design/icons'
import { useEffect, useMemo, useState, type ReactElement } from 'react'
import { cx } from '../../../../utils'
import type { WorkflowBuildExecutionSlice, WorkflowRunPayload } from '../../../../typings'
import type { PageArtifactEndpoint } from '../../../../service/pageArtifacts'
import type {
  PageDevelopmentRequest,
  PageDevelopmentFlow as DevelopmentFlow,
  PageDevelopmentRuntime
} from '../../../../service/pageArtifacts'
import { usePageArtifactOverview } from '../../hooks/usePageArtifactOverview'
import { workbenchWorkflowRunning } from '../../workbenchRunPresentation'
import PageDevelopmentFlow from './PageDevelopmentFlow'
import PageArtifactDescription, { PageArtifactSummary } from './PageArtifactDescription'
import PageArtifactDetailHeader from './PageArtifactDetailHeader'
import { PageAcceptanceCriteria, PageRelatedEntities } from './PageArtifactSections'
import type { ApplicationOutlineProps } from '../ApplicationOutline'
import PageArtifactFiles from './PageArtifactFiles'
import PageArtifactEndpoints from './PageArtifactEndpoints'
import PageArtifactTasks from './PageArtifactTasks'
import PageModificationEntry from './PageModificationEntry'
import FrontendDesignPreview from './FrontendDesignPreview'
import PagePreviewButton from './PagePreviewButton'
import type { DevelopmentServiceStatus } from '../../hooks/useDevelopmentPreview'
import { developmentBadgeFlow, developmentIssue, type DevelopmentIssue } from './PageDevelopmentIssue'
import type { ApiDesignConfigTarget } from '../WorkflowRunCard/ApiDesignConfigModal'
import { WorkbenchChangeBadge, type WorkbenchChangeStatus } from '../ApplicationOutline/WorkbenchChangeBadge'
import './PageArtifactOverview.less'
import { useDeletionDevelopment } from './useDeletionDevelopment'
import './PageArtifactDescriptionView.less'

type Props = {
  catalog: Pick<ApplicationOutlineProps, 'pages' | 'entities' | 'outlineLocked' | 'onPageSelect' | 'onEntitySelect'>
  workspaceRoot: string
  pageId: string
  /** 纯前端模式下隐藏关联实体，并将关联接口改为只读展示。 */
  frontendOnly?: boolean
  changeStatus?: WorkbenchChangeStatus
  onPrerequisitesChecked?: () => void
  refreshKey?: string
  workflow?: WorkflowRunPayload
  catalogLoading?: boolean
  onPreviewPage?: (path: string) => void
  previewPrompt?: DevelopmentServiceStatus
  onShowDesign: (pageId: string) => void
  onShowFiles: (path?: string) => void
  onReturnToStage?: (phase: 'product' | 'planning') => void
  onEndpointSelect: (endpoint: PageArtifactEndpoint) => void
  runtime?: PageDevelopmentRuntime
  onStopDevelopment?: (runId?: string) => Promise<boolean>
  stoppingDevelopment?: boolean
  developmentDisabledReason?: string
  onDevelopmentAction: (
    request: PageDevelopmentRequest,
    label: string,
    stage?: PageDevelopmentRuntime['stage']
  ) => Promise<boolean>
  onConfirmPlan: (pageId: string) => void
  onShowGenerationDetails: () => void
  onModifyPage: () => Promise<void>
  modificationDisabledReason?: string
  generationDetailsDisabledReason?: string
  onUnitTestDecisionVisibilityChange?: (visible: boolean) => void
  onConfigureApi?: (target: ApiDesignConfigTarget) => void
}

/** 展示页面开发概览，并用当前 Build 的 AG-UI 快照同步任务状态。 */
export default function PageArtifactOverview({
  catalog,
  workspaceRoot,
  pageId,
  frontendOnly = false,
  changeStatus,
  onPrerequisitesChecked,
  refreshKey,
  workflow,
  catalogLoading,
  onPreviewPage,
  previewPrompt,
  onShowDesign,
  onShowFiles,
  onReturnToStage,
  onEndpointSelect,
  runtime,
  onStopDevelopment,
  stoppingDevelopment,
  developmentDisabledReason,
  onDevelopmentAction,
  onConfirmPlan,
  onShowGenerationDetails,
  onModifyPage,
  modificationDisabledReason,
  generationDetailsDisabledReason,
  onUnitTestDecisionVisibilityChange,
  onConfigureApi
}: Props): ReactElement {
  const [showDescription, setShowDescription] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [actionError, setActionError] = useState<DevelopmentIssue>()
  const { overview, error, loading, refreshing, reload, checkPrerequisites } = usePageArtifactOverview(
    workspaceRoot,
    pageId,
    refreshKey,
    catalogLoading
  )
  const deletion = useDeletionDevelopment({ overview, target: { pageId }, name: overview?.page.name,
    runtime, disabledReason: developmentDisabledReason, refreshing, error, reload,
    refreshOutline: onPrerequisitesChecked, onAction: onDevelopmentAction })
  const issue = deletion ? deletion.flowProps.issue : actionError
  const badgeFlow = useMemo(() => developmentBadgeFlow(overview?.flow, issue), [overview?.flow, issue])
  useEffect(() => {
    // 已有正文时刷新失败只短暂提示；同一错误持续期间不重复弹出。
    if (overview && error) message.error(error)
  }, [overview, error])
  if (loading && !overview)
    return (
      <div className={cx('development-artifacts-placeholder')} role="status">
        <Spin />
        <p>正在读取页面开发概览…</p>
      </div>
    )
  if (!overview)
    return (
      <div className={cx('page-artifact-overview')}>
        <Alert
          showIcon
          type="error"
          message="页面概览读取失败"
          description={error}
          action={<Button onClick={reload}>重新读取</Button>}
        />
      </div>
    )
  const { page, endpoints, files, issues } = overview
  const pagePath = page.path || (deletion && catalog.pages.find((item) => item.pageId === pageId)?.path)
  // 概览按工作区和页面挂载。下钻复用同一份数据，切页时自动回到新页面的概览。
  if (showDescription && !deletion) {
    return (
      <article className={cx('page-artifact-description-view')} aria-label={page.name + ' · 页面说明'}>
        <PageArtifactDetailHeader name={page.name} caption="页面说明" onBack={() => setShowDescription(false)} />
        <PageArtifactDescription page={page} catalog={catalog} accessError={issues.access} />
      </article>
    )
  }
  const processTarget = { workspaceRoot, type: 'page' as const, targetId: pageId }
  const liveBuild = workflow?.summary.phase === 'build' && workbenchWorkflowRunning(workflow)
    ? (workflow.state?.buildExecutionSlice as WorkflowBuildExecutionSlice | undefined)
    : undefined
  /** 点击后立即禁用重复提交，操作成功与否仍以服务端流和当前文件为准。 */
  const act = async (restart = false, decision?: 'run' | 'skip', retryFailedTasks = false,
    currentFlow = overview.flow, reviewVerificationId?: string, retryAdvice?: string): Promise<boolean> => {
    const action = restart ? 'restart' : retryFailedTasks ? 'retry_failed_tasks' : currentFlow?.action
    if (!action || submitting || runtime || developmentDisabledReason) return false
    // 顶部开发入口与修改、新建会话共用会话锁，不阻断当前流程内部的确认或继续。
    if (restart && modificationDisabledReason) return false
    const draft = currentFlow?.confirmation?.draftIdentity
    if (action === 'confirm' && currentFlow?.status !== 'awaiting_confirmation') return false
    if ((action === 'confirm' || action === 'regenerate') &&
      (refreshing || error || !draft?.planningRunId || !draft.draftDigest)) return false
    setSubmitting(true)
    setActionError(undefined)
    try {
      const completed = await onDevelopmentAction(
        {
          pageId,
          action,
          ...(retryFailedTasks || (action === 'redevelop' && currentFlow?.failureOrigin === 'task_plan')
            ? { sourceRunId: overview.buildExecutionRunId || '' } : {}),
          ...(action === 'verify' && (reviewVerificationId
            ? { reviewVerificationId } : { verificationDecision: decision ?? 'run' })),
          ...(action === 'unit_test' && decision ? { unitTestDecision: decision } : {}),
          ...(action === 'verify' && retryAdvice?.trim() ? { retryAdvice: retryAdvice.trim() } : {}),
          ...(action === 'regenerate' || action === 'confirm' ? draft : {})
        },
        page.name,
        restart ? (frontendOnly ? 'planning' : 'prerequisites') : currentFlow?.stage
      )
      return completed
    } catch (reason) {
      // 生成及单测失败留在所属步骤，避免一次性提示消失后只剩操作按钮。
      const fallbackStage = frontendOnly ? 'planning' : 'prerequisites'
      const issue = developmentIssue(reason, restart ? fallbackStage : currentFlow?.stage || fallbackStage, restart)
      if ((action === 'confirm' || action === 'regenerate') && issue.stage === 'planning')
        setActionError({ ...issue, confirmationDigest: draft?.draftDigest })
      else if (issue.stage === 'planning' || issue.stage === 'feature_verification' || issue.stage === 'unit_test') setActionError(issue)
      else message.error(issue.message)
      return false
    } finally {
      setSubmitting(false)
      reload()
    }
  }
  /** 明确检测通过后沿最新成果继续生成；已有计划仍停在原确认门。 */
  const checkAndGenerate = async (): Promise<boolean> => {
    const checked = await checkPrerequisites()
    if (!checked) return false
    onPrerequisitesChecked?.()
    const next: DevelopmentFlow | undefined = checked.flow
    if (checked.progress?.prerequisiteStatus !== 'passed' || next?.stage !== 'planning' ||
      !next.action || !['generate', 'continue_generation', 'regenerate', 'redevelop'].includes(next.action)) return true
    return act(false, undefined, false, next)
  }
  return (
    <article className={cx('page-artifact-overview', 'page-artifact-compact')} aria-label={page.name + '开发概览'}>
      <p className={cx('page-artifact-breadcrumb')}>
        页面 <span>/</span> {page.name}
      </p>
      <header className={cx('page-artifact-heading')}>
        <span className={cx('page-artifact-page-icon')}>
          <FileTextOutlined />
        </span>
        <div className={cx('page-artifact-identity')}>
          <div className={cx('page-artifact-title')}>
            <h2>{page.name}</h2>
            <WorkbenchChangeBadge status={changeStatus} progress={overview.progress}
              flow={badgeFlow} runtime={runtime} />
            {page.confirmationStatus !== 'confirmed' && (
              <Tag>
                {page.confirmationStatus === 'pending_user_confirmation'
                  ? '页面定义待确认'
                  : page.confirmationStatus
                    ? '页面定义：' + page.confirmationStatus
                    : '页面定义确认状态未记录'}
              </Tag>
            )}
          </div>
          <p className={cx('page-artifact-path')}>{pagePath || '页面路径未记录'}</p>
        </div>
        <div className={cx('page-artifact-actions')}>
          {deletion ? deletion.header : <>
          <Button
            className={cx('page-artifact-start-development')}
            icon={<PlayCircleOutlined />}
            aria-label="从头开发当前页面"
            title={modificationDisabledReason || developmentDisabledReason || (frontendOnly ? '从头开发当前页面' : '从前置检查开始开发当前页面')}
            disabled={Boolean(runtime || modificationDisabledReason || developmentDisabledReason) || submitting}
            loading={submitting}
            onClick={() => {
              void act(true)
            }}
          >
            开发
          </Button>
          <PageModificationEntry onOpen={onModifyPage}
            disabledReason={modificationDisabledReason || developmentDisabledReason ||
              (runtime ? '当前页面正在开发，请等待停止或完成。' : undefined)} />
          <Button icon={<PictureOutlined />} onClick={() => onShowDesign(page.id)}>
            查看设计稿
          </Button>
          <FrontendDesignPreview key={`${workspaceRoot}:${pageId}:${overview.flow?.action === 'confirm'}:${overview.flow?.confirmation?.frontendDesignDigest ?? ''}`}
            workspaceRoot={workspaceRoot} pending={overview.flow?.action === 'confirm'}
            designDigest={overview.flow?.confirmation?.frontendDesignDigest} />
          <PagePreviewButton path={page.path} name={page.name} prompt={previewPrompt} onPreview={onPreviewPage} />
          <Button icon={<ReloadOutlined />} aria-label="刷新页面开发概览" onClick={reload} />
          </>}
        </div>
      </header>
      {deletion ? deletion.summary : <PageArtifactSummary page={page} accessError={issues.access} onOpen={() => setShowDescription(true)} />}
      <div className={cx('page-artifact-main')}>
        {issues.progress ? (
          <Alert
            className={cx('page-artifact-status-notice')}
            type="warning"
            showIcon
            message={issues.progress}
          />
        ) : null}
        {overview.flow && (
          <PageDevelopmentFlow
            onReturnToStage={onReturnToStage}
            frontendOnly={frontendOnly}
            issue={issue}
            deletion={deletion?.flowProps.deletion}
            processTarget={processTarget}
            flow={deletion?.flowProps.flow ?? overview.flow}
            criteria={page.acceptanceCriteria}
            progress={overview.progress || undefined}
            runtime={runtime}
            onStop={onStopDevelopment} stopping={stoppingDevelopment}
            disabledReason={developmentDisabledReason}
            planControls={{ onAdjust: () => onConfirmPlan(pageId), refreshing, error, reload,
              onRegenerate: () => {
                if (overview.flow) void act(false, undefined, false, { ...overview.flow, action: 'regenerate' })
              } }}
            submitting={deletion?.flowProps.submitting ?? submitting}
            failedTaskRetry={overview.flow.action === 'continue_build' && overview.buildExecutionRunId &&
              overview.tasks.some((task) => task.status === 'failed' && task.retryable) ? {
                count: overview.tasks.filter((task) => task.status === 'failed' && task.retryable).length,
                onRetry: () => { void act(false, undefined, true) }
              } : undefined}
            onReviewVerification={(id) => { void act(false, undefined, false, overview.flow, id) }}
            onVerificationDecision={(decision, advice) => act(false, decision, false, overview.flow, undefined, advice)}
            onUnitTestDecision={(decision) => act(false, decision)}
            onUnitTestDecisionVisibilityChange={onUnitTestDecisionVisibilityChange}
            prerequisiteBinding={overview.prerequisites?.designs.length ? {
              designs: overview.prerequisites.designs,
              target: { type: 'page', id: pageId },
              onConfigure: onConfigureApi,
              onConfirm: checkAndGenerate
            } : undefined}
            onAction={deletion?.flowProps.onAction ?? (() => {
              void act(overview.flow?.action !== 'confirm' && overview.flow?.stage !== 'feature_verification' && actionError?.restart)
            })}
          />
        )}
        {issues.prerequisites && <Alert showIcon type="error" message="前置检查详情读取失败"
          description={issues.prerequisites} action={<Button onClick={reload}>重新读取</Button>} />}
        {issues.flow && (
          <Alert
            type="error"
            message="开发流程读取失败"
            description={issues.flow}
            action={<Button onClick={reload}>重新读取</Button>}
          />
        )}
        {/* 入口只用于生成任务步骤的进度卡片，离开该步骤后立即隐藏。 */}
        {runtime?.stage === 'planning' && <div>
          <button
            type="button"
            className={cx('page-artifact-text-link')}
            aria-label="查看生成详情"
            title={generationDetailsDisabledReason}
            disabled={Boolean(generationDetailsDisabledReason)}
            onClick={onShowGenerationDetails}
          >
            查看生成详情 <ArrowUpOutlined />
          </button>
        </div>}
        <PageArtifactTasks overview={overview} runtime={runtime} liveBuild={deletion ? undefined : liveBuild}
          deletionIssue={deletion?.flowProps.issue} onReload={reload}
          disabled={Boolean(developmentDisabledReason) || submitting}
          onRetry={overview.flow?.action === 'continue_build' && overview.buildExecutionRunId
            ? (taskId, retryAdvice) => onDevelopmentAction({ pageId, action: 'retry_task', taskId,
                sourceRunId: overview.buildExecutionRunId || '', ...(retryAdvice ? { retryAdvice } : {}) },
              page.name, 'build') : undefined} />
        {!deletion && <PageAcceptanceCriteria criteria={page.acceptanceCriteria} processTarget={processTarget}
          flow={overview.flow} runtime={runtime} />}
        <div className={cx('page-relations')}>
          {!deletion && <PageArtifactEndpoints endpoints={endpoints} error={issues.endpoints}
            readOnly={frontendOnly} onSelect={onEndpointSelect} onReload={reload} />}
          {!deletion && !frontendOnly && (
            <PageRelatedEntities entities={overview.entities} catalog={catalog} error={issues.entities} onReload={reload} />
          )}
          <PageArtifactFiles files={files} error={issues.tasks} onShowFiles={onShowFiles} />
        </div>
      </div>
    </article>
  )
}

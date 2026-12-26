import { Alert, Button, Spin, Tag, message } from 'antd'
import {
  ApiOutlined, ArrowUpOutlined, CodeOutlined, FileTextOutlined, PlayCircleOutlined,
  RightOutlined, SafetyOutlined, SwapOutlined
} from '@ant-design/icons'
import { useEffect, useMemo, useState, type ReactElement } from 'react'
import type { PageDevelopmentRequest, PageDevelopmentRuntime } from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import { useEndpointArtifactOverview } from '../../hooks/usePageArtifactOverview'
import { useEndpointDesignDetail } from '../../hooks/useEndpointDesignDetail'
import type { EndpointRecoveryReporter } from '../../hooks/useEndpointDesignRecovery'
import { endpointDesignSummary } from '../EndpointDesignResult/endpointDesignResultModel'
import { authenticationLabel } from '../DocPanel/TechnicalPlanDocPanelData'
import { WorkbenchChangeBadge, type WorkbenchChangeStatus } from '../ApplicationOutline/WorkbenchChangeBadge'
import PageDevelopmentFlow from './PageDevelopmentFlow'
import PageModificationEntry from './PageModificationEntry'
import EndpointContract from './EndpointContract'
import { developmentBadgeFlow, developmentIssue, type DevelopmentIssue } from './PageDevelopmentIssue'
import PageArtifactTasks from './PageArtifactTasks'
import PageArtifactFiles from './PageArtifactFiles'
import './PageArtifactOverview.less'
import './PageArtifactDescription.less'
import './EndpointArtifactOverview.less'
import { useDeletionDevelopment } from './useDeletionDevelopment'

type Target = { apiContractId: string; endpointId: string }
type Props = {
  workspaceRoot: string
  target: Target
  refreshKey?: string
  mappingRefreshKey?: number
  catalogLoading?: boolean
  changeStatus?: WorkbenchChangeStatus
  onPrerequisitesChecked?: () => void
  runtime?: PageDevelopmentRuntime
  onStopDevelopment?: (runId?: string) => Promise<boolean>
  stoppingDevelopment?: boolean
  disabledReason?: string
  modificationDisabledReason?: string
  generationDetailsDisabledReason?: string
  onUnitTestDecisionVisibilityChange?: (visible: boolean) => void
  onRecovery?: EndpointRecoveryReporter
  onAction: (request: PageDevelopmentRequest, label: string, stage?: PageDevelopmentRuntime['stage']) => Promise<boolean>
  onConfirmPlan: (target: Target, label: string) => void
  onModify: (target: Target, label: string) => Promise<void>
  onModifyContract?: (target: Target, label: string) => Promise<void>
  onShowDetails: (target: Target) => void
  onConfigure: (target: Target & { label?: string }) => void
  onDebug: (target: Target) => void
  onShowFiles: (path?: string) => void
  onReturnToStage?: (phase: 'product' | 'planning') => void
}

/** 展示接口功能、开发步骤、任务和关联文件，并提供打开右侧映射面板的入口。 */
export default function EndpointArtifactOverview({
  workspaceRoot, target, refreshKey, mappingRefreshKey, catalogLoading, changeStatus, onPrerequisitesChecked,
  runtime, disabledReason, modificationDisabledReason, generationDetailsDisabledReason,
  onStopDevelopment, stoppingDevelopment,
  onUnitTestDecisionVisibilityChange, onRecovery, onAction, onConfirmPlan,
  onModify, onModifyContract, onShowDetails, onConfigure, onDebug, onShowFiles, onReturnToStage
}: Props): ReactElement {
  const { overview, error, loading, refreshing, reload, checkPrerequisites } = useEndpointArtifactOverview(workspaceRoot, target, refreshKey, catalogLoading)
  const deletion = useDeletionDevelopment({ overview, target, name: overview?.endpoint.name, runtime,
    disabledReason, refreshing, error, reload, refreshOutline: onPrerequisitesChecked, onAction })
  // 只有开发阶段下钻查看正式契约，其余阶段仍展示原来的映射摘要。
  const mapping = useEndpointDesignDetail(workspaceRoot,
    onModifyContract || changeStatus === 'deleted' || overview?.deletion ? undefined : target, mappingRefreshKey, onRecovery)
  const [showContract, setShowContract] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [actionError, setActionError] = useState<DevelopmentIssue>()
  const issue = deletion ? deletion.flowProps.issue : actionError
  const badgeFlow = useMemo(() => developmentBadgeFlow(overview?.flow, issue), [overview?.flow, issue])
  useEffect(() => {
    // 已有正文时刷新失败只短暂提示；同一错误持续期间不重复弹出。
    if (overview && error) message.error(error)
  }, [overview, error])
  const modifyReason = modificationDisabledReason || disabledReason || (runtime ? '当前接口正在开发，请等待停止或完成。' : undefined)
  if (showContract && onModifyContract && !overview?.deletion) return (
    <EndpointContract workspaceRoot={workspaceRoot} target={target} catalogLoading={catalogLoading}
      disabledReason={changeStatus === 'deleted' ? '当前接口待删除，不能修改契约。' : modifyReason}
      onBack={() => setShowContract(false)} onModify={onModifyContract} />
  )
  if (loading) return <div className={cx('development-artifacts-placeholder')} role="status">
    <Spin /><p>正在读取接口开发概览…</p>
  </div>
  if (!overview) return <div className={cx('page-artifact-overview')}>
    <Alert showIcon type="error" message="接口概览读取失败" description={error}
      action={<Button onClick={reload}>重新读取</Button>} />
  </div>
  const { endpoint, flow, progress, issues } = overview
  const { contractSummary } = endpoint
  const detail = mapping.detail
  const summary = detail ? endpointDesignSummary(detail) : undefined
  // 编排说明包含完整执行步骤，仅在映射面板展示，概览使用契约摘要。
  const isComposition = Boolean(detail?.design?.composition)
  const description = String((!isComposition && detail?.design?.implementationDescription) || endpoint.summary || '接口功能尚未记录。')
  /** 当前操作携带完整接口身份；精确草稿确认在右侧完成，成功前不修改进度。 */
  const act = async (restart = false, unitTestDecision?: 'run' | 'skip', retryFailedTasks = false,
    currentFlow = flow): Promise<boolean> => {
    const action = restart ? 'restart' : retryFailedTasks ? 'retry_failed_tasks' : currentFlow?.action
    if (!action || submitting || runtime || disabledReason) return false
    // 顶部开发入口与修改、新建会话共用会话锁，不阻断当前流程内部的确认或继续。
    if (restart && modificationDisabledReason) return false
    if (action === 'confirm') { onConfirmPlan(target, endpoint.name); return true }
    setSubmitting(true)
    setActionError(undefined)
    try {
      const completed = await onAction({ ...target, action,
        ...(retryFailedTasks || (action === 'redevelop' && currentFlow?.failureOrigin === 'task_plan')
          ? { sourceRunId: overview.buildExecutionRunId || '' } : {}),
        ...(unitTestDecision ? { unitTestDecision } : {}),
        ...(action === 'regenerate' ? currentFlow?.confirmation?.draftIdentity : {}) }, endpoint.name,
      restart ? 'prerequisites' : currentFlow?.stage)
      return completed
    } catch (reason) {
      // 与页面一致保留生成及单测失败，刷新概览不能清除本次错误原因。
      const issue = developmentIssue(reason, restart ? 'prerequisites' : currentFlow?.stage || 'prerequisites', restart)
      if (issue.stage === 'planning' || issue.stage === 'unit_test') setActionError(issue)
      else message.error(issue.message)
      return false
    } finally { setSubmitting(false); reload() }
  }
  /** 明确检测通过后沿最新成果继续生成；已有计划仍停在原确认门。 */
  const checkAndGenerate = async (): Promise<boolean> => {
    const checked = await checkPrerequisites()
    if (!checked) return false
    onPrerequisitesChecked?.()
    const next = checked.flow
    if (checked.progress?.prerequisiteStatus !== 'passed' || next?.stage !== 'planning' ||
      !next.action || !['generate', 'continue_generation', 'regenerate', 'redevelop'].includes(next.action)) return true
    return act(false, undefined, false, next)
  }
  return (
    <article className={cx('page-artifact-overview', 'endpoint-artifact-overview', onModifyContract && 'page-artifact-compact')}
      aria-label={`${endpoint.name}开发概览`}>
      <p className={cx('page-artifact-breadcrumb')}>接口 <span>/</span> {endpoint.contractName} <span>/</span> {endpoint.name}</p>
      <header className={cx('page-artifact-heading')}>
        <span className={cx('page-artifact-page-icon')} aria-hidden="true">
          {onModifyContract ? <strong>{'{ }'}</strong> : <ApiOutlined />}
        </span>
        <div className={cx('page-artifact-identity')}>
          <div className={cx('page-artifact-title')}><h2>{endpoint.name}</h2>
            <WorkbenchChangeBadge status={changeStatus} progress={progress} flow={badgeFlow} runtime={runtime} /></div>
          <p className={cx('page-artifact-path')}>{onModifyContract
            ? `${endpoint.method} ${endpoint.path}`
            : <code>{endpoint.method} {endpoint.path}</code>}</p>
        </div>
        <div className={cx('page-artifact-actions')}>
          {deletion ? deletion.header : <>
          <Button className={cx('page-artifact-start-development')} icon={<PlayCircleOutlined />}
            aria-label="从头开发当前接口" disabled={Boolean(runtime || modificationDisabledReason || disabledReason) || submitting}
            title={modificationDisabledReason || disabledReason || '从前置检查开始开发当前接口'} loading={submitting}
            onClick={() => { void act(true) }}>开发</Button>
          <PageModificationEntry subject="接口" onOpen={() => onModify(target, endpoint.name)} disabledReason={modifyReason} />
          <Button icon={onModifyContract && <CodeOutlined />} onClick={() => onDebug(target)}>打开调试</Button>
          <Button icon={onModifyContract && <SwapOutlined />} onClick={() => onConfigure({ ...target, label: endpoint.name })}>打开字段映射</Button>
          </>}
        </div>
      </header>
      {deletion ? deletion.summary : onModifyContract ? (
        <section className={cx('page-artifact-summary')} aria-label="接口摘要">
          <p title={endpoint.summary}>{endpoint.summary || '接口功能尚未记录。'}</p>
          <div className={cx('page-artifact-summary-meta')}>
            {contractSummary ? <>
              <span><SafetyOutlined aria-hidden="true" />{authenticationLabel(contractSummary.authentication)}</span>
              <span>请求字段 {contractSummary.requestFieldCount}</span>
              <span>响应字段 {contractSummary.responseFieldCount}</span>
              <span>错误码 {contractSummary.errorCodeCount}</span>
            </> : <span>技术规划尚未确认</span>}
            <button type="button" className={cx('page-artifact-text-link')} onClick={() => setShowContract(true)}>
              查看完整 API 契约<RightOutlined aria-hidden="true" />
            </button>
          </div>
        </section>
      ) : <section className={cx('endpoint-artifact-description')} aria-label="API 功能">
        <header className={cx('page-artifact-section-heading')}><h3><FileTextOutlined /> API 功能</h3>
          {detail && <Tag>{detail.status === 'confirmed' ? '映射已确认' : detail.status === 'stale' ? '映射已失效' : '待设计'}</Tag>}
        </header>
        <div className={cx('endpoint-artifact-description-card')}>
          <p>{description}</p>
          <dl>
            <div><dt>API Contract</dt><dd><code>{endpoint.apiContractId}</code></dd></div>
            <div><dt>接口 ID</dt><dd><code>{endpoint.endpointId}</code></dd></div>
            {isComposition ? <div><dt>数据来源</dt><dd>业务编排</dd></div> : <>
              <div><dt>数据库操作</dt><dd>{detail ? String(detail.design?.databaseOperation || '无数据库映射') : '尚未读取'}</dd></div>
              <div><dt>映射数量</dt><dd>{summary ? `请求 ${summary.requestCount} 项 · 返回 ${summary.responseCount} 项` : '尚未读取'}</dd></div>
            </>}
          </dl>
        </div>
      </section>}
      <div className={cx('page-artifact-main')}>
        {(issues.progress || issues.flow) && <Alert showIcon type="warning" message={issues.progress || issues.flow} action={<Button onClick={reload}>重新读取</Button>} />}
        {flow && <PageDevelopmentFlow subject="接口" flow={deletion?.flowProps.flow ?? flow} issue={issue}
          deletion={deletion?.flowProps.deletion} progress={progress || undefined}
          onReturnToStage={onReturnToStage}
          processTarget={{ workspaceRoot, type: 'endpoint', targetId: target.endpointId, apiContractId: target.apiContractId }}
          runtime={runtime} disabledReason={disabledReason} submitting={deletion?.flowProps.submitting ?? submitting}
          failedTaskRetry={flow.action === 'continue_build' && overview.buildExecutionRunId &&
            overview.tasks.some((task) => task.status === 'failed' && task.retryable) ? {
              count: overview.tasks.filter((task) => task.status === 'failed' && task.retryable).length,
              onRetry: () => { void act(false, undefined, true) }
            } : undefined}
          onStop={onStopDevelopment} stopping={stoppingDevelopment}
          prerequisiteBinding={overview.prerequisites?.designs.length ? {
            designs: overview.prerequisites.designs,
            target: { type: 'endpoint', id: target.endpointId, apiContractId: target.apiContractId },
            onConfigure,
            onConfirm: checkAndGenerate
          } : undefined} onUnitTestDecision={(decision) => act(false, decision)}
          onUnitTestDecisionVisibilityChange={onUnitTestDecisionVisibilityChange}
          onAction={deletion?.flowProps.onAction ?? (() => { void act(actionError?.restart) })} />}
        {issues.prerequisites && <Alert showIcon type="error" message="前置检查详情读取失败"
          description={issues.prerequisites} action={<Button onClick={reload}>重新读取</Button>} />}
        {/* 与页面一致，入口只对应生成任务步骤的进度卡片。 */}
        {runtime?.stage === 'planning' && <button className={cx('page-artifact-text-link')} type="button" aria-label="查看生成详情"
          disabled={Boolean(generationDetailsDisabledReason)} title={generationDetailsDisabledReason}
          onClick={() => onShowDetails(target)}>查看生成详情 <ArrowUpOutlined /></button>}
        <PageArtifactTasks overview={overview} runtime={runtime} deletionIssue={deletion?.flowProps.issue} onReload={reload}
          disabled={Boolean(disabledReason) || submitting}
          onRetry={overview.flow?.action === 'continue_build' && overview.buildExecutionRunId
            ? (taskId, retryAdvice) => onAction({ ...target, action: 'retry_task', taskId,
                sourceRunId: overview.buildExecutionRunId || '', ...(retryAdvice ? { retryAdvice } : {}) },
              endpoint.name, 'build') : undefined} />
        <PageArtifactFiles files={overview.files} error={issues.tasks} onShowFiles={onShowFiles} />
      </div>
    </article>
  )
}

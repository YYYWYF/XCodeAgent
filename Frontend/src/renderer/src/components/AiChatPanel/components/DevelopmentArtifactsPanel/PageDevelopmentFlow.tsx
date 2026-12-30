import { Button } from 'antd'
import {
  ApartmentOutlined,
  CheckOutlined,
  InfoCircleOutlined,
  LoadingOutlined,
  MinusOutlined,
  ReloadOutlined
} from '@ant-design/icons'
import { useRef, useState, type ReactElement } from 'react'
import type { DevelopmentArtifactProgress } from '../../../../typings'
import type {
  PageArtifactOverview,
  PageDevelopmentFlow as Flow,
  PageDevelopmentRuntime
} from '../../../../service/pageArtifacts'
import { cx } from '../../../../utils'
import PageUnitTestDecision from './PageUnitTestDecision'
import PagePrerequisiteBinding, { type PagePrerequisiteBindingProps } from './PagePrerequisiteBinding'
import './PageDevelopmentFlow.less'
import type { DevelopmentProcessTarget } from '../../../../service/developmentProcess'
import { useDevelopmentProcess } from '../../hooks/useDevelopmentProcess'
import PageTaskPlanReview, { type PlanReviewControls } from './PageTaskPlanReview'
import RetryAdviceControls from '../RetryAdviceControls'
import FeatureVerification from './FeatureVerification'
import PageDevelopmentProcess from './PageDevelopmentProcess'
import PageDevelopmentIssue, { currentDevelopmentIssue, developmentFlowAfterIssue, type DevelopmentIssue } from './PageDevelopmentIssue'

import { ACTIONS, DELETION_STAGES, FAILURE_RECOVERY, STAGES, STATUS, awaitingModification, legacyProgressText, outdatedTaskPlan } from './pageDevelopmentFlowLabels'
import DevelopmentChanges from './DevelopmentChanges'
import { hasVerificationResult, verificationStepResult } from './verificationStatus'

/** 用文件成果绘制稳定步骤，仅以真实内存运行覆盖正在执行的提示。 */
export default function PageDevelopmentFlow({
  flow: savedFlow,
  deletion,
  criteria = [],
  subject = '页面',
  frontendOnly = false,
  progress,
  issue,
  runtime,
  processTarget,
  onStop,
  stopping,
  disabledReason,
  submitting,
  onReviewVerification,
  onVerificationDecision,
  onUnitTestDecision,
  onUnitTestDecisionVisibilityChange,
  prerequisiteBinding,
  planControls,
  failedTaskRetry,
  onReturnToStage,
  onAction
}: {
  flow: Flow
  deletion?: { confirming: boolean; related: string[]; recheck: boolean; cancel: () => void }
  criteria?: PageArtifactOverview['page']['acceptanceCriteria']
  subject?: '页面' | '接口'
  /** 纯前端模式下单元测试步骤文案收口为前端单元测试口径。 */
  frontendOnly?: boolean
  progress?: Pick<DevelopmentArtifactProgress, 'prerequisiteStatus' | 'unitTestStatus'> &
    Partial<Pick<DevelopmentArtifactProgress, 'initialDevelopmentStatus' | 'changeStatus' | 'changeReason'>>
  issue?: DevelopmentIssue
  runtime?: PageDevelopmentRuntime
  processTarget?: DevelopmentProcessTarget
  onStop?: (runId?: string) => Promise<boolean>
  stopping?: boolean
  disabledReason?: string
  submitting?: boolean
  onReviewVerification?: (id: string) => void
  onVerificationDecision?: (decision: 'run' | 'skip', advice?: string) => Promise<boolean>
  onUnitTestDecision?: (decision: 'run' | 'skip') => Promise<boolean>
  onUnitTestDecisionVisibilityChange?: (visible: boolean) => void
  prerequisiteBinding?: PagePrerequisiteBindingProps
  planControls?: PlanReviewControls
  failedTaskRetry?: { count: number; onRetry: () => void }
  onReturnToStage?: (phase: 'product' | 'planning') => void
  onAction: () => void
}): ReactElement {
  const flow = runtime ? savedFlow : developmentFlowAfterIssue(savedFlow, issue)
  const process = useDevelopmentProcess(deletion ? undefined : processTarget)
  const stopPendingRef = useRef(false)
  const [stopPending, setStopPending] = useState(false)
  const [stopError, setStopError] = useState('')
  /** 文字按钮复用原结束动作；等待真实回执，不能提前伪装成已停止。 */
  const stopExecution = async (): Promise<void> => {
    if (!onStop || stopping || stopPendingRef.current) return
    stopPendingRef.current = true
    setStopPending(true)
    setStopError('')
    try {
      if (!await onStop(process?.runId || runtime?.runId))
        setStopError('尚未确认任务停止，请重试。')
    } catch (reason) {
      setStopError(reason instanceof Error ? reason.message : '停止执行失败，请重试。')
    } finally {
      stopPendingRef.current = false
      setStopPending(false)
    }
  }
  const stage = deletion
    ? flow.stage === 'completed' ? 'completed' : runtime?.deletionStep || issue?.deletionStep || 'analysis'
    : process?.stage || runtime?.stage || (prerequisiteBinding ? 'prerequisites' : flow.stage)
  // 纯前端新建未开发页面没有前置检查步骤，直接停留在 planning/pending，不应误判为“中断后待继续生成”。
  const untouchedFrontendPage = Boolean(
    frontendOnly &&
    stage === 'planning' &&
    flow.status === 'pending' &&
    flow.action === 'generate' &&
    (!progress?.initialDevelopmentStatus || progress.initialDevelopmentStatus === 'pending')
  )
  // 尚无完整候选时仍允许继续；沿原 generate 入口重新读取成果，不伪造可复用候选。
  const pendingGeneration =
    stage === 'planning' && flow.status === 'pending' && flow.action === 'generate' && !untouchedFrontendPage
  const operationError = currentDevelopmentIssue(flow, issue)
  // 首次待测保留执行／跳过选择；失败使用原错误卡，不能再冒充首次确认。
  const unitTestFailed = stage === 'unit_test' && flow.action === 'unit_test' &&
    (flow.status === 'failed' || Boolean(flow.failureReason || operationError))
  const showUnitTestDecision = stage === 'unit_test' && flow.action === 'unit_test' &&
    flow.status === 'pending' && !unitTestFailed && Boolean(onUnitTestDecision)
  const unitTestLabel = frontendOnly ? '前端单元测试' : '单元测试'
  // 旧版未记录的步骤不补打完成勾。新一轮运行开始后，旧报告也不再参与显示。
  const history = !runtime && !process && !deletion ? flow.legacyProgress : undefined
  const historicalCompletion = history?.stage === 'completed' && stage === 'completed'
  const unitTestStatus = historicalCompletion ? history.unitTestStatus || 'pending'
    : outdatedTaskPlan(flow) ? 'pending' : progress?.unitTestStatus || 'pending'
  const recovery = flow.failureOrigin ? FAILURE_RECOVERY[flow.failureOrigin] : undefined
  const failureReason = (recovery && operationError) || flow.failureReason || operationError ||
    (unitTestFailed ? `${unitTestLabel}未通过或执行中断，请重试。` : undefined)
  // 错误卡复用当前步骤的原动作，避免卡片外再出现一份继续／重试按钮。
  const showErrorRetry = Boolean(failureReason && (flow.action || (recovery?.phase && onReturnToStage))
    && !prerequisiteBinding && !showUnitTestDecision)
  const showChanges = !runtime && !process && !prerequisiteBinding && !showErrorRetry &&
    awaitingModification(flow, progress)
  const verificationChoice = stage === 'feature_verification' && flow.action === 'verify' &&
    (flow.status === 'pending' || flow.status === 'failed') ? onVerificationDecision : undefined
  /** 单测重试明确选择执行，沿原请求重测，不能回到首次执行／跳过确认。 */
  const retryCurrentStep = (): void => {
    if (recovery?.phase) onReturnToStage?.(recovery.phase)
    else if (unitTestFailed && onUnitTestDecision) void onUnitTestDecision('run')
    else if (verificationChoice) void verificationChoice('run')
    else onAction()
  }
  const batchRetry = flow.stage === 'build' && flow.action === 'continue_build' ? failedTaskRetry : undefined
  // 接口沿用原五步，单页验收直接读取产品索引；纯前端页面无后端映射前置检查，步骤条直接从生成任务开始。
  const stages = deletion ? DELETION_STAGES : (subject === '页面' ? STAGES : STAGES.filter((item) => item.id !== 'feature_verification'))
    .filter((item) => !frontendOnly || item.id !== 'prerequisites')
  const report = flow.verification
  const resumeVerification = stage === 'feature_verification' && flow.status === 'pending' &&
    Boolean(report?.rows.some((row) => hasVerificationResult(row.status)))
  const deferred = criteria.filter((item) => item.waitingFor?.length).length
  const eligible = criteria.filter((item) => !item.waitingFor?.length && !item.verificationPage).length
  const current = stages.findIndex((item) => item.id === stage)
  // 运行提示可以定位正在做哪一步，完成勾选只能依据已经保存的成果位置。
  // 本请求的 Build 开始回执也证明计划已保存，概览刷新前即可稳定显示生成任务完成。
  const savedCurrent = Math.max(stages.findIndex((item) => item.id === flow.stage),
    runtime?.planConfirmation === 'confirmed' ? stages.findIndex((item) => item.id === 'build') : -1)
  // 从头开发进入较早步骤时，旧轮次的 Build 完成勾选不能冒充本轮已经完成。
  // 删除回滚后整批需要重试。只有执行中的实际步骤或本轮完成回执可以点亮进度。
  const resultCurrent = deletion ? (runtime || flow.stage === 'completed' ? current : 0) : process?.verification ? current :
    runtime || process ? Math.min(savedCurrent, current) : savedCurrent
  const runningText =
    stage === 'analysis' ? '正在分析' : stage === 'cleanup' ? '正在清理' : stage === 'planning'
      ? '正在生成'
      : stage === 'build'
        ? '正在开发'
        : stage === 'feature_verification' ? '正在验收'
        : stage === 'unit_test'
          ? '正在测试'
          : '正在检查'
  const status = runtime?.planConfirmation === 'pending'
    ? STATUS.awaiting_confirmation
    : runtime || process
    ? runningText
    : deletion && stage !== 'completed'
      ? failureReason ? '需要处理' : deletion.confirming ? '待确认' : '未开始'
    : pendingGeneration
      ? '待继续生成'
    : resumeVerification ? '待继续验收'
    : stage === 'feature_verification' && flow.status === 'pending' ? '待验收'
    : flow.status === 'pending' && stage === 'prerequisites'
      ? '待检查'
      : flow.status === 'pending' && stage === 'unit_test'
        ? '待测试'
        : STATUS[flow.status]
  const heading = runtime
    ? runningText
    : deletion ? '请确认关联删除范围'
    : resumeVerification ? '已保存验收进度'
    : stage === 'feature_verification'
      ? deferred ? `本次验收 ${eligible} 项，另有 ${deferred} 项等待关联页面完成开发` : '代码开发已完成，等待功能验收'
    : pendingGeneration
      ? '任务尚未生成完成，可以继续生成'
    : stage === 'prerequisites'
      ? prerequisiteBinding || flow.status === 'blocked'
        ? '前置条件需要处理'
        : flow.status === 'failed'
          ? '前置检查未通过'
          : `检查${subject}开发条件`
      : flow.status === 'awaiting_confirmation'
        ? '任务已生成，等待确认'
        : flow.status === 'needs_regeneration'
          ? `${subject}要求已更新，需要重新生成任务`
          : flow.status === 'invalid_plan'
            ? '计划已失效，需要重新开发'
            : flow.status === 'ready'
              ? '任务计划已确认'
              : flow.status === 'partial'
                ? '已有生成成果，可以继续生成'
                : stage === 'completed'
                  ? `${subject}开发已完成`
                  : stage === 'unit_test'
                    ? flow.status === 'skipped'
                      ? `${unitTestLabel}已跳过`
                      : flow.status === 'passed'
                        ? `${unitTestLabel}已完成`
                        : flow.status === 'failed'
                          ? `${unitTestLabel}未通过，可以继续处理`
                          : flow.verificationSkipped ? `功能验收已跳过，等待${unitTestLabel}`
                          : report ? `功能验收已结束，等待${unitTestLabel}` : `代码开发已完成，等待${unitTestLabel}`
                    : stage === 'build'
                      ? flow.status === 'failed' ? '代码开发未完成，请查看原因' : '开发已暂停，可以继续开发'
                      : flow.status === 'failed' ? '任务生成未完成，可以重新开发' : `生成${subject}开发任务`
  const description = deletion?.confirming
    ? `以下项目也在本轮删除计划中，将一起清理「${deletion.related.join('」、「')}」。`
    : !runtime && !recovery
    ? flow.status === 'partial'
      ? '已有部分任务生成结果，继续完成剩余内容。'
      : flow.status === 'needs_regeneration'
        ? `原任务依据之前的${subject}要求生成，已不适用于当前${subject}。`
        : flow.status === 'invalid_plan'
          ? '当前任务计划与未完成开发使用的计划不一致，需要重新开发。'
          : undefined
    : undefined
  // 删除确认也使用 awaiting_confirmation，只有生成任务的确认门能显示草稿和执行按钮。
  const reviewingPlan = !deletion && stage === 'planning' && flow.status === 'awaiting_confirmation' &&
    flow.action === 'confirm' && !showErrorRetry
  const generatesPlan =
    flow.action === 'regenerate' ||
    flow.action === 'redevelop'
  // 普通开发统一从标题按钮进入；步骤条下仅保留确认、绑定、继续等实际待办。
  const showCurrent = !runtime && (deletion ? Boolean(deletion.confirming || failureReason || disabledReason) : Boolean(
    recovery || pendingGeneration || (flow.action && flow.action !== 'generate') || showUnitTestDecision || prerequisiteBinding || operationError
  ))
  // 待核对的操作紧跟验收清单，失败时仍交由当前步骤的错误卡提供重试。
  const review = showCurrent && !process && !showErrorRetry && stage === 'feature_verification' &&
    flow.status === 'blocked' && flow.action === 'verify' && report ? {
      onRerun: (advice?: string) => {
        if (onVerificationDecision) void onVerificationDecision('run', advice)
        else onAction()
      },
      onConfirm: onReviewVerification ? () => onReviewVerification(report.id) : undefined,
      disabledReason,
      submitting
    } : undefined
  const stopButton = onStop && (runtime || process || stopPending || stopping) && <Button type="text"
    className={cx('page-development-stop')} loading={stopPending || stopping}
    disabled={stopPending || stopping || (!runtime && !process)}
    title={!runtime && !process && !stopPending ? '当前没有正在执行的任务' : undefined}
    onClick={() => void stopExecution()}>
    {stopPending || stopping ? '正在停止…' : '停止执行'}
  </Button>
  return (
    <section className={cx('page-development-flow')} aria-label={`${subject}开发流程`}>
      <header className={cx('page-development-heading')}>
        <h3>
          <ApartmentOutlined />
          {historicalCompletion ? '旧版开发进度' : showChanges && flow.stage === 'completed' ? '上次开发进度' : '开发进度'}
        </h3>
        {stage === 'feature_verification' && stopButton}
      </header>
      {stopError && <p role="alert" className={cx('page-artifact-task-error')}>{stopError}</p>}
      <div className={cx('page-development-card')}>
        <ol data-steps={stages.length} className={cx('page-development-steps', !showCurrent && !process && 'compact')}>
          {stages.map((item, index) => {
            const active = index === current
            const executing = active && Boolean(runtime || process)
            const verification = item.id === 'feature_verification' && !executing && index < resultCurrent
              ? verificationStepResult(flow, criteria) : undefined
            const saved =
              item.id === 'prerequisites'
                ? prerequisiteBinding && !runtime ? 'blocked' : progress?.prerequisiteStatus || 'pending'
                : item.id === 'unit_test'
                  ? unitTestStatus
                  : undefined
            const done =
              !executing && (verification
                ? verification.marker === 'check'
                : saved
                  ? saved === 'passed' || saved === 'completed'
                  : index < resultCurrent || (!runtime && !process && flow.stage === 'completed'))
            const skipped = !executing && (saved === 'skipped' || verification?.marker === 'minus')
            const failed = !executing && (saved === 'blocked' || saved === 'failed' || Boolean(deletion && active && failureReason))
            const savedText =
              saved === 'pending'
                ? historicalCompletion ? '无记录'
                  : item.id === 'prerequisites' ? '待检查'
                  : history ? '未开始' : '待测试'
                : saved === 'passed' || saved === 'completed'
                  ? '已完成'
                  : saved === 'skipped'
                    ? '已跳过'
                    : saved === 'blocked'
                      ? '需要处理'
                      : saved === 'failed'
                        ? '未通过'
                        : undefined
            return (
              <li
                key={item.id}
                aria-current={active ? 'step' : undefined}
                className={cx(
                  'page-development-step',
                  done && 'done',
                  skipped && 'skipped',
                  failed && 'failed',
                  active && 'active'
                )}
              >
                <div className={cx('page-development-step-heading')}>
                  <span className={cx('page-development-step-marker')} aria-hidden="true">
                    {executing ? (
                      <LoadingOutlined />
                    ) : skipped ? (
                      <MinusOutlined />
                    ) : done ? (
                      <CheckOutlined />
                    ) : null}
                  </span>
                  <strong>{item.label}</strong>
                </div>
                <p className={cx('page-development-step-description')}>{item.description.replace('页面', subject)}</p>
                <small>
                  {savedText && !executing ? (
                    savedText
                  ) : active ? (
                    <>
                      <i
                        className={cx(
                          'page-development-dot',
                          !runtime &&
                            (flow.status === 'awaiting_confirmation' ||
                              flow.status === 'invalid_plan' ||
                              flow.status === 'needs_regeneration') &&
                            'warning'
                        )}
                      />
                      {status}
                    </>
                  ) : history && history.stage === item.id && !historicalCompletion ? (
                    '旧版' + STATUS[history.status]
                  ) : verification ? (
                    verification.label
                  ) : done ? (
                    '已完成'
                  ) : (
                    '未开始'
                  )}
                </small>
              </li>
            )
          })}
        </ol>
        {history && !historicalCompletion && (
          <p className={cx('page-development-notice')}>
            <InfoCircleOutlined />
            <span>{legacyProgressText(history)}。{stage === 'prerequisites' ? '继续前需先处理当前字段映射。' : '当前任务计划已不适用。'}</span>
          </p>
        )}
        {process?.verification ? (
          <FeatureVerification key={process.runId} workspace={processTarget?.workspaceRoot} {...process.verification} />
        ) : stage === 'feature_verification' && !process && !runtime && report && !flow.verificationSkipped ? (
          <FeatureVerification key={report.id} workspace={processTarget?.workspaceRoot} {...report} review={review} />
        ) : null}
        {process && !process.verification && <PageDevelopmentProcess key={`${process.runId}:${process.nodeName}:${process.attempt}`}
          process={process} actions={stopButton} workspaceRoot={processTarget?.workspaceRoot} />}
        {showChanges ? (
          <DevelopmentChanges subject={subject} changes={flow.changes} reason={progress?.changeReason}
            disabledReason={disabledReason} submitting={submitting} onAction={onAction} />
        ) : showCurrent && !process && !review && (
          <div className={cx('page-development-current')} aria-live="polite">
            <p className={cx('page-development-eyebrow')}>当前步骤 · {stages[current]?.label}</p>
            {!reviewingPlan && !showErrorRetry && (!deletion || deletion.confirming) && <h3>{heading}</h3>}
            <PageDevelopmentIssue message={failureReason} title={recovery?.title || `${stages[current]?.label || '开发任务'}失败`}
              summary={operationError ? undefined : flow.failureSummary}
              onRetry={showErrorRetry ? batchRetry?.onRetry || retryCurrentStep : undefined}
              retryLabel={deletion ? deletion.recheck ? '重新检查' : '重试删除' : recovery?.label || (batchRetry ? `重试全部失败任务（${batchRetry.count}）`
                : flow.action === 'continue_build' ? '继续开发' : undefined)} retrying={submitting}
              disabled={Boolean(disabledReason) || submitting} />
            {reviewingPlan ? (
              <PageTaskPlanReview key={flow.confirmation?.draftIdentity?.draftDigest}
                heading={heading} confirmation={flow.confirmation} controls={planControls}
                disabled={Boolean(disabledReason || submitting)} onConfirm={onAction}
                confirmError={issue?.confirmationDigest && issue.confirmationDigest === flow.confirmation?.draftIdentity?.draftDigest
                  ? issue.message : undefined} />
            ) : stage === 'prerequisites' && prerequisiteBinding ? (
              <PagePrerequisiteBinding key={prerequisiteBinding.scopeKey} {...prerequisiteBinding}
                disabled={prerequisiteBinding.disabled || Boolean(disabledReason) || submitting} />
            ) : verificationChoice && !showErrorRetry ? (
              <PageUnitTestDecision step="feature_verification" resumeVerification={resumeVerification} onSubmit={verificationChoice}
                disabled={Boolean(disabledReason) || submitting} />
            ) : showUnitTestDecision && onUnitTestDecision ? (
              <PageUnitTestDecision frontendOnly={frontendOnly} onSubmit={onUnitTestDecision}
                onVisibilityChange={onUnitTestDecisionVisibilityChange}
                disabled={Boolean(disabledReason) || submitting} />
            ) : (
            <div className={cx('page-development-action-row')}>
              {verificationChoice && showErrorRetry && (
                <Button onClick={() => { void verificationChoice('skip') }}
                  disabled={Boolean(disabledReason) || submitting} loading={submitting}>
                  跳过功能验收
                </Button>
              )}
              {unitTestFailed && onUnitTestDecision && (
                <Button onClick={() => { void onUnitTestDecision('skip') }}
                  disabled={Boolean(disabledReason) || submitting} loading={submitting}>
                  {frontendOnly ? '不执行前端单元测试' : '不执行单元测试'}
                </Button>
              )}
              {description && (
                <p
                  className={cx(
                    'page-development-notice',
                    (flow.status === 'invalid_plan' || flow.status === 'needs_regeneration') &&
                      'warning'
                  )}
                >
                  <InfoCircleOutlined />
                  <span>{description}</span>
                </p>
              )}
              {deletion?.confirming && <Button onClick={deletion.cancel} disabled={submitting}>取消</Button>}
              {flow.action && !runtime && !showErrorRetry && (!deletion || deletion.confirming) && (
                <Button
                  type="primary"
                  danger={deletion?.confirming}
                  icon={
                    flow.action === 'regenerate' || flow.action === 'redevelop' ? (
                      <ReloadOutlined />
                    ) : undefined
                  }
                  onClick={onAction}
                  disabled={Boolean(disabledReason) || submitting}
                  loading={submitting}
                >
                    {flow.action === 'verify' && !report ? '开始验收' : pendingGeneration ? '继续生成' : flow.status === 'needs_regeneration'
                    ? '重新生成任务'
                    : flow.action === 'unit_test' &&
                        (flow.status === 'passed' || flow.status === 'skipped')
                      ? '完成开发'
                      : ACTIONS[flow.action]}
                </Button>
              )}
            </div>
            )}
            {!runtime && !prerequisiteBinding && !recovery && flow.status === 'needs_regeneration' && (
              <p className={cx('page-development-caption', 'page-development-instruction')}>
                请重新生成任务，核对新计划并确认后，再开始代码开发。
              </p>
            )}
            {!runtime && !prerequisiteBinding && generatesPlan && (
              <p className={cx('page-development-caption')}>
                {recovery && '已写入的代码会保留。'}重新生成后仍需你确认，才会开始开发。
              </p>
            )}
            {verificationChoice && flow.status === 'failed' && (
              <RetryAdviceControls actionLabel="重新验收" disabled={Boolean(disabledReason) || submitting}
                onSubmit={(advice) => { void verificationChoice('run', advice) }} />
            )}
            {disabledReason && <p className={cx('page-development-caption')}>{disabledReason}</p>}
          </div>
        )}
      </div>
    </section>
  )
}

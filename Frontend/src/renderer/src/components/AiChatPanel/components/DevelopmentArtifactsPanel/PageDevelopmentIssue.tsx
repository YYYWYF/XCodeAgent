import type { ReactElement } from 'react'
import { AgUiRunError } from '../../../../service/agUiAgent'
import type { DeletionStep, PageDevelopmentFlow } from '../../../../service/pageArtifacts'
import type { WorkflowRunPayload } from '../../../../typings'
import AgentErrorCard from '../../../AgentErrorCard'
import './PageDevelopmentIssue.less'

export type DevelopmentIssue = {
  stage: PageDevelopmentFlow['stage']; message: string; restart?: boolean; deletionStep?: DeletionStep
  /** 确认失败仅跟随被拒绝的草稿，调整或重新规划后立即失效。 */
  confirmationDigest?: string
}

/** 清理和复查在同一次事务里完成，只根据当前 AG-UI 执行事件推进步骤。 */
export function deletionStep(workflow?: WorkflowRunPayload): DeletionStep {
  for (const event of [...(workflow?.events ?? [])].reverse()) {
    if (event.type !== 'workflow.node.progress' ||
        (event.nodeName !== 'delete_development_page' && event.nodeName !== 'delete_development_endpoint')) continue
    const detail = event.data?.detail
    if (!detail || typeof detail !== 'object' || !('deletionStep' in detail)) continue
    const step = detail.deletionStep
    if (step === 'analysis' || step === 'cleanup' || step === 'verification') return step
  }
  return 'analysis'
}

/** 使用本次失败帧的实际步骤归属错误；没有失败快照时保留点击时的步骤。 */
export function developmentIssue(reason: unknown, stage: DevelopmentIssue['stage'], restart = false): DevelopmentIssue {
  const workflow = reason instanceof AgUiRunError ? reason.workflow : undefined
  if (stage === 'deletion') return { stage, deletionStep: deletionStep(workflow),
    message: reason instanceof Error ? reason.message : '删除未完成，请重试。' }
  // 最终失败帧的 phase 可能是 failed；从本轮最后进入的节点定位实际失败步骤。
  const phase = workflow?.summary.phase === 'failed'
    ? [...workflow.events].reverse().find((event) => event.nodeName)?.nodeName
    : workflow?.summary.phase
  const failedStage = phase === 'feature_verification' ? 'feature_verification' : phase === 'build' ? 'build'
    : phase?.startsWith('unit_test') || phase === 'test_phase_confirmation' ? 'unit_test'
      : phase === 'prepare_build_tasks' || phase === 'inspect_workspace' ? 'planning' : stage
  return { stage: failedStage, message: reason instanceof Error ? reason.message : '本步骤操作失败，请重试。', restart }
}

/** 从头开发失败时展示本轮失败步骤，不能借旧 Build 成果显示为已推进到单测。 */
export function developmentFlowAfterIssue(flow: PageDevelopmentFlow, issue?: DevelopmentIssue): PageDevelopmentFlow {
  if (!issue?.restart || flow.stage === 'feature_verification' || flow.status === 'awaiting_confirmation') return flow
  return { stage: issue.stage, status: 'failed', action: 'restart', failureReason: issue.message }
}

/** 错误放回对应步骤；已保存成果前进后，旧请求错误不能覆盖新步骤或确认成果。 */
export function currentDevelopmentIssue(flow: PageDevelopmentFlow, issue?: DevelopmentIssue): string | undefined {
  return issue?.stage === flow.stage && !['completed', 'awaiting_confirmation', 'passed', 'skipped'].includes(flow.status)
    ? issue.message : undefined
}

/** 目录和标题沿用步骤错误卡的判断，只标红仍属于当前步骤的请求失败。 */
export function developmentBadgeFlow(flow?: PageDevelopmentFlow, issue?: DevelopmentIssue): PageDevelopmentFlow | undefined {
  if (!flow || !issue) return flow
  const current = developmentFlowAfterIssue(flow, issue)
  return currentDevelopmentIssue(current, issue) ? { ...current, status: 'failed' } : current
}

/** 复用工作台红色错误卡，诊断、复制和重试交互均沿原组件。 */
export default function PageDevelopmentIssue({ message, summary, title, onRetry, retryLabel, retrying, disabled }: {
  message?: string; summary?: string; title?: string; onRetry?: () => void; retryLabel?: string; retrying?: boolean; disabled?: boolean
}): ReactElement | null {
  if (!message) return null
  return <AgentErrorCard title={title} summary={summary} error={message} details={message} hint=""
    onRetry={onRetry} retryLabel={retryLabel} retrying={retrying} retryDisabled={disabled} />
}

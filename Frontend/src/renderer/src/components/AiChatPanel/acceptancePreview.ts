import type { PreviewRuntimePayload } from '../../service/previewRuntime'
import type { ApplicationLifecycle, WorkbenchExecution, WorkflowRunPayload } from '../../typings'
import { composePreviewUrl, previewOrigin } from '../../utils/previewUrl'
import { externalBrowserPreviewUrl } from '../BrowserPreviewPanel/serviceStatusPolicy'
import { workflowClarification } from './components/WorkflowRunCard/workflowClarification'
import type { SessionIdentity } from './hooks/sessionRuntime'
import { workflowPreviewTarget, type WorkflowPreviewTarget } from './utils'

type AcceptancePreviewRequest = WorkflowPreviewTarget & { attemptId: string }

type ReadyAcceptancePreview = WorkflowPreviewTarget & { reveal: 'service-ready' | 'iframe-load' }

/** 判断当前工作流是否已到达明确的用户验收门。 */
export function workflowAwaitingAcceptance(workflow?: WorkflowRunPayload): boolean {
  return (
    workflow?.summary.status === 'requires_user_input' &&
    workflowClarification(workflow)?.mode === 'page_acceptance'
  )
}

/** 验收沿用审查的执行线程，按当前会话所有权查找待验收执行。 */
export function ownedAcceptanceExecution(
  lifecycle: ApplicationLifecycle | undefined,
  session: SessionIdentity | undefined
): WorkbenchExecution | undefined {
  if (
    !lifecycle ||
    session?.workbenchPhase !== 'acceptance' ||
    lifecycle.application.id !== session.workflowId
  )
    return undefined
  return Object.values(lifecycle.activeExecutions || {}).find(
    (execution) =>
      execution.ownerSessionId === session.sessionId &&
      execution.status === 'awaiting_user' &&
      execution.pendingInteraction?.type === 'page_acceptance' &&
      !execution.pendingInteraction.submittedAt
  )
}

/** 核对待验收快照的运行和执行线程与当前会话的验收门一致。 */
export function currentAcceptanceWorkflow(
  workflow: WorkflowRunPayload | undefined,
  lifecycle: ApplicationLifecycle | undefined,
  session: SessionIdentity | undefined
): WorkflowRunPayload | undefined {
  const execution = ownedAcceptanceExecution(lifecycle, session)
  return workflow &&
    execution &&
    workflow.runId === execution.runId &&
    workflow.threadId === execution.threadId &&
    workflowAwaitingAcceptance(workflow)
    ? workflow
    : undefined
}

/** 从已核对的当前待验收工作流中生成一次预览请求。 */
export function acceptancePreviewRequestForWorkflow(
  workflow: WorkflowRunPayload | undefined,
  lifecycle: ApplicationLifecycle | undefined,
  session: SessionIdentity | undefined
): AcceptancePreviewRequest | undefined {
  const current = currentAcceptanceWorkflow(workflow, lifecycle, session)
  const target = workflowPreviewTarget(current, true)
  const attemptId = current?.summary.launchResult?.attempt_id
  if (!session || !target || !attemptId) return undefined
  return { ...target, attemptId, key: JSON.stringify([session.key, target.key, attemptId]) }
}

/** 本轮前端和所需后端就绪后，生成目标地址和对应模式的展示时机。 */
export function acceptancePreviewWhenReady(
  request: AcceptancePreviewRequest | undefined,
  runtime: PreviewRuntimePayload['runtime'],
  path: string,
  externalBrowser: boolean
): ReadyAcceptancePreview | undefined {
  if (
    !request ||
    request.attemptId !== runtime?.attemptId ||
    runtime.status !== 'running' ||
    runtime.frontend.status !== 'running' ||
    runtime.frontend.stoppedByUser ||
    !['running', 'skipped'].includes(runtime.backend.status)
  ) {
    return undefined
  }

  const runningUrl = runtime.previewUrl || runtime.frontend.url || ''
  if (previewOrigin(runningUrl) !== previewOrigin(request.url)) return undefined
  const url = externalBrowser
    ? externalBrowserPreviewUrl({ runtime, frontendChanging: false, pagePath: path })
    : composePreviewUrl(runningUrl, path)
  return url
    ? {
        key: JSON.stringify([request.key, url]),
        url,
        reveal: externalBrowser ? 'service-ready' : 'iframe-load'
      }
    : undefined
}

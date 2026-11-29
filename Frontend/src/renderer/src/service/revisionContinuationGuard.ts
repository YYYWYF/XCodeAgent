import { randomUUID, type AgentSubscriber } from '@ag-ui/client'
import type { WorkflowRevisionContinuation } from '../typings'
import { createAgUiHttpAgent } from './authentication'
import { getApplicationPlanningUrl } from './applicationPagePlanning'

type ContinuationAttempt = {
  workspace: string
  applicationId: string
  developmentThreadId: string
  continuation: WorkflowRevisionContinuation
  readEntry?: () => Promise<boolean>
  submit: () => Promise<boolean>
}

const pending = new Map<string, Promise<boolean>>()

/** 经既有 AG-UI 读取目标开发 checkpoint 的接纳记录，不读取 lifecycle 或文件摘要。 */
export async function revisionDevelopmentEntered(attempt: Pick<ContinuationAttempt,
  'workspace' | 'applicationId' | 'developmentThreadId' | 'continuation'>): Promise<boolean> {
  const agent = createAgUiHttpAgent({ url: getApplicationPlanningUrl(), threadId: attempt.developmentThreadId })
  agent.addMessage({ id: randomUUID(), role: 'user', content: '读取本次修改的开发交接记录。' })
  let result: { status?: string; entries?: Record<string, unknown>; error?: { message?: string } } | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name === 'revision-development-entry') result = event.value
    }
  }
  await agent.runAgent({ forwardedProps: { applicationPlanningRecovery: {
    action: 'development_entry', workspaceRoot: attempt.workspace, applicationId: attempt.applicationId
  } } }, subscriber)
  if (result?.status !== 'completed') throw new Error(result?.error?.message || '读取开发交接记录失败。')
  return Boolean(result.entries?.[attempt.continuation.changeId])
}

/** 交接失败沿原来源或目标会话展示重试，只用线程事实确定归属。 */
export function revisionContinuationRecoveryVisible(
  continuation: WorkflowRevisionContinuation | undefined,
  threadId: string | undefined,
  sourceThreadId?: string
): boolean {
  return Boolean(continuation && threadId &&
    (threadId === continuation.planningThreadId || threadId === sourceThreadId))
}

/** 合并同次交接，重启后读取开发 checkpoint；已接纳的交接交给原执行恢复。 */
export function continueRevisionOnce(attempt: ContinuationAttempt): Promise<boolean> {
  const key = JSON.stringify([attempt.workspace, attempt.applicationId, attempt.continuation.changeId])
  const existing = pending.get(key)
  if (existing) return existing
  const readEntry = attempt.readEntry || (() => revisionDevelopmentEntered(attempt))
  const promise = Promise.resolve().then(async () => {
    if (await readEntry()) return true
    let failure: unknown
    try {
      if (await attempt.submit()) return true
    } catch (error) {
      failure = error
    }
    if (await readEntry()) return true
    if (failure) throw failure
    return false
  }).finally(() => {
    if (pending.get(key) === promise) pending.delete(key)
  })
  pending.set(key, promise)
  return promise
}

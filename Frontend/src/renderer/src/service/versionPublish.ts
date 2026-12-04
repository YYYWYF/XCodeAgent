import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import type { Message } from '@ag-ui/core'
import { createAgUiHttpAgent } from './authentication'

export type VersionPublishPayload = {
  status: 'in_progress' | 'completed' | 'failed'
  progress?: { stage: string; message: string; detail?: string; percent: number }
  commitSha?: string
  branch?: string
  workspaceRoot?: string
  repositoryRoot?: string
  effortSyncState?: 'pending' | 'recorded' | 'conflict' | 'rejected'
  effortErrors?: VersionEffortErrors
  effortDraft?: VersionEffortInput
  failureReason?: 'branch_conflict'
  error?: { type?: string; message?: string }
}

export type BaselineDevelopmentMethod = 'traditional' | 'low_code'

export type VersionEffortInput = {
  studioPersonDays: string
  baselinePersonDays: string
  baselineMethod: BaselineDevelopmentMethod
}

export type VersionEffortDraft = Omit<VersionEffortInput, 'baselineMethod'> &
  Partial<Pick<VersionEffortInput, 'baselineMethod'>>

export type VersionEffortErrors = Partial<Record<keyof VersionEffortInput, string>>

export type VersionPublishInput = {
  workspaceRoot: string
  repoUrl: string
  /** 提交推送的目标分支：应用当前正在开发的那条。 */
  branchName: string
  description: string
  effort?: VersionEffortDraft
}

type VersionPublishOptions = {
  threadId?: string
  onUpdate?: (value: VersionPublishPayload) => void
}

/** 发布动作失败时保留结构化冲突标记，供弹窗提供用户确认后的远端删除入口。 */
export class VersionPublishActionError extends Error {
  readonly branchConflict: boolean
  readonly effortErrors?: VersionEffortErrors
  readonly effortDraft?: VersionEffortInput

  /** 保留提交失败时的字段错误、冲突标记及已保存的耗时。 */
  constructor(result: VersionPublishPayload) {
    super(result.error?.message || '提交并推送失败。')
    this.name = 'VersionPublishActionError'
    this.branchConflict = result.failureReason === 'branch_conflict'
    this.effortErrors = result.effortErrors
    this.effortDraft = result.effortDraft
  }
}

type VersionPublishAgUiPayload = VersionPublishPayload & {
  schemaVersion: 1
  runId: string
  threadId: string
}

/** 返回提交推送 AG-UI 动作地址。 */
function getVersionPublishUrl(): string {
  const agentBaseUrl = window.devAgentStudio?.agentBaseUrl
  return agentBaseUrl
    ? `${agentBaseUrl.replace(/\/$/, '')}/version-publish/run`
    : '/api/agent/version-publish/run'
}

/** 合并进度与终态，避免进度事件清空已有运行事实。 */
function acceptPayload(
  latest: VersionPublishPayload | undefined,
  value: unknown
): VersionPublishPayload | undefined {
  if (!value || typeof value !== 'object') return latest
  const incoming = value as Partial<VersionPublishAgUiPayload>
  if (
    incoming.schemaVersion !== 1 ||
    typeof incoming.runId !== 'string' ||
    typeof incoming.threadId !== 'string' ||
    !['in_progress', 'completed', 'failed'].includes(String(incoming.status))
  ) {
    return latest
  }
  const merged: VersionPublishPayload = {
    ...(latest || {}),
    status: incoming.status as VersionPublishPayload['status'],
    progress: incoming.progress,
    commitSha: incoming.commitSha,
    branch: incoming.branch,
    workspaceRoot: incoming.workspaceRoot,
    repositoryRoot: incoming.repositoryRoot,
    effortSyncState: incoming.effortSyncState,
    effortErrors: incoming.effortErrors,
    effortDraft: incoming.effortDraft,
    failureReason: incoming.failureReason,
    error: incoming.error
  }
  return merged
}

/** 执行提交并推送，终态必须包含实际提交引用。 */
export async function publishVersion(
  input: VersionPublishInput, options: VersionPublishOptions = {}
): Promise<VersionPublishPayload> {
  const agent = createAgUiHttpAgent({
    url: getVersionPublishUrl(),
    threadId: options.threadId || randomUUID()
  })
  const message: Message = {
    id: randomUUID(),
    role: 'user',
    content: `提交并推送：把本次改动推送到分支 ${input.branchName}。`
  }
  agent.addMessage(message)

  let latest: VersionPublishPayload | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name === 'version-publish') {
        latest = acceptPayload(latest, event.value)
        if (latest) options.onUpdate?.(latest)
      }
    },
    onStateSnapshotEvent: ({ event }) => {
      const snapshot = (event.snapshot as { versionPublish?: unknown }).versionPublish
      latest = acceptPayload(latest, snapshot)
      if (latest) options.onUpdate?.(latest)
    }
  }

  const result = await agent.runAgent(
    { forwardedProps: { versionPublish: { ...input, action: 'publish' } } },
    subscriber
  )
  latest = acceptPayload(latest, (result.result as { versionPublish?: unknown } | undefined)?.versionPublish)
  if (latest?.status === 'failed') throw new VersionPublishActionError(latest)
  if (latest?.status !== 'completed' || !latest.commitSha) {
    throw new Error('提交接口没有返回完整的提交结果。')
  }
  return latest
}

import { useSyncExternalStore } from 'react'
import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import { createAgUiHttpAgent } from './authentication'

export type ConfigChanges = Record<string, string | boolean | string[]>

export type ConfigOperation = {
  changedFiles?: string[]
  installedCapabilities?: string[]
}

type ConfigPayload = {
  schemaVersion: 1
  status: 'completed' | 'failed'
  operation?: ConfigOperation
  error?: { type?: string; message?: string }
  failureStage?: string
  failureCode?: string
  failureTarget?: string
}

/** 定位独立配置 AG-UI 服务。 */
function configUrl(): string {
  const base = window.devAgentStudio?.agentBaseUrl
  return base ? `${base.replace(/\/$/, '')}/application-config/run` : '/api/agent/application-config/run'
}

/** 只读取符合动作信封的结构化结果。 */
function payloadOf(value: unknown): ConfigPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  const candidate = value as Partial<ConfigPayload>
  return candidate.schemaVersion === 1 && (candidate.status === 'completed' || candidate.status === 'failed')
    ? candidate as ConfigPayload : undefined
}

/** 经 @ag-ui/client 执行配置动作，敏感字段只放请求正文，不放消息。 */
export async function runConfigOperation(
  workspaceRoot: string,
  action: 'apply',
  options: { changes: ConfigChanges }
): Promise<ConfigOperation> {
  const agent = createAgUiHttpAgent({ url: configUrl(), threadId: `application-config:${workspaceRoot}` })
  agent.addMessage({ id: randomUUID(), role: 'user', content: '应用配置操作' })
  let response: ConfigPayload | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name === 'application-config') response = payloadOf(event.value) ?? response
    },
    onStateSnapshotEvent: ({ event }) => {
      const state = event.snapshot as { applicationConfigOperation?: unknown }
      response = payloadOf(state?.applicationConfigOperation) ?? response
    }
  }
  const result = await agent.runAgent({
    forwardedProps: { applicationConfig: { action, workspaceRoot, ...options } }
  }, subscriber)
  const finalState = (result.result as { applicationConfigOperation?: unknown } | undefined)?.applicationConfigOperation
  response = payloadOf(finalState) ?? response
  if (!response) throw new Error('配置服务未返回有效的 AG-UI 结果。')
  if (response.status === 'failed') throw new ConfigOperationError(response.error?.message || '配置操作失败。', response)
  if (!response.operation) throw new Error('配置服务未返回操作状态。')
  return response.operation
}

export const APPLICATION_CONFIG_REFRESHED_EVENT = 'application-config-refreshed'

/** 透传后端脱敏阶段诊断，界面不能从提案字段推测失败环节。 */
export class ConfigOperationError extends Error {
  failureStage?: string
  failureCode?: string
  failureTarget?: string

  /** 保存结构化字段，保持原业务错误可诊断。 */
  constructor(message: string, failure: { failureStage?: string; failureCode?: string; failureTarget?: string } = {}) {
    super(message)
    Object.assign(this, failure)
  }
}

const submittingWorkspaces = new Set<string>()
const listeners = new Set<() => void>()

/** 订阅两个配置入口共享的瞬时提交状态。 */
function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** 按工作区实时刷新保存按钮状态。 */
export function useConfigSubmitting(workspaceRoot: string): boolean {
  return useSyncExternalStore(subscribe, () => submittingWorkspaces.has(workspaceRoot), () => false)
}

/** 同步占用提交边界，覆盖完整保存和刷新，异常时也必须释放。 */
export async function withConfigSubmitting<T>(workspaceRoot: string, submit: () => Promise<T>): Promise<T> {
  if (submittingWorkspaces.has(workspaceRoot)) throw new Error('应用配置正在更新，请勿重复提交。')
  submittingWorkspaces.add(workspaceRoot)
  listeners.forEach((listener) => listener())
  try {
    return await submit()
  } finally {
    submittingWorkspaces.delete(workspaceRoot)
    listeners.forEach((listener) => listener())
  }
}

/** 仅通知当前工作区的配置消费者主动读盘，不传递工作台快照。 */
export async function refreshApplicationConfig(workspaceRoot: string): Promise<void> {
  window.dispatchEvent(new CustomEvent(APPLICATION_CONFIG_REFRESHED_EVENT, { detail: { workspaceRoot } }))
}

/** 两个入口共用单次 apply；附加保存也在同一互斥边界内执行。 */
export async function applyConfigChanges(
  workspaceRoot: string,
  changes: ConfigChanges,
  afterApply?: () => Promise<void>
): Promise<ConfigOperation> {
  return withConfigSubmitting(workspaceRoot, async () => {
    const operation = await runConfigOperation(workspaceRoot, 'apply', { changes })
    await afterApply?.()
    await refreshApplicationConfig(workspaceRoot)
    return operation
  })
}

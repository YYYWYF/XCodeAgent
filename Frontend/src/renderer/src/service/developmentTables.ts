import { randomUUID } from '@ag-ui/client'
import { createAgUiHttpAgent } from './authentication'
import type { SourceChoice, TablePlan, TechnicalConfigurationRequest, TechnicalPlanningConfiguration } from './technicalPlanningConfiguration'

export type DevelopmentTableContext = {
  workspaceRoot: string
  apiContractId: string
  endpointId: string
  technicalPlanHash: string
}
type Result = Partial<TechnicalPlanningConfiguration> & {
  pending?: Array<{ source: SourceChoice; plan: TablePlan; operationId?: string }>
  status?: string
  error?: { message?: string }
}

/** 开发动作按当前接口和正式规划指纹隔离，不能复用规划阶段的确认门。 */
export async function requestDevelopmentTables(context: DevelopmentTableContext,
  request: TechnicalConfigurationRequest | { action: 'readPending'; target: string; source: SourceChoice }
): Promise<Result> {
  const base = window.devAgentStudio?.agentBaseUrl
  const url = base ? base.replace(/\/$/, '') + '/development-tables/run' : '/api/agent/development-tables/run'
  const agent = createAgUiHttpAgent({ url, threadId: randomUUID() })
  agent.addMessage({ id: randomUUID(), role: 'user', content: '处理当前业务编排的数据表。' })
  let latest: Result | undefined
  /** 仅采纳本次请求的终态。 */
  function receive(value: unknown): void {
    const result = value as Result | undefined
    if (result?.status === 'completed' || result?.status === 'failed') latest = result
  }
  const result = await agent.runAgent({ forwardedProps: { developmentTables: { ...context, ...request } } }, {
    onCustomEvent: ({ event }) => { if (event.name === 'development-tables') receive(event.value) },
    onStateSnapshotEvent: ({ event }) => receive((event.snapshot as { developmentTables?: unknown })?.developmentTables)
  })
  receive((result.result as { developmentTables?: unknown })?.developmentTables)
  if (latest?.status !== 'completed') throw new Error(latest?.error?.message || '未收到表操作结果，请重新核验。')
  return latest
}

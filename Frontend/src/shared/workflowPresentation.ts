export type ModelUsageSummary = {
  callCount: number
  durationMs: number
  inputTokens: number | null
  outputTokens: number | null
  totalTokens: number | null
  tokenCallCount: number
  tokenCoverage: 'complete' | 'partial' | 'unavailable'
}

export type ModelUsageSources = Record<string, ModelUsageSummary>

type ModelUsageCarrier = {
  modelUsageBySource?: ModelUsageSources
}

const SUMMARY_FIELDS = new Set([
  'status',
  'phase',
  'message',
  'request',
  'errorCode',
  'failureDiagnostic',
  'completedNodeCount',
  'failedEventCount',
  'qualityGatePassed',
  'needsRevision',
  'previewUrl',
  'unitTestGatePassed',
  'unitTestNextAction',
  'unitTestRepairIteration',
  'unitTestMaxRepairIterations',
  'integrationNextAction',
  'repairReturnNode',
  'repairIteration',
  'maxRepairIterations',
  'requiresUserInput',
  'intent'
])

/** 展示层把状态派生为原有卡片字段；对象只共享引用，不生成第二份执行状态。 */
export function displayWorkflowSummary(
  state: Record<string, unknown> | undefined,
  summary: Record<string, unknown>
): Record<string, unknown> {
  return { ...state, ...summary }
}

/** 会话展示只保存一份状态，排除仅供本次查看的内存过程记录。 */
export function persistentWorkflowView(workflow: Record<string, unknown>): Record<string, unknown> {
  const {
    summary: rawSummary, state: rawState, result: _result,
    technicalPlanningOutput: _technicalPlanningOutput, ...rest
  } = workflow
  const summary =
    rawSummary && typeof rawSummary === 'object' ? (rawSummary as Record<string, unknown>) : {}
  const state =
    rawState && typeof rawState === 'object' ? (rawState as Record<string, unknown>) : {}
  return {
    ...rest,
    summary: Object.fromEntries(Object.entries(summary).filter(([key]) => SUMMARY_FIELDS.has(key))),
    state: {
      ...Object.fromEntries(Object.entries(summary).filter(([key]) => !SUMMARY_FIELDS.has(key))),
      ...state
    }
  }
}

/** 读取 AG-UI 用量分片，丢弃负数、非整数和未知覆盖率。 */
export function readModelUsageSources(value: unknown): ModelUsageSources | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const result: ModelUsageSources = {}
  for (const [source, item] of Object.entries(value)) {
    if (!source || !item || typeof item !== 'object' || Array.isArray(item)) continue
    const candidate = item as Record<string, unknown>
    const callCount = nonNegativeInteger(candidate.callCount)
    const durationMs = nonNegativeInteger(candidate.durationMs)
    const tokenCallCount = nonNegativeInteger(candidate.tokenCallCount)
    const tokenCoverage = candidate.tokenCoverage
    if (callCount === null || callCount < 1 || durationMs === null || tokenCallCount === null ||
      !['complete', 'partial', 'unavailable'].includes(String(tokenCoverage))) continue
    result[source] = {
      callCount,
      durationMs,
      inputTokens: nullableNonNegativeInteger(candidate.inputTokens),
      outputTokens: nullableNonNegativeInteger(candidate.outputTokens),
      totalTokens: nullableNonNegativeInteger(candidate.totalTokens),
      tokenCallCount,
      tokenCoverage: tokenCoverage as ModelUsageSummary['tokenCoverage']
    }
  }
  return Object.keys(result).length > 0 ? result : undefined
}

/** 合并同一卡片的连续快照；相同来源只采用最新终态，不重复累加。 */
export function mergeWorkflowModelUsage<T extends ModelUsageCarrier>(
  previous: T | undefined,
  incoming: T
): T {
  const sources = mergeModelUsageSources(previous?.modelUsageBySource, incoming.modelUsageBySource)
  return sources ? { ...incoming, modelUsageBySource: sources } : incoming
}

/** 汇总跨 Run 或后台任务分片，Token 总量仍保留真实覆盖率。 */
export function summarizeModelUsageSources(...values: Array<ModelUsageSources | undefined>): ModelUsageSummary | undefined {
  const sources = mergeModelUsageSources(...values)
  if (!sources) return undefined
  const parts = Object.values(sources)
  const total: ModelUsageSummary = {
    callCount: 0,
    durationMs: 0,
    inputTokens: null,
    outputTokens: null,
    totalTokens: null,
    tokenCallCount: 0,
    tokenCoverage: 'unavailable'
  }
  for (const part of parts) {
    total.callCount += part.callCount
    total.durationMs += part.durationMs
    total.tokenCallCount += part.tokenCallCount
    for (const key of ['inputTokens', 'outputTokens', 'totalTokens'] as const) {
      const value = part[key]
      if (value !== null) total[key] = (total[key] ?? 0) + value
    }
  }
  total.tokenCoverage = total.tokenCallCount === total.callCount
    ? 'complete'
    : total.tokenCallCount > 0 ? 'partial' : 'unavailable'
  return total
}

/** 合并任意数量的来源映射，后到的同 key 快照覆盖先前值。 */
function mergeModelUsageSources(...values: Array<ModelUsageSources | undefined>): ModelUsageSources | undefined {
  const entries = values.filter(Boolean).flatMap((value) => Object.entries(value!))
  return entries.length > 0 ? Object.fromEntries(entries) : undefined
}

/** 只接受非负整数，其他值一律作为未知。 */
function nonNegativeInteger(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null
}

/** 可空 Token 字段不把 null、字符串或负数转换成零。 */
function nullableNonNegativeInteger(value: unknown): number | null {
  return value === null || value === undefined ? null : nonNegativeInteger(value)
}

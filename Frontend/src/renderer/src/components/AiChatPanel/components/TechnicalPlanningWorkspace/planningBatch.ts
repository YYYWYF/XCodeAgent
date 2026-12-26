import type {
  ApiItem, PlanningBatch, PlanningBatchEntry, PlanningBatchTarget, PlanningInputs, SourceChoice
} from '../../../../service/technicalPlanningConfiguration'
import { hasRules } from './CompositionRules'
import { confirmedSource, sameResources, sameSource } from './planningSources'

export type BatchRow = PlanningBatchTarget & {
  entry?: PlanningBatchEntry
  missingSource: boolean
  selectable?: 'approve' | 'match' | 'generate' | 'confirm'
  changed: boolean
}
export type DraftSelection = { target: string; draftId: string }
export type ContractView = { selected?: { pageId: string; name: string } }
export const DEFAULT_CONTRACT_VIEW: ContractView = {}

/** 接口名称是业务输入，不能将对象原型上的同名方法当作批量结果。 */
export function entryFor(batch: PlanningBatch | undefined, name: string): PlanningBatchEntry | undefined {
  return batch && Object.prototype.hasOwnProperty.call(batch.entries, name) ? batch.entries[name] : undefined
}

/** 仅补全没有具体资源的来源；纯计算编排允许只有业务规则。 */
export function needsMatch(source: SourceChoice | null): boolean {
  if (!source) return true
  if (source.kind === 'table') return !source.tables?.length
  if (source.kind === 'external') return !source.operationId
  return !source.tables?.length && !source.operations?.length && !hasRules(source.rules || '')
}

/** 按清单首次出现的顺序合并共用接口，已确认接口修改来源后仍通过单份操作更新。 */
export function batchRows(items: ApiItem[], sources: (SourceChoice | null)[], contracts: PlanningInputs['contracts'],
  issues: string[], batch?: PlanningBatch, sourcing = false): Map<string, BatchRow> {
  const rows = new Map<string, BatchRow>()
  items.forEach(({ name }, index) => {
    if (rows.has(name)) return
    const source = confirmedSource(sources[index])
    const entry = entryFor(batch, name)
    const revision = Object.prototype.hasOwnProperty.call(contracts || {}, name)
    if (revision && !entry?.revision) return
    const ready = entry?.status === 'ready'
    const changed = !!entry && (ready || !!entry.review) && (!sameSource(source, entry.source) || !!issues[index])
    const canConfirm = !revision && ready && !changed && !!entry.draftId && !!entry.contract
    // 未选来源和仅选外部类型可以自动匹配。已经失效的具体引用需先由用户修复。
    const canMatch = !source || (source.kind === 'external' && !source.operationId)
    const canGenerate = !revision && (!entry || entry.status === 'matched') && (!issues[index] || canMatch)
    const missingSource = needsMatch(source) && (!ready || (revision && changed)) && (!entry?.review || changed)
    // 第三步仅补空缺，不能用选源请求覆盖契约队列或已绑定的资源。
    const matchable = missingSource && !['queued', 'interrupted', 'running'].includes(entry?.status ?? '')
    const needsApproval = sourcing && entry?.matchId && sameResources(source, entry.source) &&
      (!entry.sourceConfirmed || !sameSource(source, entry.source) ||
        (source?.usageRules || '') !== (entry.source?.usageRules || ''))
    rows.set(name, {
      target: name, source, entry, changed,
      missingSource: sourcing ? matchable : missingSource,
      selectable: sourcing ? (needsApproval && !issues[index] ? 'approve' : matchable && !needsApproval ? 'match' : undefined) : canConfirm ? 'confirm' : canGenerate ? 'generate' : undefined
    })
  })
  return rows
}

/** 上次执行时已返回问题或明确失败的接口需要单独重试，恢复时只补未完成项。 */
export function remainingTargets(batch: PlanningBatch): string[] {
  return batch.order.filter(name => {
    const status = entryFor(batch, name)?.status
    return status === 'interrupted' || status === 'queued'
  })
}

/** 勾选始终绑定当前行的操作和草稿，切换筛选不把旧版本当作新版本。 */
export function isSelected(row: BatchRow, selection: Map<string, string>): boolean {
  if (!row.selectable || !selection.has(row.target)) return false
  return selection.get(row.target) === (row.selectable === 'approve' ? row.entry?.matchId : row.selectable === 'confirm' ? row.entry?.draftId : '')
}

/** 按页面归组，保留各接口在原始清单中的下标。 */
export function contractListView(items: ApiItem[]): Map<string, number[]> {
  const pages = new Map<string, number[]>()
  items.forEach(({ pageId }, index) => {
    if (!pages.has(pageId)) pages.set(pageId, [])
    pages.get(pageId)!.push(index)
  })
  return pages
}

/** 生成和确认的勾选相互独立，确认始终绑定到用户勾选时看到的草稿。 */
export function selectedDrafts(rows: BatchRow[], selection: Map<string, string>): DraftSelection[] {
  const result: DraftSelection[] = []
  for (const row of rows) {
    const draftId = row.entry?.draftId
    if (row.selectable === 'confirm' && draftId && selection.get(row.target) === draftId) {
      result.push({ target: row.target, draftId })
    }
  }
  return result
}

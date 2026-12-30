import type {
  ApiItem, PlanningBatch, PlanningBatchEntry, PlanningBatchTarget, PlanningInputs, SourceChoice
} from '../../../../service/technicalPlanningConfiguration'
import { confirmedSource, sameResources, sameSource } from './planningSources'

export type BatchRow = PlanningBatchTarget & {
  entry?: PlanningBatchEntry
  missingSource: boolean
  selectable?: 'match' | 'generate' | 'confirm'
  changed: boolean
}
export type DraftSelection = { target: string; draftId: string }
export type ContractView = { selected?: { pageId: string; name: string } }
export const DEFAULT_CONTRACT_VIEW: ContractView = {}

/** 接口名称是业务输入，不能将对象原型上的同名方法当作批量结果。 */
export function entryFor(batch: PlanningBatch | undefined, name: string): PlanningBatchEntry | undefined {
  return batch && Object.prototype.hasOwnProperty.call(batch.entries, name) ? batch.entries[name] : undefined
}

/** 仅补全没有具体资源的来源；业务编排允许不选资源。 */
export function needsMatch(source: SourceChoice | null): boolean {
  if (!source) return true
  if (source.kind === 'table') return !source.tables?.length
  if (source.kind === 'external') return !source.operationId
  return false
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
    const canConfirm = !revision && ready && !changed && !!entry.draftId && !!entry.contract &&
      !!entry.source && !entry.question && !entry.review
    // 未选来源和仅选外部类型可以自动匹配。已经失效的具体引用需先由用户修复。
    const canMatch = !source || (source.kind === 'external' && !source.operationId)
    // 失败只标记上一次执行结果，来源仍有效时可以继续单独或批量生成。
    const canGenerate = !revision && (!entry || entry.status === 'matched' || (entry.status === 'failed' && !entry.review)) &&
      (!issues[index] || canMatch)
    const missingSource = needsMatch(source) && (!ready || (revision && changed)) && (!entry?.review || changed)
    // 第三步仅补空缺，不能用选源请求覆盖契约队列或已绑定的资源。
    const matchable = missingSource && !['queued', 'interrupted', 'running'].includes(entry?.status ?? '')
    rows.set(name, {
      target: name, source, entry, changed,
      missingSource: sourcing ? matchable : missingSource,
      selectable: sourcing ? (matchable ? 'match' : undefined) : canConfirm ? 'confirm' : canGenerate ? 'generate' : undefined
    })
  })
  return rows
}

/** 合并可匹配和可生成接口，已有绑定、手动选择、待匹配项共享同一份勾选。 */
export function batchCandidates(inputs: PlanningInputs, issues: string[], sources: Map<string, BatchRow>,
  contracts: Map<string, BatchRow>): Map<string, BatchRow> {
  const result = new Map<string, BatchRow>()
  inputs.items.forEach(({ name }, index) => {
    if (result.has(name) || Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name)) return
    const contract = contracts.get(name)
    const source = sources.get(name)
    // 已有契约队列中的问题和草稿只能按原版本处理，不能被自动选源覆盖。
    if (contract) {
      if (contract.selectable && !issues[index]) result.set(name, contract)
      return
    }
    if (!source || ['queued', 'running', 'interrupted'].includes(source.entry?.status || '')) return
    if (source.selectable === 'match') result.set(name, source)
    else if (source.source && !issues[index]) result.set(name, { ...source, selectable: 'generate' })
  })
  return result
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
  return selection.get(row.target) === (row.selectable === 'confirm' ? row.entry?.draftId : '')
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

/** 只核对仍使用同一组资源的推荐版本，手动换表或换接口后不提交旧版本。 */
export function sourceApprovals(snapshot: PlanningBatch | undefined, targets: string[], sources: (SourceChoice | null)[]) {
  return targets.flatMap((target, index) => {
    const entry = entryFor(snapshot, target)
    const source = sources[index]
    if (entry?.status !== 'matched' || !entry.matchId || !source || !sameResources(source, entry.source)) return []
    if (entry.sourceConfirmed && sameSource(source, entry.source)) return []
    return [{ target, matchId: entry.matchId, source }]
  })
}

/** 仅保存本轮成功生成的完整版本，不能连带提交旧草稿或有问题的接口。 */
export function generatedDrafts(batch: PlanningBatch, names: string[]): DraftSelection[] {
  const selections: DraftSelection[] = []
  for (const target of new Set(names)) {
    const entry = entryFor(batch, target)
    if (entry?.status === 'ready' && entry.draftId && entry.contract && entry.source && !entry.question && !entry.review) {
      selections.push({ target, draftId: entry.draftId })
    }
  }
  return selections
}

/** 恢复进度时只为未保存的完整结果提供重试，排除正在自动保存的单项和批量结果。 */
export function retryableSaves(batch: PlanningBatch | undefined, generated: ReadonlySet<string>, running?: string): Set<string> {
  if (!batch || batch.mode !== 'generate') return new Set()
  const names = Object.keys(batch.entries).filter(name => name !== running && !generated.has(name))
  return new Set(generatedDrafts(batch, names).map(row => row.target))
}

/** 保存失败后允许重试，仅提交勾选时看到的草稿版本。 */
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

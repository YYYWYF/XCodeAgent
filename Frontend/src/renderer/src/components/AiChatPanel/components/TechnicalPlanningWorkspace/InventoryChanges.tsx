import type { ReactElement } from 'react'
import type { ApiItem, InventoryImpact, PlanningInputs } from '../../../../service/technicalPlanningConfiguration'
import './InventoryChanges.less'
import type { InventoryAnalysis } from './useInventoryRevision'

export type InventoryBaseline = Pick<PlanningInputs, 'items' | 'pages'> & {
  proposed?: InventoryImpact[]
}
export type ReviseRequirements = (request: string, baseline: InventoryBaseline) => Promise<void>

/** 页面与接口共同定位一次引用，保留同名接口的其他调用方。 */
function identity(item: ApiItem | InventoryImpact): string {
  return JSON.stringify([item.pageId, item.name])
}

type InventoryChange = InventoryImpact & { details?: string[] }

/** 即使用途原文没变，也列出影响接口调用和访问范围的差异。 */
function usageChanges(old: ApiItem, next: ApiItem): string[] {
  /** 登录要求未知时保留待确认状态。 */
  const access = (value: ApiItem) => value.requiresLogin == null ? '待确认' : value.requiresLogin ? '登录后访问' : '公开访问'
  /** 组合动作显示具体步骤，避免不同步骤看起来完全相同。 */
  const bindings = (value: ApiItem) => value.bindings?.map(b =>
    [b.actionId, b.stepId].filter(Boolean).join(' / ')).join('、') || '无'
  const fields = [
    ['访问要求', access(old), access(next)],
    ['首屏调用', old.initialLoad ? '是' : '否', next.initialLoad ? '是' : '否'],
    ['调用时机', old.trigger || '未填写', next.trigger || '未填写'],
    ['绑定动作', bindings(old), bindings(next)]
  ]
  return fields.filter(([, before, after]) => before !== after)
    .map(([label, before, after]) => label + '：' + before + ' → ' + after)
}

/** 清单确认前对照实际结果，未变化的接口不占用审阅空间。 */
export function inventoryChanges(before: ApiItem[], after: ApiItem[]): InventoryChange[] {
  const previous = new Map(before.map(row => [identity(row), row]))
  const changes: InventoryChange[] = []
  for (const row of after) {
    const old = previous.get(identity(row))
    previous.delete(identity(row))
    const details = old ? usageChanges(old, row) : []
    if (!old || old.purpose !== row.purpose || details.length) {
      changes.push({ ...row, action: old ? 'update' : 'add', details })
    }
  }
  for (const row of previous.values()) changes.push({ ...row, action: 'remove' })
  return changes
}

/** 核对后未改变的接口自动沿用，变更用途时必须有对应契约已覆盖的依据。 */
export function reusableContracts(inputs: PlanningInputs, items: ApiItem[], analysis?: InventoryAnalysis): string[] {
  if (!inputs.inventoryReview || !analysis) return []
  const changes = inventoryChanges(inputs.items, items)
  const edited = new Set(inventoryChanges(analysis.items, items).map(row => row.name))
  const affected = new Set([...inputs.inventoryReview.affected, ...changes.map(row => row.name)])
  return [...affected].filter(name => {
    if (!Object.prototype.hasOwnProperty.call(inputs.contracts ?? {}, name) || edited.has(name)) return false
    const related = changes.filter(row => row.name === name)
    return !related.length || (analysis.coveredContracts.includes(name) &&
      related.every(row => row.action === 'update' && !row.details?.length))
  })
}

/** 按接口而非页面引用统计本次确认结果，保留已删除接口的名称。 */
export function InventoryResult({ changes }: { changes: NonNullable<PlanningInputs['inventoryChanges']> }): ReactElement {
  const groups = [
    ['新增', changes.added], ['已变更', changes.changed], ['未变更', changes.unchanged],
    ['已移除', changes.removed], ['变更后沿用已保存契约', changes.reused]
  ] as const
  return <details className="pc-inventory-changes" open>
    <summary>API 清单修订结果 · 新增 {changes.added.length} · 变更 {changes.changed.length} · 未变更 {changes.unchanged.length} · 移除 {changes.removed.length}</summary>
    {groups.map(([label, names]) => names.length > 0 && <section key={label}>
      <strong>{label}</strong><div>{names.join('、')}</div>
    </section>)}
  </details>
}

/** 只有全部页面引用都被移除才标为删除接口，新增共享引用同样单独标注。 */
export function describeImpacts(baseline: InventoryBaseline, changes: InventoryChange[]) {
  const names = new Map(baseline.pages.map(page => [page.pageId, page.name]))
  const removed = new Set(changes.filter(row => row.action === 'remove').map(identity))
  const remaining = new Set([...baseline.items.filter(row => !removed.has(identity(row))),
    ...changes.filter(row => row.action === 'add')].map(row => row.name))
  return changes.map(row => {
    const previous = baseline.items.find(item => identity(item) === identity(row))
    const shared = baseline.items.some(item => item.name === row.name)
    const label = row.action === 'update' ? '修改' : row.action === 'add' ? shared ? '新增引用' : '新增接口'
      : remaining.has(row.name) ? '解除引用' : '删除接口'
    return {
      title: [label, names.get(row.pageId) || row.pageId, row.name].join(' · '),
      details: row.details, before: previous?.purpose, after: row.action === 'remove' ? undefined : row.purpose
    }
  })
}

/** 冲突阶段预览影响，清单阶段再次展示实际差异，最终以确认的清单为准。 */
export function InventoryChanges({ baseline, changes, proposed = false }: {
  baseline: InventoryBaseline; changes: InventoryChange[]; proposed?: boolean
}): ReactElement | null {
  if (!changes.length) return null
  return <details className="pc-inventory-changes" open>
    <summary>{proposed ? '预计影响的接口' : '接口清单变更'}（{changes.length}）</summary>
    {describeImpacts(baseline, changes).map(({ title, before, after, details }, index) =>
      <section key={index}>
        <strong>{title}</strong>
        {before && before !== after && <del>{before}</del>}
        {after && after !== before && <div>{after}</div>}
        {details?.map(detail => <div key={detail}>{detail}</div>)}
        {after && after === before && !details?.length && <div>功能描述未变，请核对调用条件及操作绑定。</div>}
      </section>)}
  </details>
}

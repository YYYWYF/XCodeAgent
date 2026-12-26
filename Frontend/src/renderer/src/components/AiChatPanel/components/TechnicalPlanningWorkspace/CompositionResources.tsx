import { Select } from 'antd'
import { ApiOutlined, DatabaseOutlined } from '@ant-design/icons'
import type { ReactElement } from 'react'
import type { OperationRef, SourceChoice, TableRef } from '../../../../service/technicalPlanningConfiguration'

export type CatalogEntry = { ref: SourceChoice; label: string; runiu?: boolean }

/** 使用完整目录身份区分同名接口，资源顺序不影响契约确认状态。 */
function resourceKey(ref: TableRef | OperationRef): string {
  return JSON.stringify('table' in ref ? [ref.sourceId, ref.table] : [ref.sourceId, ref.directoryId, ref.operationId])
}

/** 比较当前规则所依赖的资源集合。 */
export function selectionKey(source: SourceChoice): string {
  return JSON.stringify([...(source.tables || []), ...(source.operations || [])].map(resourceKey).sort())
}

/** 从现有目录选项中提取可提交的引用，过滤仅代表数据库连接的条目。 */
function refsOf(options: CatalogEntry[]) {
  const tables = new Map<string, { ref: TableRef; label: string }>()
  const operations = new Map<string, { ref: OperationRef; label: string }>()
  for (const { ref, label, runiu } of options) {
    const table = ref.tables?.[0]
    if (ref.kind === 'table' && table) tables.set(resourceKey(table), { ref: table, label })
    if (!runiu && ref.kind === 'external' && ref.sourceId && ref.directoryId && ref.operationId) {
      const op = { sourceId: ref.sourceId, directoryId: ref.directoryId, operationId: ref.operationId }
      operations.set(resourceKey(op), { ref: op, label })
    }
  }
  return { tables, operations }
}

/** 在汇总处展示已选资源，目录不可用时仍保留可识别的原引用。 */
export function compositionLabels(source: SourceChoice, options: CatalogEntry[]): string[] {
  const { operations } = refsOf(options)
  return [
    ...(source.tables || []).map(t => t.table),
    ...(source.operations || []).map(op => operations.get(resourceKey(op))?.label || op.operationId)
  ]
}

/** 失效资源仍可从选择框中移除，禁止静默删除后继续生成。 */
function ResourceSelect<T extends TableRef | OperationRef>({ title, values, catalog, loading, disabled, onSelect }: {
  title: string
  values: T[]
  catalog: Map<string, { ref: T; label: string }>
  loading: boolean
  disabled: boolean
  onSelect: (next: T[]) => void
}): ReactElement {
  const options = Array.from(catalog, ([value, entry]) => ({ value, label: entry.label }))
  const refs = new Map(values.map(ref => [resourceKey(ref), ref] as const))
  for (const [value, ref] of refs) {
    if (!catalog.has(value)) options.push({ value, label: (loading ? '' : '目录中未找到 · ') +
      ('table' in ref ? ref.table : ref.operationId) })
  }
  return <Select<string[]> aria-label={title} mode="multiple" allowClear
    showSearch optionFilterProp="label" placeholder={title + '（可多选）'} loading={loading}
    notFoundContent={loading ? '正在读取资源…' : '暂无匹配的资源'}
    disabled={disabled || loading} options={options} value={values.map(resourceKey)}
    onChange={keys => onSelect(keys.map(key => catalog.get(key)?.ref || refs.get(key)!))} />
}

/** 数据表和外部接口可以同时使用，纯计算场景允许全部留空。 */
export function CompositionResources({ source, options, loading, disabled, onChange, children }: {
  children?: (tables: ReactElement, operations: ReactElement) => ReactElement
  source: SourceChoice
  options: CatalogEntry[]
  loading: boolean
  disabled: boolean
  onChange: (next: SourceChoice) => void
}): ReactElement {
  const catalog = refsOf(options)
  const tablePicker = <ResourceSelect title="选择数据表" values={source.tables || []} catalog={catalog.tables}
    loading={loading} disabled={disabled} onSelect={tables => onChange({ ...source, tables })} />
  const operationPicker = <ResourceSelect title="选择外部 API" values={source.operations || []} catalog={catalog.operations}
    loading={loading} disabled={disabled} onSelect={operations => onChange({ ...source, operations })} />
  if (children) return children(tablePicker, operationPicker)
  return <section className="pi-compose pc-catalog">
    <div className="pc-heading">
      <span><strong>编排资源</strong>（选填）</span>
      <small>AI 只读取所选资源的结构</small>
    </div>
    <div className="pc-resource-row">
      <span><DatabaseOutlined />数据表</span>
      {tablePicker}
    </div>
    <div className="pc-resource-row">
      <span><ApiOutlined />外部 API</span>
      {operationPicker}
    </div>
  </section>
}

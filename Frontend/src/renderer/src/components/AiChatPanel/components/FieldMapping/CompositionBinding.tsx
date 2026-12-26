import { DownOutlined, UpOutlined } from '@ant-design/icons'
import { Button, Input } from 'antd'
import { useState, type ReactElement } from 'react'
import type { DataSourceCatalog } from '../../../../typings'
import type { SelectedDataTable } from '../../../../service/dataSources'
import type { SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import { CompositionResources, type CatalogEntry } from '../TechnicalPlanningWorkspace/CompositionResources'
import type { BindingEntry } from './useBindingWorkspace'
import { mappingResources } from './model'
import './CompositionBinding.less'

/** 优先恢复已编辑的资源，再使用规划依赖或映射实际引用的资源。 */
export function compositionSource(entry: BindingEntry): SourceChoice {
  if (entry.composition) return entry.composition
  const { draft } = entry.value
  const planned = !entry.value.selection && (draft.composition || entry.preparation.payload.plannedComposition)
  const rules = draft.implementationDescription || ''
  if (planned) return { kind: 'compose', ...planned, rules }
  const resources = mappingResources(draft)
  return {
    kind: 'compose', rules,
    tables: resources.flatMap(ref => ref.sourceType === 'database'
      ? [ref.table, ...(draft.databaseJoins || []).map(join => join.table)].map(table => ({ sourceId: ref.sourceId, table }))
      : []),
    operations: resources.flatMap(ref => ref.sourceType === 'external_api'
      ? [{ sourceId: ref.sourceId, directoryId: ref.directoryId, operationId: ref.operationId }] : [])
  }
}

/** 编辑和查看共用独立折叠卡片，仅编辑时标注填写要求。 */
export function CompositionSection({ title, hint, children }: {
  title: string; hint?: '必填' | '选填'; children: ReactElement
}): ReactElement {
  const [collapsed, setCollapsed] = useState(false)
  return <section className={`binding-section binding-composition${collapsed ? ' is-collapsed' : ''}`} aria-label={title}>
    <div className="database-section-heading">
      <div className="database-section-title is-card"><h4>{title}</h4>{hint && <span>{hint}</span>}</div>
      <Button className="database-section-toggle" type="text" aria-expanded={!collapsed}
        aria-label={`${collapsed ? '展开' : '收起'}${title}`} icon={collapsed ? <DownOutlined /> : <UpOutlined />}
        onClick={() => setCollapsed(value => !value)} />
    </div>
    {!collapsed && <div className="database-section-content">{children}</div>}
  </section>
}

/** 编排复用规划选源控件，目录沿用当前字段映射工作区的快照。 */
export default function CompositionBinding({ source, catalog, tables, loading, disabled, onChange }: {
  source: SourceChoice
  catalog: DataSourceCatalog
  tables: SelectedDataTable[]
  loading: boolean
  disabled: boolean
  onChange: (source: SourceChoice) => void
}): ReactElement {
  const options: CatalogEntry[] = tables.map(({ sourceId, table }) => ({
    ref: { kind: 'table', tables: [{ sourceId, table }] }, label: table
  }))
  for (const item of catalog.sources) {
    if (item.type !== 'external_api') continue
    for (const directory of item.directories) for (const op of directory.operations) {
      options.push({
        ref: { kind: 'external', sourceId: item.id, directoryId: directory.id, operationId: op.id },
        label: [item.name, directory.name, op.name, op.method + ' ' + op.path].join(' / ')
      })
    }
  }
  return <>
    <CompositionResources source={source} options={options} loading={loading} disabled={disabled} onChange={onChange}>
      {(tablePicker, operationPicker) => <>
        <CompositionSection title="数据表选择" hint="选填">{tablePicker}</CompositionSection>
        <CompositionSection title="外部 API 选择" hint="选填">{operationPicker}</CompositionSection>
      </>}
    </CompositionResources>
    <CompositionSection title="编排规则" hint="必填">
      <Input.TextArea aria-label="编排规则" required placeholder="描述数据获取顺序、关联条件和结果处理方式"
        autoSize={{ minRows: 4, maxRows: 12 }} maxLength={4000} spellCheck={false} disabled={disabled}
        value={source.rules || ''} onChange={event => onChange({ ...source, rules: event.target.value })} />
    </CompositionSection>
  </>
}

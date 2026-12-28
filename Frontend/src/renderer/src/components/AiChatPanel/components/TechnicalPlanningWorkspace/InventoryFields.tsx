import { useEffect, useRef, useState, type ReactElement } from 'react'
import { Button, Input, Select, Tag } from 'antd'
import { ApiOutlined, ExclamationCircleOutlined, PlusOutlined } from '@ant-design/icons'
import type { SourceChoice, TableRef } from '../../../../service/technicalPlanningConfiguration'
import { compositionLabels, CompositionResourceSummary, type CatalogEntry } from './CompositionResources'
import type { BatchRow } from './planningBatch'
import { keyOf, tableKey } from './planningSources'

export const kinds = { table: '数据库', external: '外部 API', runiu: '孺牛 API', compose: '业务编排' }
type SourceKind = keyof typeof kinds

type SourceRowProps = {
  name: string
  source: SourceChoice | null
  catalog: CatalogEntry[]
  frontendOnly: boolean
  runiuEnabled: boolean
  runiuPending: boolean
  disabled: boolean
  readOnly?: boolean
  cells?: boolean
  loading: boolean
  issue: string
  row?: BatchRow
  recommending?: boolean
  onRestore?: () => void
  onChange: (next: SourceChoice, pendingRuniu?: boolean) => void
  onCreate: () => void
}

/** 来源类型与资源并排展示，契约状态统一由接口标题呈现。 */
export function SourceRow({ name, source, catalog, frontendOnly, runiuEnabled, runiuPending, disabled, readOnly, cells, loading, issue,
  row, recommending, onChange, onCreate, onRestore }: SourceRowProps): ReactElement {
  // 孺牛待选类型仅用于当前控件，选定接口后仍提交原有目录引用。
  const selected = source?.operationId ? catalog.find(option => keyOf(option.ref) === keyOf(source)) : undefined
  const kind = runiuEnabled && !frontendOnly && (selected?.runiu || runiuPending)
    ? 'runiu' : source?.kind
  const choices = catalog.filter(option => option.ref.kind === source?.kind &&
    (option.ref.kind !== 'external' || Boolean(option.runiu) === (kind === 'runiu')))
  // 多选只改变数据库查询涉及的表，来源类型始终为数据库。
  const kindOptions = Object.entries(kinds)
    .filter(([value]) => value !== 'runiu' || runiuEnabled)
    .map(([value, label]) => ({ value, label }))

  /** 将展示类型转换为当前选择，等待用户选定具体孺牛接口。 */
  function changeKind(next: SourceKind): void {
    onChange({ kind: next === 'runiu' ? 'external' : next }, next === 'runiu')
  }

  if (readOnly) {
    if (source?.kind === 'compose') return <CompositionResourceSummary source={source} options={catalog} />
    const labels = source?.kind === 'external'
      ? [choices.find(option => keyOf(option.ref) === keyOf(source))?.label || source.operationId].filter(Boolean)
      : source ? compositionLabels(source, catalog) : []
    return <div className="pc-resources" aria-label={name + '的已配置来源'}>
      <strong>{kind ? kinds[kind] : '来源未配置'}</strong>
      {labels.map((label, index) => <Tag key={index}>{label}</Tag>)}
    </div>
  }
  const progress = row?.entry?.status
  const waiting = progress === 'queued' || progress === 'interrupted' || progress === 'running'
  const showIssue = !loading && !recommending && source && issue && (source.kind !== 'external' || source.operationId)
  const typeControl = frontendOnly ? <span className="pi-kind"><ApiOutlined />外部 API</span> :
      <Select<SourceKind> className="pi-source-type" aria-label={name + '的来源类型'}
        disabled={disabled || loading || waiting} placeholder="选择来源类型"
        value={kind} options={kindOptions} onChange={changeKind} />
  const resourceControl = <div className="pi-resource">
      {source?.kind === 'table' ? <TablePicker choices={choices}
        selected={source.tables || []} disabled={disabled || waiting || loading}
        createLabel={row?.entry?.problemKind === 'gap' && source.tables?.length ? '设计表变更' : '新建表'}
        onCreate={onCreate}
        onChange={tables => onChange({ kind: 'table', tables })} />
        : source?.kind === 'compose' ? <span className="pi-rule-summary">
          开发阶段配置编排逻辑
          {!!source.tables?.length && ` · ${source.tables.length} 张表`}
          {!!source.operations?.length && ` · ${source.operations.length} 个外部 API`}
        </span> : source ? <Select aria-label={name + '的' + (kind === 'runiu' ? kinds.runiu : kinds.external)} disabled={disabled || waiting || loading}
          showSearch optionFilterProp="label" placeholder={kind === 'runiu' ? '选择孺牛 API' : '选择外部 API'}
          notFoundContent={kind === 'runiu' ? '暂无匹配的孺牛 API，可在右上角管理孺牛 API' : '暂无匹配的接口'}
          value={choices.find(o => keyOf(o.ref) === keyOf(source)) ? keyOf(source) : undefined}
          options={choices.map(o => ({ value: keyOf(o.ref), label: o.label }))}
          onChange={value => onChange(choices.find(o => keyOf(o.ref) === value)!.ref)} />
          : <span className="pi-rule-summary">可由 AI 自动匹配</span>}
    </div>
  // 表格和独立编辑器共用同一组选源控件与校验，避免不同入口的资源过滤不一致。
  if (cells) return <>
    <td className="pi-source-row">{typeControl}</td>
    <td className="pi-source-row">{resourceControl}</td>
  </>
  return <div className="pi-source-row">
    {typeControl}
    {resourceControl}
    {showIssue && <div className="pi-row-message" role="status"><ExclamationCircleOutlined />{issue}</div>}
    {onRestore && <div className="pi-row-message">
      <ExclamationCircleOutlined />来源已修改，需重新生成契约。
      <Button size="small" type="link" disabled={disabled || loading} onClick={onRestore}>恢复原来源</Button>
    </div>}
  </div>
}

const TABLE_DESIGN_ACTION = 'create-table'

/** 保留失效表供用户移除，从下拉菜单打开建表时保留已选表。 */
function TablePicker({ choices, selected, disabled, createLabel, onCreate, onChange }: {
  choices: CatalogEntry[]; selected: TableRef[]; disabled: boolean; createLabel: string
  onCreate: () => void; onChange: (tables: TableRef[]) => void
}): ReactElement {
  const [open, setOpen] = useState(false)
  const entries = new Map<string, { table: TableRef; label: string }>()
  for (const choice of choices) {
    const table = choice.ref.tables?.[0]
    if (table) entries.set(tableKey(table), { table, label: choice.label })
  }
  for (const table of selected) {
    const key = tableKey(table)
    if (!entries.has(key)) entries.set(key, { table, label: table.table + (disabled ? '' : '（已失效）') })
  }
  /** 将建表菜单项作为操作处理，表引用继续由当前选择控制。 */
  function selectTables(keys: string[]): void {
    if (keys.includes(TABLE_DESIGN_ACTION)) {
      setOpen(false)
      onCreate()
      return
    }
    onChange(keys.flatMap(key => {
      const entry = entries.get(key)
      return entry ? [entry.table] : []
    }))
  }

  // 即使目录为空也可设计外部建表 SQL。
  return <Select<string[]> mode="multiple" aria-label="选择数据表" disabled={disabled}
    open={!disabled && open} onDropdownVisibleChange={setOpen}
    allowClear showArrow showSearch placeholder="选择数据表，可多选"
    filterOption={(value, option) => option?.value === TABLE_DESIGN_ACTION ||
      (entries.get(String(option?.value))?.label ?? '').toLowerCase().includes(value.trim().toLowerCase())}
    maxTagCount="responsive" value={selected.map(tableKey)}
    options={[
      ...Array.from(entries, ([value, entry]) => ({ value, label: entry.label })),
      { value: TABLE_DESIGN_ACTION, label: <span className="pi-table-design-option"><PlusOutlined />{createLabel}</span> }
    ]}
    onChange={selectTables} />
}

/** 长描述可手动展开，切换编辑焦点时保持行高稳定。 */
export function PurposeEditor({ value, disabled, onChange }: {
  value: string; disabled: boolean; onChange: (value: string) => void
}): ReactElement {
  const [expanded, setExpanded] = useState(false)
  const [overflow, setOverflow] = useState(false)
  const container = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const area = container.current?.querySelector('textarea')
    if (!area || expanded) return
    /** 根据文本框实际高度判断溢出，兼顾窗口缩放和折叠页重新打开。 */
    const measure = (): void => setOverflow(area.scrollHeight > area.clientHeight + 1)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(area)
    return () => observer.disconnect()
  }, [value, expanded])
  return <div className="pi-purpose" ref={container}>
    <Input.TextArea aria-label="功能描述" placeholder="功能描述、触发条件和期望结果"
      autoSize={expanded ? true : { maxRows: 3 }} maxLength={2000}
      disabled={disabled} value={value} onChange={e => onChange(e.target.value)} />
    {(expanded || overflow) && <Button type="link" size="small" aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>{expanded ? '收起' : '展开全文'}</Button>}
  </div>
}

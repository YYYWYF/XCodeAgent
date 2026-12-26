import { useState, type ReactElement } from 'react'
import { Button, Checkbox, Input, Tabs, Tag, Typography } from 'antd'
import { DownOutlined, ReloadOutlined, UpOutlined } from '@ant-design/icons'
import type { ApiItem, PlanningInputs, TablePlan, TableRef, TableRelation, TableUsage } from '../../../../service/technicalPlanningConfiguration'
import { TableReview } from './TableReview'

type ScopeProps = {
  item: ApiItem
  inputs: PlanningInputs
  selectedTables: TableRef[]
  covered: string[]
  disabled: boolean
  collapsed: boolean
  onCollapse: (collapsed: boolean) => void
  feedback: string
  onFeedback: (value: string) => void
  started: boolean
  canCollapse: boolean
  onChange: (names: string[]) => void
}

/** 从已确认清单中标识同页或共用表的候选，用户明确决定覆盖范围。 */
export function TableDesignScope({ item, inputs, selectedTables, covered, disabled, onChange,
  collapsed, onCollapse, feedback, onFeedback, started, canCollapse }: ScopeProps): ReactElement {
  const [showAll, setShowAll] = useState(false)
  const candidates = new Map<string, { shared: boolean; samePage: boolean; purpose: string }>()
  const currentPages = new Set(inputs.items.filter(row => row.name === item.name).map(row => row.pageId))
  inputs.items.forEach((row, index) => {
    if (row.name === item.name) return
    const previous = candidates.get(row.name)
    const shared = inputs.sources?.[index]?.tables?.some(ref => selectedTables.some(selected =>
      selected.sourceId === ref.sourceId && selected.table === ref.table))
    candidates.set(row.name, {
      shared: !!(previous?.shared || shared),
      samePage: !!(previous?.samePage || currentPages.has(row.pageId)),
      purpose: row.purpose
    })
  })
  const entries = Array.from(candidates).sort(([, a], [, b]) =>
    Number(b.shared) - Number(a.shared) || Number(b.samePage) - Number(a.samePage))
  return <section className="pc-table-scope">
    <header>
      <strong>{collapsed ? item.name : '覆盖接口'}</strong>
      <small>{collapsed ? `覆盖 ${covered.length} 个接口` : `已选 ${covered.length} / 24`}</small>
      {canCollapse && <Button type="link" size="small" aria-expanded={!collapsed}
        icon={collapsed ? <DownOutlined /> : <UpOutlined />} onClick={() => onCollapse(!collapsed)}>
        {collapsed ? started ? '查看范围' : '调整建表要求' : '收起'}
      </Button>}
    </header>
    {!collapsed && <>
    <div className="pc-table-scope-list">
      <div><Checkbox checked disabled aria-label={item.name} /><strong>{item.name}</strong><Tag>当前接口</Tag>
        <details><summary>接口用途</summary>{item.purpose}</details>
      </div>
      {entries.filter(([name, info]) => showAll || info.shared || info.samePage || covered.includes(name)).map(([name, info]) =>
        <div key={name} title={info.purpose}>
          <Checkbox checked={covered.includes(name)} disabled={disabled || (!covered.includes(name) && covered.length >= 24)}
            onChange={event => onChange(event.target.checked ? [...covered, name] : covered.filter(value => value !== name))}>
            {name}
          </Checkbox>
          {info.shared ? <Tag>共用表</Tag> : info.samePage ? <Tag>同页</Tag> : null}
          {Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name) && <Tag>契约已确认</Tag>}
          <details><summary>接口用途</summary>{info.purpose}</details>
        </div>)}
    </div>
    {entries.some(([, info]) => !info.shared && !info.samePage) && <Button type="link" size="small" onClick={() => setShowAll(!showAll)}>
      {showAll ? '收起其他接口' : '查看其他接口'}
    </Button>}
    {!started && <div className="pc-feedback">
      <label htmlFor="pc-table-feedback"><strong>建表要求</strong>（选填）</label>
      <Input.TextArea id="pc-table-feedback" autoSize={{ minRows: 2, maxRows: 6 }} showCount
        placeholder="补充拆表、字段或关联要求" disabled={disabled} maxLength={4000}
        value={feedback} onChange={event => onFeedback(event.target.value)} />
    </div>}
    </>}
  </section>
}

type ReviewProps = {
  inputs: PlanningInputs
  plans: TablePlan[]
  usage: TableUsage[]
  relations: TableRelation[]
  results: string[]
  locked: boolean
  onExecute?: (table: string) => void
  onRegenerate?: () => void
  activeTab?: string
  onTabChange?: (key: string) => void
}

/** 在同一方案中切换字段、SQL 和接口使用关系。 */
export function TableDesignReview({ inputs, plans, usage, relations, results, locked, onExecute,
  onRegenerate, activeTab, onTabChange }: ReviewProps): ReactElement {
  const tables = Array.from(new Set([...plans.map(plan => plan.table), ...usage.flatMap(row => row.tables)]))
  const review = { inputs, plans, preview: true, usage, results, locked, onExecute }
  const matrix = <div className="pc-table-usage">
      <div className="pc-table-usage-cards">{tables.map(name => {
        const plan = plans.find(entry => entry.table === name)
        return <div key={name}><code>{name}</code><Tag>{plan?.operation === 'create' ? '新建表' : plan ? '新增字段' : '复用表'}</Tag>
          {plan?.description && <p>{plan.description}</p>}
        </div>
      })}</div>
      {relations.map((link, index) => <div key={index}>
        <code>{link.fromTable}.{link.fromColumn}</code> · {link.cardinality} → <code>{link.toTable}.{link.toColumn}</code>
      </div>)}
      <table aria-label="接口使用关系">
        <thead><tr><th scope="col">接口</th>{tables.map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
        <tbody>{usage.map(row => <tr key={row.target}><th scope="row">{row.target}</th>
          {tables.map(name => <td key={name}>{row.tables.includes(name) ? <span aria-label="使用">✓</span> : '—'}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
  if (!plans.length) return matrix
  const missing = plans.some(plan => !plan.sql)
  return <Tabs size="small" activeKey={activeTab} onChange={onTabChange} items={[
    { key: 'fields', label: `表结构 · ${plans.length}`, children: <TableReview {...review} view="fields" /> },
    { key: 'sql', label: 'SQL 预览', children: <>
      <div className="pc-heading pc-sql-tools">
        <small>{missing ? '请先完成所有表的 SQL 生成。' : results.every(s => s === '结构已核验') && results.length === plans.length
          ? '所有表均已核验。' : plans[0].builtin ? '请逐表确认执行，再核验实际表结构。' : '请自行执行 SQL，建表后点击「数据库表」导入，再返回选择实际表。'}</small>
        {!plans[0].builtin && plans.length > 1 && !missing && !locked &&
          <Typography.Text copyable={{ text: plans.map(plan => plan.sql).join('\n\n') }}>复制全部 SQL</Typography.Text>}
        {onRegenerate && !missing && <Button type="link" size="small" disabled={locked} icon={<ReloadOutlined />}
          onClick={onRegenerate}>重新生成 SQL</Button>}
      </div>
      <TableReview {...review} view="sql" />
    </> },
    { key: 'usage', label: '接口使用关系', children: matrix }
  ]} />
}

import { useState, type ReactElement } from 'react'
import { Alert, Button, Popconfirm, Tabs, Tag, Typography } from 'antd'
import { ReloadOutlined, RightOutlined } from '@ant-design/icons'
import { requestTechnicalConfiguration, type PlanningInputs, type TablePlan, type TableUsage } from '../../../../service/technicalPlanningConfiguration'

type Props = {
  inputs: PlanningInputs
  plans: TablePlan[]
  context?: Parameters<typeof requestTechnicalConfiguration>[0]
  preview?: boolean
  target?: string
  usage?: TableUsage[]
  view?: 'fields' | 'sql'
  results?: string[]
  locked?: boolean
  onExecute?: (table: string) => void
}

/** 按物理表展示操作、字段和关联接口，核验状态只代表本次读取结果。 */
export function TableReview({ plans, inputs, context, preview, target, usage, view, results, locked, onExecute }: Props): ReactElement {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [checks, setStatuses] = useState<string[]>([])
  const statuses = results || checks

  /** 外部执行或模拟库创建后按实际列核验，失败时清除上次结果。 */
  async function inspect(): Promise<void> {
    if (!context) return
    setBusy(true)
    setStatuses([])
    setError('')
    try {
      const result = await requestTechnicalConfiguration(context, { action: 'inspectTables' })
      setStatuses(result.statuses || [])
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取表结构失败，请刷新后重试。')
    } finally { setBusy(false) }
  }

  return <section className="pc-table-review">
    {!view && <div className="pc-table-head">
      <strong>{preview ? '表结构与执行状态' : '已核验表方案'} · {plans.length}</strong>
      {context && <Button icon={<ReloadOutlined />} loading={busy} onClick={() => void inspect()}>重新读取并核验结构</Button>}
    </div>}
    {error && <Alert type="error" showIcon message={error} />}
    {plans.map((plan, i) => {
      const related = new Set(usage ? usage.filter(row => row.tables.includes(plan.table)).map(row => row.target)
        : inputs.items.filter((_, index) => inputs.sources?.[index]?.tables?.some(
          ref => ref.sourceId === plan.sourceId && ref.table === plan.table)).map(item => item.name))
      if (target) related.add(target)
      const status = !plan.sql ? '待生成 SQL' : statuses[i] || (preview ? plan.builtin ? '待执行' : '待外部执行' : '')
      const sections = [
            { key: 'fields', label: plan.operation === 'create' ? '目标结构' : '新增列',
              children: <table aria-label={plan.table + ' 的字段'}>
                <thead><tr><th>字段名</th><th>说明</th><th>类型</th><th>约束</th></tr></thead>
                <tbody>{plan.fields.map(field => <tr key={field.name}>
                  <td><code>{field.name}</code></td><td>{[field.label, field.description, field.enumValues?.join('、')].filter(Boolean).join(' · ')}</td><td>{field.type}</td>
                  <td>{field.primaryKey ? '主键' : field.required ? '非空' : '可空'}</td>
                </tr>)}</tbody>
              </table> },
            { key: 'sql', label: 'SQL 预览', children: <>
              <pre>{plan.sql || '待生成 SQL'}</pre>
              {preview && plans.every(row => row.sql) && statuses[i] !== '结构已核验' && (plan.builtin
                ? <Popconfirm title={'确认在模拟库执行 ' + plan.table + ' 的 SQL？关闭抽屉不会撤销变更。'}
                    okText="确认执行" cancelText="取消" onConfirm={() => onExecute?.(plan.table)}>
                    <Button type="primary" disabled={locked || !onExecute || (!!statuses[i] && !['待执行', '执行失败 · 可重试'].includes(statuses[i]))}>
                      {plan.operation === 'create' ? '创建模拟表' : '执行新增字段'}
                    </Button>
                  </Popconfirm>
                : <Typography.Paragraph copyable={locked ? false : { text: plan.sql }}>在外部数据库执行 SQL</Typography.Paragraph>)}
            </> }
      ]
      return <details key={JSON.stringify([plan.sourceId, plan.schema, plan.table])} open={preview && (!view || i === 0)}>
        <summary>
          <RightOutlined className="pc-table-caret" />
          <strong>{plan.name}</strong>
          <code>{plan.table}</code>
          <Tag>{plan.operation === 'create' ? '新建表' : '新增字段'} · {plan.fields.length} 个字段</Tag>
          {status && <span role="status" className={status === '结构已核验' ? 'pc-verified' : ''}>{status}</span>}
        </summary>
        <div className="pc-table-content">
          {view !== 'sql' && plan.description && <p>{plan.description}</p>}
          {!view && !!related.size && <p>关联接口　{Array.from(related).join('、')}</p>}
          {view ? sections.find(section => section.key === view)?.children
            : <Tabs size="small" defaultActiveKey={preview ? 'sql' : 'fields'} items={sections} />}
        </div>
      </details>
    })}
  </section>
}

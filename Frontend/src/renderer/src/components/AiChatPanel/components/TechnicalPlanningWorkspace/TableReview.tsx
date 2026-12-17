import { useState, type ReactElement } from 'react'
import { Alert, Button, Popconfirm, Space, Tabs, Tag, Typography } from 'antd'
import { requestTechnicalConfiguration, type PlanningInputs, type TablePlan } from '../../../../service/technicalPlanningConfiguration'

type Props = {
  inputs: PlanningInputs
  plans: TablePlan[]
  context?: Parameters<typeof requestTechnicalConfiguration>[0]
  preview?: boolean
  target?: string
  results?: string[]
  locked?: boolean
  onExecute?: (table: string) => void
}

/** 共享表以连接、库和物理表展示，核验状态只代表本次读取结果。 */
export function TableReview({ plans, inputs, context, preview, target, results, locked, onExecute }: Props): ReactElement {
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

  return <section>
    <Space wrap>
      <strong>{preview ? '表结构与执行状态' : '已核验表方案'} · {plans.length}</strong>
      {context && <Button loading={busy} onClick={() => void inspect()}>重新读取并核验结构</Button>}
    </Space>
    {error && <Alert type="error" message={error} />}
    {plans.map((plan, i) => {
      const related = new Set(inputs.items.filter((_, index) => inputs.sources?.[index]?.tables?.some(
        ref => ref.sourceId === plan.sourceId && ref.table === plan.table)).map(item => item.name))
      if (target) related.add(target)
      return <details key={JSON.stringify([plan.sourceId, plan.schema, plan.table])} open={preview}>
        <summary>
          <Tag>{plan.operation === 'create' ? '新建表' : '新增字段'}</Tag>
          {plan.table}　{plan.name}
          {preview && <Tag>{statuses[i] || (plan.builtin ? '待执行' : '待外部执行')}</Tag>}
          {!preview && statuses[i] && <Tag>{statuses[i]}</Tag>}
        </summary>
        <p>{plan.description}</p>
        <p>关联接口　{Array.from(related).join('、')}</p>
        <Tabs size="small" defaultActiveKey={preview ? 'sql' : 'fields'} items={[
          { key: 'fields', label: plan.operation === 'create' ? '目标结构' : '新增列',
            children: plan.fields.map(field => <p key={field.name}>
              <code>{field.name}</code>　{field.label}　{field.type}　{field.primaryKey ? '主键' : field.required ? '非空' : '可空'}
            </p>) },
          { key: 'sql', label: 'SQL 预览', children: <>
            <pre style={{ overflowX: 'auto' }}>{plan.sql}</pre>
            {preview && statuses[i] !== '结构已核验' && (plan.builtin
              ? <Popconfirm title={'确认在模拟库执行 ' + plan.table + ' 的 SQL？关闭抽屉不会撤销变更。'}
                  okText="确认执行" cancelText="取消" onConfirm={() => onExecute?.(plan.table)}>
                  <Button type="primary" disabled={locked || !onExecute || (!!statuses[i] && !['待执行', '执行失败 · 可重试'].includes(statuses[i]))}>
                    {plan.operation === 'create' ? '创建模拟表' : '执行新增字段'}
                  </Button>
                </Popconfirm>
              : <Typography.Paragraph copyable={{ text: plan.sql }}>复制 SQL，在外部数据库执行</Typography.Paragraph>)}
          </> }
        ]} />
      </details>
    })}
  </section>
}

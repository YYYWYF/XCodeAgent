import { useState, type ReactElement } from 'react'
import { Alert, Button, Drawer, Input, Space, Spin } from 'antd'
import { requestDevelopmentTables, type DevelopmentTableContext } from '../../../../service/developmentTables'
import type { SourceChoice, TablePlan, TableProposal, TableRelation } from '../../../../service/technicalPlanningConfiguration'
import { TableReview } from '../TechnicalPlanningWorkspace/TableReview'
import { useTableSql } from '../TechnicalPlanningWorkspace/useTableSql'
import '../TechnicalPlanningWorkspace/ContractDrawer.less'

export type TableOptions = {
  context: DevelopmentTableContext
  target: string
  builtin: boolean
  refresh: () => void
  openSources?: (action: 'configure_connection' | 'add_tables') => void
}
type Props = TableOptions & { source: SourceChoice; disabled: boolean; onChange: (value: SourceChoice) => void }

/** 将建表限制在一个业务编排，执行只改变真实表，采用后仍需显式确认接口设计。 */
export default function CompositionTables({ context, target, builtin, source, disabled, onChange, refresh, openSources }: Props): ReactElement {
  const [visible, setVisible] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [feedback, setFeedback] = useState('')
  const [plans, setPlans] = useState<TablePlan[]>([])
  const [proposal, setProposal] = useState<TableProposal>()
  const [relations, setRelations] = useState<TableRelation[]>([])
  const [statuses, setStatuses] = useState<string[]>([])
  const [names, setNames] = useState<string[]>([])
  const [selection, setSelection] = useState<SourceChoice>({ kind: 'table' })
  const [submitted, setSubmitted] = useState(false)
  const { generateSql, issues, progress } = useTableSql(context, target, selection, (base, changes) => {
    setProposal(base)
    setPlans(changes)
  })
  const ready = names.length > 0 && plans.every((_, i) => statuses[i] === '结构已核验')
  const complete = plans.length > 0 && plans.every(p => p.sql)
  const locked = busy || disabled

  /** 统一锁定异步动作，错误保留可核验的 SQL。 */
  async function run(action: () => Promise<unknown>): Promise<void> {
    setBusy(true)
    setError('')
    try { await action() }
    catch (reason) { setError(reason instanceof Error ? reason.message : '操作未完成，请重试。') }
    finally { setBusy(false) }
  }

  /** 从服务器找回已受理的操作，未执行的草稿不作为变更记录。 */
  function open(): void {
    const tables = source.tables || []
    const ref: SourceChoice = { kind: 'table', sourceId: builtin ? 'application-database' : tables[0]?.sourceId, tables }
    setVisible(true)
    setSelection(ref)
    setNames([])
    setPlans([])
    setStatuses([])
    setProposal(undefined)
    setSubmitted(false)
    void run(async () => {
      const { pending } = await requestDevelopmentTables(context, { action: 'readPending', target, source: ref })
      if (!pending?.length) return
      const changes = pending.map(p => p.plan)
      const selected = pending[0].source
      setSelection(selected)
      setProposal({ changes, sourceId: changes[0].sourceId })
      setPlans(changes)
      setNames(changes.map(p => p.table))
      setStatuses(pending.map(p => p.operationId ? '已受理 · ' + p.operationId : '结果待核对'))
      setSubmitted(true)
    })
  }

  /** 复用规划的表结构设计和逐表 SQL 生成逻辑，模型不会提交写操作。 */
  async function design(): Promise<void> {
    setPlans([])
    setNames([])
    setStatuses([])
    setProposal(undefined)
    const result = await requestDevelopmentTables(context, {
      action: 'designTables', target, source: selection, feedback: [source.rules, feedback].filter(Boolean).join('\n').slice(-4000)
    })
    if (result.tableQuestions?.length) throw new Error(result.tableQuestions.map(row =>
      [row.question, row.reason, row.suggestion].filter(Boolean).join(' · ')).join('\n'))
    if (result.question) throw new Error(result.question)
    const used = result.tableUsage?.find(row => row.target === target)?.tables
    if (!used?.length) throw new Error('缺少当前接口的用表说明。')
    setNames(used)
    setRelations(result.tableRelations || [])
    if (result.proposal && result.changes?.length) {
      await generateSql(result.proposal, result.changes, result.tableRelations || [], feedback)
    }
  }

  /** 仅单表按钮的二次确认发起写入，刷新始终为只读核验。 */
  async function check(table?: string): Promise<void> {
    if (!proposal || !complete || !builtin) return
    if (table) setSubmitted(true)
    setStatuses(plans.map((p, i) => p.table === table ? '结果待核对' : statuses[i] === '结构已核验' ? '' : statuses[i]))
    const result = await requestDevelopmentTables(context, {
      action: table ? 'executeTable' : 'verifyTables', target, source: selection, proposal, table, confirmed: !!table
    })
    if (result.statuses?.length === plans.length) {
      setStatuses(result.statuses.map((status, i) => status === '待执行' && /已受理|待核对|执行中/.test(statuses[i] || '') ? '结果待核对' : status))
      if (result.statuses.includes('结构已核验')) refresh()
    } else if (result.operationId) {
      setStatuses(plans.map((p, i) => p.table === table ? '已受理 · ' + result.operationId : statuses[i]))
    } else throw new Error('执行结果未知，请刷新核验。')
  }

  /** 只合并确认采用的引用，不清除已有表、外部接口和编排规则。 */
  function apply(): void {
    const sourceId = selection.sourceId
    if (!ready || !sourceId) return
    const tables = [...(source.tables || [])]
    for (const table of names) {
      if (!tables.some(t => t.table === table && t.sourceId === sourceId)) tables.push({ sourceId, table })
    }
    onChange({ ...source, tables })
    refresh()
    setVisible(false)
  }

  return <>
    <Button type="link" disabled={disabled} onClick={open}>新建表 / 追加字段</Button>
    <Drawer title={'数据表设计 · ' + target} width="min(780px, 94vw)" open={visible}
      closable={!busy} maskClosable={!busy} keyboard={!busy} onClose={() => setVisible(false)}>
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Alert type="info" showIcon message={builtin ? '逐表确认后才会执行 SQL。关闭抽屉不会撤销已执行的变更。'
          : '外部数据库仅生成 SQL。自行执行后，请导入实际表，再从数据表选择中关联。'} />
        {error && <Alert type="error" showIcon message={error} />}
        {!submitted && <>
          <Input.TextArea aria-label="表设计要求" disabled={locked} maxLength={4000} autoSize={{ minRows: 3, maxRows: 8 }}
            placeholder="说明需要存储的数据，或要为已选表追加的字段" value={feedback} onChange={event => setFeedback(event.target.value)} />
          <Button disabled={locked} onClick={() => void run(design)}>{names.length ? '重新设计' : '生成表设计和 SQL'}</Button>
        </>}
        {busy && <Space><Spin size="small" />{progress || '正在处理数据表…'}</Space>}
        {names.length > 0 && <div>接口用表　{names.join('、')}</div>}
        {plans.length > 0 && <TableReview preview inputs={{ builtin, pages: [], items: [], runiu: false }}
          plans={plans} target={target} results={statuses} locked={locked} onExecute={table => void run(() => check(table))} />}
        {!complete && proposal && Object.entries(issues).map(([name, issue]) => <Alert key={name} type="warning" message={name + ' · ' + issue} />)}
        <Space wrap>
          {proposal && !complete && <Button disabled={locked} onClick={() => void run(() => generateSql(proposal, plans, relations, feedback, 'retry'))}>重试未完成的 SQL</Button>}
          {builtin && complete && <Button disabled={locked} onClick={() => void run(() => check())}>刷新并核验</Button>}
          {!builtin && complete && openSources && <Button disabled={locked} onClick={() => { setVisible(false); openSources('add_tables') }}>导入实际表</Button>}
          {ready && selection.sourceId && <Button disabled={locked} type="primary" onClick={apply}>关联到当前编排</Button>}
        </Space>
      </Space>
    </Drawer>
  </>
}

import { useState, type ReactElement } from 'react'
import { Alert, Button, Drawer, Input, Space, Tag } from 'antd'
import {
  requestTechnicalConfiguration, type ApiItem, type PlanningContract, type PlanningInputs, type TablePlan, type TableProposal, type SourceChoice
} from '../../../../service/technicalPlanningConfiguration'
import { CompositionResources, selectionKey, type CatalogEntry } from './CompositionResources'
import { CompositionRules, hasRules } from './CompositionRules'
import { TableReview } from './TableReview'
import { EndpointInspector } from '../DocPanel/TechnicalPlanEndpointInspector'

type Props = {
  item: ApiItem
  context: Parameters<typeof requestTechnicalConfiguration>[0]
  source: SourceChoice
  createTable?: boolean
  catalog: CatalogEntry[]
  catalogLoading: boolean
  /** 纯前端模式下提示并约束契约严格对齐外部 API 的方法、路径与原始字段名。 */
  frontendOnly?: boolean
  labels: string[]
  inputs: PlanningInputs
  saved?: PlanningContract
  disabled: boolean
  onClose: () => void
  onConfirm: (contract: PlanningContract, selected: SourceChoice) => Promise<void>
}

/** 生成结果只在当前抽屉内预览，关闭放弃未确认修改。 */
export default function ContractDrawer({
  item, context, source, catalog, catalogLoading, createTable = false, frontendOnly = false, labels, inputs, saved, disabled, onClose, onConfirm
}: Props): ReactElement {
  const [draft, setDraft] = useState<PlanningContract>()
  const composing = source.kind === 'compose'
  const [rules, setRules] = useState(source.rules || '')
  const [ruleFeedback, setRuleFeedback] = useState('')
  const [previousRules, setPreviousRules] = useState<string>()
  const [suggesting, setSuggesting] = useState(false)
  const [ruleQuestion, setRuleQuestion] = useState('')
  const [feedback, setFeedback] = useState('')
  const [question, setQuestion] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [resolved, setResolved] = useState(source)
  const [selection, setSelection] = useState(source)
  const [proposal, setProposal] = useState<TableProposal>()
  const [changes, setChanges] = useState<TablePlan[]>([])
  const [statuses, setStatuses] = useState<string[]>([])
  const verified = changes.length > 0 && changes.every((_, index) => statuses[index] === '结构已核验')
  const started = statuses.some(status => status && !['待执行', '待外部执行', '执行失败 · 可重试'].includes(status))
  const sid = source.sourceId || source.tables?.[0]?.sourceId
  const designing = createTable && !proposal
  const current = draft || (proposal || createTable ? undefined : saved)
  const locked = busy || suggesting || disabled
  const missingRules = composing && !hasRules(rules)
  const baseline = draft ? resolved : source
  const rulesChanged = composing && (rules.trim() !== (baseline.rules || '') || selectionKey(selection) !== selectionKey(baseline))
  const composition: SourceChoice = { kind: 'compose', rules: rules.trim(),
    tables: selection.tables || [], operations: selection.operations || [] }
  const canConfirm = !!draft && !locked && !question && !ruleQuestion && !error && !rulesChanged && !missingRules

  /** 只起草本次规则，保留原文供撤销，不自动调用契约生成。 */
  async function suggestRules(): Promise<void> {
    if (locked) return
    setSuggesting(true)
    setError('')
    try {
      const result = await requestTechnicalConfiguration(context, {
        action: 'composeRules', target: item.name, source: composition,
        feedback: [ruleFeedback, ruleQuestion || question].filter(Boolean).join('\n').slice(0, 4000)
      })
      setRuleQuestion(result.question || '')
      if (result.rules) {
        setPreviousRules(rules)
        setRules(result.rules)
        setRuleFeedback('')
        setQuestion('')
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '生成编排规则失败，请重试。')
    } finally { setSuggesting(false) }
  }

  /** 建表受理后保留回执，仅用户主动刷新并核验全部实际列后开放契约生成。 */
  async function checkTables(table?: string): Promise<void> {
    if (!proposal || locked) return
    setBusy(true)
    setError('')
    setDraft(undefined)
    try {
      const result = await requestTechnicalConfiguration(context, {
        action: table ? 'executeTable' : 'verifyTables', target: item.name,
        source: { ...selection, sourceId: sid }, proposal, table, confirmed: !!table
      })
      if (result.statuses) setStatuses(result.statuses.map((status, i) => {
        // 受理记录未同步或请求结果未知时，查不到表也不能判定可以重发。
        const prior = statuses[i]
        if (status === '待执行' && (prior?.startsWith('已受理') || prior === '结果待核对' || prior === '执行中')) {
          return '结果待核对'
        }
        return status
      }))
      else setStatuses(changes.map((plan, i) => plan.table === table ? '已受理 · ' + result.operationId : statuses[i]))
    } catch (cause) {
      setStatuses(changes.map((plan, i) => table === plan.table ? '结果待核对' :
        statuses[i] === '结构已核验' ? '' : statuses[i]))
      setError(cause instanceof Error ? cause.message : '执行结果待核对，请刷新实际结构。')
    } finally { setBusy(false) }
  }

  /** 只有点击生成或修改时才调用模型，问题未解决时禁止确认旧预览。 */
  async function generate(design = false): Promise<void> {
    if (locked || missingRules || ruleQuestion) return
    setBusy(true)
    setError('')
    try {
      const result = await requestTechnicalConfiguration(context, {
        action: design ? 'designTables' : 'contract', target: item.name,
        source: composing ? composition
          : source.kind === 'table' ? { ...selection, sourceId: sid } : source,
        previous: current?.group, proposal,
        feedback: [
          design && createTable ? '用户已选择新建表。根据当前接口设计所需的新表，已选表仅作为关联和复用依据。' : '',
          feedback, question
        ].filter(Boolean).join('\n').slice(0, 4000)
      })
      if (result.question) setDraft(undefined)
      if (result.source && !proposal) setSelection(result.source)
      if (design) {
        setDraft(undefined)
        if (result.proposal) {
          if (createTable && !result.changes?.some(plan => plan.operation === 'create' &&
            !selection.tables?.some(ref => ref.sourceId === plan.sourceId && ref.table === plan.table))) {
            setError('本次方案缺少新表，请补充建表要求后重新设计。')
            return
          }
          setStatuses([])
          setProposal(result.proposal)
          setChanges(result.changes || [])
        }
        setFeedback('')
      }
      setQuestion(result.question || '')
      if (result.contract) {
        if (proposal && (result.contract.changes?.length !== changes.length ||
          changes.some((plan, i) => result.contract?.changes?.[i]?.sql !== plan.sql))) {
          setDraft(undefined)
          setStatuses([])
          setChanges(result.contract.changes || [])
          setError('目标表结构已变化，请重新核验。')
          return
        }
        setDraft(result.contract)
        if (result.source) setResolved(result.source)
        setFeedback('')
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '契约生成失败，请重试。')
    } finally { setBusy(false) }
  }

  /** 服务端接受后当前步骤门刷新，仅持久化这一份已确认契约。 */
  async function confirm(): Promise<void> {
    if (!draft || !canConfirm) return
    try {
      await onConfirm(draft, resolved)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '契约确认失败，请重试。')
    }
  }

  return <Drawer open width="min(780px, 94vw)" className="planning-contract-drawer"
    title={createTable ? '新建表 · ' + item.name : item.name} onClose={onClose} maskClosable={!locked} closable={!locked} keyboard={!locked}
    footer={<Space>
      <Button disabled={locked} onClick={onClose}>{started ? '关闭' : draft || proposal || rulesChanged ? '放弃本次修改' : '关闭'}</Button>
      {!designing && (!proposal || verified) && <Button type="primary" disabled={!canConfirm} onClick={() => void confirm()}>
        确认契约
      </Button>}
    </Space>}>
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <div>{item.purpose}</div>
      <Space wrap>{(source.kind === 'table' ? (draft ? resolved : selection).tables?.map(t => t.table) || [] : labels).map((label, i) => <Tag key={i}>{label}</Tag>)}</Space>
      {frontendOnly && (
        <Alert
          showIcon
          type="info"
          message="纯前端模式：契约将严格保持所选外部 API 的方法、路径（不加 /api 前缀）与原始字段命名。"
        />
      )}
      {composing && <>
        <CompositionResources source={selection} options={catalog} loading={catalogLoading} disabled={locked}
          onChange={next => { setSelection(next); setRuleQuestion(''); setError('') }} />
        <Input.TextArea aria-label="编排要求" placeholder="编排要求（选填），例如先查询商品，再按商品编码获取库存"
          value={ruleFeedback} onChange={event => setRuleFeedback(event.target.value)} disabled={locked}
          maxLength={4000} autoSize={{ minRows: 2, maxRows: 5 }} />
        <Space wrap>
          <Button loading={suggesting} disabled={busy || disabled} onClick={() => void suggestRules()}>
            {hasRules(rules) ? 'AI 修改规则' : 'AI 生成规则'}
          </Button>
          {previousRules !== undefined && <Button type="link" disabled={locked} onClick={() => {
            setRules(previousRules)
            setPreviousRules(undefined)
            setRuleQuestion('')
          }}>撤销本次生成</Button>}
        </Space>
        {ruleQuestion && <Alert type="warning" showIcon message="请调整资源或补充编排要求" description={ruleQuestion} />}
        <CompositionRules value={rules} disabled={locked} onChange={value => { setRules(value); setRuleQuestion('') }} />
      </>}
      {question && <Alert showIcon type="warning" message={composing ? '请补充编排规则或修改意见' : '数据来源需要核对'} description={question}
        action={!composing && <Button disabled={locked} onClick={onClose}>返回选源</Button>} />}
      {error && <Alert showIcon type="error" message={error} />}
      {designing && <Alert type="info" showIcon message="根据当前接口需求设计新表。已选表可作为关联依据，执行并核验实际表后，再生成契约。" />}
      {(!started || verified) && <Input.TextArea aria-label={designing ? '建表补充意见' : '契约补充意见'}
        placeholder={composing ? '契约补充意见（选填），例如补充库存单位' : designing ? '建表要求（选填），例如商品和分类分别建表，通过分类编号关联' : current ? '填写修改意见，例如补充价格单位' : '补充意见（选填）'}
        rows={3} disabled={locked} maxLength={4000} value={feedback} onChange={e => setFeedback(e.target.value)} />}
      {!started && source.kind === 'table' && (designing || question || proposal) && <Space wrap>
        <Button type={designing ? 'primary' : 'default'} loading={designing && busy} disabled={locked}
          onClick={() => void generate(true)}>{proposal ? '修改表方案' : 'AI 设计表结构'}</Button>
        {proposal && <Button disabled={locked} onClick={() => {
          setStatuses([])
          setProposal(undefined)
          setChanges([])
          setDraft(undefined)
          setQuestion(createTable ? '' : '请重新选择数据表或补充需求。')
        }}>放弃表方案</Button>}
      </Space>}
      {!!changes.length && <>
        <Alert showIcon type={verified ? 'success' : 'info'} message={verified
          ? '所有表均已核验，可基于实际字段生成契约。'
          : changes[0].builtin ? '请逐表确认执行 SQL。受理后点击核验，已执行的变更不会随关闭撤销。'
            : '请在外部数据库执行 SQL，完成后核验并登记新表。'} />
        <TableReview plans={changes} inputs={inputs} preview target={item.name}
          results={statuses} locked={locked || statuses.some(s => s?.startsWith('已受理') || s === '执行中' || s === '结果待核对')}
          onExecute={table => void checkTables(table)} />
        <Button disabled={locked} onClick={() => void checkTables()}>
          {changes[0].builtin ? '刷新并核验实际表' : '核验并登记实际表'}
        </Button>
      </>}
      {!designing && (!proposal || verified) && <Button type={current ? 'default' : 'primary'} loading={busy} disabled={disabled || suggesting || missingRules || !!ruleQuestion} onClick={() => void generate()}>
        {current ? 'AI 修改契约' : 'AI 生成契约'}
      </Button>}
      {current && <>
        {rulesChanged && <Alert type="warning" showIcon message="规则或资源已修改，请重新生成契约后确认。" />}
        <strong>{draft ? rulesChanged ? '上次契约预览' : '契约预览 · 待确认' : '已确认契约'}</strong>
        <EndpointInspector contract={current.group} endpoint={current.group.endpoints[0]} />
      </>}
    </Space>
  </Drawer>
}

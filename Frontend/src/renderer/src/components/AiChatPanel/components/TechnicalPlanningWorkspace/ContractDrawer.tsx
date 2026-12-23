import { useEffect, useState, type ReactElement } from 'react'
import { Alert, Button, Drawer, Input, Popconfirm } from 'antd'
import { CheckOutlined, CodeOutlined, DownloadOutlined, EditOutlined, ReloadOutlined, SettingOutlined, ThunderboltOutlined, UndoOutlined } from '@ant-design/icons'
import {
  requestTechnicalConfiguration, type ApiItem, type ContractDecisions, type PlanningBatch, type PlanningBatchEntry, type PlanningContract,
  type PlanningInputs, type TablePlan, type TableProposal, type TableRelation, type TableUsage, type SourceChoice
} from '../../../../service/technicalPlanningConfiguration'
import { entryFor } from './planningBatch'
import { sameSource } from './planningSources'
import { ContractQuestions, inferredFields } from './ContractQuestions'
import { CompositionResources, selectionKey, type CatalogEntry } from './CompositionResources'
import { CompositionRules, hasRules } from './CompositionRules'
import { TableReview } from './TableReview'
import { useTableSql } from './useTableSql'
import { TableDesignReview, TableDesignScope } from './TableDesignScope'
import { EndpointInspector } from '../DocPanel/TechnicalPlanEndpointInspector'
import './ContractDrawer.less'

export type VerifiedTableDesign = { proposal: TableProposal; changes: TablePlan[] }

type Props = {
  item: ApiItem
  context: Parameters<typeof requestTechnicalConfiguration>[0]
  source: SourceChoice
  createTable?: boolean
  catalog: CatalogEntry[]
  catalogLoading: boolean
  /** 纯前端模式下提示并约束契约严格对齐外部 API 的方法、路径与原始字段名。 */
  frontendOnly?: boolean
  inputs: PlanningInputs
  saved?: PlanningContract
  configurationReadOnly?: boolean
  onEditConfiguration?: () => void
  onCancelConfiguration?: () => void
  startOnConfiguration?: boolean
  cached?: PlanningBatchEntry
  resetPreview?: boolean
  sourceControls: ReactElement
  recommendation?: (locked: boolean) => ReactElement
  autoGenerate?: (locked: boolean) => ReactElement
  taskAction?: ReactElement
  onDraft?: (batch: PlanningBatch) => void
  onSaveAnswers: (id: string, decisions: ContractDecisions) => void
  flushAnswers: () => Promise<void>
  disabled: boolean
  onBusyChange?: (busy: boolean) => void
  onGenerationChange: (name: string, status: 'running' | 'failed' | 'done') => void
  onClose: () => void
  onDiscard?: () => Promise<void>
  verifiedDesign?: VerifiedTableDesign
  onUseTables?: (selected: SourceChoice, design?: VerifiedTableDesign) => void
  onConfirm: (draftId: string) => Promise<void>
}

/** 单项和批量共用工作区草稿，待澄清时先收齐用户选择再生成预览。 */
export default function ContractDrawer({
  item, context, source, catalog, catalogLoading, createTable = false, frontendOnly = false, inputs,
  saved, cached, resetPreview, sourceControls, recommendation, autoGenerate, onDraft, disabled, onBusyChange, onClose, onConfirm, onDiscard,
  verifiedDesign, onUseTables, onSaveAnswers, flushAnswers, taskAction, configurationReadOnly, onEditConfiguration,
  onCancelConfiguration, startOnConfiguration, onGenerationChange
}: Props): ReactElement {
  // 换源后隐藏旧正文，但修订提交仍须携带打开抽屉时的版本，防止覆盖其他窗口的新结果。
  const initial = !resetPreview && !createTable && cached?.status === 'ready' ? cached.contract : undefined
  const [draft, setDraft] = useState<PlanningContract | undefined>(initial)
  const [draftId, setDraftId] = useState(cached?.draftId)
  const composing = source.kind === 'compose'
  const [rules, setRules] = useState(source.rules || '')
  const [ruleFeedback, setRuleFeedback] = useState('')
  const [previousRules, setPreviousRules] = useState<string>()
  const [suggesting, setSuggesting] = useState(false)
  const [ruleQuestion, setRuleQuestion] = useState('')
  const review = createTable || resetPreview ? undefined : cached?.review
  const gapText = cached?.review?.problems.gaps.map(gap => gap.requirement + '，' + gap.reason + '。' + gap.suggestion).join('\n')
  const extendTable = createTable && !!gapText && !!source.tables?.length
  const [feedback, setFeedback] = useState(createTable ? (gapText || '').slice(0, 3600) : review?.feedback || '')
  const [question, setQuestion] = useState(createTable || resetPreview ? '' : cached?.question || '')
  const [error, setError] = useState(createTable ? '' : cached?.error || '')
  const [pending, setPending] = useState<'design' | 'verify' | 'execute' | 'contract' | 'confirm' | 'discard'>()
  const [editing, setEditing] = useState(!!startOnConfiguration || (!saved && !initial) || createTable || !!question || !!resetPreview)
  const [selection, setSelection] = useState(source)
  const carried = createTable ? undefined : verifiedDesign ?? initial ?? (review ? cached : undefined)
  const [proposal, setProposal] = useState<TableProposal | undefined>(carried?.proposal)
  const [changes, setChanges] = useState<TablePlan[]>(carried?.changes || [])
  const [statuses, setStatuses] = useState<string[]>(() => (carried?.changes || []).map(() => '结构已核验'))
  const [covered, setCovered] = useState([item.name])
  const [tableUsage, setTableUsage] = useState<TableUsage[]>([])
  const [scopeCollapsed, setScopeCollapsed] = useState(false)
  const [tableTab, setTableTab] = useState('fields')
  const [relations, setRelations] = useState<TableRelation[]>([])
  const reuseOnly = tableUsage.length > 0 && !proposal
  const verified = changes.length > 0 && changes.every((_, index) => statuses[index] === '结构已核验')
  const started = statuses.some(status => status && !['待执行', '待外部执行', '执行失败 · 可重试'].includes(status))
  const scopeChanged = createTable && tableUsage.length > 0 &&
    (tableUsage.length !== covered.length || tableUsage.some(row => !covered.includes(row.target)))
  const sid = source.sourceId || source.tables?.[0]?.sourceId
  const missingSql = changes.some(plan => !plan.sql)
  const { progress, issues, generateSql } = useTableSql(context, item.name, { ...selection, sourceId: sid }, (base, plans) => {
    setProposal(base)
    setChanges(plans)
  })
  const designing = createTable && !proposal && !reuseOnly
  const current = draft || (proposal || createTable ? undefined : saved)
  const inferred = inferredFields(current)
  const viewLocked = !!pending || suggesting
  const locked = viewLocked || disabled
  useEffect(() => {
    // 单契约生成由目录按接口跟踪，其他操作仍锁定导航。
    if ((!pending || pending === 'contract') && !suggesting) return
    onBusyChange?.(true)
    return () => onBusyChange?.(false)
  }, [onBusyChange, pending, suggesting])
  const missingRules = composing && !hasRules(rules)
  const baseline = source
  const rulesChanged = composing && (rules.trim().replace(/\r\n?/g, '\n') !== (baseline.rules || '') || selectionKey(selection) !== selectionKey(baseline))
  const activeReview = rulesChanged ? undefined : review
  const composition: SourceChoice = { kind: 'compose', rules: rules.trim(),
    tables: selection.tables || [], operations: selection.operations || [] }
  const reviewing = !!current && !editing
  const previewAvailable = !!current && !rulesChanged && !question && !ruleQuestion
  const canConfirm = !!draft && !!draftId && reviewing && !locked &&
    !question && !ruleQuestion && !rulesChanged && !missingRules
  const verifying = !!proposal && !verified
  const tableMode = designing || verifying

  /** 只起草本次规则，保留原文供撤销，不自动调用契约生成。 */
  async function suggestRules(): Promise<void> {
    if (locked) return
    setSuggesting(true)
    setError('')
    try {
      const result = await requestTechnicalConfiguration(context, {
        action: 'composeRules', target: item.name, source: composition,
        feedback: [ruleFeedback, (ruleQuestion || question) && '上次待澄清的问题：' + (ruleQuestion || question)]
          .filter(Boolean).join('\n').slice(0, 4000)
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

  /** 重试或修订 SQL 时不重复设计表结构，已受理的方案不允许更换脚本。 */
  async function retrySql(): Promise<void> {
    if (!proposal?.markdown || started || locked || scopeChanged) return
    setPending('design')
    setStatuses([])
    setError('')
    try {
      await generateSql(proposal, changes, relations, feedback, missingSql ? 'retry' : 'revise')
      setFeedback('')
    } finally { setPending(undefined) }
  }

  /** 建表受理后保留回执，仅用户主动刷新并核验全部实际列后开放契约生成。 */
  async function checkTables(table?: string): Promise<void> {
    if (!proposal || missingSql || locked || scopeChanged || question) return
    setPending(table ? 'execute' : 'verify')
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
    } finally { setPending(undefined) }
  }

  /** 仅将当前接口使用的设计带回配置，其他表由涉及的接口后续选择。 */
  function useVerifiedTables(): void {
    if ((!reuseOnly && !verified) || scopeChanged || question || locked || !onUseTables || !sid) return
    const names = tableUsage.find(row => row.target === item.name)?.tables || []
    const relevant = changes.filter(plan => names.includes(plan.table))
    if (!names.length) return
    onUseTables({ kind: 'table', tables: names.map(table => ({ sourceId: sid, table })) },
      relevant.length ? { proposal: { sourceId: sid, changes: relevant }, changes: relevant } : undefined)
  }

  /** 只有点击生成或修改时才调用模型，问题未解决时禁止确认旧预览。 */
  async function generate(design = false, decisions?: ContractDecisions): Promise<void> {
    if (locked || configurationReadOnly || missingRules || ruleQuestion || (design && createTable && started)) return
    setPending(design ? 'design' : 'contract')
    if (!design) onGenerationChange(item.name, 'running')
    let failed = false
    setError('')
    try {
      await flushAnswers()
      const result = await requestTechnicalConfiguration(context, {
        action: design ? 'designTables' : 'contract', target: item.name,
        ...(design && createTable ? { coveredTargets: covered } : {}),
        ...(!design && onDraft ? { saveDraft: true, draftId } : {}),
        ...(decisions && activeReview ? { reviewId: activeReview.id, decisions } : {}),
        source: composing ? composition
          : source.kind === 'table' ? { ...selection, sourceId: sid } : source,
        previous: current?.group, proposal,
        feedback: [
          design && extendTable && '优先在已选表追加可空列，必要时新建关联表。',
          feedback, !review && question && '上次待澄清的问题：' + question
        ].filter(Boolean).join('\n').slice(0, 4000)
      })
      // 暂存成功后立即同步清单，关闭抽屉也能从最新草稿继续审阅。
      if (!design && onDraft) {
        const next = entryFor(result.batch, item.name)
        if (!result.batch || !next || (result.contract && !next.draftId)) {
          throw new Error('未收到最新的接口草稿，请刷新进度。')
        }
        setDraftId(next.draftId)
        if (!result.contract) setDraft(undefined)
        onDraft(result.batch)
      }
      if (result.source && !proposal) setSelection(result.source)
      if (design) {
        setDraft(undefined)
        if (result.tableUsage?.length) {
          setStatuses([])
          setProposal(result.proposal)
          setChanges(result.changes || [])
          setTableUsage(result.tableUsage)
          setScopeCollapsed(true)
          setTableTab('fields')
          setRelations(result.tableRelations || [])
          setFeedback('')
          setQuestion('')
          if (result.proposal && result.changes?.length) {
            await generateSql(result.proposal, result.changes, result.tableRelations || [], feedback)
          }
        }
      }
      setQuestion(result.question || '')
      if (design && result.question) setScopeCollapsed(false)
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
        setFeedback('')
        setEditing(false)
      }
    } catch (cause) {
      failed = true
      setError(cause instanceof Error ? cause.message : design ? '表设计失败，请重试。' : '契约生成失败，请重试。')
    } finally {
      if (!design) onGenerationChange(item.name, failed ? 'failed' : 'done')
      setPending(undefined)
    }
  }

  /** 服务端接受后当前步骤门刷新，仅持久化这一份已确认契约。 */
  async function confirm(): Promise<void> {
    if (!draftId || !canConfirm) return
    setPending('confirm')
    setError('')
    try {
      await onConfirm(draftId)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '契约确认失败，请重试。')
    } finally { setPending(undefined) }
  }

  /** 放弃后回到列表，失败时保留详情和原契约。 */
  async function discard(): Promise<void> {
    if (!onDiscard || locked) return
    setPending('discard')
    setError('')
    try {
      await onDiscard()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '放弃契约失败，请重试。')
    } finally {
      setPending(undefined)
    }
  }

  /** 导出工作区确认时保存的 Markdown 正文。 */
  function exportConfirmed(): void {
    if (!saved || locked) return
    const id = String(saved.group.endpoints[0]?.id || 'api-contract').replace(/[^a-z0-9._-]/gi, '_')
    const url = URL.createObjectURL(new Blob([saved.markdown], { type: 'text/markdown;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url
    link.download = 'contract-' + id + '.md'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  /** 显式进入编辑后才开放已确认契约的配置操作。 */
  function editConfiguration(): void {
    if (configurationReadOnly) onEditConfiguration?.()
    setEditing(true)
    setError('')
  }

  // 已确认版本在契约预览内提供放弃入口。
  const footer = <div className="pc-footer">
    {draft && draftId && !rulesChanged && <small role="status">契约草稿已暂存</small>}
    <div className="pc-actions">
      {onCancelConfiguration && <Button disabled={locked} onClick={onCancelConfiguration}>取消编辑</Button>}
      {reviewing ? <>
        {saved && !draft && onDiscard && <Popconfirm
          title={<div style={{ maxWidth: 260 }}>放弃后需重新生成和确认此接口的契约。已选来源和编排规则会保留。</div>}
          okText="放弃契约" cancelText="取消" okButtonProps={{ danger: true }}
          disabled={locked} onConfirm={discard}>
          <Button danger disabled={locked} loading={pending === 'discard'}>放弃契约</Button>
        </Popconfirm>}
        <Button disabled={locked} icon={<EditOutlined />} onClick={editConfiguration}>
          修改契约
        </Button>
        {saved && !draft && <Button type="primary" disabled={locked} icon={<DownloadOutlined />}
          onClick={exportConfirmed}>导出契约</Button>}
        {draft && <Button type="primary" loading={pending === 'confirm'} disabled={!canConfirm}
          icon={<CheckOutlined />} onClick={() => void confirm()}>确认契约</Button>}
      </> : configurationReadOnly ? (
        <Button disabled={locked} icon={<EditOutlined />} onClick={editConfiguration}>编辑配置</Button>
      ) : designing ? (
        <Button type="primary" loading={pending === 'design'} disabled={locked}
          onClick={() => void generate(true)}>AI 设计表结构</Button>
      ) : tableUsage.length > 0 && (reuseOnly || verified) && !question ? (
        <Button type="primary" disabled={locked} onClick={useVerifiedTables}>{reuseOnly ? '使用已有表' : '使用已核验的表'}</Button>
      ) : tableUsage.length > 0 && question ? null : verifying ? (
        <Button type="primary" loading={pending === 'verify' || pending === 'execute'} disabled={locked || missingSql} icon={<ReloadOutlined />}
          onClick={() => void checkTables()}>
          {pending === 'execute' ? '正在提交 SQL' : changes[0]?.builtin ? '刷新并核验实际表' : '核验并登记实际表'}
        </Button>
      ) : activeReview ? null : <>
        {taskAction ?? (missingRules && !rules.trim() && selectionKey(selection) === selectionKey(source) && autoGenerate
          ? autoGenerate(locked)
          : <Button type="primary" icon={<ThunderboltOutlined />} loading={pending === 'contract'}
              disabled={locked || missingRules || !!ruleQuestion} onClick={() => void generate()}>
              {current ? '重新生成契约' : 'AI 生成契约'}
            </Button>)}
      </>}
    </div>
  </div>

  const content = <>
    {!createTable && <div className="pc-view-switch" role="group" aria-label="契约视图">
      <button type="button" aria-pressed={!reviewing} disabled={viewLocked} onClick={() => setEditing(true)}>
        <SettingOutlined />{tableMode ? '表结构设计' : '契约配置'}
      </button>
      <button type="button" aria-pressed={reviewing} disabled={viewLocked || !previewAvailable}
        title={previewAvailable ? undefined : '生成契约后可预览'} onClick={() => setEditing(false)}>
        <CodeOutlined />契约预览
      </button>
    </div>}
    <div className="pc-body">
      {createTable && <TableDesignScope item={item} inputs={inputs} selectedTables={selection.tables || []}
        collapsed={scopeCollapsed && !question} onCollapse={setScopeCollapsed} started={started}
        canCollapse={!!tableUsage.length && !question} feedback={feedback} onFeedback={setFeedback}
        covered={covered} disabled={locked || started} onChange={setCovered} />}
      {reviewing && composing && <details className="pc-context">
        <summary>查看编排规则</summary><pre>{baseline.rules}</pre>
      </details>}
      {!createTable && !reviewing && <section className="pc-source">
        <div className="pc-heading"><strong>数据来源</strong>
          {!configurationReadOnly && !activeReview && !tableMode && !(composing && (rules.trim() || selection.tables?.length || selection.operations?.length)) &&
            recommendation?.(locked)}
        </div>
        {sourceControls}
        {frontendOnly && <small>纯前端工程沿用外部 API 的方法、路径和原始字段名。</small>}
        {cached?.status === 'matched' && cached.reason && sameSource(source, cached.source) &&
          <details className="pc-match-reason">
            <summary><CheckOutlined /> 已推荐来源<span>查看依据</span></summary>
            <small>{cached.reason}</small>
          </details>}
      </section>}
      {activeReview && <ContractQuestions review={activeReview} frontendOnly={frontendOnly}
        locked={locked} pending={pending === 'contract'}
        onSave={value => onSaveAnswers(activeReview.id, value)}
        onGenerate={value => void generate(false, value)} />}
      {((question && !review) || ruleQuestion || error) && <div className="pc-notices">
        {ruleQuestion && <Alert type="warning" showIcon message="请调整资源或补充编排要求" description={ruleQuestion} />}
        {question && !review && !ruleQuestion && <Alert showIcon type="warning"
          message={createTable || tableMode ? '请补充建表要求' : cached?.problemKind === 'unmatched' ? '未匹配到合适的数据源'
            : composing ? '请补充编排规则或修改意见' : '数据来源需要核对'} description={<span style={{ whiteSpace: 'pre-wrap' }}>{question}</span>}
          action={createTable && !composing && <Button disabled={locked} onClick={onClose}>返回选源</Button>} />}
        {error && <Alert showIcon type="error" message={error} />}
      </div>}
      {reviewing && current ? <section className="pc-preview">
        <div className="pc-heading"><strong>契约预览</strong>
          <span role="status">{draft ? '待确认' : '已确认'}</span>
        </div>
        {!!inferred.length && <Alert showIcon type="warning" message={`含 ${inferred.length} 个推断生成字段，开发阶段需落实来源或实现逻辑`}
          description={inferred.join('、')} />}
        <EndpointInspector contract={current.group} endpoint={current.group.endpoints[0]} showAuthentication={false} />
      </section> : configurationReadOnly ? composing && <details className="pc-context">
        <summary>查看编排规则</summary><pre>{baseline.rules}</pre>
      </details> : <>
        {composing && <>
          <CompositionResources source={selection} options={catalog} loading={catalogLoading} disabled={locked}
            onChange={next => { setSelection(next); setRuleQuestion(''); setError('') }} />
          <section className="pc-rules">
            <CompositionRules value={rules} disabled={locked} onChange={value => { setRules(value); setRuleQuestion('') }} />
            <div className="pc-suggest">
              <Input.TextArea aria-label="编排要求" placeholder="给 AI 的编排要求（选填），如先查商品，再按编码查询库存"
                value={ruleFeedback} onChange={event => setRuleFeedback(event.target.value)} disabled={locked}
                maxLength={4000} autoSize={{ minRows: 1, maxRows: 5 }} />
              <div className="pc-actions">
                {previousRules !== undefined && <Button type="link" icon={<UndoOutlined />} disabled={locked}
                  onClick={() => {
                    setRules(previousRules)
                    setPreviousRules(undefined)
                    setRuleQuestion('')
                  }}>撤销本次生成</Button>}
                <Button loading={suggesting} disabled={locked} type={missingRules ? 'primary' : 'default'}
                  onClick={() => void suggestRules()}>{missingRules ? 'AI 生成规则' : 'AI 修改规则'}</Button>
              </div>
            </div>
          </section>
        </>}
        {designing && <Alert type="info" showIcon message={extendTable
          ? 'AI 将按缺口设计新增字段或关联表，核验真实结构后再生成契约。'
          : 'AI 会按需读取已有表结构，优先复用，缺少数据时再设计新表或新增字段。'} />}
        {current && rulesChanged && <Alert type="warning" showIcon message="编排规则或资源已修改，请重新生成契约。" />}
        {!createTable && !activeReview && (!started || verified) && <section className="pc-feedback">
          <label htmlFor="pc-feedback"><strong>{tableMode ? '建表要求' : current ? '契约修改意见' : '契约补充意见'}</strong>（选填）</label>
          <Input.TextArea id="pc-feedback" autoSize={{ minRows: 4, maxRows: 7 }} showCount
            placeholder={tableMode ? '补充拆表、字段或关联要求' : '例如指定分页大小、字段单位或空值处理方式'}
            disabled={locked} maxLength={4000} value={feedback} onChange={e => setFeedback(e.target.value)} />
          {!started && source.kind === 'table' && !designing && (question || proposal || reuseOnly) && <div className="pc-actions">
            {(proposal || reuseOnly) && <Button disabled={locked} onClick={() => {
              setStatuses([])
              setProposal(undefined)
              setTableUsage([])
              setRelations([])
              setChanges([])
              setDraft(undefined)
              setQuestion('请重新选择数据表或补充需求。')
            }}>放弃表方案</Button>}
            <Button disabled={locked} loading={pending === 'design'} onClick={() => void generate(true)}>
              {proposal || reuseOnly ? '修改表方案' : 'AI 设计表结构'}
            </Button>
          </div>}
        </section>}
        {reuseOnly && !question && <section className="pc-tables">
          <Alert showIcon type={scopeChanged ? 'warning' : 'success'}
            message={scopeChanged ? '覆盖范围已变更，请重新设计。' : '已有表可以覆盖所选接口。确认后将使用当前接口对应的表。'} />
          <TableDesignReview plans={[]} inputs={inputs} usage={tableUsage} relations={relations}
            results={[]} locked={locked} />
        </section>}
        {!!changes.length && !question && <section className="pc-tables">
          {(missingSql || progress || verified || !tableUsage.length) && <Alert showIcon
            action={missingSql && !progress && !started && !scopeChanged && proposal?.markdown ?
              <Button size="small" disabled={locked} onClick={() => void retrySql()}>重试未完成的 SQL</Button> : undefined}
            type={verified ? 'success' : missingSql && !progress ? 'warning' : 'info'} message={progress || (missingSql
            ? '部分表尚未生成 SQL，请补充要求后重试。'
            : verified
            ? '所有表均已核验，可基于实际字段生成契约。'
            : changes[0].builtin ? '请在 SQL 预览中逐表确认执行，操作受理后再核验实际表结构。'
              : '请在外部数据库执行 SQL，完成后核验并登记新表。')} />}
          {missingSql && Object.entries(issues).map(([name, issue]) =>
            <Alert key={name} type="warning" showIcon message={name} description={issue} />)}
          {scopeChanged && <Alert showIcon type="warning" message="覆盖范围已变更，请重新设计后再执行或核验。" />}
          {tableUsage.length ? <TableDesignReview plans={changes} inputs={inputs} usage={tableUsage} relations={relations} results={statuses}
            activeTab={tableTab} onTabChange={setTableTab}
            onRegenerate={proposal?.markdown && !started && !scopeChanged ? () => void retrySql() : undefined}
            locked={locked || scopeChanged || statuses.some(s => s?.startsWith('已受理') || s === '执行中' || s === '结果待核对')}
            onExecute={table => void checkTables(table)} />
          : <TableReview plans={changes} inputs={inputs} preview target={item.name}
            results={statuses} locked={locked || statuses.some(s => s?.startsWith('已受理') || s === '执行中' || s === '结果待核对')}
            onExecute={table => void checkTables(table)} />}
          {!createTable && verified && <Button disabled={locked} loading={pending === 'verify'} icon={<ReloadOutlined />}
            onClick={() => void checkTables()}>重新核验实际表</Button>}
        </section>}
      </>}
    </div>
  </>
  if (createTable) return <>{sourceControls}<Drawer open width="min(1040px, 94vw)"
    className="planning-contract-drawer planning-table-design-drawer" onClose={onClose}
    maskClosable={false} closable={!locked} keyboard={!locked}
    title={<div className="pc-title"><strong>{extendTable ? '设计表变更' : '新建数据表'}</strong><span>{inputs.builtin ? '模拟数据库' : '外部数据库'}</span></div>}
    footer={<div className="pc-footer">
      <Button disabled={locked} onClick={onClose}>返回契约</Button>
      <div className="pc-actions">
        {proposal && !started && <Button disabled={locked} onClick={() => void generate(true)}>重新设计</Button>}
        {reuseOnly && !scopeChanged && !question && <Button type="primary" disabled={locked} onClick={useVerifiedTables}>使用已有表</Button>}
        {!proposal ? <Button type={reuseOnly && !scopeChanged ? 'default' : 'primary'} loading={pending === 'design'} disabled={locked}
          onClick={() => void generate(true)}>{reuseOnly ? '重新设计' : 'AI 设计表结构'}</Button>
          : question ? null
          : verified && !scopeChanged ? <Button type="primary" disabled={locked} onClick={useVerifiedTables}>使用已核验的表</Button>
            : tableTab !== 'sql' && !started && !scopeChanged && !missingSql ?
              <Button type="primary" disabled={locked} onClick={() => setTableTab('sql')}>查看 SQL</Button>
            : <Button type="primary" loading={pending === 'verify'} disabled={locked || scopeChanged || missingSql}
              onClick={() => void checkTables()}>核验实际表结构</Button>}
      </div>
    </div>}>{content}</Drawer></>

  return <div className="planning-contract-drawer planning-contract-inline">
    {content}
    {(!activeReview || reviewing || tableMode || onCancelConfiguration) && footer}
  </div>
}

import { useEffect, useRef, useState, type ReactElement } from 'react'
import { createPortal } from 'react-dom'
import { Alert, Button, Drawer, Input, Popconfirm } from 'antd'
import { CheckOutlined, CodeOutlined, EditOutlined, ReloadOutlined, SettingOutlined, ThunderboltOutlined } from '@ant-design/icons'
import {
  requestTechnicalConfiguration, type ApiItem, type ContractDecisions, type PlanningBatch, type PlanningBatchEntry, type PlanningContract,
  type PlanningInputs, type TablePlan, type TableProposal, type TableRelation, type TableUsage, type SourceChoice
} from '../../../../service/technicalPlanningConfiguration'
import { entryFor } from './planningBatch'
import { sameSource } from './planningSources'
import type { ReviseRequirements } from './InventoryChanges'
import type { RevisionEditor } from './ContractRevisionDrawer'
import { ContractConversation, inferredFields } from './ContractQuestions'
import { CompositionResources, type CatalogEntry } from './CompositionResources'
import { TableReview } from './TableReview'
import { answersFor, nextQuestions, TableQuestions, type QuestionRow } from './TableQuestions'
import { useTableSql } from './useTableSql'
import { TableDesignReview, TableDesignScope } from './TableDesignScope'
import { EndpointInspector } from '../DocPanel/TechnicalPlanEndpointInspector'
import { Za21ResponseNote } from './Za21ResponseNote'
import './ContractDrawer.less'

export type ContractGeneration = { previous?: PlanningContract['group']; feedback?: string }
export type VerifiedTableDesign = { proposal: TableProposal; changes: TablePlan[] }

type Props = {
  onReviseRequirements?: ReviseRequirements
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
  sourceOnly: boolean
  onBindSource?: (source: SourceChoice) => void
  contractActions?: HTMLDivElement | null
  beforeReplace?: () => Promise<void>
  onRebind?: (request: ContractGeneration) => void
  generationBlocked: boolean
  initialFeedback?: string
  takeRevisionFeedback?: () => string | undefined
  onFeedbackChange: (text: string) => void
  onOpenRevision: (editor: RevisionEditor) => void
  sourceControls: ReactElement
  recommendation?: (locked: boolean) => ReactElement
  taskAction?: ReactElement
  onDraft?: (batch: PlanningBatch) => Promise<void>
  onSaveAnswers: (id: string, decisions: ContractDecisions) => void
  flushAnswers: () => Promise<void>
  disabled: boolean
  onBusyChange?: (busy: boolean) => void
  autoSaving?: boolean
  saveFailed?: boolean
  embeddedConversation?: boolean
  autoOpenQuestion?: boolean
  takeGeneration?: () => ContractGeneration | undefined
  onCancelQuestion: () => void
  onGenerationChange: (name: string, status: 'running' | 'failed' | 'done', message?: string) => void
  onClose: () => void
  onDiscard?: () => Promise<void>
  verifiedDesign?: VerifiedTableDesign
  onUseTables?: (selected: SourceChoice, design?: VerifiedTableDesign) => void
  onConfirm: (draftId: string) => Promise<void>
}

/** 单项和批量共用工作区草稿，待澄清时先收齐用户选择再生成预览。 */
export default function ContractDrawer({
  item, context, source, catalog, catalogLoading, createTable = false, frontendOnly = false, inputs,
  sourceOnly, contractActions, onBindSource, onRebind, beforeReplace, onReviseRequirements, generationBlocked, initialFeedback, onFeedbackChange, onOpenRevision, takeRevisionFeedback,
  saved, cached, resetPreview, sourceControls, recommendation, onDraft, disabled, onBusyChange, onClose, onConfirm, onDiscard,
  verifiedDesign, onUseTables, onSaveAnswers, flushAnswers, taskAction, configurationReadOnly, onEditConfiguration,
  onCancelConfiguration, startOnConfiguration, onGenerationChange, takeGeneration, embeddedConversation, autoOpenQuestion, onCancelQuestion, autoSaving, saveFailed
}: Props): ReactElement {
  // 换源后隐藏旧正文，但修订提交仍须携带打开抽屉时的版本，防止覆盖其他窗口的新结果。
  const initial = !resetPreview && !createTable && cached?.status === 'ready' ? cached.contract : undefined
  const [draftId, setDraftId] = useState(cached?.draftId)
  const composing = source.kind === 'compose'
  // 换表后仍从冲突面板继续本次修改，不再展示旧契约预览或使用旧表方案。
  const sourceRevision = !createTable && cached?.review?.problems.conflict?.kind === 'revision_source'
    ? cached.review.feedback || cached.review.problems.conflict.change : undefined
  const review = createTable || (resetPreview && !sourceRevision) ? undefined : cached?.review
  const gapText = cached?.review?.problems.gaps.map(gap => gap.requirement + '，' + gap.reason + '。' + gap.suggestion).join('\n')
  const extendTable = createTable && !!gapText && !!source.tables?.length
  const [feedback, setFeedback] = useState(createTable ? (gapText || '').slice(0, 3600) : initialFeedback ?? review?.feedback ?? '')
  const [question, setQuestion] = useState(createTable || resetPreview ? '' : cached?.question || '')
  const [error, setError] = useState(createTable || cached?.status === 'failed' ? '' : cached?.error || '')
  const [pending, setPending] = useState<'design' | 'verify' | 'execute' | 'contract' | 'confirm' | 'discard'>()
  const [configureConflict, setConfigureConflict] = useState(false)
  const sourceSection = useRef<HTMLElement>(null)
  const resumeRevision = !!sourceRevision && (resetPreview || configureConflict)
  const [editing, setEditing] = useState(!!startOnConfiguration || (!saved && !initial) || createTable || !!question || !!resetPreview)
  const [selection, setSelection] = useState(source)
  const carried = createTable ? undefined : verifiedDesign ?? initial ?? (review && !resetPreview ? cached : undefined)
  const [proposal, setProposal] = useState<TableProposal | undefined>(carried?.proposal)
  const [changes, setChanges] = useState<TablePlan[]>(carried?.changes || [])
  const [statuses, setStatuses] = useState<string[]>(() => (carried?.changes || []).map(() => '结构已核验'))
  const [covered, setCovered] = useState([item.name])
  const [tableUsage, setTableUsage] = useState<TableUsage[]>([])
  const [rows, setRows] = useState<QuestionRow[]>([])
  const clarifying = rows.some(row => !row.resolved)
  const askingDesign = rows.some(row => !row.resolved && !row.table)
  const incomplete = rows.some(row => !row.resolved && !row.answer.trim())
  const [scopeCollapsed, setScopeCollapsed] = useState(false)
  const [tableTab, setTableTab] = useState('fields')
  const [relations, setRelations] = useState<TableRelation[]>([])
  const reuseOnly = tableUsage.length > 0 && !proposal
  const verified = changes.length > 0 && changes.every((_, index) => statuses[index] === '结构已核验')
  const started = statuses.some(status => status && !['待执行', '执行失败 · 可重试'].includes(status))
  const scopeChanged = createTable && tableUsage.length > 0 &&
    (tableUsage.length !== covered.length || tableUsage.some(row => !covered.includes(row.target)))
  // 外部新表设计不自动选用目录里的第一条连接，已有表变更才携带实际库标识。
  const externalDesign = createTable && !inputs.builtin
  const sid = externalDesign ? source.tables?.[0]?.sourceId : source.sourceId || source.tables?.[0]?.sourceId
  const missingSql = changes.some(plan => !plan.sql)
  const { progress, issues, generateSql } = useTableSql(context, item.name, { ...selection, sourceId: sid }, (base, plans) => {
    setProposal(base)
    setChanges(plans)
  })
  const designing = createTable && !proposal && !reuseOnly
  // 预览只读取工作流已保存的版本，队列中的临时结果仅用于恢复保存。
  const awaitingSave = !!initial && !!autoSaving
  const current = initial || proposal || createTable ? undefined : saved
  const inferred = inferredFields(current)
  const viewLocked = !!pending || awaitingSave
  const locked = viewLocked || disabled
  useEffect(() => {
    // 单契约生成由目录按接口跟踪，其他操作仍锁定导航。
    if (!pending || pending === 'contract') return
    onBusyChange?.(true)
    return () => onBusyChange?.(false)
  }, [onBusyChange, pending])
  const conversation = !createTable && !sourceOnly && !onRebind && (review?.id || question)
  const sourceChanged = !!onRebind || (!!beforeReplace && !initial)
  const reviewing = !!current && !editing && !sourceChanged && !conversation
  const previewAvailable = !!current && !sourceChanged && !question && !sourceRevision
  const canRetrySave = !!initial && !!saveFailed && !!draftId && !locked && !question && !review
  const verifying = !!proposal && !verified
  const tableMode = designing || verifying

  /** 重试或修订 SQL 时不重复设计表结构，已受理的方案不允许更换脚本。 */
  async function retrySql(): Promise<void> {
    if (!proposal?.markdown || started || locked || scopeChanged || incomplete || askingDesign) return
    setPending('design')
    setStatuses([])
    setError('')
    try {
      const questions = await generateSql(proposal, changes, relations, feedback, missingSql ? 'retry' : 'revise', rows)
      setRows(nextQuestions(rows, questions))
      if (!questions.length) setFeedback('')
    } finally { setPending(undefined) }
  }

  /** 建表受理后保留回执，仅用户主动刷新并核验全部实际列后开放契约生成。 */
  async function checkTables(table?: string): Promise<void> {
    if (!inputs.builtin || !proposal || missingSql || locked || scopeChanged || question) return
    setPending(table ? 'execute' : 'verify')
    setError('')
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

  // 行内生成和换源修改共用一次性请求，恢复工作区时不自动调用模型。
  useEffect(() => {
    if (locked || sourceOnly || onRebind || createTable || catalogLoading) return
    const request = takeGeneration?.()
    if (request) void generate(false, undefined, request)
  }, [locked, sourceOnly, onRebind, createTable, catalogLoading, takeGeneration])

  /** 只有点击生成或提交修改意见时才调用模型，问题未解决时禁止确认旧预览。 */
  async function generate(design = false, decisions?: ContractDecisions, request?: ContractGeneration): Promise<void> {
    if (locked || (design && createTable && (started || (askingDesign && incomplete)))) return
    // 只读配置下允许按用户提交的意见修改契约，沿用已绑定的数据源。
    if (configurationReadOnly && !request?.feedback?.trim() && !decisions) return
    if (!design && (generationBlocked || onRebind)) return
    setPending(design ? 'design' : 'contract')
    if (!design) onGenerationChange(item.name, 'running')
    let failure: string | undefined
    setError('')
    try {
      await flushAnswers()
      if (!design) await beforeReplace?.()
      const result = await requestTechnicalConfiguration(context, {
        action: design ? 'designTables' : 'contract', target: item.name,
        ...(design && createTable ? { coveredTargets: covered, tableAnswers: answersFor(rows) } : {}),
        ...(!design && onDraft ? { saveDraft: true, draftId } : {}),
        ...(!design && beforeReplace ? { replaceSource: true } : {}),
        ...(decisions && review ? { reviewId: review.id, decisions } : {}),
        source: source.kind === 'table' ? { ...(createTable ? selection : source), sourceId: sid } : source,
        previous: request?.previous ?? current?.group, proposal,
        feedback: [
          design && extendTable && '优先在已选表追加可空列，必要时新建关联表。',
          request?.feedback ?? feedback, !review && question && '上次待澄清的问题：' + question
        ].filter(Boolean).join('\n').slice(0, 4000)
      })
      // 核对暂存版本，正式保存由清单统一处理。
      if (!design && onDraft) {
        const next = entryFor(result.batch, item.name)
        if (!result.batch || !next || (result.contract && !next.draftId)) {
          throw new Error('未收到最新的契约生成结果，请刷新进度。')
        }
        setDraftId(next.draftId)
      }
      if (result.source && !proposal) setSelection(result.source)
      if (design) {
        const designRows = rows.filter(row => !row.table)
        if (result.tableQuestions?.length) {
          setRows(nextQuestions(designRows, result.tableQuestions.map(row => ({ ...row, answer: '' }))))
          setScopeCollapsed(true)
          setQuestion('')
          return
        }
        setRows(nextQuestions(designRows, []))
        if (result.tableUsage?.length) {
          setStatuses([])
          setProposal(result.proposal)
          setChanges(result.changes || [])
          setTableUsage(result.tableUsage)
          setScopeCollapsed(true)
          setTableTab(externalDesign ? 'sql' : 'fields')
          setRelations(result.tableRelations || [])
          setFeedback('')
          setQuestion('')
          if (result.proposal && result.changes?.length) {
            const questions = await generateSql(result.proposal, result.changes, result.tableRelations || [], feedback, 'initial', designRows)
            setRows(nextQuestions(designRows, questions))
          }
        }
      }
      setQuestion(result.question || '')
      if (design && result.question) setScopeCollapsed(false)
      if (result.contract) {
        if (proposal && (result.contract.changes?.length !== changes.length ||
          changes.some((plan, i) => result.contract?.changes?.[i]?.sql !== plan.sql))) {
          setStatuses([])
          setChanges(result.contract.changes || [])
          setError('目标表结构已变化，请重新核验。')
          return
        }
        setFeedback('')
        setEditing(false)
      }
      // 下一轮澄清有独立的回答，避免把已提交的修改意见预填成用户的回答。
      if (!design && (result.contract || result.question || entryFor(result.batch, item.name)?.review)) {
        onFeedbackChange('')
        if (!result.contract) setFeedback('')
      }
      // 表结构核对通过后才保存本轮结果。追问只同步问题，不能计入已完成。
      if (!design && result.batch && onDraft) await onDraft(result.batch)
    } catch (cause) {
      failure = cause instanceof Error ? cause.message : design ? '表设计失败，请重试。' : '契约生成失败，请重试。'
      setError(failure)
    } finally {
      if (!design) onGenerationChange(item.name, failure ? 'failed' : 'done', failure)
      setPending(undefined)
    }
  }

  /** 保存失败后只重试原版本，不重新生成契约。 */
  async function retrySave(): Promise<void> {
    if (!draftId || !canRetrySave) return
    setPending('confirm')
    setError('')
    try {
      await onConfirm(draftId)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '契约保存失败，请重试。')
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

  /** 显式进入编辑后才开放已确认契约的配置操作。 */
  function editConfiguration(): void {
    if (configurationReadOnly) onEditConfiguration?.()
    setEditing(true)
    setError('')
  }

  const revisable = !sourceOnly && !createTable && !conversation && !tableMode && (!!current || !!onRebind)
  const revisionDisabled = locked || generationBlocked || !!taskAction

  /** 已有契约先暂存换源修订，初次绑定走选源流程。 */
  function submitRevision(text: string): void {
    if (revisionDisabled || (!sourceChanged && !text.trim())) return
    const request = { previous: current?.group, feedback: text.trim() }
    if (onRebind) {
      onRebind(request)
    } else {
      void generate(false, undefined, request)
    }
  }

  /** 打开修改对话时不改变当前预览和配置的编辑状态。 */
  function openRevision(text = feedback): void {
    setError('')
    onOpenRevision({ name: item.name, source, catalog, changed: sourceChanged, feedback: text,
      onChange: text => { setFeedback(text); onFeedbackChange(text) }, onSubmit: submitRevision })
  }

  // 开发阶段已确认的修改直接提交，使用同一对话展示进度、冲突及保存结果。
  useEffect(() => {
    if (!takeRevisionFeedback || !current || !revisable || revisionDisabled || catalogLoading) return
    const text = takeRevisionFeedback()?.trim()
    if (!text) return
    openRevision(text)
    submitRevision(text)
  }, [takeRevisionFeedback, current, revisable, revisionDisabled, catalogLoading])

  const revisionAction = <Button type="primary" icon={<EditOutlined />} disabled={revisionDisabled}
    onClick={() => openRevision()}>AI 修改契约</Button>

  // 未保存成功时只提供恢复操作，避免把临时结果展示成正式契约。
  if (initial && saveFailed && !question && !review) {
    return <div className="planning-contract-drawer planning-contract-inline">
      <Alert type="error" showIcon message={error || '契约未能保存，请重试。'}
        action={<Button type="primary" loading={pending === 'confirm'} disabled={!canRetrySave}
          icon={<ReloadOutlined />} onClick={() => void retrySave()}>重试保存</Button>} />
    </div>
  }

  // 已确认版本在契约预览内提供放弃入口。
  const footer = <div className="pc-footer">
    <div className="pc-actions">
      {onCancelConfiguration && <Button disabled={locked} onClick={onCancelConfiguration}>取消编辑</Button>}
      {reviewing ? <>
        {saved && onDiscard && <Popconfirm
          title={<div style={{ maxWidth: 260 }}>放弃后需重新生成此接口的契约。已选来源会保留。</div>}
          okText="放弃契约" cancelText="取消" okButtonProps={{ danger: true }}
          disabled={locked} onConfirm={discard}>
          <Button danger disabled={locked} loading={pending === 'discard'}>放弃契约</Button>
        </Popconfirm>}
        {!contractActions && revisable && revisionAction}
      </> : configurationReadOnly ? <>
        <Button disabled={locked} icon={<EditOutlined />} onClick={editConfiguration}>编辑配置</Button>
        {!contractActions && revisable && revisionAction}
      </> : designing ? (
        <Button type="primary" loading={pending === 'design'} disabled={locked}
          onClick={() => void generate(true)}>AI 设计表结构</Button>
      ) : tableUsage.length > 0 && (reuseOnly || verified) && !question ? (
        <Button type="primary" disabled={locked} onClick={useVerifiedTables}>{reuseOnly ? '使用已有表' : '使用已核验的表'}</Button>
      ) : tableUsage.length > 0 && question ? null : verifying && inputs.builtin ? (
        <Button type="primary" loading={pending === 'verify' || pending === 'execute'} disabled={locked || missingSql} icon={<ReloadOutlined />}
          onClick={() => void checkTables()}>
          {pending === 'execute' ? '正在提交 SQL' : '刷新并核验实际表'}
        </Button>
      ) : conversation ? null : taskAction ?? (sourceChanged ?
        <Button type="primary" disabled={revisionDisabled} onClick={() => openRevision()}>应用配置并修改契约</Button>
        : current ? (!contractActions && revisionAction)
        : <Button type="primary" icon={<ThunderboltOutlined />} loading={pending === 'contract' || awaitingSave}
            disabled={revisionDisabled} onClick={() => void generate()}>AI 生成契约</Button>)}
    </div>
  </div>

  // 表格已有右侧对话框时聚焦本轮问题，独立产物详情继续保留完整配置。
  const answeringInPanel = embeddedConversation && !!conversation && !configureConflict
  const content = <>
    {revisable && contractActions && createPortal(revisionAction, contractActions)}
    {!answeringInPanel && !sourceOnly && !createTable && <div className="pc-view-switch" role="group" aria-label="契约视图">
      <button type="button" aria-pressed={!reviewing} disabled={viewLocked} onClick={() => setEditing(true)}>
        <SettingOutlined />{tableMode ? '表结构设计' : '契约配置'}
      </button>
      <button type="button" aria-pressed={reviewing} disabled={viewLocked || !previewAvailable}
        title={previewAvailable ? undefined : sourceChanged ? '来源已修改，重新生成后可预览' : '生成契约后可预览'} onClick={() => setEditing(false)}>
        <CodeOutlined />契约预览
      </button>
    </div>}
    <div className="pc-body">
      {createTable && <TableDesignScope item={item} inputs={inputs} selectedTables={selection.tables || []}
        collapsed={scopeCollapsed && !question} onCollapse={setScopeCollapsed} started={started}
        canCollapse={(clarifying || !!tableUsage.length) && !question} feedback={feedback} onFeedback={setFeedback}
        covered={covered} disabled={locked || started} onChange={names => { setCovered(names); setRows([]) }} />}
      {createTable && clarifying && <TableQuestions rows={rows} disabled={locked} onChange={setRows} />}
      {!answeringInPanel && !createTable && !reviewing && <section className="pc-source" ref={sourceSection}>
        <div className="pc-heading"><strong>数据来源</strong>
          {!configurationReadOnly && (!review || configureConflict || sourceRevision) && !tableMode &&
            recommendation?.(locked)}
        </div>
        {sourceControls}
        {resumeRevision && <small>本次修改：{sourceRevision}</small>}
        {composing && <small>可选择数据表和外部 API 辅助定义契约字段，编排逻辑在开发阶段生成。</small>}
        {frontendOnly && <small>纯前端工程沿用外部 API 的方法、路径和原始字段名。</small>}
        {cached?.status === 'matched' && cached.reason && sameSource(source, cached.source) &&
          <details className="pc-match-reason">
            <summary><CheckOutlined /> 已推荐来源<span>查看依据</span></summary>
            <small>{cached.reason}</small>
          </details>}
      </section>}
      {conversation && configureConflict && embeddedConversation &&
        <Button type="link" onClick={() => setConfigureConflict(false)}>返回冲突处理</Button>}
      {conversation && !(configureConflict && embeddedConversation) && <ContractConversation key={cached?.questionId ?? conversation} embedded={embeddedConversation}
        autoOpen={autoOpenQuestion} onCancel={onCancelQuestion} name={item.name}
        inventory={inputs} pages={inputs.pages.filter(page => inputs.items.some(row => row.name === item.name && row.pageId === page.pageId)).map(page => page.name)}
        flushAnswers={flushAnswers} onReviseRequirements={onReviseRequirements} onCancelRevision={saved ? onCancelConfiguration : undefined}
        onConfigure={() => {
          setError('')
          setConfigureConflict(true)
          editConfiguration()
          // 等侧栏收起、来源控件挂载后，将配置区滚动到可见位置。
          requestAnimationFrame(() => sourceSection.current?.scrollIntoView({ block: 'center' }))
        }}
        review={review} frontendOnly={frontendOnly} locked={locked || (!!sourceRevision && !!generationBlocked)} pending={pending === 'contract'}
        question={question} feedback={feedback} onFeedback={setFeedback} error={error}
        onSave={value => review && onSaveAnswers(review.id, value)}
        onGenerate={value => void generate(false, value)} />}
      {((question && !review && !conversation) || error) && <div className="pc-notices">
        {question && !conversation && !review && <Alert showIcon type="warning"
          message={createTable || tableMode ? '请补充建表要求' : cached?.problemKind === 'unmatched' ? '未匹配到合适的数据源'
            : composing ? '请核对接口需求' : '数据来源需要核对'} description={<span style={{ whiteSpace: 'pre-wrap' }}>{question}</span>}
          action={createTable && !composing && <Button disabled={locked} onClick={onClose}>返回选源</Button>} />}
        {error && <Alert showIcon type="error" message={error} />}
      </div>}
      {reviewing && current ? <section className="pc-preview">
        <div className="pc-heading"><strong>契约预览</strong>
          <span role="status">已生成</span>
        </div>
        {!!inferred.length && <Alert showIcon type="warning" message={`含 ${inferred.length} 个推断生成字段，开发阶段需落实来源或实现逻辑`}
          description={inferred.join('、')} />}
        <EndpointInspector
          contract={current.group}
          endpoint={current.group.endpoints[0]}
          showAuthentication={false}
          responseNote={frontendOnly ? null : <Za21ResponseNote />}
        />
      </section> : configurationReadOnly ? null : <>
        {composing && onBindSource && <CompositionResources source={source} options={catalog} loading={catalogLoading}
          disabled={locked} onChange={next => {
            onBindSource({ kind: 'compose', tables: next.tables || [], operations: next.operations || [] })
            setError('')
          }} />}
        {designing && <Alert type="info" showIcon message={externalDesign
          ? '根据接口需求生成 MySQL 脚本。请自行执行 SQL，随后在「数据库表」中导入实际表，再返回选择。'
          : extendTable
          ? 'AI 将按缺口设计新增字段或关联表，核验真实结构后再生成契约。'
          : 'AI 会按需读取已有表结构，优先复用，缺少数据时再设计新表或新增字段。'} />}
        {!sourceOnly && !createTable && !conversation && !revisable && !autoSaving && (!started || verified) && <section className="pc-feedback">
          <label htmlFor="pc-feedback"><strong>{tableMode ? '建表要求' : '契约补充意见'}</strong>（选填）</label>
          <Input.TextArea id="pc-feedback" autoSize={{ minRows: 4, maxRows: 7 }} showCount
            placeholder={tableMode ? '补充拆表、字段或关联要求' : '例如指定分页大小、字段单位或空值处理方式'}
            disabled={locked} maxLength={4000} value={feedback} onChange={event => {
              setFeedback(event.target.value)
              onFeedbackChange(event.target.value)
            }} />
        </section>}
        {reuseOnly && !question && !askingDesign && <section className="pc-tables">
          <Alert showIcon type={scopeChanged ? 'warning' : 'success'}
            message={scopeChanged ? '覆盖范围已变更，请重新设计。' : '已有表可以覆盖所选接口。确认后将使用当前接口对应的表。'} />
          <TableDesignReview plans={[]} inputs={inputs} usage={tableUsage} relations={relations}
            results={[]} locked={locked} />
        </section>}
        {!!changes.length && !question && !askingDesign && <section className="pc-tables">
          {((missingSql && !clarifying) || progress || verified || !tableUsage.length) && <Alert showIcon
            action={missingSql && !clarifying && !progress && !started && !scopeChanged && proposal?.markdown ?
              <Button size="small" disabled={locked} onClick={() => void retrySql()}>重试未完成的 SQL</Button> : undefined}
            type={verified ? 'success' : missingSql && !progress ? 'warning' : 'info'} message={progress || (missingSql
            ? '部分表尚未生成 SQL，请补充要求后重试。'
            : verified
            ? '所有表均已核验，可基于实际字段生成契约。'
            : changes[0].builtin ? '请在 SQL 预览中逐表确认执行，操作受理后再核验实际表结构。'
              : '请自行执行 SQL，随后在「数据库表」中导入实际表。')} />}
          {missingSql && Object.entries(issues).map(([name, issue]) =>
            <Alert key={name} type="warning" showIcon message={name} description={issue} />)}
          {scopeChanged && <Alert showIcon type="warning" message="覆盖范围已变更，请重新设计。" />}
          {tableUsage.length ? <TableDesignReview plans={changes} inputs={inputs} usage={tableUsage} relations={relations} results={statuses}
            activeTab={tableTab} onTabChange={setTableTab}
            onRegenerate={proposal?.markdown && !started && !scopeChanged ? () => void retrySql() : undefined}
            locked={locked || clarifying || scopeChanged || statuses.some(s => s?.startsWith('已受理') || s === '执行中' || s === '结果待核对')}
            onExecute={table => void checkTables(table)} />
          : <TableReview plans={changes} inputs={inputs} preview target={item.name}
            results={statuses} locked={locked || statuses.some(s => s?.startsWith('已受理') || s === '执行中' || s === '结果待核对')}
            onExecute={table => void checkTables(table)} />}
          {!createTable && inputs.builtin && verified && <Button disabled={locked} loading={pending === 'verify'} icon={<ReloadOutlined />}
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
      <Button disabled={locked} onClick={onClose}>返回选源</Button>
      <div className="pc-actions">
        {proposal && !started && !askingDesign && <Button disabled={locked} onClick={() => void generate(true)}>重新设计</Button>}
        {!clarifying && reuseOnly && !scopeChanged && !question && <Button type="primary" disabled={locked} onClick={useVerifiedTables}>使用已有表</Button>}
        {clarifying ? <Button type="primary" loading={pending === 'design'}
          disabled={locked || incomplete || (!askingDesign && scopeChanged)}
          onClick={() => askingDesign ? void generate(true) : void retrySql()}>确认并继续生成</Button>
          : !proposal ? <Button type={reuseOnly && !scopeChanged ? 'default' : 'primary'} loading={pending === 'design'} disabled={locked}
          onClick={() => void generate(true)}>{reuseOnly ? '重新设计' : 'AI 设计表结构'}</Button>
          : question ? null
          : verified && !scopeChanged ? <Button type="primary" disabled={locked} onClick={useVerifiedTables}>使用已核验的表</Button>
            : tableTab !== 'sql' && !started && !scopeChanged && !missingSql ?
              <Button type="primary" disabled={locked} onClick={() => setTableTab('sql')}>查看 SQL</Button>
            : externalDesign ? null
            : <Button type="primary" loading={pending === 'verify'} disabled={locked || scopeChanged || missingSql}
              onClick={() => void checkTables()}>核验实际表结构</Button>}
      </div>
    </div>}>{content}</Drawer></>

  return <div className="planning-contract-drawer planning-contract-inline">
    {content}
    {!sourceOnly && !sourceRevision && (!review || reviewing || tableMode || onCancelConfiguration) && footer}
  </div>
}

import { useContext, useEffect, useMemo, useRef, useState, type ReactElement } from 'react'
import { Alert, Button, Checkbox, Input, message, Modal, Select, Tag } from 'antd'
import { ApiOutlined, DatabaseOutlined, DeleteOutlined, EditOutlined, FileTextOutlined, PlusOutlined, ReloadOutlined, RightOutlined, AppstoreOutlined, UnorderedListOutlined } from '@ant-design/icons'
import { requestTechnicalConfiguration, type ApiItem, type PlanningBatch, type PlanningInputs, type SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import type { WorkflowRunPayload } from '../../../../typings'
import { PlanningContractContext } from '../ApplicationOutline/planningContractNavigation'
import { SourceQuestion } from './ContractQuestions'
import { ContractList } from './ContractList'
import { BatchTaskPanel } from './BatchTaskPanel'
import { batchRows, DEFAULT_CONTRACT_VIEW, entryFor, needsMatch, sourceApprovals, type BatchRow, type ContractView } from './planningBatch'
import { useInventoryRevision, type RevisionDraft } from './useInventoryRevision'
import { useBatchGeneration } from './useBatchGeneration'
import { usePlanningBatch } from './usePlanningBatch'
import { describeImpacts, InventoryChanges, inventoryChanges, InventoryResult, reusableContracts, type InventoryBaseline, type ReviseRequirements } from './InventoryChanges'
import { InventoryDrawer } from './InventoryDrawer'
import { ContractRequirementPrompt, savedRevisions, type SavedRevision } from './ContractRequirementPrompt'
import type { RevisionEditor } from './ContractRevisionDrawer'
import type { ContractGeneration, VerifiedTableDesign } from './ContractDrawer'
import type { CatalogEntry as Resource } from './CompositionResources'
import { kinds, PurposeEditor } from './InventoryFields'
import { confirmedSource, keyOf, resources, sameResources, sameSource, sourceStatus } from './planningSources'
import './PlanningInventory.less'

export { sourceStatus } from './planningSources'

export type StepValue = { gateId: string; step: number; progress?: string; value?: Record<string, unknown>; processing?: boolean }
export type LocalDraft = RevisionDraft & { items?: ApiItem[]; instruction?: string; noApi?: boolean; usage?: string; designs?: Record<string, VerifiedTableDesign> }
type Props = {
  inventoryBaseline?: InventoryBaseline
  onReviseRequirements?: ReviseRequirements
  contractActions?: HTMLDivElement | null
  localDraft?: LocalDraft
  applicationId: string
  workflow: WorkflowRunPayload
  workspaceRoot: string
  /** 纯前端模式：仅保留外部 API 来源并隐藏数据库表管理与数据库汇总文案。 */
  frontendOnly?: boolean
  gateId: string
  step: number
  inputs: PlanningInputs
  disabled: boolean
  manualSources?: Map<string, SourceChoice>
  takeRevisionFeedback?: (thread: string, gate: string, name: string) => string | undefined
  initialView?: ContractView
  onViewChange?: (next: ContractView) => void
  sourcesOpen?: boolean
  onOpenSources?: (type: 'table' | 'external' | 'runiu') => void
  onConfirmContract: (value: Record<string, unknown>) => Promise<void>
  onChange: (value: StepValue) => void
}


/** 以当前确认门为编辑边界。下一步只采用服务端确认的清单。 */
export default function PlanningInventory({ step, inputs, contractActions, localDraft, applicationId, workspaceRoot, frontendOnly = false, workflow, gateId, takeRevisionFeedback,
  disabled, sourcesOpen, onOpenSources, inventoryBaseline, onReviseRequirements, onConfirmContract, onChange, manualSources, initialView, onViewChange }: Props): ReactElement {
  const [navigationLocked, setEditorBusy] = useState(false)
  // 仅用户发起生成或提交改动时记录请求。换源后原契约会失效，需随请求保留修改依据。
  const generateOnce = useRef<{ name: string; source: SourceChoice; request: ContractGeneration }>()
  // 选源、建表和绑定会刷新编辑器，按接口保留本次修改意见。
  const contractFeedback = useRef(new Map<string, string>())
  const [runningContract, setRunningContract] = useState<string>()
  const [requirementChanges, setRequirementChanges] = useState<SavedRevision[]>([])
  // 对话归属清单，避免生成结果、草稿版本和保存状态切换时随详情一起卸载。
  const [revisionEditor, setRevisionEditor] = useState<RevisionEditor>()
  const [revisionError, setRevisionError] = useState('')
  const [failedContracts, setFailedContracts] = useState(() => new Set<string>())
  const editorBusy = navigationLocked || !!runningContract

  /** 同名接口共享生成状态，切换目录不改变任务归属。 */
  function updateGeneration(name: string, status: 'running' | 'failed' | 'done'): void {
    if (status === 'done') contractFeedback.current.delete(name)
    setRunningContract(status === 'running' ? name : undefined)
    setFailedContracts(previous => {
      const next = new Set(previous)
      if (status === 'failed') next.add(name)
      else next.delete(name)
      return next
    })
  }
  const [editingContract, setEditingContract] = useState<string>()
  const [cancelledContractEdit, setCancelledContractEdit] = useState<string>()
  const [contractView, setContractView] = useState(initialView ?? DEFAULT_CONTRACT_VIEW)
  // 右侧对话与独立产物详情共用未提交的来源回答，跨接口或问题变更时不串用。
  const sourceAnswers = useRef(new Map<string, { question: string; answer: string }>())
  const [panelOpen, setPanelOpen] = useState(false)
  // 独立产物只为刚生成的这一轮问题请求展开，读取已有问题不触发。
  const [generatedQuestionId, setGeneratedQuestionId] = useState<string>()
  const [batchOpen, setBatchOpen] = useState(false)
  const [tasksOpen, setTasksOpen] = useState(false)
  const [verifiedDesigns, setVerifiedDesigns] = useState<Record<string, VerifiedTableDesign>>(step >= 3 ? localDraft?.designs ?? {} : {})
  const [items, setItems] = useState(step === 2 ? localDraft?.items ?? inputs.items : inputs.items)
  const [selectedRefs, setRefs] = useState<(SourceChoice | null)[]>(() =>
    items.map(({ name }, i) => {
      const saved = (step >= 3 && manualSources?.get(name)) || inputs.sources?.[i] || null
      if (frontendOnly && step >= 3) {
        return saved?.kind === 'external' ? saved : { kind: 'external' }
      }
      return saved
    })
  )
  const [usage, setUsage] = useState((step >= 3 ? localDraft?.usage : undefined) ?? inputs.usage ?? '')
  const [feedback, setFeedback] = useState<string>()
  const [instruction, setInstruction] = useState(localDraft?.instruction ?? '')
  const [noApi, setNoApi] = useState(localDraft?.noApi ?? false)
  // 跨步骤保留本地输入，未确认的清单不可传给契约或规划。
  useEffect(() => {
    if (!localDraft) return
    if (step === 2) Object.assign(localDraft, { items, instruction, noApi })
    if (step >= 3) Object.assign(localDraft, { usage, designs: verifiedDesigns })
  }, [localDraft, step, items, instruction, noApi, usage, verifiedDesigns])
  const [emptyResult, setEmptyResult] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [error, setError] = useState('')
  const [registration, setRegistration] = useState<string>()
  const [options, setOptions] = useState<Resource[]>([])
  const databaseId = options.find(o => o.ref.kind === 'table' && o.ref.sourceId)?.ref.sourceId
  // 空库也能按需求生成表方案。已有表保留来源身份，连接变化时由用户重新选表。
  const refs = useMemo(() => selectedRefs.map(ref =>
    ref?.kind === 'table' && !ref.tables?.length ? { ...ref, sourceId: databaseId } : ref
  ), [selectedRefs, databaseId])
  const [reload, setReload] = useState(0)
  const editing = step === 2
  const navigation = useContext(PlanningContractContext)
  const focus = navigation?.focus
  const reportQuestions = navigation?.reportQuestions
  const review = editing ? inputs.inventoryReview : undefined
  const baseline = review ? { items: inputs.items, pages: review.previousPages, proposed: inventoryBaseline?.proposed }
    : editing ? inventoryBaseline : undefined
  useEffect(() => {
    if (focus) {
      generateOnce.current = undefined
      setPanelOpen(false)
      setContractView({ selected: focus })
    }
  }, [focus])
  useEffect(() => { setGeneratedQuestionId(undefined) }, [focus?.name])
  const active = items.find(item => item.name === (focus ?? contractView.selected)?.name) ?? items[0]
  const activeIndex = items.indexOf(active)
  const selecting = !editing && (step === 3 || !active ||
    !inputs.sources?.[activeIndex] || (!Object.prototype.hasOwnProperty.call(inputs.contracts || {}, active.name) &&
      !sameSource(refs[activeIndex], inputs.sources[activeIndex])))
  const contracting = !editing && !selecting
  const needCatalog = !editing
  const [loading, setLoading] = useState(needCatalog && !!items.length)
  const context = { applicationId, workflow, workspaceRoot }
  const revision = useInventoryRevision(context, inputs, editing, disabled, inventoryBaseline, localDraft, setItems)
  const reuseContracts = useMemo(() => reusableContracts(inputs, items, revision.analysis),
    [inputs, items, revision.analysis])
  /** 从已读取的队列或已完成绑定的推荐结果回填来源。 */
  function applyMatches(snapshot: PlanningBatch, names: string[], initial = false): void {
    // 恢复或更新当前批次涉及的行，其余接口保留用户尚未提交的选择。
    const affected = new Set(names.filter(name => entryFor(snapshot, name)?.status === 'matched' &&
      (!initial || (!manualSources?.has(name) && !inputs.sources?.[items.findIndex(item => item.name === name)]))))
    setFailedContracts(previous => new Set([...previous].filter(name => !affected.has(name))))
    // 改用其他资源后，旧表方案不能再随新的来源提交。
    const replaced = items.filter(({ name }, i) => affected.has(name) &&
      !sameResources(refs[i], entryFor(snapshot, name)?.source)).map(item => item.name)
    if (replaced.length) setVerifiedDesigns(current =>
      Object.fromEntries(Object.entries(current).filter(([name]) => !replaced.includes(name))))
    for (const name of affected) {
      manualSources?.delete(name)
      sourceAnswers.current.delete(name)
    }
    setRefs(current => items.map(({ name }, i) => {
      const selected = entryFor(snapshot, name)?.source
      if (!affected.has(name) || !selected || (initial && !entryFor(snapshot, name)?.matchId && current[i] && !needsMatch(current[i]))) return current[i]
      return frontendOnly && selected.kind !== 'external' ? current[i] : selected
    }))
  }
  const matches = usePlanningBatch(context, !editing && !!items.length, applyMatches, async () => {}, 'match', openTask, async (names, snapshot) => {
    // 审批用途仍由用户填写。已有契约换源时先保留原稿，直到用户发起重新生成。
    const fresh = inputs.runiu && !usage.trim() ? [] :
      names.filter(name => !Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name))
    if (fresh.length) await bind(fresh, snapshot)
    // 需要手动补充审批用途或确认换源的接口只显示建议，不自动提交。
    const suggestions = names.filter(name => !fresh.includes(name))
    if (suggestions.length) applyMatches(snapshot, suggestions)
  })
  // 两类队列独立保存，切换接口时不能把匹配建议当作契约草稿。
  const contracts = usePlanningBatch(context, step === 4 && !!items.length, (snapshot, _names, initial) => {
    // 重新进入时恢复待决策的新来源，保留用户此后在本地做的编辑。
    if (!initial) return
    setRefs(current => current.map((ref, i) => {
      const name = items[i].name
      const entry = entryFor(snapshot, name)
      return entry?.replaceSource && entry.source && !manualSources?.has(name) ? entry.source : ref
    }))
  },
    (selections, snapshot) => submitContracts({ selections, usage }, selections.map(row => row.target), snapshot), 'generate', openTask, undefined, runningContract)
  const batch = selecting ? matches : contracts
  // 首条来源回填后当前行可能切到契约视图，页头仍需跟踪正在执行的整批任务。
  const matchingBatch = matches.work === 'match' || matches.work === 'retry' || !!matches.running
  const generatingBatch = contracts.work === 'generate' || contracts.work === 'retry' || !!contracts.running
  const showMatchQueue = matchingBatch || (!generatingBatch && selecting)
  useEffect(() => {
    if (editing || !contracts.batch || !reportQuestions) return
    const problems = new Map<string, string>()
    for (const [name, entry] of Object.entries(contracts.batch.entries)) {
      if (entry.status === 'question') problems.set(name, entry.problemKind === 'conflict' ? '待决策' : '待澄清')
      else if (contracts.saveRetries.has(name)) problems.set(name, '保存失败')
      else if (entry.status === 'failed') problems.set(name, '生成失败')
    }
    reportQuestions({ thread: workflow.threadId, problems })
  }, [contracts.batch, contracts.saveRetries, editing, reportQuestions, workflow.threadId])

  /** 工作流成功后只清理本次提交的接口，失败时保留编辑内容和勾选。 */
  async function submitContracts(value: Record<string, unknown>, targets: string[], snapshot: PlanningBatch | undefined = contracts.batch): Promise<void> {
    setError('')
    try {
      await onConfirmContract(value)
    } catch (cause) {
      // 保存失败时只能重试当前草稿，不能从旧编辑器再次生成。
      setRevisionEditor(undefined)
      setError(cause instanceof Error ? cause.message : '契约未能保存，请重试。')
      throw cause
    }
    const names = new Set(targets)
    const discarded = 'discardContract' in value
    // 只在本次保存成功后询问，刷新进度、首次生成和放弃契约均不触发。
    if (!discarded && snapshot) {
      const changes = savedRevisions(inputs, snapshot, targets)
      if (changes.length) setRequirementChanges(changes)
      else {
        if (targets.some(name => inputs.contracts?.[name] && entryFor(snapshot, name)?.status === 'ready')) {
          message.success('API 契约已修改完成，已保存。')
        }
        setRevisionEditor(current => current && names.has(current.name) ? undefined : current)
      }
    }
    contracts.settleContracts(names, discarded)
    if (!discarded) matches.settleContracts(names, true)
    for (const name of names) {
      manualSources?.delete(name)
      contractFeedback.current.delete(name)
    }
    setEditingContract(name => name && names.has(name) ? undefined : name)
    setCancelledContractEdit(name => name && names.has(name) ? undefined : name)
    setFailedContracts(current => new Set([...current].filter(name => !names.has(name))))
    setVerifiedDesigns(current => Object.fromEntries(Object.entries(current).filter(([name]) => !names.has(name))))
    // 仅放弃时需要恢复来源，保存契约不会替换其它接口尚未提交的本地选择。
    if (discarded) setRefs(current => current.map((ref, i) =>
      names.has(items[i].name) ? inputs.sources?.[i] ?? null : ref))
  }
  // 纯前端模式异步就绪或切换步骤 3 时，自动将未选或非外部 API 的行收口为外部 API。
  useEffect(() => {
    if (!frontendOnly || !selecting) return
    setRefs(current => {
      const needsReset = current.some(ref => !ref || ref.kind !== 'external')
      return needsReset ? current.map(ref => ref?.kind === 'external' ? ref : { kind: 'external' }) : current
    })
  }, [frontendOnly, selecting])
  useEffect(() => {
    if (!needCatalog || !items.length) return
    // 从配置页返回时先等目录刷新，避免用旧目录再次提示缺少连接。
    setLoading(true)
    if (sourcesOpen) return
    let stale = false
    setError('')
    void resources(workspaceRoot, inputs.builtin && !frontendOnly, { workflow, applicationId, workspaceRoot },
      frontendOnly, frontendOnly ? inputs.backendSourceId : undefined, inputs.runiu).then(result => {
      if (stale) return
      setRegistration(result.registration)
      setOptions(result.options)
    })
      .catch(() => {
        if (stale) return
        setOptions([])
        setError('目录读取失败，请检查数据源后刷新。')
      })
      .finally(() => { if (!stale) setLoading(false) })
    return () => { stale = true }
  }, [needCatalog, sourcesOpen, items.length, workspaceRoot, reload, inputs.builtin, frontendOnly, inputs.backendSourceId, inputs.runiu])

  /** 同名共用 API 同步选源，其他接口保持独立。 */
  function choose(index: number, ref: SourceChoice): void {
    const name = items[index].name
    generateOnce.current = undefined
    setFailedContracts(previous => new Set([...previous].filter(target => target !== name)))
    if (!sameResources(refs[index], ref) && Object.prototype.hasOwnProperty.call(verifiedDesigns, name)) {
      setVerifiedDesigns(current => Object.fromEntries(Object.entries(current).filter(([target]) => target !== name)))
    }
    const match = sourceRows.get(name)
    const contract = contractRows.get(name)
    const candidate = contract ?? match
    if (candidate) contracts.toggle([candidate], false)
    const original = candidate?.entry?.source ?? inputs.sources?.[index]
    if (sameSource(original, ref)) manualSources?.delete(items[index].name)
    else manualSources?.set(items[index].name, ref)
    setRefs(refs.map((old, i) => items[i].name === items[index].name ? ref : old))
  }

  /** 修订仅替换本地草稿，仍需点击确认清单。 */
  async function suggest(): Promise<void> {
    setGenerating(true)
    setError('')
    try {
      const result = await requestTechnicalConfiguration({ applicationId, workflow, workspaceRoot },
        { action: 'inventory', items: items.length || review ? items : baseline?.items ?? items,
          feedback: [baseline && '按最新已确认需求和产品规划核对所有接口，旧清单仅供对照。更新功能描述和动作，补充新增功能的接口，删除失效引用并保留仍被使用的共享接口。',
            feedback ?? instruction,
            !review && baseline?.proposed?.length && !items.length ? '以下是修订前预估的影响，仅采用与最新确认需求一致的建议：\n' +
              describeImpacts(baseline, baseline.proposed).map(row => [row.title, row.after].filter(Boolean).join('：')).join('\n') : ''
          ].filter(Boolean).join('\n').slice(0, 4000) })
      if (result.items) {
        setItems(result.items)
        setEmptyResult(!result.items.length)
        setInstruction('')
      }
      setFeedback(undefined)
    } catch (e) {
      setError(e instanceof Error ? e.message : '清单生成失败，请重试。')
    } finally { setGenerating(false) }
  }

  // 单独选库只用于预览，已确认来源始终引用具体表。
  const normalized = refs.map(confirmedSource)
  const status = items.map((item, i) => editing
    ? !item.name.trim() || !item.purpose.trim() ? '请补齐名称和用途'
      : items.some((other, j) => i !== j && item.name.trim() === other.name.trim() &&
          (item.pageId === other.pageId || item.purpose.trim() !== other.purpose.trim())) ? '名称重复或用途不一致'
        : !inputs.loginEnabled && item.requiresLogin ? '请核对登录配置'
        : inputs.loginEnabled && item.requiresLogin == null ? '请确认访问要求'
        : items.some(other => other.name.trim() === item.name.trim() &&
          (other.requiresLogin ?? false) !== (item.requiresLogin ?? false)) ? '跨页面访问要求不一致' : ''
    : sourceStatus(refs[i], options, frontendOnly) ||
      (refs[i]?.kind === 'table' && !refs[i]?.tables?.length ? '请选择具体数据表' : ''))
  const missing = status.filter(Boolean).length
  const sourceRows = batchRows(items, refs, {}, status, matches.batch, true)
  const contractRows = batchRows(items, refs, inputs.contracts, status, contracts.batch)
  // 批量操作也只允许使用已确认且未修改的绑定。
  items.forEach(({ name }, index) => {
    if (!inputs.sources?.[index] || (!sameSource(refs[index], inputs.sources[index]) &&
      !Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name))) contractRows.delete(name)
  })
  const rows = editing ? new Map<string, BatchRow>() : selecting ? sourceRows : contractRows
  // 清单、步骤条和任务队列共用已保存的契约，自动保存期间仍显示生成中。
  const confirmed = new Set(items.filter((item, i) => !status[i] &&
    Object.prototype.hasOwnProperty.call(inputs.contracts || {}, item.name) && !entryFor(contracts.batch, item.name)?.revision &&
    sameSource(refs[i], inputs.sources?.[i])).map(item => item.name))
  const total = new Set(items.map(item => item.name.trim()).filter(Boolean)).size
  const batchGeneration = useBatchGeneration({
    step, inputs, issues: status, sources: sourceRows, contracts: contractRows, matching: matches, generation: contracts,
    validMatch: source => !needsMatch(source) && !sourceStatus(source, options, frontendOnly),
    busy: disabled || generating || editorBusy || loading || !!sourcesOpen, bind, openTask, onError: setError
  })
  const sequence = batchGeneration.sequence
  const busy = disabled || revision.waiting || generating || matches.locked || contracts.locked || !!runningContract || !!sequence
  const dialogOpen = !!revisionEditor || !!requirementChanges.length
  const locked = busy || dialogOpen
  const processing = dialogOpen || revision.running || batchGeneration.preparing || generating || editorBusy || !!matches.work || !!contracts.work || !!matches.running || !!contracts.running
  const invalid = dialogOpen || revision.waiting || (!editing && (confirmed.size !== total || (step === 3 && total > 0))) ||
    batchGeneration.preparing || matches.locked || contracts.locked || editorBusy || !!missing || generating || loading || sourcesOpen ||
    (!editing && inputs.runiu && (!usage.trim() || (step === 4 && usage.trim() !== inputs.usage))) ||
    (editing && !items.length && !noApi)
  useEffect(() => {
    onChange({ gateId, step, processing, progress: confirmed.size + ' / ' + total, value: invalid ? undefined : editing
      ? { items, ...(reuseContracts.length ? { reuseContracts } : {}) }
      : step === 3 ? { sources: [], usage } : {} })
  }, [gateId, step, items, editing, usage, invalid, processing, confirmed.size, total, onChange, reuseContracts])

  /** 自动采用推荐或保存手动选择。只提交本次接口，按精确版本核对推荐来源。 */
  async function bind(targets: string[], recommended?: PlanningBatch): Promise<boolean> {
    const snapshot = recommended ?? matches.batch
    // 自动匹配读取本轮推荐，手选来源使用当前配置。
    const sources = targets.map(name => recommended
      ? confirmedSource(entryFor(recommended, name)?.source ?? null)
      : normalized[items.findIndex(item => item.name === name)])
    const tableDesigns = Object.fromEntries(Object.entries(verifiedDesigns).filter(([name]) => {
      const index = targets.indexOf(name)
      return index >= 0 && sameResources(sources[index], refs[items.findIndex(item => item.name === name)])
    }))
    setError('')
    setGenerating(true)
    try {
      const approvals = sourceApprovals(snapshot, targets, sources)
      if (approvals.length) {
        const result = await requestTechnicalConfiguration(context, { action: 'confirmSources', approvals })
        if (!result.batch) throw new Error('来源保存结果缺失，请刷新进度。')
        // 核对后版本号已变化，即使绑定失败，重试也必须使用最新版本。
        matches.accept(result.batch, [])
      }
      await onConfirmContract({ step: 3, targets, usage, sources,
        ...(Object.keys(tableDesigns).length && { tableDesigns }) })
      if (recommended) applyMatches(recommended, targets)
      const names = new Set(targets)
      matches.settleContracts(names, true)
      // 换源时服务端已清除过期契约，不能继续拿旧草稿标识生成。
      contracts.settleContracts(new Set(targets.filter((name, position) => {
        const i = items.findIndex(item => item.name === name)
        return !sameSource(inputs.sources?.[i], sources[position])
      })), true, !!recommended)
      for (const name of names) manualSources?.delete(name)
      setVerifiedDesigns(current => Object.fromEntries(Object.entries(current).filter(([name]) => !targets.includes(name))))
      setEditingContract(name => name && names.has(name) ? undefined : name)
      return true
    } catch (cause) {
      generateOnce.current = undefined
      setError(cause instanceof Error ? cause.message : '来源未能保存，请重新核对。')
      return false
    } finally { setGenerating(false) }
  }

  /** 生成前先保存当前接口的绑定，新确认门就绪后复用单接口生成。 */
  function generateRow(index: number, bindFirst: boolean, request: ContractGeneration = {}): void {
    const source = normalized[index]
    if (!source || locked || status[index]) return
    const name = items[index].name
    generateOnce.current = { name, source, request }
    if (!focus) setPanelOpen(false)
    if (bindFirst) void bind([name])
  }

  const groups = new Map<string, { ref: SourceChoice; names: Set<string> }>()
  refs.forEach((ref, i) => {
    // 清单编辑时来源仍按上次确认的顺序排列，新增或删除行后不能按旧下标汇总。
    if (editing) return
    if (!ref || status[i]) return
    // 编排只贡献实际引用的资源，与直接选用同一表或接口的记录合并。
    const selected: SourceChoice[] = ref.kind === 'external' ? [ref] : [
      ...(ref.tables || []).map((table): SourceChoice => ({ kind: 'table', tables: [table] })),
      ...(ref.operations || []).map((op): SourceChoice => ({ ...op, kind: 'external' }))
    ]
    for (const resource of selected) {
      const key = keyOf(resource)
      const group = groups.get(key) || { ref: resource, names: new Set<string>() }
      group.names.add(items[i].name)
      groups.set(key, group)
    }
  })
  const sourceSummary = <details className="pi-summary">
    <summary><RightOutlined className="pi-chevron" />
      {frontendOnly ? '来源汇总 · 外部 API' : '来源汇总'}
      <small>{loading ? '读取中…' : groups.size + ' 项'}</small>
    </summary>
    {!loading && !groups.size && <p>暂无已选资源。</p>}
    {Array.from(groups, ([key, { ref, names }]) => {
      const option = options.find(entry => keyOf(entry.ref) === key)
      return <div key={key} className="pi-resource-line"><Tag>{kinds[option?.runiu ? 'runiu' : ref.kind]}</Tag>
          <span>{option?.label || ref.tables?.[0]?.table || ref.operationId || '待选择资源'}</span>
          <span>{Array.from(names).join('、')}</span>
        </div>
    })}
  </details>
  /** 正式契约需显式进入编辑，已暂存的修订可直接继续处理。 */
  function configurationReadOnly(name: string): boolean {
    return contracting && Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name) &&
      editingContract !== name && !rows.get(name)?.entry?.revision &&
      sameSource(refs[activeIndex], inputs.sources?.[activeIndex]) && !verifiedDesigns[name]
  }

  /** 丢弃本次修订，恢复同名接口在各页面上的已确认来源。 */
  function cancelContractEdit(index: number): void {
    const { name } = items[index]
    if (locked || editorBusy || loading || configurationReadOnly(name)) return
    contracts.discardRevision(name, () => restoreContract(index))
  }

  /** 仅在后端撤销成功后恢复正式来源和原契约，其他接口的编辑保持不变。 */
  function restoreContract(index: number): void {
    const { name } = items[index]
    const original = inputs.sources?.[index] ?? null
    generateOnce.current = undefined
    contractFeedback.current.delete(name)
    manualSources?.delete(name)
    setVerifiedDesigns(current => Object.fromEntries(Object.entries(current).filter(([target]) => target !== name)))
    setRefs(current => current.map((ref, i) => items[i].name === name ? original : ref))
    setUsage(inputs.usage ?? '')
    setCancelledContractEdit(name)
    setEditingContract(current => current === name ? undefined : current)
    setPanelOpen(false)
  }

  /** 取消首次生成的澄清保留已选来源，修订中的问题则恢复提交前的正式版本。 */
  function cancelQuestion(index: number): void {
    const { name } = items[index]
    if (locked || editorBusy || loading) return
    const entry = entryFor(batch.batch, name)
    batch.cancelQuestion(name, () => {
      setPanelOpen(false)
      sourceAnswers.current.delete(name)
      contractFeedback.current.delete(name)
      if (entry?.revision) restoreContract(index)
    })
  }

  /** 目录和任务队列共用同一选择，返回步骤后可继续查看之前的接口。 */
  function selectContract(view: ContractView, showPanel = true): void {
    generateOnce.current = undefined
    setPanelOpen(!focus && showPanel && !!view.selected)
    if (focus) navigation?.open(view.selected)
    setContractView(view)
    onViewChange?.(view)
  }

  /** 跳到任务对应的接口，共用接口优先保留当前页面分组。 */
  function openTask(target: string, mode: 'detail' | 'progress' | 'background' = 'detail'): void {
    const item = items.find(row => row.name === target && row.pageId === contractView.selected?.pageId)
      ?? items.find(row => row.name === target)
    if (item) selectContract({ selected: { pageId: item.pageId, name: item.name } }, mode === 'detail')
    setTasksOpen(mode === 'progress')
  }

  /** 手动退出和任务启动后都清空勾选，包括本次无需匹配的接口。 */
  function exitBatchSelection(): void {
    contracts.toggle([...batchGeneration.candidates.values()], false)
    setBatchOpen(false)
  }

  return <section className={'planning-inventory ' + (editing ? 'pi-editor' : focus ? 'pi-choices' : 'pi-choices pi-table-view')}>
    {dialogOpen && <ContractRequirementPrompt split={!!contractActions} changes={requirementChanges} inputs={inputs}
      editor={revisionEditor} pending={!!runningContract || generating} disabled={busy || loading || !!sourcesOpen}
      failure={revisionError} onChange={text => {
        revisionEditor?.onChange(text)
        setRevisionEditor(current => current && { ...current, feedback: text })
      }}
      onRevise={busy ? undefined : onReviseRequirements} onClose={() => {
        setRequirementChanges([])
        setRevisionEditor(undefined)
        setRevisionError('')
      }} />}
    <div className="pi-tools">
      {!editing ? <strong className="pi-contract-title">{focus ? <><AppstoreOutlined />API 契约设计</> : <><span aria-hidden="true">{'{ }'}</span>API 契约清单</>}</strong>
        : <strong>{baseline ? '修订 API 契约清单' : '页面与应用 API'}</strong>}
      {baseline && <Tag role="status">{revision.running || generating ? '正在修订' : revision.failure ? '核对失败' : revision.waiting ? '等待核对' : '修订待确认'}</Tag>}
      {(editing || !total) && <span>{`${inputs.pages.length} 个页面 · ${total} 个接口`}</span>}
      {editing && !!items.length && <Button icon={<EditOutlined />} disabled={locked || !!missing}
        onClick={() => { setError(''); setFeedback('') }}>AI 修改清单</Button>}
      {!editing && <div className="pi-management">
        {(!focus || selecting || editingContract === active?.name) && <>
          {!frontendOnly && <Button type="text" icon={<DatabaseOutlined />} disabled={locked} title="管理数据库表"
            aria-label="管理数据库表" onClick={() => onOpenSources?.('table')}>数据库表</Button>}
          <Button type="text" icon={<ApiOutlined />} disabled={locked} title="管理与调试外部 API"
            aria-label="管理与调试外部 API" onClick={() => onOpenSources?.('external')}>外部 API</Button>
          {!frontendOnly && inputs.runiu && <Button type="text" icon={<ApiOutlined />} disabled={locked}
            aria-label="管理孺牛 API" onClick={() => onOpenSources?.('runiu')}>孺牛 API</Button>}
        </>}
        <Button type="text" disabled={locked} icon={<ReloadOutlined />} loading={loading}
          aria-label="刷新数据来源和契约进度" title="刷新数据来源和契约进度" onClick={() => {
          setReload(value => value + 1)
          matches.refresh()
          if (step === 4) contracts.refresh()
        }} />
        {!focus && total > 0 && <Button type="text" icon={<UnorderedListOutlined />}
          aria-expanded={batchOpen} disabled={locked || batchGeneration.preparing}
          onClick={() => batchOpen ? exitBatchSelection() : setBatchOpen(true)}>{batchOpen ? '退出批量' : '批量操作'}</Button>}
        <BatchTaskPanel sequence={sequence} sourcing={!sequence && showMatchQueue}
          controller={!sequence && showMatchQueue ? matches : contracts}
          rows={sequence ? new Map([...sourceRows, ...contractRows]) : showMatchQueue ? sourceRows : contractRows}
          confirmed={confirmed} open={tasksOpen}
          disabled={disabled || editorBusy || !!sourcesOpen || loading}
          onOpenChange={setTasksOpen} onPick={name => {
            // 任务问题继续在对话中处理，普通结果使用与接口名称相同的产物入口。
            const item = items.find(row => row.name === name)
            if (!navigation || !item || entryFor(contracts.batch, name)?.status === 'question' ||
              entryFor(matches.batch, name)?.status === 'question') return openTask(name)
            setTasksOpen(false)
            setPanelOpen(false)
            navigation.open({ name, pageId: item.pageId })
          }} />
      </div>}
      {!editing && <span className="pct-count" role="status" aria-label="契约完成进度">
        {confirmed.size} / {total} 已完成
      </span>}
    </div>
    {!editing && !focus && inputs.inventoryChanges && <InventoryResult changes={inputs.inventoryChanges} />}
    {!editing && (matches.error || contracts.error) && <Alert type="error" showIcon message={matches.error || contracts.error} />}
    {selecting && !loading && registration && registration !== 'REGISTERED' && (
      <Alert showIcon type="warning" message="模拟数据库绑定异常，请返回第一步核对技术配置。" />
    )}
    {frontendOnly && selecting && total > 0 && !loading && !error && !options.some(option => option.ref.kind === 'external') && (
      <Alert type="info" showIcon message="当前尚未配置外部 API，请先点击右上角「外部 API」添加接口。" />
    )}
    {contracting && !loading && status[activeIndex] && <Alert type="warning" message="当前来源失效，请在契约配置中更新数据来源。"
      action={<Button onClick={() => setReload(reload + 1)}>刷新</Button>} />}
    {error && feedback === undefined && <Alert type="error" message={error} />}
    {revision.running && <Alert type="info" showIcon message="正在根据最新需求修订 API 契约清单，保留未受影响的接口…" />}
    {revision.failure && <Alert type="error" showIcon message={revision.failure} action={<>
      <Button disabled={disabled} onClick={revision.retry}>重新核对</Button>
      <Button type="link" disabled={disabled} onClick={revision.editManually}>手动核对</Button>
    </>} />}
    {baseline && !revision.waiting && <>
      <Alert type="info" showIcon message="请确认本次清单修订。未变更或已满足新需求的接口将沿用已保存的契约。" />
      <InventoryChanges baseline={{ items: baseline.items, pages: [...baseline.pages, ...inputs.pages] }}
        changes={inventoryChanges(baseline.items, items)} />
    </>}
    {editing && !revision.waiting && !items.length && <div className="pi-start">
      <strong>生成页面接口清单</strong>
      <p>{review ? '核对后没有保留的接口。请确认本次无需应用 API，或手动补充接口。' : emptyResult
        ? (frontendOnly
          ? 'AI 未识别到需要调用的外部 API 接口。可补充说明后重新生成，或手动新增接口。'
          : 'AI 未识别到需要后端提供的接口。可补充说明后重新生成，或手动新增接口。')
        : 'AI 将根据已确认的需求和产品规划，分析首屏加载、查询及业务操作，合并可复用的接口。也可按页面手动新增。'}</p>
      <Input.TextArea aria-label="清单生成补充意见" disabled={locked || noApi} value={instruction} maxLength={4000} rows={2}
        placeholder="补充意见（选填），例如商品列表支持分类筛选，详情按商品编号查询。"
        onChange={e => setInstruction(e.target.value)} />
      <div className="pi-tools pi-generate">
        <Button type="primary" disabled={disabled || noApi} loading={generating} onClick={() => void suggest()}>
          {generating ? '正在分析页面与接口…' : baseline && !review ? 'AI 重新核对清单' : 'AI 生成接口清单'}
        </Button>
        <Checkbox disabled={locked} checked={noApi} onChange={e => setNoApi(e.target.checked)}>本次无需应用 API</Checkbox>
      </div>
    </div>}
    {editing && !!items.length && <p>点击名称或描述即可编辑。修改共用接口的描述会同步到其他页面，移除时只解除当前页面的引用。</p>}
    {!editing && (total > 0 || !focus) && <ContractList standalone={!!focus} sourcing={selecting} inputs={inputs} sources={refs} issues={status}
      catalog={options} databaseId={databaseId} frontendOnly={frontendOnly} loading={loading}
      disabled={disabled || batchGeneration.preparing || generating || navigationLocked || !!sourcesOpen || (selecting ? contracts.locked : matches.locked)} completed={confirmed} rows={rows} batch={batch}
      runningContract={runningContract} failedContracts={failedContracts}
      generationTargets={batchGeneration.generationTargets}
      activeGeneration={sequence && !sequence.paused ? sequence.order[sequence.index] : undefined}
      sourceRows={sourceRows} contractRows={contractRows} matches={matches} contracts={contracts}
      batchOptions={batchGeneration.candidates} onBatchRun={(mode, selected) => {
        if (batchGeneration.start(mode, selected)) exitBatchSelection()
      }}
      backgroundTarget={runningContract ?? generateOnce.current?.name} onCancelQuestion={cancelQuestion}
      panelOpen={panelOpen} onClosePanel={() => setPanelOpen(false)} panelBusy={generating || navigationLocked || disabled}
      onOpenArtifact={navigation?.open}
      onGenerate={generateRow} contractsEnabled={step === 4}
      canGenerate={!inputs.runiu || !!usage.trim()}
      configurationReadOnly={configurationReadOnly}
      view={focus ? { selected: focus } : contractView} onViewChange={selectContract} batchOpen={batchOpen} onBatchStart={target => { setBatchOpen(false); openTask(target, 'progress') }}
      onChoose={choose} summary={sourceSummary}
      renderEditor={(index, createTable, closeTable, sourceControls) => {
        const item = items[index]
        const row = rows.get(item.name)
        const readOnly = configurationReadOnly(item.name)
        // 首次选源只展示来源表单，已绑定接口换源时始终保留完整的契约编辑区。
        const sourceOnly = step === 3 || !inputs.sources?.[index]
        const rebinding = selecting && !sourceOnly
        const replacing = !sourceOnly && !selecting && Object.prototype.hasOwnProperty.call(inputs.contracts || {}, item.name) &&
          (!sameSource(refs[index], inputs.sources?.[index]) || !!verifiedDesigns[item.name])
        const inProgress = batch.target === item.name
        const queued = row?.entry?.status === 'queued' || row?.entry?.status === 'interrupted'
        const bindable = [...sourceRows.values()].filter(candidate => {
          const i = items.findIndex(item => item.name === candidate.target)
          return !status[i] && !Object.prototype.hasOwnProperty.call(inputs.contracts || {}, candidate.target) &&
            (step === 3 || !sameSource(inputs.sources?.[i], refs[i]) ||
            (inputs.runiu && usage.trim() !== inputs.usage))
        }).map(candidate => candidate.target)
        const unavailable = locked || loading || editorBusy || !!sourcesOpen || (inputs.runiu && !usage.trim())
        const question = selecting && !createTable && status[index] && row?.entry?.status === 'question' && row.entry.question
        const answerDraft = sourceAnswers.current.get(item.name)
        const clarification = question && row && <SourceQuestion key={JSON.stringify([item.name, question])}
          question={question} locked={locked || loading || editorBusy} pending={inProgress}
          initialAnswer={answerDraft && answerDraft.question === question ? answerDraft.answer : ''}
          onDraft={answer => sourceAnswers.current.set(item.name, { question, answer })}
          error={matches.recommendation?.name === item.name ? matches.recommendation.error : undefined}
          onAnswer={answer => matches.recommend(row, answer)} />
        // 右侧只展示问题和回答区，独立产物详情还可就地手动调整来源。
        if (!focus && clarification) return clarification
        return <>
          {clarification}
          {focus && clarification && <Button disabled={unavailable} onClick={() => cancelQuestion(index)}>取消澄清</Button>}
          {!focus && panelOpen && error && <Alert type="error" showIcon message={error} />}
          {!createTable && contracting && !replacing && inputs.runiu && usage.trim() !== inputs.usage &&
            <div className="pi-binding-actions">
              <Button disabled={unavailable} onClick={() => void bind([item.name])}>保存审批用途</Button>
            </div>}
          {!createTable && sourceOnly && <div className="pi-binding-actions">
            <Button type="primary" disabled={unavailable || !bindable.includes(item.name)}
              onClick={() => generateRow(index, true)}>生成契约</Button>
            {!focus && bindable.length > 1 && <Button disabled={unavailable}
              onClick={() => void bind(bindable)}>保存可用来源（{bindable.length}）</Button>}
          </div>}
          <InventoryDrawer
          onOpenRevision={editor => {
            setRevisionError('')
            setRevisionEditor(editor)
          }}
          onReviseRequirements={onReviseRequirements}
          verifiedDesign={replacing ? verifiedDesigns[item.name] : undefined}
          beforeReplace={replacing ? async () => {
            // 推荐仍需按当前版本校验，但正式绑定要等新契约通过核对后一起发布。
            const approvals = sourceApprovals(matches.batch, [item.name], [normalized[index]])
            if (!approvals.length) return
            const result = await requestTechnicalConfiguration(context, { action: 'confirmSources', approvals })
            if (!result.batch) throw new Error('来源核对结果缺失，请刷新进度。')
            matches.accept(result.batch, [])
          } : undefined}
          autoSaving={runningContract === item.name || contracts.generated.has(item.name)}
          saveFailed={contracts.saveRetries.has(item.name)}
          embeddedConversation={!focus}
          autoOpenQuestion={!!generatedQuestionId && generatedQuestionId === row?.entry?.questionId}
          onCancelQuestion={() => cancelQuestion(index)}
          onContractResult={result => {
            const entry = entryFor(result, item.name)
            if (entry?.status === 'question') setRevisionEditor(undefined)
            if (focus) {
              setGeneratedQuestionId(entry?.status === 'question' ? entry.questionId : undefined)
              return
            }
            // 本次生成需要用户回答时，定位到原页面并展开右侧对话，包括普通澄清和冲突。
            if (entry?.status === 'question') {
              setTasksOpen(false)
              selectContract({ selected: { pageId: item.pageId, name: item.name } })
            } else if (entry?.status === 'ready') {
              setPanelOpen(false)
            }
          }}
          contractActions={contractActions}
          takeGeneration={() => {
            const intent = generateOnce.current
            if (!intent || intent.name !== item.name || !contracting || !contracts.batch) return undefined
            generateOnce.current = undefined
            return !status[index] && sameSource(intent.source, inputs.sources?.[index]) &&
              sameSource(intent.source, refs[index]) && row?.selectable === 'generate' ? intent.request : undefined
          }}
          sourceOnly={sourceOnly} sourceBatch={matches} sourceRow={sourceRows.get(item.name)}
          onBindSource={readOnly ? undefined : source => choose(index, source)}
          onRebind={rebinding ? request => generateRow(index, true, {
            ...request, previous: request.previous ?? entryFor(contracts.batch, item.name)?.contract?.group
          }) : undefined}
          generationBlocked={!!status[index] || !!(inputs.runiu && !usage.trim())}
          initialFeedback={contractFeedback.current.get(item.name)}
          takeRevisionFeedback={focus?.name === item.name && takeRevisionFeedback
            ? () => takeRevisionFeedback(workflow.threadId, gateId, item.name) : undefined}
          onFeedbackChange={text => {
            if (text) contractFeedback.current.set(item.name, text)
            else contractFeedback.current.delete(item.name)
          }}
          key={JSON.stringify([item.name, refs[index]?.kind, createTable, replacing, cancelledContractEdit === item.name, row?.entry?.status, row?.entry?.matchId, row?.entry?.draftId,
            row?.entry?.review?.id, !!(contracting && row?.changed), readOnly])}
          createTable={createTable} sourceControls={sourceControls} catalog={options} catalogLoading={loading}
          inputs={inputs} item={item} source={(readOnly ? inputs.sources?.[index] : refs[index]) ?? null} frontendOnly={frontendOnly}
          configurationReadOnly={readOnly} onEditConfiguration={() => {
            setCancelledContractEdit(undefined)
            setEditingContract(item.name)
          }}
          startOnConfiguration={rebinding || (readOnly ? cancelledContractEdit === item.name
            : editingContract === item.name && !row?.entry?.revision)}
          onCancelConfiguration={!readOnly && (rebinding || Object.prototype.hasOwnProperty.call(inputs.contracts || {}, item.name))
            ? () => cancelContractEdit(index) : undefined}
          disabled={busy || (dialogOpen && generateOnce.current?.name !== item.name) || !!sourcesOpen || loading}
          onBusyChange={setEditorBusy} onGenerationChange={(name, state, message) => {
            updateGeneration(name, state)
            setRevisionError(message ?? '')
          }}
          batch={contracts} row={row} issue={status[index]} usage={usage}
          taskAction={(inProgress || queued) && <Button type="primary" onClick={() => setTasksOpen(true)}>
            {inProgress ? '查看任务进度' : '查看任务队列'}
          </Button> || undefined}
          saved={sourceOnly ? undefined : inputs.contracts?.[item.name]}
          onUseTables={(selected, design) => {
            choose(index, selected)
            if (design) setVerifiedDesigns(current => ({ ...current, [item.name]: design }))
            closeTable()
            setReload(value => value + 1)
          }}
          context={context} onClose={() => {
            closeTable()
            if (createTable) setReload(value => value + 1)
          }}
          onConfirmContract={value => submitContracts(value, [item.name])} /></>
      }} />}
    {editing && inputs.pages.map(page => {
      const pageItems = items.filter(item => item.pageId === page.pageId)
      const count = pageItems.length
      return <details key={page.pageId} className="pi-page" open>
      <summary>
        <RightOutlined className="pi-chevron" /><FileTextOutlined className="pi-page-icon" />
        <strong>{page.name}</strong><small title={page.path}>{page.path}</small>
        <span className="pi-count">{count} 个接口</span>
      </summary>
      {count > 0 && <div className="pi-columns" aria-hidden="true">
        <span>接口名称</span><span>功能描述</span><span>操作</span>
      </div>}
      {items.map((item, i) => {
        if (item.pageId !== page.pageId) return null
        const shared = !!item.name.trim() && items.some(row => row.pageId !== page.pageId && row.name === item.name)
        /** 修改用途同步同名接口，名称和页面引用允许逐行拆分。 */
        const update = (patch: Partial<ApiItem>): void => setItems(items.map((r, j) =>
          i === j || (shared && patch.purpose !== undefined && r.name === item.name) ? { ...r, ...patch } : r))
        return <div key={i} className="pi-row">
          <div className="pi-api-identity">
            <Input aria-label="接口名称" placeholder="接口名称" maxLength={128} disabled={locked} value={item.name}
              onChange={e => update({ name: e.target.value })} />
            {(inputs.loginEnabled || item.requiresLogin) && <Select size="small" aria-label={item.name + '访问要求'}
              placeholder="确认访问要求" disabled={locked} value={item.requiresLogin == null ? undefined : item.requiresLogin ? 'login' : 'public'}
              options={[{ value: 'public', label: '公开访问' }, { value: 'login', label: '登录后访问', disabled: !inputs.loginEnabled }]}
              onChange={value => setItems(items.map(row => row.name === item.name ? { ...row, requiresLogin: value === 'login' } : row))} />}
          </div>
          <PurposeEditor disabled={locked} value={item.purpose} onChange={purpose => update({ purpose })} />
          <Button type="text" className="pi-remove" icon={<DeleteOutlined />}
            title={shared ? '解除当前页面引用，其他页面继续使用' : '删除接口'}
            aria-label={(shared ? '解除引用 ' : '删除接口 ') + item.name} disabled={locked} onClick={() => setItems(items.filter((_, j) => i !== j))} />
          {status[i] && <span role="status">{status[i]}</span>}
        </div>
      })}
      <Button type="link" icon={<PlusOutlined />} disabled={locked || noApi || items.length >= 160}
        onClick={() => {
          setError('')
          setEmptyResult(false)
          setItems([...items, { pageId: page.pageId, name: '', purpose: '' }])
        }}>新增接口</Button>
    </details>
    })}
    {!editing && <>
      {inputs.runiu && <label className="pi-usage">孺牛审批用途（必填）
        <Input disabled={locked || (!selecting && editingContract !== active?.name)} placeholder="请填写审批的使用位置和用途"
          maxLength={1000} value={usage} onChange={e => setUsage(e.target.value)} />
      </label>}
      {!items.length && <p>本次未声明应用 API。</p>}
    </>}
    <Modal open={feedback !== undefined} title="AI 修改清单" onCancel={() => {
      if (!generating) { setFeedback(undefined); setError('') }
    }}
      confirmLoading={generating} okText="生成建议" onOk={() => void suggest()}>
      <Input.TextArea value={feedback} maxLength={4000} rows={4} placeholder="留空按已确认需求整理，或填写修改意见"
        onChange={e => setFeedback(e.target.value)} />
      {error && <Alert type="error" message={error} />}
    </Modal>
  </section>
}

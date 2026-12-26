import { useEffect, useMemo, useRef, useState, type ReactElement } from 'react'
import { Alert, Button, Checkbox, Input, Modal, Select, Tag } from 'antd'
import { ApiOutlined, DatabaseOutlined, DeleteOutlined, EditOutlined, FileTextOutlined, PlusOutlined, ReloadOutlined, RightOutlined, AppstoreOutlined } from '@ant-design/icons'
import { requestTechnicalConfiguration, type ApiItem, type PlanningInputs, type SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import type { WorkflowRunPayload } from '../../../../typings'
import { hasRules } from './CompositionRules'
import { TableReview } from './TableReview'
import { ContractList } from './ContractList'
import { BatchTaskPanel } from './BatchTaskPanel'
import { batchRows, DEFAULT_CONTRACT_VIEW, entryFor, needsMatch, type BatchRow, type ContractView } from './planningBatch'
import { usePlanningBatch } from './usePlanningBatch'
import { InventoryDrawer } from './InventoryDrawer'
import type { VerifiedTableDesign } from './ContractDrawer'
import { compositionLabels, type CatalogEntry as Resource } from './CompositionResources'
import { kinds, PurposeEditor } from './InventoryFields'
import { confirmedSource, keyOf, resources, sameResources, sameSource, sourceStatus } from './planningSources'
import './PlanningInventory.less'

export { sourceStatus } from './planningSources'

export type StepValue = { gateId: string; step: number; value?: Record<string, unknown>; processing?: boolean }
export type LocalDraft = { items?: ApiItem[]; instruction?: string; noApi?: boolean; usage?: string; designs?: Record<string, VerifiedTableDesign> }
type Props = {
  autoGenerate?: boolean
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
  initialView?: ContractView
  onViewChange?: (next: ContractView) => void
  sourcesOpen?: boolean
  onOpenSources?: (type: 'table' | 'external' | 'runiu') => void
  onConfirmContract: (value: Record<string, unknown>) => Promise<void>
  onChange: (value: StepValue) => void
}


/** 以当前确认门为编辑边界。下一步只采用服务端确认的清单。 */
export default function PlanningInventory({ autoGenerate, step, inputs, localDraft, applicationId, workspaceRoot, frontendOnly = false, workflow, gateId,
  disabled, sourcesOpen, onOpenSources, onConfirmContract, onChange, manualSources, initialView, onViewChange }: Props): ReactElement {
  const [navigationLocked, setEditorBusy] = useState(false)
  const [runningContract, setRunningContract] = useState<string>()
  const [failedContracts, setFailedContracts] = useState(() => new Set<string>())
  const editorBusy = navigationLocked || !!runningContract

  /** 同名接口共享生成状态，切换目录不改变任务归属。 */
  function updateGeneration(name: string, status: 'running' | 'failed' | 'done'): void {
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
  const [tasksOpen, setTasksOpen] = useState(false)
  const [verifiedDesigns, setVerifiedDesigns] = useState<Record<string, VerifiedTableDesign>>(step === 3 ? localDraft?.designs ?? {} : {})
  const [items, setItems] = useState(step === 2 ? localDraft?.items ?? inputs.items : inputs.items)
  const [selectedRefs, setRefs] = useState<(SourceChoice | null)[]>(() =>
    items.map(({ name }, i) => {
      const saved = (step === 3 && manualSources?.get(name)) || inputs.sources?.[i] || null
      if (frontendOnly && step === 3) {
        return saved?.kind === 'external' ? saved : { kind: 'external' }
      }
      return saved
    })
  )
  const [usage, setUsage] = useState((step === 3 ? localDraft?.usage : undefined) ?? inputs.usage ?? '')
  const [feedback, setFeedback] = useState<string>()
  const [instruction, setInstruction] = useState(localDraft?.instruction ?? '')
  const [noApi, setNoApi] = useState(localDraft?.noApi ?? false)
  // 跨步骤保留本地输入，未确认的清单不可传给契约或规划。
  useEffect(() => {
    if (!localDraft) return
    if (step === 2) Object.assign(localDraft, { items, instruction, noApi })
    if (step === 3) Object.assign(localDraft, { usage, designs: verifiedDesigns })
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
  const selecting = step === 3
  const contracting = step === 4
  const needCatalog = selecting || (step === 4 && refs.some(ref =>
    ref?.kind === 'external' || ref?.kind === 'table' || ref?.tables?.length || ref?.operations?.length))
  const [loading, setLoading] = useState(needCatalog && !!items.length)
  const context = { applicationId, workflow, workspaceRoot }
  const batch = usePlanningBatch(context, !editing && !!items.length, (snapshot, names, initial) => {
    // 生成阶段始终使用已确认来源，不能用旧批次覆盖新绑定。
    if (!selecting) return
    // 恢复或更新当前批次涉及的行，其余接口保留用户尚未提交的选择。
    const affected = new Set(names.filter(name => entryFor(snapshot, name)?.status === 'matched' &&
      (!initial || !manualSources?.has(name))))
    setFailedContracts(previous => new Set([...previous].filter(name => !affected.has(name))))
    // 改用其他资源后，旧表方案不能再随新的来源提交。
    const replaced = items.filter(({ name }, i) => affected.has(name) &&
      !sameResources(refs[i], entryFor(snapshot, name)?.source)).map(item => item.name)
    if (replaced.length) setVerifiedDesigns(current =>
      Object.fromEntries(Object.entries(current).filter(([name]) => !replaced.includes(name))))
    for (const name of affected) manualSources?.delete(name)
    setRefs(current => items.map(({ name }, i) => {
      const selected = entryFor(snapshot, name)?.source
      if (!affected.has(name) || !selected || (initial && !entryFor(snapshot, name)?.matchId && current[i] && !needsMatch(current[i]))) return current[i]
      return frontendOnly && selected.kind !== 'external' ? current[i] : selected
    }))
  }, selections => submitContracts({ selections, usage }, selections.map(row => row.target)), selecting ? 'match' : 'generate')

  /** 工作流成功后只清理本次提交的接口，失败时保留编辑内容和勾选。 */
  async function submitContracts(value: Record<string, unknown>, targets: string[]): Promise<void> {
    await onConfirmContract(value)
    const names = new Set(targets)
    const discarded = 'discardContract' in value
    batch.settleContracts(names, discarded)
    for (const name of names) manualSources?.delete(name)
    setEditingContract(name => name && names.has(name) ? undefined : name)
    setCancelledContractEdit(name => name && names.has(name) ? undefined : name)
    setFailedContracts(current => new Set([...current].filter(name => !names.has(name))))
    setVerifiedDesigns(current => Object.fromEntries(Object.entries(current).filter(([name]) => !names.has(name))))
    // 确认采用所选草稿的来源，放弃恢复已确认来源；同名接口在各页面同步更新。
    setRefs(current => current.map((ref, i) => {
      const name = items[i].name
      if (!names.has(name)) return ref
      return discarded ? inputs.sources?.[i] ?? null : entryFor(batch.batch, name)?.source ?? ref
    }))
  }
  const locked = disabled || generating || batch.locked || !!runningContract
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
    const row = rows.get(items[index].name)
    const name = items[index].name
    setFailedContracts(previous => new Set([...previous].filter(target => target !== name)))
    if (!sameResources(refs[index], ref) && Object.prototype.hasOwnProperty.call(verifiedDesigns, name)) {
      setVerifiedDesigns(current => Object.fromEntries(Object.entries(current).filter(([target]) => target !== name)))
    }
    if (row) batch.toggle([row], false)
    const original = row?.entry?.source ?? inputs.sources?.[index]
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
        { action: 'inventory', items, feedback: feedback ?? instruction })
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
      (refs[i]?.kind === 'table' && !refs[i]?.tables?.length ? '请选择具体数据表'
        : refs[i]?.kind === 'compose' && !hasRules(refs[i]?.rules || '') ? '请填写编排规则' : ''))
  const missing = status.filter(Boolean).length
  const rows = editing ? new Map<string, BatchRow>() : batchRows(items, refs, selecting ? {} : inputs.contracts, status, batch.batch, selecting)
  // 变更来源后必须重新生成，按接口名称去重统计跨页确认结果。
  const confirmed = new Set(items.filter((item, i) => !status[i] && (selecting ? rows.get(item.name)?.selectable !== 'approve' : (
    Object.prototype.hasOwnProperty.call(inputs.contracts || {}, item.name) && !entryFor(batch.batch, item.name)?.revision &&
    sameSource(refs[i], inputs.sources?.[i])))).map(item => item.name))
  const total = new Set(items.map(item => item.name.trim()).filter(Boolean)).size
  const started = useRef(false)
  // 等待目录和服务端队列同时就绪。已有草稿、失败和中断项保留给用户处理。
  useEffect(() => {
    if (!autoGenerate || started.current || !contracting || disabled || loading || missing || error ||
        !batch.batch || batch.locked || editorBusy || sourcesOpen) return
    started.current = true
    const pending = [...rows.values()].filter(row => row.selectable === 'generate')
    if (pending.length && !batch.remaining.length) {
      batch.run('generate', pending)
    }
  }, [autoGenerate, contracting, disabled, loading, missing, error, batch, rows, editorBusy, sourcesOpen])
  const invalid = (!editing && confirmed.size !== total) || batch.locked || editorBusy || !!missing ||
    generating || loading || sourcesOpen || !!(selecting && inputs.runiu && !usage.trim()) ||
    (editing && !items.length && !noApi)
  useEffect(() => {
    onChange({ gateId, step, processing: generating || editorBusy || !!batch.work || !!batch.running,
      value: invalid ? undefined : editing ? { items } : selecting ? {
        sources: normalized, usage, ...(Object.keys(verifiedDesigns).length > 0 && { tableDesigns: verifiedDesigns })
      } : {} })
  }, [gateId, step, items, refs, editing, selecting, usage, invalid, verifiedDesigns, generating, editorBusy, onChange, batch.work, batch.running])

  const groups = new Map<string, { ref: SourceChoice; names: Set<string> }>()
  refs.forEach((ref, i) => {
    // 清单编辑时来源仍按上次确认的顺序排列，新增或删除行后不能按旧下标汇总。
    if (editing) return
    if (!ref || status[i] || (selecting && !confirmed.has(items[i].name))) return
    const selected: SourceChoice[] = ref.kind === 'table'
      ? (ref.tables || []).map(table => ({ kind: 'table', tables: [table] })) : [ref]
    for (const resource of selected) {
      const key = resource.kind === 'compose' ? 'compose:' + items[i].name : keyOf(resource)
      const group = groups.get(key) || { ref: resource, names: new Set<string>() }
      group.names.add(items[i].name)
      groups.set(key, group)
    }
  })
  const sourceSummary = <details className="pi-summary" open={step === 4}>
    <summary><RightOutlined className="pi-chevron" />
      {frontendOnly ? '来源汇总 · 外部 API' : '来源汇总'}
      <small>{loading ? '读取中…' : groups.size + ' 项'}</small>
    </summary>
    {!loading && !groups.size && <p>暂无已选资源。</p>}
    {Array.from(groups, ([key, { ref, names }]) => {
      const option = options.find(entry => keyOf(entry.ref) === key)
      return ref.kind === 'compose' && ref.rules ? <details key={key}>
          <summary><Tag>业务编排</Tag>{Array.from(names).join('、')}</summary>
          {compositionLabels(ref, options).map((label, i) => <Tag key={i}>{label}</Tag>)}
          <pre>{ref.rules}</pre>
        </details>
      : <div key={key} className="pi-resource-line"><Tag>{kinds[option?.runiu ? 'runiu' : ref.kind]}</Tag>
          <span>{option?.label || ref.table || ref.operationId || '待填写规则'}</span>
          <span>{Array.from(names).join('、')}</span>
        </div>
    })}
  </details>
  /** 正式契约需显式进入编辑，已暂存的修订可直接继续处理。 */
  function configurationReadOnly(name: string): boolean {
    return contracting && Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name) &&
      editingContract !== name && !rows.get(name)?.entry?.revision
  }

  /** 丢弃本次修订，恢复同名接口在各页面上的已确认来源。 */
  function cancelContractEdit(index: number): void {
    const { name } = items[index]
    const original = inputs.sources?.[index] ?? null
    const row = rows.get(name)
    /** 有工作区修订时，先等服务端删除草稿，再恢复本地只读配置。 */
    function restore(): void {
      manualSources?.delete(name)
      setVerifiedDesigns(current => Object.fromEntries(Object.entries(current).filter(([target]) => target !== name)))
      setRefs(current => current.map((ref, i) => items[i].name === name ? original : ref))
      setCancelledContractEdit(name)
      setEditingContract(current => current === name ? undefined : current)
    }
    if (locked || editorBusy || loading || configurationReadOnly(name)) return
    if (row?.entry?.revision) batch.discardRevision(row, restore)
    else restore()
  }

  /** 目录和任务队列共用同一选择，返回步骤后可继续查看之前的接口。 */
  function selectContract(view: ContractView): void {
    setContractView(view)
    onViewChange?.(view)
  }

  /** 跳到任务对应的接口，共用接口优先保留当前页面分组。 */
  function openTask(target: string, keepOpen = false): void {
    const item = items.find(row => row.name === target && row.pageId === contractView.selected?.pageId)
      ?? items.find(row => row.name === target)
    if (item) selectContract({ selected: { pageId: item.pageId, name: item.name } })
    setTasksOpen(keepOpen)
  }

  return <section className={'planning-inventory ' + (editing ? 'pi-editor' : 'pi-choices')}>
    <div className="pi-tools">
      {!editing ? <strong className="pi-contract-title"><AppstoreOutlined />{selecting ? '数据来源' : 'API 契约'}</strong>
        : <strong>页面与应用 API</strong>}
      {(editing || !total) && <span>{`${inputs.pages.length} 个页面 · ${total} 个接口`}</span>}
      {editing && !!items.length && <Button icon={<EditOutlined />} disabled={locked || !!missing}
        onClick={() => { setError(''); setFeedback('') }}>AI 修改清单</Button>}
      {!editing && total > 0 && <div className="pi-progress" data-complete={!loading && confirmed.size === total || undefined}>
        <progress aria-label={selecting ? '来源绑定进度' : '契约确认进度'} max={total} value={loading ? undefined : confirmed.size} />
        <span role="status">{loading ? '读取来源中…' : `${selecting ? '已绑定' : '已确认'} ${confirmed.size} / ${total}`}</span>
      </div>}
      {!editing && <div className="pi-management">
        {selecting && <>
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
          batch.refresh()
        }} />
        <BatchTaskPanel sourcing={selecting} controller={batch} rows={rows} confirmed={confirmed} open={tasksOpen}
          disabled={disabled || editorBusy || !!sourcesOpen || loading}
          onOpenChange={setTasksOpen} onPick={openTask} />
      </div>}
    </div>
    {selecting && batch.error && <Alert type="error" showIcon message={batch.error} />}
    {selecting && !loading && registration && registration !== 'REGISTERED' && (
      <Alert showIcon type="warning" message="模拟数据库绑定异常，请返回第一步核对技术配置。" />
    )}
    {frontendOnly && selecting && total > 0 && !loading && !error && !options.some(option => option.ref.kind === 'external') && (
      <Alert type="info" showIcon message="当前尚未配置外部 API，请先点击右上角「外部 API」添加接口。" />
    )}
    {step === 4 && !loading && missing > 0 && <Alert type="warning" message="存在失效的数据来源，请返回「数据来源」重新选择。"
      action={<Button onClick={() => setReload(reload + 1)}>刷新</Button>} />}
    {error && feedback === undefined && <Alert type="error" message={error} />}
    {editing && !items.length && <div className="pi-start">
      <strong>生成页面接口清单</strong>
      <p>{emptyResult
        ? (frontendOnly
          ? 'AI 未识别到需要调用的外部 API 接口。可补充说明后重新生成，或手动新增接口。'
          : 'AI 未识别到需要后端提供的接口。可补充说明后重新生成，或手动新增接口。')
        : 'AI 将根据已确认的需求和产品规划，分析首屏加载、查询及业务操作，合并可复用的接口。也可按页面手动新增。'}</p>
      <Input.TextArea aria-label="清单生成补充意见" disabled={locked || noApi} value={instruction} maxLength={4000} rows={2}
        placeholder="补充意见（选填），例如商品列表支持分类筛选，详情按商品编号查询。"
        onChange={e => setInstruction(e.target.value)} />
      <div className="pi-tools pi-generate">
        <Button type="primary" disabled={disabled || noApi} loading={generating} onClick={() => void suggest()}>
          {generating ? '正在分析页面与接口…' : 'AI 生成接口清单'}
        </Button>
        <Checkbox disabled={locked} checked={noApi} onChange={e => setNoApi(e.target.checked)}>本次无需应用 API</Checkbox>
      </div>
    </div>}
    {editing && !!items.length && <p>点击名称或描述即可编辑。跨页共用的接口需保持名称和描述一致。</p>}
    {!editing && total > 0 && <ContractList sourcing={selecting} inputs={inputs} sources={refs} issues={status}
      catalog={options} databaseId={databaseId} frontendOnly={frontendOnly} loading={loading}
      disabled={disabled || navigationLocked || !!sourcesOpen} confirmed={confirmed} rows={rows} batch={batch}
      runningContract={runningContract} failedContracts={failedContracts}
      configurationReadOnly={configurationReadOnly}
      view={contractView} onViewChange={selectContract} onBatchStart={target => openTask(target, true)}
      onChoose={choose} summary={sourceSummary}
      renderEditor={(index, createTable, closeTable, sourceControls) => {
        const item = items[index]
        const row = rows.get(item.name)
        const readOnly = configurationReadOnly(item.name)
        const inProgress = batch.target === item.name
        const queued = row?.entry?.status === 'queued' || row?.entry?.status === 'interrupted'
        return <InventoryDrawer
          onBindSource={selecting ? source => choose(index, source) : undefined}
          key={JSON.stringify([item.name, selecting ? refs[index]?.kind : refs[index], createTable, row?.entry?.status, row?.entry?.matchId, row?.entry?.draftId,
            row?.entry?.review?.id, contracting && row?.changed, readOnly])}
          createTable={createTable} sourceControls={sourceControls} catalog={options} catalogLoading={loading}
          inputs={inputs} item={item} source={(readOnly ? inputs.sources?.[index] : refs[index]) ?? null} frontendOnly={frontendOnly}
          configurationReadOnly={readOnly} onEditConfiguration={() => {
            setCancelledContractEdit(undefined)
            setEditingContract(item.name)
          }}
          startOnConfiguration={readOnly ? cancelledContractEdit === item.name
            : editingContract === item.name && !row?.entry?.revision}
          onCancelConfiguration={contracting && !readOnly && Object.prototype.hasOwnProperty.call(inputs.contracts || {}, item.name)
            ? () => cancelContractEdit(index) : undefined}
          disabled={disabled || batch.locked || !!sourcesOpen || loading || !!runningContract}
          onBusyChange={setEditorBusy} onGenerationChange={updateGeneration}
          batch={batch} row={row} issue={status[index]} usage={usage}
          taskAction={(inProgress || queued) && <Button type="primary" onClick={() => setTasksOpen(true)}>
            {inProgress ? '查看任务进度' : '查看任务队列'}
          </Button> || undefined}
          saved={contracting && (readOnly || sameSource(refs[index], inputs.sources?.[index])) ? inputs.contracts?.[item.name] : undefined}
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
          onConfirmContract={value => submitContracts(value, [item.name])} />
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
        /** 按行更新当前接口，不改变清单顺序。 */
        const update = (patch: Partial<ApiItem>): void => setItems(items.map((r, j) => i === j ? { ...r, ...patch } : r))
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
          <Button type="text" className="pi-remove" icon={<DeleteOutlined />} title="删除接口"
            aria-label={`删除接口 ${item.name}`} disabled={locked} onClick={() => setItems(items.filter((_, j) => i !== j))} />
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
      {!!inputs.tablePlans?.length && <TableReview plans={inputs.tablePlans} inputs={inputs}
        context={selecting ? { applicationId, workflow, workspaceRoot } : undefined} />}
      {inputs.runiu && <label className="pi-usage">孺牛审批用途（必填）
        <Input disabled={locked || !selecting} placeholder="请填写审批的使用位置和用途"
          maxLength={1000} value={usage} onChange={e => setUsage(e.target.value)} />
      </label>}
      {contracting && confirmed.size === total && <>
        <p>{frontendOnly ? '汇总已确认的接口清单、页面绑定和外部 API 契约。' : '汇总已确认的接口契约、页面绑定和数据来源。'}</p>
        <h3>页面与接口</h3>
        {inputs.pages.map(page => {
          const pageItems = items.filter(item => item.pageId === page.pageId)
          return <details className="pi-page" key={page.pageId} open={!!pageItems.length}>
            <summary>
              <RightOutlined className="pi-chevron" /><FileTextOutlined className="pi-page-icon" />
              <strong>{page.name}</strong><small title={page.path}>{page.path}</small>
              <span className="pi-count">{pageItems.length} 个接口</span>
            </summary>
            {!pageItems.length && <p>此页面无需调用接口。</p>}
            {pageItems.map(item => <div className="pi-route" key={item.name}>
              <strong>{item.name}</strong><code>{['method', 'path'].map(key =>
                inputs.contracts?.[item.name]?.group.endpoints[0]?.[key]).join(' ')}</code>
            </div>)}
          </details>
        })}
      </>}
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

import { useEffect, useMemo, useRef, useState, type ReactElement } from 'react'
import { Alert, Button, Checkbox, Input, Modal, Select, Tag } from 'antd'
import { DeleteOutlined, EditOutlined, FileTextOutlined, PlusOutlined, ReloadOutlined, RightOutlined } from '@ant-design/icons'
import { requestDataSources, requestSelectedTables } from '../../../../service/dataSources'
import { requestTechnicalConfiguration, type ApiItem, type PlanningInputs, type SourceChoice, type TableRef } from '../../../../service/technicalPlanningConfiguration'
import type { WorkflowRunPayload } from '../../../../typings'
import { TableReview } from './TableReview'
import ContractDrawer from './ContractDrawer'
import { compositionLabels, selectionKey } from './CompositionResources'
import './PlanningInventory.less'

type Resource = { ref: SourceChoice; label: string }
export type StepValue = { gateId: string; value?: Record<string, unknown> }
type Props = {
  applicationId: string
  workflow: WorkflowRunPayload
  workspaceRoot: string
  /** 纯前端模式：仅保留外部 API 来源并隐藏数据库表管理与数据库汇总文案。 */
  frontendOnly?: boolean
  gateId: string
  step: number
  inputs: PlanningInputs
  disabled: boolean
  sourcesOpen?: boolean
  onOpenSources?: (type: 'table' | 'external') => void
  onConfirmContract: (value: Record<string, unknown>) => Promise<void>
  onChange: (value: StepValue) => void
}

const kinds = { table: '数据库', external: '外部 API', compose: '业务编排' }

/** 数据库表使用连接与表名共同定位。 */
function tableKey(table: TableRef): string {
  return JSON.stringify([table.sourceId, table.table])
}

/** 用实际来源比较已确认状态，目录刷新和多选顺序不改变契约。 */
function sameSource(a?: SourceChoice | null, b?: SourceChoice | null): boolean {
  if (!a || !b || a.kind !== b.kind) return false
  if (a.kind === 'compose') return !!a.rules && a.rules === b.rules && selectionKey(a) === selectionKey(b)
  if (a.kind !== 'table') return keyOf(a) === keyOf(b)
  return JSON.stringify(a.tables?.map(tableKey).sort()) === JSON.stringify(b.tables?.map(tableKey).sort())
}

/** 仅对单个目录资源生成标识，多表选择先按表拆分。 */
function keyOf(ref?: SourceChoice | null): string {
  if (ref?.kind === 'table' && ref.tables?.length === 1) return tableKey(ref.tables[0])
  return JSON.stringify([ref?.kind, ref?.sourceId || '', ref?.directoryId || '', ref?.operationId || '', ref?.table || ''])
}

/** 已选择具体表时仅保存对应表引用。 */
function confirmedSource(ref: SourceChoice | null): SourceChoice | null {
  return ref?.kind === 'table' && ref.tables?.length ? { kind: 'table', tables: ref.tables } : ref
}

/** 读取数据库目录，纯前端工程只展示已绑定接口域的外部 API。 */
async function resources(workspace: string, builtin: boolean, context: Parameters<typeof requestTechnicalConfiguration>[0], backendSourceId?: string): Promise<{ options: Resource[]; registration?: string }> {
  const catalog = await requestDataSources(workspace)
  const options: Resource[] = []
  let registration: string | undefined
  const hasExternalDatabase = catalog.sources.some(s => s.type === 'database' && s.mode !== 'builtin')
  const tables = builtin || !hasExternalDatabase ? [] : await requestSelectedTables(workspace)
  if (builtin) {
    const sourceId = 'application-database'
    const result = await requestTechnicalConfiguration(context, { action: 'inspectTables', source: { kind: 'table', sourceId } })
    registration = result.registration
    if (registration === 'REGISTERED') {
      options.push({ ref: { kind: 'table', sourceId }, label: '平台内置数据库' })
      for (const table of result.availableTables || []) {
        options.push({ ref: { kind: 'table', tables: [{ sourceId, table }] }, label: table })
      }
    }
  }
  for (const source of catalog.sources) {
    if (source.type === 'database') {
      if (builtin || source.mode === 'builtin') continue
      options.push({ ref: { kind: 'table', sourceId: source.id }, label: source.name })
      const available = new Set(tables.filter(t => t.sourceId === source.id).map(t => t.table))
      for (const table of available) {
        options.push({ ref: { kind: 'table', tables: [{ sourceId: source.id, table }] }, label: table })
      }
    } else {
      if (backendSourceId && source.id !== backendSourceId) continue
      for (const dir of source.directories) for (const op of dir.operations) {
        options.push({ ref: { kind: 'external', sourceId: source.id, directoryId: dir.id, operationId: op.id },
          label: [source.name, dir.name, op.name, op.method + ' ' + op.path].join(' / ') })
      }
    }
  }
  return { options, registration }
}

/** 依据清单、当前目录及纯前端模式约束计算行状态，保留失效项以提示重新选择。 */
export function sourceStatus(ref: SourceChoice | null, options: Resource[], frontendOnly = false): string {
  if (!ref) return '待选择'
  if (frontendOnly && ref.kind !== 'external') return '纯前端仅支持外部 API'
  if (ref.kind === 'table') {
    const sid = ref.sourceId || ref.tables?.[0]?.sourceId
    if (!sid || !options.some(o => o.ref.kind === 'table' && o.ref.sourceId === sid)) return '请配置数据源'
    if (!ref.tables?.length) return ''
    return ref.tables.every(t => options.some(o => keyOf(o.ref) === tableKey(t))) ? '' : '存在失效表'
  }
  if (ref.kind === 'compose') return ''
  return options.some(item => keyOf(item.ref) === keyOf(ref)) ? '' : '请选择有效资源'
}

/** 以当前确认门为编辑边界。下一步只采用服务端确认的清单。 */
export default function PlanningInventory({ step, inputs, applicationId, workspaceRoot, frontendOnly = false, workflow, gateId,
  disabled, sourcesOpen, onOpenSources, onConfirmContract, onChange }: Props): ReactElement {
  const [drawer, setDrawer] = useState<{ index: number; createTable: boolean }>()
  const active = drawer?.index
  const [items, setItems] = useState(inputs.items)
  const [selectedRefs, setRefs] = useState<(SourceChoice | null)[]>(() =>
    items.map((_, i) => {
      const saved = inputs.sources?.[i] || null
      if (frontendOnly && step === 3) {
        return saved?.kind === 'external' ? saved : { kind: 'external' }
      }
      return saved
    })
  )
  const [usage, setUsage] = useState(inputs.usage || '')
  const [feedback, setFeedback] = useState<string>()
  const [instruction, setInstruction] = useState('')
  const [noApi, setNoApi] = useState(false)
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
  const needCatalog = selecting || (step === 4 && refs.some(ref => ref?.kind === 'external' || ref?.kind === 'table' || ref?.operations?.length))
  const [loading, setLoading] = useState(needCatalog && !!items.length)
  const locked = disabled || generating
  // 纯前端模式异步就绪或切换步骤 3 时，自动将未选或非外部 API 的行收口为外部 API。
  useEffect(() => {
    if (!frontendOnly || !selecting) return
    setRefs(current => {
      const needsReset = current.some(ref => !ref || ref.kind !== 'external')
      return needsReset ? current.map(ref => ref?.kind === 'external' ? ref : { kind: 'external' }) : current
    })
  }, [frontendOnly, selecting])
  useEffect(() => {
    if (!needCatalog || sourcesOpen || !items.length) return
    let stale = false
    setLoading(true)
    setError('')
    setOptions([])
    void resources(workspaceRoot, inputs.builtin && !frontendOnly, { workflow, applicationId, workspaceRoot }, frontendOnly ? inputs.backendSourceId : undefined).then(result => {
      if (stale) return
      setRegistration(result.registration)
      setOptions(result.options)
    })
      .catch(() => { if (!stale) setError('目录读取失败，请检查数据源后刷新。') })
      .finally(() => { if (!stale) setLoading(false) })
    return () => { stale = true }
  }, [needCatalog, sourcesOpen, items.length, workspaceRoot, reload, inputs.tablePlans, inputs.builtin, gateId, frontendOnly, inputs.backendSourceId])

  /** 同名共用 API 同步选源，其他接口保持独立。 */
  function choose(index: number, ref: SourceChoice): void {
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
          (item.pageId === other.pageId || item.purpose.trim() !== other.purpose.trim())) ? '名称重复或用途不一致' : ''
    : sourceStatus(refs[i], options, frontendOnly))
  const missing = status.filter(Boolean).length
  // 变更来源后必须重新生成，按接口名称去重统计跨页确认结果。
  const confirmed = new Set(items.filter((item, i) => selecting && !status[i] &&
    Object.prototype.hasOwnProperty.call(inputs.contracts || {}, item.name) &&
    sameSource(refs[i], inputs.sources?.[i])).map(item => item.name))
  const total = new Set(items.map(item => item.name)).size
  const invalid = (selecting && confirmed.size !== total) || !!missing || generating || loading || sourcesOpen || !!(selecting && inputs.runiu && !usage.trim()) ||
    (editing && !items.length && !noApi)
  useEffect(() => {
    onChange({ gateId, value: invalid ? undefined : editing ? { items } : selecting ? { sources: normalized, usage } : {} })
  }, [gateId, items, refs, editing, selecting, usage, invalid, onChange])

  const groups = new Map<string, { ref: SourceChoice; names: Set<string> }>()
  refs.forEach((ref, i) => {
    if (!ref || status[i]) return
    const selected: SourceChoice[] = ref.kind === 'table'
      ? (ref.tables || []).map(table => ({ kind: 'table', tables: [table] })) : [ref]
    for (const resource of selected) {
      const key = resource.kind === 'compose' ? 'compose:' + items[i].name : keyOf(resource)
      const group = groups.get(key) || { ref: resource, names: new Set<string>() }
      group.names.add(items[i].name)
      groups.set(key, group)
    }
  })
  return <section className={editing ? 'planning-inventory pi-editor' : 'planning-inventory'}>
    <div className="pi-tools">
      <strong>{editing ? '页面与应用 API' : selecting ? 'API 契约' : '生成前核对'}</strong>
      <span>{`${inputs.pages.length} 个页面 · ${new Set(items.map(r => r.name)).size} 个接口`}</span>
      {selecting && <span>已确认 {confirmed.size} / {total}</span>}
      {editing && !!items.length && <Button icon={<EditOutlined />} disabled={locked || !!missing}
        onClick={() => { setError(''); setFeedback('') }}>AI 修改清单</Button>}
      {selecting && <>
        {!frontendOnly && <Button disabled={locked} onClick={() => onOpenSources?.('table')}>管理数据库表</Button>}
        <Button disabled={locked} onClick={() => onOpenSources?.('external')}>管理与调试外部 API</Button>
        <Button disabled={locked} icon={<ReloadOutlined />} loading={loading} onClick={() => setReload(reload + 1)}>刷新</Button>
      </>}
    </div>
    {selecting && !loading && registration && registration !== 'REGISTERED' && (
      <Alert showIcon type="warning" message="模拟数据库绑定异常，请返回第一步核对技术配置。" />
    )}
    {selecting && total > 0 && <p>{frontendOnly
      ? '纯前端模式仅支持选择外部 API，生成的契约将保持外部 API 的真实方法、路径（不加 /api 前缀）与原始字段名。'
      : '数据表可多选，留空由 AI 匹配。没有合适的表时，可在下拉列表中点击「新建表」。跨页面共用接口只需确认一次。'}</p>}
    {frontendOnly && selecting && total > 0 && !loading && !options.some(option => option.ref.kind === 'external') && (
      <Alert type="info" showIcon message="当前尚未配置外部 API，请先点击右上角「管理与调试外部 API」添加外部接口。" />
    )}
    {step === 4 && !loading && missing > 0 && <Alert type="warning" message="存在失效的数据来源，请返回「API 契约」重新选择。"
      action={<Button onClick={() => setReload(reload + 1)}>刷新</Button>} />}
    {error && feedback === undefined && <Alert type="error" message={error} />}
    {editing && !items.length && <>
      <p>{emptyResult
        ? (frontendOnly
          ? 'AI 未识别到需要调用的外部 API 接口。可补充说明后重新生成，或手动新增接口。'
          : 'AI 未识别到需要后端提供的接口。可补充说明后重新生成，或手动新增接口。')
        : 'AI 将根据已确认的需求和产品规划，分析首屏加载、查询及业务操作，合并可复用的接口。也可按页面手动新增。'}</p>
      <Input.TextArea disabled={locked || noApi} value={instruction} maxLength={4000} rows={2}
        placeholder="补充意见（选填），例如商品列表支持分类筛选，详情按商品编号查询。"
        onChange={e => setInstruction(e.target.value)} />
      <div className="pi-tools pi-generate">
        <Button type="primary" disabled={disabled || noApi} loading={generating} onClick={() => void suggest()}>
          {generating ? '正在分析页面与接口…' : 'AI 生成接口清单'}
        </Button>
        <Checkbox disabled={locked} checked={noApi} onChange={e => setNoApi(e.target.checked)}>本次无需应用 API</Checkbox>
      </div>
    </>}
    {editing && !!items.length && <p>点击名称或描述即可编辑。跨页共用的接口需保持名称和描述一致。</p>}
    {(editing || selecting) && inputs.pages.map(page => {
      const count = items.filter(item => item.pageId === page.pageId).length
      return <details key={page.pageId} open>
      {editing ? <summary>
        <RightOutlined className="pi-chevron" /><FileTextOutlined className="pi-page-icon" />
        <strong>{page.name}</strong><small title={page.path}>{page.path}</small>
        <span className="pi-count">{count} 个接口</span>
      </summary> : <summary>{page.name}　<small>{page.path}</small></summary>}
      {editing && count > 0 && <div className="pi-columns" aria-hidden="true">
        <span>接口名称</span><span>功能描述</span><span>操作</span>
      </div>}
      {items.map((item, i) => {
        if (item.pageId !== page.pageId) return null
        const ref = refs[i]
        const choices = options.filter(o => o.ref.kind === ref?.kind)
        /** 按行更新当前接口，不改变清单顺序。 */
        const update = (patch: Partial<ApiItem>): void => setItems(items.map((r, j) => i === j ? { ...r, ...patch } : r))
        return <div key={i} className="pi-row">
          {editing ? <>
            <Input aria-label="接口名称" placeholder="接口名称" maxLength={128} disabled={locked} value={item.name}
              onChange={e => update({ name: e.target.value })} />
            <PurposeEditor disabled={locked} value={item.purpose} onChange={purpose => update({ purpose })} />
            <Button type="text" className="pi-remove" icon={<DeleteOutlined />} title="删除接口"
              aria-label={`删除接口 ${item.name}`} disabled={locked} onClick={() => setItems(items.filter((_, j) => i !== j))} />
          </> : <>
            <strong className="pi-source-api" title={item.name}>{item.name}</strong>
            <Select aria-label="来源类型" disabled={locked} placeholder="来源类型" value={ref?.kind}
              options={Object.entries(frontendOnly ? { external: kinds.external } : kinds).map(([value, label]) => ({ value, label }))}
              onChange={kind => choose(i, { kind })} />
            {ref?.kind === 'table' ? <TablePicker choices={choices}
              selected={ref.tables || []} disabled={locked || loading || !databaseId}
              onCreate={() => setDrawer({ index: i, createTable: true })}
              onChange={tables => choose(i, { kind: 'table', tables })} />
              : ref?.kind === 'compose' ? <span>{ref.rules ? '已填写规则 · ' + (ref.tables?.length || 0) + ' 张表 · ' + (ref.operations?.length || 0) + ' 个外部 API'
                : '可选数据表和外部 API，由 AI 起草规则'}</span> :
              <Select aria-label="具体资源" disabled={locked || !ref} showSearch optionFilterProp="label" placeholder="选择资源"
                value={choices.find(o => keyOf(o.ref) === keyOf(ref)) ? keyOf(ref) : undefined}
                options={choices.map(o => ({ value: keyOf(o.ref), label: o.label }))}
                onChange={value => choose(i, choices.find(o => keyOf(o.ref) === value)!.ref)} />}
          </>}
          {status[i] ? <span role="status">{status[i]}</span> : selecting &&
              <span role="status">{confirmed.has(item.name) ? '已确认' : inputs.contracts?.[item.name] ? '待更新' : '待生成'}</span>}
          {selecting && <Button type="link" disabled={locked || (loading && ref?.kind !== 'compose') || !!status[i]} onClick={() => setDrawer({ index: i, createTable: false })}>
            {confirmed.has(item.name) ? '查看契约' : ref?.kind === 'compose' && !ref.rules ? '填写规则' : 'AI 生成契约'}
          </Button>}
        </div>
      })}
      {editing && <Button type="link" icon={<PlusOutlined />} disabled={locked || noApi || items.length >= 160}
        onClick={() => {
          setError('')
          setEmptyResult(false)
          setItems([...items, { pageId: page.pageId, name: '', purpose: '' }])
        }}>新增接口</Button>}
    </details>
    })}
    {!editing && <>
      {!!inputs.tablePlans?.length && <TableReview plans={inputs.tablePlans} inputs={inputs}
        context={selecting ? { applicationId, workflow, workspaceRoot } : undefined} />}
      <h3>{frontendOnly ? '来源汇总 · 外部 API' : '来源汇总'}</h3>
      {Array.from(groups, ([key, { ref, names }]) => ref.kind === 'compose' && ref.rules
        ? <details key={key}>
            <summary><Tag>业务编排</Tag>{Array.from(names).join('、')}</summary>
            {compositionLabels(ref, options).map((label, i) => <Tag key={i}>{label}</Tag>)}
            <pre>{ref.rules}</pre>
          </details>
        : <p key={key}><Tag>{kinds[ref.kind]}</Tag>
        {options.find(o => keyOf(o.ref) === key)?.label || ref.table || ref.operationId}　{Array.from(names).join('、')}</p>)}
      {!items.length && <p>本次未声明应用 API。</p>}
      {step === 4 && inputs.pages.map(page => <details key={page.pageId}>
        <summary>{page.name}　<small>{page.path}</small></summary>
        {items.filter(item => item.pageId === page.pageId).map(item =>
          <p key={item.name}><strong>{item.name}</strong>　{['method', 'path'].map(key =>
            inputs.contracts?.[item.name]?.group.endpoints[0]?.[key]).join(' ')}</p>)}
      </details>)}
      {inputs.runiu && <Input disabled={locked || !selecting} placeholder="孺牛审批的使用位置和用途（必填）"
        maxLength={1000} value={usage} onChange={e => setUsage(e.target.value)} />}
    </>}
    {step === 4 && <p>{frontendOnly
      ? '汇总已确认的接口清单、页面绑定和外部 API 契约。汇总后进入确认规划。'
      : '汇总已确认的接口清单、页面绑定、API 契约和建表预览。汇总后进入确认规划。'}</p>}
    {selecting && active !== undefined && refs[active] && <ContractDrawer
      createTable={drawer?.createTable} catalog={options} catalogLoading={loading}
      inputs={inputs} item={items[active]} source={refs[active]!} frontendOnly={frontendOnly} disabled={disabled}
      labels={Array.from(groups.values()).filter(g => g.names.has(items[active].name)).map(g =>
        options.find(o => keyOf(o.ref) === keyOf(g.ref))?.label || g.ref.table || kinds[g.ref.kind])}
      saved={confirmed.has(items[active].name) ? inputs.contracts?.[items[active].name] : undefined}
      context={{ applicationId, workspaceRoot, workflow }} onClose={() => { setDrawer(undefined); setReload(value => value + 1) }}
      onConfirm={(contract, selected) => onConfirmContract({
        target: items[active].name, usage, contract,
        sources: refs.map((ref, index) => {
          if (items[index].name === items[active].name) return selected
          return confirmedSource(ref)
        })
      })} />}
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

/** 保留失效表供用户移除，刷新目录或添加新表时不丢弃已有引用。 */
function TablePicker({ choices, selected, disabled, onChange, onCreate }: {
  choices: Resource[]; selected: TableRef[]; disabled: boolean; onChange: (tables: TableRef[]) => void
  onCreate: () => void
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
  return <Select<string[]> mode="multiple" aria-label="选择数据表" disabled={disabled}
    open={open && !disabled} onDropdownVisibleChange={setOpen}
    notFoundContent={entries.size ? '没有匹配的表' : '暂无可选表'}
    dropdownRender={menu => <>
      {menu}
      <Button type="link" block icon={<PlusOutlined />} disabled={disabled}
        onMouseDown={event => event.preventDefault()}
        onClick={() => {
          setOpen(false)
          onCreate()
        }}>新建表</Button>
    </>}
    allowClear showSearch optionFilterProp="label" placeholder="选填，可多选或由 AI 匹配"
    maxTagCount="responsive" value={selected.map(tableKey)}
    options={Array.from(entries, ([value, entry]) => ({ value, label: entry.label }))}
    onChange={keys => onChange(keys.map(key => entries.get(key)!.table))} />
}

/** 长描述可手动展开，切换编辑焦点时保持行高稳定。 */
function PurposeEditor({ value, disabled, onChange }: {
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

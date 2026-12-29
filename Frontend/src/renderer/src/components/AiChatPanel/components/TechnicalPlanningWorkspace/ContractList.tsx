import { useState, type ReactElement } from 'react'
import { Button, Checkbox, Drawer, Modal, Tag, Tooltip, Typography } from 'antd'
import { CaretDownOutlined, FileTextOutlined, LoadingOutlined } from '@ant-design/icons'
import './ContractTable.less'
import type { PlanningBatch, PlanningInputs, SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import type { CatalogEntry } from './CompositionResources'
import { BatchTools } from './BatchTools'
import { ContractSidePanel } from './ContractSidePanel'
import { SourceRow } from './InventoryFields'
import { sameSource } from './planningSources'
import { contractListView, isSelected, type BatchRow, type ContractView } from './planningBatch'
import type { PlanningBatchController } from './usePlanningBatch'

type Props = {
  standalone?: boolean
  panelOpen: boolean
  panelBusy: boolean
  backgroundTarget?: string
  onCancelQuestion: (index: number) => void
  onOpenArtifact?: (item: NonNullable<ContractView['selected']>) => void
  onClosePanel: () => void
  batchOpen: boolean
  batchOptions: Map<string, BatchRow>
  onBatchRun: (mode: PlanningBatch['mode'], rows: BatchRow[]) => void
  sourceRows: Map<string, BatchRow>
  contractRows: Map<string, BatchRow>
  matches: PlanningBatchController
  contracts: PlanningBatchController
  onGenerate: (index: number, bindFirst: boolean) => void
  canGenerate: boolean
  contractsEnabled: boolean
  sourcing: boolean
  inputs: PlanningInputs
  sources: (SourceChoice | null)[]
  issues: string[]
  catalog: CatalogEntry[]
  databaseId?: string
  frontendOnly: boolean
  disabled: boolean
  runningContract?: string
  generationTargets?: Set<string>
  activeGeneration?: string
  failedContracts: Set<string>
  loading: boolean
  completed: Set<string>
  configurationReadOnly: (name: string) => boolean
  rows: Map<string, BatchRow>
  batch: PlanningBatchController
  view: ContractView
  onViewChange?: (next: ContractView, showPanel?: boolean) => void
  onBatchStart: (target: string) => void
  onChoose: (index: number, source: SourceChoice) => void
  summary?: ReactElement
  renderEditor: (index: number, createTable: boolean, onClose: () => void, sourceControls: ReactElement) => ReactElement
}

/** 按页面展示接口，保留原始清单位置，避免打开或修改同页的另一个接口。 */
export function ContractList({ standalone, panelOpen, panelBusy, backgroundTarget, onCancelQuestion, onOpenArtifact, onClosePanel, batchOpen,
  sourceRows, contractRows, matches, contracts, onGenerate, canGenerate, batchOptions, onBatchRun,
  contractsEnabled, sourcing, inputs, sources, issues, catalog, databaseId, frontendOnly, disabled, loading, completed,
  rows, batch, view, onViewChange, onBatchStart, onChoose, summary, renderEditor, configurationReadOnly,
  runningContract, generationTargets, activeGeneration, failedContracts }: Props): ReactElement {
  const [tableIndex, setTableIndex] = useState<number>()
  const canDesignTable = !inputs.builtin || !!databaseId
  const [collapsed, setCollapsed] = useState(new Set<string>())
  // 来源控件可能随契约编辑内容重挂载，待选类型由目录按接口名保留。
  const [pendingRuniu, setPendingRuniu] = useState<Record<string, SourceChoice>>({})
  const pages = contractListView(inputs.items)
  const waiting = loading || batch.work === 'read'
  const locked = disabled || batch.locked || !!runningContract
  const active = view.selected && pages.get(view.selected.pageId)?.find(i => inputs.items[i].name === view.selected?.name)
  const selected = active !== undefined ? inputs.items[active] : undefined
  const currentEntry = selected && rows.get(selected.name)?.entry
  const conflict = currentEntry?.problemKind === 'conflict' || !!currentEntry?.review?.problems.conflict
  const question = active !== undefined && currentEntry?.status === 'question' &&
    (conflict || !sourcing || !!issues[active])
  const title = question && conflict ? '处理冲突' : question ? sourcing ? '来源澄清' : '契约澄清'
    : sourcing && (active === undefined || !inputs.sources?.[active]) ? '来源配置' : 'API 契约'
  const processing = panelBusy || !!runningContract || !!matches.work || !!contracts.work || !!matches.running || !!contracts.running

  /** 行内建表只切换当前接口，避免同时打开来源配置抽屉。 */
  function select(index: number, target: 'panel' | 'table' | 'generate' = 'panel'): void {
    const { name, pageId } = inputs.items[index]
    setTableIndex(target === 'table' ? index : undefined)
    onViewChange?.({ selected: { name, pageId } }, target === 'panel')
  }

  /** 与左侧产物目录共用导航，未接入产物导航的宿主仍可查看详情。 */
  function openArtifact(index: number): void {
    if (!onOpenArtifact) return select(index)
    const { name, pageId } = inputs.items[index]
    setTableIndex(undefined)
    onClosePanel()
    onOpenArtifact({ name, pageId })
  }

  /** 行内选源和详情区共享孺牛待选标志，同名接口同步更新。 */
  function change(index: number, next: SourceChoice, runiu?: boolean): void {
    const { name } = inputs.items[index]
    setTableIndex(undefined)
    setPendingRuniu(current => {
      const updated = { ...current }
      if (runiu) updated[name] = next
      else delete updated[name]
      return updated
    })
    // 选择业务编排时打开资源选择区，允许纯计算接口不绑定资源。
    if (!standalone && next.kind === 'compose' && (!panelOpen || active !== index)) select(index)
    onChoose(index, next)
  }

  /** 当前接口的来源控件和处理内容共用同一份选择。 */
  function renderDetail(index: number): ReactElement {
    const { name, pageId } = inputs.items[index]
    const row = rows.get(name)
    const done = completed.has(name)
    const original = inputs.sources?.[index]
    const previous = !row ? original : row.entry?.status === 'ready' ? row.entry.source : undefined
    const restore = previous && !sameSource(previous, sources[index]) ? previous : undefined
    const readOnly = configurationReadOnly(name)
    const createTable = tableIndex === index && canDesignTable && !batch.locked && !readOnly
    const page = inputs.pages.find(entry => entry.pageId === pageId)
    const sourceState = batch.target === name ? batch.sourceStage : waiting ? '读取中'
      : row?.entry?.status === 'queued' ? '排队中' : row?.entry?.status === 'interrupted' ? '已中断'
      : !issues[index] ? (original ? '待更新' : '已配置') : row?.entry?.status === 'question' ? '待处理'
      : row?.entry?.status === 'failed' ? '匹配失败' : '待绑定'
    const state = sourcing ? sourceState : contracts.saveRetries.has(name) && !row?.changed ? '保存失败'
      : runningContract === name ? '生成中' : done ? '已生成' : batch.target === name ? '生成中'
      : failedContracts.has(name) ? '生成失败'
      : row?.entry?.status === 'queued' ? '排队中' : row?.entry?.status === 'interrupted' ? '已中断'
      : row?.changed || !row ? '待更新'
      : row.entry?.status === 'failed' ? '生成失败'
      : row.entry?.problemKind === 'unmatched' ? '待补充来源' : row.entry?.problemKind === 'gap' ? '来源不足'
      : row.entry?.problemKind === 'conflict' ? '待决策'
      : row.entry?.problemKind === 'clarify' ? '待澄清' : row.entry?.status === 'question' ? '待处理'
      : inputs.pendingUpdates?.includes(name) ? '待更新' : '待生成'
    return <section key={name} className="pi-contract-detail" aria-label={name + '的处理页面'}>
      {standalone && <header className="pi-contract-heading">
        <h3>{name}</h3><span className="pi-contract-badge" data-status={state}>{state}</span>
        {page && <small><FileTextOutlined /> {page.name}</small>}
        <Typography.Paragraph key={JSON.stringify([pageId, name])} className="pi-contract-purpose" aria-label="接口用途"
          ellipsis={{ rows: 2, expandable: true, symbol: '展开' }}>
          {inputs.items[index].purpose}
        </Typography.Paragraph>
      </header>}
      {renderEditor(index, createTable, () => setTableIndex(undefined),
      <SourceRow name={name} source={(readOnly ? original : sources[index]) ?? null} catalog={catalog} readOnly={readOnly}
        loading={loading} disabled={locked} frontendOnly={frontendOnly} runiuEnabled={Boolean(inputs.runiu)}
        runiuPending={Boolean(sources[index]) && pendingRuniu[name] === sources[index]}
        row={row} issue={!inputs.builtin && !databaseId && sources[index]?.kind === 'table' && !sources[index]?.tables?.length
          ? '可选择「新建表」生成 SQL，或在「数据库表」中导入已有表。' : issues[index]}
        recommending={batch.work === 'recommend' && batch.recommendation?.name === name}
        onRestore={restore ? () => { setTableIndex(undefined); onChoose(index, restore) } : undefined}
        onChange={(next, runiu) => change(index, next, runiu)} onCreate={() => setTableIndex(index)} />)}
    </section>
  }

  /** 页面内每一行独立读取来源与契约队列，不以当前接口推断其他接口状态。 */
  function renderRow(index: number, last: boolean): ReactElement {
    const item = inputs.items[index]
    const { name } = item
    const source = sources[index]
    const revision = Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name)
    const bound = contractsEnabled && (sameSource(source, inputs.sources?.[index]) || revision)
    const done = completed.has(name)
    const sourceRow = sourceRows.get(name)
    const contract = contractRows.get(name)
    const entry = bound ? contract?.entry : sourceRow?.entry
    const matching = matches.target === name || (matches.work === 'recommend' && matches.recommendation?.name === name)
    const inGeneration = generationTargets?.has(name)
    const generating = runningContract === name || (!done && (activeGeneration === name || contracts.target === name || (matching && inGeneration)))
    const queued = entry?.status === 'queued' || entry?.status === 'interrupted'
    // 手动补全资源后，旧的匹配问题不再阻止用户确认该来源。
    const problem = entry?.status === 'question' && !contract?.changed && (bound || !!issues[index])
    const decision = problem && entry?.problemKind === 'conflict'
    const failed = (entry?.status === 'failed' && (bound || !!issues[index])) || failedContracts.has(name)
    const retrySave = bound && !!contract && !contract.changed && contracts.saveRetries.has(name)
    const recommend = !bound && !problem && source?.kind !== 'compose' && sourceRow?.selectable === 'match'
    const ready = !issues[index] && !done && !queued && !problem && !retrySave && !failed &&
      (!bound || contract?.selectable === 'generate')
    const waitingForGeneration = inGeneration && !done && !problem && !failed && !retrySave && !generating
    const state = generating ? '生成中' : matching ? matches.sourceStage : done ? '已完成'
      : waitingForGeneration ? '排队中'
      : retrySave ? '保存失败'
      : queued ? entry?.status === 'queued' ? '排队中' : '已中断'
      : decision ? '待决策' : problem ? '待澄清' : failed ? bound ? '生成失败' : '匹配失败'
      : loading ? '读取中' : issues[index] ? '待配置'
      : inputs.pendingUpdates?.includes(name) ? '待更新' : '待生成'
    const generateLabel = inputs.pendingUpdates?.includes(name) ? '重新生成' : '生成契约'
    const blocked = locked || loading || matches.locked || contracts.locked
    // 只有能打开任务时才展示入口，运行中的队列保留对应操作。
    const queueAction = bound ? generateLabel : 'AI 推荐来源'
    const action = generating || waitingForGeneration ? generateLabel
      : matching ? 'AI 推荐来源' : done ? '查看契约' : retrySave ? '重试保存'
      : decision ? '处理冲突' : problem ? '继续澄清'
      : queued ? (blocked ? queueAction : '查看任务')
      : recommend ? 'AI 推荐来源' : failed ? '查看详情'
      : ready ? generateLabel : '配置来源'
    const opened = panelOpen && active === index
    const batchRow = batchOptions.get(name)
    const checked = !!batchRow && isSelected(batchRow, contracts.selection)
    // 重试时沿用生成时的来源，避免清单改选后覆盖已有结果。
    const frozen = revision || done || retrySave || (problem && bound) || queued
    return <tr key={name} className="pct-api" data-last={last} data-open={opened} data-checked={batchOpen && checked}>
      <td><div className="pct-name">
        {batchOpen && <Checkbox aria-label={'选择' + name} checked={checked} disabled={blocked || !batchRow}
          onChange={event => batchRow && contracts.toggle([batchRow], event.target.checked)} />}
        <span aria-hidden="true">{'{ }'}</span>
        <Tooltip title={item.purpose} trigger={['hover', 'focus']}>
          <button type="button" disabled={blocked} aria-haspopup={onOpenArtifact ? undefined : 'dialog'}
            onClick={() => openArtifact(index)}>{name}</button>
        </Tooltip>
      </div></td>
      <SourceRow cells name={name} source={source} catalog={catalog} frontendOnly={frontendOnly}
        runiuEnabled={Boolean(inputs.runiu)} runiuPending={!!source && pendingRuniu[name] === source}
        disabled={blocked || frozen} loading={loading} issue={issues[index]} row={contract || sourceRow}
        onChange={(next, runiu) => change(index, next, runiu)}
        onCreate={() => select(index, 'table')} />
      <td><span className="pct-status" data-done={done} title={issues[index] || state}>
        {generating || matching ? <LoadingOutlined /> : <i />}{state}
      </span></td>
      <td><Button disabled={blocked || (ready && !canGenerate)} onClick={() => {
        if (done) return openArtifact(index)
        if (retrySave && contract) return contracts.retrySave(contract)
        if (queued) return onBatchStart(name)
        if (recommend && sourceRow) return matches.recommend(sourceRow, '', () => select(index))
        select(index, ready ? 'generate' : 'panel')
        if (ready) onGenerate(index, !bound)
      }}>{action}</Button></td>
    </tr>
  }

  /** 保留无接口的静态页面，页面折叠不影响已输入的来源或确认进度。 */
  function renderPage(page: PlanningInputs['pages'][number]): ReactElement {
    const members = pages.get(page.pageId) || []
    const closed = collapsed.has(page.pageId)
    const dynamic = members.length > 0
    return <tbody key={page.pageId}>
      <tr className="pct-page">
        <th scope="rowgroup"><button type="button" disabled={!dynamic || locked}
          aria-expanded={dynamic ? !closed : undefined} onClick={() => {
            const next = new Set(collapsed)
            if (closed) next.delete(page.pageId)
            else next.add(page.pageId)
            setCollapsed(next)
          }}>
          {dynamic && <CaretDownOutlined rotate={closed ? -90 : 0} />}
          <FileTextOutlined /><strong>{page.name}</strong><small title={page.path}>{page.path}</small>
        </button></th>
        <td colSpan={4}><Tag>{dynamic ? '动态页面' : '静态页面'}</Tag>
          {dynamic ? members.length + ' 项契约' : '无需调用接口'}</td>
      </tr>
      {!closed && members.map((index, i) => renderRow(index, i === members.length - 1))}
    </tbody>
  }

  /** 生成只挂载请求逻辑。澄清使用工作区侧栏，只有用户主动查看或配置接口才打开抽屉。 */
  function renderPanel(): ReactElement | null {
    if (!panelOpen && tableIndex !== undefined) {
      return canDesignTable ? renderEditor(tableIndex, true, () => setTableIndex(undefined), <></>) : null
    }
    if (active === undefined || !selected) return null
    if (!panelOpen) {
      // 等待绑定完成后由编辑器消费一次性请求，成功或失败即卸载。
      return backgroundTarget === selected.name ? <div hidden>{renderDetail(active)}</div> : null
    }
    const content = <div className="planning-inventory pi-drawer-view">
      <div className="pi-contract-layout">
        {!question && <p className="pc-dialog-purpose">{selected.purpose}</p>}
        {renderDetail(active)}
      </div>
    </div>
    if (question) {
      return <ContractSidePanel key={currentEntry?.questionId} request={view.selected}
        title={conflict ? '修改：API 契约' : title + ' · ' + selected.name}
        disabled={processing || locked} error={batch.error} onCancel={() => onCancelQuestion(active)}>
        {content}
      </ContractSidePanel>
    }
    return <Drawer placement="right" open width="min(680px, 94vw)"
      className="planning-contract-drawer pc-conversation pct-panel" title={title + ' · ' + selected.name}
      extra={onOpenArtifact && <Button size="small" disabled={processing} onClick={() => openArtifact(active)}>打开产物详情</Button>}
      onClose={() => { setTableIndex(undefined); onClosePanel() }}
      closable={!processing} maskClosable={!processing} keyboard={!processing}>
      {content}
    </Drawer>
  }

  return <div className="pi-contracts">
    {tableIndex !== undefined && !canDesignTable && !loading &&
      <Modal open title="新建数据表" onCancel={() => setTableIndex(undefined)}
        footer={<Button onClick={() => setTableIndex(undefined)}>返回选源</Button>}>
        模拟数据库尚未就绪，请返回「技术配置」核对数据库设置。
      </Modal>}
    {standalone ? <div className="pi-contract-layout">{active !== undefined && renderDetail(active)}</div> : <>
      {batchOpen && <BatchTools matches={matches} contracts={contracts} rows={[...batchOptions.values()]}
        disabled={locked || loading} canGenerate={canGenerate} onStart={(mode, selectedRows) => {
          setTableIndex(undefined)
          onBatchRun(mode, selectedRows)
        }} />}
      <div className="pct-scroll">
        <table className="pct-table" aria-label="页面与接口">
          <colgroup><col style={{ width: '28%' }} /><col style={{ width: '18%' }} />
            <col style={{ width: '28%' }} /><col style={{ width: '11%' }} /><col style={{ width: '15%' }} /></colgroup>
          <thead><tr><th>页面 / API 契约</th><th>来源类型</th><th>具体资源</th><th>状态</th><th>操作</th></tr></thead>
          {inputs.pages.map(renderPage)}
        </table>
      </div>
      {summary}
      {renderPanel()}
    </>}
  </div>
}

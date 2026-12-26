import { useEffect, useState, type ReactElement } from 'react'
import { Button, Checkbox, Modal, Typography } from 'antd'
import { CheckCircleOutlined, ClockCircleOutlined, CodeOutlined, ExclamationCircleOutlined, FileTextOutlined, FolderOpenOutlined, LoadingOutlined, RightOutlined, UnorderedListOutlined } from '@ant-design/icons'
import type { PlanningInputs, SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import type { CatalogEntry } from './CompositionResources'
import { BatchTools } from './BatchTools'
import { SourceRow } from './InventoryFields'
import { sameSource } from './planningSources'
import { contractListView, isSelected, type BatchRow, type ContractView } from './planningBatch'
import type { PlanningBatchController } from './usePlanningBatch'

type Props = {
  sourcing: boolean
  inputs: PlanningInputs
  sources: (SourceChoice | null)[]
  issues: string[]
  catalog: CatalogEntry[]
  databaseId?: string
  frontendOnly: boolean
  disabled: boolean
  runningContract?: string
  failedContracts: Set<string>
  loading: boolean
  confirmed: Set<string>
  configurationReadOnly: (name: string) => boolean
  rows: Map<string, BatchRow>
  batch: PlanningBatchController
  view: ContractView
  onViewChange?: (next: ContractView) => void
  onBatchStart: (target: string) => void
  onChoose: (index: number, source: SourceChoice) => void
  summary?: ReactElement
  renderEditor: (index: number, createTable: boolean, onClose: () => void, sourceControls: ReactElement) => ReactElement
}

/** 按页面展示接口，保留原始清单位置，避免打开或修改同页的另一个接口。 */
export function ContractList({ sourcing, inputs, sources, issues, catalog, databaseId, frontendOnly, disabled, loading, confirmed,
  rows, batch, view, onViewChange, onBatchStart, onChoose, summary, renderEditor, configurationReadOnly,
  runningContract, failedContracts }: Props): ReactElement {
  const [tableIndex, setTableIndex] = useState<number>()
  const [batchOpen, setBatchOpen] = useState(false)
  // 来源控件可能随契约编辑内容重挂载，待选类型由目录按接口名保留。
  const [pendingRuniu, setPendingRuniu] = useState<Record<string, SourceChoice>>({})
  const pages = contractListView(inputs.items)
  const waiting = loading || batch.work === 'read'
  const locked = disabled || batch.locked || !!runningContract
  const indexes = Array.from(pages.values()).flat()
  const active = indexes.find(i => inputs.items[i].name === view.selected?.name &&
    inputs.items[i].pageId === view.selected?.pageId) ?? indexes[0]
  // 仅额外保留正在生成的编辑器，切回时保留补充意见和正在提交的表单。
  const visible = active === undefined ? [] : [active]
  const runningIndex = indexes.find(i => inputs.items[i].name === runningContract)
  if (runningIndex !== undefined && inputs.items[active]?.name !== runningContract) visible.push(runningIndex)
  // 从任务队列跳转时关闭前一个接口的建表抽屉。
  useEffect(() => { setTableIndex(undefined) }, [active])

  /** 保留当前选择，确认后仍可继续处理同一接口。 */
  function update(next: ContractView): void {
    setTableIndex(undefined)
    onViewChange?.(next)
  }

  /** 当前接口的来源控件和处理内容共用同一份选择。 */
  function renderDetail(index: number): ReactElement {
    const { name, pageId } = inputs.items[index]
    const row = rows.get(name)
    const saved = confirmed.has(name)
    const previous = !row ? inputs.sources?.[index] : row.entry?.status === 'ready' ? row.entry.source : undefined
    const restore = previous && !sameSource(previous, sources[index]) ? previous : undefined
    const readOnly = configurationReadOnly(name)
    const createTable = tableIndex === index && (!inputs.builtin || !!databaseId) && !batch.locked && !readOnly
    const page = inputs.pages.find(entry => entry.pageId === pageId)
    const original = inputs.sources?.[index]
    const sourceState = batch.target === name ? batch.sourceStage : waiting ? '读取中'
      : row?.entry?.status === 'queued' ? '排队中' : row?.entry?.status === 'interrupted' ? '已中断'
      : row?.selectable === 'approve' ? '待确认' : !issues[index] ? '已绑定' : row?.entry?.status === 'question' ? '待处理'
      : row?.entry?.status === 'failed' ? '匹配失败' : '待绑定'
    const state = sourcing ? sourceState : runningContract === name || batch.target === name ? '生成中'
      : failedContracts.has(name) ? '生成失败'
      : row?.entry?.status === 'queued' ? '排队中' : row?.entry?.status === 'interrupted' ? '已中断'
      : saved ? '已确认' : row?.changed || !row ? '待更新'
      : row.entry?.status === 'ready' ? '待确认' : row.entry?.status === 'failed' ? '生成失败'
      : row.entry?.problemKind === 'unmatched' ? '待补充来源' : row.entry?.problemKind === 'gap' ? '来源不足'
      : row.entry?.problemKind === 'clarify' ? '待澄清' : row.entry?.status === 'question' ? '待处理' : '待生成'
    return <section key={name} hidden={index !== active} className="pi-contract-detail" aria-label={name + '的处理页面'}>
      <header className="pi-contract-heading">
        <h3>{name}</h3><span className="pi-contract-badge" data-status={state}>{state}</span>
        {page && <small><FileTextOutlined /> {page.name}</small>}
        <Typography.Paragraph key={JSON.stringify([pageId, name])} className="pi-contract-purpose" aria-label="接口用途"
          ellipsis={{ rows: 2, expandable: true, symbol: '展开' }}>
          {inputs.items[index].purpose}
        </Typography.Paragraph>
      </header>
      {renderEditor(index, createTable, () => setTableIndex(undefined),
      <SourceRow name={name} source={(readOnly ? original : sources[index]) ?? null} catalog={catalog} readOnly={!sourcing}
        loading={loading} disabled={locked} frontendOnly={frontendOnly} runiuEnabled={Boolean(inputs.runiu)}
        runiuPending={sourcing && Boolean(sources[index]) && pendingRuniu[name] === sources[index]}
        row={row} issue={!inputs.builtin && !databaseId && sources[index]?.kind === 'table' && !sources[index]?.tables?.length
          ? '可选择「新建表」生成 SQL，或在「数据库表」中导入已有表。' : issues[index]}
        recommending={batch.work === 'recommend' && batch.recommendation?.name === name}
        onRestore={restore ? () => { setTableIndex(undefined); onChoose(index, restore) } : undefined}
        onChange={(next, selectingRuniu) => {
          setTableIndex(undefined)
          setPendingRuniu(current => {
            if (selectingRuniu) return { ...current, [name]: next }
            if (!current[name]) return current
            const updated = { ...current }
            delete updated[name]
            return updated
          })
          onChoose(index, next)
        }} onCreate={() => setTableIndex(index)} />)}
    </section>
  }

  return <div className="pi-contracts">
    {tableIndex !== undefined && inputs.builtin && !databaseId && !loading &&
      <Modal open title="新建数据表" onCancel={() => setTableIndex(undefined)}
        footer={<Button onClick={() => setTableIndex(undefined)}>返回选源</Button>}>
        模拟数据库尚未就绪，请返回「技术配置」核对数据库设置。
      </Modal>}
    <div className="pi-contract-layout">
      <aside className="pi-contract-menu" aria-label="接口目录">
        <div className="pi-directory-heading"><strong>接口目录</strong>
          {!!rows.size && <Button type="link" size="small" icon={<UnorderedListOutlined />}
            aria-expanded={batchOpen} onClick={() => setBatchOpen(open => !open)}>批量操作</Button>}
        </div>
        {batchOpen && !!rows.size && <BatchTools sourcing={sourcing} controller={batch} rows={Array.from(rows.values())}
          disabled={disabled || !!runningContract || loading} onStart={target => {
            setTableIndex(undefined)
            setBatchOpen(false)
            onBatchStart(target)
          }} />}
        {!indexes.length && <div className="pi-empty" role="status">
          {waiting ? '正在读取接口…' : '暂无接口'}
        </div>}
        <nav className="pi-contract-tree" aria-label="页面与接口">
          {inputs.pages.map(page => {
              const indexes = pages.get(page.pageId)
              if (!indexes?.length) return null
              const done = indexes.filter(i => confirmed.has(inputs.items[i].name)).length
              return <details className="pi-page" key={page.pageId} open>
                <summary>
                  <RightOutlined className="pi-chevron" /><FolderOpenOutlined className="pi-page-icon" />
                  <strong title={page.path}>{page.name}</strong>
                  <span className="pi-count">{!waiting
                    ? `${done} / ${indexes.length}` : `${indexes.length} 个接口`}</span>
                </summary>
                {indexes.map(i => {
                  const { name } = inputs.items[i]
                  const row = rows.get(name)
                  return <div className="pi-contract-menu-item" key={name} data-active={active === i || undefined}>
                    {batchOpen && row?.selectable && <Checkbox aria-label={(sourcing ? row.selectable === 'approve' ? '确认来源' : '匹配' : row.selectable === 'confirm' ? '确认' : '生成') + name}
                      checked={isSelected(row, batch.selection)} disabled={locked || loading}
                      onChange={event => batch.toggle([row], event.target.checked)} />}
                    <button type="button" aria-current={active === i ? 'true' : undefined} title={name}
                      disabled={disabled} onClick={() => {
                        if (active !== i) update({ ...view, selected: { pageId: page.pageId, name } })
                      }}>
                      <CodeOutlined className="pi-item-icon" aria-hidden="true" /><span className="pi-item-name">{name}</span>
                      {runningContract === name || batch.target === name
                        ? <LoadingOutlined spin className="pi-item-ready" title={sourcing ? batch.sourceStage : '生成中'} aria-label={sourcing ? batch.sourceStage : '生成中'} />
                        : failedContracts.has(name) ? <ExclamationCircleOutlined className="pi-item-problem" title="生成失败" />
                        : row?.entry?.status === 'queued' ? <ClockCircleOutlined title="排队中" />
                        : confirmed.has(name) ? <CheckCircleOutlined title={sourcing ? '已绑定' : '已确认'} />
                        : row?.selectable === 'approve' || (!sourcing && row?.entry?.status === 'ready' && !row.changed) ? <ClockCircleOutlined className="pi-item-ready" title="待确认" />
                          : issues[i] || row?.changed || row?.entry?.status === 'failed' || row?.entry?.status === 'question'
                            ? <ExclamationCircleOutlined className="pi-item-problem" title="待处理" aria-label="待处理" /> : null}
                    </button>
                  </div>
                })}
              </details>
          })}
        </nav>
        {summary}
      </aside>
      {active === undefined
        ? <section className="pi-contract-detail pi-detail-empty"><p>选择接口后可查看配置和契约。</p></section>
        : visible.map(renderDetail)}
    </div>
  </div>
}

import type { ComponentProps, ReactElement } from 'react'
import { Button } from 'antd'
import { AimOutlined } from '@ant-design/icons'
import type { SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import { BatchProblem, StartButton } from './BatchTools'
import ContractDrawer from './ContractDrawer'
import { needsMatch, type BatchRow } from './planningBatch'
import type { PlanningBatchController } from './usePlanningBatch'

type Props = Omit<ComponentProps<typeof ContractDrawer>, 'source' | 'onConfirm' | 'onDiscard' | 'cached' | 'onDraft' | 'resetPreview' | 'onSaveAnswers' | 'flushAnswers'> & {
  source: SourceChoice | null
  batch: PlanningBatchController
  row?: BatchRow
  issue: string
  usage: string
  onConfirmContract: (value: Record<string, unknown>) => Promise<void>
}

/** 复用单接口抽屉审阅批量结果。缺少可用来源时允许先补充要求，再匹配当前接口。 */
export function InventoryDrawer({ batch, row, issue, usage, source, onConfirmContract, ...props }: Props): ReactElement | null {
  const { item, onClose, createTable, sourceControls } = props
  const target = item.name
  const problem = row?.entry?.status === 'question' || row?.entry?.status === 'failed'
  // 推荐仅补齐尚未选定的资源。直接生成沿用同一接口已经选好的来源。
  const matchTarget: BatchRow | undefined = row ?? (props.onCancelConfiguration && needsMatch(source)
    ? { target, source, missingSource: true, changed: true } : undefined)
  const entry = matchTarget?.entry
  const matchTargets = matchTarget?.missingSource && (!entry ||
    ['matched', 'question', 'failed'].includes(entry.status) ||
    (entry.revision && entry.status === 'ready' && matchTarget.changed)) ? [matchTarget] : []
  const generateTargets = row?.selectable === 'generate' ? [row] : row && !row.entry?.revision ? matchTargets : []
  /** 尚未选定资源时按工程能力推荐来源，保留当前接口的编辑状态。 */
  const recommendation = (locked: boolean): ReactElement => {
    const current = batch.recommendation?.name === target ? batch.recommendation : undefined
    const loading = !!current && batch.work === 'recommend'
    return <div className="pc-recommend">
      {current?.error && matchTargets.length > 0 && <small role="alert">{current.error}</small>}
      <Button type="link" size="small" icon={<AimOutlined />} loading={loading} aria-busy={loading}
        disabled={!loading && (locked || batch.locked || !!createTable || !matchTargets.length)}
        onClick={() => batch.recommend(matchTargets[0])}>
        {loading ? '正在匹配…' : 'AI 推荐来源'}
      </Button>
    </div>
  }
  /** 来源未选定或编排规则为空时，允许 AI 补齐后生成。 */
  const direct = (locked: boolean): ReactElement => <StartButton controller={batch} rows={generateTargets}
    mode="generate" single disabled={locked || !!createTable} />
  if (!source || (!createTable && !props.saved && issue && source.kind !== 'compose')) return <div className="planning-contract-drawer planning-contract-inline">
    <div className="pc-view-switch" role="group" aria-label="契约视图">
      <button type="button" aria-pressed="true">契约配置</button>
      <button type="button" disabled>契约预览</button>
    </div>
    <div className="pc-body">
      <section className="pc-source">
        <div className="pc-heading"><strong>数据来源</strong>{!props.configurationReadOnly && recommendation(props.disabled)}</div>
        {sourceControls}
      </section>
      {!props.configurationReadOnly && problem && row && <BatchProblem row={row} controller={batch} onClose={onClose} disabled={props.disabled} />}
    </div>
    {(props.onCancelConfiguration || props.configurationReadOnly || !problem || !row) && <div className="pc-footer"><div className="pc-actions">
      {props.onCancelConfiguration && <Button disabled={props.disabled} onClick={props.onCancelConfiguration}>取消编辑</Button>}
      {props.configurationReadOnly ? <Button disabled={props.disabled} onClick={props.onEditConfiguration}>编辑配置</Button>
        : !problem || !row ? props.taskAction ?? direct(props.disabled) : null}
    </div></div>}
  </div>

  /** 单份生成与批量生成均按实际审阅的工作区草稿确认。 */
  async function confirm(draftId: string): Promise<void> {
    if (!draftId || draftId !== row?.entry?.draftId) throw new Error('草稿已更新，请重新打开预览。')
    await onConfirmContract({ selections: [{ target, draftId }], usage })
  }

  /** 放弃后通过刷新后的步骤快照展示同一接口的待生成状态。 */
  async function discard(): Promise<void> {
    await onConfirmContract({ discardContract: target })
    onClose()
  }

  return <ContractDrawer {...props} source={source} recommendation={recommendation} autoGenerate={direct}
    cached={row?.entry} resetPreview={row?.changed} flushAnswers={batch.flushAnswers}
    onSaveAnswers={(id, decisions) => batch.saveAnswers(target, id, decisions)}
    onDraft={result => batch.accept(result, [target])}
    onConfirm={confirm} onDiscard={props.saved ? discard : undefined} />
}

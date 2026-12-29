import { useState, type ComponentProps, type ReactElement } from 'react'
import { Alert, Button, Input } from 'antd'
import { AimOutlined, BulbOutlined, RightOutlined } from '@ant-design/icons'
import type { PlanningBatch, SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import ContractDrawer from './ContractDrawer'
import { sameResources } from './planningSources'
import type { BatchRow } from './planningBatch'
import type { PlanningBatchController } from './usePlanningBatch'

type Props = Omit<ComponentProps<typeof ContractDrawer>, 'source' | 'onConfirm' | 'onDiscard' | 'cached' | 'onDraft' | 'resetPreview' | 'onSaveAnswers' | 'flushAnswers'> & {
  source: SourceChoice | null
  batch: PlanningBatchController
  sourceBatch: PlanningBatchController
  sourceRow?: BatchRow
  row?: BatchRow
  issue: string
  usage: string
  onContractResult: (batch: PlanningBatch) => void
  onConfirmContract: (value: Record<string, unknown>) => Promise<void>
}

/** 复用单接口抽屉审阅批量结果。第三步支持对当前来源提出修改意见。 */
export function InventoryDrawer({ batch, row, sourceBatch, sourceRow, issue, usage, source, onContractResult, onConfirmContract, ...props }: Props): ReactElement | null {
  const { item, onClose, createTable, sourceControls } = props
  const target = item.name
  const entry = sourceRow?.entry
  const [editing, setEditing] = useState(false)
  const [feedback, setFeedback] = useState('')
  const current = sourceBatch.recommendation?.name === target ? sourceBatch.recommendation : undefined
  const loading = (!!current && sourceBatch.work === 'recommend') || sourceBatch.target === target
  const canRevise = !!source && (!!entry?.matchId || !sourceRow?.missingSource) &&
    (source.kind === 'compose' || !!source.tables?.length || !!source.operationId)

  /** 已有方案可直接补充修改意见，无需清空资源重新匹配。 */
  const recommendation = (locked: boolean): ReactElement => {
    if (canRevise) return <Button type="link" size="small" icon={<AimOutlined />}
      aria-expanded={editing} disabled={locked || sourceBatch.locked || createTable}
      onClick={() => setEditing(!editing)}>{editing ? '收起修改' : 'AI 修改来源'}</Button>
    return <div className="pc-recommend">
      {current?.error && <small role="alert">{current.error}</small>}
      <Button type="link" size="small" icon={<AimOutlined />} loading={loading} aria-busy={loading}
        disabled={!loading && (locked || sourceBatch.locked || !!createTable || !sourceRow?.missingSource)}
        onClick={() => sourceRow && sourceBatch.recommend(sourceRow)}>
        {loading ? sourceBatch.sourceStage + '…' : 'AI 推荐来源'}
      </Button>
    </div>
  }
  // 只有实际资源匹配时才展示本次推荐依据。
  const bind = props.onBindSource
  const matched = entry?.status === 'matched' && sameResources(source, entry.source)
  const controls = <>
    {sourceControls}
    {!createTable && bind && matched && entry.reason && <details className="pc-usage-reason" key={entry.reason}>
      <summary>
        <BulbOutlined aria-hidden="true" />
        <strong>推荐理由</strong>
        <RightOutlined className="pc-reason-arrow" aria-hidden="true" />
      </summary>
      <div>{entry.reason}</div>
    </details>}
    {bind && !createTable && canRevise && editing && sourceRow && <section className="pc-source-feedback">
      <label htmlFor="planning-source-feedback"><strong>来源修改意见</strong></label>
      <Input.TextArea id="planning-source-feedback" spellCheck={false} value={feedback}
        disabled={props.disabled} maxLength={4000} autoSize={{ minRows: 2, maxRows: 8 }}
        placeholder="例如，保留商品表，同时选择分类表来获取分类名称。"
        onChange={event => setFeedback(event.target.value)} />
      {current?.error && <Alert showIcon type="warning" message={current.error} />}
      <div className="pc-actions">
        <Button disabled={props.disabled} onClick={() => { setEditing(false); setFeedback('') }}>取消</Button>
        <Button type="primary" loading={loading} disabled={props.disabled || !feedback.trim()}
          onClick={() => sourceBatch.recommend(sourceRow, feedback)}>按意见修改</Button>
      </div>
    </section>}
  </>
  // 仅首次选源使用精简表单，后续修改直接复用配置页中的同一组选源控件。
  if (props.sourceOnly && !createTable && source?.kind !== 'compose') {
    return <div className="planning-contract-drawer planning-contract-inline">
      <div className="pc-body">
        <section className="pc-source">
          <div className="pc-heading"><strong>数据来源</strong>{recommendation(props.disabled)}</div>
          {controls}
          {issue && entry?.status === 'failed' && <Alert type="error" message={entry.error || '匹配失败，请重试。'} />}
        </section>
      </div>
    </div>
  }
  if (!source) return <Alert type="warning" showIcon message="请在契约配置中选择数据来源。" />

  /** 自动保存失败时，重试前核对草稿版本。 */
  async function confirm(draftId: string): Promise<void> {
    if (!draftId || draftId !== row?.entry?.draftId || row.changed) throw new Error('契约版本或来源已变化，请刷新进度。')
    await onConfirmContract({ selections: [{ target, draftId }], usage })
  }

  /** 放弃后通过刷新后的步骤快照展示同一接口的待生成状态。 */
  async function discard(): Promise<void> {
    await onConfirmContract({ discardContract: target })
    onClose()
  }

  return <ContractDrawer {...props} sourceControls={controls} source={source} recommendation={props.onBindSource ? recommendation : undefined}
    cached={props.sourceOnly || props.onRebind ? undefined : row?.entry} resetPreview={row?.changed} flushAnswers={batch.flushAnswers}
    onSaveAnswers={(id, decisions) => batch.saveAnswers(target, id, decisions)}
    onDraft={async result => {
      batch.accept(result, [target])
      onContractResult(result)
      await batch.saveResults(result, [target])
    }}
    onConfirm={confirm} onDiscard={props.saved ? discard : undefined} />
}

import { useState, type ComponentProps, type ReactElement } from 'react'
import { Alert, Button, Input } from 'antd'
import { AimOutlined, BulbOutlined, RightOutlined } from '@ant-design/icons'
import type { SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import ContractDrawer from './ContractDrawer'
import { sameResources } from './planningSources'
import type { BatchRow } from './planningBatch'
import type { PlanningBatchController } from './usePlanningBatch'

type Props = Omit<ComponentProps<typeof ContractDrawer>, 'source' | 'onConfirm' | 'onDiscard' | 'cached' | 'onDraft' | 'resetPreview' | 'onSaveAnswers' | 'flushAnswers'> & {
  source: SourceChoice | null
  batch: PlanningBatchController
  row?: BatchRow
  issue: string
  usage: string
  onConfirmContract: (value: Record<string, unknown>) => Promise<void>
}

/** 复用单接口抽屉审阅批量结果。第三步支持按当前来源和使用规则提出修改意见。 */
export function InventoryDrawer({ batch, row, issue, usage, source, onConfirmContract, ...props }: Props): ReactElement | null {
  const { item, onClose, createTable, sourceControls } = props
  const target = item.name
  const entry = row?.entry
  const [editing, setEditing] = useState(false)
  const [feedback, setFeedback] = useState('')
  const current = batch.recommendation?.name === target ? batch.recommendation : undefined
  const loading = (!!current && batch.work === 'recommend') || (batch.target === target && !!props.onBindSource)
  const canRevise = !!source && (!!entry?.matchId || !row?.missingSource) &&
    (source.kind === 'compose' || !!source.tables?.length || !!source.operationId)

  /** 已有方案可直接补充修改意见，无需清空资源重新匹配。 */
  const recommendation = (locked: boolean): ReactElement => {
    if (canRevise) return <Button type="link" size="small" icon={<AimOutlined />}
      aria-expanded={editing} disabled={locked || batch.locked || createTable}
      onClick={() => setEditing(!editing)}>{editing ? '收起修改' : 'AI 修改来源'}</Button>
    return <div className="pc-recommend">
      {current?.error && <small role="alert">{current.error}</small>}
      <Button type="link" size="small" icon={<AimOutlined />} loading={loading} aria-busy={loading}
        disabled={!loading && (locked || batch.locked || !!createTable || !row?.missingSource)}
        onClick={() => row && batch.recommend(row)}>
        {loading ? batch.sourceStage + '…' : 'AI 推荐来源'}
      </Button>
    </div>
  }
  // 使用规则随接口绑定保存，只有实际资源匹配时才展示本次推荐依据。
  const bind = props.onBindSource
  const matched = entry?.status === 'matched' && sameResources(source, entry.source)
  const ready = source && source.kind !== 'compose' && (!!source.tables?.length || !!source.operationId)
  const approval = bind && !createTable && !(canRevise && editing) && row?.selectable === 'approve'
    ? <div className="pc-actions">
        <Button type="primary" disabled={props.disabled} onClick={() => batch.approveSources([row])}>
          确认来源
        </Button>
      </div> : undefined
  const controls = <>
    {sourceControls}
    {bind && source?.kind === 'compose' && issue && entry?.question && batch.target !== target &&
      <Alert type="warning" showIcon message={entry.question} />}
    {bind && matched && entry.reason && <details className="pc-usage-reason" key={entry.reason}>
      <summary>
        <BulbOutlined aria-hidden="true" />
        <strong>推荐理由</strong>
        <RightOutlined className="pc-reason-arrow" aria-hidden="true" />
      </summary>
      <div>{entry.reason}</div>
    </details>}
    {bind && source && ready && !createTable && <section className="pc-usage-rules">
      <label htmlFor="planning-usage-rules"><strong>数据使用规则</strong></label>
      <Input.TextArea id="planning-usage-rules" spellCheck={false} value={source.usageRules || ''} disabled={props.disabled}
        maxLength={2000} autoSize={{ minRows: 3, maxRows: 10 }} showCount
        placeholder="先写取数方式，再说明查询条件、联表字段、API 传参和取值路径。"
        onChange={event => bind({ ...source, usageRules: event.target.value })} />
    </section>}
    {bind && !createTable && canRevise && editing && row && <section className="pc-usage-rules">
      <label htmlFor="planning-source-feedback"><strong>来源修改意见</strong></label>
      <Input.TextArea id="planning-source-feedback" spellCheck={false} value={feedback}
        disabled={props.disabled} maxLength={4000} autoSize={{ minRows: 2, maxRows: 8 }}
        placeholder="例如，保留商品表，改用分类接口获取分类名称，并更新取数规则。"
        onChange={event => setFeedback(event.target.value)} />
      {current?.error && <Alert showIcon type="warning" message={current.error} />}
      <div className="pc-actions">
        <Button disabled={props.disabled} onClick={() => { setEditing(false); setFeedback('') }}>取消</Button>
        <Button type="primary" loading={loading} disabled={props.disabled || !feedback.trim()}
          onClick={() => batch.recommend(row, feedback)}>按意见修改</Button>
      </div>
    </section>}
  </>
  // 第三步只展示选源、编排和建表，契约预览及生成统一留在第四步。
  if (props.onBindSource && !createTable && source?.kind !== 'compose') {
    return <div className="planning-contract-drawer planning-contract-inline">
      <div className="pc-body">
        <section className="pc-source">
          <div className="pc-heading"><strong>数据来源</strong>{recommendation(props.disabled)}</div>
          {controls}
          {approval}
          {batch.target !== target && issue && entry?.status === 'question' && <p role="status">{entry.question}</p>}
          {issue && entry?.status === 'failed' && <Alert type="error" message={entry.error || '匹配失败，请重试。'} />}
        </section>
      </div>
    </div>
  }
  if (!source || (!props.onBindSource && issue)) {
    return <Alert type="warning" showIcon message="请返回「数据来源」核对该接口的绑定。" />
  }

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

  return <ContractDrawer {...props} sourceControls={controls} sourceApproval={approval} source={source} recommendation={props.onBindSource ? recommendation : undefined}
    cached={props.onBindSource ? undefined : row?.entry} resetPreview={row?.changed} flushAnswers={batch.flushAnswers}
    onSaveAnswers={(id, decisions) => batch.saveAnswers(target, id, decisions)}
    onDraft={result => batch.accept(result, [target])}
    onConfirm={confirm} onDiscard={props.saved ? discard : undefined} />
}

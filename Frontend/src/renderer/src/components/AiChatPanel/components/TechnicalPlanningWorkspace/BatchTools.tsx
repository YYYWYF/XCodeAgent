import { type ReactElement } from 'react'
import { Alert, Button, Checkbox, Popconfirm } from 'antd'
import { AimOutlined, ReloadOutlined, ThunderboltOutlined } from '@ant-design/icons'
import type { PlanningBatch } from '../../../../service/technicalPlanningConfiguration'
import { isSelected, type BatchRow } from './planningBatch'
import { inferredFields } from './ContractQuestions'
import type { PlanningBatchController } from './usePlanningBatch'
import './BatchTools.less'

type Props = {
  matches: PlanningBatchController
  contracts: PlanningBatchController
  rows: BatchRow[]
  disabled: boolean
  canGenerate: boolean
  onStart: (mode: PlanningBatch['mode'], rows: BatchRow[]) => void
}

/** 两个入口共享选择，仅当操作涉及的队列有未完成任务时才提示替换。 */
function StartButton({ mode, count, disabled, replacing, onStart }: {
  mode: PlanningBatch['mode']
  count: number
  disabled: boolean
  replacing: boolean
  onStart: () => void
}): ReactElement {
  const match = mode === 'match'
  const locked = disabled || !count
  const button = <Button disabled={locked} type={match ? 'default' : 'primary'}
    icon={match ? <AimOutlined /> : <ThunderboltOutlined />}
    title={match ? '只匹配所选接口中缺少的来源' : '自动匹配缺少的来源，再生成并保存契约'}
    onClick={locked || replacing ? undefined : onStart}>
    {match ? '匹配数据源' : '批量生成契约'}
    {!!count && <span className="pb-number">{count}</span>}
  </Button>
  if (locked || !replacing) return button
  return <Popconfirm overlayClassName="planning-batch-prompt" placement="bottomRight"
    title="新批次将替换未完成的队列，保留已生成的契约和待处理问题。"
    okText={match ? '开始匹配' : '开始生成'} cancelText="取消" onConfirm={onStart}>{button}</Popconfirm>
}

/** 统一展示选中接口数与缺失来源数。未保存草稿只允许重试保存，不参与生成。 */
export function BatchTools({ matches, contracts, rows, disabled, canGenerate, onStart }: Props): ReactElement {
  const locked = disabled || matches.locked || contracts.locked
  const selected = rows.filter(row => isSelected(row, contracts.selection))
  const missing = selected.filter(row => row.selectable === 'match')
  const generating = selected.filter(row => row.selectable !== 'confirm')
  const retry = selected.filter(row => row.selectable === 'confirm')
  const inferred = retry.filter(row => inferredFields(row.entry?.contract).length)
  const replacingMatches = !!missing.length && !!matches.remaining.length
  const hint = !rows.length ? '暂无可批量处理的接口'
    : !canGenerate ? '请先填写孺牛审批用途'
    : !selected.length ? '生成契约时自动匹配缺少的来源'
    : missing.length ? missing.length + ' 项将自动匹配来源'
    : retry.length ? retry.length + ' 项可重试保存' : '已配置来源'
  return <section className="pb-tools" aria-label="批量处理接口">
    <div className="pb-actions">
      <div className="pb-selection">
        <Checkbox disabled={locked || !rows.length} checked={!!rows.length && selected.length === rows.length}
          indeterminate={!!selected.length && selected.length < rows.length}
          onChange={event => contracts.toggle(rows, event.target.checked)}>全选</Checkbox>
        <span className="pb-count" role="status">已选 <strong>{selected.length}</strong> / {rows.length}</span>
        <span className="pb-hint">{hint}</span>
        {!!selected.length && <Button size="small" type="link" disabled={locked}
          onClick={() => contracts.toggle(selected, false)}>清空</Button>}
      </div>
      <div className="pb-buttons">
        {!!retry.length && <Button icon={<ReloadOutlined />} disabled={locked}
          onClick={() => contracts.confirm(retry)}>重试保存 {retry.length}</Button>}
        <StartButton mode="match" count={missing.length} disabled={locked} replacing={replacingMatches}
          onStart={() => onStart('match', missing)} />
        <StartButton mode="generate" count={generating.length} disabled={locked || !canGenerate}
          replacing={replacingMatches || !!contracts.remaining.length} onStart={() => onStart('generate', generating)} />
      </div>
    </div>
    {!!inferred.length && <Alert type="warning" showIcon message={`已选契约中有 ${inferred.length} 份含推断生成字段，开发阶段需落实来源或实现逻辑。`}
      description={inferred.map(row => row.target + '（' + inferredFields(row.entry?.contract).join('、') + '）').join('、')} />}
  </section>
}

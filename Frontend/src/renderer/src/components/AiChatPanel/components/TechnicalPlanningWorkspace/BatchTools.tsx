import { type ReactElement } from 'react'
import { Alert, Button, Checkbox, Popconfirm } from 'antd'
import { CheckOutlined, ThunderboltOutlined } from '@ant-design/icons'
import type { PlanningBatch } from '../../../../service/technicalPlanningConfiguration'
import { isSelected, type BatchRow } from './planningBatch'
import { inferredFields } from './ContractQuestions'
import type { PlanningBatchController } from './usePlanningBatch'
import './BatchTools.less'

type Props = {
  controller: PlanningBatchController
  rows: BatchRow[]
  disabled: boolean
}

type StartProps = Props & { mode: PlanningBatch['mode']; onStart?: (target: string) => void }

/** 批量生成前提示用户确认替换未完成队列。 */
export function StartButton({ controller, rows, mode, disabled, onStart }: StartProps): ReactElement {
  const locked = disabled || controller.locked || !rows.length
  const replacing = !!controller.remaining.length
  const prompt = !locked && replacing
  const matching = mode === 'match'
  const tip = matching ? (rows.length ? '匹配所选接口的数据来源。' : '请先勾选要匹配的接口。') : rows.length ? '使用已确认的数据来源生成契约草稿。' : '请先勾选要生成的接口。'
  /** 用户明确点击后才派发本次范围。 */
  const start = (): void => {
    if (locked) return
    onStart?.(rows[0].target)
    controller.run(mode, rows)
  }
  const button = <Button disabled={locked} type="primary"
    icon={<ThunderboltOutlined />}
    title={tip} onClick={prompt ? undefined : start}>
    {matching ? 'AI 批量匹配来源' : 'AI 批量生成契约'}
    {rows.length > 0 && <span className="pb-number">{rows.length}</span>}
  </Button>
  if (!prompt) return button
  return <Popconfirm overlayClassName="planning-batch-prompt" placement="bottomRight"
    title="新批次将替换未完成的队列，保留已有草稿和问题。"
    okText={matching ? '开始匹配' : '开始生成'} cancelText="取消" onConfirm={start}>{button}</Popconfirm>
}

/** 切换同类勾选，分别处理待生成和待确认项。 */
function SelectGroup({ controller, rows, disabled, label }: Props & { label: string }): ReactElement | null {
  if (!rows.length) return null
  const selected = rows.filter(row => isSelected(row, controller.selection)).length
  return <Checkbox checked={selected === rows.length} indeterminate={selected > 0 && selected < rows.length}
    disabled={disabled || controller.locked} onChange={e => controller.toggle(rows, e.target.checked)}>
    {label}
  </Checkbox>
}

/** 目录内展示可批量处理的选项，生成与确认分别选中。 */
export function BatchTools({ controller, rows, disabled, onStart, sourcing }: Props & {
  sourcing?: boolean
  onStart: (target: string) => void
}): ReactElement | null {
  const { selection, locked } = controller
  const generate = rows.filter(row => row.selectable === 'generate')
  const confirm = rows.filter(row => row.selectable === 'confirm')
  const selected = rows.filter(row => isSelected(row, selection))
  const generating = selected.filter(row => row.selectable === 'generate')
  const confirming = selected.filter(row => row.selectable === 'confirm')
  const inferred = confirming.filter(row => inferredFields(row.entry?.contract).length)
  const showActions = !!generate.length || !!confirm.length
  if (locked) return null
  if (sourcing) {
    const pending = rows.filter(row => row.selectable === 'match')
    const approvals = rows.filter(row => row.selectable === 'approve')
    const matching = selected.filter(row => row.selectable === 'match')
    const approving = selected.filter(row => row.selectable === 'approve')
    return <section className="pb-tools" aria-label="批量匹配数据来源">
      {!pending.length && !approvals.length ? <small>当前没有待处理的来源</small> : <div className="pb-actions">
        <div className="pb-selection">
          <SelectGroup controller={controller} rows={pending} disabled={disabled} label="全选待匹配" />
          <SelectGroup controller={controller} rows={approvals} disabled={disabled} label="全选待确认" />
        </div>
        <div className="pb-buttons">
          {!!pending.length && (!approving.length || !!matching.length) &&
            <StartButton controller={controller} rows={matching} disabled={disabled} mode="match" onStart={onStart} />}
          {!!approvals.length && (!matching.length || !!approving.length) &&
            <Button type="primary" icon={<CheckOutlined />} disabled={disabled || !approving.length}
              onClick={() => controller.approveSources(approving)}>
              确认所选来源{!!approving.length && <span className="pb-number">{approving.length}</span>}
            </Button>}
        </div>
      </div>}
    </section>
  }
  if (!showActions) return <div className="pb-tools"><small>当前没有可批量处理的接口</small></div>
  return <section className="pb-tools" aria-label="批量处理接口">
    <div className="pb-actions">
      <div className="pb-selection">
        <SelectGroup controller={controller} rows={generate} disabled={disabled} label="全选待生成" />
        <SelectGroup controller={controller} rows={confirm} disabled={disabled} label="全选待确认" />
        {!!selected.length && <Button type="link" size="small" disabled={disabled || controller.locked}
          onClick={() => controller.toggle(selected, false)}>清除已选</Button>}
      </div>
      <div className="pb-buttons">
        {!!generate.length && (!confirming.length || !!generating.length) &&
          <StartButton controller={controller} rows={generating} disabled={disabled} mode="generate" onStart={onStart} />}
        {!!confirm.length && (!!confirming.length || !generate.length) &&
          <Button icon={<CheckOutlined />} type={generating.length ? 'default' : 'primary'}
            disabled={disabled || controller.locked || !confirming.length} onClick={() => controller.confirm(confirming)}>
            确认所选契约{!!confirming.length && <span className="pb-number">{confirming.length}</span>}
          </Button>}
      </div>
    </div>
    {!!inferred.length && <Alert type="warning" showIcon message={`已选契约中有 ${inferred.length} 份含推断生成字段，开发阶段需落实来源或实现逻辑。`}
      description={inferred.map(row => row.target + '（' + inferredFields(row.entry?.contract).join('、') + '）').join('、')} />}
  </section>
}

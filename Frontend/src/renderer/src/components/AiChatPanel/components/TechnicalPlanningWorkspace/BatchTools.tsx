import { useState, type ReactElement } from 'react'
import { Alert, Button, Checkbox, Input, Popconfirm } from 'antd'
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

type StartProps = Props & { mode: PlanningBatch['mode']; single?: boolean; onStart?: (target: string) => void }

/** 单接口和批量操作共用未完成队列的替换提示。 */
export function StartButton({ controller, rows, mode, disabled, single, onStart }: StartProps): ReactElement {
  const locked = disabled || controller.locked || !rows.length
  const replacing = !!controller.remaining.length
  const prompt = !locked && replacing
  const tip = single ? '先匹配缺少的来源，再生成当前接口的契约草稿。'
    : rows.length ? '沿用已选来源，自动匹配其余接口。生成后由你确认。' : '请先勾选要生成的接口。'
  /** 用户明确点击后才派发本次范围。 */
  const start = (): void => {
    if (locked) return
    onStart?.(rows[0].target)
    controller.run(mode, rows)
  }
  const button = <Button disabled={locked} type="primary"
    icon={<ThunderboltOutlined />}
    title={tip} onClick={prompt ? undefined : start}>
    {single ? 'AI 生成契约' : 'AI 批量生成契约'}
    {!single && rows.length > 0 && <span className="pb-number">{rows.length}</span>}
  </Button>
  if (!prompt) return button
  return <Popconfirm overlayClassName="planning-batch-prompt" placement="bottomRight"
    title="新批次将替换未完成的队列，保留已有草稿和问题。"
    okText="开始生成" cancelText="取消" onConfirm={start}>{button}</Popconfirm>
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
export function BatchTools({ controller, rows, disabled, onStart }: Props & {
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

/** 来源为空或已失效时保留追问，可补充意见再匹配，或返回列表手动选源。 */
export function BatchProblem({ row, controller, onClose, disabled }: {
  row: BatchRow
  controller: PlanningBatchController
  onClose: () => void
  disabled?: boolean
}): ReactElement {
  const [feedback, setFeedback] = useState('')
  /** 只有用户主动重新匹配时才移除失效的具体引用，继续遵守手动指定的来源类型。 */
  function rematch(): void {
    const source = row.source ? { kind: row.source.kind } : null
    const prior = row.entry?.question
    const instruction = [feedback, prior && '上次待澄清的问题：' + prior].filter(Boolean).join('\n').slice(0, 4000)
    controller.retry({ target: row.target, source }, instruction)
    onClose()
  }
  return <div className="planning-batch-question pi-inline-problem">
    <Alert showIcon type={row.entry?.error ? 'error' : 'warning'}
      message={row.entry?.problemKind === 'unmatched' ? '未匹配到合适的数据源' : row.entry?.error ? '生成失败' : '请核对数据来源'}
      description={row.entry?.question || row.entry?.error} />
    <Input.TextArea aria-label="补充匹配要求" disabled={disabled || controller.locked} maxLength={4000}
      autoSize={{ minRows: 3, maxRows: 7 }} placeholder="例如使用库存服务，按商品编码查询可用数量"
      value={feedback} onChange={e => setFeedback(e.target.value)} />
    <Button type="primary" disabled={disabled || controller.locked} onClick={rematch}>重新匹配并生成契约</Button>
  </div>
}

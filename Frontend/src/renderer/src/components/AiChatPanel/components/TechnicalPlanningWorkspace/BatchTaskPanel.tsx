import type { ReactElement } from 'react'
import { Alert, Button, Popover, Progress } from 'antd'
import { CheckCircleOutlined, ClockCircleOutlined, CloseOutlined, DownOutlined,
  ExclamationCircleOutlined, LoadingOutlined, RightOutlined } from '@ant-design/icons'
import { entryFor, type BatchRow } from './planningBatch'
import type { PlanningBatchController } from './usePlanningBatch'
import './BatchTaskPanel.less'

type Props = {
  sourcing?: boolean
  controller: PlanningBatchController
  rows: Map<string, BatchRow>
  confirmed: Set<string>
  disabled: boolean
  open: boolean
  onOpenChange: (open: boolean) => void
  onPick: (name: string) => void
}

const taskLabels = {
  queued: '排队中', running: '生成中', interrupted: '已中断', matched: '已匹配',
  ready: '待确认', question: '待处理', failed: '失败', confirmed: '已确认', changed: '待更新'
}

/** 用已落盘的批次和当前执行项展示任务，收起浮层时只改变可见性。 */
export function BatchTaskPanel({ sourcing, controller, rows, confirmed, disabled, open, onOpenChange, onPick }: Props): ReactElement | null {
  const { batch, work, running, target, remaining, needsRead, error, locked, pausing } = controller
  const processing = work === 'generate' || work === 'match'
  const active = processing || work === 'retry' || !!running
  const tasks = (batch?.order || []).map(name => {
    const entry = entryFor(batch, name)
    const status: keyof typeof taskLabels = active && target === name ? 'running' : confirmed.has(name) ? 'confirmed'
      : sourcing && rows.get(name)?.selectable === 'approve' ? 'ready'
      : sourcing && entry?.status === 'matched' ? 'question'
      : rows.get(name)?.changed ? 'changed' : entry?.status || 'changed'
    return { name, status }
  })
  if (!tasks.length && !active && !needsRead && !error) return null
  const completed = tasks.filter(({ status }) => status !== 'queued' && status !== 'running' && status !== 'interrupted').length
  const successful = tasks.filter(({ status }) => status === 'matched' || (!sourcing && status === 'ready') || status === 'confirmed').length
  const failed = tasks.filter(({ status }) => status === 'failed')
  const pending = tasks.filter(({ status }) => status === 'question' || status === 'changed' || (sourcing && status === 'ready'))
  const canResume = !!batch && !!remaining.length && !needsRead && !active
  const result = tasks.find(({ status }) => status === 'ready') || pending[0] || failed[0] || tasks[0]
  const retryRows = failed.flatMap(({ name }) => {
    const row = rows.get(name)
    return row ? [{ target: row.target, source: row.source }] : []
  })
  const title = sourcing ? '匹配数据来源' : '生成契约'
  const label = needsRead ? '需刷新任务' : active ? (work === 'retry' ? '重试中' : sourcing ? controller.sourceStage : '生成中')
    : canResume ? '任务已暂停' : failed.length ? `${failed.length} 项失败`
      : pending.length ? `${pending.length} 项待处理` : error ? '任务异常' : '任务已完成'
  const content = <section className="planning-task-panel" aria-label={sourcing ? '来源匹配任务队列' : '契约任务队列'}>
    <header>
      <strong>{title}</strong>
      <Button type="text" size="small" icon={<CloseOutlined />} aria-label="收起任务"
        onClick={() => onOpenChange(false)} />
    </header>
    {!!tasks.length && <>
      <Progress percent={Math.round(completed / tasks.length * 100)} showInfo={false} size="small" />
      <div className="ptq-counts"><span>已处理 {completed} / {tasks.length}</span>
        <span>成功 {successful} · 待处理 {pending.length} · 失败 {failed.length}</span></div>
      <ul className="ptq-list">
        {tasks.map(({ name, status }) => <li key={name}>
          <button type="button" disabled={disabled} onClick={() => onPick(name)} title={name}>
            <span className="ptq-name">{name}</span>
            <span className="ptq-state" data-status={status}>
              {status === 'running' && <LoadingOutlined spin />}
              {sourcing && status === 'running' ? controller.sourceStage : taskLabels[status]}
            </span>
            <RightOutlined aria-hidden="true" />
          </button>
        </li>)}
      </ul>
    </>}
    {error && <Alert showIcon type="error" message={error} />}
    <footer>
      {active && <small>收起后继续执行</small>}
      {!active && successful > 0 && <small>{sourcing ? '已确认的来源将随第三步提交' : '已生成的契约可按需确认'}</small>}
      {(needsRead || !!running) && <Button size="small" disabled={disabled || !!work}
        onClick={() => controller.refresh()}>刷新进度</Button>}
      {processing && remaining.length > 1 &&
        <Button size="small" disabled={disabled || pausing} onClick={controller.pause}>
          {pausing ? '本项结束后暂停…' : '暂停'}
        </Button>}
      {canResume && batch && <Button size="small" type="primary" disabled={disabled || locked}
        onClick={() => controller.run(batch.mode)}>{sourcing ? '继续匹配' : '继续生成'}</Button>}
      {!active && !remaining.length && !!retryRows.length && <Button size="small" type="primary"
        disabled={disabled || locked} onClick={() => controller.retryFailed(retryRows)}>重试失败项</Button>}
      {!active && result && <Button size="small" type="link" disabled={disabled}
        onClick={() => onPick(result.name)}>查看结果</Button>}
    </footer>
  </section>
  return <Popover trigger="click" open={open} onOpenChange={onOpenChange} placement="bottomRight"
    overlayClassName="planning-task-popover" content={content}>
    <Button className="ptq-trigger" type="text" aria-expanded={open}
      icon={active ? <LoadingOutlined spin /> : failed.length || pending.length || needsRead || error
        ? <ExclamationCircleOutlined /> : canResume ? <ClockCircleOutlined /> : <CheckCircleOutlined />}>
      {label}{active && !!tasks.length ? ` ${completed} / ${tasks.length}` : ''} <DownOutlined />
    </Button>
  </Popover>
}

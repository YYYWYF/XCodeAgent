import type { ReactElement } from 'react'
import { Alert, Button, Popover, Progress } from 'antd'
import { CheckCircleOutlined, ClockCircleOutlined, CloseOutlined, DownOutlined,
  ExclamationCircleOutlined, LoadingOutlined, RightOutlined } from '@ant-design/icons'
import { entryFor, type BatchRow } from './planningBatch'
import type { PlanningBatchController } from './usePlanningBatch'
import type { useBatchGeneration } from './useBatchGeneration'
import './BatchTaskPanel.less'

type Props = {
  sequence?: ReturnType<typeof useBatchGeneration>['sequence']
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
  ready: '已生成', question: '待处理', failed: '失败', saveFailed: '保存失败', confirmed: '已生成', changed: '待更新'
}

/** 用已落盘的批次和当前执行项展示任务，收起浮层时只改变可见性。 */
export function BatchTaskPanel({ sequence, sourcing, controller, rows, confirmed, disabled, open, onOpenChange, onPick }: Props): ReactElement | null {
  const { batch, work, running, target, remaining, needsRead, error, locked, pausing } = controller
  const processing = work === 'generate' || work === 'match'
  const active = sequence ? !sequence.paused && sequence.order.some(name => !confirmed.has(name))
    : processing || work === 'retry' || !!running
  // 串行生成每次只向后端提交一条，进度按整份选择展示，已处理项取实际结果。
  const tasks = (sequence?.order ?? batch?.order ?? []).map((name, index) => {
    const entry = sequence ? rows.get(name)?.entry : entryFor(batch, name)
    // 工作流保存成功与队列游标推进可能分两次渲染，已保存结果优先。
    const status: keyof typeof taskLabels = !sourcing && confirmed.has(name) ? 'confirmed'
      : sequence && index >= sequence.index
      ? index === sequence.index && active ? 'running' : 'queued'
      : active && (target === name || controller.generated.has(name)) ? 'running'
      : controller.saveRetries.has(name) ? 'saveFailed'
      : sourcing && !entry ? 'matched'
      : rows.get(name)?.changed ? 'changed' : entry?.status || 'changed'
    return { name, status }
  })
  if (!tasks.length && !active && !needsRead && !error) return null
  const completed = tasks.filter(({ status }) => status !== 'queued' && status !== 'running' && status !== 'interrupted').length
  const successful = tasks.filter(({ status }) => status === 'matched' || status === 'ready' || status === 'confirmed').length
  const failed = tasks.filter(({ status }) => status === 'failed' || status === 'saveFailed')
  const pending = tasks.filter(({ status }) => status === 'question' || status === 'changed')
  const canResume = sequence ? sequence.paused : !!batch && !!remaining.length && !needsRead && !active
  const result = pending[0] || tasks.find(task => task.status !== 'failed')
  const retryRows = failed.flatMap(({ name, status }) => {
    // 保存失败保留原草稿，从详情重试保存，无需再次调用生成。
    if (status === 'saveFailed') return []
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
          <button type="button" disabled={disabled || active || !!sequence || status === 'failed'} onClick={() => onPick(name)} title={name}>
            <span className="ptq-name">{name}</span>
            <span className="ptq-state" data-status={status}>
              {status === 'running' && <LoadingOutlined spin />}
              {sourcing && status === 'running' ? controller.sourceStage
                : status === 'question' && entryFor(batch, name)?.problemKind === 'conflict' ? '待决策' : taskLabels[status]}
            </span>
            {!active && !sequence && status !== 'failed' && <RightOutlined aria-hidden="true" />}
          </button>
        </li>)}
      </ul>
    </>}
    {error && <Alert showIcon type="error" message={error} />}
    <footer>
      {active && <small>收起后继续执行</small>}
      {!sequence && !active && successful > 0 && <small>{sourcing ? '已匹配的来源可修改' : '已生成的契约可修改'}</small>}
      {(needsRead || !!running) && <Button size="small" disabled={disabled || !!work}
        onClick={() => controller.refresh()}>刷新进度</Button>}
      {sequence && !sequence.paused && sequence.index + 1 < sequence.order.length &&
        <Button size="small" disabled={sequence.pausing} onClick={sequence.pause}>
          {sequence.pausing ? '本项结束后暂停…' : '暂停'}
        </Button>}
      {sequence?.paused && <Button size="small" type="primary" onClick={sequence.resume}>继续生成</Button>}
      {!sequence && processing && remaining.length > 1 &&
        <Button size="small" disabled={disabled || pausing} onClick={controller.pause}>
          {pausing ? '本项结束后暂停…' : '暂停'}
        </Button>}
      {!sequence && canResume && batch && <Button size="small" type="primary" disabled={disabled || locked}
        onClick={() => controller.run(batch.mode)}>{sourcing ? '继续匹配' : '继续生成'}</Button>}
      {!sequence && !active && !remaining.length && !!retryRows.length && <Button size="small" type="primary"
        disabled={disabled || locked} onClick={() => controller.retryFailed(retryRows)}>重试失败项</Button>}
      {!sequence && !active && result && <Button size="small" type="link" disabled={disabled}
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

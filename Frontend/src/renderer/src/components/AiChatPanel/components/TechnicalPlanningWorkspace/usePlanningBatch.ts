import { useEffect, useRef, useState } from 'react'
import { requestTechnicalConfiguration, type ContractDecisions, type PlanningBatch, type PlanningBatchTarget,
  type TechnicalConfigurationRequest } from '../../../../service/technicalPlanningConfiguration'
import { entryFor, remainingTargets, selectedDrafts, type BatchRow, type DraftSelection } from './planningBatch'

type Context = Parameters<typeof requestTechnicalConfiguration>[0]
type Work = PlanningBatch['mode'] | 'recommend' | 'read' | 'confirm' | 'retry'

/** 只接收 AG-UI 返回的工作区进度，不能用本地计数推断请求是否生效。 */
async function requestBatch(context: Context, request: TechnicalConfigurationRequest,
  onComposing?: (target: string) => void): Promise<PlanningBatch> {
  const result = await requestTechnicalConfiguration(context, request, onComposing)
  if (!result.batch) throw new Error('未能读取批量进度，请刷新后重试。')
  return result.batch
}

/** 管理选源和契约批次，工作区记录执行顺序，继续时只处理剩余项。 */
export function usePlanningBatch(context: Context, enabled: boolean,
  applySources: (batch: PlanningBatch, names: string[], initial: boolean) => void,
  confirmDrafts: (selections: DraftSelection[]) => Promise<void>, queueMode: PlanningBatch['mode'] = 'generate') {
  const [batch, setBatch] = useState<PlanningBatch>()
  const [selection, setSelection] = useState(new Map<string, string>())
  const [work, setWork] = useState<Work | undefined>(enabled ? 'read' : undefined)
  const [recommendation, setRecommendation] = useState<{ name: string; error?: string }>()
  const [target, setTarget] = useState('')
  const [composing, setComposing] = useState('')

  /** 只更新当前执行项的编排进度，切换步骤后忽略迟到的事件。 */
  function compositionProgress(alive: () => boolean): (name: string) => void {
    return name => { if (alive()) setComposing(name) }
  }
  const [error, setError] = useState('')
  const [needsRead, setNeedsRead] = useState(false)
  const [pausing, setPausing] = useState(false)
  const pauseRequested = useRef(false)
  const serial = useRef(0)
  const busy = useRef(false)
  const saves = useRef(Promise.resolve())
  const running = batch && Object.keys(batch.entries).find(key => entryFor(batch, key)?.status === 'running')
  const remaining = batch ? remainingTargets(batch) : []

  /** 放弃单份修订只清除对应暂存，已确认的来源和正文仍从清单读取。 */
  function discardRevision(row: BatchRow, restore: () => void): void {
    void perform('read', async alive => {
      const result = await requestBatch(context, { action: 'discardRevision', target: row.target,
        reviewId: row.entry?.review?.id, draftId: row.entry?.draftId })
      if (alive()) {
        accept(result, [])
        restore()
      }
    })
  }

  /** 切换接口时立即回显本地回答，串行暂存避免同轮较早的输入覆盖后续选择。 */
  function saveAnswers(target: string, reviewId: string, value: ContractDecisions): void {
    const decisions = { ...value, answers: value.answers.map(row => row.filter(text => text.trim())) }
    setBatch(previous => {
      const entry = entryFor(previous, target)
      if (!previous || !entry?.review || entry.review.id !== reviewId) return previous
      const updated = { ...entry, review: { ...entry.review, decisions } }
      return { ...previous, entries: { ...previous.entries, [target]: updated } }
    })
    const version = serial.current
    saves.current = saves.current.then(async () => {
      await requestBatch(context, { action: 'saveAnswers', target, reviewId, decisions })
    }).catch(() => {
      if (version === serial.current) setError('「' + target + '」的回答未能暂存，请刷新进度后核对。')
    })
  }

  /** 失焦保存与点击生成可能发生在同一轮事件，生成前等待最新一次暂存结束。 */
  function flushAnswers(): Promise<void> {
    return saves.current
  }

  /** 同一接口在多个页面只有一个勾选状态，生成勾选用空串，确认勾选绑定具体草稿标识。 */
  function toggle(rows: BatchRow[], checked: boolean): void {
    setSelection(previous => {
      const next = new Map(previous)
      for (const row of rows) {
        if (checked && row.selectable) next.set(row.target, row.selectable === 'approve' ? row.entry!.matchId! : row.selectable === 'confirm' ? row.entry!.draftId! : '')
        else next.delete(row.target)
      }
      return next
    })
  }

  /** 单接口操作只替换目标行的来源，避免批量回读覆盖其他手动调整。 */
  function accept(result: PlanningBatch, names: string[], initial = false): void {
    setBatch(result)
    applySources(result, names, initial)
    // 勾选确认只对当时看到的草稿有效。匹配来源不改变原本用于生成的勾选。
    setSelection(previous => {
      const next = new Map(previous)
      for (const [name, id] of previous) {
        const current = entryFor(result, name)
        if (id ? id !== (current?.matchId || current?.draftId) : current && !['matched', 'queued', 'running'].includes(current.status)) {
          next.delete(name)
        }
      }
      return next
    })
  }

  /** 提交成功后同步工作区的草稿清理规则，部分确认保留队列顺序，放弃项退出队列。 */
  function settleContracts(names: Set<string>, discarded: boolean): void {
    setBatch(previous => {
      if (!previous) return previous
      const entries = { ...previous.entries }
      for (const name of names) delete entries[name]
      const order = previous.order.filter(name => !discarded || !names.has(name))
      return order.some(name => Object.prototype.hasOwnProperty.call(entries, name))
        ? { ...previous, entries, order }
        : { ...previous, entries, order: [], batchId: '' }
    })
    setSelection(previous => new Map([...previous].filter(([name]) => !names.has(name))))
    setRecommendation(previous => previous && names.has(previous.name) ? undefined : previous)
  }

  /** 互斥执行，同一步骤卸载后立即停止派发，过期响应不会更新新清单。 */
  async function perform(kind: Work, run: (alive: () => boolean) => Promise<void>): Promise<void> {
    if (!enabled || busy.current) return
    busy.current = true
    pauseRequested.current = false
    const version = ++serial.current
    /** 切换步骤或应用时，丢弃上一个执行环境的返回。 */
    const alive = (): boolean => version === serial.current
    setWork(kind)
    setError('')
    setRecommendation(undefined)
    try {
      await saves.current
      if (alive()) await run(alive)
    } catch (cause) {
      if (!alive()) return
      setError(cause instanceof Error ? cause.message : '操作未完成，请刷新进度。')
      if (kind !== 'confirm') setNeedsRead(true)
    } finally {
      if (alive()) {
        setWork(undefined)
        setPausing(false)
        setTarget('')
        setComposing('')
        busy.current = false
      }
    }
  }

  /** 单项推荐不替换或推进批量任务。 */
  function recommend(row: BatchRow, feedback = ''): void {
    void perform('recommend', async alive => {
      const name = row.target
      setRecommendation({ name })
      setTarget(name)
      try {
        const result = await requestBatch(context, feedback.trim() && row.source ? {
          action: 'reviseSource', target: name, source: row.source, matchId: row.entry?.matchId, feedback: feedback.trim()
        } : {
          action: 'recommendSource', target: name, source: row.source, draftId: row.entry?.draftId
        }, compositionProgress(alive))
        if (!alive()) return
        accept(result, [name])
        toggle([row], false)
        setRecommendation(undefined)
      } catch (cause) {
        if (alive()) setRecommendation({ name, error: cause instanceof Error ? cause.message : '推荐失败，请重试。' })
      }
    })
  }

  /** 首次进入和断线核对都只读；读取成功后也不会自动开始下一项。 */
  function refresh(initial = false): void {
    void perform('read', async alive => {
      const result = await requestBatch(context, { action: 'readBatch', mode: queueMode })
      if (!alive()) return
      // 正常刷新不覆盖未提交的选源。发生断线时重新投影结果未明的接口。
      const names = Object.keys(result.entries).filter(name => {
        const before = entryFor(batch, name)
        const after = entryFor(result, name)
        return initial || !before || before.status !== after?.status || before.matchId !== after?.matchId || before.sourceConfirmed !== after?.sourceConfirmed || before.draftId !== after?.draftId ||
          JSON.stringify(before.source) !== JSON.stringify(after?.source)
      })
      accept(result, names, initial)
      setNeedsRead(false)
    })
  }

  useEffect(() => {
    if (enabled) refresh(true)
    return () => {
      serial.current++
      busy.current = false
    }
  }, [enabled, context.applicationId, context.workspaceRoot, context.workflow.threadId, queueMode])

  /** 保留在途请求，当前项回写后再暂停，避免重复消耗模型调用。 */
  function pause(): void {
    if (work !== 'generate' && work !== 'match') return
    pauseRequested.current = true
    setPausing(true)
  }

  /** 续跑前重新核对批次及在途结果，已完成的草稿、问题和失败均留给用户处理。 */
  function run(mode: PlanningBatch['mode'], rows?: BatchRow[]): void {
    if (rows && !rows.length) return
    void perform(mode, async alive => {
      let current = await requestBatch(context, rows
        ? { action: 'startBatch', mode, targets: rows.map(({ target, source }) => ({ target, source })) }
        : { action: 'readBatch', mode: queueMode })
      if (!alive()) return
      const prior = batch
      if (rows) toggle(rows, false)
      accept(current, rows ? current.order : remaining)
      if (!rows && (!prior || current.batchId !== prior.batchId || current.mode !== mode)) {
        setError('批次已变化，已刷新进度，请核对后继续。')
        return
      }
      if (Object.values(current.entries).some(entry => entry.status === 'running')) return
      for (const name of remainingTargets(current)) {
        if (!alive() || pauseRequested.current) return
        if (!remainingTargets(current).includes(name)) continue
        setTarget(name)
        current = await requestBatch(context, {
          action: 'processBatchItem', batchId: current.batchId, target: name, current
        }, compositionProgress(alive))
        if (!alive()) return
        accept(current, [name])
        const state = entryFor(current, name)?.status
        if (!state || state === 'queued' || state === 'running' || state === 'interrupted') {
          setNeedsRead(true)
          return
        }
      }
    })
  }

  /** 按原批次顺序重试失败项，保留已生成的草稿和待回答问题。 */
  function retryFailed(rows: PlanningBatchTarget[]): void {
    if (!rows.length || remaining.length) return
    void perform('retry', async alive => {
      let current = await requestBatch(context, { action: 'readBatch', mode: queueMode })
      if (!alive()) return
      if (current.batchId !== batch?.batchId || remainingTargets(current).length) {
        accept(current, [])
        setError('任务队列已更新，请核对后再重试。')
        return
      }
      for (const name of current.order) {
        const row = rows.find(candidate => candidate.target === name)
        if (!alive() || !row || entryFor(current, name)?.status !== 'failed') continue
        setTarget(name)
        current = await requestBatch(context, { action: 'retryBatchItem', mode: queueMode, ...row, feedback: '' }, compositionProgress(alive))
        if (alive()) accept(current, [name])
      }
    })
  }

  /** 单项与批量共用同一次确认动作，携带用户实际审阅的来源及规则。 */
  function approveSources(rows: BatchRow[]): void {
    const approvals = rows.flatMap(({ target, entry, source, selectable }) =>
      selectable === 'approve' && source && entry?.matchId ? [{ target, matchId: entry.matchId, source }] : [])
    if (!approvals.length || approvals.length !== rows.length) return
    void perform('confirm', async alive => {
      const result = await requestBatch(context, { action: 'confirmSources', approvals })
      if (!alive()) return
      accept(result, approvals.map(row => row.target))
      toggle(rows, false)
    })
  }

  /** 提交时从当前可确认集合再筛一次，排除已改来源、过期和未选草稿。 */
  function confirm(rows: BatchRow[]): void {
    const selected = selectedDrafts(rows, selection)
    if (!selected.length) return
    void perform('confirm', () => confirmDrafts(selected))
  }

  return {
    sourceStage: target && composing === target ? '生成编排中' : '匹配中',
    batch, work, error, recommend, recommendation, target: target || running, remaining, needsRead, running,
    selection, toggle, refresh, run, pause, pausing, confirm, approveSources, retryFailed, accept, saveAnswers, flushAnswers, discardRevision, settleContracts,
    locked: !!work || !!running || needsRead
  }
}

export type PlanningBatchController = ReturnType<typeof usePlanningBatch>

import { useEffect, useMemo, useRef, useState } from 'react'
import { requestTechnicalConfiguration, type ContractDecisions, type PlanningBatch, type PlanningBatchTarget,
  type TechnicalConfigurationRequest } from '../../../../service/technicalPlanningConfiguration'
import { entryFor, generatedDrafts, remainingTargets, retryableSaves, selectedDrafts, type BatchRow, type DraftSelection } from './planningBatch'

type Context = Parameters<typeof requestTechnicalConfiguration>[0]
type Work = PlanningBatch['mode'] | 'recommend' | 'read' | 'confirm' | 'retry'

type Continuation = {
  matched?: (snapshot: PlanningBatch) => void
  deferQuestions?: boolean
}

/** 只接收 AG-UI 返回的工作区进度，不能用本地计数推断请求是否生效。 */
async function requestBatch(context: Context, request: TechnicalConfigurationRequest): Promise<PlanningBatch> {
  const result = await requestTechnicalConfiguration(context, request)
  if (!result.batch) throw new Error('未能读取批量进度，请刷新后重试。')
  return result.batch
}

/** 管理选源和契约批次，工作区记录执行顺序，继续时只处理剩余项。 */
export function usePlanningBatch(context: Context, enabled: boolean,
  applySources: (batch: PlanningBatch, names: string[], initial: boolean) => void,
  confirmDrafts: (selections: DraftSelection[], snapshot: PlanningBatch) => Promise<void>, queueMode: PlanningBatch['mode'] = 'generate',
  onQuestion?: (name: string) => void,
  saveMatches?: (names: string[], snapshot: PlanningBatch) => Promise<void>, runningContract?: string) {
  const [batch, setBatch] = useState<PlanningBatch>()
  const [selection, setSelection] = useState(new Map<string, string>())
  const [work, setWork] = useState<Work | undefined>(enabled ? 'read' : undefined)
  const [recommendation, setRecommendation] = useState<{ name: string; error?: string }>()
  const [target, setTarget] = useState('')
  const [generationTargets, setGenerationTargets] = useState<Set<string>>()
  const [error, setError] = useState('')
  const [pendingDrafts, setPendingDrafts] = useState(new Map<string, string>())
  const [needsRead, setNeedsRead] = useState(false)
  const [pausing, setPausing] = useState(false)
  const pauseRequested = useRef(false)
  // 暂停后只允许同一批次继续后续动作。刷新、重新打开工作区不会自行发起生成。
  const continuation = useRef<{ id: string; next: Continuation }>()
  const serial = useRef(0)
  const busy = useRef(false)
  const saves = useRef(Promise.resolve())
  const running = batch && Object.keys(batch.entries).find(key => entryFor(batch, key)?.status === 'running')
  const remaining = batch ? remainingTargets(batch) : []

  /** 等待失焦暂存完成，仅取消当前队列、当前接口正在展示的问题。 */
  function cancelQuestion(target: string, restore: () => void): void {
    const questionId = entryFor(batch, target)?.questionId
    if (!questionId) return
    void perform('read', async alive => {
      const result = await requestBatch(context, { action: 'cancelQuestion', target, mode: queueMode, questionId })
      if (alive()) {
        accept(result, [])
        restore()
      }
    })
  }

  /** 放弃单份修订只清除对应暂存，已确认的来源和正文仍从清单读取。 */
  function discardRevision(target: string, restore: () => void): void {
    const entry = entryFor(batch, target)
    if (!entry?.revision) {
      restore()
      return
    }
    void perform('read', async alive => {
      const result = await requestBatch(context, { action: 'discardRevision', target,
        reviewId: entry.review?.id, draftId: entry.draftId })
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
        if (checked && row.selectable) next.set(row.target, row.selectable === 'confirm' ? row.entry!.draftId! : '')
        else next.delete(row.target)
      }
      return next
    })
  }

  /** 单接口操作只替换目标行的来源，避免批量回读覆盖其他手动调整。 */
  function accept(result: PlanningBatch, names: string[], initial = false): void {
    setBatch(result)
    if (names.length) applySources(result, names, initial)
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
  function settleContracts(names: Set<string>, discarded: boolean, keepSelection = false): void {
    setBatch(previous => {
      if (!previous) return previous
      const entries = { ...previous.entries }
      for (const name of names) delete entries[name]
      const order = previous.order.filter(name => !discarded || !names.has(name))
      return order.some(name => Object.prototype.hasOwnProperty.call(entries, name))
        ? { ...previous, entries, order }
        : { ...previous, entries, order: [], batchId: '' }
    })
    // 单独匹配后保留勾选，便于核对后直接生成。已失效的草稿版本不能保留。
    setSelection(previous => new Map([...previous].filter(([name, id]) => !names.has(name) || (keepSelection && !id))))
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
        setGenerationTargets(undefined)
        setPendingDrafts(previous => previous.size ? new Map() : previous)
        setPausing(false)
        setTarget('')
        busy.current = false
      }
    }
  }

  /** 单项推荐不替换或推进批量任务。 */
  function recommend(row: BatchRow, feedback = '', onProblem?: () => void): void {
    void perform('recommend', async alive => {
      const name = row.target
      setRecommendation({ name })
      setTarget(name)
      try {
        // 来源澄清可能还没有任何候选资源，按原接口重试并携带回答，不能丢弃补充说明。
        const answering = queueMode === 'match' && row.entry?.status === 'question' && feedback.trim()
        const result = await requestBatch(context, answering ? {
          action: 'retryBatchItem', mode: 'match', target: name, source: row.source, feedback: feedback.trim()
        } : feedback.trim() && row.source ? {
          action: 'reviseSource', target: name, source: row.source, matchId: row.entry?.matchId, feedback: feedback.trim()
        } : {
          action: 'recommendSource', target: name, source: row.source, draftId: row.entry?.draftId
        })
        if (!alive()) return
        // 先更新任务记录，来源由保存回调在绑定完成后回填。
        accept(result, [])
        toggle([row], false)
        setRecommendation(undefined)
        await saveResults(result, [name])
        if (!alive()) return
        // 表格发起推荐时，匹配成功直接回填，仅需用户处理的结果打开侧栏。
        if (entryFor(result, name)?.status === 'question') onProblem?.()
      } catch (cause) {
        if (!alive()) return
        setRecommendation({ name, error: cause instanceof Error ? cause.message : '推荐失败，请重试。' })
        onProblem?.()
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

  /** 切换到下一条时同步回显上一条成功的匹配，最后一条仍等批次绑定成功后回填。 */
  function advanceTarget(snapshot: PlanningBatch, completed: string[], name: string): void {
    const previous = completed[completed.length - 1]
    // 一键生成需要用原始选择核对推荐结果，不能提前覆盖待匹配的来源。
    const autoMatch = continuation.current?.id === snapshot.batchId && continuation.current.next.matched
    if (queueMode === 'match' && previous && !autoMatch) {
      const entry = entryFor(snapshot, previous)
      if (entry?.status === 'matched' && entry.source && entry.matchId && !entry.question) {
        applySources(snapshot, [previous], false)
      }
    }
    setTarget(name)
  }

  /** 续跑前重新核对批次及在途结果，已完成的草稿、问题和失败均留给用户处理。 */
  function run(mode: PlanningBatch['mode'], rows?: BatchRow[], next?: Continuation): void {
    if (rows && !rows.length) return
    // 发起请求时即保留生成意图，自动补来源期间也沿用生成操作。
    if (rows && (mode === 'generate' || next?.matched) && enabled && !busy.current) {
      setGenerationTargets(new Set(rows.map(row => row.target)))
    }
    void perform(mode, async alive => {
      let current = await requestBatch(context, rows
        ? { action: 'startBatch', mode, targets: rows.map(({ target, source }) => ({ target, source })) }
        : { action: 'readBatch', mode: queueMode })
      if (!alive()) return
      const prior = batch
      if (rows) {
        continuation.current = next ? { id: current.batchId, next } : undefined
        toggle(rows, false)
      }
      accept(current, [])
      if (!rows && (!prior || current.batchId !== prior.batchId || current.mode !== mode)) {
        setError('批次已变化，已刷新进度，请核对后继续。')
        return
      }
      if (!rows && continuation.current?.id === current.batchId && continuation.current.next.matched) {
        setGenerationTargets(new Set(remainingTargets(current)))
      }
      if (Object.values(current.entries).some(entry => entry.status === 'running')) return
      const completed: string[] = []
      for (const name of remainingTargets(current)) {
        if (!alive()) return
        if (pauseRequested.current) break
        if (!remainingTargets(current).includes(name)) continue
        advanceTarget(current, completed, name)
        current = await requestBatch(context, {
          action: 'processBatchItem', batchId: current.batchId, target: name, current
        })
        if (!alive()) return
        acceptProcessed(current, name)
        completed.push(name)
        const state = entryFor(current, name)?.status
        if (!state || state === 'queued' || state === 'running' || state === 'interrupted') {
          setNeedsRead(true)
          return
        }
      }
      const saved = continuation.current
      const follow = saved?.id === current.batchId ? saved.next : undefined
      const paused = remainingTargets(current).length > 0
      if (!paused) continuation.current = undefined
      // 自动匹配只返回当前接口的结果，由串行队列绑定后再生成。
      if (mode === 'match' && follow?.matched) {
        if (!paused) follow.matched(current)
        return
      }
      await finishBatch(current, completed, alive, follow?.deferQuestions)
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
      const completed: string[] = []
      for (const name of current.order) {
        const row = rows.find(candidate => candidate.target === name)
        if (!alive() || !row || entryFor(current, name)?.status !== 'failed') continue
        advanceTarget(current, completed, name)
        current = await requestBatch(context, { action: 'retryBatchItem', mode: queueMode, ...row, feedback: '' })
        if (!alive()) return
        acceptProcessed(current, name)
        completed.push(name)
      }
      await finishBatch(current, completed, alive)
    })
  }

  /** 只跟踪本轮将自动保存的版本，避免把队列中原有的草稿也显示成生成中。 */
  function acceptProcessed(snapshot: PlanningBatch, name: string): void {
    accept(snapshot, [])
    if (queueMode !== 'generate') return
    const [draft] = generatedDrafts(snapshot, [name])
    if (draft) setPendingDrafts(previous => new Map(previous).set(name, draft.draftId))
  }

  // 逐条显示本轮已生成的接口，保存失败、版本变化或批次结束后移除临时进度。
  const generated = useMemo(() => {
    const names = new Set<string>()
    for (const [name, id] of pendingDrafts) {
      const entry = entryFor(batch, name)
      if (entry?.status === 'ready' && entry.draftId === id) names.add(name)
    }
    return names
  }, [batch, pendingDrafts])
  const saveRetries = useMemo(() => retryableSaves(batch, generated, runningContract), [batch, generated, runningContract])

  /** 保存失败时保留可重试的草稿，不影响同批其它接口继续澄清。 */
  async function finishBatch(snapshot: PlanningBatch, names: string[], alive: () => boolean, deferQuestions = false): Promise<void> {
    try {
      await saveResults(snapshot, names)
    } catch (cause) {
      if (alive()) setError(cause instanceof Error ? cause.message : '契约保存失败，请重试。')
    }
    // 批次结束只打开一个问题，契约冲突优先，其次按本轮处理顺序展示普通澄清。
    const questions = names.filter(name => entryFor(snapshot, name)?.status === 'question')
    const target = queueMode === 'match' ? questions[0]
      : questions.find(name => entryFor(snapshot, name)?.problemKind === 'conflict') ?? questions[0]
    if (!deferQuestions && alive() && target) onQuestion?.(target)
  }

  /** 仅在执行生成、推荐或重试后采用本轮结果。读取进度不会写入工作流。 */
  async function saveResults(snapshot: PlanningBatch, names: string[]): Promise<void> {
    if (queueMode === 'match') {
      const matched = names.filter(name => {
        const entry = entryFor(snapshot, name)
        return entry?.status === 'matched' && entry.source && entry.matchId && !entry.question
      })
      if (matched.length) await saveMatches?.(matched, snapshot)
      return
    }
    const selections = generatedDrafts(snapshot, names)
    if (selections.length) await confirmDrafts(selections, snapshot)
  }

  /** 清单直接重试当前接口，不改变其他勾选项，也不重新调用模型。 */
  function retrySave(row: BatchRow): void {
    const id = row.entry?.draftId
    if (!id || !batch || !saveRetries.has(row.target) || row.changed || entryFor(batch, row.target)?.draftId !== id) return
    void perform('confirm', () => saveResults(batch, [row.target]))
  }

  /** 提交时从当前可确认集合再筛一次，排除已改来源、过期和未选草稿。 */
  function confirm(rows: BatchRow[]): void {
    const selected = selectedDrafts(rows, selection)
    if (!selected.length || !batch) return
    void perform('confirm', () => confirmDrafts(selected, batch))
  }

  return {
    sourceStage: '匹配中', generated, generationTargets,
    batch, work, error, recommend, recommendation, target: target || running, remaining, needsRead, running,
    selection, toggle, refresh, run, pause, pausing, confirm, saveResults, saveRetries, retrySave, retryFailed, accept, saveAnswers, flushAnswers, cancelQuestion, discardRevision, settleContracts,
    locked: !!work || !!running || needsRead
  }
}

export type PlanningBatchController = ReturnType<typeof usePlanningBatch>

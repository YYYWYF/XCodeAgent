import { useEffect, useRef, useState } from 'react'
import type { PlanningBatch, PlanningInputs, SourceChoice } from '../../../../service/technicalPlanningConfiguration'
import { batchCandidates, entryFor, type BatchRow } from './planningBatch'
import { sameSource } from './planningSources'
import type { PlanningBatchController } from './usePlanningBatch'

type Options = {
  step: number
  inputs: PlanningInputs
  issues: string[]
  sources: Map<string, BatchRow>
  contracts: Map<string, BatchRow>
  matching: PlanningBatchController
  generation: PlanningBatchController
  busy: boolean
  validMatch: (source: SourceChoice) => boolean
  bind: (names: string[], recommended?: PlanningBatch) => Promise<boolean>
  openTask: (name: string, mode: 'progress' | 'background' | 'detail') => void
  onError: (message: string) => void
}

type Pending = {
  rows: BatchRow[]
  index: number
  phase: 'start' | 'matching' | 'matched' | 'binding' | 'bound' | 'saving'
  snapshot?: PlanningBatch
  boundSource?: SourceChoice
}

/** 串行处理每个接口，每次绑定和保存后都从最新工作流读取下一次请求的上下文。 */
export function useBatchGeneration({ step, inputs, issues, sources, contracts, matching, generation,
  busy, validMatch, bind, openTask, onError }: Options) {
  const candidates = batchCandidates(inputs, issues, sources, contracts)
  const [pending, setPending] = useState<Pending>()
  const [pausing, setPausing] = useState(false)
  const dispatched = useRef<Pending>()

  /** 单独匹配仍沿用来源队列，生成则保留用户选择的清单顺序。 */
  function start(mode: PlanningBatch['mode'], rows: BatchRow[]): boolean {
    if (busy || pending || matching.locked || generation.locked || !rows.length) return false
    const targets = mode === 'match' ? rows.filter(row => row.selectable === 'match') : rows
    if (!targets.length) return false
    onError('')
    openTask(targets[0].target, mode === 'generate' ? 'background' : 'progress')
    if (mode === 'match') matching.run('match', targets)
    else {
      setPausing(false)
      setPending({ rows: targets, index: 0, phase: 'start' })
    }
    return true
  }

  const paused = pausing && pending?.phase === 'start'
  useEffect(() => {
    if (!pending || busy || matching.work || generation.work) return
    if (matching.locked || generation.locked) {
      setPending(undefined)
      onError('请刷新任务进度后重新选择接口。')
      return
    }
    if (paused || dispatched.current === pending || pending.phase === 'binding') return
    if (pending.phase === 'matching') {
      // 未收到匹配回调就解锁，说明请求中断，不再自动派发。
      setPending(undefined)
      return
    }
    // 首次绑定会启用契约队列，等读取完成后才可派发生成请求。
    if (step === 4 && !generation.batch) {
      if (generation.error) setPending(undefined)
      return
    }
    dispatched.current = pending
    const { rows, index, phase, snapshot } = pending
    const row = rows[index]
    const name = row.target
    const candidate = candidates.get(name)

    /** 业务问题留在原行，整批结束后再打开首个需要处理的问题。 */
    function advance(): void {
      if (index + 1 < rows.length) {
        setPending({ rows, index: index + 1, phase: 'start' })
        return
      }
      setPending(undefined)
      const questions = rows.filter(item => (contracts.get(item.target) ?? sources.get(item.target))?.entry?.status === 'question')
      const first = questions.find(item => contracts.get(item.target)?.entry?.problemKind === 'conflict') ?? questions[0]
      if (first) openTask(first.target, 'detail')
    }

    if (phase === 'saving') {
      // run 在工作流提交结束后才解除锁定，保存异常时停止派发，保留重试入口。
      const outcome = entryFor(generation.batch, name)?.status
      if (generation.error) setPending(undefined)
      else if (outcome === 'failed' || outcome === 'question' ||
        Object.prototype.hasOwnProperty.call(inputs.contracts || {}, name)) advance()
      else {
        setPending(undefined)
        onError('未能确认「' + name + '」的保存结果，请刷新进度。')
      }
      return
    }
    const result = entryFor(snapshot, name)
    if (result?.status === 'question' || result?.status === 'failed') {
      advance()
      return
    }
    const expected = pending.boundSource ?? row.source
    if (!candidate || (candidate.source !== expected && !sameSource(candidate.source, expected))) {
      setPending(undefined)
      onError('「' + name + '」的来源已变化，请重新选择接口。')
      return
    }
    if (phase === 'start' && candidate.selectable === 'match') {
      setPending({ rows, index, phase: 'matching' })
      matching.run('match', [candidate], { matched: result =>
        setPending({ rows, index, phase: 'matched', snapshot: result }) })
      return
    }
    if (phase === 'matched' && (result?.status !== 'matched' || !result.matchId || !result.source || !validMatch(result.source))) {
      setPending(undefined)
      onError('「' + name + '」的匹配结果不可用，请检查数据来源。')
      return
    }
    if (phase !== 'bound' && (snapshot || step !== 4 || !contracts.has(name))) {
      const source = result?.source ?? candidate.source
      setPending({ rows, index, phase: 'binding' })
      void bind([name], snapshot).then(saved => {
        setPending(saved && source ? { rows, index, phase: 'bound', boundSource: source } : undefined)
      })
      return
    }
    if (step !== 4 || contracts.get(name)?.selectable !== 'generate') {
      setPending(undefined)
      onError('「' + name + '」暂时无法生成，请核对来源或刷新进度。')
      return
    }
    setPending({ rows, index, phase: 'saving' })
    generation.run('generate', [candidate], { deferQuestions: true })
  }, [pending, paused, busy, matching, generation, candidates, step, inputs.contracts, contracts, sources, validMatch, bind, openTask, onError])

  /** 暂停只阻止下一条派发，当前接口的绑定和保存仍需完成。 */
  function pause(): void {
    setPausing(true)
  }

  /** 从尚未派发的接口继续，已保存结果不重复生成。 */
  function resume(): void {
    setPausing(false)
  }

  const sequence = pending && {
    order: pending.rows.map(row => row.target), index: pending.index, paused, pausing, pause, resume
  }
  const generationTargets = sequence ? new Set(sequence.order.slice(sequence.index))
    : matching.generationTargets ?? generation.generationTargets
  return { candidates, start, preparing: !!pending, generationTargets, sequence }
}

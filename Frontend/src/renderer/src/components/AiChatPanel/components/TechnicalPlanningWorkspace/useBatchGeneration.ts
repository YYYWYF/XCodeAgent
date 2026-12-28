import { useEffect, useRef, useState } from 'react'
import type { PlanningBatch, PlanningInputs } from '../../../../service/technicalPlanningConfiguration'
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
  bind: (names: string[]) => Promise<boolean>
  openTask: (name: string, mode: 'progress' | 'background') => void
  onError: (message: string) => void
}

type Pending = {
  rows: BatchRow[]
  snapshot?: PlanningBatch
  bound?: boolean
}

/** 一次勾选只处理一次。先补齐缺失来源，再等工作流返回绑定结果，最后用新的步骤标识发起生成。 */
export function useBatchGeneration({ step, inputs, issues, sources, contracts, matching, generation,
  busy, bind, openTask, onError }: Options) {
  const candidates = batchCandidates(inputs, issues, sources, contracts)
  const [pending, setPending] = useState<Pending>()
  const dispatched = useRef<Pending>()

  /** 仅匹配时保留勾选，方便用户检查后继续生成。混合选择时不重匹配已选定的资源。 */
  function start(mode: PlanningBatch['mode'], rows: BatchRow[]): void {
    if (busy || pending || matching.locked || generation.locked || !rows.length) return
    const missing = rows.filter(row => row.selectable === 'match')
    if (mode === 'match' && !missing.length) return
    onError('')
    openTask((missing[0] || rows[0]).target, mode === 'generate' ? 'background' : 'progress')
    if (mode === 'match') {
      matching.run('match', missing)
      return
    }
    generation.toggle(rows, false)
    if (missing.length) {
      matching.run('match', missing, { matched: snapshot => setPending({ rows, snapshot }) })
    } else {
      setPending({ rows })
    }
  }

  useEffect(() => {
    if (!pending) {
      dispatched.current = undefined
      return
    }
    if (dispatched.current === pending || busy || matching.work || generation.work) return
    if (matching.locked || generation.locked) {
      setPending(undefined)
      onError('请刷新任务进度后重新选择接口。')
      return
    }
    // 第一次绑定会启用契约队列，等首次读取结束后再派发，避免和读取争用同一个请求锁。
    if (step === 4 && !generation.batch) return
    // 匹配返回的推荐已回填至 sources。暂停期间被改动的资源、待澄清及失败项不能直接进入生成。
    const ready: BatchRow[] = []
    let needsClarification = false
    for (const row of pending.rows) {
      const name = row.target
      const result = entryFor(pending.snapshot, name)
      const expected = row.selectable === 'match' ? result?.source : row.source
      if (row.selectable === 'match' && (result?.status !== 'matched' || !result.matchId)) {
        if (result?.status === 'question') needsClarification = true
        continue
      }
      const candidate = candidates.get(name)
      if (candidate?.selectable === 'generate' && sameSource(candidate.source, expected)) ready.push(candidate)
    }
    dispatched.current = pending
    const unbound = ready.filter(row => step !== 4 || !contracts.has(row.target))
    if (unbound.length && !pending.bound) {
      // 手动选好的来源和本次 AI 推荐共用同一个绑定动作，避免多个请求竞争同一工作流步骤。
      void bind(unbound.map(row => row.target)).then(saved => {
        setPending(saved ? { rows: ready, bound: true } : undefined)
      })
      return
    }
    setPending(undefined)
    const targets = ready.filter(row => step === 4 && contracts.get(row.target)?.selectable === 'generate')
    if (targets.length) {
      openTask(targets[0].target, 'background')
      generation.run('generate', targets)
    } else if (!needsClarification) {
      onError('没有可生成的接口，请检查来源匹配结果或刷新进度。')
    }
  }, [pending, busy, matching, generation, candidates, step, contracts, bind, openTask, onError])

  return { candidates, start, preparing: !!pending }
}

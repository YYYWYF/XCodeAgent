import { useEffect, useRef, useState } from 'react'
import { requestTechnicalConfiguration, type ApiItem, type PlanningInputs } from '../../../../service/technicalPlanningConfiguration'
import { describeImpacts, type InventoryBaseline } from './InventoryChanges'

type Context = Parameters<typeof requestTechnicalConfiguration>[0]
export type InventoryAnalysis = { items: ApiItem[]; coveredContracts: string[] }
export type RevisionDraft = { request?: Promise<InventoryAnalysis>; reviewed?: boolean; analysis?: InventoryAnalysis }

/** 增量请求只传修订提示，原清单和可变更页面由后端当前确认门提供。 */
async function analyze(context: Context, baseline: InventoryBaseline): Promise<InventoryAnalysis> {
  const hints = describeImpacts(baseline, baseline.proposed ?? [])
  const feedback = hints.length ? ['以下是修订前的预计影响，仅采用符合当前已确认需求的建议。',
    ...hints.map(row => [row.title, row.after].filter(Boolean).join('：'))].join('\n').slice(0, 4000) : ''
  const result = await requestTechnicalConfiguration(context, { action: 'inventory', items: [], incremental: true, feedback })
  if (!result.items) throw new Error('未收到接口清单，请重新核对。')
  return { items: result.items, coveredContracts: result.coveredContracts ?? [] }
}

/** 同一个确认门只自动请求一次，切换步骤复用结果，不用迟到的响应覆盖后续人工编辑。 */
export function useInventoryRevision(context: Context, inputs: PlanningInputs, editing: boolean, disabled: boolean,
  baseline: InventoryBaseline | undefined, draft: RevisionDraft | undefined, setItems: (items: ApiItem[]) => void) {
  const local = useRef<RevisionDraft>({})
  const cache = draft ?? local.current
  const review = editing ? inputs.inventoryReview : undefined
  const [ready, setReady] = useState(!!cache.reviewed)
  const [failure, setFailure] = useState('')
  const waiting = !!review?.pageIds.length && !ready
  const running = waiting && !failure && !disabled
  useEffect(() => {
    if (!running) return
    let active = true
    cache.request ??= analyze(context, { items: inputs.items, pages: review!.previousPages, proposed: baseline?.proposed })
    void cache.request.then(result => {
      if (!active) return
      cache.reviewed = true
      cache.analysis = result
      setItems(result.items.map(row => ({ ...row })))
      setReady(true)
    }, cause => {
      if (active) setFailure(cause instanceof Error ? cause.message : '接口清单核对失败。')
    })
    return () => { active = false }
  }, [running, cache, context.workflow, context.applicationId, context.workspaceRoot, inputs.items, review, baseline, setItems])

  /** 失败后等用户重试，不在重渲染时循环调用模型。 */
  function retry(): void {
    cache.request = undefined
    setFailure('')
  }

  /** 手动核对也保留其他页的原引用，已删页面不能继续出现在待确认清单中。 */
  function editManually(): void {
    const pages = new Map(inputs.pages.map(page => [page.pageId, page.actions]))
    // 动作已从产品规划移除时同步解除旧绑定，避免手动核对后仍因不可见的绑定而提交失败。
    setItems(inputs.items.filter(row => pages.has(row.pageId)).map(row => ({
      ...row,
      bindings: row.bindings?.filter(binding => pages.get(row.pageId)?.some(action =>
        binding.actionId === action.actionId && binding.stepId === action.stepId))
    })))
    cache.reviewed = true
    setFailure('')
    setReady(true)
  }

  return { waiting, running, failure, retry, editManually, analysis: cache.analysis }
}

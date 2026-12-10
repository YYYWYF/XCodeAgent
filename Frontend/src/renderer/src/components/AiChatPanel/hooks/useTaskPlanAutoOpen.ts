import { useEffect, useRef } from 'react'
import type { PageDevelopmentFlow } from '../../../service/pageArtifacts'
import type { DevelopmentProcessTarget } from '../../../service/developmentProcess'

/** 当前产物的每版待确认计划只自动打开一次；关闭后刷新不抢回右侧面板。 */
export function useTaskPlanAutoOpen(
  flow: PageDevelopmentFlow,
  target: DevelopmentProcessTarget | undefined,
  busy: boolean,
  onOpen: () => void
): void {
  const opened = useRef(new Set<string>())
  const draft = flow.confirmation?.draftIdentity
  const identity = target && draft ? JSON.stringify([
    target.workspaceRoot, target.type, target.apiContractId, target.targetId,
    draft.planningRunId, draft.draftDigest
  ]) : undefined
  useEffect(() => {
    if (busy || flow.status !== 'awaiting_confirmation' || flow.action !== 'confirm' ||
      !identity || opened.current.has(identity)) return
    // 这里只调用现有“去确认”入口，实际开发仍等待用户在右侧显式确认。
    opened.current.add(identity)
    onOpen()
  }, [busy, flow.status, flow.action, identity, onOpen])
}

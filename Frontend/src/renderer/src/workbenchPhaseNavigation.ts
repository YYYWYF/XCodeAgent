import type { WorkbenchPhase } from './workbenchPhase'
import { planningWorkflowPhase } from './service/applicationPlanningWorkflowState'
import type { WorkflowRunPayload } from './typings'

export const WORKBENCH_PHASE_ORDER: readonly WorkbenchPhase[] = [
  'product',
  'planning',
  'development',
  'test',
  'review',
  'acceptance'
]
const REACHED_PHASE_PREFIX = 'devagentstudio:workbench-reached-phase:'

/** 合并应用已到达阶段；浏览上游页面或运行结束都不会降低可回访范围。 */
export function furthestWorkbenchPhase(...phases: WorkbenchPhase[]): WorkbenchPhase {
  return phases.reduce(
    (furthest, phase) =>
      WORKBENCH_PHASE_ORDER.indexOf(phase) > WORKBENCH_PHASE_ORDER.indexOf(furthest)
        ? phase
        : furthest,
    'product'
  )
}

/** 删除指定前缀的全部本地存储键；先收集再删除，避免边遍历边改动。 */
export function removeLocalStorageKeysWithPrefix(prefix: string): void {
  const matched: string[] = []
  for (let index = 0; index < window.localStorage.length; index += 1) {
    const key = window.localStorage.key(index)
    if (key && key.startsWith(prefix)) matched.push(key)
  }
  matched.forEach((key) => window.localStorage.removeItem(key))
}

/**
 * 浏览进度按「应用 + 版本」隔离：发起新迭代会开出一条全新的旅程，
 * 上一版本的审查/验收到达事实不能给新迭代解锁回访入口。
 */
function reachedPhaseStorageKey(
  applicationId: string,
  versionId: string,
  iterationToken?: string
): string {
  // 与阶段覆盖同一理由：版本 id 是确定性的、重建会复用，需靠 iterationToken
  // （版本自带的 lifecycle threadId）区分"同名但不同轮"的迭代。
  const scope = iterationToken ? `${versionId}:${iterationToken}` : versionId
  return `${REACHED_PHASE_PREFIX}${applicationId}:${scope}`
}

/** 读取当前迭代的浏览进度；该记录不授予任何工作流执行权限。 */
export function getReachedWorkbenchPhase(
  applicationId: string,
  versionId: string,
  iterationToken?: string
): WorkbenchPhase {
  const stored = window.localStorage.getItem(
    reachedPhaseStorageKey(applicationId, versionId, iterationToken)
  )
  return WORKBENCH_PHASE_ORDER.find((phase) => phase === stored) || 'product'
}

/** 保存最远浏览阶段；首次规划按真实节点纠正误记，其余阶段仍保留已到达的回访范围。 */
export function recordReachedWorkbenchPhase(
  applicationId: string,
  versionId: string,
  phase: WorkbenchPhase,
  iterationToken?: string,
  planningLimit?: WorkbenchPhase
): WorkbenchPhase {
  const reached = limitWorkbenchPhase(furthestWorkbenchPhase(
    getReachedWorkbenchPhase(applicationId, versionId, iterationToken),
    phase
  ), planningLimit)
  window.localStorage.setItem(
    reachedPhaseStorageKey(applicationId, versionId, iterationToken),
    reached
  )
  return reached
}

/** 首次规划按实时／checkpoint／文档节点确定浏览范围；开发来源修订保留既有回访。 */
export function planningNavigationLimit(workflow?: WorkflowRunPayload, currentPhase?: WorkbenchPhase): WorkbenchPhase | undefined {
  if (!workflow || workflow.state?.planning_development_entered === true) return undefined
  const revision = workflow.state?.formal_revision as { sourceThreadId?: string } | undefined
  if (revision?.sourceThreadId) return undefined
  const node = planningWorkflowPhase(workflow)
  if (!node) return currentPhase ?? 'product'
  if (node === 'planning_stage_entry') {
    const handoff = workflow.state?.planning_stage_handoff as { targetPhase?: string } | undefined
    return handoff?.targetPhase === 'planning' ? 'planning' : 'product'
  }
  if (['requirements', 'product_planning', 'ui_confirmation', 'design_intent_analysis', 'design_chat_response'].includes(node)) return 'product'
  if (node === 'completed') return currentPhase ?? 'planning'
  if (['technical_planning', 'template_preparation', 'template_reconcile'].includes(node)) return 'planning'
  return currentPhase ?? 'product'
}

/** 只纠正超出真实规划进度的浏览记录，不影响任务执行或继续入口。 */
export function limitWorkbenchPhase(phase: WorkbenchPhase, limit?: WorkbenchPhase): WorkbenchPhase {
  return limit && WORKBENCH_PHASE_ORDER.indexOf(phase) > WORKBENCH_PHASE_ORDER.indexOf(limit) ? limit : phase
}

/** 删除应用时同步清理其全部版本的浏览进度。 */
export function clearReachedWorkbenchPhase(applicationId: string): void {
  removeLocalStorageKeysWithPrefix(`${REACHED_PHASE_PREFIX}${applicationId}:`)
}

/** 从当前会话目录恢复可回访范围，忽略尚未开始的空会话，不扫描消息正文。 */
export function reachedPhaseFromSessions(
  sessions: readonly { workbenchPhase: WorkbenchPhase; messageCount: number | null }[]
): WorkbenchPhase {
  return furthestWorkbenchPhase(
    ...sessions
      .filter((session) => session.messageCount !== 0)
      .map((session) => session.workbenchPhase)
  )
}

import type {
  DevelopmentArtifactProgress, DevelopmentArtifacts, TestEntryGate,
  DevelopmentPlanningPageOption, DevelopmentPlanningApiContract
} from './typings'
import type { WorkbenchPhase } from './workbenchPhase'

/** 根据权威门禁约束测试及后续视图，覆盖手动选择、冷启动恢复与自动阶段推导。 */
export function gateWorkbenchPhase(phase: WorkbenchPhase, gate?: TestEntryGate): WorkbenchPhase {
  return ['test', 'review', 'acceptance'].includes(phase) && gate?.allowed !== true
    ? 'development'
    : phase
}

/** 为尚未加载及被门禁阻断的测试入口提供一致说明。 */
export function testEntryGateReason(gate?: TestEntryGate): string {
  return gate?.reason || (gate ? '' : '正在读取开发产物状态…')
}

/** 为圆点提供可访问的状态说明，未登记产物一律不视为完成。 */
export function developmentStatusLabel(progress?: DevelopmentArtifactProgress): string {
  if (progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus === 'changed') return `有变更：${progress.changeReason || '需要按最新正式产物重新开发'}`
  if (progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus === 'unavailable') return `待检查：${progress.changeReason || '暂无法判断变更'}`
  if (progress?.initialDevelopmentStatus === 'skipped') return '已按用户决定跳过实体开发'
  if (progress?.initialDevelopmentStatus === 'completed') return '初次开发已完成'
  if (progress?.initialDevelopmentStatus === 'in_progress') return '初次开发中（可能正在等待确认）'
  return '初次开发未完成'
}

/** 为新会话产物卡片提供简短且统一的开发状态文案。 */
export function developmentStatusText(progress?: DevelopmentArtifactProgress): string {
  if (progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus === 'changed') return '有变更'
  if (progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus === 'unavailable') return '待检查'
  if (progress?.initialDevelopmentStatus === 'skipped') return '已跳过'
  if (progress?.initialDevelopmentStatus === 'completed') return '已初次完成'
  if (progress?.initialDevelopmentStatus === 'in_progress') return '开发中'
  return '未开发'
}

/** 统计完整分组中的完成项，不使用搜索或折叠后的可见集合。 */
export function developmentCompletedCount(
  records: (DevelopmentArtifactProgress | undefined)[]
): number {
  return records.filter((record) => record?.initialDevelopmentStatus === 'completed'
    && (!record.changeStatus || record.changeStatus === 'unchanged')).length
}

/** 优先展示当前变更结果，首次开发事实仍保留在原记录中。 */
export function developmentDisplayStatus(progress?: DevelopmentArtifactProgress): string {
  return progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus
    && progress.changeStatus !== 'unchanged' ? progress.changeStatus : progress?.initialDevelopmentStatus || 'pending'
}

/** 只统计页面与 Endpoint；纯前端模式仅统计页面，规划实体不参与开发完成比例或阶段门禁。 */
export function developmentArtifactTotals(
  artifacts: DevelopmentArtifacts,
  options?: { frontendOnly?: boolean }
): {
  completed: number
  total: number
} {
  const records = options?.frontendOnly
    ? Object.values(artifacts.pages)
    : [
        ...Object.values(artifacts.pages),
        ...Object.values(artifacts.endpoints).flatMap((endpoints) => Object.values(endpoints))
      ]
  const required = records.filter((record) => record.initialDevelopmentStatus !== 'skipped')
  return { completed: developmentCompletedCount(required), total: required.length }
}

/** 按当前正式目录统计页面和 Endpoint（纯前端模式仅统计页面），清空迭代目录时不沿用旧完成事实，也不计入规划实体。 */
export function developmentPlanningTotals(
  pages: DevelopmentPlanningPageOption[],
  contracts: DevelopmentPlanningApiContract[],
  artifacts?: DevelopmentArtifacts,
  options?: { frontendOnly?: boolean }
): { completed: number; total: number } {
  const records = options?.frontendOnly
    ? pages.map((page) => artifacts?.pages[page.pageId])
    : [
        ...pages.map((page) => artifacts?.pages[page.pageId]),
        ...contracts.flatMap((contract) => contract.endpoints.map(
          (endpoint) => artifacts?.endpoints[endpoint.apiContractId || contract.id]?.[endpoint.id]
        ))
      ]
  return { completed: developmentCompletedCount(records), total: records.length }
}

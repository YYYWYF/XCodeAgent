import type { PageDevelopmentFlow } from '../../../../service/pageArtifacts'
import type { DevelopmentArtifactProgress } from '../../../../typings'

/** 只返回已知的工作台阶段。上游正式产物沿原流程修改和确认。 */
export const FAILURE_RECOVERY = {
  task_plan: { title: '任务计划需要调整', label: '重新生成任务', phase: undefined },
  technical_plan: { title: '接口合同需要核对', label: '返回技术规划', phase: 'planning' },
  product_design: { title: '页面要求需要核对', label: '返回产品设计', phase: 'product' }
} as const

/** 统一目录提示和概览说明的用语，保留原始开发记录。 */
export function modificationReason(reason?: string | null): string | undefined {
  return reason?.replaceAll('重新开发', '修改现有代码')
}

/** 失效的旧计划不能代表本轮进度，当前开发失败的诊断仍属于本轮。 */
export function outdatedTaskPlan(flow?: PageDevelopmentFlow): boolean {
  return flow?.status === 'invalid_plan' || (flow?.status === 'needs_regeneration' && !flow.failureOrigin)
}

/** 目录与详情共用旧项目的停留位置，当前要处理的步骤仍由正式流程决定。 */
export function legacyProgressText(progress: PageDevelopmentFlow['legacyProgress']): string {
  if (!progress) return ''
  if (progress.stage === 'planning') return '旧版已生成任务，尚未确认'
  if (progress.stage === 'completed') return '旧版已完成开发'
  return {
    ready: '旧版已确认任务，尚未开始代码开发',
    paused: '旧版代码开发已暂停',
    failed: '旧版代码开发未通过',
    completed: '旧版已完成代码开发'
  }[progress.status]
}

/** 仅标记已完成后等待修改的产物，不覆盖未完成任务的失效、重试和继续入口。 */
export function awaitingModification(flow?: PageDevelopmentFlow,
  progress?: Partial<Pick<DevelopmentArtifactProgress, 'initialDevelopmentStatus' | 'changeStatus'>>): boolean {
  return flow?.action === 'redevelop' && (
    (flow.stage === 'completed' && flow.status === 'completed') ||
    (flow.status === 'needs_regeneration' && progress?.initialDevelopmentStatus === 'completed'
      && progress.changeStatus === 'changed')
  )
}

export const DELETION_STAGES = [
  { id: 'analysis', label: '分析删除范围', description: '检查引用和关联项' },
  { id: 'cleanup', label: '执行代码清理', description: '移除专属代码和文件' },
  { id: 'verification', label: '检查清理结果', description: '核对残留引用和保留文件' },
  { id: 'completed', label: '删除完成', description: '登记开发进度' }
] as const

export const STAGES = [
  { id: 'prerequisites', label: '前置检查', description: '检查开发所需条件' },
  { id: 'planning', label: '生成任务', description: '拆解页面开发任务' },
  { id: 'build', label: '代码开发', description: '按任务实现页面' },
  { id: 'feature_verification', label: '功能验收', description: '核对页面验收项' },
  { id: 'unit_test', label: '单元测试', description: '验证实现是否正确' },
  { id: 'completed', label: '开发完成', description: '汇总开发结果' }
] as const

export const STATUS: Record<PageDevelopmentFlow['status'], string> = {
  pending: '待生成', partial: '可继续生成', awaiting_confirmation: '待确认',
  ready: '已确认', paused: '待继续', invalid_plan: '计划已失效',
  needs_regeneration: '需重新生成', completed: '已完成', unavailable: '读取失败',
  passed: '已通过', failed: '未通过', skipped: '已跳过', blocked: '需要处理'
}

export const ACTIONS = {
  delete: '确认一起删除',
  restart: '开发', generate: '开发', continue_generation: '继续生成', confirm: '确认并执行任务',
  continue_build: '继续开发', retry_task: '重试任务', retry_failed_tasks: '重试全部失败任务', verify: '重新验收', unit_test: '继续单元测试',
  redevelop: '重新开发', regenerate: '重新生成任务', revise: '修改任务计划'
}

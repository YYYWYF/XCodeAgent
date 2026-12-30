import type { DevelopmentArtifactProgress } from '../../../../typings'
import type { PageDevelopmentFlow, PageDevelopmentRuntime } from '../../../../service/pageArtifacts'
import { awaitingModification } from '../DevelopmentArtifactsPanel/pageDevelopmentFlowLabels'

export type WorkbenchChangeStatus = 'added' | 'modified' | 'unchanged' | 'deleted'
export type WorkbenchArtifactView = {
  progress?: DevelopmentArtifactProgress | null
  flow?: PageDevelopmentFlow
  runtime?: PageDevelopmentRuntime
  settling?: boolean
}
export type ArtifactStatuses = ReadonlyMap<string, Omit<WorkbenchArtifactView, 'progress'>>
type Badge = {
  label: string
  title: string
  tone: WorkbenchChangeStatus | 'completed' | 'active' | 'action' | 'failed'
}
type Input = Pick<WorkbenchArtifactView, 'progress' | 'flow' | 'runtime'> & { status?: WorkbenchChangeStatus }

const ITERATION: Record<WorkbenchChangeStatus, Badge> = {
  added: { label: '新增', title: '本轮迭代新增', tone: 'added' },
  modified: { label: '有变更', title: '本轮迭代有变更（与基线版本不同）', tone: 'modified' },
  unchanged: { label: '未变更', title: '本轮迭代未变更，继承自基线', tone: 'unchanged' },
  deleted: { label: '待删除', title: '本轮迭代删除，待清理代码与设计稿', tone: 'deleted' }
}

// 只有当前请求正在执行的步骤才使用动态徽标，完成状态仍按产物事实判断。
const RUNNING: Record<Exclude<PageDevelopmentRuntime['stage'], 'completed'>, string> = {
  deletion: '正在删除',
  prerequisites: '正在检查',
  planning: '正在生成',
  build: '正在开发',
  feature_verification: '正在验收',
  unit_test: '正在测试'
}

/** 当前待办与完成事实优先于迭代标记；只用本次内存运行标识正在执行。 */
export function workbenchArtifactBadge({ status, progress, flow, runtime }: Input): Badge | undefined {
  const iteration = status ? ITERATION[status] : undefined
  /** 保留迭代说明供悬停查看，主标签只表达眼前一个最重要的状态。 */
  const current = (label: string, tone: Badge['tone'], reason = label): Badge => ({
    label, tone, title: [reason, iteration?.title].filter(Boolean).join('；')
  })
  if (runtime?.stage === 'deletion') return current('正在删除', 'active')
  if (flow?.stage === 'deletion') {
    if (flow.status === 'blocked' || flow.status === 'failed')
      return current('删除未完成', 'failed', flow.failureReason || '请核对残留引用后重新删除')
    return iteration
  }
  if (status === 'deleted') return flow?.stage === 'completed' && progress?.deletionReceipt?.status === 'completed'
    ? current('已删除', 'completed', '本轮已清理完成') : iteration
  if (flow?.stage === 'completed' && progress?.deletionReceipt?.status === 'completed')
    return current('已完成', 'completed', '本轮已清理完成')
  if (runtime && runtime.stage !== 'completed')
    return current(runtime.planConfirmation === 'pending' ? '正在提交' : RUNNING[runtime.stage], 'active')
  if ((flow?.stage === 'prerequisites' && flow.status === 'blocked') || progress?.prerequisiteStatus === 'blocked')
    return current('映射待处理', 'action', '请配置相关接口映射后重新检测')
  if ((flow?.stage === 'prerequisites' && flow.status === 'failed') || progress?.prerequisiteStatus === 'failed')
    return current('前置检查未通过', 'failed')
  // 先区分本步执行失败与等待用户操作，避免旧的变更记录遮住当前错误。
  if (flow?.status === 'failed') {
    if (flow.stage === 'planning') return current('任务生成未完成', 'failed')
    if (flow.stage === 'build') return current('开发未完成', 'failed')
    if (flow.stage === 'feature_verification') return current('验收失败', 'failed')
    if (flow.stage === 'unit_test') return current('单测未通过', 'failed')
  }
  if (flow?.status === 'unavailable' || progress?.changeStatus === 'unavailable')
    return current('待检查', 'action', progress?.changeReason || '暂无法判断当前开发要求是否已满足')
  if (progress?.initialDevelopmentStatus === 'completed' && awaitingModification(flow, progress))
    return current('待修改', 'action', '开发要求有变更，确认计划后会在现有代码上按需修改')
  if (flow?.status === 'needs_regeneration' || flow?.status === 'invalid_plan')
    return current('需重新开发', 'action', '原任务已不适用于当前要求，请重新生成并确认任务')
  if (flow?.status === 'awaiting_confirmation') return current('待确认任务', 'action')
  if (flow?.status === 'partial') return current('待继续生成', 'action')
  if (flow?.stage === 'feature_verification' && flow.action === 'verify')
    return current(flow.status === 'blocked' ? '待核对' : '待验收', 'action')
  if (flow?.stage === 'unit_test' && flow.status === 'pending' && flow.action === 'unit_test')
    return current('待测试', 'action')
  if (flow?.stage === 'build' && flow.action === 'continue_build') return current('待继续开发', 'action')
  if (progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus === 'changed')
    return current('待修改', 'action', '当前要求已变化，请查看变更内容')
  if (progress?.unitTestStatus === 'failed') return current('单测未通过', 'failed')
  // 完成后的新增/修改均显示已完成；旧首次完成不能覆盖当前流程的待办。
  if ((!flow || flow.stage === 'completed') && progress?.initialDevelopmentStatus === 'completed')
    return current('已完成', 'completed', flow?.legacyProgress ? '旧版已完成开发' : '已按当前要求完成开发')
  if (progress?.initialDevelopmentStatus === 'skipped') return current('已跳过', 'unchanged')
  return iteration
}

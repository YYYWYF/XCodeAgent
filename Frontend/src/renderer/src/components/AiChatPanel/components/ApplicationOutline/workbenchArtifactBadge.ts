import type { DevelopmentArtifactProgress } from '../../../../typings'
import type { ArtifactDevelopmentTarget, PageDevelopmentFlow, PageDevelopmentRuntime } from '../../../../service/pageArtifacts'

export type WorkbenchChangeStatus = 'added' | 'modified' | 'unchanged' | 'deleted'
export type WorkbenchArtifactView = {
  target: ArtifactDevelopmentTarget
  progress?: DevelopmentArtifactProgress | null
  flow?: PageDevelopmentFlow
  runtime?: PageDevelopmentRuntime
}
type Badge = { label: string; title: string; tone: 'added' | 'modified' | 'unchanged' | 'deleted' | 'completed' | 'active' }
type Input = Pick<WorkbenchArtifactView, 'progress' | 'flow' | 'runtime'> & { status?: WorkbenchChangeStatus }

const ITERATION: Record<WorkbenchChangeStatus, Badge> = {
  added: { label: '新增', title: '本轮迭代新增', tone: 'added' },
  modified: { label: '有变更', title: '本轮迭代有变更（与基线版本不同）', tone: 'modified' },
  unchanged: { label: '未变更', title: '本轮迭代未变更，继承自基线', tone: 'unchanged' },
  deleted: { label: '待删除', title: '本轮迭代删除，待清理代码与设计稿', tone: 'deleted' }
}

/** 当前待办与完成事实优先于迭代标记；只用本次内存运行标识正在执行。 */
export function workbenchArtifactBadge({ status, progress, flow, runtime }: Input): Badge | undefined {
  const iteration = status ? ITERATION[status] : undefined
  /** 保留迭代说明供悬停查看，主标签只表达眼前一个最重要的状态。 */
  const current = (label: string, tone: Badge['tone'], reason = label): Badge => ({
    label, tone, title: [reason, iteration?.title].filter(Boolean).join('；')
  })
  if (status === 'deleted') return iteration
  if (runtime) {
    const label = runtime.stage === 'prerequisites' ? '正在检查'
      : runtime.stage === 'planning' ? '正在生成' : runtime.stage === 'unit_test' ? '正在测试' : '正在开发'
    return current(label, 'active')
  }
  if ((flow?.stage === 'prerequisites' && flow.status === 'blocked') || progress?.prerequisiteStatus === 'blocked')
    return current('映射待处理', 'modified', '请配置相关接口映射后重新检测')
  if ((flow?.stage === 'prerequisites' && flow.status === 'failed') || progress?.prerequisiteStatus === 'failed')
    return current('前置检查未通过', 'modified')
  if (flow?.status === 'unavailable' || progress?.changeStatus === 'unavailable')
    return current('待检查', 'modified', progress?.changeReason || '暂无法判断当前开发要求是否已满足')
  if (flow?.status === 'needs_regeneration' || flow?.status === 'invalid_plan')
    return current('需重新开发', 'modified', '原任务已不适用于当前要求，请重新生成并确认任务')
  if (flow?.status === 'awaiting_confirmation') return current('待确认任务', 'active')
  if (flow?.stage === 'unit_test' && flow.status !== 'passed' && flow.status !== 'skipped')
    return current(flow.status === 'failed' ? '单测未通过' : '待测试', 'modified')
  if (flow?.stage === 'build') return current(flow.status === 'failed' ? '开发未完成' : '待继续开发', 'modified')
  if (progress?.initialDevelopmentStatus === 'completed' && progress.changeStatus === 'changed')
    return current('需重新开发', 'modified', progress.changeReason || '当前要求已变化，需要重新开发')
  if (flow?.stage === 'planning' && flow.status === 'failed') return current('任务生成未完成', 'modified')
  if (progress?.unitTestStatus === 'failed') return current('单测未通过', 'modified')
  // 完成后的新增/修改均显示已完成；旧首次完成不能覆盖当前流程的待办。
  if ((!flow || flow.stage === 'completed') && progress?.initialDevelopmentStatus === 'completed')
    return current('已完成', 'completed', '已按当前要求完成开发')
  if (progress?.initialDevelopmentStatus === 'skipped') return current('已跳过', 'unchanged')
  return iteration
}

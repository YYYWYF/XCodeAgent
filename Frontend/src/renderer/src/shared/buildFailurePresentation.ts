import type { WorkflowBuildExecutionTask } from '../typings'

const failures: Record<string, { title: string; reason: string }> = {
  model_output_truncated: { title: '任务执行未完成', reason: '模型在当前阶段达到输出长度上限，未能完成任务。' },
  empty_agent_response: { title: '任务执行未完成', reason: '模型未返回有效结果，任务未能继续。' },
  invalid_structured_response: { title: '任务结果生成失败', reason: '模型未能正确提交任务执行结果。' },
  runner_protocol_error: { title: '任务执行未完成', reason: 'Agent 未能按要求完成当前任务。' },
  model_timeout: { title: '模型响应超时', reason: '模型响应超时，当前任务未完成。' },
  model_invocation_error: { title: '模型调用失败', reason: '模型服务暂时无法完成本次请求。' },
  cancelled: { title: '任务已停止', reason: '本次任务已被主动停止。' }
}

/** 失败文案仅按平台分类映射，禁止向用户回显模型名、Token 数或内部 JSON 协议。 */
export function buildFailurePresentation(task: WorkflowBuildExecutionTask): {
  title: string
  reason: string
  information: string[]
  suggestion?: string
} | undefined {
  const category = task.failure_category || ''
  const failure = failures[category]
  if (!failure) return undefined
  const execution = task.failure_detail?.execution as Record<string, unknown> | undefined
  const step = execution?.current_step
  const steps: Record<number, string> = {
    1: '任务理解与依赖核对', 2: '布局与结构实现', 3: '功能与状态接入', 4: '交付核对'
  }
  const information: string[] = []
  if (typeof step === 'number' && steps[step]) {
    information.push(`当前阶段：Step ${step} · ${steps[step]}`)
    if (step === 1) information.push('执行进度：尚未进入代码修改阶段')
  }
  const changed = execution?.changed_files
  information.push(
    execution?.code_changes_verified === true && Array.isArray(changed)
      ? changed.length ? `代码变更：已核实 ${changed.length} 个业务文件发生修改` : '代码变更：未产生业务代码修改'
      : '代码变更状态待核实'
  )
  return {
    ...failure,
    reason: category === 'model_output_truncated' && step === 1
      ? '模型在任务理解阶段达到输出长度上限，未能完成当前任务的分析与执行准备。'
      : failure.reason,
    information,
    suggestion: category === 'model_output_truncated'
      ? '请缩小当前任务的分析范围后重试，或联系管理员检查模型输出预算配置。'
      : undefined
  }
}

/** 分类标签与失败详情共用平台映射。 */
export function buildFailureTitle(category: unknown): string | undefined {
  return typeof category === 'string' ? failures[category]?.title : undefined
}

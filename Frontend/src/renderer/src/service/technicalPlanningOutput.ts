import type { TechnicalPlanningStep, WorkflowRunPayload } from '../typings/workflow'

/** 只接收 SDK 已解析的本轮步骤及生成中的公开 Markdown，忽略内部工具活动。 */
export function appendTechnicalPlanningStep(
  workflow: WorkflowRunPayload | undefined,
  value: unknown
): WorkflowRunPayload | undefined {
  if (!workflow || !value || typeof value !== 'object') return workflow
  const { runId, threadId, kind, id, step, status, text, detail, timestamp } = value as Record<string, unknown>
  if (runId !== workflow.runId || threadId !== workflow.threadId || typeof text !== 'string' || !text) return workflow
  if (kind === 'text') {
    // 正文分片没有步骤 ID。生成按顺序串行执行，校验或修复开始后不再接收上一段正文。
    const steps = workflow.technicalPlanningOutput
    const current = steps?.at(-1)
    if (!steps || current?.step !== 'generate' || current.status !== 'running') return workflow
    const updated = { ...current, markdown: (current.markdown ?? '') + text }
    return { ...workflow, technicalPlanningOutput: [...steps.slice(0, -1), updated] }
  }
  if ((kind !== 'activity' && kind !== 'retry') ||
      (step !== 'generate' && step !== 'validate' && step !== 'repair') ||
      (status !== 'running' && status !== 'completed' && status !== 'failed') ||
      typeof timestamp !== 'string' || !Number.isFinite(Date.parse(timestamp)) ||
      typeof id !== 'string' || !id) return workflow

  const entry: TechnicalPlanningStep = { id, step, status, text, timestamp }
  if (step === 'validate' && status === 'failed' && typeof detail === 'string') entry.detail = detail
  // 结束回执更新原行，始终保留步骤第一次出现的时间。
  const entries = [...(workflow.technicalPlanningOutput || [])]
  const index = entries.findIndex((item) => item.id === id)
  if (index < 0) entries.push(entry)
  else entries[index] = { ...entry, timestamp: entries[index].timestamp, markdown: entries[index].markdown }
  return { ...workflow, technicalPlanningOutput: entries }
}

/** 同轮业务快照只更新工作流事实，过程步骤仅来自当前客户端接收的事件。 */
export function retainTechnicalPlanningOutput(
  previous: WorkflowRunPayload | undefined,
  incoming: WorkflowRunPayload
): WorkflowRunPayload {
  return previous?.technicalPlanningOutput && !incoming.technicalPlanningOutput &&
    previous.runId === incoming.runId && previous.threadId === incoming.threadId
    ? { ...incoming, technicalPlanningOutput: previous.technicalPlanningOutput }
    : incoming
}

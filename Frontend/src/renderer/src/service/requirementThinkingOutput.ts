import type { RequirementThinkingState, WorkflowRunPayload } from '../typings/workflow'

/** 思考与正式输出各自独立限长，避免任一段超长挤掉另一段最新内容（便于及时发现复读幻觉）。 */
const MAX_REQUIREMENT_THINKING_CHARS = 16_000
const MAX_REQUIREMENT_OUTPUT_CHARS = 24_000

/** 保留尾部最新文本并标出前置省略号。 */
function boundTail(text: string, limit: number): string {
  return text.length > limit ? `……\n${text.slice(-(limit - 3))}` : text
}

/** 只接收本轮 AG-UI 推送的需求思考与正式正文过程增量，不写入文档正文或持久化历史。 */
export function appendRequirementThinking(
  workflow: WorkflowRunPayload | undefined,
  value: unknown
): WorkflowRunPayload | undefined {
  if (!workflow || !value || typeof value !== 'object') return workflow
  const { runId, threadId, kind, text, done } = value as Record<string, unknown>
  if (runId !== workflow.runId || threadId !== workflow.threadId) return workflow
  const streamKind = kind === 'output' ? 'output' : kind === 'thinking' ? 'thinking' : undefined
  if (!streamKind) return workflow
  const delta = typeof text === 'string' ? text : ''
  const finished = done === true
  if (!delta && !finished) return workflow
  const prev = workflow.requirementThinking
  if (!delta && (!prev || prev.stage === 'done')) return workflow
  const thinkingText = streamKind === 'thinking'
    ? boundTail((prev?.thinkingText ?? '') + delta, MAX_REQUIREMENT_THINKING_CHARS)
    : (prev?.thinkingText ?? '')
  const outputText = streamKind === 'output'
    ? boundTail((prev?.outputText ?? '') + delta, MAX_REQUIREMENT_OUTPUT_CHARS)
    : (prev?.outputText ?? '')
  const nextState: RequirementThinkingState = {
    thinkingText,
    outputText,
    stage: finished ? 'done' : streamKind
  }
  return { ...workflow, requirementThinking: nextState }
}

/** 同一运行的新业务快照未携带内存过程态时予以保留，换轮或换线程自动清空。 */
export function retainRequirementThinking(
  previous: WorkflowRunPayload | undefined,
  incoming: WorkflowRunPayload
): WorkflowRunPayload {
  return previous?.requirementThinking && !incoming.requirementThinking &&
    previous.runId === incoming.runId && previous.threadId === incoming.threadId
    ? { ...incoming, requirementThinking: previous.requirementThinking }
    : incoming
}

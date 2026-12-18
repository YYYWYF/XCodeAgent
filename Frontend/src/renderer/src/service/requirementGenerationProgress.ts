import type { WorkflowRunPayload } from '../typings'

/** 只展示当前运行、当前需求节点的实际进度。重入、换会话或换节点时不沿用旧步骤。 */
export function requirementGenerationProgress(workflow?: WorkflowRunPayload): string[] {
  if (!workflow) return []
  const messages: string[] = []
  for (const event of workflow.events ?? []) {
    if (event.runId && event.runId !== workflow.runId) continue
    if (event.threadId && event.threadId !== workflow.threadId) continue
    if (event.type === 'workflow.node.started') messages.length = 0
    if (event.nodeName !== 'requirements' || event.type !== 'workflow.node.progress') continue
    const message = event.message?.trim()
    if (message && message !== messages.at(-1)) messages.push(message)
  }
  return messages.slice(-6)
}

import { randomUUID } from '@ag-ui/client'
import { hasSubstantiveArtifactReference, isArtifactReference } from '../../../shared/workflowArtifactReference'
import type { ArtifactReference } from '../../../shared/workflowArtifactReference'
import { createAgUiHttpAgent } from './authentication'

export { hasSubstantiveArtifactReference, isArtifactReference }
export type { ArtifactReference }

const pendingReads = new Map<string, Promise<unknown>>()

/** 右侧面板和确认卡同时请求同一份资料时只发一次，结束后立即释放，重试仍会读盘。 */
export async function readWorkflowArtifact(
  workspaceRoot: string,
  reference: ArtifactReference
): Promise<unknown> {
  if (!workspaceRoot || !isArtifactReference(reference)) throw new Error('资料引用或工作区无效。')
  const base = window.devAgentStudio?.agentBaseUrl?.replace(/\/$/, '') || '/api/agent'
  const key = JSON.stringify([base, workspaceRoot, reference])
  const pending = pendingReads.get(key)
  if (pending) return pending
  const read = requestWorkflowArtifact(base, workspaceRoot, reference)
  pendingReads.set(key, read)
  try {
    return await read
  } finally {
    pendingReads.delete(key)
  }
}

/** 通过官方 AG-UI 客户端按需读取单份资料，读取失败不能回退到会话快照。 */
async function requestWorkflowArtifact(
  base: string,
  workspaceRoot: string,
  reference: ArtifactReference
): Promise<unknown> {
  const agent = createAgUiHttpAgent({
    url: `${base}/workflow-artifacts/run`,
    threadId: randomUUID()
  })
  const result = await agent.runAgent({
    forwardedProps: { artifact: { workspaceRoot, reference } }
  })
  const payload = (
    result.result as {
      workflowArtifact?: { status?: string; content?: unknown; error?: { message?: string } }
    }
  )?.workflowArtifact
  if (payload?.status !== 'completed') throw new Error(payload?.error?.message || '资料读取失败。')
  return payload.content
}

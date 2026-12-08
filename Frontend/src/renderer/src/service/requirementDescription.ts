import { randomUUID, type AgentSubscriber } from '@ag-ui/client'
import { createAgUiHttpAgent } from './authentication'

export type RequirementDescriptionImage = {
  name: string
  mediaType: 'image/png' | 'image/jpeg' | 'image/webp'
  base64: string
  previewUrl: string
}

export type RequirementDescriptionHtml = {
  name: string
  content: string
}

export type RequirementDescriptionDocument = {
  name: string
  base64: string
}

type GenerateInput = {
  htmlDocuments: RequirementDescriptionHtml[]
  screenshots: RequirementDescriptionImage[]
  requirementDocuments: RequirementDescriptionDocument[]
  supplement: string
  signal?: AbortSignal
}

type RequirementDescriptionPayload = {
  schemaVersion: 1
  runId: string
  threadId: string
  status: 'in_progress' | 'completed' | 'failed'
  description?: string
  error?: { type?: string; message?: string }
}

/** 返回独立需求生成入口，沿用当前 Electron 后端地址配置。 */
function getRequirementDescriptionUrl(): string {
  const agentBaseUrl = window.devAgentStudio?.agentBaseUrl
  return agentBaseUrl
    ? `${agentBaseUrl.replace(/\/$/, '')}/requirement-description/run`
    : '/api/agent/requirement-description/run'
}

/** 严格读取 AG-UI 信封，忽略其他事件或不完整状态。 */
function readPayload(value: unknown): RequirementDescriptionPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  const payload = value as Partial<RequirementDescriptionPayload>
  if (
    payload.schemaVersion !== 1 ||
    typeof payload.runId !== 'string' ||
    typeof payload.threadId !== 'string' ||
    !['in_progress', 'completed', 'failed'].includes(String(payload.status))
  )
    return undefined
  return payload as RequirementDescriptionPayload
}

/** 从状态快照或最终结果中提取需求生成信封。 */
function readState(value: unknown): RequirementDescriptionPayload | undefined {
  if (!value || typeof value !== 'object') return undefined
  return readPayload((value as { requirementDescription?: unknown }).requirementDescription)
}

/** 生成统一取消错误，关闭弹窗不会被误报为模型失败。 */
function createAbortError(): Error {
  const error = new Error('需求描述生成已取消。')
  error.name = 'AbortError'
  return error
}

/** 通过标准 AG-UI 提交多份素材，并只接收生成正文。 */
export async function generateRequirementDescription(input: GenerateInput): Promise<string> {
  const agent = createAgUiHttpAgent({ url: getRequirementDescriptionUrl(), threadId: randomUUID() })
  agent.addMessage({
    id: randomUUID(),
    role: 'user',
    content: '综合本次提供的页面截图、HTML 文件、需求文档和补充说明生成应用需求描述。'
  })
  let payload: RequirementDescriptionPayload | undefined
  const subscriber: AgentSubscriber = {
    onCustomEvent: ({ event }) => {
      if (event.name === 'requirement-description') payload = readPayload(event.value) ?? payload
    },
    onStateSnapshotEvent: ({ event }) => {
      payload = readState(event.snapshot) ?? payload
    }
  }
  const abort = (): void => agent.abortRun()
  input.signal?.addEventListener('abort', abort, { once: true })
  try {
    if (input.signal?.aborted) throw createAbortError()
    const result = await agent.runAgent(
      {
        forwardedProps: {
          requirementDescription: {
            htmlDocuments: input.htmlDocuments.map(({ name, content }) => ({ name, content })),
            screenshots: input.screenshots.map(({ name, mediaType, base64 }) => ({
              name,
              mediaType,
              base64
            })),
            requirementDocuments: input.requirementDocuments.map(({ name, base64 }) => ({
              name,
              base64
            })),
            supplement: input.supplement
          }
        }
      },
      subscriber
    )
    if (input.signal?.aborted) throw createAbortError()
    payload = readState(result.result) ?? payload
    if (!payload) throw new Error('需求生成接口没有返回有效的 AG-UI 状态。')
    if (payload.status === 'failed') throw new Error(payload.error?.message || '需求描述生成失败。')
    if (
      payload.status !== 'completed' ||
      typeof payload.description !== 'string' ||
      !payload.description.trim()
    )
      throw new Error('需求生成接口没有返回可回填的正文。')
    return payload.description.trim()
  } catch (error) {
    if (input.signal?.aborted) throw createAbortError()
    throw error
  } finally {
    input.signal?.removeEventListener('abort', abort)
  }
}

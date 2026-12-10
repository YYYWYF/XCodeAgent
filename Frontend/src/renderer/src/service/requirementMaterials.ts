import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import { createContext, useCallback, useEffect, useRef, useState } from 'react'
import type { RequirementImageEvidence, WorkflowRunPayload } from '../typings'
import { createAgUiHttpAgent } from './authentication'

export const MAX_REQUIREMENT_IMAGES = 4
export const MAX_REQUIREMENT_IMAGE_BYTES = 8 * 1024 * 1024
export const REQUIREMENT_IMAGE_ACCEPT = '.png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp'

type MaterialPayload = {
  status: 'in_progress' | 'completed' | 'failed'
  progress?: { message?: string }
  evidence?: RequirementImageEvidence
  error?: { message?: string }
}

export type RequirementMaterialBinding = { imageIndex: number } & (
  { mode: 'auto' | 'ignore' } | { mode: 'manual'; pageId: string }
)

export type RequirementMaterialReference = Pick<RequirementImageEvidence, 'pageName' | 'visualNotes'> & {
  imageIndex: number
  mode: RequirementMaterialBinding['mode']
  pageId: string | null
}

export type RequirementMaterialReview = {
  workspaceRoot: string
  planningThreadId: string
  gateId: string
  artifactRevision: string
}

/** 每次独立材料操作使用单独的 AG-UI thread，不占用正式规划运行。 */
function createMaterialAgent(): ReturnType<typeof createAgUiHttpAgent> {
  const base = window.devAgentStudio?.agentBaseUrl?.replace(/\/$/, '') ?? '/api/agent'
  return createAgUiHttpAgent({ url: `${base}/requirement-materials/run`, threadId: randomUUID() })
}

/** 仅接受结构完整的布局参考；没有关联时后端明确返回 null。 */
function isMaterialReference(value: unknown): value is RequirementMaterialReference {
  const item = value as Partial<RequirementMaterialReference> | undefined
  return Boolean(item && Number.isInteger(item.imageIndex) &&
    typeof item.pageName === 'string' && typeof item.visualNotes === 'string' &&
    (item.mode === 'auto' || item.mode === 'manual' || item.mode === 'ignore') &&
    (item.pageId === null || typeof item.pageId === 'string'))
}

/** 读取或保存一张截图的选择，只消费官方 AG-UI SDK 的最终业务回执。 */
export async function runRequirementMaterialReferences(
  review: RequirementMaterialReview,
  signal: AbortSignal,
  binding?: RequirementMaterialBinding
): Promise<RequirementMaterialReference[]> {
  signal.throwIfAborted()
  const agent = createMaterialAgent()
  /** 工作区或卡片切换时取消当前独立请求，不影响规划线程。 */
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const { result } = await agent.runAgent({ forwardedProps: {
      requirementMaterialReferences: { ...review, action: binding ? 'set_binding' : 'get', ...(binding ? { binding } : {}) }
    } })
    signal.throwIfAborted()
    const payload = (result as { requirementMaterialReferences?: {
      status: string; references?: unknown; error?: { message?: string }
    } } | undefined)?.requirementMaterialReferences
    if (payload?.status === 'failed') throw new Error(payload.error?.message || '截图关联操作失败，请重试。')
    if (payload?.status !== 'completed' || !Array.isArray(payload.references) ||
        !payload.references.every(isMaterialReference)) {
      throw new Error('未收到完整的截图关联结果，请重试。')
    }
    return payload.references
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

type MaterialReferenceState = {
  scope: string
  references?: RequirementMaterialReference[]
  loading?: boolean
  savingIndex?: number
  error?: string
}

type MaterialReferenceController = Omit<MaterialReferenceState, 'scope'> & {
  current: boolean
  retry: () => void
  setBinding: (binding: RequirementMaterialBinding) => void
}

export const RequirementMaterialReferencesContext = createContext<MaterialReferenceController | undefined>(undefined)

/** 为当前工作台或独立规划页建立一份关联状态，让确认区和预览共用回执。 */
export function useRequirementMaterialReferences(
  workspaceRoot: string | undefined,
  workflow: WorkflowRunPayload | undefined,
  enabled: boolean
): MaterialReferenceController {
  const thread = workflow?.threadId || ''
  const gate = workflow?.state?.application_planning_interrupt as {
    phase?: string; artifact?: string; gateId?: string; artifactRevision?: string
  } | undefined
  const scope = enabled && workspaceRoot && thread ? JSON.stringify([workspaceRoot, thread]) : ''
  const current = Boolean(scope && workflow?.summary.status === 'requires_user_input' &&
    gate?.phase === 'ui_confirmation' && gate.artifact === 'ui_designs' && gate.gateId && gate.artifactRevision)
  const gateId = current ? gate?.gateId : undefined
  const artifactRevision = current ? gate?.artifactRevision : undefined
  const [state, setState] = useState<MaterialReferenceState>({ scope: '' })
  const pending = useRef<AbortController>()

  /** 一次只读取或保存一项，切换审阅门后忽略旧回执，不用本地猜测匹配结果。 */
  const request = useCallback((binding?: RequirementMaterialBinding): void => {
    if (!workspaceRoot || !scope || !gateId || !artifactRevision || pending.current) return
    const abort = new AbortController()
    pending.current = abort
    setState((previous) => ({ scope, references: previous.scope === scope ? previous.references : undefined,
      loading: !binding, savingIndex: binding?.imageIndex }))
    void runRequirementMaterialReferences({ workspaceRoot, planningThreadId: thread, gateId, artifactRevision }, abort.signal, binding)
      .then((references) => {
        if (pending.current === abort) setState({ scope, references })
      })
      .catch((reason: unknown) => {
        if (pending.current !== abort) return
        const error = reason instanceof Error ? reason.message : '截图关联操作失败，请重试。'
        setState((previous) => ({ scope, references: previous.references, error }))
      })
      .finally(() => {
        if (pending.current === abort) pending.current = undefined
      })
  }, [workspaceRoot, scope, thread, gateId, artifactRevision])

  useEffect(() => {
    request()
    return () => {
      const old = pending.current
      pending.current = undefined
      old?.abort()
    }
  }, [request])

  const visibleState = scope && state.scope === scope ? state : undefined
  return {
    current, references: visibleState?.references,
    loading: current && (!visibleState || visibleState.loading),
    savingIndex: current ? visibleState?.savingIndex : undefined,
    error: current ? visibleState?.error : undefined,
    retry: () => request(), setBinding: request
  }
}

/** 允许常用截图格式，兼容桌面文件选择器未填 MIME 的情况；后端仍复核实际字节。 */
export function requirementImageMediaType(file: File): string | undefined {
  if (file.type === 'image/png' || file.type === 'image/jpeg' || file.type === 'image/webp') return file.type
  if (file.type && file.type !== 'application/octet-stream') return undefined
  const extension = file.name.split('.').pop()?.toLowerCase()
  if (extension === 'jpg' || extension === 'jpeg') return 'image/jpeg'
  if (extension === 'png' || extension === 'webp') return `image/${extension}`
  return undefined
}

/** 只读取显式选择的本地文件，不发送文件名或本机路径。 */
function readImageBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const value = reader.result
      if (typeof value === 'string' && value.includes(';base64,')) resolve(value.split(';base64,')[1])
      else reject(new Error('无法读取截图内容。'))
    }
    reader.onerror = () => reject(new Error('无法读取截图，请重新选择文件。'))
    reader.readAsDataURL(file)
  })
}

/** 从官方 AG-UI 状态快照或结束回执中读取识图业务数据。 */
function readMaterialPayload(snapshot: unknown): MaterialPayload | undefined {
  const value = (snapshot as { requirementMaterial?: MaterialPayload } | null)?.requirementMaterial
  if (value && ['in_progress', 'completed', 'failed'].includes(value.status)) return value
  return undefined
}

/** 通过独立 AG-UI 线程识别一张图片；关闭表单时中止在途网络请求。 */
export async function recognizeRequirementImage(
  file: File,
  signal: AbortSignal,
  onProgress: (message: string) => void
): Promise<RequirementImageEvidence> {
  const mediaType = requirementImageMediaType(file)
  if (!mediaType || !file.size || file.size > MAX_REQUIREMENT_IMAGE_BYTES) {
    throw new Error('请选择不超过 8 MB 的 PNG、JPG 或 WebP 图片。')
  }
  signal.throwIfAborted()
  const data = await readImageBase64(file)
  signal.throwIfAborted()
  const agent = createMaterialAgent()
  agent.addMessage({ id: randomUUID(), role: 'user', content: '识别一张应用需求截图。' })
  let received: MaterialPayload | undefined
  const subscriber: AgentSubscriber = {
    onStateSnapshotEvent: ({ event }) => {
      const payload = readMaterialPayload(event.snapshot)
      if (!payload) return
      received = payload
      if (payload.status === 'in_progress' && payload.progress?.message) onProgress(payload.progress.message)
    }
  }
  const abort = (): void => { agent.abortRun() } // 停止当前 AG-UI 运行，不影响其他模型调用。
  signal.addEventListener('abort', abort, { once: true })
  try {
    const response = await agent.runAgent({ forwardedProps: { requirementMaterial: { mediaType, data } } }, subscriber)
    signal.throwIfAborted()
    const payload = readMaterialPayload(response.result) ?? received
    if (payload?.status === 'failed') throw new Error(payload.error?.message || '截图识别失败，请重试。')
    const evidence = payload?.evidence
    if (payload?.status !== 'completed' || typeof evidence?.pageName !== 'string' ||
        typeof evidence?.visualNotes !== 'string' || typeof evidence?.observations !== 'string' ||
        !evidence.observations.trim()) {
      throw new Error('后端没有返回完整的识图结果，请重试。')
    }
    return evidence
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

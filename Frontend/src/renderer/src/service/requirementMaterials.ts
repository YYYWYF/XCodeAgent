import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import { createContext, useCallback, useEffect, useRef, useState } from 'react'
import type {
  RequirementImageDraft,
  RequirementImageEvidence,
  RequirementImageUpload,
  WorkflowRunPayload
} from '../typings'
import { createAgUiHttpAgent } from './authentication'

export const MAX_REQUIREMENT_IMAGES = 4
export const MAX_REQUIREMENT_IMAGE_BYTES = 8 * 1024 * 1024
export const REQUIREMENT_IMAGE_ACCEPT = '.png,.jpg,.jpeg,image/png,image/jpeg'

type MaterialPayload = {
  status: 'in_progress' | 'completed' | 'failed'
  progress?: { message?: string }
  evidence?: RequirementImageEvidence
  error?: { message?: string }
}

export type RequirementMaterialBinding = {
  pageId: string
  mode: 'images' | 'none'
  materialIds: string[]
  primaryMaterialId?: string
}

export type RequirementMaterialReference = Pick<RequirementImageEvidence, 'pageName' | 'observations' | 'visualNotes'> & {
  imageIndex: number
  materialId: string
  name: string
}

export type RequirementMaterialReferenceResult = {
  references: RequirementMaterialReference[]
  pageBindings: RequirementMaterialBinding[]
}

export type RequirementMaterialReview = {
  workspaceRoot: string
  planningThreadId: string
  gateId: string
  artifactRevision: string
}

/** 每次独立材料操作使用单独的 AG-UI thread，不占用正式规划运行。 */
export function createMaterialAgent(): ReturnType<typeof createAgUiHttpAgent> {
  const base = window.devAgentStudio?.agentBaseUrl?.replace(/\/$/, '') ?? '/api/agent'
  return createAgUiHttpAgent({ url: `${base}/requirement-materials/run`, threadId: randomUUID() })
}

/** 仅接受当前合同中的材料摘要和稳定标识，不回退到逐图页面绑定。 */
function isMaterialReference(value: unknown): value is RequirementMaterialReference {
  const item = value as Partial<RequirementMaterialReference> | undefined
  return Boolean(item && Number.isInteger(item.imageIndex) && typeof item.materialId === 'string' && item.materialId &&
    typeof item.name === 'string' && typeof item.pageName === 'string' &&
    typeof item.visualNotes === 'string' && typeof item.observations === 'string')
}

/** 校验按页面保存的引用；主要参考必须属于当前选择，不使用图片时列表为空。 */
function isPageBinding(value: unknown): value is RequirementMaterialBinding {
  const item = value as Partial<RequirementMaterialBinding> | undefined
  if (!item || typeof item.pageId !== 'string' || !item.pageId || !Array.isArray(item.materialIds) ||
      !item.materialIds.every((id) => typeof id === 'string' && Boolean(id)) ||
      new Set(item.materialIds).size !== item.materialIds.length) return false
  if (item.mode === 'none') return item.materialIds.length === 0 && item.primaryMaterialId == null
  return item.mode === 'images' && item.materialIds.length > 0 &&
    typeof item.primaryMaterialId === 'string' && item.materialIds.includes(item.primaryMaterialId)
}

/** 从 AG-UI 结束回执读取关联操作结果，业务失败不伪装成空列表。 */
function readReferenceResult(result: unknown): RequirementMaterialReferenceResult {
  const payload = (result as { requirementMaterialReferences?: {
    status?: string; references?: unknown; pageBindings?: unknown; error?: { message?: string }
  } } | undefined)?.requirementMaterialReferences
  if (payload?.status === 'failed') throw new Error(payload.error?.message || '截图关联操作失败，请重试。')
  if (payload?.status !== 'completed' || !Array.isArray(payload.references) ||
      !payload.references.every(isMaterialReference) || !Array.isArray(payload.pageBindings) ||
      !payload.pageBindings.every(isPageBinding)) throw new Error('未收到完整的截图关联结果，请重试。')
  const pageBindings = payload.pageBindings.map((binding) => ({
    pageId: binding.pageId, mode: binding.mode, materialIds: binding.materialIds,
    ...(typeof binding.primaryMaterialId === 'string' ? { primaryMaterialId: binding.primaryMaterialId } : {})
  }))
  return { references: payload.references, pageBindings }
}

/** 读取或保存一个页面的截图选择，只消费官方 AG-UI SDK 的最终业务回执。 */
export async function runRequirementMaterialReferences(
  review: RequirementMaterialReview,
  signal: AbortSignal,
  binding?: RequirementMaterialBinding
): Promise<RequirementMaterialReferenceResult> {
  signal.throwIfAborted()
  const agent = createMaterialAgent()
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const { result } = await agent.runAgent({ forwardedProps: {
      requirementMaterialReferences: { ...review, action: binding ? 'set_binding' : 'get', ...(binding ? { binding } : {}) }
    } })
    signal.throwIfAborted()
    return readReferenceResult(result)
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

/** 按当前审阅身份只读一张原图，允许后端返回 PNG、JPEG 或 WebP。 */
export async function readRequirementMaterialImage(
  review: RequirementMaterialReview, imageIndex: number, signal: AbortSignal
): Promise<string> {
  signal.throwIfAborted()
  const agent = createMaterialAgent()
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const { result } = await agent.runAgent({ forwardedProps: {
      requirementMaterialReferences: { ...review, action: 'get_image', imageIndex }
    } })
    signal.throwIfAborted()
    const payload = (result as { requirementMaterialReferences?: {
      status?: string; image?: { mediaType?: string; data?: string }; error?: { message?: string }
    } } | undefined)?.requirementMaterialReferences
    if (payload?.status === 'failed') throw new Error(payload.error?.message || '截图读取失败，请重试。')
    const image = payload?.image
    const validMedia = image?.mediaType === 'image/png' || image?.mediaType === 'image/jpeg' || image?.mediaType === 'image/webp'
    if (payload?.status !== 'completed' || !validMedia || typeof image.data !== 'string' || !image.data ||
        image.data.length > 4 * Math.ceil(MAX_REQUIREMENT_IMAGE_BYTES / 3) ||
        !/^[A-Za-z0-9+/]+={0,2}$/.test(image.data)) throw new Error('未收到完整的截图原图，请重试。')
    return `data:${image.mediaType};base64,${image.data}`
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

type MaterialReferenceState = RequirementMaterialReferenceResult & {
  scope: string
  loading?: boolean
  savingPageId?: string
  error?: string
}

type MaterialReferenceController = {
  current: boolean
  references?: RequirementMaterialReference[]
  pageBindings?: RequirementMaterialBinding[]
  loading?: boolean
  savingPageId?: string
  error?: string
  retry: () => void
  setBinding: (binding: RequirementMaterialBinding) => void
  readImage?: (imageIndex: number, signal: AbortSignal) => Promise<string>
}

export const RequirementMaterialReferencesContext = createContext<MaterialReferenceController | undefined>(undefined)

/** 为当前 UI 审阅门建立共享引用状态，页面列表和预览读取同一份服务端事实。 */
export function useRequirementMaterialReferences(
  workspaceRoot: string | undefined,
  workflow: WorkflowRunPayload | undefined,
  enabled: boolean
): MaterialReferenceController {
  const thread = workflow?.threadId || ''
  const gate = workflow?.state?.application_planning_interrupt as {
    phase?: string; artifact?: string; gateId?: string; artifactRevision?: string
  } | undefined
  const current = Boolean(enabled && workspaceRoot && thread && workflow?.summary.status === 'requires_user_input' &&
    gate?.phase === 'ui_confirmation' && gate.artifact === 'ui_designs' && gate.gateId && gate.artifactRevision)
  const gateId = current ? gate?.gateId : undefined
  const artifactRevision = current ? gate?.artifactRevision : undefined
  const scope = current ? JSON.stringify([workspaceRoot, thread, gateId, artifactRevision]) : ''
  const [state, setState] = useState<MaterialReferenceState>({ scope: '', references: [], pageBindings: [] })
  const pending = useRef<AbortController>()

  /** 一次只读取或保存一页，旧审阅门的迟到回执不会覆盖新门。 */
  const request = useCallback((binding?: RequirementMaterialBinding): void => {
    if (!workspaceRoot || !scope || !gateId || !artifactRevision || pending.current) return
    const abort = new AbortController()
    pending.current = abort
    setState((previous) => ({ scope, references: previous.scope === scope ? previous.references : [],
      pageBindings: previous.scope === scope ? previous.pageBindings : [],
      loading: !binding, savingPageId: binding?.pageId }))
    void runRequirementMaterialReferences({ workspaceRoot, planningThreadId: thread, gateId, artifactRevision }, abort.signal, binding)
      .then((result) => { if (pending.current === abort) setState({ scope, ...result }) })
      .catch((reason: unknown) => {
        if (pending.current !== abort) return
        setState((previous) => ({ ...previous, scope, loading: false, savingPageId: undefined,
          error: reason instanceof Error ? reason.message : '截图关联操作失败，请重试。' }))
      })
      .finally(() => { if (pending.current === abort) pending.current = undefined })
  }, [workspaceRoot, scope, thread, gateId, artifactRevision])

  useEffect(() => {
    request()
    return () => { const old = pending.current; pending.current = undefined; old?.abort() }
  }, [request])

  /** 图片读取不进入关联缓存，当前审阅门失效时拒绝发送。 */
  const readImage = useCallback((imageIndex: number, signal: AbortSignal): Promise<string> => {
    if (!workspaceRoot || !gateId || !artifactRevision) return Promise.reject(new Error('请返回当前 UI 设计稿审阅卡查看材料。'))
    return readRequirementMaterialImage({ workspaceRoot, planningThreadId: thread, gateId, artifactRevision }, imageIndex, signal)
  }, [workspaceRoot, thread, gateId, artifactRevision])

  const visible = scope && state.scope === scope ? state : undefined
  return {
    current, references: visible?.references, pageBindings: visible?.pageBindings,
    loading: current && (!visible || visible.loading), savingPageId: current ? visible?.savingPageId : undefined,
    error: current ? visible?.error : undefined, retry: () => request(), setBinding: request, readImage
  }
}

/** 新建界面只允许 PNG/JPG/JPEG，桌面文件选择器未填 MIME 时按扩展名判断。 */
export function requirementImageMediaType(file: File): string | undefined {
  if (file.type === 'image/png' || file.type === 'image/jpeg') return file.type
  if (file.type && file.type !== 'application/octet-stream') return undefined
  const extension = file.name.split('.').pop()?.toLowerCase()
  if (extension === 'jpg' || extension === 'jpeg') return 'image/jpeg'
  if (extension === 'png') return 'image/png'
  return undefined
}

/** 只读取用户显式选择的本地文件，并返回不含 Data URL 前缀的 Base64。 */
export function readLocalFileBase64(file: File, label = '文件'): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const value = reader.result
      if (typeof value === 'string' && value.includes(';base64,')) resolve(value.split(';base64,')[1])
      else reject(new Error(`无法读取${label}内容。`))
    }
    reader.onerror = () => reject(new Error(`无法读取${label}，请重新选择文件。`))
    reader.readAsDataURL(file)
  })
}

/** 将已识别图片随创建事务提交，原始文件名和完整识别候选一并保留。 */
export async function prepareRequirementImageUploads(images: RequirementImageDraft[]): Promise<RequirementImageUpload[]> {
  const uploads: RequirementImageUpload[] = []
  for (const image of images) {
    const mediaType = requirementImageMediaType(image.file)
    if (image.status !== 'recognized' || !image.evidence || !mediaType || !image.file.size ||
        image.file.size > MAX_REQUIREMENT_IMAGE_BYTES) throw new Error('请先识别截图，或移除不使用的图片。')
    uploads.push({ name: image.file.name, pageName: image.evidence.pageName,
      observations: image.evidence.observations, visualNotes: image.evidence.visualNotes,
      ...(image.evidence.recognition ? { recognition: image.evidence.recognition } : {}),
      image: { mediaType: mediaType as RequirementImageUpload['image']['mediaType'],
        data: await readLocalFileBase64(image.file, '截图') } })
  }
  return uploads
}

/** 从官方 AG-UI 状态快照或结束回执中读取识图业务数据。 */
function readMaterialPayload(snapshot: unknown): MaterialPayload | undefined {
  const value = (snapshot as { requirementMaterial?: MaterialPayload } | null)?.requirementMaterial
  if (value && ['in_progress', 'completed', 'failed'].includes(value.status)) return value
  return undefined
}

/** 严格读取完整识图候选，失败或缺字段都不能把材料标为成功。 */
function recognizedEvidence(payload: MaterialPayload | undefined): RequirementImageEvidence {
  if (payload?.status === 'failed') throw new Error(payload.error?.message || '截图识别失败，请重试。')
  const evidence = payload?.evidence
  if (payload?.status !== 'completed' || typeof evidence?.pageName !== 'string' ||
      typeof evidence?.visualNotes !== 'string' || typeof evidence?.observations !== 'string' ||
      !evidence.observations.trim() || (evidence.recognition !== undefined &&
        (typeof evidence.recognition !== 'object' || evidence.recognition === null || Array.isArray(evidence.recognition)))) {
    throw new Error('后端没有返回完整的识图结果，请重试。')
  }
  return evidence
}

/** 通过独立 AG-UI 线程识别一张图片；关闭表单时中止在途网络请求。 */
export async function recognizeRequirementImage(
  file: File,
  signal: AbortSignal,
  onProgress: (message: string) => void,
  context = ''
): Promise<RequirementImageEvidence> {
  const mediaType = requirementImageMediaType(file)
  if (!mediaType || !file.size || file.size > MAX_REQUIREMENT_IMAGE_BYTES) throw new Error('请选择不超过 8 MB 的 PNG、JPG 或 JPEG 图片。')
  signal.throwIfAborted()
  const data = await readLocalFileBase64(file, '截图')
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
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const response = await agent.runAgent({ forwardedProps: {
      requirementMaterial: { mediaType, data, ...(context ? { context } : {}) }
    } }, subscriber)
    signal.throwIfAborted()
    const payload = readMaterialPayload(response.result) ?? received
    return recognizedEvidence(payload)
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

/** 同一批多图只发起一次联合识别，所有原图的全局视图先于细节切片进入模型。 */
export async function recognizeRequirementImages(
  files: File[], context: string, signal: AbortSignal, onProgress: (message: string) => void
): Promise<RequirementImageEvidence> {
  if (!files.length || files.length > MAX_REQUIREMENT_IMAGES) throw new Error('请选择一至四张截图进行联合识别。')
  const images: Array<{ mediaType: string; data: string }> = []
  for (const file of files) {
    const mediaType = requirementImageMediaType(file)
    if (!mediaType || !file.size || file.size > MAX_REQUIREMENT_IMAGE_BYTES) throw new Error('请选择不超过 8 MB 的 PNG、JPG 或 JPEG 图片。')
    signal.throwIfAborted()
    images.push({ mediaType, data: await readLocalFileBase64(file, '截图') })
  }
  signal.throwIfAborted()
  const agent = createMaterialAgent()
  agent.addMessage({ id: randomUUID(), role: 'user', content: '联合识别一批应用需求截图。' })
  let received: MaterialPayload | undefined
  const subscriber: AgentSubscriber = {
    onStateSnapshotEvent: ({ event }) => {
      const payload = readMaterialPayload(event.snapshot)
      if (!payload) return
      received = payload
      if (payload.status === 'in_progress' && payload.progress?.message) onProgress(payload.progress.message)
    }
  }
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const response = await agent.runAgent({ forwardedProps: { requirementImages: { images, context } } }, subscriber)
    signal.throwIfAborted()
    return recognizedEvidence(readMaterialPayload(response.result) ?? received)
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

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
import { listMaterials, readMaterial, readMaterialAsset } from './requirementMaterialBrowser'
import type {
  RequirementMaterialScope, RequirementMaterialListResult, RequirementMaterialContent, RequirementMaterialAssetContent
} from './requirementMaterialBrowser'
import { readMaterialLiveOutput, type MaterialLiveOutput } from './requirementMaterialLiveOutput'
import { recognizeRequirementFile, requirementFileMediaType } from './requirementMaterialFiles'
export { createRequirementMaterialHtmlPreview } from './requirementMaterialBrowser'
export type {
  RequirementMaterialScope, RequirementMaterialMetadata, RequirementMaterialListResult,
  RequirementMaterialContent, RequirementMaterialHtmlPreview,
  RequirementMaterialProjectFile, RequirementMaterialAssetContent
} from './requirementMaterialBrowser'

export const MAX_REQUIREMENT_IMAGES = 4
export const MAX_REQUIREMENT_IMAGE_BYTES = 8 * 1024 * 1024
export const REQUIREMENT_IMAGE_ACCEPT = '.png,.jpg,.jpeg,image/png,image/jpeg'

type MaterialPayload = {
  status: 'in_progress' | 'completed' | 'failed'
  progress?: { message?: string }
  liveOutput?: unknown
  evidence?: RequirementImageEvidence
  error?: { message?: string }
}

export type RequirementMaterialBinding = {
  pageId: string
  mode: 'images' | 'materials' | 'none'
  materialIds: string[]
  primaryMaterialId?: string
}

export type RequirementMaterialReference = Pick<RequirementImageEvidence, 'pageName' | 'observations' | 'visualNotes'> & {
  kind: 'image' | 'html'
  imageIndex: number | null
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

/** 通过独立材料 AG-UI 读取已落盘清单，不加载聊天材料或改变规划绑定。 */
export function listRequirementMaterials(scope: RequirementMaterialScope, signal: AbortSignal): Promise<RequirementMaterialListResult> {
  return listMaterials(createMaterialAgent, scope, signal)
}

/** 按应用和稳定材料身份只读内容；HTML 返回禁脚本与禁网络的 iframe 配置。 */
export function readRequirementMaterial(
  target: RequirementMaterialScope & { materialId: string }, signal: AbortSignal
): Promise<RequirementMaterialContent> {
  return readMaterial(createMaterialAgent, target, signal)
}

/** 按需只读 HTML 工程 ZIP 落盘目录中的单个文件，供设计阶段「源码」目录树浏览。 */
export function readRequirementMaterialAsset(
  target: RequirementMaterialScope & { materialId: string; assetPath: string }, signal: AbortSignal
): Promise<RequirementMaterialAssetContent> {
  return readMaterialAsset(createMaterialAgent, target, signal)
}

/** 仅接受当前合同中的图片或 HTML 摘要，图片索引不能用于 HTML 原型。 */
function isMaterialReference(value: unknown): value is RequirementMaterialReference {
  const item = value as Partial<RequirementMaterialReference> | undefined
  const validSource = item?.kind === 'image'
    ? Number.isInteger(item.imageIndex) && Number(item.imageIndex) >= 0
    : item?.kind === 'html' && item.imageIndex === null
  return Boolean(item && validSource && typeof item.materialId === 'string' && item.materialId &&
    typeof item.name === 'string' && typeof item.pageName === 'string' &&
    typeof item.visualNotes === 'string' && typeof item.observations === 'string')
}

/** 校验当前页面绑定；图片保留多选主图合同，HTML 仅允许单项且不设置主图。 */
function isPageBinding(value: unknown): value is RequirementMaterialBinding {
  const item = value as Partial<RequirementMaterialBinding> | undefined
  if (!item || typeof item.pageId !== 'string' || !item.pageId || !Array.isArray(item.materialIds) ||
      !item.materialIds.every((id) => typeof id === 'string' && Boolean(id)) ||
      new Set(item.materialIds).size !== item.materialIds.length) return false
  if (item.mode === 'none') return item.materialIds.length === 0 && item.primaryMaterialId == null
  if (item.mode === 'materials') return item.materialIds.length === 1 && item.primaryMaterialId == null
  return item.mode === 'images' && item.materialIds.length > 0 &&
    typeof item.primaryMaterialId === 'string' && item.materialIds.includes(item.primaryMaterialId)
}

/** 从 AG-UI 结束回执读取关联操作结果，拒绝重复身份、悬空引用和材料类型混用。 */
function readReferenceResult(result: unknown): RequirementMaterialReferenceResult {
  const payload = (result as { requirementMaterialReferences?: {
    status?: string; references?: unknown; pageBindings?: unknown; error?: { message?: string }
  } } | undefined)?.requirementMaterialReferences
  if (payload?.status === 'failed') throw new Error(payload.error?.message || '参考材料操作失败，请重试。')
  if (payload?.status !== 'completed' || !Array.isArray(payload.references) ||
      !payload.references.every(isMaterialReference) || !Array.isArray(payload.pageBindings) ||
      !payload.pageBindings.every(isPageBinding)) throw new Error('未收到完整的参考材料结果，请重试。')
  const references = payload.references
  const kinds = new Map(references.map((item) => [item.materialId, item.kind]))
  const imageIndexes = references.filter((item) => item.kind === 'image').map((item) => item.imageIndex)
  if (kinds.size !== references.length || new Set(imageIndexes).size !== imageIndexes.length ||
      new Set(payload.pageBindings.map((binding) => binding.pageId)).size !== payload.pageBindings.length ||
      payload.pageBindings.some((binding) => binding.materialIds.some((id) =>
        kinds.get(id) !== (binding.mode === 'materials' ? 'html' : 'image')))) {
    throw new Error('参考材料绑定与清单不一致，请重新读取。')
  }
  const pageBindings = payload.pageBindings.map((binding) => ({
    pageId: binding.pageId, mode: binding.mode, materialIds: binding.materialIds,
    ...(typeof binding.primaryMaterialId === 'string' ? { primaryMaterialId: binding.primaryMaterialId } : {})
  }))
  return { references, pageBindings }
}

/** 读取或保存一个页面的参考选择，只消费官方 AG-UI SDK 的最终业务回执。 */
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

/** 显式生成时识别并落盘一张截图，保存动作由后端原子绑定本页，不另发绑定请求。 */
async function addRequirementMaterialImage(
  review: RequirementMaterialReview, file: File, pageId: string, signal: AbortSignal,
  onProgress: (message: string) => void
): Promise<RequirementMaterialReferenceResult> {
  onProgress('正在识别 UI 截图…')
  const evidence = await recognizeRequirementImage(file, signal, onProgress,
    '仅提取本页面的视觉用途、布局和样式参考；不修改应用配置、需求文档或正式产物。')
  signal.throwIfAborted()
  const data = await readLocalFileBase64(file, '截图')
  signal.throwIfAborted()
  onProgress('正在保存截图及识别结果…')
  const agent = createMaterialAgent()
  /** 中止本次独立材料动作，防止旧审阅门继续消费截图。 */
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const { result } = await agent.runAgent({ forwardedProps: { requirementMaterialReferences: {
      ...review, action: 'add_image', pageId, image: {
        name: file.name, pageName: evidence.pageName, observations: evidence.observations,
        visualNotes: evidence.visualNotes, ...(evidence.recognition ? { recognition: evidence.recognition } : {}),
        image: { mediaType: requirementImageMediaType(file), data }
      }
    } } })
    signal.throwIfAborted()
    const saved = readReferenceResult(result)
    if (saved.pageBindings.find((binding) => binding.pageId === pageId)?.mode !== 'images') {
      throw new Error('截图已保存但未收到本页绑定，请重试。')
    }
    return saved
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

/** 显式生成时识别并落盘单文件 HTML 或原生 HTML 工程 ZIP，保存动作由后端原子绑定本页。 */
async function addRequirementMaterialHtml(
  review: RequirementMaterialReview, file: File, pageId: string, signal: AbortSignal,
  onProgress: (message: string) => void
): Promise<RequirementMaterialReferenceResult> {
  const mediaType = requirementFileMediaType(file, 'html')
  if (!mediaType) throw new Error('请选择不超过 16 MB 的 HTML 或原生 HTML 工程 ZIP 文件。')
  onProgress('正在识别 HTML 原型…')
  const evidence = await recognizeRequirementFile(file, 'html', signal, (progress) => onProgress(progress))
  signal.throwIfAborted()
  const data = await readLocalFileBase64(file, 'HTML 原型')
  signal.throwIfAborted()
  onProgress('正在保存 HTML 原型及识别结果…')
  const agent = createMaterialAgent()
  /** 中止本次独立材料动作，防止旧审阅门继续消费 HTML 原型。 */
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const { result } = await agent.runAgent({ forwardedProps: { requirementMaterialReferences: {
      ...review, action: 'add_html', pageId, file: {
        kind: 'html',
        name: file.name,
        mediaType,
        data,
        entries: evidence.entries.map((entry) => ({
          materialId: entry.materialId,
          name: entry.name,
          kind: entry.kind,
          observations: entry.observations,
          visualNotes: entry.visualNotes,
          issues: entry.issues,
          sourceLocations: entry.sourceLocations
        }))
      }
    } } })
    signal.throwIfAborted()
    const saved = readReferenceResult(result)
    if (saved.pageBindings.find((binding) => binding.pageId === pageId)?.mode !== 'materials') {
      throw new Error('HTML 原型已保存但未收到本页绑定，请重试。')
    }
    return saved
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

type MaterialReferenceState = RequirementMaterialReferenceResult & {
  scope: string
  loading?: boolean
  savingPageId?: string
  progress?: string
  error?: string
}

type MaterialReferenceController = {
  current: boolean
  references?: RequirementMaterialReference[]
  pageBindings?: RequirementMaterialBinding[]
  loading?: boolean
  savingPageId?: string
  progress?: string
  error?: string
  retry: () => void
  setBinding: (binding: RequirementMaterialBinding) => void
  addImage?: (file: File, pageId: string) => Promise<RequirementMaterialReferenceResult>
  addHtml?: (file: File, pageId: string) => Promise<RequirementMaterialReferenceResult>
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
  const activeScope = useRef(scope)
  activeScope.current = scope

  /** 一次只读取或保存一页，旧审阅门的迟到回执不会覆盖新门。 */
  const request = useCallback((binding?: RequirementMaterialBinding): void => {
    if (!workspaceRoot || !scope || !gateId || !artifactRevision || pending.current) return
    const abort = new AbortController()
    pending.current = abort
    setState((previous) => ({ scope, references: previous.scope === scope ? previous.references : [],
      pageBindings: previous.scope === scope ? previous.pageBindings : [],
      loading: !binding, savingPageId: binding?.pageId }))
    void runRequirementMaterialReferences({ workspaceRoot, planningThreadId: thread, gateId, artifactRevision }, abort.signal, binding)
      .then((result) => {
        abort.signal.throwIfAborted()
        if (pending.current === abort && activeScope.current === scope) setState({ scope, ...result })
      })
      .catch((reason: unknown) => {
        if (pending.current !== abort) return
        setState((previous) => ({ ...previous, scope, loading: false, savingPageId: undefined,
          error: reason instanceof Error ? reason.message : '参考材料操作失败，请重试。' }))
      })
      .finally(() => { if (pending.current === abort) pending.current = undefined })
  }, [workspaceRoot, scope, thread, gateId, artifactRevision])

  useEffect(() => {
    request()
    return () => { const old = pending.current; pending.current = undefined; old?.abort() }
  }, [request])

  /** 新截图仅由显式生成发起，识别和落盘共享保存锁，失效或失败均拒绝生成并释放锁。 */
  const addImage = useCallback(async (file: File, pageId: string): Promise<RequirementMaterialReferenceResult> => {
    if (!workspaceRoot || !scope || !gateId || !artifactRevision || activeScope.current !== scope) {
      throw new Error('请返回当前 UI 设计稿审阅卡添加截图。')
    }
    if (!pageId || pending.current) throw new Error('参考材料正在处理，请稍后重试。')
    const abort = new AbortController()
    pending.current = abort
    setState((previous) => ({ scope, references: previous.scope === scope ? previous.references : [],
      pageBindings: previous.scope === scope ? previous.pageBindings : [], savingPageId: pageId,
      progress: '正在识别 UI 截图…' }))
    /** 只更新仍属于本门、本次请求的进度，不让迟到状态污染下一门。 */
    const onProgress = (progress: string): void => {
      if (!abort.signal.aborted && pending.current === abort && activeScope.current === scope) {
        setState((previous) => ({ ...previous, progress }))
      }
    }
    try {
      const result = await addRequirementMaterialImage({ workspaceRoot, planningThreadId: thread, gateId, artifactRevision },
        file, pageId, abort.signal, onProgress)
      abort.signal.throwIfAborted()
      if (pending.current !== abort || activeScope.current !== scope) throw new Error('当前 UI 审阅门已失效，请重新选择截图。')
      setState({ scope, ...result })
      return result
    } catch (reason: unknown) {
      if (pending.current === abort && activeScope.current === scope) {
        setState((previous) => ({ ...previous, loading: false, savingPageId: undefined, progress: undefined,
          error: reason instanceof Error ? reason.message : '参考材料操作失败，请重试。' }))
      }
      throw reason
    } finally {
      if (pending.current === abort) pending.current = undefined
    }
  }, [workspaceRoot, scope, thread, gateId, artifactRevision])

  /** 新 HTML 原型或原生工程 ZIP 仅由显式生成发起，与新增截图共享保存锁，保存成功才允许生成。 */
  const addHtml = useCallback(async (file: File, pageId: string): Promise<RequirementMaterialReferenceResult> => {
    if (!workspaceRoot || !scope || !gateId || !artifactRevision || activeScope.current !== scope) {
      throw new Error('请返回当前 UI 设计稿审阅卡添加 HTML 原型。')
    }
    if (!pageId || pending.current) throw new Error('参考材料正在处理，请稍后重试。')
    const abort = new AbortController()
    pending.current = abort
    setState((previous) => ({ scope, references: previous.scope === scope ? previous.references : [],
      pageBindings: previous.scope === scope ? previous.pageBindings : [], savingPageId: pageId,
      progress: '正在识别 HTML 原型…' }))
    /** 只更新仍属于本门、本次请求的进度，不让迟到状态污染下一门。 */
    const onProgress = (progress: string): void => {
      if (!abort.signal.aborted && pending.current === abort && activeScope.current === scope) {
        setState((previous) => ({ ...previous, progress }))
      }
    }
    try {
      const result = await addRequirementMaterialHtml({ workspaceRoot, planningThreadId: thread, gateId, artifactRevision },
        file, pageId, abort.signal, onProgress)
      abort.signal.throwIfAborted()
      if (pending.current !== abort || activeScope.current !== scope) throw new Error('当前 UI 审阅门已失效，请重新选择 HTML 原型。')
      setState({ scope, ...result })
      return result
    } catch (reason: unknown) {
      if (pending.current === abort && activeScope.current === scope) {
        setState((previous) => ({ ...previous, loading: false, savingPageId: undefined, progress: undefined,
          error: reason instanceof Error ? reason.message : '参考材料操作失败，请重试。' }))
      }
      throw reason
    } finally {
      if (pending.current === abort) pending.current = undefined
    }
  }, [workspaceRoot, scope, thread, gateId, artifactRevision])

  /** 图片读取不进入关联缓存，HTML 索引和当前审阅门之外的读取一律拒绝。 */
  const readImage = useCallback((imageIndex: number, signal: AbortSignal): Promise<string> => {
    if (!workspaceRoot || !scope || activeScope.current !== scope || !gateId || !artifactRevision) {
      return Promise.reject(new Error('请返回当前 UI 设计稿审阅卡查看材料。'))
    }
    if (state.scope !== scope || !state.references.some((item) => item.kind === 'image' && item.imageIndex === imageIndex)) {
      return Promise.reject(new Error('请选择当前清单中的图片参考，HTML 原型不能读取为截图。'))
    }
    return readRequirementMaterialImage({ workspaceRoot, planningThreadId: thread, gateId, artifactRevision }, imageIndex, signal)
  }, [workspaceRoot, scope, thread, gateId, artifactRevision, state.scope, state.references])

  const visible = scope && state.scope === scope ? state : undefined
  return {
    current, references: visible?.references, pageBindings: visible?.pageBindings,
    loading: current && (!visible || visible.loading), savingPageId: current ? visible?.savingPageId : undefined,
    progress: current ? visible?.progress : undefined,
    error: current ? visible?.error : undefined, retry: () => request(), setBinding: request, addImage, addHtml, readImage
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
  onProgress: (message: string, liveOutput?: MaterialLiveOutput) => void,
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
      if (payload.status === 'in_progress' && payload.progress?.message) {
        onProgress(payload.progress.message, readMaterialLiveOutput(payload.liveOutput))
      }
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
  files: File[], context: string, signal: AbortSignal,
  onProgress: (message: string, liveOutput?: MaterialLiveOutput) => void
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
      if (payload.status === 'in_progress' && payload.progress?.message) {
        onProgress(payload.progress.message, readMaterialLiveOutput(payload.liveOutput))
      }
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

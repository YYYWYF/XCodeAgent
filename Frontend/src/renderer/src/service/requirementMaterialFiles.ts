import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import type {
  RequirementFileDraft,
  RequirementFileEvidence,
  RequirementFileUpload,
  RequirementMaterialEntry
} from '../typings'
import { createMaterialAgent, readLocalFileBase64 } from './requirementMaterials'

export const MAX_REQUIREMENT_FILE_BYTES = 16 * 1024 * 1024
export const REQUIREMENT_DOCUMENT_ACCEPT = '.docx,.md,.zip'
export const REQUIREMENT_HTML_ACCEPT = '.html,.zip'

export type RequirementMergeMaterial = {
  name: string
  kind: 'document' | 'html' | 'image'
  observations: string
  visualNotes: string
  recognition?: Record<string, unknown>
  issues?: string[]
}

export type RequirementMaterialMergeResult = {
  description: string
  conflicts: string[]
  questions: string[]
}

type FilePayload = {
  status: 'in_progress' | 'completed' | 'failed'
  progress?: { message?: string }
  entries?: unknown
  description?: unknown
  conflicts?: unknown
  questions?: unknown
  error?: { message?: string }
}

/** 根据入口和扩展名限定文件类型；MIME 仅作传输提示，后端仍检查真实内容。 */
export function requirementFileMediaType(file: File, kind: 'document' | 'html'): string | undefined {
  const extension = file.name.split('.').pop()?.toLowerCase()
  if (extension === 'zip') return file.type || 'application/zip'
  if (kind === 'document' && extension === 'docx') {
    return file.type || 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
  }
  if (kind === 'document' && extension === 'md') return file.type || 'text/markdown'
  if (kind === 'html' && extension === 'html') return file.type || 'text/html'
  return undefined
}

/** 校验 ZIP 展开条目的结构，缺失字段或不完整结果均交用户重试。 */
function isMaterialEntry(value: unknown): value is RequirementMaterialEntry {
  const item = value as Partial<RequirementMaterialEntry> | undefined
  return Boolean(item && typeof item.materialId === 'string' && item.materialId && typeof item.name === 'string' && item.name &&
    (item.kind === 'document' || item.kind === 'html') && typeof item.observations === 'string' && item.observations.trim() &&
    typeof item.visualNotes === 'string' && Array.isArray(item.issues) && item.issues.every((issue) => typeof issue === 'string') &&
    (item.sourceLocations === undefined || (Array.isArray(item.sourceLocations) && item.sourceLocations.every(
      (location) => typeof location === 'object' && location !== null && !Array.isArray(location)))))
}

/** 从状态快照和最终回执中读取同一材料业务的进度与结果。 */
function readFilePayload(snapshot: unknown): FilePayload | undefined {
  const value = (snapshot as { requirementMaterial?: FilePayload } | null)?.requirementMaterial
  return value && ['in_progress', 'completed', 'failed'].includes(value.status) ? value : undefined
}

/** 订阅独立材料 AG-UI 运行，实时进度和最终结果使用同一官方事件流。 */
function materialSubscriber(onProgress: ((message: string) => void) | undefined, receive: (payload: FilePayload) => void): AgentSubscriber {
  return {
    onStateSnapshotEvent: ({ event }) => {
      const payload = readFilePayload(event.snapshot)
      if (!payload) return
      receive(payload)
      if (payload.status === 'in_progress' && payload.progress?.message) onProgress?.(payload.progress.message)
    }
  }
}

/** 将文件读取、取消监听和 AG-UI 运行串成一次可取消操作。 */
async function runFileOperation(
  forwardedProps: Record<string, unknown>,
  signal: AbortSignal,
  onProgress?: (message: string) => void
): Promise<FilePayload> {
  signal.throwIfAborted()
  const agent = createMaterialAgent()
  let received: FilePayload | undefined
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const response = await agent.runAgent({ forwardedProps }, materialSubscriber(onProgress, (payload) => { received = payload }))
    signal.throwIfAborted()
    return readFilePayload(response.result) ?? received ?? { status: 'failed' }
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

/** 将文档、HTML 或项目 ZIP 交给后端安全解析和识别，不在前端执行其中内容。 */
export async function recognizeRequirementFile(
  file: File,
  kind: 'document' | 'html',
  signal: AbortSignal,
  onProgress: (message: string) => void
): Promise<RequirementFileEvidence> {
  const mediaType = requirementFileMediaType(file, kind)
  if (!mediaType || !file.size || file.size > MAX_REQUIREMENT_FILE_BYTES) {
    throw new Error(kind === 'document' ? '请选择不超过 16 MB 的 DOCX、MD 或 ZIP 文件。' : '请选择不超过 16 MB 的 HTML 或 ZIP 文件。')
  }
  signal.throwIfAborted()
  const upload: RequirementFileUpload = { kind, name: file.name, mediaType, data: await readLocalFileBase64(file, '材料文件') }
  signal.throwIfAborted()
  const agent = createMaterialAgent()
  agent.addMessage({ id: randomUUID(), role: 'user', content: kind === 'document' ? '识别需求文档。' : '识别 HTML 原型。' })
  let received: FilePayload | undefined
  const subscriber = materialSubscriber(onProgress, (payload) => { received = payload })
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const response = await agent.runAgent({ forwardedProps: { requirementFile: upload } }, subscriber)
    signal.throwIfAborted()
    const payload = readFilePayload(response.result) ?? received
    if (payload?.status === 'failed') throw new Error(payload.error?.message || '材料识别失败，请重试。')
    if (payload?.status !== 'completed' || !Array.isArray(payload.entries) || !payload.entries.length ||
        !payload.entries.every(isMaterialEntry)) throw new Error('后端没有返回完整的材料识别结果，请重试。')
    return { entries: payload.entries }
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

/** 把用户文字和已成功材料整理成一份需求草稿，返回冲突和问题供显式核对。 */
export async function mergeRequirementMaterials(
  description: string,
  materials: RequirementMergeMaterial[],
  signal: AbortSignal,
  onProgress?: (message: string) => void
): Promise<RequirementMaterialMergeResult> {
  if (!materials.length) throw new Error('请先添加并成功识别材料。')
  const payload = await runFileOperation({ requirementMaterialMerge: { description, materials } }, signal, onProgress)
  if (payload.status === 'failed') throw new Error(payload.error?.message || '合并需求失败，请重试。')
  if (payload.status !== 'completed' || typeof payload.description !== 'string' || !payload.description.trim() ||
      !Array.isArray(payload.conflicts) || !payload.conflicts.every((item) => typeof item === 'string') ||
      !Array.isArray(payload.questions) || !payload.questions.every((item) => typeof item === 'string')) {
    throw new Error('后端没有返回完整的需求合并结果，请重试。')
  }
  return { description: payload.description, conflicts: payload.conflicts, questions: payload.questions }
}

/** 创建事务只提交已识别原文件，后端重新解析，不信任前端展开结果作为安全依据。 */
export async function prepareRequirementFileUploads(files: RequirementFileDraft[]): Promise<RequirementFileUpload[]> {
  const uploads: RequirementFileUpload[] = []
  for (const draft of files) {
    const mediaType = requirementFileMediaType(draft.file, draft.kind)
    if (draft.status !== 'recognized' || !draft.evidence?.entries.length || !mediaType || !draft.file.size ||
        draft.file.size > MAX_REQUIREMENT_FILE_BYTES) throw new Error('请先识别材料文件，或移除不使用的文件。')
    uploads.push({ kind: draft.kind, name: draft.file.name, mediaType,
      data: await readLocalFileBase64(draft.file, '材料文件') })
  }
  return uploads
}

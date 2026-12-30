import { randomUUID } from '@ag-ui/client'
import type { AgentSubscriber } from '@ag-ui/client'
import type {
  RequirementFileDraft,
  RequirementFileEvidence,
  RequirementFileUpload,
  RequirementMaterialEntry
} from '../typings'
import { createMaterialAgent, readLocalFileBase64 } from './requirementMaterials'
import { readMaterialLiveOutput, type MaterialLiveOutput } from './requirementMaterialLiveOutput'

export const MAX_REQUIREMENT_FILES = 64
export const MAX_REQUIREMENT_FILE_BYTES = 16 * 1024 * 1024
export const REQUIREMENT_DOCUMENT_ACCEPT = '.docx,.md'
export const REQUIREMENT_HTML_ACCEPT = '.html,.zip'

/** 统计当前已上传文档与 HTML 占用的数量配额：已识别文件按展开条目数计，未识别文件按 1 份计。 */
export function countRequirementFileUnits(files: RequirementFileDraft[]): number {
  return files.reduce((total, draft) => total + (
    draft.status === 'recognized' && draft.evidence?.entries.length
      ? draft.evidence.entries.length
      : 1
  ), 0)
}

export type RequirementMergeMaterial = {
  name: string
  kind: 'document' | 'html' | 'image'
  observations: string
  visualNotes: string
  issues?: string[]
  /** 已核实的事实级细节（不含推断），用于在合并时保留 HTML 交互触发链等关键事实。 */
  facts?: string[]
}

export type RequirementMaterialMergeResult = {
  description: string
}

type FilePayload = {
  status: 'in_progress' | 'completed' | 'failed'
  progress?: { message?: string }
  liveOutput?: unknown
  entries?: unknown
  description?: unknown
  error?: { message?: string }
}

/** 根据入口和扩展名限定文件类型；PRD 仅支持 DOCX/MD，HTML 支持 HTML/ZIP，后端仍检查真实内容。 */
export function requirementFileMediaType(file: File, kind: 'document' | 'html'): string | undefined {
  const extension = file.name.split('.').pop()?.toLowerCase()
  if (kind === 'html' && extension === 'zip') return file.type || 'application/zip'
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

/** 订阅独立材料 AG-UI 运行，实时进度、模型尾流和最终结果使用同一官方事件流。 */
function materialSubscriber(
  onProgress: ((message: string, liveOutput?: MaterialLiveOutput) => void) | undefined,
  receive: (payload: FilePayload) => void
): AgentSubscriber {
  return {
    onStateSnapshotEvent: ({ event }) => {
      const payload = readFilePayload(event.snapshot)
      if (!payload) return
      receive(payload)
      if (payload.status === 'in_progress' && payload.progress?.message) {
        onProgress?.(payload.progress.message, readMaterialLiveOutput(payload.liveOutput))
      }
    }
  }
}

/** 将文件读取、取消监听和 AG-UI 运行串成一次可取消操作。 */
async function runFileOperation(
  forwardedProps: Record<string, unknown>,
  signal: AbortSignal,
  onProgress?: (message: string, liveOutput?: MaterialLiveOutput) => void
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
  onProgress: (message: string, liveOutput?: MaterialLiveOutput) => void
): Promise<RequirementFileEvidence> {
  const mediaType = requirementFileMediaType(file, kind)
  if (!mediaType || !file.size || file.size > MAX_REQUIREMENT_FILE_BYTES) {
    throw new Error(kind === 'document' ? '请选择不超过 16 MB 的 DOCX 或 MD 文件。' : '请选择不超过 16 MB 的 HTML 或 ZIP 文件。')
  }
  signal.throwIfAborted()
  const upload: Omit<RequirementFileUpload, 'entries'> = { kind, name: file.name, mediaType, data: await readLocalFileBase64(file, '材料文件') }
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

/** 由材料模型把用户文字和识别摘要润色为自然需求正文，不输出业务冲突或问题评审。 */
export async function mergeRequirementMaterials(
  description: string,
  materials: RequirementMergeMaterial[],
  signal: AbortSignal,
  onProgress?: (message: string, liveOutput?: MaterialLiveOutput) => void
): Promise<RequirementMaterialMergeResult> {
  if (!materials.length) throw new Error('请先添加并成功识别材料。')
  const payload = await runFileOperation({ requirementMaterialMerge: { description, materials } }, signal, onProgress)
  if (payload.status === 'failed') throw new Error(payload.error?.message || '合并需求失败，请重试。')
  if (payload.status !== 'completed' || typeof payload.description !== 'string' || !payload.description.trim()) {
    throw new Error('后端没有返回完整的需求合并结果，请重试。')
  }
  return { description: payload.description }
}

/** 创建时提交原文件和识别摘要，后端重新安全解析并核对每份结果所属材料。 */
export async function prepareRequirementFileUploads(files: RequirementFileDraft[]): Promise<RequirementFileUpload[]> {
  if (files.length > MAX_REQUIREMENT_FILES || countRequirementFileUnits(files) > MAX_REQUIREMENT_FILES) {
    throw new Error(`PRD 文档与 HTML 原型合计最多支持 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目），请移除部分材料后重试。`)
  }
  const uploads: RequirementFileUpload[] = []
  let totalEntries = 0
  for (const draft of files) {
    const mediaType = requirementFileMediaType(draft.file, draft.kind)
    const recognizedEntries = draft.evidence?.entries
    if (draft.status !== 'recognized' || !recognizedEntries?.length || !recognizedEntries.every(isMaterialEntry) ||
        new Set(recognizedEntries.map((entry) => entry.materialId)).size !== recognizedEntries.length ||
        recognizedEntries.some((entry) => entry.kind !== draft.kind) || !mediaType || !draft.file.size ||
        draft.file.size > MAX_REQUIREMENT_FILE_BYTES) throw new Error('请先识别材料文件，或移除不使用的文件。')
    totalEntries += recognizedEntries.length
    if (totalEntries > MAX_REQUIREMENT_FILES) {
      throw new Error(`PRD 文档与 HTML 原型合计最多支持 ${MAX_REQUIREMENT_FILES} 份（含 ZIP 展开条目），请移除部分材料后重试。`)
    }
    // 创建合同只保留已声明的结果字段，不把识别专用的扩展证据或前端状态带入持久化请求。
    const entries = recognizedEntries.map(({ materialId, name, kind, observations, visualNotes, issues, sourceLocations }) => ({
      materialId, name, kind, observations, visualNotes, issues: [...issues],
      ...(sourceLocations === undefined ? {} : { sourceLocations: sourceLocations.map((location) => ({ ...location })) })
    }))
    uploads.push({ kind: draft.kind, name: draft.file.name, mediaType, entries,
      data: await readLocalFileBase64(draft.file, '材料文件') })
  }
  return uploads
}

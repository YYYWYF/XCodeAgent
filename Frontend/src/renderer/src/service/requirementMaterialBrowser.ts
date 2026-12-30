import type { createMaterialAgent } from './requirementMaterials'

export type RequirementMaterialScope = { workspaceRoot: string; applicationId: string }

export type RequirementMaterialMetadata = {
  materialId: string
  name: string
  kind: 'document' | 'html' | 'image'
  relativePath: string
  mediaType: string
  size: number
}

export type RequirementMaterialListResult = { materials: RequirementMaterialMetadata[]; empty: boolean }

export type RequirementMaterialHtmlPreview = {
  srcDoc: string
  sandbox: ''
  referrerPolicy: 'no-referrer'
}

export type RequirementMaterialProjectFile = {
  path: string
  size: number
  mediaType: string
}

export type RequirementMaterialAssetContent = {
  path: string
  size: number
  mediaType: string
  content?: string
  dataUrl?: string
  binary?: boolean
}

export type RequirementMaterialContent = RequirementMaterialMetadata & {
  content?: string
  extractedText: string
  issues?: string[]
  dataUrl?: string
  observations?: string
  visualNotes?: string
  pageName?: string
  recognition?: Record<string, unknown>
  previewHtml?: string
  /** HTML 工程 ZIP 内联同包本地 CSS/JS/图片后的自包含离线预览文档（源码 Tab 仍展示原始 content）。 */
  bundleHtml?: string
  /** HTML 工程 ZIP 落盘目录中的完整文件列表；单文件 HTML 不返回该字段。 */
  projectFiles?: RequirementMaterialProjectFile[]
  /** 剥离脚本后的 HTML 静态预览是否包含可见正文；false 表示依赖脚本动态渲染。 */
  previewHasContent?: boolean
  htmlPreview?: RequirementMaterialHtmlPreview
}

type BrowserRequest = RequirementMaterialScope & { action: 'list' | 'read'; materialId?: string; assetPath?: string }
type BrowserPayload = { status?: string; materials?: unknown; empty?: unknown; material?: unknown; asset?: unknown; error?: { message?: string } }
type CreateAgent = typeof createMaterialAgent

const MAX_IMAGE_BYTES = 8 * 1024 * 1024
const HTML_CSP = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src 'none'; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"

/** 只包装后端白名单静态预览，不把原文脚本交给 iframe，也不开放源站身份或网络访问。 */
export function createRequirementMaterialHtmlPreview(previewHtml: string): RequirementMaterialHtmlPreview {
  const policy = HTML_CSP.replace(/&/g, '&amp;').replace(/"/g, '&quot;')
  return {
    srcDoc: `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${policy}"><meta name="referrer" content="no-referrer"></head><body>${previewHtml}</body></html>`,
    sandbox: '',
    referrerPolicy: 'no-referrer'
  }
}

/** 核对当前清单的元数据字段与类型，不用聊天信息补齐缺失字段。 */
function isMetadata(value: unknown): value is RequirementMaterialMetadata {
  const item = value as Partial<RequirementMaterialMetadata> | null
  return Boolean(item && /^[0-9a-f]{64}$/.test(item.materialId || '') &&
    typeof item.name === 'string' && item.name && ['document', 'html', 'image'].includes(item.kind || '') &&
    typeof item.relativePath === 'string' && item.relativePath && typeof item.mediaType === 'string' && item.mediaType &&
    typeof item.size === 'number' && Number.isInteger(item.size) && item.size > 0 && item.size <= 64 * 1024 * 1024)
}

/** 只消费官方 AG-UI SDK 最终回执，业务失败和协议缺失不能伪装为无材料。 */
async function runBrowser(createAgent: CreateAgent, request: BrowserRequest, signal: AbortSignal): Promise<BrowserPayload> {
  signal.throwIfAborted()
  const agent = createAgent()
  /** 取消只读请求时终止对应独立材料运行，不影响正式规划线程。 */
  const abort = (): void => { agent.abortRun() }
  signal.addEventListener('abort', abort, { once: true })
  try {
    const { result } = await agent.runAgent({ forwardedProps: { requirementMaterialBrowser: request } })
    signal.throwIfAborted()
    const payload = (result as { requirementMaterialBrowser?: BrowserPayload } | undefined)?.requirementMaterialBrowser
    if (payload?.status === 'failed') throw new Error(payload.error?.message || '需求材料浏览失败，请重试。')
    if (payload?.status !== 'completed') throw new Error('未收到完整的需求材料结果，请重试。')
    return payload
  } finally {
    signal.removeEventListener('abort', abort)
  }
}

/** 读取当前应用真实材料清单，空列表只代表磁盘上没有当前材料。 */
export async function listMaterials(
  createAgent: CreateAgent, scope: RequirementMaterialScope, signal: AbortSignal
): Promise<RequirementMaterialListResult> {
  const payload = await runBrowser(createAgent, { ...scope, action: 'list' }, signal)
  if (!Array.isArray(payload.materials) || !payload.materials.every(isMetadata) || typeof payload.empty !== 'boolean' ||
      payload.empty !== (payload.materials.length === 0) ||
      new Set(payload.materials.map((item) => item.materialId)).size !== payload.materials.length) {
    throw new Error('未收到完整的需求材料清单，请重试。')
  }
  return { materials: payload.materials, empty: payload.empty }
}

/** 按稳定清单身份只读原文、静态提取文本或图片，HTML 仅提供受限制的隔离预览。 */
export async function readMaterial(
  createAgent: CreateAgent, target: RequirementMaterialScope & { materialId: string }, signal: AbortSignal
): Promise<RequirementMaterialContent> {
  const payload = await runBrowser(createAgent, { ...target, action: 'read' }, signal)
  const value = payload.material
  if (!isMetadata(value)) throw new Error('未收到完整的需求材料内容，请重试。')
  const item = value as RequirementMaterialMetadata & Partial<RequirementMaterialContent>
  if (item.materialId !== target.materialId || typeof item.extractedText !== 'string') {
    throw new Error('未收到完整的需求材料内容，请重试。')
  }
  if (item.kind === 'image') {
    const match = typeof item.dataUrl === 'string' && /^data:image\/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})$/.exec(item.dataUrl)
    if (!match || `image/${match[1]}` !== item.mediaType || match[2].length > 4 * Math.ceil(MAX_IMAGE_BYTES / 3) ||
        typeof item.visualNotes !== 'string') throw new Error('未收到完整的需求材料原图，请重试。')
  } else {
    if (!Array.isArray(item.issues) || !item.issues.every((issue) => typeof issue === 'string') ||
        (item.content !== undefined && typeof item.content !== 'string')) {
      throw new Error('未收到完整的文档材料内容，请重试。')
    }
    if (item.kind === 'html') {
      const validProjectFiles = item.projectFiles === undefined || (
        Array.isArray(item.projectFiles) && item.projectFiles.every((entry) => {
          const record = entry as Partial<RequirementMaterialProjectFile> | null
          return Boolean(record && typeof record.path === 'string' && record.path &&
            typeof record.size === 'number' && Number.isInteger(record.size) && record.size >= 0 &&
            typeof record.mediaType === 'string' && record.mediaType)
        })
      )
      if (typeof item.content !== 'string' || typeof item.previewHtml !== 'string' ||
          (item.bundleHtml !== undefined && typeof item.bundleHtml !== 'string') || !validProjectFiles) {
        throw new Error('未收到完整的 HTML 材料预览，请重试。')
      }
      return { ...item, htmlPreview: createRequirementMaterialHtmlPreview(item.previewHtml) } as RequirementMaterialContent
    }
  }
  return item as RequirementMaterialContent
}

/** 按应用身份与材料身份只读 HTML 工程 ZIP 中的单个随包文件，供「源码」目录树按需查看。 */
export async function readMaterialAsset(
  createAgent: CreateAgent,
  target: RequirementMaterialScope & { materialId: string; assetPath: string },
  signal: AbortSignal
): Promise<RequirementMaterialAssetContent> {
  const payload = await runBrowser(createAgent, { ...target, action: 'read' }, signal)
  const asset = payload.asset as Partial<RequirementMaterialAssetContent> | undefined
  if (!asset || typeof asset.path !== 'string' || !asset.path ||
      typeof asset.size !== 'number' || !Number.isInteger(asset.size) || asset.size < 0 ||
      typeof asset.mediaType !== 'string' || !asset.mediaType ||
      (asset.content !== undefined && typeof asset.content !== 'string') ||
      (asset.dataUrl !== undefined && typeof asset.dataUrl !== 'string') ||
      (asset.binary !== undefined && typeof asset.binary !== 'boolean')) {
    throw new Error('未收到完整的工程文件内容，请重试。')
  }
  return asset as RequirementMaterialAssetContent
}

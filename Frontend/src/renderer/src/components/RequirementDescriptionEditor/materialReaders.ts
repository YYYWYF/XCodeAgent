import type {
  RequirementDescriptionDocument,
  RequirementDescriptionHtml,
  RequirementDescriptionImage
} from '../../service/requirementDescription'

const MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
const MAX_MODEL_SCREENSHOT_BYTES = 1_200_000
const MAX_TOTAL_MODEL_SCREENSHOT_BYTES = 3 * 1024 * 1024
const MAX_SCREENSHOT_DIMENSION = 2048
const MAX_REQUIREMENT_DOCUMENT_BYTES = 10 * 1024 * 1024
const REQUIREMENT_DOCUMENT_EXTENSIONS = new Set(['docx', 'pdf', 'txt', 'md'])
const MEDIA_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp'])
export const MAX_HTML_CHARACTERS = 500_000

type ReadScreenshotResult = RequirementDescriptionImage & {
  sourcePreviewUrl: string
  sourceMediaType: RequirementDescriptionImage['mediaType']
}

/** 按图片总数均分压缩后的总字节预算，避免多张 Base64 合并后超过供应商限制。 */
export function modelScreenshotBudget(count: number): number {
  if (count <= 0) return MAX_MODEL_SCREENSHOT_BYTES
  return Math.min(MAX_MODEL_SCREENSHOT_BYTES, Math.floor(MAX_TOTAL_MODEL_SCREENSHOT_BYTES / count))
}

/** 读取文件的 Data URL，同时供图片预览和本次模型请求使用。 */
function readDataUrl(file: File, label = '截图'): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () =>
      typeof reader.result === 'string'
        ? resolve(reader.result)
        : reject(new Error(`${label}读取失败。`))
    reader.onerror = () => reject(new Error(`${label}读取失败，请重新选择。`))
    reader.readAsDataURL(file)
  })
}

/** 按 UTF-8 读取 HTML 文本，不在本地执行其中的脚本或加载外部资源。 */
function readHtmlText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () =>
      typeof reader.result === 'string'
        ? resolve(reader.result)
        : reject(new Error('HTML 文件读取失败。'))
    reader.onerror = () => reject(new Error('HTML 文件读取失败，请重新选择。'))
    reader.readAsText(file, 'UTF-8')
  })
}

/** 按 Base64 文件头识别真实图片格式；无法识别时交给后端给出具体文件错误。 */
function detectImageMediaType(
  base64: string
): RequirementDescriptionImage['mediaType'] | undefined {
  try {
    const binary = atob(base64.slice(0, 32))
    const bytes = Array.from(binary, (character) => character.charCodeAt(0))
    if (
      bytes[0] === 0x89 &&
      bytes[1] === 0x50 &&
      bytes[2] === 0x4e &&
      bytes[3] === 0x47 &&
      bytes[4] === 0x0d &&
      bytes[5] === 0x0a &&
      bytes[6] === 0x1a &&
      bytes[7] === 0x0a
    ) {
      return 'image/png'
    }
    if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return 'image/jpeg'
    if (
      bytes[0] === 0x52 &&
      bytes[1] === 0x49 &&
      bytes[2] === 0x46 &&
      bytes[3] === 0x46 &&
      bytes[8] === 0x57 &&
      bytes[9] === 0x45 &&
      bytes[10] === 0x42 &&
      bytes[11] === 0x50
    ) {
      return 'image/webp'
    }
  } catch {
    // Base64 完整性仍由后端严格校验，这里只在可读取时修正预览与声明类型。
  }
  return undefined
}

/** 估算 Base64 解码后的字节数，用于控制多图片模型请求体积。 */
function decodedByteLength(base64: string): number {
  const padding = base64.endsWith('==') ? 2 : base64.endsWith('=') ? 1 : 0
  return Math.max(0, Math.floor((base64.length * 3) / 4) - padding)
}

/** 将本地 Data URL 解码为图片，失败时不把损坏图片交给画布或模型。 */
function loadImage(previewUrl: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image()
    image.onload = () => resolve(image)
    image.onerror = () => reject(new Error('截图无法解码，请更换图片后重试。'))
    image.src = previewUrl
  })
}

/** 对超大截图进行有界压缩和缩放，小图原样保留；无 DOM 的测试环境使用原图。 */
export async function optimizeScreenshot(
  previewUrl: string,
  mediaType: RequirementDescriptionImage['mediaType'],
  targetBytes = MAX_MODEL_SCREENSHOT_BYTES
): Promise<Pick<RequirementDescriptionImage, 'mediaType' | 'base64' | 'previewUrl'>> {
  const originalBase64 = previewUrl.split(',', 2)[1]
  const original = { mediaType, base64: originalBase64, previewUrl }
  if (!detectImageMediaType(originalBase64)) return original
  if (typeof document === 'undefined' || typeof Image === 'undefined') return original
  const image = await loadImage(previewUrl)
  const sourceWidth = image.naturalWidth || image.width
  const sourceHeight = image.naturalHeight || image.height
  if (!sourceWidth || !sourceHeight) return original
  const scale = Math.min(1, MAX_SCREENSHOT_DIMENSION / Math.max(sourceWidth, sourceHeight))
  if (scale === 1 && decodedByteLength(originalBase64) <= targetBytes) return original

  let width = Math.max(1, Math.round(sourceWidth * scale))
  let height = Math.max(1, Math.round(sourceHeight * scale))
  const preferredType = mediaType === 'image/jpeg' ? 'image/jpeg' : 'image/webp'
  let latest = original
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const context = canvas.getContext('2d')
    if (!context) return latest
    context.imageSmoothingEnabled = true
    context.imageSmoothingQuality = 'high'
    if (preferredType === 'image/jpeg') {
      context.fillStyle = '#fff'
      context.fillRect(0, 0, width, height)
    }
    context.drawImage(image, 0, 0, width, height)
    const encoded = canvas.toDataURL(preferredType, attempt < 2 ? 0.88 : 0.76)
    const parts = encoded.split(',', 2)
    if (!parts[1]) return latest
    const actualType = detectImageMediaType(parts[1]) ?? preferredType
    latest = {
      mediaType: actualType,
      base64: parts[1],
      previewUrl: `data:${actualType};base64,${parts[1]}`
    }
    if (decodedByteLength(parts[1]) <= targetBytes) return latest
    width = Math.max(1, Math.round(width * 0.78))
    height = Math.max(1, Math.round(height * 0.78))
  }
  return latest
}

/** 校验截图大小和媒体类型，兼容部分系统未提供 file.type 的情况。 */
export async function readScreenshot(file: File): Promise<ReadScreenshotResult> {
  if (file.size <= 0 || file.size > MAX_SCREENSHOT_BYTES)
    throw new Error('页面截图不能为空且不能超过 5 MiB。')
  const extension = file.name.toLowerCase().split('.').pop()
  const inferred =
    extension === 'png'
      ? 'image/png'
      : extension === 'jpg' || extension === 'jpeg'
        ? 'image/jpeg'
        : extension === 'webp'
          ? 'image/webp'
          : ''
  const mediaType = MEDIA_TYPES.has(file.type) ? file.type : inferred
  if (!MEDIA_TYPES.has(mediaType)) throw new Error('仅支持 PNG、JPEG 或 WebP 页面截图。')
  const previewUrl = await readDataUrl(file)
  const parts = previewUrl.split(',', 2)
  if (!previewUrl.startsWith('data:') || !parts[1])
    throw new Error('截图内容读取失败，请更换图片。')
  const normalizedPreviewType = (detectImageMediaType(parts[1]) ??
    mediaType) as RequirementDescriptionImage['mediaType']
  const normalizedPreview = `data:${normalizedPreviewType};base64,${parts[1]}`
  const optimized = await optimizeScreenshot(normalizedPreview, normalizedPreviewType)
  return {
    name: file.name,
    ...optimized,
    sourcePreviewUrl: normalizedPreview,
    sourceMediaType: normalizedPreviewType
  }
}

/** 校验并读取单个 HTML 文件，保留可编辑源码供本次生成使用。 */
export async function readHtmlDocument(file: File): Promise<RequirementDescriptionHtml> {
  if (!/\.html?$/i.test(file.name)) throw new Error('仅支持 .html 或 .htm 文件。')
  if (file.size <= 0) throw new Error(`HTML 文件“${file.name}”不能为空。`)
  const content = (await readHtmlText(file)).trim()
  if (!content) throw new Error(`HTML 文件“${file.name}”不能为空。`)
  if (content.length > MAX_HTML_CHARACTERS)
    throw new Error(`HTML 文件“${file.name}”不能超过 50 万字符。`)
  return { name: file.name, content }
}

/** 校验并读取需求文档为 Base64，实际正文由后端按文件格式安全提取。 */
export async function readRequirementDocument(file: File): Promise<RequirementDescriptionDocument> {
  const extension = file.name.toLowerCase().split('.').pop() || ''
  if (!REQUIREMENT_DOCUMENT_EXTENSIONS.has(extension))
    throw new Error('仅支持 DOCX、PDF、TXT 或 Markdown 需求文档。')
  if (file.size <= 0 || file.size > MAX_REQUIREMENT_DOCUMENT_BYTES)
    throw new Error('需求文档不能为空且不能超过 10 MiB。')
  const dataUrl = await readDataUrl(file, '需求文档')
  const parts = dataUrl.split(',', 2)
  if (!dataUrl.startsWith('data:') || !parts[1])
    throw new Error('需求文档内容读取失败，请更换文件。')
  return { name: file.name, base64: parts[1] }
}

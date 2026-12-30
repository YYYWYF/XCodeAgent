/** 前端本地快速校验需求材料 ZIP 的中央目录，在加入上传列表前直接拦截无效或暂不支持的技术栈压缩包。 */

const EOCD_SIGNATURE = 0x06054b50
const LOCAL_HEADER_SIGNATURE = 0x04034b50
const CENTRAL_DIR_SIGNATURE = 0x02014b50
const ZIP64_LOCATOR_SIGNATURE = 0x07064b50
const ZIP64_EOCD_SIGNATURE = 0x06064b50
const MAX_ARCHIVE_ENTRIES = 128
const MAX_RECOGNIZABLE_ENTRIES = 32
const MAX_EOCD_COMMENT_BYTES = 65535
const MAX_PACKAGE_JSON_BYTES = 512 * 1024

const REACT_CONFIG_FILES = new Set([
  'next.config.js', 'next.config.mjs', 'next.config.ts', 'next.config.cjs',
  'craco.config.js', 'craco.config.ts', 'craco.config.cjs'
])
const VUE_CONFIG_FILES = new Set([
  'vue.config.js', 'vue.config.mjs', 'vue.config.ts', 'vue.config.cjs',
  'nuxt.config.js', 'nuxt.config.mjs', 'nuxt.config.ts', 'nuxt.config.cjs'
])
const REACT_PACKAGES = new Set([
  'react', 'react-dom', 'react-scripts', 'next', 'umi', '@umijs/max',
  '@vitejs/plugin-react', '@vitejs/plugin-react-swc'
])
const VUE_PACKAGES = new Set([
  'vue', 'nuxt', 'nuxt3', '@vue/cli-service', '@vitejs/plugin-vue', '@vitejs/plugin-vue2',
  'vue-router', 'pinia', 'vuex'
])

export type ZipPrecheckResult =
  | { ok: true; recognizedCount: number }
  | { ok: false; message: string }

type PackageJsonEntry = {
  compressionMethod: number
  compressedSize: number
  uncompressedSize: number
  localHeaderOffset: number
}

/** 判断 ZIP 条目是否为 macOS/Windows 打包附带的系统元数据。 */
function isOsMetadataEntry(rawPath: string): boolean {
  const normalized = rawPath.replace(/\\/g, '/')
  const parts = normalized.split('/').filter(Boolean)
  if (parts.some((part) => part === '__MACOSX')) return true
  const base = parts[parts.length - 1] || ''
  const lower = base.toLowerCase()
  return base.startsWith('._') || lower === '.ds_store' || lower === 'thumbs.db'
}

/** 解码 ZIP 条目名：优先 UTF-8，未置 UTF-8 标志且非合法 UTF-8 时回退 GB18030（兼容中文 Windows 压缩包）。 */
function decodeEntryName(bytes: Uint8Array, isUtf8Flag: boolean): string {
  if (isUtf8Flag) return new TextDecoder('utf-8', { fatal: false }).decode(bytes)
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    try {
      return new TextDecoder('gb18030', { fatal: false }).decode(bytes)
    } catch {
      return new TextDecoder('utf-8', { fatal: false }).decode(bytes)
    }
  }
}

/** 从末尾逆向定位标准 ZIP 的中央目录结束记录（EOCD）。 */
function findEocdOffset(view: DataView, byteLength: number): number {
  const minOffset = Math.max(0, byteLength - 22 - MAX_EOCD_COMMENT_BYTES)
  for (let offset = byteLength - 22; offset >= minOffset; offset -= 1) {
    if (view.getUint32(offset, true) !== EOCD_SIGNATURE) continue
    const commentLen = view.getUint16(offset + 20, true)
    if (offset + 22 + commentLen === byteLength) return offset
  }
  return -1
}

/** 按检测到的框架标记生成统一的拒绝提示语。 */
function unsupportedFrameworkMessage(fileName: string, hasReact: boolean, hasVue: boolean): string {
  const label = hasReact && hasVue ? 'React / Vue' : hasReact ? 'React' : 'Vue'
  return `「${fileName}」为 ${label} 工程，暂不支持上传 React / Vue 框架工程，请上传纯 HTML 文件或原生 HTML/CSS/JS 工程压缩包。`
}

/** 从单个文件路径检测是否属于 React 或 Vue 框架源码/配置文件。 */
function detectFrameworkByPath(entryName: string): { react: boolean; vue: boolean } {
  const normalized = entryName.replace(/\\/g, '/')
  const parts = normalized.split('/').filter(Boolean)
  // 跳过 node_modules 子树，避免依赖包文件名干扰判断（若含 node_modules 通常已有顶层 package.json 或超限）。
  if (parts.some((part) => part === 'node_modules')) return { react: false, vue: false }
  const base = (parts[parts.length - 1] || '').toLowerCase()
  const react = base.endsWith('.tsx') || base.endsWith('.jsx') || REACT_CONFIG_FILES.has(base)
  const vue = base.endsWith('.vue') || VUE_CONFIG_FILES.has(base)
  return { react, vue }
}

/** 检查 package.json 文本是否声明了 React 或 Vue 框架依赖。 */
export function detectFrameworkInPackageJson(rawText: string): { react: boolean; vue: boolean } {
  try {
    const parsed = JSON.parse(rawText) as Record<string, unknown>
    if (!parsed || typeof parsed !== 'object') return { react: false, vue: false }
    let react = false
    let vue = false
    for (const field of ['dependencies', 'devDependencies', 'peerDependencies']) {
      const deps = parsed[field]
      if (!deps || typeof deps !== 'object' || Array.isArray(deps)) continue
      for (const pkg of Object.keys(deps as Record<string, unknown>)) {
        const lower = pkg.toLowerCase()
        if (REACT_PACKAGES.has(lower)) react = true
        if (VUE_PACKAGES.has(lower)) vue = true
      }
    }
    return { react, vue }
  } catch {
    return { react: false, vue: false }
  }
}

/** 从 ZIP 字节中按需读取小体积 package.json（支持无压缩 Stored 与标准 Deflate）。 */
async function readZipEntryText(bytes: Uint8Array, view: DataView, entry: PackageJsonEntry): Promise<string | null> {
  if (entry.uncompressedSize <= 0 || entry.uncompressedSize > MAX_PACKAGE_JSON_BYTES) return null
  const offset = entry.localHeaderOffset
  if (offset < 0 || offset + 30 > bytes.byteLength) return null
  if (view.getUint32(offset, true) !== LOCAL_HEADER_SIGNATURE) return null
  const nameLen = view.getUint16(offset + 26, true)
  const extraLen = view.getUint16(offset + 28, true)
  const dataStart = offset + 30 + nameLen + extraLen
  const dataEnd = dataStart + entry.compressedSize
  if (dataEnd > bytes.byteLength) return null
  const payload = bytes.subarray(dataStart, dataEnd)
  try {
    if (entry.compressionMethod === 0) {
      return new TextDecoder('utf-8', { fatal: false }).decode(payload)
    }
    if (entry.compressionMethod === 8 && typeof DecompressionStream === 'function') {
      const copy = new Uint8Array(payload.byteLength)
      copy.set(payload)
      const stream = new Blob([copy]).stream().pipeThrough(new DecompressionStream('deflate-raw'))
      const buffer = await new Response(stream).arrayBuffer()
      if (buffer.byteLength > MAX_PACKAGE_JSON_BYTES) return null
      return new TextDecoder('utf-8', { fatal: false }).decode(buffer)
    }
  } catch {
    return null
  }
  return null
}

/** 解析 HTML 原型 ZIP 中央目录并校验框架限制及 `.html` 文件（仅按需读取 package.json）。 */
export async function inspectRequirementZipBytes(
  bytes: Uint8Array,
  fileName: string
): Promise<ZipPrecheckResult> {
  if (bytes.byteLength < 22) {
    return { ok: false, message: `「${fileName}」不是有效的 ZIP 压缩包，请重新压缩后上传。` }
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  const eocdOffset = findEocdOffset(view, bytes.byteLength)
  if (eocdOffset < 0) {
    return { ok: false, message: `「${fileName}」不是有效的 ZIP 压缩包，请使用标准 ZIP 格式重新压缩。` }
  }

  let totalEntries = view.getUint16(eocdOffset + 10, true)
  let cdSize = view.getUint32(eocdOffset + 12, true)
  let cdOffset = view.getUint32(eocdOffset + 16, true)

  // 若为 ZIP64 标记，尝试读取紧邻 EOCD 前的 ZIP64 定位器。
  if (totalEntries === 0xffff || cdSize === 0xffffffff || cdOffset === 0xffffffff) {
    const locatorOffset = eocdOffset - 20
    if (locatorOffset < 0 || view.getUint32(locatorOffset, true) !== ZIP64_LOCATOR_SIGNATURE) {
      return { ok: false, message: `「${fileName}」ZIP 目录结构无效，请使用标准 ZIP 格式重新压缩。` }
    }
    const zip64EocdOffset = Number(view.getBigUint64(locatorOffset + 8, true))
    if (zip64EocdOffset < 0 || zip64EocdOffset + 56 > bytes.byteLength ||
      view.getUint32(zip64EocdOffset, true) !== ZIP64_EOCD_SIGNATURE) {
      return { ok: false, message: `「${fileName}」ZIP 目录结构无效，请使用标准 ZIP 格式重新压缩。` }
    }
    totalEntries = Number(view.getBigUint64(zip64EocdOffset + 32, true))
    cdSize = Number(view.getBigUint64(zip64EocdOffset + 40, true))
    cdOffset = Number(view.getBigUint64(zip64EocdOffset + 48, true))
  }

  if (totalEntries <= 0) {
    return { ok: false, message: `「${fileName}」为空压缩包，请确认包含有效材料后上传。` }
  }
  if (cdOffset + cdSize > eocdOffset) {
    return { ok: false, message: `「${fileName}」ZIP 目录损坏，请重新压缩后上传。` }
  }

  const exceedsEntryLimit = totalEntries > MAX_ARCHIVE_ENTRIES
  const scanCount = exceedsEntryLimit ? Math.min(totalEntries, MAX_ARCHIVE_ENTRIES) : totalEntries

  let pos = cdOffset
  let recognizedCount = 0
  let hasReact = false
  let hasVue = false
  let hasNodeModules = false
  const packageJsonEntries: PackageJsonEntry[] = []

  for (let index = 0; index < scanCount; index += 1) {
    if (pos + 46 > cdOffset + cdSize || view.getUint32(pos, true) !== CENTRAL_DIR_SIGNATURE) {
      return { ok: false, message: `「${fileName}」ZIP 目录损坏，请重新压缩后上传。` }
    }
    const flags = view.getUint16(pos + 8, true)
    if (flags & 0x1) {
      return { ok: false, message: `「${fileName}」为加密 ZIP，请先解密后重新压缩。` }
    }
    const compressionMethod = view.getUint16(pos + 10, true)
    const compressedSize = view.getUint32(pos + 20, true)
    const uncompressedSize = view.getUint32(pos + 24, true)
    const nameLen = view.getUint16(pos + 28, true)
    const extraLen = view.getUint16(pos + 30, true)
    const commentLen = view.getUint16(pos + 32, true)
    const localHeaderOffset = view.getUint32(pos + 42, true)
    const nextPos = pos + 46 + nameLen + extraLen + commentLen
    if (nextPos > cdOffset + cdSize) {
      return { ok: false, message: `「${fileName}」ZIP 目录损坏，请重新压缩后上传。` }
    }
    const entryName = decodeEntryName(bytes.subarray(pos + 46, pos + 46 + nameLen), Boolean(flags & 0x800))
    pos = nextPos

    if (!entryName || isOsMetadataEntry(entryName)) continue
    const parts = entryName.replace(/\\/g, '/').split('/').filter(Boolean)
    if (parts.some((part) => part === 'node_modules')) hasNodeModules = true
    if (entryName.endsWith('/')) continue

    const detected = detectFrameworkByPath(entryName)
    if (detected.react) hasReact = true
    if (detected.vue) hasVue = true
    const base = (parts[parts.length - 1] || '').toLowerCase()
    if (base === 'package.json' && parts.length <= 2 && !parts.includes('node_modules')) {
      packageJsonEntries.push({ compressionMethod, compressedSize, uncompressedSize, localHeaderOffset })
    }

    if (exceedsEntryLimit) continue

    const lower = entryName.toLowerCase()
    if (lower.endsWith('.zip')) {
      return { ok: false, message: `「${fileName}」包含嵌套 ZIP，请解压后仅保留需要识别的材料。` }
    }
    if (lower.endsWith('.doc')) {
      return { ok: false, message: `「${fileName}」包含旧版 .doc 文件，请另存为 .docx 后重试。` }
    }
    if (lower.endsWith('.html')) {
      recognizedCount += 1
    }
  }

  // 检查根级 package.json，拦截纯 .js 编写的 React/Vue 工程。
  if (!hasReact && !hasVue && packageJsonEntries.length) {
    for (const pkgEntry of packageJsonEntries) {
      const text = await readZipEntryText(bytes, view, pkgEntry)
      if (!text) continue
      const detected = detectFrameworkInPackageJson(text)
      if (detected.react) hasReact = true
      if (detected.vue) hasVue = true
      if (hasReact || hasVue) break
    }
  }

  if (hasReact || hasVue) {
    return { ok: false, message: unsupportedFrameworkMessage(fileName, hasReact, hasVue) }
  }

  if (exceedsEntryLimit) {
    const hint = hasNodeModules ? '（请勿打包 node_modules 依赖目录）' : ''
    return { ok: false, message: `「${fileName}」内条目超过 ${MAX_ARCHIVE_ENTRIES} 个上限，请精简后再上传${hint}。` }
  }

  if (recognizedCount === 0) {
    return {
      ok: false,
      message: `「${fileName}」中未包含可识别的 HTML 文件（.html），无法作为 HTML 原型上传。`
    }
  }
  if (recognizedCount > MAX_RECOGNIZABLE_ENTRIES) {
    return {
      ok: false,
      message: `「${fileName}」中可识别的 HTML 页面超过 ${MAX_RECOGNIZABLE_ENTRIES} 份上限，请分批压缩上传。`
    }
  }
  return { ok: true, recognizedCount }
}

/** 读取本地 HTML 原型 ZIP 文件并执行选文件阶段预检；非 Blob 测试桩回退交由后端复验。 */
export async function inspectRequirementZipFile(file: File): Promise<ZipPrecheckResult> {
  if (typeof file.arrayBuffer !== 'function') {
    return { ok: true, recognizedCount: 1 }
  }
  try {
    const buffer = await file.arrayBuffer()
    return await inspectRequirementZipBytes(new Uint8Array(buffer), file.name)
  } catch {
    return { ok: false, message: `无法读取「${file.name}」，请重新选择有效的 ZIP 文件。` }
  }
}

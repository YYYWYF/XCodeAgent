import yaml from 'js-yaml'

const MAX_MANIFEST_BYTES = 262144

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>

type ManifestFileEntry = {
  url?: unknown
  sha512?: unknown
  size?: unknown
}

/** 校验 CDN 版本目录地址合法性，仅允许不含内嵌凭据的 HTTP/HTTPS 地址。 */
function parseBaseDirectoryUrl(rawUrl: string): URL {
  const url = new URL(rawUrl)
  if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password)
    throw new Error('更新地址无效')
  if (!url.pathname.endsWith('/')) url.pathname += '/'
  url.hash = ''
  return url
}

/** 校验清单内的 deb 安装包文件名，拒绝路径穿越与非 deb 资产。 */
function assertDebFilename(value: unknown): string {
  if (
    typeof value !== 'string' ||
    !value ||
    value === '.' ||
    value === '..' ||
    /[\\/:\0]/.test(value) ||
    !/\.deb$/i.test(value)
  )
    throw new Error('更新清单包含非法 deb 安装包文件名')
  return value
}

/** 将 Node 架构名映射为 Debian/UOS 常用架构标识。 */
function debianArchName(arch: string): string {
  if (arch === 'x64') return 'amd64'
  return arch
}

/** 限量读取清单正文，防止错误页面或超大响应耗尽内存。 */
async function readBoundedText(response: Response): Promise<string> {
  if (!response.body) {
    const buffer = Buffer.from(await response.arrayBuffer())
    if (buffer.byteLength > MAX_MANIFEST_BYTES) throw new Error('更新清单过大')
    return buffer.toString('utf8')
  }
  const reader = response.body.getReader()
  const chunks: Uint8Array[] = []
  let total = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      total += value.byteLength
      if (total > MAX_MANIFEST_BYTES) {
        await reader.cancel()
        throw new Error('更新清单过大')
      }
      chunks.push(value)
    }
  } finally {
    reader.releaseLock()
  }
  return Buffer.concat(chunks, total).toString('utf8')
}

/** 校验 latest-linux.yml 文本并返回当前架构匹配的 deb 文件名。 */
export function parseLinuxManifestDebFilename(
  manifestText: string,
  expectedVersion: string,
  arch: string = process.arch
): string {
  const parsed = yaml.load(manifestText, { schema: yaml.JSON_SCHEMA })
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed))
    throw new Error('更新清单格式无效')
  const record = parsed as { version?: unknown; files?: unknown }
  if (typeof record.version !== 'string' || !record.version)
    throw new Error(`未获取可用更新清单（服务端版本 ${expectedVersion}）`)
  if (record.version !== expectedVersion)
    throw new Error(`更新清单版本 ${record.version} 与服务端版本 ${expectedVersion} 不一致`)
  if (!Array.isArray(record.files) || record.files.length === 0)
    throw new Error('更新清单缺少 deb 安装包信息')

  const validFiles: string[] = []
  for (const item of record.files as ManifestFileEntry[]) {
    if (!item || typeof item !== 'object') continue
    if (typeof item.url !== 'string' || !/\.deb$/i.test(item.url)) continue
    const filename = assertDebFilename(item.url)
    if (
      typeof item.sha512 !== 'string' ||
      Buffer.from(item.sha512, 'base64').length !== 64 ||
      typeof item.size !== 'number' ||
      !Number.isSafeInteger(item.size) ||
      item.size <= 0
    )
      throw new Error('更新清单缺少有效文件大小或摘要')
    validFiles.push(filename)
  }

  if (!validFiles.length) throw new Error('更新清单缺少当前系统的 deb 安装包')
  if (validFiles.length === 1) return validFiles[0]

  const debArch = debianArchName(arch).toLowerCase()
  const matched = validFiles.find((name) => name.toLowerCase().includes(debArch))
  if (!matched) throw new Error(`更新清单缺少 ${debArch} 架构的 deb 安装包`)
  return matched
}

/** 读取版本目录下的 latest-linux.yml，校验版本并拼出精确的 deb CDN 下载地址。 */
export async function resolveLinuxDebDownloadUrl(
  versionDirUrl: string,
  expectedVersion: string,
  signal: AbortSignal,
  fetchImpl: FetchLike = fetch,
  arch: string = process.arch
): Promise<string> {
  if (signal.aborted) throw new Error('更新清单读取已取消')
  const baseDir = parseBaseDirectoryUrl(versionDirUrl)
  const manifestUrl = new URL(baseDir.toString())
  manifestUrl.pathname += 'latest-linux.yml'

  const response = await fetchImpl(manifestUrl.toString(), {
    method: 'GET',
    signal,
    headers: { Accept: 'application/yaml, text/yaml, text/plain' }
  })
  if (!response.ok) throw new Error(`获取更新清单失败（HTTP ${response.status}）`)
  const manifestText = await readBoundedText(response)
  const filename = parseLinuxManifestDebFilename(manifestText, expectedVersion, arch)

  const debUrl = new URL(baseDir.toString())
  debUrl.pathname += encodeURIComponent(filename)
  return debUrl.toString()
}

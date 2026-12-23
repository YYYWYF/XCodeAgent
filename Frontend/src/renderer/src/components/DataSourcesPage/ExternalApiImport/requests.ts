import { candidate, parameter, requestUrl, validateRow, warn, type Row } from './model'

type Item = Record<string, any>

/** 只替换地址中的集合变量，缺失的主机或端口整体移除并要求复核，避免把端口拼进路径。 */
function collectionAddress(row: Row, address: string, variables: Map<string, string>): string {
  let raw = address
  const base = raw.match(/^\{\{([^{}]+)\}\}(?=\/|$)/)
  if (base) {
    const value = variables.get(base[1])
    if (value && /^https?:\/\/[^{}]+$/i.test(value)) {
      const server = new URL(value)
      if (server.username || server.password || server.search || server.hash) throw Error('集合基址含凭据或查询参数')
      row.prefix = server.pathname.replace(/\/+$/, '')
      row.servers = [server.origin + row.prefix]
    } else row.servers = ['未解析的集合基址 ' + base[0]]
    raw = raw.slice(base[0].length) || '/'
  }
  const origin = raw.match(/^((?:https?|\{\{[\w.-]+\}\}):\/\/[^/?#]+)/i)?.[0]
  if (origin?.includes('{{')) {
    const resolved = origin.replace(/\{\{([^{}]+)\}\}/g, (token, key: string) => {
      const value = variables.get(key)
      return value && /^[\w.:\[\]-]+$/.test(value) ? value : token
    })
    if (resolved.includes('{{')) {
      row.servers = ['主机或端口变量未解析']
      raw = '/' + raw.slice(origin.length).replace(/^\/+/, '')
    } else raw = resolved + raw.slice(origin.length)
  }
  if (raw.includes('{{')) warn(row, '请核对集合变量')
  return raw.replace(/\{\{([\w.-]+)\}\}/g, '{$1}')
}

/** 不保留 Header 值；只按内容类型决定是否能解析请求体。 */
function header(row: Row, key: string, value: string): void {
  if (/^content-type$/i.test(key) && !/json/i.test(value)) warn(row, '请核对非 JSON 的 Content-Type')
  parameter(row, 'header', key.trim())
}

/** 将 Postman 文件夹展开，保留分类和实际请求所属的服务地址。 */
export function postman(root: Item, add: (row: Row, parse: () => void) => void): void {
  const variables = new Map<string, string>()
  for (const entry of root.variable || []) {
    if (!entry.disabled && typeof entry.value === 'string' && !/token|key|password|secret/i.test(entry.key)) variables.set(entry.key, entry.value)
  }
  /** 仅展开保存的请求，脚本和环境凭据不参与解析。 */
  function walk(items: Item[], groups: string[]): void {
    if (groups.length > 20) throw Error('文件夹层级过深')
    for (const item of items) {
      if (Array.isArray(item?.item)) { walk(item.item, [...groups, String(item.name || '')]); continue }
      const row = candidate('GET', '', String(item?.name || ''), groups.join(' / '))
      add(row, () => {
        const req = item.request
        const url = req.url ?? req
        const host = Array.isArray(url.host) ? url.host.join('.') : url.host
        const path = Array.isArray(url.path) ? url.path.join('/') : url.path
        let raw = typeof url === 'string' ? url : url.raw || (url.protocol ? url.protocol + '://' : '') +
          (host || '') + (url.port ? ':' + url.port : '') + '/' + (path || '')
        row.op.method = (req.method || 'GET').toUpperCase()
        row.op.description = typeof req.description === 'string' ? req.description : req.description?.content || ''
        // 保留集合基址的路径前缀；未定义的主机交给目标域，路径变量转为占位符。
        if (Array.isArray(url.query)) raw = raw.split('?')[0]
        requestUrl(row, collectionAddress(row, raw, variables))
        if (!item.name) row.op.name = row.op.method + ' ' + row.op.path
        for (const q of url.query || []) if (!q.disabled) parameter(row, 'query', q.key)
        for (const h of req.header || []) if (!h.disabled) header(row, h.key, h.value)
        if (req.auth || root.auth) warn(row, '需单独配置鉴权')
        if (req.body && !req.body.disabled) {
          if (req.body.mode !== 'raw') throw Error('仅支持 raw JSON 请求体')
          if (req.body.raw?.trim()) {
            if (req.body.raw.includes('{{')) warn(row, '请求体含未解析的集合变量')
            row.op.requestSample = JSON.parse(req.body.raw)
          }
        }
        for (const res of item.response || []) {
          if (res.code >= 200 && res.code < 300 && res.body) {
            try { row.op.responseSample = JSON.parse(res.body); break } catch { /* 继续查找 JSON 成功响应。 */ }
          }
        }
        if (row.op.responseSample == null) warn(row, '缺少响应样例，可在调试后补齐')
      })
    }
  }
  walk(root.item, [])
}

/** 只做 Bash 和 CMD 引号、转义与续行分词，绝不启动 shell。 */
function tokens(source: string): string[] {
  const args: string[] = []
  let quote = '', word = '', started = false
  const cmd = /\^\r?\n|\^"/.test(source)
  // Chrome 的 CMD 副本使用 ^ 转义双引号和反斜杠，先去掉这一层再按引号分词。
  const joined = source.trim().replace(/[\\^]\r?\n/g, ' ')
  const input = cmd ? joined.replace(/\^(.)/g, '$1') : joined
  for (let i = 0; i < input.length; i++) {
    const ch = input[i]
    if (quote && ch === quote) { quote = ''; continue }
    if (!quote && /\s/.test(ch)) {
      if (started) args.push(word)
      word = ''; started = false
      continue
    }
    started = true
    if (!quote && (ch === '"' || ch === "'")) { quote = ch; continue }
    if (quote !== "'" && (ch === '\x60' || input.startsWith('$(', i))) throw Error('不支持命令替换')
    if (!quote && /[|;&<>]/.test(ch)) throw Error('只能粘贴一条 cURL 命令')
    if (quote !== "'" && ch === '\\') {
      if (++i >= input.length) throw Error('转义不完整')
      if (quote === '"' && !/["\\$]/.test(input[i])) word += '\\'
      word += input[i]
    } else word += ch
  }
  if (quote) throw Error('命令引号未闭合')
  if (started) args.push(word)
  return args
}

export type CurlEntry = [string, string]
export type CurlPreview = { row: Row; query: CurlEntry[]; headers: CurlEntry[] }

/** 预览用的键值与接口定义分开，敏感值在进入预览前遮蔽。 */
function displayEntry(name: string, value: string): CurlEntry {
  return [name, /authorization|cookie|token|api[-_]?key|secret|password|passwd|credential|signature|session/i.test(name) ? '••••••' : value]
}

/** 提取单条请求，只接受内联 JSON，忽略传输选项并剔除凭据。 */
export function curl(source: string): CurlPreview {
  if (source.length > 524288) throw Error('命令过长')
  const args = tokens(source)
  if (!/^curl(?:\.exe)?$/i.test(args[0])) throw Error('请粘贴以 curl 开头的命令')
  const row = candidate('GET', '/')
  const headers: CurlEntry[] = []
  const query: CurlEntry[] = []
  let method = '', url = '', data: string | undefined
  for (let i = 1; i < args.length; i++) {
    const arg = args[i]
    if (['--compressed', '-k', '--insecure', '-L', '--location', '-s', '--silent', '--globoff'].includes(arg)) continue
    const match = arg.match(/^(--[\w-]+)=(.*)$/s) || arg.match(/^(-[XHdbu])(.+)$/s)
    const key = match?.[1] || arg
    if (!key.startsWith('-')) {
      if (url) throw Error('只允许一个请求地址')
      url = arg
      continue
    }
    const value = match?.[2] ?? args[++i]
    if (value == null || value.startsWith('@')) throw Error('参数缺失或引用了本地文件')
    if (['-X', '--request'].includes(key)) method = value
    else if (key === '--url' && !url) url = value
    else if (['-H', '--header'].includes(key)) {
      const colon = value.indexOf(':')
      if (colon < 1) throw Error('Header 格式错误')
      headers.push(displayEntry(value.slice(0, colon).trim(), value.slice(colon + 1).trim()))
      header(row, value.slice(0, colon), value.slice(colon + 1))
    } else if (['-d', '--data', '--data-raw', '--data-binary', '--json'].includes(key)) {
      if (data != null) throw Error('仅支持单个 JSON 请求体')
      data = value
    } else if (['-b', '--cookie', '-u', '--user'].includes(key)) warn(row, '已忽略认证信息')
    else throw Error('包含不支持的选项或多个请求地址')
  }
  requestUrl(row, url)
  new URL(url, 'https://local.invalid').searchParams.forEach((value, key) => query.push(displayEntry(key, value)))
  row.op.method = (method || (data != null ? 'POST' : 'GET')).toUpperCase() as Row['op']['method']
  row.op.name = row.op.method + ' ' + row.op.path
  if (data != null) {
    try { row.op.requestSample = JSON.parse(data) } catch { throw Error('请求体必须是有效的 JSON') }
  }
  validateRow(row)
  return { row, query, headers }
}

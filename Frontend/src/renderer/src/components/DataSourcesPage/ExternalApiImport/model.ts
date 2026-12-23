import type { DataSourceOperation, DataSourceParameter, ExternalApiDataSource } from '../../../typings'
import { operationPathParameterNames, validateOperationParameters } from '../dataSourceOperations'

export type Operation = DataSourceOperation
export type Row = {
  op: Operation
  group: string
  warnings: string[]
  error?: string
  prefix?: string
  servers?: string[]
  absolute?: boolean
}
export type DocumentPreview = { title: string; suggestedName: string; rows: Row[] }

/** 用于逐条记录异常，避免一个错误中断整份文件。 */
export function candidate(method: string, path: string, name = '', group = ''): Row {
  return {
    group, warnings: [],
    op: {
      id: 'operation-' + crypto.randomUUID(), method: method.toUpperCase() as Operation['method'],
      path, name: name.trim() || method.toUpperCase() + ' ' + path, description: '',
      headers: [], pathParameters: [], queryParameters: [], requestStructure: null, responseStructure: null
    }
  }
}

/** 合并重复提醒，限制预览中重复出现的提示。 */
export function warn(row: Row, reason: string): void {
  if (!row.warnings.includes(reason)) row.warnings.push(reason)
}

/** 仅保留参数定义，过滤浏览器自动维护的请求头和认证凭据。 */
export function parameter(row: Row, location: string, name: string, details: Partial<DataSourceParameter> = {}): void {
  name = name.trim()
  if (!name || name.length > 128) throw Error('参数名称为空或过长')
  const header = location === 'header'
  if (header && /^(content-(type|length)|accept(-.*)?|connection|host|origin|referer|user-agent|sec-.*|cache-control|pragma)$/i.test(name)) return
  if (header && /authorization|cookie|token|api[-_]?key|secret/i.test(name)) {
    warn(row, '已忽略认证头，请单独配置鉴权')
    return
  }
  const list = header ? row.op.headers : location === 'path' ? row.op.pathParameters : row.op.queryParameters
  const value = { type: 'string' as const, required: location === 'path', description: '', ...details, name }
  const index = list.findIndex(item => item.name.toLowerCase() === name.toLowerCase())
  if (index < 0) list.push(value)
  else list[index] = value
}

/** 检查样例复杂度并清除常见凭据值，拒绝无法无损表示的数字。 */
export function cleanSample(row: Row, value: unknown, depth = 0): unknown {
  if (depth > 24) throw Error('JSON 嵌套过深')
  if (typeof value === 'number' && (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value)))) throw Error('样例数字超出安全范围')
  if (Array.isArray(value)) return value.map(item => cleanSample(row, item, depth + 1))
  if (!value || typeof value !== 'object') return value
  return Object.fromEntries(Object.entries(value).map(([key, child]) => {
    if (/password|passwd|secret|token|authorization|cookie|api[-_]?key|private[-_]?key/i.test(key)) {
      warn(row, '已清空敏感样例值')
      return [key, '']
    }
    return [key, cleanSample(row, child, depth + 1)]
  }))
}

/** 解析请求地址，丢弃主机、片段及查询值，只保存相对路径和参数名。 */
export function requestUrl(row: Row, raw: string): void {
  if (!/^(https?:\/\/|\/(?!\/))/i.test(raw) || raw.includes('\\')) throw Error('请输入 HTTP(S) 地址或相对路径')
  const url = new URL(raw, 'https://local.invalid')
  if (url.username || url.password) throw Error('地址中不能包含登录凭据')
  row.absolute = true
  if (/^https?:/i.test(raw) && !row.servers) row.servers = [url.origin]
  row.op.path = url.pathname.replace(/%7B/gi, '{').replace(/%7D/gi, '}').replace(/\/:([\w.-]+)(?=\/|$)/g, '/{$1}')
  url.searchParams.forEach((_, key) => parameter(row, 'query', key))
}

/** 统一约束解析输出，补齐路径中声明的参数。 */
export function validateRow(row: Row): void {
  const op = row.op
  if (!['GET', 'PUT', 'DELETE', 'POST'].includes(op.method)) throw Error('不支持该请求方式')
  if (!/^\/(?!\/)/.test(op.path) || /[?#\\\s]|(?:^|\/)(?:\.|%2e){1,2}(?:\/|$)/i.test(op.path) ||
      /[{}]/.test(op.path.replace(/\{[^{}\/]+\}/g, ''))) throw Error('路径格式错误')
  if (op.path.length > 2048 || !op.name.trim() || op.name.length > 256 || op.description.length > 500) throw Error('名称、描述或路径长度不符合限制')
  const names = operationPathParameterNames(op.path)
  if (op.pathParameters.some(p => !names.includes(p.name))) throw Error('Path 参数与路径不一致')
  for (const name of names) if (!op.pathParameters.some(p => p.name === name)) parameter(row, 'path', name)
  validateOperationParameters(op.path, op.pathParameters, op.queryParameters)
  if (op.headers.length > 50) throw Error('Header 数量超过限制')
  for (const key of ['requestSample', 'responseSample'] as const) {
    if (op[key] == null) continue
    op[key] = cleanSample(row, op[key])
    if (new TextEncoder().encode(JSON.stringify(op[key])).length > 262144) throw Error('单个样例超过 256 KiB')
  }
}

/** 预览和提交共用域前缀与同域去重规则。 */
export function preview(rows: Row[], domain: Pick<ExternalApiDataSource, 'baseUrl' | 'directories'>) {
  const existing = domain.directories.flatMap(d => d.operations)
  /** 同一路径中占位符改名仍属于同一接口。 */
  const identity = (op: Operation): string => op.method + ' ' + op.path.replace(/\{[^{}\/]+\}/g, '{}')
  const seen = new Set(existing.map(identity))
  let base = ''
  let valid = false
  try {
    const url = new URL(domain.baseUrl)
    valid = /^https?:$/.test(url.protocol) && !url.username && !url.password && !url.search && !url.hash
    base = url.pathname.replace(/\/+$/, '')
  } catch { /* 地址异常时禁止提交。 */ }
  const items = rows.map(row => {
    let path = row.op.path
    if (row.absolute && base && (path === base || path.startsWith(base + '/'))) path = path.slice(base.length) || '/'
    if (!base && row.prefix && path !== row.prefix && !path.startsWith(row.prefix + '/')) path = row.prefix + path
    const op = { ...row.op, path }
    const key = identity(op)
    const error = row.error || (path.length > 2048 ? '路径过长' : '')
    const status = error ? '无法导入' : !valid ? '待配置地址' : seen.has(key) ? '已存在' : row.warnings.length ? '需核对' : '可导入'
    if (!error) seen.add(key)
    return { ...row, op, error, status, enabled: status === '可导入' || status === '需核对' }
  })
  return { items, remaining: 50 - existing.length, directory: domain.directories.find(d => d.name === '默认目录') }
}
